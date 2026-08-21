from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import admin, agent, conversations, customer
from app.core.config import admin_password_hash_issue, settings
from app.core.errors import BusinessError
from app.integrations.mcd_mcp.client import build_mcp_registry
from app.services.agent_runtime import AgentRunManager

logger = logging.getLogger("mcd_order_agent.config")


@asynccontextmanager
async def lifespan(app: FastAPI):
    summary = settings.safe_summary()
    logger.warning(
        "Configuration summary: admin_username_configured=%s admin_password_source=%s jwt_secret=%s mcd_mcp_token_configured=%s live_creation=%s",
        summary["admin_username_configured"], summary["admin_password_source"],
        "DEFAULT" if summary["jwt_secret_using_default"] else "CUSTOM",
        summary["mcd_mcp_token_configured"], "ENABLED" if summary["live_order_creation"] else "DISABLED",
    )
    if issue := admin_password_hash_issue(settings.admin_password_hash):
        logger.error("ADMIN_PASSWORD_HASH_FORMAT_INVALID: %s", issue)
    app.state.mcd_mcp_registry = build_mcp_registry()
    await app.state.mcd_mcp_registry.refresh_health()
    app.state.agent_run_manager = AgentRunManager(app.state.mcd_mcp_registry)
    yield
    await app.state.agent_run_manager.shutdown()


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
app.include_router(conversations.router)
