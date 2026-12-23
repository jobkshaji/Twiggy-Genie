"""Twiggy commerce core: seed data, ETA, guardrails, cart, confirmations, orders, simulator."""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from . import config
from .config import CITY_CENTERS, DELIVERY_FEE, HIGH_VALUE_LIMIT, MAX_CART_QTY, SIM, TRAVEL_SPEED_KMH
from .db import db, now_iso, save
from .sanitize import sanitize_description
from .semantics import semantic_match, semantic_text_match


class CommerceError(Exception):
    def __init__(self, code: str, message: str, status: int = 400, details: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.details = details


# ---------------------------------------------------------------------------
# Seed data (loaded once)
# ---------------------------------------------------------------------------

def _read_seed(name: str) -> list[dict]:
    return json.loads((config.SEED_DIR / name).read_text(encoding="utf-8"))


RESTAURANTS: list[dict] = _read_seed("restaurants.json")
DISHES: list[dict] = _read_seed("dishes.json")
RESTAURANT_BY_ID: dict[str, dict] = {r["id"]: r for r in RESTAURANTS}
DISH_BY_ID: dict[str, dict] = {d["id"]: d for d in DISHES}
DISHES_BY_RESTAURANT: dict[str, list[dict]] = {}
for _d in DISHES:
    DISHES_BY_RESTAURANT.setdefault(_d["restaurant_id"], []).append(_d)


# ---------------------------------------------------------------------------
# Time helpers
# ---------------------------------------------------------------------------

def now_ms() -> int:
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def _local_tz():
    return datetime.now().astimezone().tzinfo


def iso_from_ms(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=_local_tz()).isoformat()


def ms_from_iso(value: str) -> int:
    v = str(value or "").strip()
    if v.endswith("Z"):
        v = v[:-1] + "+00:00"
    dt = datetime.fromisoformat(v)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_local_tz())
    return int(dt.timestamp() * 1000)


# ---------------------------------------------------------------------------
# Geo + ETA
# ---------------------------------------------------------------------------

def haversine_km(a: dict, b: dict) -> float:
    radius = 6371.0
    lat1, lng1 = math.radians(a["lat"]), math.radians(a["lng"])
    lat2, lng2 = math.radians(b["lat"]), math.radians(b["lng"])
    dlat = lat2 - lat1
    dlng = lng2 - lng1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(h))


def travel_minutes(frm: dict, to: dict) -> int:
    km = haversine_km(frm, to)
    return max(1, math.ceil((km / TRAVEL_SPEED_KMH) * 60))


def user_location(profile: dict) -> dict:
    lat, lng = profile.get("lat"), profile.get("lng")
    if isinstance(lat, (int, float)) and isinstance(lng, (int, float)):
        return {"lat": lat, "lng": lng}
    return CITY_CENTERS.get(profile.get("city"), CITY_CENTERS["Bengaluru"])


def dish_eta_minutes(dish: dict, profile: dict) -> int:
    r = RESTAURANT_BY_ID.get(dish["restaurant_id"])
    if not r:
        return dish["prep_minutes"]
    return dish["prep_minutes"] + travel_minutes(user_location(profile), r)


# ---------------------------------------------------------------------------
# Guardrails: diet + allergens (enforced in code, never only in prompts)
# ---------------------------------------------------------------------------

_ALLERGEN_MAP = {
    "peanuts": "peanut",
    "peanut": "peanut",
    "tree_nuts": "tree_nut",
    "treenut": "tree_nut",
    "tree_nut": "tree_nut",
    "nuts": "tree_nut",
    "nut": "tree_nut",
    "dairy": "dairy",
    "milk": "dairy",
    "lactose": "dairy",
    "gluten": "gluten",
    "wheat": "gluten",
    "soy": "soy",
    "soya": "soy",
    "soybean": "soy",
    "egg": "egg",
    "eggs": "egg",
    "shellfish": "shellfish",
    "prawn": "shellfish",
    "prawns": "shellfish",
    "shrimp": "shellfish",
    "crab": "shellfish",
}


def normalize_allergen(raw: str) -> str:
    s = re.sub(r"[\s-]+", "_", str(raw or "").lower().strip())
    return _ALLERGEN_MAP.get(s, s)


def diet_allows_dish(diet: str, dish: dict) -> bool:
    if diet == "veg":
        return dish["veg_type"] == "veg"
    if diet == "jain":
        return dish["veg_type"] == "veg" and dish["jain_friendly"] is True
    if diet == "eggetarian":
        return dish["veg_type"] in ("veg", "egg")
    if diet == "nonveg":
        return True
    return False


