from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient

from db.session import postgres_lifespan
from helpers.config import Settings, get_settings
from routes import answers, api_keys, assistants, assistant_tools, auth, base, chat, companies, conversations, credentials, data, documents, health, history, inbox, invitations, knowledge_bases, nlp, playground, reports, support_settings, tools, usage, verification, whatsapp, widget, widgets, written_answers
from services.mongo_catalog import MongoCatalog
from services.staging_index import StagingIndex
from services.postgres_catalog import LEGACY_ORG_ID, PostgresCatalog
from services.cache_service import CacheService
from stores.cache import CacheProviderFactory
from stores.llm import LLMProviderFactory
from stores.vectordb import VectorDBProviderFactory


def configure_llm_clients(app: FastAPI, settings: Settings):
    llm_provider_factory = LLMProviderFactory(settings)

    # generation client
    app.generation_client = llm_provider_factory.create(
        provider=settings.GENERATION_BACKEND, for_generation=True
    )
    if app.generation_client is None:
        raise ValueError(f"Could not create generation client for backend '{settings.GENERATION_BACKEND}'")

    # embedding client
    app.embedding_client = llm_provider_factory.create(provider=settings.EMBEDDING_BACKEND)
    if app.embedding_client is None:
        raise ValueError(f"Could not create embedding client for backend '{settings.EMBEDDING_BACKEND}'")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    rollback = settings.MIGRATION_READ_ONLY and settings.DB_BACKEND == "MONGODB"
    async with postgres_lifespan(app, None if rollback else settings.DATABASE_URL), AsyncExitStack() as cleanup:
        app.state.legacy_rollback = rollback
        cleanup.callback(delattr, app.state, "legacy_rollback")
        app.state.migration_legacy_routes = settings.MIGRATION_LEGACY_ROUTES
        cleanup.callback(delattr, app.state, "migration_legacy_routes")
        app.state.migration_read_only = settings.MIGRATION_READ_ONLY
        cleanup.callback(delattr, app.state, "migration_read_only")
        app.state.registration_open = settings.REGISTRATION_OPEN
        cleanup.callback(delattr, app.state, "registration_open")
        app.state.platform_company = settings.PLATFORM_COMPANY
        cleanup.callback(delattr, app.state, "platform_company")
        app.state.usage_settings=settings
        cleanup.callback(delattr,app.state,"usage_settings")
        app.state.embedding_cache = CacheService(
            CacheProviderFactory(settings).create(),
            wait_seconds=getattr(settings, "CACHE_SINGLEFLIGHT_WAIT_SECONDS", 1),
        )
        cleanup.callback(delattr, app.state, "embedding_cache")
        cleanup.push_async_callback(app.state.embedding_cache.close)
        if settings.DB_BACKEND == "POSTGRES":
            catalog = PostgresCatalog(app.state.postgres_sessions, LEGACY_ORG_ID,
                                      active_config_id=settings.MIGRATION_EMBEDDING_CONFIG_ID)
            await catalog.check_organization()
            app.state.catalog = catalog
        else:
            app.mongo_conn = AsyncIOMotorClient(settings.MONGO_URL)
            cleanup.callback(app.mongo_conn.close)
            app.db_client = app.mongo_conn[settings.MONGO_DB_NAME]
            app.state.catalog = MongoCatalog(app.db_client)
            cleanup.callback(delattr, app, "db_client")
            cleanup.callback(delattr, app, "mongo_conn")
        cleanup.callback(delattr, app.state, "catalog")
        configure_llm_clients(app, settings)

        if settings.VECTOR_DB_BACKEND == "PGVECTOR":
            # The adapter is scoped to a verified KB on each request, never global.
            index = StagingIndex(app.state.postgres_sessions, LEGACY_ORG_ID, settings)
            await index.start()
            app.state.staging_index = index
            cleanup.callback(delattr, app.state, "staging_index")
        else:
            app.vectordb_client = VectorDBProviderFactory(settings).create(provider=settings.VECTOR_DB_BACKEND)
            if app.vectordb_client is None:
                raise ValueError(f"Could not create vector DB client for backend '{settings.VECTOR_DB_BACKEND}'")
            cleanup.callback(delattr, app, "vectordb_client")
            cleanup.callback(app.vectordb_client.disconnect)
            app.vectordb_client.connect()
        yield


app = FastAPI(title="mini-rag-project", version="0.1.0", lifespan=lifespan)
app.include_router(health.health_router)
app.include_router(base.base_router)
app.include_router(data.data_router)
app.include_router(nlp.nlp_router)

app.include_router(auth.router)
app.include_router(invitations.router)
app.include_router(companies.router)
app.include_router(assistants.router)
app.include_router(assistant_tools.router)
app.include_router(tools.router)
app.include_router(credentials.router)
app.include_router(whatsapp.router)
app.include_router(whatsapp.webhook_router)
app.include_router(verification.router)
app.include_router(verification.chat_router)
app.include_router(api_keys.router)
app.include_router(usage.router)
app.include_router(chat.router)
app.include_router(playground.router)
app.include_router(widget.router)
app.include_router(widgets.router)
app.include_router(conversations.router)
app.include_router(history.router)
app.include_router(reports.router)
app.include_router(written_answers.router)
app.include_router(inbox.router)
app.include_router(support_settings.router)
app.include_router(knowledge_bases.router)
app.include_router(documents.router)
app.include_router(answers.router)
