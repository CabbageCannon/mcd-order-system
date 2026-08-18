from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import admin, customer
from app.core.config import settings
from app.core.errors import BusinessError

app = FastAPI(title="麦当劳代下单系统 V0.1", version="0.1.0")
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

