from fastapi import FastAPI
from routes import base,data,nlp

from helpers.config import get_settings
from motor.motor_asyncio import AsyncIOMotorClient
from stores.llm import LLMProviderFactory
from stores.vectordb import VectorDBProviderFactory

app = FastAPI(title="mini-rag-project", version="0.1.0")

@app.on_event("startup")
async def startup_db_client():
    settings=get_settings()
    app.mongo_conn=AsyncIOMotorClient(settings.MONGO_URL)
    app.db_client=app.mongo_conn[settings.MONGO_DB_NAME]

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

    # vector DB client (backend chosen by VECTOR_DB_BACKEND)
    app.vectordb_client = VectorDBProviderFactory(settings).create(provider=settings.VECTOR_DB_BACKEND)
    if app.vectordb_client is None:
        raise ValueError(f"Could not create vector DB client for backend '{settings.VECTOR_DB_BACKEND}'")
    app.vectordb_client.connect()

@app.on_event("shutdown")
async def shutdown_db_client():
    app.mongo_conn.close()
    app.vectordb_client.disconnect()

app.include_router(base.base_router)
app.include_router(data.data_router)
app.include_router(nlp.nlp_router)

