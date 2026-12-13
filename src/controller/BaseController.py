import os

from helpers.config import get_settings,Settings
class BaseController:
    def __init__(self):
       self.app_settings:Settings = get_settings()
       self.base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # src/
       self.database_dir = os.path.join(self.base_dir, "assets", "database")

    def get_database_path(self, db_name: str) -> str:
        """Folder for a local database (e.g. an embedded vector DB), created if missing."""
        database_path = os.path.join(self.database_dir, db_name)
        os.makedirs(database_path, exist_ok=True)
        return database_path