def check_dish_for_user(dish: dict, profile: dict) -> list[dict]:
    """Check one dish against the stored user profile. Returns violations."""
    violations: list[dict] = []
    allergens = [normalize_allergen(a) for a in (profile.get("allergens") or [])]
    for a in (normalize_allergen(x) for x in (dish.get("allergens") or [])):
        if a in allergens:
            violations.append(
                {
                    "code": "ALLERGEN",
                    "allergen": a,
                    "message": f"{dish['name']} contains {a}, which is one of your allergens.",
                }
            )
    if not diet_allows_dish(profile.get("diet", ""), dish):
        diet = profile.get("diet")
        if diet == "jain":
            why = "not Jain-friendly (it must be vegetarian and marked Jain-friendly)"
        elif diet == "veg":
            why = "not vegetarian"
        elif diet == "eggetarian":
            why = "not vegetarian or eggetarian"
        else:
            why = "not allowed for your diet"
        violations.append(
            {
                "code": "DIET",
                "diet": diet,
                "message": f"{dish['name']} is {why}. Your diet is {diet}.",
            }
        )
    return violations


# ---------------------------------------------------------------------------
# View builders
# ---------------------------------------------------------------------------

CITY_ALIASES = {
    "bangalore": "Bengaluru",
    "bombay": "Mumbai",
    "madras": "Chennai",
    "new delhi": "Delhi",
    "ncr": "Delhi",
}


def sanitize_city(city: str | None) -> str:
    if not city:
        return ""
    lower = str(city).lower().strip()
    if lower in CITY_ALIASES:
        return CITY_ALIASES[lower]
    for known in CITY_CENTERS:
        if known.lower() == lower:
            return known
    return str(city).strip()


def restaurant_view(r: dict, profile: dict | None = None) -> dict:
    desc = sanitize_description(r.get("description"))
    menu = DISHES_BY_RESTAURANT.get(r["id"], [])
    eta = float("inf")
    safe_count = 0
    min_safe_eta = float("inf")
    if profile is not None:
        for d in menu:
            ok = len(check_dish_for_user(d, profile)) == 0
            e = dish_eta_minutes(d, profile)
            if e < eta:
                eta = e
            if ok:
                safe_count += 1
                if e < min_safe_eta:
                    min_safe_eta = e
    else:
        eta = min((d["prep_minutes"] for d in menu), default=0)
    view = {
        "id": r["id"],
        "name": r["name"],
        "city": r["city"],
        "cuisine": r["cuisine"],
        "description": desc["text"],
        "description_flagged": desc["flagged"],
        "rating": r["rating"],
        "open_hours": r["open_hours"],
        "is_open": r["is_open"],
        "price_band": r["price_band"],
        "lat": r["lat"],
        "lng": r["lng"],
        "eta_minutes": int(min_safe_eta) if math.isfinite(min_safe_eta) else (int(eta) if math.isfinite(eta) else 0),
        "dish_count": len(menu),
    }
    if profile is not None:
        view["safe_dish_count"] = safe_count
    return view


def dish_view(d: dict, profile: dict) -> dict:
    violations = check_dish_for_user(d, profile)
    return {
        "id": d["id"],
        "restaurant_id": d["restaurant_id"],
        "name": d["name"],
        "veg_type": d["veg_type"],
        "jain_friendly": d["jain_friendly"],
        "spice_level": d["spice_level"],
        "allergens": d["allergens"],
        "price": d["price"],
        "prep_minutes": d["prep_minutes"],
        "rating": d["rating"],
        "eta_minutes": dish_eta_minutes(d, profile),
        "safe_for_you": len(violations) == 0,
        "blocked_reasons": [v["message"] for v in violations],
    }


# ---------------------------------------------------------------------------
# Search + menu
# ---------------------------------------------------------------------------

CUISINE_HINT = (
    "No restaurants matched. Cuisine must be one of: Biryani, Chinese, Desserts, Healthy, "
    "North Indian, Seafood, South Indian, Street Food. Try removing cuisine, min_rating, "
    "max_eta_minutes or max_price filters. Query is fuzzy: common synonyms and small typos are accepted."
)
MENU_HINT = (
    "No dishes match these filters. Loosen max_price, min_spice, max_spice, max_eta_minutes "
    "or query, or try a different restaurant_id from search_restaurants. Query is fuzzy: "
    "synonyms (sweet = dessert) and small typos (desert = dessert) are accepted."
)


