"""Durable job state, fenced leases and an at-least-once SQL outbox."""
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert

from models.relational import (
    Document, DocumentVersion, IngestionJob, KnowledgeBase, Organization, OutboxEvent,
)

TERMINAL = ("COMPLETED", "FAILED", "CANCELLED")


@dataclass(frozen=True)
class JobLease:
    job_id: UUID
    org_id: UUID
    kb_id: UUID
    document_id: UUID
    version_id: UUID
    token: UUID
    storage_key: str
    checksum: str
    attempt: int
    job_type: str = "INGEST"


@dataclass(frozen=True)
class Delivery:
    event_id: UUID
    job_id: UUID
    token: UUID
    attempt: int


async def create_ingestion(session, document, version, *, job_type="INGEST"):
    # One job per version, with a tenant-local idempotency key. This happens in
    # the upload transaction, together with document/version and the outbox event.
    job = await session.scalar(insert(IngestionJob).values(
        org_id=document.org_id, kb_id=document.kb_id, document_id=document.id,
        version_id=version.id, job_type=job_type, idempotency_key=job_type.lower()+":" + str(version.id),
    ).on_conflict_do_nothing(index_elements=["version_id", "job_type"]).returning(IngestionJob))
    if job is None:
        job = await session.scalar(select(IngestionJob).where(
            IngestionJob.org_id == document.org_id, IngestionJob.version_id == version.id,
            IngestionJob.job_type == job_type,
        ))
    await session.execute(insert(OutboxEvent).values(org_id=document.org_id, job_id=job.id)
                          .on_conflict_do_nothing(index_elements=["job_id"]))
    return job


async def jobs_for_versions(session, org_id, version_ids):
    return (await session.scalars(select(IngestionJob).where(
        IngestionJob.org_id == org_id, IngestionJob.version_id.in_(version_ids),
    ))).all()


