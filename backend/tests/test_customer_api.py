from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api import customer
from app.db.session import get_db
from app.main import app
from app.models import ProductVariant
from app.providers.catalog import ManualCatalogProvider
from app.providers.restaurant import ManualRestaurantProvider
from app.services.orders import OrderService


def test_submit_schema_rejects_variant_override(db):
    def override_db():
        yield db

    app.dependency_overrides[customer.get_db] = override_db
    try:
        variant = db.scalar(select(ProductVariant).where(ProductVariant.variant_code == "V1"))
        order = OrderService(db, ManualRestaurantProvider(db), ManualCatalogProvider(db)).create_order("XY999", variant.id, "", "admin")
        client = TestClient(app)
        response = client.post(
            f"/api/orders/public/{order.public_token}/submit",
            json={"store_code": "A", "customizations": {"drink_ice": "less"}, "product_variant_id": 9999},
        )
        assert response.status_code == 422
        assert db.get(type(order), order.id).product_variant_id == variant.id
    finally:
        app.dependency_overrides.clear()

