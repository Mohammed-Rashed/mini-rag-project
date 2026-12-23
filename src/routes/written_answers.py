"""EXT-07.D: write or edit the answer to a customer's question. It is saved like an uploaded document."""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.exc import IntegrityError

from db.tenant import bind_tenant
from models.relational import WrittenAnswer
from routes.auth import PrivateValidationRoute
from routes.documents import WRITERS, VersionUpload
from routes.projects import require_writable
from services.auth import Role
from services.questions_report import QuestionsReport
from services.written_answers import CHUNKING, AnswerText, EditedAnswer, answer_file, public

router = APIRouter(prefix="/api/v1/organizations/{org_id}", tags=["reports"], route_class=PrivateValidationRoute,
                   dependencies=[Depends(require_writable)])


async def save(upload, kb_id, body, roles, link, document_id=None):
    await upload.session.rollback()  # no open transaction during file checks and storage
    validated = await run_in_threadpool(answer_file, body, upload.settings)

    async def written(document, version):
        return {"written_answer": public(await link(document, version), version.version_no)}
    result = await upload.save(kb_id, validated, roles, document_id=document_id, link=written, chunking=CHUNKING)
    return result["written_answer"]


@router.post("/reports/questions/unanswered/{message_id}/answer", status_code=202)
async def answer_question(message_id: UUID, body: AnswerText, upload: VersionUpload = Depends()):
    session = upload.session
    kb_id, digest = await QuestionsReport(session, upload.tenant).asked(message_id)  # owners and admins

    async def link(document, _version):
        answer = WrittenAnswer(document_id=document.id, org_id=document.org_id, kb_id=kb_id, question_digest=digest,
                               question=body.question, answer=body.answer)
        session.add(answer)
        try:
            await session.flush()
        except IntegrityError:
            raise HTTPException(status_code=409, detail="Already answered") from None
        return answer
    return await save(upload, kb_id, body, (Role.OWNER, Role.ADMIN), link)


@router.put("/documents/{document_id}/answer", status_code=202)
async def edit_answer(document_id: UUID, body: EditedAnswer, upload: VersionUpload = Depends()):
    session, tenant = upload.session, upload.tenant.require(*WRITERS)
    await bind_tenant(session, tenant)
    answer = await session.get(WrittenAnswer, document_id)
    if answer is None:
        raise HTTPException(status_code=404, detail="Answer not found")

    async def link(_document, version):
        if version.version_no != body.version_no + 1:
            raise HTTPException(status_code=409, detail="The answer has changed")
        answer = await session.get(WrittenAnswer, document_id)
        answer.question, answer.answer = body.question, body.answer
        await session.flush()
        return answer
    return await save(upload, answer.kb_id, body, WRITERS, link, document_id)
