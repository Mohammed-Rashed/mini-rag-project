"""Load verified source bytes, embed staged chunks and atomically publish a version."""
import hashlib
import tempfile
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid5

from fastapi.concurrency import run_in_threadpool

from controller.ProcessController import ProcessController
from repositories.ingestion_outputs import IngestionFailure, IngestionOutputs
from services.document_parsing import split_content
from services.document_storage import KEY
from services.ingestion_worker import LeaseLost
from services.legacy_files import LegacyFiles
from stores.llm import LLMProviderFactory
from stores.vectordb.providers.PgVectorProvider import _validate_vector
from services.quota_service import QuotaService, QuotaError
from services.usage_meter import UsageMeter, MeteredEmbeddings


class VersionedIngestion:
    def __init__(self, repository, storage, settings, embeddings=None):
        self.outputs = IngestionOutputs(repository)
        self.storage,self.settings,self.embeddings = storage,settings,embeddings

    def legacy_path(self, source, lease):
        if not source.legacy:
            raise IngestionFailure("invalid_source")
        return LegacyFiles._path(self.settings.MIGRATED_FILES_ROOT,source.public_id,source.key)

    @contextmanager
    def open_source(self, source, lease):
        if KEY.fullmatch(source.key):
            prefix = f"{lease.org_id.hex}/{lease.kb_id.hex}/"
            if not source.key.startswith(prefix):
                raise IngestionFailure("invalid_source")
            with self.storage.open(source.key) as stream:
                yield stream
        else:
            with self.legacy_path(source,lease).open("rb") as stream:
                yield stream

    def parse(self, source, lease, size, overlap):
        try:
            with tempfile.TemporaryDirectory(prefix="mini-rag-ingest-") as folder:
                path = Path(folder) / ("source.pdf" if source.key.lower().endswith(".pdf") else "source.txt")
                digest,total = hashlib.sha256(),0
                with self.open_source(source,lease) as stream,path.open("xb") as target:
                    while block := stream.read(65536):
                        total += len(block)
                        if total > self.settings.File_MAX_SIZE*1024*1024:
                            raise IngestionFailure("invalid_source")
                        digest.update(block)
                        target.write(block)
                if digest.hexdigest() != source.checksum:
                    raise IngestionFailure("source_changed")
                loader = ProcessController.get_file_loader(path.name,str(path))
                if loader is None:
                    raise IngestionFailure("invalid_source")
                documents = loader.load()
                if sum(len(doc.page_content) for doc in documents) > self.settings.INGESTION_MAX_CHUNKS*(size-overlap):
                    raise IngestionFailure("invalid_source")
                chunks = split_content(documents,source.key,path.suffix==".pdf",size,overlap)
                if not chunks or len(chunks) > self.settings.INGESTION_MAX_CHUNKS:
                    raise IngestionFailure("invalid_source")
                return chunks
        except IngestionFailure:
            raise
        except FileNotFoundError:
            raise IngestionFailure("source_missing") from None
        except Exception:
            raise IngestionFailure("invalid_source") from None

    def remove(self, source, lease):
        if KEY.fullmatch(source.key):
            if not source.key.startswith(f"{lease.org_id.hex}/{lease.kb_id.hex}/"):
                raise IngestionFailure("invalid_source")
            self.storage.delete(source.key)
        else:
            self.legacy_path(source,lease).unlink(missing_ok=True)

    async def __call__(self, lease):
        if lease.job_type == "DELETE":
            sources = await self.outputs.cleanup_sources(lease)
            if sources is None:
                raise LeaseLost
            for source in sources:
                try:
                    await run_in_threadpool(self.remove,source,lease)
                except Exception:
                    raise IngestionFailure("cleanup_failed") from None
            if not await self.outputs.cleanup_rows(lease):
                raise LeaseLost
            return
        prepared = await self.outputs.prepare(lease,self.settings)
        if prepared is None:
            raise LeaseLost
        source,config,size,overlap = prepared
        chunks = await run_in_threadpool(self.parse,source,lease,size,overlap)
        embeddings = self.embeddings
        if embeddings is None:
            embeddings = LLMProviderFactory(self.settings,max_retries=0).create(config.provider)
        if embeddings is None:
            raise IngestionFailure("embedding_configuration")
        batch_size = self.settings.INGESTION_BATCH_SIZE
        for offset in range(0,len(chunks),batch_size):
            batch = chunks[offset:offset+batch_size]
            rows = [(offset+i+1,chunk.page_content,chunk.metadata) for i,chunk in enumerate(batch)]
            if not await self.outputs.stage(lease,rows):
                raise LeaseLost
            values = {uuid5(lease.version_id,str(order)):text for order,text,_ in rows}
            present = await self.outputs.existing(lease,config.id,list(values))
            missing = {key:text for key,text in values.items() if key not in present}
            if not missing:
                continue
            quota,ticket=None,None
            try:
                delegate=embeddings
                if getattr(self.settings,"USAGE_ENFORCEMENT_ENABLED",False):
                    quota=QuotaService(self.outputs.sessions,self.settings)
                    ticket=await quota.reserve(lease.org_id,{"job":str(lease.job_id)},"ingestion-batch",
                        f"{lease.token}:{offset}",{"version":str(lease.version_id),"chunks":[str(k) for k in missing]},
                        {"version":str(lease.version_id),"config_hash":config.config_hash},rate_scope={"job":str(lease.job_id)})
                    if ticket.replay:
                        raise IngestionFailure("usage_replay_requires_new_lease")
                    delegate=MeteredEmbeddings(embeddings,UsageMeter(ticket),config.provider,config.model,config.dimension)
                vectors=await delegate.aembed_documents(list(missing.values()))
                try:
                    if len(vectors)!=len(missing):
                        raise ValueError
                    for vector in vectors:
                        _validate_vector(vector)
                except (ValueError,TypeError,OverflowError):
                    raise IngestionFailure("invalid_embedding") from None
                records={key:(text,vector) for (key,text),vector in zip(missing.items(),vectors)}
                async def finalize(session):
                    from services.quota_service import scoped
                    await scoped(session,lease.org_id)
                    await ticket.finish({"status":200,"headers":{},"body":{"stored":True}},session=session)
                if not await self.outputs.vectors(lease,config,records,**({"finalize":finalize} if ticket else {})):
                    raise LeaseLost
                if ticket:
                    ticket.completed=True
            except QuotaError as error:
                raise IngestionFailure(error.code) from None
            finally:
                try:
                    if ticket and not ticket.completed:
                        await ticket.fail()
                finally:
                    if quota:
                        await quota.close()
        if not await self.outputs.publish(lease,config,len(chunks)):
            raise LeaseLost
