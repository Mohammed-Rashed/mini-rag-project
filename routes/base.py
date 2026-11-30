from fastapi import FastAPI,APIRouter,Depends
from helpers.config import get_settings,Settings
base_router = APIRouter(
    prefix="/api/v1",
    tags=["base"]
)

@base_router.get("/welcome")
async def welocme(app_settings:Settings=Depends(get_settings)):
    app_name = app_settings.App_name
    app_version = app_settings.App_version
    return {
        "app_name": app_name,
        "app_version": app_version,
        "message": "Welcome to the mini-rag-project API!"
        }
