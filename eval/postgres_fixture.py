"""Disposable PostgreSQL and pgvector for migration and repository tests."""

import os
import secrets
import shutil
import subprocess
import time
from pathlib import Path
from unittest.mock import patch

from alembic import command
from alembic.config import Config

ROOT = Path(__file__).resolve().parents[1]
INI = ROOT / "src" / "alembic.ini"


def migration_head():
    """Latest revision, so guard tests stay valid when later migrations are added."""
    from alembic.script import ScriptDirectory
    return ScriptDirectory.from_config(Config(str(INI))).get_current_head()


# Resolved once at import: some tests run CLIs under a cleared os.environ (no PATH), and
# fixture SQL issued from their mocked provider calls must still find the Docker CLI.
DOCKER = shutil.which("docker") or "docker"


def docker(*args, env=None, stdin=None):
    return subprocess.check_output([DOCKER, *args], env=env, input=stdin, text=True).strip()


class PostgresFixture:
    """Mix into an opt-in unittest class. Each class owns one temporary database."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Only reuse the pinned image. No project volumes, init.sql or existing database.
        image = docker(
            "compose",
            "-f",
            str(ROOT / "docker/docker-compose.yml"),
            "--profile",
            "postgres",
            "config",
            "--images",
            "postgres",
        )
        password = secrets.token_hex(32)
        cls.container = docker(
            "run",
            "--rm",
            "-d",
            "--tmpfs",
            "/var/lib/postgresql/data",
            "-e",
            "POSTGRES_PASSWORD",
            "-p",
            "127.0.0.1::5432",
            image,
            env=dict(os.environ, POSTGRES_PASSWORD=password),
        )
        cls.addClassCleanup(docker, "stop", cls.container)
        address = docker("port", cls.container, "5432")
        if not address.startswith("127.0.0.1:"):
            raise RuntimeError("Expected a loopback-only test database")
        probe = [DOCKER, "exec", cls.container, "pg_isready", "-q", "-h", "127.0.0.1", "-U", "postgres"]
        for _ in range(60):
            if subprocess.run(probe, check=False).returncode == 0:
                break
            time.sleep(0.5)
        else:
            raise RuntimeError("Test database did not start")

        app_password = secrets.token_hex(32)
        cls.dsn = f"postgresql://postgres:{password}@{address}/postgres"
        cls.app_url = f"postgresql+asyncpg://mini_rag:{app_password}@{address}/postgres"
        # Mirror Compose's login privileges, leaving extension creation to Alembic.
        cls.sql(f"""
            CREATE ROLE mini_rag LOGIN PASSWORD '{app_password}';
            REVOKE CREATE, TEMPORARY ON DATABASE postgres FROM PUBLIC;
            REVOKE CREATE ON SCHEMA public FROM PUBLIC;
            GRANT CONNECT ON DATABASE postgres TO mini_rag;
            GRANT USAGE ON SCHEMA public TO mini_rag;
        """)
        cls.migrate(command.upgrade, "head")

    @classmethod
    def migrate(cls, operation, *args):
        url = cls.dsn.replace("postgresql://", "postgresql+asyncpg://")
        with patch.dict(os.environ, MIGRATION_DATABASE_URL=url):
            operation(Config(str(INI)), *args)

    @classmethod
    def sql(cls, statement):
        # Keep fixture credentials out of command-line arguments and failure messages.
        return docker(
            "exec", "-i", cls.container, "psql", "-U", "postgres", "-XAtq",
            "-v", "ON_ERROR_STOP=1", stdin=statement,
        )
