from pathlib import Path
from typing import List, Optional

from langchain_community.document_loaders import PyMuPDFLoader, TextLoader
from langchain_core.document_loaders import BaseLoader
from langchain_core.documents import Document

from models import ProcessingEnum
from .BaseController import BaseController
from .ProjectController import ProjectController

from services.document_parsing import PDF_FIELDS, split_content


class ProcessController(BaseController):
    def __init__(self, project_id: str):
        super().__init__()
        self.project_id = project_id
        self.project_path = ProjectController.get_project_path(project_id=project_id)

    def get_file_extention(self, file_id: str) -> str:
        return Path(file_id).suffix.lower()

    @staticmethod
    def get_file_loader(file_id: str, file_path: str) -> Optional[BaseLoader]:
        file_ext = Path(file_id).suffix.lower()
        if file_ext == ProcessingEnum.TXT.value:
            return TextLoader(file_path=file_path, encoding="utf-8")
        if file_ext == ProcessingEnum.PDF.value:
            return PyMuPDFLoader(file_path=file_path)
        return None

    def get_file_content(self, file_id: str) -> Optional[List[Document]]:
        file_path = self.project_path / file_id
        if not file_path.is_file():
            return None
        try:
            loader = self.get_file_loader(file_id, str(file_path))
            return loader.load() if loader else None
        except (OSError, RuntimeError, ValueError):
            # TextLoader wraps decode errors. PyMuPDF raises on corrupt or locked files.
            return None

    def process_file_content(
        self, file_content: List[Document], file_id: str,
        chunk_size: Optional[int] = 100, chunk_overlap: Optional[int] = 20,
    ) -> List[Document]:
        if chunk_size is None or chunk_size <= 0:
            return []
        if chunk_overlap is None or not 0 <= chunk_overlap <= chunk_size:
            return []

        source = str(self.project_path / file_id)
        is_pdf = self.get_file_extention(file_id) == ProcessingEnum.PDF.value
        return split_content(file_content, source, is_pdf, chunk_size, chunk_overlap)
