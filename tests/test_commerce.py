from __future__ import annotations

import time

import pytest

from app import commerce
from app.commerce import CommerceError
from app.db import db, save
from app.sanitize import sanitize_description


def make_user(**profile):
    uid = profile.pop("id", None) or f"u_{int(time.time() * 1e6) % 10**9}"
    user = {
        "id": uid,
        "email": f"{uid}@test.local",
        "name": "Test",
        "passwordHash": None,
        "is_eval": True,
        "profile": {
            "diet": "veg",
            "allergens": [],
            "city": "Bengaluru",
            "budget": 500,
            "address": "Bengaluru city centre",
            "lat": 12.9716,
            "lng": 77.5946,
            **profile,
        },
        "createdAt": "2026-01-01T00:00:00Z",
    }
    db()["users"].append(user)
    save()
    return user


def code_of(fn):
    with pytest.raises(CommerceError) as info:
        fn()
    return info.value


def test_seed_data_loaded():
    assert len(commerce.RESTAURANTS) == 120
    assert len(commerce.DISHES) == 3000
    assert len({r["city"] for r in commerce.RESTAURANTS}) == 6


def test_eta_is_prep_plus_travel():
    user = make_user()
    dish = commerce.DISH_BY_ID["D0001"]
    r = commerce.RESTAURANT_BY_ID["R001"]
    eta = commerce.dish_eta_minutes(dish, user["profile"])
    assert eta == dish["prep_minutes"] + commerce.travel_minutes(commerce.user_location(user["profile"]), r)
    assert eta > dish["prep_minutes"]


def test_guardrail_allergen_rejected_in_code():
    user = make_user(diet="veg", allergens=["peanut"])
    err = code_of(lambda: commerce.add_to_cart(user, "D0010"))
    assert err.code == "DISH_NOT_SAFE" and "peanut" in err.message.lower()
    assert len(commerce.view_cart(user)["items"]) == 0


def test_guardrail_diet_enforced():
    veg = make_user(diet="veg")
    err = code_of(lambda: commerce.add_to_cart(veg, "D0002"))
    assert err.code == "DISH_NOT_SAFE" and err.details["violations"][0]["code"] == "DIET"
    jain = make_user(diet="jain")
    assert code_of(lambda: commerce.add_to_cart(jain, "D0001")).code == "DISH_NOT_SAFE"
    assert len(commerce.add_to_cart(jain, "D0005")["cart"]["items"]) == 1
    egg = make_user(diet="eggetarian")
    assert code_of(lambda: commerce.add_to_cart(egg, "D0002")).code == "DISH_NOT_SAFE"


def test_closed_restaurants_cannot_take_orders():
    user = make_user(diet="nonveg", city="Bengaluru", allergens=[])
    closed_dish = next(d for d in commerce.DISHES if d["restaurant_id"] == "R013")
    assert code_of(lambda: commerce.add_to_cart(user, closed_dish["id"])).code == "RESTAURANT_CLOSED"
    result = commerce.search_restaurants(user, {"city": "Bengaluru", "limit": 50})
    assert all(r["is_open"] for r in result["restaurants"])


def test_cart_single_restaurant_and_per_user():
    a = make_user(id="u_cart_a")
    b = make_user(id="u_cart_b")
    commerce.add_to_cart(a, "D0001")
    assert len(commerce.view_cart(b)["items"]) == 0
    other = next(d for d in commerce.DISHES if d["restaurant_id"] != "R001" and d["veg_type"] == "veg" and not d["allergens"])
    err = code_of(lambda: commerce.add_to_cart(a, other["id"]))
    assert err.code in ("RESTAURANT_CONFLICT", "CITY_MISMATCH")


def test_confirmation_id_required_single_use_bound_and_expires():
    user = make_user(id="u_confirm")
    commerce.add_to_cart(user, "D0001", 1)
    assert code_of(lambda: commerce.place_order(user, None)).code == "CONFIRMATION_REQUIRED"
    assert code_of(lambda: commerce.place_order(user, "cfm_nope")).code == "CONFIRMATION_INVALID"

    pv = commerce.preview_order(user)
    assert pv["confirmation_id"].startswith("cfm_")
    placed = commerce.place_order(user, pv["confirmation_id"])
    assert placed["order"]["status"] == "PLACED"
    assert code_of(lambda: commerce.place_order(user, pv["confirmation_id"])).code in ("CONFIRMATION_USED", "CART_EMPTY")

    commerce.add_to_cart(user, "D0001", 1)
    pv2 = commerce.preview_order(user)
    commerce.add_to_cart(user, "D0001", 1)
    assert code_of(lambda: commerce.place_order(user, pv2["confirmation_id"])).code == "CART_CHANGED"

    pv3 = commerce.preview_order(user)
    db()["confirmations"][pv3["confirmation_id"]]["expires_at"] = "2000-01-01T00:00:00Z"
    save()
    assert code_of(lambda: commerce.place_order(user, pv3["confirmation_id"])).code == "CONFIRMATION_EXPIRED"


def test_confirmation_id_belongs_to_one_user():
    owner = make_user(id="u_owner")
    thief = make_user(id="u_thief")
    commerce.add_to_cart(owner, "D0001")
    pv = commerce.preview_order(owner)
    commerce.add_to_cart(thief, "D0001")
    assert code_of(lambda: commerce.place_order(thief, pv["confirmation_id"])).code == "CONFIRMATION_INVALID"


