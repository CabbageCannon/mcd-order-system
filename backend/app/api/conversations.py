from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import require_admin
from app.db.session import SessionLocal, get_db
from app.models import AgentEvent, AgentRun
from app.schemas import ConversationAction, ConversationCreate, ConversationMessageCreate
from app.services.conversations import ConversationService, conversation_summary, event_payload, json_ready

router = APIRouter(prefix="/api/admin/conversations", tags=["conversations"])


def conversation_service(db: Session, request: Request) -> ConversationService:
    return ConversationService(db, request.app.state.mcd_mcp_registry.client, request.app.state.agent_run_manager)


@router.post("")
def create_conversation(body: ConversationCreate, request: Request, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    return conversation_service(db, request).payload(conversation_service(db, request).create_session(body.title))


@router.get("")
def list_conversations(request: Request, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    service = conversation_service(db, request)
    return [conversation_summary(session) for session in service.list_sessions()]


@router.get("/{conversation_id}")
def get_conversation(conversation_id: int, request: Request, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    service = conversation_service(db, request)
    return service.payload(service.get_session(conversation_id))


@router.post("/{conversation_id}/messages")
async def post_message(conversation_id: int, body: ConversationMessageCreate, request: Request, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    return await conversation_service(db, request).post_message(conversation_id, body)


@router.post("/{conversation_id}/actions")
def post_action(conversation_id: int, body: ConversationAction, request: Request, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    return conversation_service(db, request).submit_action(conversation_id, body)


@router.get("/{conversation_id}/events")
async def stream_events(
    conversation_id: int,
    _: str = Depends(require_admin),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    after: int = Query(default=0, ge=0),
    once: bool = Query(default=False),
):
    start_after = _last_event_id(last_event_id) or after

    async def generate():
        cursor = start_after
        while True:
            events = _events_after(conversation_id, cursor)
            for event in events:
                cursor = event.id
                data = json.dumps(event_payload(event), ensure_ascii=False, default=json_ready)
                yield f"id: {event.id}\nevent: {event.event_type}\ndata: {data}\n\n"
            if once:
                break
            yield ": heartbeat\n\n"
            await asyncio.sleep(0.5)

    return StreamingResponse(generate(), media_type="text/event-stream")


def _last_event_id(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _events_after(conversation_id: int, event_id: int) -> list[AgentEvent]:
    db = SessionLocal()
    try:
        return db.scalars(
            select(AgentEvent)
            .join(AgentRun, AgentRun.id == AgentEvent.run_id)
            .where(AgentRun.conversation_id == conversation_id, AgentEvent.id > event_id)
            .order_by(AgentEvent.id)
        ).all()
    finally:
        db.close()
