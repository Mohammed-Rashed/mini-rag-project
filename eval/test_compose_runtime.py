"""Validate Compose contracts and optionally exercise an isolated full runtime."""
import base64
import importlib.util
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from dotenv import dotenv_values, set_key

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("runtime_configuration", ROOT / "docker/configure_runtime.py")
configuration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(configuration)


class RuntimeConfigurationTests(unittest.TestCase):
    def test_pgadmin_connects_to_existing_database_without_admin_credentials(self):
        with tempfile.TemporaryDirectory() as folder:
            target = configuration.configure(Path(folder) / "private")
            command = ["docker", "compose", "--env-file", str(target / "compose.env"),
                       "-f", str(ROOT / "docker/compose.runtime.yml"),
                       "-f", str(ROOT / "docker/compose.local.yml"),
                       "-f", str(ROOT / "docker/compose.pgadmin.yml"),
                       "--profile", "tools", "config", "--format", "json"]
            model = json.loads(subprocess.check_output(command, text=True))
            service = model["services"]["pgadmin"]
            self.assertEqual(service["restart"], "unless-stopped")
            self.assertEqual(service["ports"][0]["host_ip"], "127.0.0.1")
            self.assertEqual({s["source"] for s in service["secrets"]},
                             {"pgadmin_password", "pgadmin_pgpass"})
            self.assertNotIn("PGADMIN_DEFAULT_PASSWORD", service["environment"])
            password = (target / "secrets/postgres_app_password").read_text().strip()
            self.assertEqual((target / "secrets/pgadmin_pgpass").read_text().strip(),
                             "postgres:5432:mini_rag:mini_rag:" + password)
            servers = json.loads((ROOT / "docker/pgadmin/servers.json").read_text())
            self.assertEqual(servers["Servers"]["1"]["Host"], "postgres")
            self.assertEqual(servers["Servers"]["1"]["Username"], "mini_rag")

    def test_private_files_preserve_credentials_and_copy_only_approved_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "source.env"
            source.write_text("OPENAI_API_KEY=fixture-private\nOPENAI_API_URL=http://localhost:11434/v1\n"
                              "DATABASE_URL=do-not-copy\nREDIS_CONTROL_URL=do-not-copy\n", encoding="utf-8")
            target = configuration.configure(root / "private", app_env=source)
            app = dotenv_values(target / "app.env")
            self.assertEqual(app["OPENAI_API_KEY"], "fixture-private")
            self.assertEqual(app["OPENAI_API_URL"], "http://host.docker.internal:11434/v1")
            self.assertNotIn("DATABASE_URL", app)
            self.assertNotIn("REDIS_CONTROL_URL", app)
            before = {str(p.relative_to(target)): p.read_bytes() for p in target.rglob("*") if p.is_file()}
            configuration.configure(target, app_env=source)
            self.assertEqual(before, {str(p.relative_to(target)): p.read_bytes()
                                     for p in target.rglob("*") if p.is_file()})
            values = [(target / "secrets" / name).read_text().strip()
                      for name in ("postgres_password", "postgres_app_password", "redis_control_password",
                                   "redis_cache_password", "flower_basic_auth")]
            self.assertEqual(len(values), len(set(values)))
            if os.name == "posix":
                self.assertEqual(target.stat().st_mode & 0o777, 0o700)

    def test_local_and_production_compose_contracts(self):
        with tempfile.TemporaryDirectory() as folder:
            target = configuration.configure(Path(folder) / "private")
            for mode in ("local", "production"):
                with self.subTest(mode=mode):
                    command = ["docker", "compose", "--env-file", str(target / "compose.env"),
                               "-f", str(ROOT / "docker/compose.runtime.yml"),
                               "-f", str(ROOT / f"docker/compose.{mode}.yml"), "config", "--format", "json"]
                    env = dict(os.environ)
                    if mode == "production":
                        env.pop("MINI_RAG_RELEASE_IMAGE", None)
                        env["MINI_RAG_WEB_RELEASE_IMAGE"] = "registry.example.test/team/mini-rag-web:reviewed"
                        missing = subprocess.run(command, env=env, capture_output=True, text=True)
                        self.assertNotEqual(missing.returncode, 0)
                        self.assertIn("MINI_RAG_RELEASE_IMAGE", missing.stderr)
                        env["MINI_RAG_RELEASE_IMAGE"] = "registry.example.test/team/mini-rag:reviewed"
                    result = subprocess.check_output(command, text=True, env=env)
                    model = json.loads(result)
                    services = model["services"]
                    self.assertEqual(set(services), {"api", "worker", "dispatcher", "flower", "migrate", "web",
                                                     "postgres", "redis-control", "redis-cache"})
                    build_services = {name for name, service in services.items() if service.get("build")}
                    self.assertEqual(build_services, {"api", "web"} if mode == "local" else set())
                    # MR-33: web reaches only api; api believes forwarded addresses from edge alone.
                    self.assertEqual(set(services["web"]["networks"]), {"edge"})
                    self.assertEqual(set(services["api"]["networks"]), {"backend", "edge"})
                    edge_members = {name for name, service in services.items() if "edge" in service.get("networks", {})}
                    self.assertEqual(edge_members, {"api", "web"})
                    subnet = model["networks"]["edge"]["ipam"]["config"][0]["subnet"]
                    self.assertEqual(json.loads(services["api"]["environment"]["WIDGET_TRUSTED_PROXIES"]), [subnet])
                    web = services["web"]
                    self.assertTrue(web["read_only"])
                    self.assertEqual(web["user"], "101:101")
                    self.assertEqual(web["cap_drop"], ["ALL"])
                    self.assertEqual(web["pull_policy"], "never" if mode == "local" else "always")
                    self.assertFalse(web.get("secrets"))
                    app_services = ("api", "worker", "dispatcher", "flower", "migrate")
                    self.assertEqual(len({services[name]["image"] for name in app_services}), 1)
                    for name in app_services:
                        self.assertEqual(services[name]["pull_policy"], "never" if mode == "local" else "always")
                    self.assertEqual(services["migrate"]["restart"], "no")
                    for name in services.keys() - {"migrate"}:
                        self.assertEqual(services[name]["restart"], "unless-stopped")
                    for name in ("api", "dispatcher", "worker"):
                        self.assertEqual(services[name]["depends_on"]["migrate"]["condition"],
                                         "service_completed_successfully")
                        self.assertNotIn("postgres_password", [s["source"] for s in services[name]["secrets"]])
                    for name in ("api", "worker"):
                        self.assertIn({"type": "volume", "source": "documents", "target": "/app/assets/files",
                                       "volume": {}}, services[name]["volumes"])
                    for service in services.values():
                        for port in service.get("ports", []):
                            self.assertEqual(port["host_ip"], "127.0.0.1")
                    if mode == "production":
                        for name in ("postgres", "redis-control", "redis-cache"):
                            self.assertFalse(services[name].get("ports"))
                    self.assertNotIn("OPENAI_API_KEY", services["api"]["environment"])
                    self.assertNotIn("DATABASE_URL", services["api"]["environment"])


