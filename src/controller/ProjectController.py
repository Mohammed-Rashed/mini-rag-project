from hashlib import sha256
from pathlib import Path
from typing import Tuple
from uuid import uuid4

import aiofiles

from .BaseController import BaseController


class ProjectController(BaseController):
    async def save_project_file(self, file, project_id: str) -> Tuple[Path, str]:
        project_dir = self.get_project_path(project_id)
        project_dir.mkdir(parents=True, exist_ok=True)

        extension = Path(file.filename or "").suffix.lower()
        file_path = project_dir / f"{uuid4().hex}{extension}"

        checksum = sha256()
        async with aiofiles.open(file_path, "xb") as buffer:
            try:
                while chunk := await file.read(self.app_settings.File_DEFAULT_CHUNK_SIZE):
                    await buffer.write(chunk)
                    checksum.update(chunk)
            except BaseException:
                await buffer.close()
                file_path.unlink(missing_ok=True)
                raise
        return file_path, checksum.hexdigest()

    @staticmethod
    def get_project_path(project_id: str) -> Path:
        return Path("assets/files/projects") / project_id