class IngestionRepository:
    def __init__(self, sessions, *, lease_seconds=60, max_attempts=5, retry_seconds=5):
        self.sessions = sessions
        self.lease_seconds = lease_seconds
        self.max_attempts = max_attempts
        self.retry_seconds = retry_seconds

    async def reserve_deliveries(self, limit=20):
        async with self.sessions.begin() as session:
            now = await session.scalar(select(func.clock_timestamp()))
            query = (
                select(OutboxEvent)
                .join(IngestionJob, and_(IngestionJob.org_id == OutboxEvent.org_id,
                                        IngestionJob.id == OutboxEvent.job_id))
                .where(
                    IngestionJob.state.not_in(TERMINAL), IngestionJob.next_attempt_at <= now,
                    or_(IngestionJob.state != "PROCESSING", IngestionJob.lease_until <= now),
                    OutboxEvent.available_at <= now,
                    or_(OutboxEvent.lease_until.is_(None), OutboxEvent.lease_until <= now),
                )
                .order_by(OutboxEvent.available_at, OutboxEvent.id)
                .limit(limit).with_for_update(skip_locked=True, of=OutboxEvent)
            )
            result = []
            for event in await session.scalars(query):
                event.lease_token = uuid4()
                event.lease_until = now + timedelta(seconds=self.lease_seconds)
                event.attempts += 1
                result.append(Delivery(event.id, event.job_id, event.lease_token, event.attempts))
            return result

    async def delivered(self, delivery, *, success, replay_seconds=60):
        async with self.sessions.begin() as session:
            event = await session.scalar(select(OutboxEvent).where(
                OutboxEvent.id == delivery.event_id, OutboxEvent.lease_token == delivery.token,
            ).with_for_update())
            now = await session.scalar(select(func.clock_timestamp()))
            if event is None or event.lease_until is None or event.lease_until <= now:
                return False
            if success:
                event.dispatched_at = now
                event.error_code = None
                event.available_at = now + timedelta(seconds=replay_seconds)
            else:
                event.error_code = "queue_unavailable"
                delay = min(self.retry_seconds * 2**min(event.attempts-1, 6), 300)
                event.available_at = now + timedelta(seconds=delay)
            event.lease_until = event.lease_token = None
            return True

    async def claim(self, job_id):
        async with self.sessions.begin() as session:
            now = await session.scalar(select(func.clock_timestamp()))
            job = await session.scalar(select(IngestionJob).where(IngestionJob.id == job_id)
                                       .with_for_update(skip_locked=True))
            if (job is None or job.state in TERMINAL or job.next_attempt_at > now
                    or (job.state == "PROCESSING" and job.lease_until and job.lease_until > now)):
                return None
            # Scope is taken from the durable job and its composite FK, never the message.
            kb = await session.scalar(select(KnowledgeBase).where(
                KnowledgeBase.org_id == job.org_id, KnowledgeBase.id == job.kb_id,
            ).with_for_update())
            document = await session.scalar(select(Document).where(
                Document.org_id == job.org_id, Document.kb_id == job.kb_id,
                Document.id == job.document_id,
            ).with_for_update())
            version = await session.scalar(select(DocumentVersion).where(
                DocumentVersion.org_id == job.org_id, DocumentVersion.kb_id == job.kb_id,
                DocumentVersion.document_id == job.document_id, DocumentVersion.id == job.version_id,
            ).with_for_update())
            org = await session.get(Organization, job.org_id)
            deleting = job.job_type == "DELETE"
            if (org is None or kb is None or document is None or version is None
                    or (not deleting and (org.status != "ACTIVE" or kb.status != "ACTIVE"
                                          or document.status in ("DELETING", "DELETED")))):
                job.state, job.error_code = "CANCELLED", "scope_unavailable"
                job.lease_until = job.lease_token = None
                return None
            if (deleting and document.status == "DELETED") or (
                    not deleting and version.state == "READY" and document.active_version_id == version.id):
                # Publication committed before a worker lost its completion acknowledgement.
                job.state, job.error_code = "COMPLETED", None
                job.lease_until = job.lease_token = None
                return None
            if job.attempts >= self.max_attempts:
                job.state, job.error_code = "FAILED", "attempts_exhausted"
                if not deleting:
                    version.state = "FAILED"
                    if document.active_version_id is None:
                        document.status = "FAILED"
                job.lease_until = job.lease_token = None
                return None
            job.attempts += 1
            job.state, job.error_code = "PROCESSING", None
            job.lease_token = uuid4()
            now = await session.scalar(select(func.clock_timestamp()))
            job.lease_until = now + timedelta(seconds=self.lease_seconds)
            if not deleting:
                version.state = "PROCESSING"
                if document.active_version_id is None:
                    document.status = "PROCESSING"
            return JobLease(job.id, job.org_id, job.kb_id, job.document_id, job.version_id,
                            job.lease_token, version.storage_key, version.checksum, job.attempts, job.job_type)

    async def locked_lease(self, session, lease):
        # Processors use this inside each output/publication transaction. An old
        # worker cannot commit after a replacement has claimed the job.
        job = await session.scalar(select(IngestionJob).where(
            IngestionJob.id == lease.job_id, IngestionJob.org_id == lease.org_id,
            IngestionJob.kb_id == lease.kb_id, IngestionJob.document_id == lease.document_id,
            IngestionJob.version_id == lease.version_id, IngestionJob.lease_token == lease.token,
            IngestionJob.state == "PROCESSING",
        ).with_for_update())
        now = await session.scalar(select(func.clock_timestamp()))
        if job is None or job.lease_until is None or job.lease_until <= now:
            return None
        return job

    async def heartbeat(self, lease):
        async with self.sessions.begin() as session:
            job = await self.locked_lease(session, lease)
            if job is None:
                return False
            now = await session.scalar(select(func.clock_timestamp()))
            job.lease_until = now + timedelta(seconds=self.lease_seconds)
            return True

    async def finish(self, lease, *, error_code=None):
        async with self.sessions.begin() as session:
            job = await self.locked_lease(session, lease)
            if job is None:
                completed = await session.scalar(select(IngestionJob.id).where(
                    IngestionJob.id == lease.job_id, IngestionJob.org_id == lease.org_id,
                    IngestionJob.version_id == lease.version_id, IngestionJob.state == "COMPLETED"))
                return "COMPLETED" if completed else False
            document = await session.scalar(select(Document).where(
                Document.org_id == lease.org_id, Document.kb_id == lease.kb_id,
                Document.id == lease.document_id,
            ).with_for_update())
            version = await session.scalar(select(DocumentVersion).where(
                DocumentVersion.org_id == lease.org_id, DocumentVersion.kb_id == lease.kb_id,
                DocumentVersion.document_id == lease.document_id, DocumentVersion.id == lease.version_id,
            ).with_for_update())
            deleting = job.job_type == "DELETE"
            if (deleting and document.status == "DELETED") or (
                    not deleting and version.state == "READY" and document.active_version_id == version.id):
                error_code = None
            elif not deleting and document.status in ("DELETING", "DELETED"):
                job.state, job.error_code = "CANCELLED", "scope_unavailable"
                job.lease_until = job.lease_token = None
                return False
            elif error_code is None:
                error_code = "publication_incomplete"
            if error_code is None:
                job.state, job.error_code = "COMPLETED", None
            else:
                # Persist only a controlled reason code, never provider exception text.
                job.state = "FAILED" if job.attempts >= self.max_attempts else "RETRY_WAIT"
                job.error_code = error_code
                now = await session.scalar(select(func.clock_timestamp()))
                delay = min(self.retry_seconds * 2**min(job.attempts-1, 6), 300)
                job.next_attempt_at = now + timedelta(seconds=delay)
                if not deleting:
                    version.state = job.state
                    if document.active_version_id is None:
                        document.status = job.state
            job.lease_until = job.lease_token = None
            return job.state
