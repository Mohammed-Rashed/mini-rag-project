from models.enums.ProcessingEnum import ProcessingEnum
from .BaseController import BaseController
from .ProjectController import ProjectController
import os
from models import ProcessingEnum
from langchain_community.document_loaders import TextLoader
from langchain_community.document_loaders import PyMuPDFLoader
from langchain_text_splitters import RecursiveCharacterTextSplitter
from pathlib import Path

class ProcessController(BaseController):
    def __init__(self,project_id:str):
        super().__init__()
        self.project_id = project_id
        self.project_path=ProjectController.get_project_path(project_id=project_id)

    def get_file_extention(self,file_id:str):
        return Path(file_id).suffix.lower()

    def get_file_loader(self,file_id:str,file_path:str):
        file_ext= self.get_file_extention(file_id=file_id)
        if file_ext == ProcessingEnum.TXT.value:
            return TextLoader(file_path=file_path,encoding="utf-8")
        if file_ext == ProcessingEnum.PDF.value:
            return PyMuPDFLoader(file_path=file_path)
        return None


    def get_file_content(self,file_id:str):
        file_path=self.project_path / file_id
        if not file_path.exists():
            return None
        loader=self.get_file_loader(file_id=file_id,file_path=file_path)
        if loader is None:
            return None
        documents=loader.load()
        return documents

    def process_file_content(self,file_content:str,file_id:str,chunk_size:int=100,chunk_overlap:int=20):
        text_splitter = RecursiveCharacterTextSplitter(chunk_size=chunk_size, chunk_overlap=chunk_overlap,length_function=len)
        file_content_text=[
            rec.page_content
            for rec in file_content
        ]
        file_content_metadata = [
            rec.metadata
            for rec in file_content
        ]
        chunks = text_splitter.create_documents(
            file_content_text,
            metadatas=file_content_metadata,
        )
        return chunks