def search_restaurants(user: dict, filters: dict | None = None) -> dict:
    f = filters or {}
    profile = user["profile"]
    city = sanitize_city(f.get("city")) or profile["city"]
    q = (f.get("query") or "").lower().strip()
    cuisine = (f.get("cuisine") or "").lower().strip()
    # Diet labels ("veg", "jain") and made-up cuisines ("Indian") are not real
    # cuisines. Ignore them here so a bad filter does not return zero results.
    _valid_cuisines = ("biryani", "chinese", "desserts", "healthy", "north indian", "seafood", "south indian", "street food")
    if cuisine and not any(cuisine == c or cuisine in c for c in _valid_cuisines):
        cuisine = ""
    open_only = f.get("open_only") is not False
    limit = int(f.get("limit") if f.get("limit") is not None else 10)
    limit = min(max(limit, 1), 50)

    rows: list[tuple[dict, dict]] = []
    for r in RESTAURANTS:
        if city and r["city"].lower() != city.lower():
            continue
        if open_only and not r["is_open"]:
            continue
        if cuisine and r["cuisine"].lower() != cuisine and cuisine not in r["cuisine"].lower():
            continue
        if f.get("min_rating") is not None and r["rating"] < float(f["min_rating"]):
            continue
        if q:
            desc = sanitize_description(r.get("description"))["text"].lower()
            hay = f"{r['name']} {r['cuisine']} {desc}".lower()
            if not semantic_text_match(hay, q):
                continue
        rows.append((r, restaurant_view(r, profile)))

    def pass_filters(item: tuple[dict, dict]) -> bool:
        r, v = item
        if f.get("max_eta_minutes") is not None and v["eta_minutes"] > float(f["max_eta_minutes"]):
            return False
        if f.get("max_price") is not None:
            menu = DISHES_BY_RESTAURANT.get(r["id"], [])
            if not any(d["price"] <= float(f["max_price"]) and len(check_dish_for_user(d, profile)) == 0 for d in menu):
                return False
        return True

    rows = [item for item in rows if pass_filters(item)]
    rows.sort(key=lambda item: (0 if (item[1].get("safe_dish_count") or 0) > 0 else 1, -item[0]["rating"], item[1]["eta_minutes"]))
    results = [item[1] for item in rows[:limit]]
    out: dict[str, Any] = {"count": len(results), "city": city, "restaurants": results}
    if not results:
        out["hint"] = CUISINE_HINT
    return out


def dish_available_in_city(user: dict, phrase: str) -> bool:
    """True when at least one dish in the user's city matches the phrase by meaning."""
    city = (user["profile"].get("city") or "").lower()
    if not phrase:
        return False
    for d in DISHES:
        r = RESTAURANT_BY_ID.get(d["restaurant_id"])
        if r and r["city"].lower() == city and semantic_match(d["name"], phrase):
            return True
    return False


def find_restaurant(user: dict, query: str) -> dict:
    """Resolve a restaurant name the user typed against the real catalogue.

    Code-level truth check: the agent can only offer restaurants that exist in
    the seed data and in the user's delivery city.
    """
    q = (query or "").strip()
    profile = user["profile"]
    city = (profile.get("city") or "").lower()
    in_city: list[dict] = []
    elsewhere: list[dict] = []
    if q:
        for r in RESTAURANTS:
            if not semantic_text_match(r["name"], q):
                continue
            if r["city"].lower() == city:
                in_city.append(r)
            else:
                elsewhere.append(r)
    in_city.sort(key=lambda r: (0 if r["is_open"] else 1, -r["rating"]))
    elsewhere.sort(key=lambda r: (0 if r["is_open"] else 1, -r["rating"]))
    return {
        "query": q,
        "city": profile.get("city"),
        "in_city": [restaurant_view(r, profile) for r in in_city],
        "elsewhere": [
            {"id": r["id"], "name": r["name"], "city": r["city"], "cuisine": r["cuisine"], "is_open": r["is_open"]}
            for r in elsewhere
        ],
    }


def get_menu(user: dict, filters: dict) -> dict:
    rid = str(filters.get("restaurant_id") or "").strip().upper()
    r = RESTAURANT_BY_ID.get(rid)
    if not r:
        raise CommerceError("RESTAURANT_NOT_FOUND", f"No restaurant with id {filters.get('restaurant_id')}.", 404)
    profile = user["profile"]
    q = (filters.get("query") or "").lower().strip()
    views: list[dict] = []
    for d in DISHES_BY_RESTAURANT.get(r["id"], []):
        if q and not semantic_match(d["name"], q):
            continue
        if filters.get("max_price") is not None and d["price"] > float(filters["max_price"]):
            continue
        if filters.get("max_spice") is not None and d["spice_level"] > int(filters["max_spice"]):
            continue
        if filters.get("min_spice") is not None and d["spice_level"] < int(filters["min_spice"]):
            continue
        v = dish_view(d, profile)
        if filters.get("only_safe") and not v["safe_for_you"]:
            continue
        if filters.get("max_eta_minutes") is not None and v["eta_minutes"] > int(filters["max_eta_minutes"]):
            continue
        views.append(v)
    out: dict[str, Any] = {"restaurant": restaurant_view(r, profile), "count": len(views), "dishes": views}
    if not views:
        out["hint"] = MENU_HINT
    return out


