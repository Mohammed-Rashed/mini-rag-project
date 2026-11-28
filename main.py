from fastapi import FastAPI
from dotenv import load_dotenv

load_dotenv(".env")  
from routes import base


app = FastAPI(title="mini-rag-project", version="0.1.0")
app.include_router(base.base_router)

