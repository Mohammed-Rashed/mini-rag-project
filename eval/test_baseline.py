"""Run from src with MR01_INTEGRATION=1 and a local README MongoDB."""
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from pymongo import MongoClient

from models.ProjectModel import ProjectModel
from models.db_schemes import Project
from run_eval import seed
from stores.llm.langchain_adapters import ProviderError


class DocumentApiMixin:
    def open_api(self, **database_settings):
        import main
        from routes.projects import require_legacy_rehearsal

        # Both upload and processing resolve files relative to the working directory.
        stack = ExitStack()
        self.addCleanup(stack.close)
        tmp = stack.enter_context(tempfile.TemporaryDirectory())
        stack.callback(os.chdir, os.getcwd())
        os.chdir(tmp)
        env = patch.dict(os.environ, {
            "APP_NAME": "baseline", "APP_VERSION": "1", "OPENAI_API_KEY": "unused",
            "FILE_ALLOWED_TYPES": '["text/plain","application/pdf"]',
            "FILE_MAX_SIZE": "10", "FILE_DEFAULT_CHUNK_SIZE": "512000",
            **database_settings,
            "VECTOR_DB_PATH": str(Path(tmp) / "index"),
            "VECTOR_DB_URL": "", "VECTOR_DB_BACKEND": "QDRANT",
            "VECTOR_DB_DISTANCE_METHOD": "cosine", "EMBEDDING_MODEL_SIZE": "1024",
        }, clear=True)
        stack.enter_context(env)
        stack.enter_context(patch.dict(main.app.dependency_overrides, {require_legacy_rehearsal: lambda: None}))
        self.generator = Mock()
        embedder = Mock()
        vector = [1.0] + [0.0] * 1023
        embedder.embed_documents.side_effect = lambda texts: [vector.copy() for _ in texts]
        embedder.embed_query.return_value = vector
        with patch.object(main.LLMProviderFactory, "create", side_effect=[self.generator, embedder]):
            client = TestClient(main.app, base_url="http://testserver/api/v1/")
            self.client = stack.enter_context(client)

    def post(self, route, status=200, *, project="Demo1", **kwargs):
        response = self.client.post(f"{route}/{project}", **kwargs)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def test_document_lifecycle(self):
        welcome = self.client.get("welcome")
        self.assertEqual(welcome.status_code, 200)
        self.assertEqual(welcome.json(), {
            "app_name": "baseline", "app_version": "1",
            "message": "Welcome to the mini-rag-project API!",
        })
        text = "The library opens on Friday."
        upload = self.post("data/upload", files={"file": ("hours.txt", text, "text/plain")})
        self.assertEqual(set(upload), {"signal", "message", "project_id", "asset_id", "file_id"})
        self.assertEqual(upload["signal"], "file_upload_success")
        self.assertRegex(upload["file_id"], r"^[a-f0-9]{32}\.txt$")
        self.assertEqual(self.post("data/process", json={"file_id": upload["file_id"]}), {
            "signal": "processing_success", "inserted_chunks": 1,
            "processed_files": 1, "failed_files": [],
        })
        self.assertEqual(self.post("nlp/index/push", json={}), {
            "signal": "insert_into_vectordb_success", "inserted_items_count": 1, "total_chunks": 1,
        })
        self.client.app.embedding_client.embed_documents.assert_called_once_with([text])
        info = self.client.get("nlp/index/info/Demo1")
        self.assertEqual(info.status_code, 200)
        self.assertEqual(info.json(), {
            "signal": "vectordb_collection_retrieved",
            "collection_info": {"name": "collection_Demo1", "vector_size": 1024,
                                "points_count": 1, "distance": "Cosine"},
        })
        question = "When does the library open?"
        search = self.post("nlp/index/search", json={"text": question})
        self.assertEqual(search["signal"], "vectordb_search_success")
        self.client.app.embedding_client.embed_query.assert_called_once_with(question)
        doc, = search["results"]
        self.assertEqual(set(doc), {"id", "metadata", "score", "text"})
        self.assertEqual(doc["text"], text)
        self.assertEqual(doc["metadata"]["chunk_id"], doc["id"])
        self.assertEqual(Path(doc["metadata"]["source"]).name, upload["file_id"])

        generate = self.generator.invoke
        generate.return_value = AIMessage(
            content='{"answer":"Friday","source_numbers":[1]}',
            response_metadata={
                "token_usage": {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13},
                "structured_output": True,
            },
        )
        response = self.client.post("nlp/answer/Demo1", json={"question": question})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "signal": "answer_generated", "answer": "Friday",
            "sources": [{"chunk_id": doc["id"], "file_name": "hours.txt", "page": None, "text": text}],
        })
        self.assertIn(text, generate.call_args.args[0][1].content)
        self.assertEqual(response.headers["X-Total-Tokens"], "13")
        self.assertEqual(response.headers["X-Structured-Output"], "schema")
        self.assertIn("generation;dur=", response.headers["Server-Timing"])
        self.assertIn("retrieved=1;used=1", response.headers["X-Retrieval"])
        self.assertEqual(response.headers["X-Prompt-Version"], "rag-en-v2")

        generate.return_value = AIMessage(content='{"answer":null,"source_numbers":[]}')
        self.assertEqual(self.post("nlp/answer", json={"question": "How much is a ticket?"}), {
            "signal": "answer_not_found", "answer": "The information was not found in the documents.",
            "sources": [],
        })
        generate.return_value = AIMessage(content='{"answer":"Friday","source_numbers":[2]}')
        self.assertEqual(self.post("nlp/answer", 502, json={"question": question}),
                         {"signal": "answer_generation_error"})

    def test_unknown_project_is_never_created_by_lookup(self):
        requests = [
            ("POST", "data/process", {"do_reset": 1}),
            ("POST", "nlp/index/push", {"do_reset": 1}),
            ("GET", "nlp/index/info", None),
            ("POST", "nlp/index/search", {"text": "hours"}),
            ("POST", "nlp/answer", {"question": "When?"}),
        ]
        for method, route, body in requests:
            with self.subTest(route=route):
                response = self.client.request(method, f"{route}/Missing", json=body)
                self.assertEqual(response.status_code, 404, response.text)
                self.assertEqual(response.json(), {"signal": "project_not_found"})
                invalid = self.client.request(method, f"{route}/bad-id", json=body)
                self.assertEqual(invalid.status_code, 422)
                self.assert_no_lookup_writes()
        self.client.app.embedding_client.embed_documents.assert_not_called()
        self.client.app.embedding_client.embed_query.assert_not_called()
        self.generator.invoke.assert_not_called()

    def test_reprocessing_appends_and_reset_is_project_scoped(self):
        first = self.post("data/upload", project="First", files={"file": ("a.txt", "Alpha", "text/plain")})
        self.post("data/upload", project="Second", files={"file": ("b.txt", "Beta", "text/plain")})
        file_id = first["file_id"]
        self.assertEqual(self.post("data/process", 400, project="Second", json={"file_id": file_id}),
                         {"signal": "no_file_found_with_this_id"})
        self.assertEqual(self.post("nlp/index/push", 400, project="Second", json={}),
                         {"signal": "no_chunks_found_for_project"})
        self.post("data/process", project="Second", json={})

        for reset, count in ((0, 1), (0, 2), (1, 1)):
            result = self.post("data/process", project="First", json={"file_id": file_id, "do_reset": reset})
            self.assertEqual(result["inserted_chunks"], 1)
            pushed = self.post("nlp/index/push", project="First", json={"do_reset": 1})
            self.assertEqual(pushed["total_chunks"], count)

        self.assertEqual(self.post("nlp/index/push", project="Second", json={})["total_chunks"], 1)
        for project, expected in (("First", "Alpha"), ("Second", "Beta")):
            result, = self.post("nlp/index/search", project=project, json={"text": "Which?"})["results"]
            self.assertEqual(result["text"], expected)

    def test_failed_second_embedding_batch_does_not_report_index_success(self):
        project = "Paged"
        text = "a" * 50 + "b"
        self.post("data/upload", project=project, files={"file": ("pages.txt", text, "text/plain")})
        processed = self.post("data/process", project=project, json={"chunk_size": 1, "chunk_overlap": 0})
        self.assertEqual(processed["inserted_chunks"], 51)
        embed = self.client.app.embedding_client.embed_documents
        embed.side_effect = [[[1.0] * 1024] * 50, ProviderError("timeout")]
        result = self.post("nlp/index/push", 400, project=project, json={})
        self.assertEqual(result, {"signal": "insert_into_vectordb_error"})
        self.assertEqual([call.args[0] for call in embed.call_args_list], [["a"] * 50, ["b"]])

    def test_registration_failure_removes_only_the_new_file(self):
        self.post("data/upload", project="Files", files={"file": ("a.txt", "Keep", "text/plain")})
        paths = list(Path("assets/files/projects").rglob("*.txt"))
        self.assertEqual(len(paths), 1)
        with patch.object(self.client.app.state.catalog, "register_upload", side_effect=RuntimeError("abort")):
            with self.assertRaisesRegex(RuntimeError, "abort"):
                self.post("data/upload", project="Files", files={"file": ("a.txt", "Fail", "text/plain")})
        self.assertEqual(list(Path("assets/files/projects").rglob("*.txt")), paths)
        self.assertEqual(paths[0].read_text(), "Keep")

    def test_partial_reset_and_failed_reset(self):
        project = "Batch"
        good = self.post("data/upload", project=project, files={"file": ("a.txt", "Alpha", "text/plain")})
        bad = self.post("data/upload", project=project, files={"file": ("b.txt", "Beta", "text/plain")})
        result = self.post("data/process", project=project, json={})
        self.assertEqual((result["processed_files"], result["inserted_chunks"]), (2, 2))
        next(Path("assets/files/projects").rglob(bad["file_id"])).unlink()
        result = self.post("data/process", project=project, json={"do_reset": 1})
        self.assertEqual(result, {
            "signal": "processing_success", "processed_files": 1,
            "failed_files": [bad["file_id"]], "inserted_chunks": 1,
        })
        next(Path("assets/files/projects").rglob(good["file_id"])).unlink()
        result = self.post("data/process", 400, project=project, json={"do_reset": 1})
        self.assertEqual(result["signal"], "processing_failed")
        self.assertCountEqual(result["failed_files"], [good["file_id"], bad["file_id"]])
        self.assertEqual(self.post("nlp/index/push", project=project, json={})["total_chunks"], 1)