# ---------------------------------------------------------------------------
# Live order events (SSE subscribers)
# ---------------------------------------------------------------------------

_order_listeners: dict[str, set[asyncio.Queue]] = {}


def subscribe_order(order_id: str) -> asyncio.Queue:
    q: asyncio.Queue = asyncio.Queue()
    _order_listeners.setdefault(order_id, set()).add(q)
    return q


def unsubscribe_order(order_id: str, q: asyncio.Queue) -> None:
    listeners = _order_listeners.get(order_id)
    if listeners:
        listeners.discard(q)
        if not listeners:
            _order_listeners.pop(order_id, None)


def _publish(order: dict) -> None:
    for q in list(_order_listeners.get(order["id"], ())):
        try:
            q.put_nowait(order_view(order))
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Cart
# ---------------------------------------------------------------------------

def _get_cart_record(user_id: str) -> dict:
    store = db()
    if user_id not in store["carts"]:
        store["carts"][user_id] = {"user_id": user_id, "restaurant_id": None, "items": [], "updated_at": now_iso()}
    return store["carts"][user_id]


def compute_totals(items: list[dict]) -> dict:
    subtotal = sum(i["price"] * i["quantity"] for i in items)
    delivery_fee = DELIVERY_FEE if items else 0
    return {"subtotal": subtotal, "delivery_fee": delivery_fee, "total": subtotal + delivery_fee}


def view_cart(user: dict) -> dict:
    cart = _get_cart_record(user["id"])
    rid = cart.get("restaurant_id")
    r = RESTAURANT_BY_ID.get(rid) if rid else None
    items: list[dict] = []
    for it in cart["items"]:
        d = DISH_BY_ID.get(it["dish_id"])
        if not d:
            continue
        items.append(
            {
                "dish_id": d["id"],
                "name": d["name"],
                "quantity": it["quantity"],
                "unit_price": d["price"],
                "line_total": d["price"] * it["quantity"],
                "veg_type": d["veg_type"],
                "spice_level": d["spice_level"],
                "allergens": list(d["allergens"]),
            }
        )
    totals = compute_totals([{"price": i["unit_price"], "quantity": i["quantity"]} for i in items])
    warnings: list[dict] = []
    if r and not r["is_open"]:
        warnings.append({"code": "RESTAURANT_CLOSED", "message": f"{r['name']} is currently closed. Remove the items or pick another restaurant."})
    if totals["total"] > HIGH_VALUE_LIMIT:
        warnings.append({"code": "HIGH_VALUE", "message": f"Total ₹{totals['total']} is above ₹{HIGH_VALUE_LIMIT}. The user must confirm again."})
    budget = user["profile"].get("budget", 500)
    if totals["total"] > budget:
        warnings.append({"code": "OVER_BUDGET", "message": f"Total ₹{totals['total']} is above your default budget of ₹{budget}."})
    return {
        "user_id": user["id"],
        "restaurant": (
            {
                "id": r["id"],
                "name": r["name"],
                "city": r["city"],
                "is_open": r["is_open"],
                "eta_minutes": restaurant_view(r, user["profile"])["eta_minutes"],
            }
            if r
            else None
        ),
        "items": items,
        "item_count": sum(i["quantity"] for i in items),
        "subtotal": totals["subtotal"],
        "delivery_fee": totals["delivery_fee"],
        "total": totals["total"],
        "budget": budget,
        "over_budget": totals["total"] > budget,
        "high_value": totals["total"] > HIGH_VALUE_LIMIT,
        "warnings": warnings,
    }


