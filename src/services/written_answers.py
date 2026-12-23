"""EXT-07.D: staff write the answer to a question the assistant could not answer.

An answer is a small document in the knowledge base of the assistant that was asked. It uses the same storage,
versions, queue and embeddings as an uploaded file, so it is searched, cited, replaced and deleted like one.
Nothing is learned from customer messages by itself: a person always writes the text."""
import io
import re
from types import SimpleNamespace

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import and_, func, select

from models.relational import Chunk, ChunkEmbedding, Document, DocumentVersion, IngestionJob, WrittenAnswer
from repositories.document_repository import DocumentRepository
from services.document_upload import prepare_upload

# Longer than the longest question and answer together, so the two are always found and read as one piece.
CHUNKING = {"chunk_size": 4000, "chunk_overlap": 0}
TEXT = r"^[^\x00-\x08\x0b\x0c\x0e-\x1f\x7f]*$"


class AnswerText(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=500, pattern=TEXT)
    answer: str = Field(min_length=1, max_length=2000, pattern=TEXT)

    @field_validator("question")
    @classmethod
    def one_line(cls, value):
        return " ".join(value.split())


class EditedAnswer(AnswerText):
    version_no: int = Field(ge=1)  # the version the writer was looking at


def answer_file(body, settings):
    """The answer as a text file, with the checks of any upload. Visitors see its name as the source of a reply, so
    the name never shows a customer's question."""
    content = f"{body.question}\n\n{body.answer}\n".encode()
    upload = prepare_upload(SimpleNamespace(filename="answer.txt", content_type="text/plain", file=io.BytesIO(content)),
                            settings)
    upload.name = "إجابات الفريق" if re.search("[\u0600-\u06ff]", body.answer) else "Team answers"
    return upload


def public(written, version_no, state="preparing"):
    return {"document_id": written.document_id, "version_no": version_no, "question": written.question,
            "answer": written.answer, "state": state}


async def written_answers(session, org_id, condition):
    """(row, public form, when the version in use became searchable) of every written answer that matches."""
    searchable = (select(func.max(ChunkEmbedding.created_at))
        .join(Chunk, and_(Chunk.org_id == ChunkEmbedding.org_id, Chunk.kb_id == ChunkEmbedding.kb_id,
                          Chunk.id == ChunkEmbedding.chunk_id))
        .where(Chunk.org_id == Document.org_id, Chunk.kb_id == Document.kb_id, Chunk.document_id == Document.id,
               Chunk.version_id == Document.active_version_id).correlate(Document).scalar_subquery())
    rows = await session.execute(DocumentRepository.latest_query(org_id)
        .join(WrittenAnswer, and_(WrittenAnswer.org_id == Document.org_id, WrittenAnswer.document_id == Document.id))
        .outerjoin(IngestionJob, and_(IngestionJob.org_id == Document.org_id, IngestionJob.job_type == "INGEST",
                                      IngestionJob.version_id == DocumentVersion.id))
        .add_columns(WrittenAnswer, IngestionJob.state, searchable).where(condition))
    result = []
    for document, version, written, job, searchable_at in rows:
        state = ("ready" if document.active_version_id == version.id
                 else "failed" if job in ("FAILED", "CANCELLED") else "preparing")
        result.append((written, public(written, version.version_no, state), searchable_at))
    return result
