from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import admin, agent, customer
from app.core.config import settings
from app.core.errors import BusinessError
from app.integrations.mcd_mcp.client import build_mcp_registry


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.mcd_mcp_registry = build_mcp_registry()
    await app.state.mcd_mcp_registry.refresh_health()
    yield


app = FastAPI(title="McDonald's Order Agent", version="0.2.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_url], allow_credentials=False,
    allow_methods=["*"], allow_headers=["*"],
)


@app.exception_handler(BusinessError)
async def business_error_handler(_: Request, error: BusinessError) -> JSONResponse:
    return JSONResponse(status_code=error.status_code, content=error.detail)


@app.get("/health")
def health():
    return {"status": "ok", "providers": {"restaurant": "manual", "catalog": "manual", "fulfillment": "manual"}}


app.include_router(customer.router)
app.include_router(admin.router)
app.include_router(agent.router)
