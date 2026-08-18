from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.providers.catalog import ManualCatalogProvider
from app.providers.restaurant import ManualRestaurantProvider
from app.schemas import CustomerSubmit
from app.services.orders import OrderService

router = APIRouter(prefix="/api/orders/public", tags=["customer"])


def service(db: Session) -> OrderService:
    return OrderService(db, ManualRestaurantProvider(db), ManualCatalogProvider(db))


def public_order_payload(order) -> dict:
    return {
        "public_token": order.public_token, "xianyu_order_no": order.xianyu_order_no,
        "status": order.status, "product": order.product_snapshot,
        "sale_price": order.sale_price_snapshot, "store": order.store_snapshot,
        "customizations": order.customization_snapshot, "mcd_order_no": order.mcd_order_no,
        "pickup_code": order.pickup_code, "customer_note": order.customer_note,
        "submitted_at": order.submitted_at, "fulfilled_at": order.fulfilled_at,
    }


@router.get("/{token}")
def get_order(token: str, db: Session = Depends(get_db)):
    return public_order_payload(service(db).get_public_order(token))


@router.get("/{token}/restaurants/nearby")
async def nearby_restaurants(
    token: str, latitude: float = Query(ge=-90, le=90), longitude: float = Query(ge=-180, le=180), db: Session = Depends(get_db)
):
    service(db).get_public_order(token)
    return await ManualRestaurantProvider(db).get_nearby_restaurants(latitude, longitude)


@router.get("/{token}/restaurants/search")
async def search_restaurants(token: str, q: str = Query(min_length=1, max_length=100), db: Session = Depends(get_db)):
    service(db).get_public_order(token)
    return await ManualRestaurantProvider(db).search_restaurants(q.strip())


@router.get("/{token}/restaurants/{store_code}/availability")
async def check_availability(token: str, store_code: str, db: Session = Depends(get_db)):
    return await service(db).availability(token, store_code)


@router.get("/{token}/restaurants/{store_code}/customizations")
async def get_customizations(token: str, store_code: str, db: Session = Depends(get_db)):
    return await service(db).customizations(token, store_code)


@router.post("/{token}/submit")
async def submit_order(token: str, body: CustomerSubmit, db: Session = Depends(get_db)):
    return public_order_payload(await service(db).submit_order(token, body.store_code, body.customizations, body.customer_note))

