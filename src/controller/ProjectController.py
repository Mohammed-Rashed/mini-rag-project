from .BaseController import BaseController
from pathlib import Path
from uuid import uuid4
import aiofiles
class ProjectController(BaseController):
    def __init__(self):
        super().__init__()

    async def save_project_file(self,file,project_id:str):
        project_dir = Path("assets/files/projects") / str(project_id)
        project_dir.mkdir(parents=True, exist_ok=True)

        extension = Path(file.filename or "").suffix.lower()
        file_path = project_dir / f"{uuid4().hex}{extension}"

        chunk_size = self.app_settings.File_DEFAULT_CHUNK_SIZE 

        async with aiofiles.open(file_path, "wb") as buffer:
            while chunk := await file.read(chunk_size):
                await buffer.write(chunk)


        return file_path

    def get_project_path(project_id:str):
        project_dir = Path("assets/files/projects") / str(project_id)
        return project_dir