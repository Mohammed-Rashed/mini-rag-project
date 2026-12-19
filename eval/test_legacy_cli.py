import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pymongo.errors import ConnectionFailure

from scripts import migrate_legacy_data as cli
from scripts import validate_migration


class MigrationCliTests(unittest.TestCase):
    def test_unsafe_options_stop_before_opening_connections(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(cli, "MongoClient") as connect:
            root = Path(directory)
            unrelated = root / "notes.json"
            unrelated.write_text("{}", encoding="utf-8")
            for options in (
                [], ["--import-metadata", "--resume"], ["--import-files"],
                ["--dry-run", "--confirm-import"], ["--dry-run", "--batch-size", "0"],
                ["--dry-run", "--project-id", "../other"],
                ["--dry-run", "--files-root", directory, "--report", str(root / "out.json")],
                ["--dry-run", "--report", str(unrelated)],
            ):
                with self.subTest(options=options), patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
                    cli.main(options)
            self.assertEqual(unrelated.read_text(encoding="utf-8"), "{}")
            self.assertFalse((root / "out.json").exists())
            connect.assert_not_called()

    def test_backfill_requires_confirmation_budget_and_pinned_target(self):
        config = ["--embedding-config-id", "f7da0d07-54a3-4354-bf00-f1ed4798e66f"]
        confirmed = ["--reembed", "--confirm-import"]
        with patch.object(cli, "MongoClient") as connect:
            for options in (
                ["--reembed", *config, "--max-chunks", "1"],
                [*confirmed, "--max-chunks", "1"], [*confirmed, *config],
                [*confirmed, *config, "--max-chunks", "0"],
                ["--dry-run", *config, "--source-only"],
                ["--import-files", "--confirm-import", *config],
                ["--validate", *config, "--max-chunks", "1"],
                ["--validate", "--embedding-config-id", "invalid"],
            ):
                with self.subTest(options=options), patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
                    cli.main(options)
            connect.assert_not_called()
        args = cli.arguments([*confirmed, *config, "--max-chunks", "3", "--resume"])
        self.assertEqual((args.mode, args.max_chunks, str(args.embedding_config_id)), ("reembed", 3, config[1]))
        self.assertEqual(cli.arguments(config, validate_only=True).mode, "validate")
        with patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
            validate_migration.main([*confirmed, *config, "--max-chunks", "1"])

    def test_validation_entry_point_is_read_only(self):
        with patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
            validate_migration.main(["--import-files", "--confirm-import"])
        with patch("sys.stdout", new_callable=io.StringIO) as help_text, self.assertRaises(SystemExit):
            validate_migration.main(["--help"])
        self.assertNotIn("--import", help_text.getvalue())
        with patch.object(cli, "migrate", return_value={"errors": []}) as run, \
             patch.object(cli, "MigrationSettings"), patch("sys.stdout", io.StringIO()):
            self.assertEqual(validate_migration.main([]), 0)
            self.assertEqual(run.call_args.args[0].mode, "validate")

    def test_provider_errors_do_not_disclose_credentials(self):
        settings = cli.MigrationSettings(_env_file=None, MONGO_URL="mongodb://private", MONGO_DB_NAME="test")
        with patch.object(cli, "MigrationSettings", return_value=settings), \
             patch.object(cli, "MongoClient", side_effect=ConnectionFailure("private connection string")), \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(cli.main(["--dry-run", "--source-only"]), 1)
        self.assertNotIn("private", output.getvalue())
        self.assertEqual(json.loads(output.getvalue())["errors"][0]["code"], "migration_failed")
