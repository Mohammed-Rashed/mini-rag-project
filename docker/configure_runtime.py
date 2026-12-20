"""Generate private Compose runtime files; optionally copy existing provider settings."""
import argparse
import os
from pathlib import Path
from secrets import token_hex
from uuid import UUID, uuid4

from dotenv import dotenv_values, set_key

ROOT = Path(__file__).resolve().parent
PROVIDER_KEYS = {
    "OPENAI_API_KEY", "OPENAI_API_URL", "COHERE_API_KEY", "XAI_API_KEY",
    "OPENAI_GENERATION_REASONING_EFFORT", "GENERATION_BACKEND", "GENERATION_MODEL_ID",
    "EMBEDDING_BACKEND", "EMBEDDING_MODEL_ID", "EMBEDDING_MODEL_SIZE",
    "VECTOR_DB_DISTANCE_METHOD", "LLM_TIMEOUT_SECONDS", "File_ALLOWED_TYPES", "File_MAX_SIZE",
    "File_DEFAULT_CHUNK_SIZE", "App_name", "App_version", "PRIMARY_LANG", "DEFAULT_LANG",
    "RAG_TOP_K", "RAG_SCORE_THRESHOLD", "RAG_EXCERPT_MAX_CHARS", "RAG_CONTEXT_MAX_CHARS",
    "RAG_HISTORY_MAX_CHARS", "RAG_HISTORY_MAX_MESSAGES", "RAG_TIMEOUT_SECONDS", "GENERATION_STRUCTURED_OUTPUT",
}


def configure(directory, *, app_env=None, project="mini-rag-local"):
    if app_env is not None and not Path(app_env).is_file():
        raise FileNotFoundError("The source app environment file does not exist")
    import re
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", project):
        raise ValueError("Use a lowercase Compose project name")
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(directory, 0o700)
    secrets = directory / "secrets"
    secrets.mkdir(exist_ok=True, mode=0o700)
    os.chmod(secrets, 0o700)
    source = dotenv_values(app_env) if app_env else {}
    for name in ("app", "queue"):
        target = directory / (name + ".env")
        if target.exists():
            continue
        target.write_text((ROOT / (name + ".env.example")).read_text(encoding="utf-8"), encoding="utf-8")
        allowed = PROVIDER_KEYS if name == "app" else set(dotenv_values(target))
        for key in allowed:
            value = source.get(key)
            if value is not None and value != "":
                # Host loopback endpoints need the local Compose host gateway.
                if key == "OPENAI_API_URL":
                    from urllib.parse import urlsplit, urlunsplit
                    url = urlsplit(value)
                    if url.hostname in ("127.0.0.1", "localhost"):
                        host = "host.docker.internal" + (f":{url.port}" if url.port else "")
                        value = urlunsplit((url.scheme, host, url.path, url.query, url.fragment))
                set_key(str(target), key, value)
        if name == "queue":
            config = dotenv_values(target).get("INGESTION_EMBEDDING_CONFIG_ID")
            config = str(UUID(config)) if config else str(uuid4())
            set_key(str(target), "INGESTION_EMBEDDING_CONFIG_ID", config)
        os.chmod(target, 0o644)
    for name in ("postgres_password", "postgres_app_password", "redis_control_password",
                 "redis_cache_password", "flower_basic_auth", "pgadmin_password", "usage_hmac_key"):
        path = secrets / name
        if not path.exists():
            value = token_hex(32)
            if name == "flower_basic_auth":
                value = "operator:" + value
            path.write_text(value + "\n", encoding="utf-8")
            # Compose local file secrets retain host mode. App UID 10001 needs
            # read access inside its container; the private host directory is 0700.
            os.chmod(path, 0o644)
    pgpass = secrets / "pgadmin_pgpass"
    if not pgpass.exists():
        password = (secrets / "postgres_app_password").read_text(encoding="utf-8").strip()
        password = password.replace("\\", "\\\\").replace(":", "\\:")
        pgpass.write_text("postgres:5432:mini_rag:mini_rag:" + password + "\n", encoding="utf-8")
        os.chmod(pgpass, 0o644)
    compose = directory / "compose.env"
    if not compose.exists():
        compose.write_text("COMPOSE_PROJECT_NAME=" + project + "\nMINI_RAG_IMAGE=mini-rag:local\n"
                           "RUNTIME_FILES_DIR=" + directory.as_posix() + "\n"
                           "API_PORT=5000\nFLOWER_HOST_PORT=5555\nWEB_PORT=8090\n", encoding="utf-8")
        os.chmod(compose, 0o600)
    return directory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=ROOT / ".runtime")
    parser.add_argument("--app-env", type=Path)
    parser.add_argument("--project", default="mini-rag-local")
    args = parser.parse_args()
    directory = configure(args.directory, app_env=args.app_env, project=args.project)
    print("Runtime files ready in", directory)
    print("Review app.env provider endpoint/model and compose.env before startup.")
    print("Flower login is stored privately in secrets/flower_basic_auth.")


if __name__ == "__main__":
    main()
