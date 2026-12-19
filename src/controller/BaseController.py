import os

from helpers.config import get_settings,Settings
class BaseController:
    def __init__(self):
       self.app_settings:Settings = get_settings()
       self.base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # src/
       self.database_dir = os.path.join(self.base_dir, "assets", "database")

    def get_database_path(self, db_name: str, *, create: bool = True) -> str:
        """A rollback must open an existing index copy, never initialize a new one."""
        database_path = os.path.join(self.database_dir, db_name)
        if create:
            os.makedirs(database_path, exist_ok=True)
        elif not os.path.isdir(database_path) or not os.listdir(database_path):
            raise ValueError("Read-only migration requires an existing vector database")
        return database_path