def add_to_cart(user: dict, dish_id: str, quantity: int | None = None, replace_cart: bool = False) -> dict:
    dish_id = str(dish_id or "").strip().upper()
    qty = 1 if quantity is None else quantity
    if not dish_id:
        raise CommerceError("INVALID_INPUT", "dish_id is required.", 400)
    if not isinstance(qty, int) or isinstance(qty, bool) or qty < 1 or qty > MAX_CART_QTY:
        raise CommerceError("INVALID_QUANTITY", f"quantity must be an integer from 1 to {MAX_CART_QTY}.", 400)
    dish = DISH_BY_ID.get(dish_id)
    if not dish:
        raise CommerceError("DISH_NOT_FOUND", f"No dish with id {dish_id}.", 404)
    restaurant = RESTAURANT_BY_ID[dish["restaurant_id"]]

    # Guardrail 1: allergens and diet are checked in code on every add.
    violations = check_dish_for_user(dish, user["profile"])
    if violations:
        raise CommerceError(
            "DISH_NOT_SAFE",
            " ".join(v["message"] for v in violations),
            422,
            {"violations": violations},
        )
    # Guardrail 2: closed restaurants cannot take orders.
    if not restaurant["is_open"]:
        raise CommerceError("RESTAURANT_CLOSED", f"{restaurant['name']} ({restaurant['id']}) is closed and cannot take orders.", 409)
    if restaurant["city"].lower() != user["profile"]["city"].lower():
        raise CommerceError(
            "CITY_MISMATCH",
            f"{restaurant['name']} is in {restaurant['city']}, but your delivery city is {user['profile']['city']}.",
            409,
        )

    cart = _get_cart_record(user["id"])
    if replace_cart:
        # Replace the whole cart (fresh selection or swap), even at the same restaurant.
        cart["items"] = []
        cart["restaurant_id"] = None
    elif cart["restaurant_id"] and cart["restaurant_id"] != dish["restaurant_id"]:
        current = RESTAURANT_BY_ID.get(cart["restaurant_id"])
        raise CommerceError(
            "RESTAURANT_CONFLICT",
            f"Your cart has items from {current['name'] if current else cart['restaurant_id']}. "
            "An order can have only one restaurant. Pass replace_cart=true to replace the cart.",
            409,
        )
    cart["restaurant_id"] = dish["restaurant_id"]
    existing = next((i for i in cart["items"] if i["dish_id"] == dish["id"]), None)
    if existing:
        if existing["quantity"] + qty > MAX_CART_QTY:
            raise CommerceError("INVALID_QUANTITY", f"Maximum quantity per dish is {MAX_CART_QTY}.", 400)
        existing["quantity"] += qty
    else:
        cart["items"].append({"dish_id": dish["id"], "quantity": qty})
    cart["updated_at"] = now_iso()
    save()
    return {"added": {"dish_id": dish["id"], "name": dish["name"], "quantity": qty}, "cart": view_cart(user)}


def _remove_cart_lines(user: dict, dish_ids: set[str] | None = None) -> tuple[list[dict], dict]:
    """Remove matching dish lines from the live cart. None means remove every line."""
    cart = _get_cart_record(user["id"])
    if not cart["items"]:
        return [], view_cart(user)
    if dish_ids is None:
        removed = list(cart["items"])
        cart["items"] = []
    else:
        removed = [i for i in cart["items"] if i["dish_id"] in dish_ids]
        cart["items"] = [i for i in cart["items"] if i["dish_id"] not in dish_ids]
    if removed:
        if not cart["items"]:
            cart["restaurant_id"] = None
        cart["updated_at"] = now_iso()
        save()
    return removed, view_cart(user)


def _item_names(items: list[dict]) -> str:
    return ", ".join(DISH_BY_ID[i["dish_id"]]["name"] if i["dish_id"] in DISH_BY_ID else i["dish_id"] for i in items)


# ---------------------------------------------------------------------------
# Preview + confirmations
# ---------------------------------------------------------------------------

def _cart_hash(restaurant_id: str, items: list[dict], total: int) -> str:
    normalized = {
        "r": restaurant_id,
        "items": [[i["dish_id"], i["quantity"]] for i in sorted(items, key=lambda x: x["dish_id"])],
        "total": total,
    }
    return hashlib.sha256(json.dumps(normalized, separators=(",", ":")).encode("utf-8")).hexdigest()


