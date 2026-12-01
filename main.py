from fastapi import FastAPI
from routes import base,data

from helpers.config import get_settings
from motor.motor_asyncio import AsyncIOMotorClient

app = FastAPI(title="mini-rag-project", version="0.1.0")
@app.on_event("startup")
async def startup_db_client():
    settings=get_settings()
    app.mongo_conn=AsyncIOMotorClient(settings.MONGO_URL)
    app.db_client=app.mongo_conn[settings.MONGO_DB_NAME]

@app.on_event("shutdown")
async def shutdown_db_client():
    await app.mongo_conn.close()

async def shutdown_db_client():


    app.include_router(base.base_router)
    app.include_router(data.data_router)

