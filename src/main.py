from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient

from db.session import postgres_lifespan
from helpers.config import Settings, get_settings
from routes import base, data, health, nlp
from services.mongo_catalog import MongoCatalog
from services.postgres_catalog import LEGACY_ORG_ID, PostgresCatalog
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
    app.generation_client.set_generation_model(modal_id=settings.GENERATION_MODEL_ID)

    # embedding client
    app.embedding_client = llm_provider_factory.create(provider=settings.EMBEDDING_BACKEND)
    if app.embedding_client is None:
        raise ValueError(f"Could not create embedding client for backend '{settings.EMBEDDING_BACKEND}'")
    app.embedding_client.set_embedding_model(modal_id=settings.EMBEDDING_MODEL_ID,
                                             embedding_size=settings.EMBEDDING_MODEL_SIZE)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    async with postgres_lifespan(app, settings.DATABASE_URL), AsyncExitStack() as cleanup:
        if settings.DB_BACKEND == "POSTGRES":
            catalog = PostgresCatalog(app.state.postgres_sessions, LEGACY_ORG_ID)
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

        app.vectordb_client = VectorDBProviderFactory(settings).create(provider=settings.VECTOR_DB_BACKEND)
        if app.vectordb_client is None:
            raise ValueError(f"Could not create vector DB client for backend '{settings.VECTOR_DB_BACKEND}'")
        cleanup.callback(app.vectordb_client.disconnect)
        app.vectordb_client.connect()
        yield


app = FastAPI(title="mini-rag-project", version="0.1.0", lifespan=lifespan)
app.include_router(health.health_router)
app.include_router(base.base_router)
app.include_router(data.data_router)
app.include_router(nlp.nlp_router)

