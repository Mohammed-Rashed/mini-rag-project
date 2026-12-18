"""Persistence contract for the existing project, upload and indexing workflow."""
from dataclasses import dataclass
from typing import Iterable, List, Optional, Protocol, Tuple


@dataclass(frozen=True)
class ProjectRef:
    id: str
    project_id: str
    index_key: str


@dataclass(frozen=True)
class FileRef:
    id: str
    file_id: str
    original_name: Optional[str]
    version_id: Optional[str] = None


@dataclass(frozen=True)
class StoredChunk:
    id: str
    chunk_text: str
    chunk_metadata: dict


# Each parsed file contributes an ordered list of (text, metadata) pairs.
ChunkBatch = Tuple[FileRef, List[Tuple[str, dict]]]


class Catalog(Protocol):
    def directory(self, project_id: str) -> str: ...

    async def get_project(self, project_id: str) -> Optional[ProjectRef]: ...

    async def register_upload(self, project_id: str, *, file_id: str, original_name: str,
                              mime: str, size: int, checksum: str) -> Tuple[ProjectRef, FileRef]: ...

    async def files(self, project: ProjectRef, file_id: Optional[str] = None) -> List[FileRef]: ...

    async def save_chunks(self, project: ProjectRef, batches: Iterable[ChunkBatch], *, reset: bool) -> int: ...

    async def get_chunks(self, project: ProjectRef, page_no: int, page_size: int = 50) -> List[StoredChunk]: ...
