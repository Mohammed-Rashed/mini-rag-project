from typing import Iterable, List, Optional, Tuple
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from models.relational import LEGACY_ORG_ID, Document, DocumentVersion, KnowledgeBase
from repositories.chunk_repository import ChunkRepository
from repositories.document_repository import DocumentRepository
from repositories.project_repository import ProjectRepository
from .catalog import ChunkBatch, FileRef, ProjectRef, StoredChunk


def _project(kb: KnowledgeBase) -> ProjectRef:
    return ProjectRef(str(kb.id), kb.public_id, f"pg_{kb.id.hex}")


def _file(document: Document, version: DocumentVersion) -> FileRef:
    return FileRef(str(document.id), version.storage_key, document.name, str(version.id))


class PostgresCatalog:
    """Bind the organization on the server. Each operation owns a short session."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession], org_id: UUID,
                 *, active_config_id: Optional[UUID] = None):
        self.sessions = sessions
        self.org_id = org_id
        self.active_config_id = active_config_id

    async def check_organization(self) -> None:
        async with self.sessions() as session:
            org = await ProjectRepository(session, self.org_id).organization()
            if org is None or org.status != "ACTIVE":
                raise RuntimeError("The configured PostgreSQL organization is missing or inactive")

    def directory(self, project_id: str) -> str:
        return f"pg_{self.org_id.hex}/{project_id}"

    async def get_project(self, project_id: str) -> Optional[ProjectRef]:
        async with self.sessions() as session:
            kb = await ProjectRepository(session, self.org_id).find(project_id)
            if kb and self.active_config_id and kb.active_embedding_config_id != self.active_config_id:
                return None
            return _project(kb) if kb else None

    async def register_upload(self, project_id: str, *, file_id: str, original_name: str,
                              mime: str, size: int, checksum: str) -> Tuple[ProjectRef, FileRef]:
        async with self.sessions.begin() as session:
            kb = await ProjectRepository(session, self.org_id).get_or_create(project_id)
            doc, version = await DocumentRepository(session, self.org_id, kb.id).create(
                storage_key=file_id, name=original_name, mime=mime, checksum=checksum,
            )
            return _project(kb), _file(doc, version)

    async def files(self, project: ProjectRef, file_id: Optional[str] = None) -> List[FileRef]:
        async with self.sessions() as session:
            documents = DocumentRepository(session, self.org_id, UUID(project.id))
            return [_file(doc, version) for doc, version in await documents.files(file_id)]

    async def save_chunks(self, project: ProjectRef, batches: Iterable[ChunkBatch], *, reset: bool) -> int:
        # Finish file I/O and splitting before opening the reset/insert transaction.
        parsed = list(batches)
        if not parsed:
            return 0
        kb_id = UUID(project.id)
        async with self.sessions.begin() as session:
            # Serialize concurrent append/reset requests only after parsing has finished.
            kb = await ProjectRepository(session, self.org_id).get(kb_id, lock=True)
            if kb is None:
                raise ValueError("Unknown project")
            chunks = ChunkRepository(session, self.org_id, kb_id)
            if reset:
                await chunks.reset()
            inserted = 0
            for file, items in parsed:
                if not file.version_id:
                    raise ValueError("Missing document version")
                inserted += await chunks.append(UUID(file.id), UUID(file.version_id), items)
            return inserted

    async def get_chunks(self, project: ProjectRef, page_no: int, page_size: int = 50) -> List[StoredChunk]:
        async with self.sessions() as session:
            chunks = ChunkRepository(session, self.org_id, UUID(project.id))
            rows = await chunks.page(page_no, page_size)
            return [StoredChunk(str(row.id), row.text, row.chunk_metadata) for row in rows]