@unittest.skipUnless(os.getenv("RUNTIME_INTEGRATION") == "1", "requires a built runtime image and Docker")
class ComposeRuntimeTests(unittest.TestCase):
    def check_web(self, web):
        """MR-33 static host: dashboard unframable, embed framable, widget cacheable, SPA fallback."""
        def get(path):
            try:
                with urlopen(web + path, timeout=10) as response:
                    return response.status, response.headers, response.read()
            except HTTPError as error:
                return error.code, error.headers, error.read()
        status, headers, body = get("/")
        self.assertEqual(status, 200)
        self.assertIn(b'id="root"', body)
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertEqual(headers["X-Frame-Options"], "DENY")
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertNotIn("nginx/", headers.get("Server") or "")  # no version banner
        status, headers, _ = get("/conversations")
        self.assertEqual((status, headers["X-Frame-Options"]), (200, "DENY"))
        status, headers, _ = get("/embed.html")
        self.assertEqual(status, 200)
        self.assertNotIn("frame-ancestors", headers["Content-Security-Policy"])
        self.assertIsNone(headers["X-Frame-Options"])
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        status, headers, _ = get("/widget/v1/widget.js")
        self.assertEqual(status, 200)
        self.assertTrue(headers["Content-Type"].startswith("text/javascript"))
        self.assertEqual(headers["Cache-Control"], "public, max-age=300")
        self.assertEqual(get("/assets/missing-file.js")[0], 404)
        self.assertEqual(get("/healthz")[0], 200)

    def test_local_compose_build_exports_shared_image_once(self):
        image = "mini-rag:compose-build-" + uuid4().hex[:12]
        with tempfile.TemporaryDirectory(prefix="mini-rag-build-") as folder:
            target = configuration.configure(Path(folder) / "private")
            env = dict(os.environ, MINI_RAG_IMAGE=image)
            command = ["docker", "compose", "--env-file", str(target / "compose.env"),
                       "-f", str(ROOT / "docker/compose.runtime.yml"),
                       "-f", str(ROOT / "docker/compose.local.yml"), "build"]
            try:
                output = subprocess.check_output(command, env=env, text=True, stderr=subprocess.STDOUT)
                subprocess.check_output(["docker", "image", "inspect", image], text=True)
                self.assertIn("exporting to image", output)
            finally:
                subprocess.run(["docker", "image", "rm", image], capture_output=True, check=False)

    def test_full_runtime_ingestion_monitoring_restart_and_deletion(self):
        project = "mr-runtime-test-" + uuid4().hex[:12]
        image = os.getenv("RUNTIME_TEST_IMAGE", "mini-rag:compose-review")
        with tempfile.TemporaryDirectory(prefix="mini-rag-runtime-") as folder:
            target = configuration.configure(Path(folder) / "private", project=project)
            set_key(str(target / "app.env"), "OPENAI_API_URL", "http://embedding-fixture:8080/v1")
            set_key(str(target / "app.env"), "EMBEDDING_MODEL_ID", "fixture")
            set_key(str(target / "app.env"), "REGISTRATION_OPEN", "true")  # the first account of a new server
            set_key(str(target / "queue.env"), "OUTBOX_POLL_SECONDS", "0.2")
            set_key(str(target / "queue.env"), "OUTBOX_REPLAY_SECONDS", "5")
            override = Path(folder) / "fixture.json"
            override.write_text(json.dumps({"services": {"embedding-fixture": {
                "image": image, "entrypoint": ["python", "/fixture/server.py"],
                "volumes": [str(ROOT / "eval/runtime_embedding_fixture.py") + ":/fixture/server.py:ro"],
                "networks": ["backend"], "read_only": True,
            }}}), encoding="utf-8")
            # A distinct edge subnet so the test stack can run beside a local one (MR-33).
            env = dict(os.environ, MINI_RAG_IMAGE=image, API_PORT="0", FLOWER_HOST_PORT="0", WEB_PORT="0",
                       MINI_RAG_WEB_IMAGE=os.getenv("RUNTIME_WEB_IMAGE", "mini-rag-web:local"),
                       EDGE_SUBNET=f"172.30.{100 + int(uuid4().hex[:2], 16) % 150}.0/24",
                       POSTGRES_LOCAL_PORT="0", REDIS_CONTROL_LOCAL_PORT="0", REDIS_CACHE_LOCAL_PORT="0")
            base = ["docker", "compose", "-p", project, "--env-file", str(target / "compose.env"),
                    "-f", str(ROOT / "docker/compose.runtime.yml"),
                    "-f", str(ROOT / "docker/compose.local.yml"), "-f", str(override)]
            def compose(*args):
                return subprocess.check_output([*base, *args], env=env, text=True, stderr=subprocess.STDOUT).strip()
            def url(service, port):
                return "http://" + compose("port", service, str(port))
            def request(base_url, path, method="GET", body=None, headers=None):
                headers = dict(headers or {})
                if isinstance(body, dict):
                    body = json.dumps(body).encode()
                    headers["Content-Type"] = "application/json"
                with urlopen(Request(base_url + path, data=body, headers=headers, method=method), timeout=10) as response:
                    return response.status, json.loads(response.read())
            try:
                compose("up", "-d", "--no-build", "--wait", "--wait-timeout", "180")
                api, flower = url("api", 5000), url("flower", 5555)
                web = url("web", 8080)
                self.check_web(web)
                credentials = {"email": "runtime-" + uuid4().hex + "@example.test", "password": "Runtime-Password-123!"}
                self.assertEqual(request(api, "/api/v1/auth/register", "POST", credentials)[0], 201)
                _, login = request(web, "/api/v1/auth/login", "POST", credentials)  # through the web proxy
                auth = {"Authorization": "Bearer " + login["access_token"]}
                _, org = request(api, "/api/v1/organizations", "POST",
                                 {"name": "Runtime", "slug": "runtime-" + uuid4().hex}, auth)
                prefix = "/api/v1/organizations/" + org["id"]
                _, kb = request(api, prefix + "/knowledge-bases", "POST",
                                {"name": "Runtime", "public_id": "Runtime"}, auth)
                boundary = uuid4().hex
                body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"runtime.txt\"\r\n"
                        "Content-Type: text/plain\r\n\r\nRuntime shipping policy. Delivery takes two days.\r\n"
                        f"--{boundary}--\r\n").encode()
                time.sleep(1)  # Flower event receiver is subscribed before the delivery.
                status, uploaded = request(api, prefix + "/knowledge-bases/" + kb["id"] + "/documents", "POST", body,
                                          dict(auth, **{"Content-Type": "multipart/form-data; boundary=" + boundary}))
                self.assertEqual(status, 202)
                document_path = prefix + "/documents/" + uploaded["document_id"]
                def wait_document(expected):
                    for _ in range(120):
                        _, document = request(api, document_path, headers=auth)
                        if document["status"] == expected and document["job_status"] == "COMPLETED":
                            return document
                        if document["job_status"] == "FAILED":
                            self.fail("Runtime job failed: " + str(document["error_code"]))
                        time.sleep(0.5)
                    self.fail("Runtime document did not reach " + expected)
                ready = wait_document("READY")
                self.assertEqual(ready["active_version_id"], uploaded["version_id"])
                answer_path = prefix + "/knowledge-bases/" + kb["id"] + "/answer"
                status, answer = request(api, answer_path, "POST", {"question":"How long does delivery take?"}, auth)
                self.assertEqual(status, 200)
                self.assertEqual(answer["signal"], "answer_generated")
                self.assertEqual(answer["answer"], "Delivery takes two days.")
                self.assertEqual(answer["sources"][0]["file_name"], "runtime.txt")
                auth_value = (target / "secrets/flower_basic_auth").read_text().strip()
                flower_auth = {"Authorization": "Basic " + base64.b64encode(auth_value.encode()).decode()}
                for _ in range(40):
                    _, tasks = request(flower, "/api/tasks", headers=flower_auth)
                    if any(uploaded["job_id"] in str(task.get("args")) and task["state"] == "SUCCESS"
                           for task in tasks.values()):
                        break
                    time.sleep(0.5)
                else:
                    self.fail("Flower did not show the completed runtime task")
                worker_id = compose("ps", "-q", "worker")
                def restarts():
                    return int(subprocess.check_output(["docker", "inspect", "--format", "{{.RestartCount}}", worker_id], text=True))
                before = restarts()
                compose("exec", "-T", "worker", "python", "-c",
                        # Pick the worker by command line: health-check processes can also be
                        # children of init, and killing one of those is not a worker crash.
                        "import os,signal; from pathlib import Path; "
                        "children=Path('/proc/1/task/1/children').read_text().split(); "
                        "worker=[int(c) for c in children if b'scripts.ingestion_worker' in "
                        "Path(f'/proc/{c}/cmdline').read_bytes()]; "
                        "os.kill(worker[0],signal.SIGKILL)")
                for _ in range(60):
                    if restarts() > before:
                        break
                    time.sleep(0.5)
                self.assertGreater(restarts(), before)
                compose("up", "-d", "--no-build", "--wait", "--wait-timeout", "120")
                # Recreate the stack without deleting volumes. SQL sessions, source
                # objects and the pinned embedding configuration must survive.
                compose("down")
                compose("up", "-d", "--no-build", "--wait", "--wait-timeout", "180")
                api = url("api", 5000)
                self.assertEqual(wait_document("READY")["version_id"], uploaded["version_id"])
                status, _ = request(api, document_path + "/retry", "POST", {"chunk_size": 30, "chunk_overlap": 5}, auth)
                self.assertEqual(status, 202)
                self.assertEqual(wait_document("READY")["version_no"], 2)
                self.assertEqual(request(api, document_path, "DELETE", headers=auth)[0], 202)
                wait_document("DELETED")
                remaining = compose("exec", "-T", "postgres", "psql", "-U", "mini_rag_admin", "-d", "mini_rag", "-Atqc",
                                    "SELECT (SELECT count(*) FROM chunks)+(SELECT count(*) FROM chunk_embeddings)")
                self.assertEqual(remaining, "0")
                _, answer = request(api, answer_path, "POST", {"question":"How long does delivery take?"}, auth)
                self.assertEqual(answer["signal"], "answer_not_found")
                self.assertEqual(answer["sources"], [])
                print("Runtime smoke: upload/READY, native-SDK RAG answer, Flower, worker/stack restart, retry and delete/fallback passed.")
            except Exception:
                print(compose("logs", "--tail", "30", "migrate", "api", "worker", "dispatcher", "flower", "web"))
                raise
            finally:
                if not project.startswith("mr-runtime-test-"):
                    raise RuntimeError("Refusing cleanup of an unrelated Compose project")
                compose("down", "--volumes", "--remove-orphans")
