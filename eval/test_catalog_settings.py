import os
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from helpers.config import Settings


class CatalogSettingsTests(unittest.TestCase):
    def settings(self, **kwargs):
        with patch.dict(os.environ, clear=True):
            return Settings(
                _env_file=None, App_name="test", App_version="1", OPENAI_API_KEY="private",
                File_ALLOWED_TYPES=["text/plain"], File_MAX_SIZE=1, File_DEFAULT_CHUNK_SIZE=512,
                **kwargs,
            )

    def test_default_is_mongo_even_with_readiness_url(self):
        settings = self.settings(MONGO_URL="mongodb://localhost", MONGO_DB_NAME="test",
                                 DATABASE_URL="postgresql+asyncpg://localhost/test")
        self.assertEqual(settings.DB_BACKEND, "MONGODB")

    def test_postgres_can_run_without_mongo_settings(self):
        settings = self.settings(DB_BACKEND="POSTGRES", DATABASE_URL="postgresql+asyncpg://localhost/test")
        self.assertIsNone(settings.MONGO_URL)
        self.assertIsNone(settings.MONGO_DB_NAME)

    def test_invalid_or_incomplete_backend_does_not_fall_back(self):
        for config in ({}, {"DB_BACKEND": "unknown"}, {"DB_BACKEND": "POSTGRES"},
                       {"MONGO_URL": "mongodb://localhost"}, {"MONGO_DB_NAME": "test"}):
            with self.subTest(config=config), self.assertRaises(ValidationError) as error:
                self.settings(**config)
            self.assertNotIn("private", str(error.exception))