def preview_order(user: dict, confirm_high_value: bool = False) -> dict:
    cart = view_cart(user)
    if not cart["restaurant"] or not cart["items"]:
        raise CommerceError("CART_EMPTY", "Your cart is empty. Add a dish before previewing an order.", 400)
    r = RESTAURANT_BY_ID[cart["restaurant"]["id"]]
    if not r["is_open"]:
        raise CommerceError("RESTAURANT_CLOSED", f"{r['name']} is closed and cannot take orders.", 409)
    if r["city"].lower() != user["profile"]["city"].lower():
        raise CommerceError(
            "CITY_MISMATCH",
            f"{r['name']} is in {r['city']}, but your delivery city is {user['profile']['city']}. Remove it and pick a dish in your city.",
            409,
        )
    for item in cart["items"]:
        d = DISH_BY_ID[item["dish_id"]]
        violations = check_dish_for_user(d, user["profile"])
        if violations:
            raise CommerceError("DISH_NOT_SAFE", " ".join(v["message"] for v in violations), 422, {"violations": violations})
    order_hash = _cart_hash(
        cart["restaurant"]["id"],
        [{"dish_id": i["dish_id"], "quantity": i["quantity"]} for i in cart["items"]],
        cart["total"],
    )
    eta_minutes = max(dish_eta_minutes(DISH_BY_ID[i["dish_id"]], user["profile"]) for i in cart["items"])

    if cart["total"] > HIGH_VALUE_LIMIT and not confirm_high_value:
        return {
            "requires_extra_confirmation": True,
            "confirmation_id": None,
            "reason": "HIGH_VALUE",
            "high_value_limit": HIGH_VALUE_LIMIT,
            "message": f"This order totals ₹{cart['total']}, which is above ₹{HIGH_VALUE_LIMIT}. Ask the user to confirm again before placing it.",
            "restaurant": cart["restaurant"],
            "items": cart["items"],
            "subtotal": cart["subtotal"],
            "delivery_fee": cart["delivery_fee"],
            "total": cart["total"],
            "eta_minutes": eta_minutes,
            "address": user["profile"]["address"],
            "warnings": cart["warnings"],
        }

    cid = f"cfm_{secrets.token_hex(12)}"
    now = now_ms()
    conf = {
        "id": cid,
        "user_id": user["id"],
        "cart_hash": order_hash,
        "restaurant_id": cart["restaurant"]["id"],
        "total": cart["total"],
        "high_value": cart["total"] > HIGH_VALUE_LIMIT,
        "created_at": iso_from_ms(now),
        "expires_at": iso_from_ms(now + config.CONFIRMATION_TTL_MS),
        "used": False,
    }
    db()["confirmations"][cid] = conf
    save()
    return {
        "requires_extra_confirmation": False,
        "confirmation_id": cid,
        "expires_at": conf["expires_at"],
        "expires_in_seconds": round(config.CONFIRMATION_TTL_MS / 1000),
        "high_value_confirmed": conf["high_value"],
        "restaurant": cart["restaurant"],
        "items": cart["items"],
        "subtotal": cart["subtotal"],
        "delivery_fee": cart["delivery_fee"],
        "total": cart["total"],
        "eta_minutes": eta_minutes,
        "address": user["profile"]["address"],
        "warnings": cart["warnings"],
        "message": "Preview ready. Show this to the user and wait for an explicit yes before calling place_order.",
    }


# ---------------------------------------------------------------------------
# Orders + simulator
# ---------------------------------------------------------------------------

def order_view(o: dict) -> dict:
    stages = [{"status": "PLACED", "at": o["events"][0]["at"] if o["events"] else o["placed_at"], "reached": True}]
    for s in ("ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"):
        happened = next((e for e in o["events"] if e["status"] == s), None)
        scheduled = next((e for e in o["scheduled"] if e["status"] == s), None)
        if o["status"] == "CANCELLED":
            stages.append({"status": s, "at": scheduled["at"] if scheduled else "", "reached": bool(happened)})
        else:
            stages.append({"status": s, "at": happened["at"] if happened else (scheduled["at"] if scheduled else ""), "reached": bool(happened)})
    view = {
        "order_id": o["id"],
        "user_id": o["user_id"],
        "status": o["status"],
        "restaurant": {"id": o["restaurant_id"], "name": o["restaurant_name"]},
        "items": o["items"],
        "subtotal": o["subtotal"],
        "delivery_fee": o["delivery_fee"],
        "total": o["total"],
        "address": o["address"],
        "placed_at": o["placed_at"],
        "eta_minutes": o["eta_minutes"],
        "expected_at": o["expected_at"],
        "timeline": stages,
        "events": o["events"],
        "cancellable": o["status"] in ("PLACED", "ACCEPTED", "PREPARING"),
    }
    if o.get("cancelled_at"):
        view["cancelled_at"] = o["cancelled_at"]
    if o.get("cancel_reason"):
        view["cancel_reason"] = o["cancel_reason"]
    return view


