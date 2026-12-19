"""Preview, import or reconcile legacy metadata and files. Run from src/."""
import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Optional

import asyncpg
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from pymongo import MongoClient
from pymongo.errors import PyMongoError
from sqlalchemy.exc import SQLAlchemyError

from db.session import postgres_pool
from models.relational import LEGACY_ORG_ID
from repositories.legacy_migration_repository import LegacyMigrationRepository
from services.legacy_files import LegacyFiles
from services.legacy_migration import LegacyMigration


class MigrationSettings(BaseSettings):
    # Neither model credentials nor the privileged Alembic login are needed here.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)
    MONGO_URL: SecretStr
    MONGO_DB_NAME: str
    DATABASE_URL: Optional[SecretStr] = None


def arguments(argv, *, validate_only=False):
    description = "Check imported metadata and files without modifying them." if validate_only else __doc__
    parser = argparse.ArgumentParser(description=description, allow_abbrev=False)
    if validate_only:
        parser.set_defaults(mode="validate", resume=False, confirm_import=False, source_only=False)
    else:
        modes = parser.add_mutually_exclusive_group(required=True)
        for mode, help_text in (
            ("dry-run", "preview mappings and checksums without writing data"),
            ("import-metadata", "insert metadata and ID mappings in PostgreSQL"),
            ("import-files", "copy files for reconciled documents"),
            ("validate", "compare the source with imported metadata and files"),
        ):
            modes.add_argument("--" + mode, action="store_const", const=mode, dest="mode", help=help_text)
        parser.add_argument("--confirm-import", action="store_true", help="confirm the selected write operation")
        parser.add_argument("--resume", action="store_true", help="verify and skip matching rows or files")
        parser.add_argument("--source-only", action="store_true", help="preview without connecting to PostgreSQL")
    parser.add_argument("--project-id", action="append", default=[], help="limit to a public project ID, repeatable")
    parser.add_argument("--files-root", type=Path, default=Path("assets/files/projects"))
    parser.add_argument("--target-root", type=Path)
    parser.add_argument("--batch-size", type=int, default=100)
    parser.add_argument("--report", type=Path, help="JSON report path, defaults to stdout")
    args = parser.parse_args(argv)
    writing = args.mode in ("import-metadata", "import-files")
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
    if not target and args.mode != "dry-run":
        raise ValueError("missing_database_url")
    # Read the raw collections. The application model initializers can create indexes.
    with MongoClient(settings.MONGO_URL.get_secret_value(), tz_aware=True,
                     serverSelectionTimeoutMS=5000, appname="mini-rag-migration") as client:
        db = client[settings.MONGO_DB_NAME]
        async with postgres_pool(target) as sessions:
            repo = LegacyMigrationRepository(sessions, "mongodb:" + db.name) if sessions else None
            migration = LegacyMigration(
                db, files, repo, mode=args.mode, batch_size=args.batch_size,
                project_ids=args.project_id, resume=args.resume,
            )
            try:
                return await migration.run()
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