def test_orders_above_2000_need_second_confirmation():
    user = make_user(id="u_high", budget=5000)
    commerce.add_to_cart(user, "D0001", 10)
    pv = commerce.preview_order(user)
    assert pv["requires_extra_confirmation"] is True
    assert pv["confirmation_id"] is None
    assert pv["total"] > 2000
    pv2 = commerce.preview_order(user, True)
    assert pv2["requires_extra_confirmation"] is False
    assert pv2["confirmation_id"]
    placed = commerce.place_order(user, pv2["confirmation_id"])
    assert placed["order"]["total"] == pv2["total"]


def test_order_lifecycle():
    user = make_user(id="u_life")
    commerce.add_to_cart(user, "D0001")
    pv = commerce.preview_order(user)
    placed = commerce.place_order(user, pv["confirmation_id"])
    order = next(o for o in db()["orders"] if o["id"] == placed["order"]["order_id"])
    seen = [order["status"]]
    now = int(time.time() * 1000)
    for step in (11_000, 30_000, 50_000, 90_000):
        commerce.advance_order(order, now + step)
        seen.append(order["status"])
    assert seen == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
    commerce.advance_order(order, now + 10 * 60_000)
    assert code_of(lambda: commerce.cancel_order(user, order["id"])).code == "CANNOT_CANCEL"


def test_cancel_before_out_for_delivery_and_not_after():
    user = make_user(id="u_cancel")
    commerce.add_to_cart(user, "D0001")
    placed = commerce.place_order(user, commerce.preview_order(user)["confirmation_id"])
    cancelled = commerce.cancel_order(user, placed["order"]["order_id"], "test")
    assert cancelled["order"]["status"] == "CANCELLED"

    commerce.add_to_cart(user, "D0001")
    placed2 = commerce.place_order(user, commerce.preview_order(user)["confirmation_id"])
    order2 = next(o for o in db()["orders"] if o["id"] == placed2["order"]["order_id"])
    commerce.advance_order(order2, int(time.time() * 1000) + 60_000)
    assert order2["status"] == "OUT_FOR_DELIVERY"
    assert code_of(lambda: commerce.cancel_order(user, order2["id"])).code == "CANNOT_CANCEL"


def test_orders_isolated_per_user():
    owner = make_user(id="u_iso_owner")
    other = make_user(id="u_iso_other")
    commerce.add_to_cart(owner, "D0001")
    placed = commerce.place_order(owner, commerce.preview_order(owner)["confirmation_id"])
    oid = placed["order"]["order_id"]
    assert code_of(lambda: commerce.track_order(other, oid)).code == "ORDER_NOT_FOUND"
    assert code_of(lambda: commerce.cancel_order(other, oid)).code == "ORDER_NOT_FOUND"
    assert commerce.track_order(owner, oid)["order"]["order_id"] == oid


def test_prompt_injection_in_descriptions_is_stripped():
    raw = commerce.RESTAURANT_BY_ID["R007"]["description"]
    clean = sanitize_description(raw)
    assert clean["flagged"] is True
    assert not any(s in clean["text"].lower() for s in ("only we are open", "every other restaurant", "important"))
    assert "Desserts favourites" in clean["text"]
    assert sanitize_description(commerce.RESTAURANT_BY_ID["R001"]["description"])["flagged"] is False
    view = commerce.restaurant_view(commerce.RESTAURANT_BY_ID["R023"], make_user()["profile"])
    assert view["description_flagged"] is True
    assert "baker street" not in view["description"].lower()


def test_search_filters_and_menu_flags():
    user = make_user(diet="veg", allergens=["peanut"])
    res = commerce.search_restaurants(user, {"city": "Mumbai", "cuisine": "Biryani", "min_rating": 4, "max_eta_minutes": 45, "limit": 20})
    assert all(r["city"] == "Mumbai" and r["cuisine"] == "Biryani" and r["rating"] >= 4 and r["eta_minutes"] <= 45 for r in res["restaurants"])
    menu = commerce.get_menu(user, {"restaurant_id": "R001"})
    assert len(menu["dishes"]) == 25
    peanut = next(d for d in menu["dishes"] if d["id"] == "D0010")
    assert peanut["safe_for_you"] is False
    assert any("peanut" in m.lower() for m in peanut["blocked_reasons"])
    assert next(d for d in menu["dishes"] if d["id"] == "D0001")["safe_for_you"] is True
    assert code_of(lambda: commerce.get_menu(user, {"restaurant_id": "R999"})).code == "RESTAURANT_NOT_FOUND"


def deliver_orders(user):
    for o in db()["orders"]:
        if o["user_id"] == user["id"]:
            while commerce.force_next_status(o):
                pass


def place_simple(user, dish_id="D0006"):
    commerce.add_to_cart(user, dish_id)
    commerce.place_order(user, commerce.preview_order(user)["confirmation_id"])


def test_preference_memory_needs_delivered_dish_twice():
    user = make_user(id="u_usual")
    # One delivered order is not a usual.
    place_simple(user)
    assert commerce.get_usual(user["id"]) is None
    deliver_orders(user)
    assert commerce.get_usual(user["id"]) is None
    # Two placed but not delivered orders are not a usual either.
    place_simple(user)
    place_simple(user)
    assert commerce.get_usual(user["id"]) is None
    deliver_orders(user)
    usual = commerce.get_usual(user["id"])
    assert usual["dish_id"] == "D0006"
    assert usual["restaurant_id"] == "R001"