@unittest.skipUnless(os.getenv("MR01_INTEGRATION") == "1", "requires local MongoDB")
class BaselineTests(DocumentApiMixin, unittest.TestCase):
    def setUp(self):
        import main

        settings = main.get_settings()
        uri = urlsplit(settings.MONGO_URL)
        self.assertEqual(uri.scheme, "mongodb")
        self.assertIn(uri.hostname, {"localhost", "127.0.0.1", "::1"})
        self.assertNotIn(",", uri.netloc)
        database = "mr01_" + uuid4().hex
        mongo = MongoClient(settings.MONGO_URL, serverSelectionTimeoutMS=3000)
        self.addCleanup(mongo.close)
        mongo.admin.command("ping")
        self.addCleanup(mongo.drop_database, database)
        self.db = mongo[database]

        self.open_api(MONGO_URL=settings.MONGO_URL, MONGO_DB_NAME=database)
        self.assertEqual(main.app.db_client.name, database)

    def assert_no_lookup_writes(self):
        self.assertEqual(self.db.list_collection_names(), [])

    def test_project_pages(self):
        async def check_pages():
            model = await ProjectModel.create_instance(self.client.app.db_client)
            self.assertEqual(await model.get_all_projects(), ([], 0))
            for name in ("A", "B", "C", "D", "E"):
                await model.create_project(Project(project_id=name))

            for page, expected in enumerate((["A", "B"], ["C", "D"], ["E"], []), 1):
                projects, pages = await model.get_all_projects(page, page_size=2)
                self.assertEqual(pages, 3)
                self.assertEqual([p.project_id for p in projects], expected)

            projects, pages = await model.get_all_projects(
                page=2, page_size=2, project_ids=["A", "C", "E"]
            )
            self.assertEqual(pages, 2)
            self.assertEqual([p.project_id for p in projects], ["E"])
            self.assertEqual(await model.get_all_projects(project_ids=[]), ([], 0))

        # Motor must run on the same event loop as the app's startup handler.
        self.client.portal.call(check_pages)

    def test_unknown_project_reset_preserves_existing_project(self):
        text = "The library opens on Friday."
        self.post("data/upload", files={"file": ("hours.txt", text, "text/plain")})
        self.post("data/process", json={})
        self.post("nlp/index/push", json={})
        chunk = self.db.chunks.find_one()
        self.assertIsNotNone(chunk)

        for route in ("data/process", "nlp/index/push"):
            with self.subTest(route=route):
                response = self.client.post(f"{route}/Missing", json={"do_reset": 1})
                self.assertEqual(response.status_code, 404, response.text)
                self.assertEqual(response.json(), {"signal": "project_not_found"})

        self.assertEqual(self.db.projects.distinct("project_id"), ["Demo1"])
        self.assertEqual(list(self.db.chunks.find()), [chunk])
        result, = self.post("nlp/index/search", json={"text": "library hours"})["results"]
        self.assertEqual(result["id"], str(chunk["_id"]))
        self.assertEqual(result["text"], text)

    def test_seed_fresh_project(self):
        # The evaluation client includes the API prefix in each request.
        self.client.base_url = "http://testserver"
        seed(self.client, "Fresh")
        self.assertEqual(self.db.projects.count_documents({"project_id": "Fresh"}), 1)
        info = self.client.get("/api/v1/nlp/index/info/Fresh")
        self.assertEqual(info.status_code, 200)
        self.assertGreater(info.json()["collection_info"]["points_count"], 0)

    def test_invalid_inputs_and_empty_index(self):
        self.assertEqual(self.post("data/upload", 400, files={"file": ("x.csv", "x", "text/csv")}),
                         {"signal": "file_type_not_supported"})
        files = {"file": ("hours.txt", "Open Friday", "text/plain")}
        self.assertEqual(self.client.post("data/upload/bad-id", files=files).status_code, 422)
        self.assertEqual(self.db.projects.count_documents({}), 0)
        first = self.post("data/upload", files=files)
        second = self.post("data/upload", files=files)
        self.assertEqual(first["project_id"], second["project_id"])
        self.assertEqual(self.db.projects.count_documents({}), 1)
        info = self.client.get("nlp/index/info/Demo1")
        self.assertEqual(info.status_code, 404)
        self.assertEqual(info.json(), {"signal": "vectordb_collection_not_found"})
        self.assertEqual(self.post("data/process", 400, json={"file_id": "missing.txt"}),
                         {"signal": "no_file_found_with_this_id"})
        self.assertEqual(self.post("nlp/index/push", 400, json={}),
                         {"signal": "no_chunks_found_for_project"})
        self.assertEqual(self.post("nlp/answer", 502, json={"question": "When?"}),
                         {"signal": "vectordb_search_error"})
        self.post("nlp/answer", 422, json={"question": " "})
        self.generator.invoke.assert_not_called()