def place_order(user: dict, confirmation_id: str | None) -> dict:
    cid = str(confirmation_id or "").strip()
    if not cid:
        raise CommerceError(
            "CONFIRMATION_REQUIRED",
            "place_order needs a confirmation_id from preview_order. Call preview_order, show the summary to the user and get a yes first.",
            400,
        )
    store = db()
    conf = store["confirmations"].get(cid)
    if not conf or conf["user_id"] != user["id"]:
        raise CommerceError("CONFIRMATION_INVALID", "Unknown confirmation_id for this user. Call preview_order to get a valid id.", 400)
    if conf.get("used"):
        raise CommerceError("CONFIRMATION_USED", "This confirmation_id was already used to place an order.", 409)
    if ms_from_iso(conf["expires_at"]) < now_ms():
        raise CommerceError("CONFIRMATION_EXPIRED", "This confirmation_id has expired. Call preview_order again.", 409)
    cart = _get_cart_record(user["id"])
    if not cart.get("restaurant_id") or not cart["items"]:
        raise CommerceError("CART_EMPTY", "The cart is empty. The preview is no longer valid.", 409)
    current = view_cart(user)
    order_hash = _cart_hash(cart["restaurant_id"], cart["items"], current["total"])
    if order_hash != conf["cart_hash"]:
        raise CommerceError("CART_CHANGED", "The cart changed after the preview. Call preview_order again and reconfirm with the user.", 409)
    r = RESTAURANT_BY_ID[cart["restaurant_id"]]
    if not r["is_open"]:
        raise CommerceError("RESTAURANT_CLOSED", f"{r['name']} is closed and cannot take orders.", 409)
    if r["city"].lower() != user["profile"]["city"].lower():
        raise CommerceError(
            "CITY_MISMATCH",
            f"{r['name']} is in {r['city']}, but your delivery city is {user['profile']['city']}.",
            409,
        )
    for item in cart["items"]:
        dish = DISH_BY_ID[item["dish_id"]]
        violations = check_dish_for_user(dish, user["profile"])
        if violations:
            raise CommerceError("DISH_NOT_SAFE", " ".join(v["message"] for v in violations), 422)

    now = now_ms()
    store["meta"]["order_seq"] = int(store["meta"].get("order_seq") or 0) + 1
    seq = store["meta"]["order_seq"]
    base36 = _to_base36(now)[-5:].upper().rjust(5, "0")
    order_id = f"TW-{base36}{str(seq).zfill(3)}"
    items = [
        {
            "dish_id": i["dish_id"],
            "name": i["name"],
            "quantity": i["quantity"],
            "unit_price": i["unit_price"],
            "line_total": i["line_total"],
        }
        for i in current["items"]
    ]
    eta = max(dish_eta_minutes(DISH_BY_ID[i["dish_id"]], user["profile"]) for i in cart["items"])
    scheduled = [
        {"status": "ACCEPTED", "at": iso_from_ms(now + SIM["accepted"])},
        {"status": "PREPARING", "at": iso_from_ms(now + SIM["preparing"])},
        {"status": "OUT_FOR_DELIVERY", "at": iso_from_ms(now + SIM["out_for_delivery"])},
        {"status": "DELIVERED", "at": iso_from_ms(now + SIM["delivered"])},
    ]
    order = {
        "id": order_id,
        "user_id": user["id"],
        "restaurant_id": r["id"],
        "restaurant_name": r["name"],
        "items": items,
        "subtotal": current["subtotal"],
        "delivery_fee": current["delivery_fee"],
        "total": current["total"],
        "status": "PLACED",
        "address": user["profile"]["address"],
        "placed_at": iso_from_ms(now),
        "eta_minutes": eta,
        "expected_at": iso_from_ms(now + eta * 60_000),
        "events": [{"status": "PLACED", "at": iso_from_ms(now)}],
        "scheduled": scheduled,
        "confirmation_id": cid,
    }
    store["orders"].append(order)
    conf["used"] = True
    conf["used_at"] = iso_from_ms(now)
    conf["order_id"] = order_id
    store["carts"][user["id"]] = {"user_id": user["id"], "restaurant_id": None, "items": [], "updated_at": now_iso()}
    save()
    _publish(order)
    return {"order": order_view(order), "message": f"Order {order_id} placed."}


def _to_base36(n: int) -> str:
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    if n == 0:
        return "0"
    out = ""
    while n:
        n, rem = divmod(n, 36)
        out = digits[rem] + out
    return out


def advance_order(order: dict, now: int | None = None) -> bool:
    """Move an order forward based on elapsed time (the simulator)."""
    if order["status"] in ("CANCELLED", "DELIVERED"):
        return False
    current = now_ms() if now is None else now
    changed = False
    for ev in order["scheduled"]:
        if ms_from_iso(ev["at"]) <= current and not any(e["status"] == ev["status"] for e in order["events"]):
            order["events"].append({"status": ev["status"], "at": ev["at"]})
            order["status"] = ev["status"]
            changed = True
    if changed:
        save()
        _publish(order)
    return changed


def force_next_status(order: dict) -> bool:
    """Demo/test helper: move an order to its next scheduled status immediately."""
    if order["status"] in ("CANCELLED", "DELIVERED"):
        return False
    nxt = next((ev for ev in order["scheduled"] if not any(e["status"] == ev["status"] for e in order["events"])), None)
    if not nxt:
        return False
    order["events"].append({"status": nxt["status"], "at": now_iso()})
    order["status"] = nxt["status"]
    save()
    _publish(order)
    return True


def _find_user_order(user: dict, order_id: str | None) -> dict:
    orders = [o for o in db()["orders"] if o["user_id"] == user["id"]]
    if order_id:
        order = next((o for o in orders if o["id"] == str(order_id).upper() or o["id"] == order_id), None)
        if not order:
            raise CommerceError("ORDER_NOT_FOUND", f"No order {order_id} for this user.", 404)
        return order
    if not orders:
        raise CommerceError("ORDER_NOT_FOUND", "You have no orders yet.", 404)
    return orders[-1]


def track_order(user: dict, order_id: str | None = None) -> dict:
    order = _find_user_order(user, order_id)
    advance_order(order)
    return {"order": order_view(order)}


