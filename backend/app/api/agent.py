from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import BusinessError
from app.core.security import require_admin
from app.db.session import get_db
from app.integrations.mcd_mcp.client import McpRegistry
from app.models import AgentStatus, BusinessOrder
from app.schemas import AgentCandidateSelection, AgentConfigurationSelection, AgentCreateConfirmation, AgentOrderCreate, ProfitGuardOverride
from app.services.agent_orders import AgentOrderService

router = APIRouter(prefix="/api/admin", tags=["order-agent"])


def registry(request: Request) -> McpRegistry:
    return request.app.state.mcd_mcp_registry


def service(db: Session, request: Request) -> AgentOrderService:
    return AgentOrderService(db, registry(request).client)


@router.get("/mcp/status")
def mcp_status(request: Request, _: str = Depends(require_admin)):
    """Return cached startup/manual-refresh health without creating an MCP session."""
    health = registry(request).health
    return {
        "connected": health.connected,
        "error": health.error,
        "checked_at": health.checked_at,
        "tools": [{"name": tool.name, "description": tool.description} for tool in health.tools],
    }


@router.post("/mcp/refresh")
async def refresh_mcp_status(request: Request, _: str = Depends(require_admin)):
    """Explicit administrator action; this is the only HTTP health refresh."""
    health = await registry(request).refresh_health()
    return {
        "connected": health.connected,
        "error": health.error,
        "checked_at": health.checked_at,
        "tools": [{"name": tool.name, "description": tool.description} for tool in health.tools],
    }


@router.get("/agent/orders")
def list_agent_orders(request: Request, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    order_service = service(db, request)
    orders = db.scalars(select(BusinessOrder).where(BusinessOrder.agent_status != AgentStatus.LEGACY.value).order_by(BusinessOrder.created_at.desc())).all()
    return [order_service.admin_payload(order, include_pay_url=False) for order in orders]


@router.post("/agent/orders")
async def create_agent_order(body: AgentOrderCreate, request: Request, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    order_service = service(db, request)
    order = order_service.create_agent_order(body.xianyu_order_no, body.xianyu_sale_price, body.raw_customer_request, body.product_variant_id)
    order = await order_service.run(order.id)
    return order_service.admin_payload(order)


@router.get("/agent/orders/{order_id}")
def get_agent_order(order_id: int, request: Request, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    order_service = service(db, request)
    return order_service.admin_payload(order_service._order(order_id))


@router.post("/agent/orders/{order_id}/select-store")
async def select_store(order_id: int, body: AgentCandidateSelection, request: Request, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    order_service = service(db, request)
    return order_service.admin_payload(await order_service.select_store(order_id, body.candidate_id))


@router.post("/agent/orders/{order_id}/select-meal")
async def select_meal(order_id: int, body: AgentCandidateSelection, request: Request, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    order_service = service(db, request)
    return order_service.admin_payload(await order_service.select_meal(order_id, body.candidate_id))


@router.post("/agent/orders/{order_id}/select-configuration")
async def select_configuration(order_id: int, body: AgentConfigurationSelection, request: Request, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    order_service = service(db, request)
    selections = [item.model_dump() for item in body.selections]
    return order_service.admin_payload(await order_service.select_configuration(order_id, selections))


@router.post("/agent/orders/{order_id}/override-profit-guard")
def override_profit_guard(order_id: int, body: ProfitGuardOverride, request: Request, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    order_service = service(db, request)
    return order_service.admin_payload(order_service.override_profit_guard(order_id, body.confirm_profit_guard_override))


@router.post("/agent/orders/{order_id}/create")
async def create_mcd_order(order_id: int, body: AgentCreateConfirmation, request: Request, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    order_service = service(db, request)
    return order_service.admin_payload(await order_service.create_order(order_id, body.confirm_create_order))


@router.post("/agent/orders/{order_id}/query")
async def query_mcd_order(order_id: int, request: Request, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    order_service = service(db, request)
    return order_service.admin_payload(await order_service.query_order(order_id))


@router.get("/agent/orders/{order_id}/recent-provider-orders")
async def list_recent_provider_orders(order_id: int, request: Request, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    order_service = service(db, request)
    return await order_service.list_recent_provider_orders(order_id)
