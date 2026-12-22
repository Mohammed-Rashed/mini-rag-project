"""EXT-07.B: the questions report for owners and admins."""
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from db.session import get_session
from routes.auth import PrivateValidationRoute, tenant_context
from services.questions_report import QuestionsReport, report_filter

router = APIRouter(prefix="/api/v1/organizations/{org_id}/reports/questions", tags=["reports"],
                   route_class=PrivateValidationRoute)


async def report(response: Response, tenant=Depends(tenant_context), session: AsyncSession = Depends(get_session)):
    response.headers["Cache-Control"] = "no-store"
    return QuestionsReport(session, tenant)


def chosen(since: datetime | None = None, until: datetime | None = None, assistant_id: UUID | None = None):
    return report_filter(since, until, assistant_id)


def listed(items, total, page, page_size, **extra):
    return {"items": items, "page": page, "page_size": page_size, "total": total,
            "total_pages": (total + page_size - 1) // page_size, **extra}


@router.get("")
async def questions_summary(report=Depends(report), chosen=Depends(chosen)):
    return await report.summary(chosen)


@router.get("/unanswered")
async def unanswered_questions(report=Depends(report), chosen=Depends(chosen), page: int = Query(1, ge=1, le=100000),
        page_size: int = Query(10, ge=1, le=50)):
    items, total, questions, limited = await report.unanswered(chosen, page, page_size)
    return listed(items, total, page, page_size, questions=questions, limited=limited)


@router.get("/negative")
async def negative_answers(report=Depends(report), chosen=Depends(chosen), page: int = Query(1, ge=1, le=100000),
        page_size: int = Query(10, ge=1, le=50)):
    items, total = await report.negative(chosen, page, page_size)
    return listed(items, total, page, page_size)
