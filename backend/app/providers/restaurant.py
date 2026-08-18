from __future__ import annotations

from abc import ABC, abstractmethod
from math import asin, cos, radians, sin, sqrt

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Restaurant


def distance_in_meters(latitude: float, longitude: float, restaurant: Restaurant) -> int:
    radius = 6_371_000
    d_lat, d_lon = radians(restaurant.latitude - latitude), radians(restaurant.longitude - longitude)
    value = sin(d_lat / 2) ** 2 + cos(radians(latitude)) * cos(radians(restaurant.latitude)) * sin(d_lon / 2) ** 2
    return round(2 * radius * asin(sqrt(value)))


class RestaurantProvider(ABC):
    @abstractmethod
    async def get_nearby_restaurants(self, latitude: float, longitude: float) -> list[dict]: ...

    @abstractmethod
    async def search_restaurants(self, keyword: str) -> list[dict]: ...

    @abstractmethod
    async def get_restaurant(self, store_code: str) -> dict | None: ...


class ManualRestaurantProvider(RestaurantProvider):
    def __init__(self, db: Session) -> None:
        self.db = db

    @staticmethod
    def serialize(restaurant: Restaurant, distance: int | None = None) -> dict:
        return {
            "store_code": restaurant.store_code, "name": restaurant.name, "address": restaurant.address,
            "latitude": restaurant.latitude, "longitude": restaurant.longitude, "distance": distance,
            "is_open": restaurant.is_open, "business_hours": restaurant.business_hours, "provider": restaurant.provider,
        }

    async def get_nearby_restaurants(self, latitude: float, longitude: float) -> list[dict]:
        restaurants = self.db.scalars(select(Restaurant)).all()
        result = [self.serialize(item, distance_in_meters(latitude, longitude, item)) for item in restaurants]
        return sorted(result, key=lambda item: item["distance"] or 0)

    async def search_restaurants(self, keyword: str) -> list[dict]:
        statement = select(Restaurant).where((Restaurant.name.ilike(f"%{keyword}%")) | (Restaurant.address.ilike(f"%{keyword}%")))
        return [self.serialize(item) for item in self.db.scalars(statement).all()]

    async def get_restaurant(self, store_code: str) -> dict | None:
        restaurant = self.db.scalar(select(Restaurant).where(Restaurant.store_code == store_code))
        return self.serialize(restaurant) if restaurant else None

