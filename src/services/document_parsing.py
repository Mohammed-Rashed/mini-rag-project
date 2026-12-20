"""Shared LangChain splitting with server-controlled citation metadata."""
from typing import Dict, Union
from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter

PDF_FIELDS = (
    "title", "author", "subject", "keywords", "creator", "producer",
    "format", "creationDate", "modDate", "trapped", "encryption",
)


def split_content(file_content, source, is_pdf, chunk_size, chunk_overlap):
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
