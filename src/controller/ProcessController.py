from pathlib import Path
from typing import Dict, List, Optional, Union

from langchain_community.document_loaders import PyMuPDFLoader, TextLoader
from langchain_core.document_loaders import BaseLoader
from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter

from models import ProcessingEnum
from .BaseController import BaseController
from .ProjectController import ProjectController

PDF_FIELDS = (
    "title", "author", "subject", "keywords", "creator", "producer",
    "format", "creationDate", "modDate", "trapped", "encryption",
)


class ProcessController(BaseController):
    def __init__(self, project_id: str):
        super().__init__()
        self.project_id = project_id
        self.project_path = ProjectController.get_project_path(project_id=project_id)

    def get_file_extention(self, file_id: str) -> str:
        return Path(file_id).suffix.lower()

    def get_file_loader(self, file_id: str, file_path: str) -> Optional[BaseLoader]:
        file_ext = self.get_file_extention(file_id)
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
        documents = []
        for page, document in enumerate(file_content):
            # PyMuPDF yields one document per page, including blank pages. Derive
            # citation locations from that order and leave all IDs to the catalog.
            metadata: Dict[str, Union[str, int]] = {"source": source}
            if is_pdf:
                metadata.update(file_path=source, page=page, total_pages=len(file_content))
                for key in PDF_FIELDS:
                    if isinstance(document.metadata.get(key), str):
                        metadata[key] = document.metadata[key]
            documents.append(Document(page_content=document.page_content, metadata=metadata))

        splitter = RecursiveCharacterTextSplitter(
            chunk_size=chunk_size, chunk_overlap=chunk_overlap, length_function=len,
        )
        return splitter.split_documents(documents)
