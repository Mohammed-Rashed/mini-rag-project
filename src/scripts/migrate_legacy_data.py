"""Preview, import or reconcile legacy metadata, files and vectors. Run from src/."""
import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Optional
from uuid import UUID

import asyncpg
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from pymongo import MongoClient
from pymongo.errors import PyMongoError
from sqlalchemy.exc import SQLAlchemyError

from db.session import postgres_pool
from helpers.config import get_settings
from models.relational import LEGACY_ORG_ID
from repositories.legacy_migration_repository import LegacyMigrationRepository
from services.legacy_files import LegacyFiles
from services.legacy_migration import LegacyMigration
from services.vector_backfill import VectorBackfill


class MigrationSettings(BaseSettings):
    # Neither model credentials nor the privileged Alembic login are needed here.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)
    MONGO_URL: SecretStr
    MONGO_DB_NAME: str
    DATABASE_URL: Optional[SecretStr] = None


def arguments(argv, *, validate_only=False):
    description = "Check imported metadata, files and optionally vectors." if validate_only else __doc__
    parser = argparse.ArgumentParser(description=description, allow_abbrev=False)
    if validate_only:
        parser.set_defaults(mode="validate", resume=False, confirm_import=False, source_only=False,
                            max_chunks=None, confirm_staging=False)
    else:
        modes = parser.add_mutually_exclusive_group(required=True)
        for mode, help_text in (
            ("dry-run", "preview mappings and checksums without writing data"),
            ("import-metadata", "insert metadata and ID mappings in PostgreSQL"),
            ("import-files", "copy files for reconciled documents"),
            ("reembed", "stage missing vectors for verified chunks"),
            ("validate", "compare the source with imported metadata and files"),
            ("stage-cutover", "activate verified copies on an isolated staging target"),
        ):
            modes.add_argument("--" + mode, action="store_const", const=mode, dest="mode", help=help_text)
        parser.add_argument("--max-chunks", type=int, help="cap attempted embedding inputs per run")
        parser.add_argument("--confirm-staging", action="store_true", help="confirm isolated staging activation")
        parser.add_argument("--confirm-import", action="store_true", help="confirm the selected write operation")
        parser.add_argument("--resume", action="store_true", help="verify and skip matching rows or files")
        parser.add_argument("--source-only", action="store_true", help="preview without connecting to PostgreSQL")
    parser.add_argument("--embedding-config-id", type=UUID, help="pin the PostgreSQL embedding generation")
    parser.add_argument("--project-id", action="append", default=[], help="limit to a public project ID, repeatable")
    parser.add_argument("--files-root", type=Path, default=Path("assets/files/projects"))
    parser.add_argument("--target-root", type=Path)
    parser.add_argument("--batch-size", type=int, default=100)
    parser.add_argument("--report", type=Path, help="JSON report path, defaults to stdout")
    args = parser.parse_args(argv)
    writing = args.mode in ("import-metadata", "import-files", "reembed")
    if args.mode == "reembed":
        if not args.embedding_config_id or args.max_chunks is None or args.max_chunks < 1:
            parser.error("--reembed requires --embedding-config-id and a positive --max-chunks")
    elif args.max_chunks is not None:
        parser.error("--max-chunks requires --reembed")
    if args.mode == "stage-cutover":
        if not args.confirm_staging or not args.embedding_config_id:
            parser.error("--stage-cutover requires --confirm-staging and --embedding-config-id")
    elif args.confirm_staging:
        parser.error("--confirm-staging requires --stage-cutover")
    if args.embedding_config_id and (args.source_only or args.mode in ("import-metadata", "import-files")):
        parser.error("vector checks require a target and a vector migration mode")
    if writing and not args.confirm_import:
        parser.error("writes require --confirm-import")
    if not writing and (args.resume or args.confirm_import):
        parser.error("--resume and --confirm-import apply only to import commands")
    if args.source_only and args.mode != "dry-run":
        parser.error("--source-only requires --dry-run")
    if not 1 <= args.batch_size <= 10000 or any(not p.isalnum() for p in args.project_id):
        parser.error("use a batch size of 1 to 10000 and alphanumeric project IDs")
    args.target_root = args.target_root or args.files_root / f"pg_{LEGACY_ORG_ID.hex}"
    if args.report:
        path = args.report.resolve()
        if any(root.resolve() in (path, *path.parents) for root in (args.files_root, args.target_root)):
            parser.error("choose a report path outside the file trees")
        if args.report.is_symlink() or not path.parent.is_dir() or (path.exists() and not path.is_file()):
            parser.error("choose a regular report path in an existing directory")
        if path.exists() and path.stat().st_size:
            try:
                previous = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                previous = None
            if not isinstance(previous, dict) or not {"mode", "mappings", "counts", "errors"} <= previous.keys():
                parser.error("refusing to overwrite an unrelated file")
    return args


async def migrate(args, settings, files):
    target = None if args.source_only else settings.DATABASE_URL
    if not target and (args.mode != "dry-run" or args.embedding_config_id):
        raise ValueError("missing_database_url")
    # Read the raw collections. The application model initializers can create indexes.
    with MongoClient(settings.MONGO_URL.get_secret_value(), tz_aware=True,
                     serverSelectionTimeoutMS=5000, appname="mini-rag-migration") as client:
        db = client[settings.MONGO_DB_NAME]
        async with postgres_pool(target) as sessions:
            repo = LegacyMigrationRepository(sessions, "mongodb:" + db.name) if sessions else None
            migration = LegacyMigration(
                db, files, repo, mode=args.mode, batch_size=args.batch_size,
                project_ids=args.project_id, resume=args.resume, check_vectors=bool(args.embedding_config_id),
            )
            try:
                report = await migration.run()
                if args.embedding_config_id:
                    await VectorBackfill(migration, args.embedding_config_id, args.max_chunks).run()
                if args.mode == "stage-cutover" and not report["errors"]:
                    try:
                        staging = get_settings()
                    except ValueError:
                        # Preserve the validation run and never echo settings or credentials.
                        migration.error("staging", None, "staging_config_mismatch")
                    else:
                        await migration.stage_cutover(staging, args.embedding_config_id)
                return report
            except (PyMongoError, SQLAlchemyError, asyncpg.PostgresError, OSError, asyncio.TimeoutError) as exc:
                # Preserve the committed batches in a partial report so a retry is auditable.
                migration.report["errors"].append({"code": "interrupted", "type": type(exc).__name__})
                return migration.report


def write_report(path, report):
    content = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if path is None:
        sys.stdout.write(content)
        return
    temporary = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    try:
        with temporary:
            temporary.write(content)
        os.replace(temporary.name, path)
    finally:
        Path(temporary.name).unlink(missing_ok=True)


def main(argv=None, *, validate_only=False):
    args = arguments(argv, validate_only=validate_only)
    try:
        files = LegacyFiles(args.files_root, args.target_root)
        report = asyncio.run(migrate(args, MigrationSettings(), files))
    except (ValueError, PyMongoError, SQLAlchemyError, asyncpg.PostgresError,
            OSError, asyncio.TimeoutError) as exc:
        # Driver messages can contain credentials, document text and SQL parameters.
        report = {"mode": args.mode, "counts": {}, "mappings": [],
                  "errors": [{"code": "migration_failed", "type": type(exc).__name__}]}
    try:
        write_report(args.report, report)
    except OSError:
        print("Could not save the migration report.", file=sys.stderr)
        return 1
    return int(bool(report["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
