from fastapi import FastAPI,APIRouter
import os
base_router = APIRouter(
    prefix="/api/v1",
    tags=["base"]
)

@base_router.get("/welcome")
async def welocme():
    app_name=os.getenv("APP_NAME")
    app_version=os.getenv("APP_VERSION")
    return {
        "app_name": app_name,
        "app_version": app_version,
        "message": "Welcome to the mini-rag-project API!"
        }