def cancel_order(
    user: dict,
    order_id: str | None = None,
    reason: str | None = None,
    dish_id: str | None = None,
) -> dict:
    """Cancel an active order and remove its items from the live cart.

    Without an active order (for example a pending preview), saying "cancel order"
    empties the live cart. Pass dish_id to remove only that dish line from the cart.
    """
    store = db()
    orders = [o for o in store["orders"] if o["user_id"] == user["id"]]
    if order_id:
        order = next((o for o in orders if o["id"] == str(order_id).upper() or o["id"] == order_id), None)
        if not order:
            raise CommerceError("ORDER_NOT_FOUND", f"No order {order_id} for this user.", 404)
    else:
        order = orders[-1] if orders else None

    cancelled = False
    if order is not None:
        advance_order(order)
        if order["status"] == "CANCELLED":
            if order_id:
                raise CommerceError("ORDER_ALREADY_CANCELLED", f"Order {order['id']} is already cancelled.", 409)
            # Latest order is already cancelled: treat "cancel order" as "remove the draft items".
        elif order["status"] not in ("PLACED", "ACCEPTED", "PREPARING"):
            raise CommerceError("CANNOT_CANCEL", f"Order {order['id']} is {order['status']} and can no longer be cancelled.", 409)
        else:
            order["status"] = "CANCELLED"
            order["cancelled_at"] = now_iso()
            order["cancel_reason"] = reason or "Cancelled by user"
            order["events"].append({"status": "CANCELLED", "at": order["cancelled_at"]})
            cancelled = True
            save()
            _publish(order)

    cart = _get_cart_record(user["id"])
    before = list(cart["items"])
    if dish_id:
        removed, cart_view = _remove_cart_lines(user, {str(dish_id).strip().upper()})
    elif cancelled:
        removed, cart_view = _remove_cart_lines(user, {i["dish_id"] for i in order["items"]})
    else:
        removed, cart_view = _remove_cart_lines(user, None)

    if cancelled:
        msg = f"Order {order['id']} cancelled."
        if removed:
            msg += f" Removed {_item_names(removed)} from your cart."
        return {"order": order_view(order), "message": msg, "cart": cart_view}
    if not before:
        raise CommerceError("CART_EMPTY", "Your cart is already empty and there is no active order to cancel.", 400)
    if not removed:
        raise CommerceError("CART_ITEM_NOT_FOUND", f"Dish {dish_id} is not in your cart.", 404)
    return {
        "order": None,
        "message": f"Cancelled. Removed {_item_names(removed)} from your cart.",
        "cart": cart_view,
    }


def list_orders(user: dict) -> dict:
    orders = [o for o in db()["orders"] if o["user_id"] == user["id"]]
    for o in orders:
        advance_order(o)
    return {"count": len(orders), "orders": [order_view(o) for o in orders]}


def simulator_tick() -> None:
    for o in db()["orders"]:
        if o["status"] not in ("DELIVERED", "CANCELLED"):
            advance_order(o)


async def simulator_loop(interval_seconds: float = 2.0) -> None:
    while True:
        try:
            await asyncio.sleep(interval_seconds)
            simulator_tick()
        except asyncio.CancelledError:
            raise
        except Exception:
            pass


def get_usual(user_id: str, city: str | None = None) -> dict | None:
    """Preference memory (G2): a dish the user has received (DELIVERED) at least twice in their city.

    A dish ordered only once, or not delivered yet, is never a usual.
    """
    orders = sorted(
        (
            o
            for o in db()["orders"]
            if o["user_id"] == user_id
            and o["status"] == "DELIVERED"
            and (
                not city
                or (RESTAURANT_BY_ID.get(o["restaurant_id"], {}).get("city", "").lower() == city.lower())
            )
        ),
        key=lambda o: o["placed_at"],
    )
    if not orders:
        return None
    counts: dict[str, dict] = {}
    for o in orders:
        for it in o["items"]:
            key = f"{o['restaurant_id']}:{it['dish_id']}"
            if key in counts:
                counts[key]["count"] += 1
                counts[key]["last"] = o["placed_at"]
            else:
                counts[key] = {
                    "count": 1,
                    "name": it["name"],
                    "dish_id": it["dish_id"],
                    "restaurant_id": o["restaurant_id"],
                    "restaurant_name": o["restaurant_name"],
                    "last": o["placed_at"],
                }
    repeated = [c for c in counts.values() if c["count"] >= 2]
    if not repeated:
        return None
    return sorted(repeated, key=lambda c: (-c["count"], _neg_str(c["last"])))[0]


def _neg_str(s: str) -> str:
    # Sort by `last` descending using a simple key.
    return "".join(chr(0x10FFFF - ord(ch)) for ch in s)
