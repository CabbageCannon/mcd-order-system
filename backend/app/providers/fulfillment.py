from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class FulfillmentProvider(ABC):
    @abstractmethod
    async def create_order(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    @abstractmethod
    async def get_order(self, provider_order_no: str) -> dict[str, Any]: ...

    @abstractmethod
    async def cancel_order(self, provider_order_no: str) -> dict[str, Any]: ...


class ManualFulfillmentProvider(FulfillmentProvider):
    """Marker provider: the administrator creates and fulfils MCD orders manually in V0.1."""

    async def create_order(self, payload: dict[str, Any]) -> dict[str, Any]:
        return {"mode": "manual", "payload": payload}

    async def get_order(self, provider_order_no: str) -> dict[str, Any]:
        return {"mode": "manual", "provider_order_no": provider_order_no}

    async def cancel_order(self, provider_order_no: str) -> dict[str, Any]:
        return {"mode": "manual", "provider_order_no": provider_order_no, "cancelled": False}

