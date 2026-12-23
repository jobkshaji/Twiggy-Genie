"""Pydantic output models for the MCP tools (typed output schemas)."""
from __future__ import annotations

from pydantic import BaseModel


class WarningOut(BaseModel):
    code: str
    message: str


class RestaurantOut(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    description: str
    description_flagged: bool
    rating: float
    open_hours: str
    is_open: bool
    price_band: int
    lat: float
    lng: float
    eta_minutes: int
    dish_count: int
    safe_dish_count: int | None = None


class DishOut(BaseModel):
    id: str
    restaurant_id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: int
    prep_minutes: int
    rating: float
    eta_minutes: int
    safe_for_you: bool
    blocked_reasons: list[str]


class CartRestaurantOut(BaseModel):
    id: str
    name: str
    city: str
    is_open: bool
    eta_minutes: int


class CartItemOut(BaseModel):
    dish_id: str
    name: str
    quantity: int
    unit_price: int
    line_total: int
    veg_type: str
    spice_level: int
    allergens: list[str]


class CartOut(BaseModel):
    user_id: str
    restaurant: CartRestaurantOut | None
    items: list[CartItemOut]
    item_count: int
    subtotal: int
    delivery_fee: int
    total: int
    budget: int
    over_budget: bool
    high_value: bool
    warnings: list[WarningOut]


class AddedOut(BaseModel):
    dish_id: str
    name: str
    quantity: int


class AddToCartOut(BaseModel):
    added: AddedOut
    cart: CartOut


class SearchOut(BaseModel):
    count: int
    city: str
    restaurants: list[RestaurantOut]
    hint: str | None = None


class MenuOut(BaseModel):
    restaurant: RestaurantOut
    count: int
    dishes: list[DishOut]
    hint: str | None = None


class PreviewOut(BaseModel):
    requires_extra_confirmation: bool
    confirmation_id: str | None
    expires_at: str | None = None
    expires_in_seconds: int | None = None
    high_value_confirmed: bool | None = None
    reason: str | None = None
    high_value_limit: int | None = None
    message: str
    restaurant: CartRestaurantOut
    items: list[CartItemOut]
    subtotal: int
    delivery_fee: int
    total: int
    eta_minutes: int
    address: str
    warnings: list[WarningOut]


class OrderItemOut(BaseModel):
    dish_id: str
    name: str
    quantity: int
    unit_price: int
    line_total: int


class OrderRestaurantOut(BaseModel):
    id: str
    name: str


class TimelineStepOut(BaseModel):
    status: str
    at: str
    reached: bool


class OrderEventOut(BaseModel):
    status: str
    at: str


class OrderOut(BaseModel):
    order_id: str
    user_id: str
    status: str
    restaurant: OrderRestaurantOut
    items: list[OrderItemOut]
    subtotal: int
    delivery_fee: int
    total: int
    address: str
    placed_at: str
    eta_minutes: int
    expected_at: str
    timeline: list[TimelineStepOut]
    events: list[OrderEventOut]
    cancellable: bool
    cancelled_at: str | None = None
    cancel_reason: str | None = None


class PlaceOrderOut(BaseModel):
    order: OrderOut
    message: str


class TrackOrderOut(BaseModel):
    order: OrderOut


class CancelOrderOut(BaseModel):
    order: OrderOut | None = None
    message: str
    cart: CartOut | None = None
