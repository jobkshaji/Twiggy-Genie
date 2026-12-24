"""FastAPI app: auth, eval token, commerce REST, chat SSE, live order SSE, MCP mount, static UI."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from mcp.server.transport_security import TransportSecuritySettings

from . import commerce, config
from . import weather

try:
    import vosk
    _VOSK_AVAILABLE = True
except Exception:
    vosk = None
    _VOSK_AVAILABLE = False
from .agent.genie import get_or_create_session, handle_chat
from .auth import bearer_from_header, hash_password, public_user, sign_token, user_from_token, verify_password
from .commerce import (
    CommerceError,
    add_to_cart,
    advance_order,
    cancel_order,
    get_menu,
    get_usual,
    list_orders,
    normalize_allergen,
    order_view,
    place_order,
    preview_order,
    sanitize_city,
    search_restaurants,
    simulator_loop,
    subscribe_order,
    track_order,
    unsubscribe_order,
    view_cart,
)
from .config import CITY_CENTERS, DIETS
from .db import db, new_id, now_iso, public_session, save, storage_mode
from .mcp_server import mcp_server

# ---------------------------------------------------------------------------
# MCP app (Streamable HTTP, JSON responses, stateless) + bearer auth guard
# ---------------------------------------------------------------------------

mcp_app = mcp_server.streamable_http_app(
    streamable_http_path="/mcp",
    json_response=True,
    stateless_http=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


class McpAuthMiddleware:
    """Reject /mcp requests without a valid bearer token at the HTTP layer."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
            user = user_from_token(bearer_from_header(headers.get("authorization")))
            if not user:
                response = JSONResponse(
                    {
                        "jsonrpc": "2.0",
                        "error": {
                            "code": -32001,
                            "message": "Unauthorized: send Authorization: Bearer <token>. Get a token from POST /api/eval/token or /api/auth/login.",
                        },
                        "id": None,
                    },
                    status_code=401,
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


# ---------------------------------------------------------------------------
# App + lifespan
# ---------------------------------------------------------------------------

def _repair_profiles() -> None:
    """Fix saved profiles whose coordinates do not match their city.

    Older saves kept the previous city coordinates after a city change. Reset
    those to the city centre and drop chat state from the old profile.
    """
    changed = False
    for u in db()["users"]:
        p = u.get("profile") or {}
        center = CITY_CENTERS.get(p.get("city"))
        lat, lng = p.get("lat"), p.get("lng")
        if not center or not isinstance(lat, (int, float)) or not isinstance(lng, (int, float)):
            continue
        if commerce.haversine_km({"lat": lat, "lng": lng}, center) <= 150:
            continue
        p["lat"], p["lng"] = center["lat"], center["lng"]
        changed = True
        for sess in db()["sessions"].values():
            if sess.get("user_id") == u["id"]:
                sess["messages"] = []
                sess["pending"] = None
                sess["last_preview"] = None
                sess.pop("budget_cap", None)
        cart = db()["carts"].get(u["id"])
        if cart and cart.get("items"):
            kept = []
            for it in cart["items"]:
                dish = commerce.DISH_BY_ID.get(it["dish_id"])
                rest = commerce.RESTAURANT_BY_ID.get(dish["restaurant_id"]) if dish else None
                if rest and rest["city"].lower() == p["city"].lower():
                    kept.append(it)
            cart["items"] = kept
            cart["restaurant_id"] = commerce.DISH_BY_ID[kept[0]["dish_id"]]["restaurant_id"] if kept else None
    if changed:
        save()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Load the state at boot (file, or Postgres when DATABASE_URL is set) so the
    # first request and the health check do not wait for a sleeping database.
    await asyncio.to_thread(db)
    print(f"[storage] state loaded from {storage_mode()}", flush=True)
    _repair_profiles()
    async with mcp_server.session_manager.run():
        task = asyncio.create_task(simulator_loop())
        try:
            yield
        finally:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass


app = FastAPI(title="Twiggy Genie", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "Accept", "Mcp-Session-Id", "Last-Event-ID"],
    expose_headers=["Mcp-Session-Id"],
)

SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


@app.exception_handler(CommerceError)
async def commerce_error_handler(_request: Request, exc: CommerceError):
    return JSONResponse(
        {"error": exc.code, "message": exc.message, "details": exc.details},
        status_code=exc.status,
    )


async def _json_body(request: Request) -> dict:
    try:
        data = await request.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


# ---------------------------------------------------------------------------
# Profile helpers
# ---------------------------------------------------------------------------

_DIET_ALIASES = {
    "vegetarian": "veg",
    "vegan": "veg",
    "non-veg": "nonveg",
    "non veg": "nonveg",
    "non_veg": "nonveg",
    "non-vegetarian": "nonveg",
    "egg": "eggetarian",
}


def build_profile(data: dict | None, strict_diet: bool = False, fallback_diet: str | None = None) -> dict:
    raw = data or {}
    # Aliases (Bangalore, Bombay, ...) are mapped; an unknown city falls back to Bengaluru.
    city = sanitize_city(raw.get("city")) or "Bengaluru"
    if city not in CITY_CENTERS:
        city = "Bengaluru"
    raw_diet = raw.get("diet")
    if isinstance(raw_diet, str):
        raw_diet = raw_diet.lower().strip()
        raw_diet = _DIET_ALIASES.get(raw_diet, raw_diet)
    diet = raw_diet
    if diet not in DIETS:
        if strict_diet:
            raise CommerceError("INVALID_DIET", f"diet must be one of: {', '.join(DIETS)}.", 400)
        diet = fallback_diet or "nonveg"
    raw_allergens = raw.get("allergens")
    allergens: list[str] = []
    if isinstance(raw_allergens, list):
        for a in raw_allergens:
            norm = normalize_allergen(str(a))
            if norm and norm not in allergens:
                allergens.append(norm)
    try:
        budget_num = float(raw.get("budget"))
    except (TypeError, ValueError):
        budget_num = 0
    budget = round(budget_num) if budget_num > 0 else 500
    center = CITY_CENTERS[city]
    lat = raw.get("lat") if isinstance(raw.get("lat"), (int, float)) else center["lat"]
    lng = raw.get("lng") if isinstance(raw.get("lng"), (int, float)) else center["lng"]
    address = raw.get("address").strip() if isinstance(raw.get("address"), str) and raw.get("address").strip() else f"{city} city centre"
    return {"diet": diet, "allergens": allergens, "city": city, "budget": budget, "address": address, "lat": lat, "lng": lng}


# ---------------------------------------------------------------------------
# Auth helpers + routes (M1)
# ---------------------------------------------------------------------------

def _require_user(request: Request) -> dict:
    token = bearer_from_header(request.headers.get("authorization")) or request.query_params.get("token") or ""
    user = user_from_token(token) if token else None
    if not user:
        raise CommerceError("UNAUTHORIZED", "Send Authorization: Bearer <token>.", 401)
    return user


def _optional_user(request: Request) -> dict | None:
    token = bearer_from_header(request.headers.get("authorization")) or request.query_params.get("token") or ""
    return user_from_token(token) if token else None


@app.post("/api/auth/signup")
async def signup(request: Request):
    body = await _json_body(request)
    email = body.get("email")
    password = body.get("password")
    if not isinstance(email, str) or not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        raise CommerceError("INVALID_EMAIL", "Enter a valid email address.", 400)
    if not isinstance(password, str) or len(password) < 6:
        raise CommerceError("WEAK_PASSWORD", "Password must have at least 6 characters.", 400)
    store = db()
    normalized_email = email.lower().strip()
    if any(u["email"] == normalized_email for u in store["users"]):
        raise CommerceError("EMAIL_TAKEN", "An account with this email already exists.", 409)
    profile_input: dict = {}
    if isinstance(body.get("profile"), dict):
        profile_input.update(body["profile"])
    profile_input.update({k: v for k, v in body.items() if k not in ("profile", "password")})
    profile = build_profile(profile_input)
    name = body.get("name")
    user = {
        "id": f"u_{secrets.token_hex(8)}",
        "email": normalized_email,
        "name": name.strip()[:80] if isinstance(name, str) and name.strip() else "Twiggy user",
        "passwordHash": hash_password(password),
        "is_eval": False,
        "profile": profile,
        "createdAt": now_iso(),
    }
    store["users"].append(user)
    save()
    return JSONResponse({"token": sign_token(user["id"]), "user": public_user(user)}, status_code=201)


@app.post("/api/auth/login")
async def login(request: Request):
    body = await _json_body(request)
    email = str(body.get("email") or "").lower().strip()
    user = next((u for u in db()["users"] if u["email"] == email), None)
    if not user or not verify_password(str(body.get("password") or ""), user.get("passwordHash")):
        raise CommerceError("INVALID_CREDENTIALS", "Wrong email or password.", 401)
    return {"token": sign_token(user["id"]), "user": public_user(user)}


@app.get("/api/me")
async def get_me(request: Request):
    user = _require_user(request)
    return {"user": public_user(user), "usual": get_usual(user["id"], user["profile"].get("city"))}


@app.put("/api/me")
async def update_me(request: Request):
    user = _require_user(request)
    body = await _json_body(request)
    old_profile = dict(user["profile"])
    old_city = old_profile.get("city")
    if isinstance(body.get("name"), str) and body["name"].strip():
        user["name"] = body["name"].strip()[:80]
    merged = {**old_profile, **body}
    nested = body.get("profile") if isinstance(body.get("profile"), dict) else {}
    merged.update(nested)
    has_coords = any("lat" in d or "lng" in d for d in (body, nested))
    if not has_coords:
        # Coordinates always follow the chosen city, so a city change moves the user.
        merged.pop("lat", None)
        merged.pop("lng", None)
    new_city = sanitize_city(merged.get("city")) or old_city or "Bengaluru"
    if new_city not in CITY_CENTERS:
        new_city = old_city or "Bengaluru"
    if new_city != old_city:
        if not str(body.get("address") or nested.get("address") or "").strip():
            merged["address"] = f"{new_city} city centre"
        # Drop cart lines that belong to the old city.
        cart = db()["carts"].get(user["id"])
        if cart and cart.get("items"):
            kept = []
            for it in cart["items"]:
                dish = commerce.DISH_BY_ID.get(it["dish_id"])
                rest = commerce.RESTAURANT_BY_ID.get(dish["restaurant_id"]) if dish else None
                if rest and rest["city"].lower() == new_city.lower():
                    kept.append(it)
            if len(kept) != len(cart["items"]):
                cart["items"] = kept
                cart["restaurant_id"] = (
                    commerce.DISH_BY_ID[kept[0]["dish_id"]]["restaurant_id"] if kept else None
                )
                save()
    user["profile"] = build_profile(merged, fallback_diet=old_profile.get("diet"))
    # Profile changed: old chat state (pending previews, cap, history) must not
    # leak the previous profile values into new replies.
    changed = any(user["profile"].get(k) != old_profile.get(k) for k in ("city", "diet", "allergens", "budget", "lat", "lng"))
    if changed:
        for sess in db()["sessions"].values():
            if sess.get("user_id") == user["id"]:
                sess["messages"] = []
                sess["pending"] = None
                sess["last_preview"] = None
                sess.pop("budget_cap", None)
        for cid, conf in db()["confirmations"].items():
            if conf.get("user_id") == user["id"] and not conf.get("used"):
                conf["used"] = True
                conf["used_at"] = now_iso()
    save()
    return {"user": public_user(user)}


@app.post("/api/eval/token")
async def eval_token(request: Request):
    """Fixed contract for automated tests: create a fresh user and return a bearer token."""
    body = await _json_body(request)
    profile = build_profile(body, strict_diet=True)
    store = db()
    user = {
        "id": f"u_eval_{secrets.token_hex(8)}",
        "email": f"eval_{secrets.token_hex(6)}@eval.twiggy.local",
        "name": "Eval user",
        "passwordHash": None,
        "is_eval": True,
        "profile": profile,
        "createdAt": now_iso(),
    }
    store["users"].append(user)
    save()
    return JSONResponse({"token": sign_token(user["id"]), "user_id": user["id"], "profile": profile}, status_code=200)


# ---------------------------------------------------------------------------
# Commerce REST routes (M2)
# ---------------------------------------------------------------------------

def _guest_user(city: str | None) -> dict:
    c = sanitize_city(city) or "Bengaluru"
    if c not in CITY_CENTERS:
        c = "Bengaluru"
    center = CITY_CENTERS[c]
    return {
        "id": "guest",
        "email": "guest@local",
        "name": "Guest",
        "passwordHash": None,
        "is_eval": False,
        "profile": {"diet": "nonveg", "allergens": [], "city": c, "budget": 500, "address": f"{c} city centre", "lat": center["lat"], "lng": center["lng"]},
        "createdAt": now_iso(),
    }


@app.get("/api/restaurants")
async def restaurants_list(request: Request):
    user = _optional_user(request) or _guest_user(request.query_params.get("city"))
    qp = request.query_params
    filters: dict[str, Any] = {
        "city": qp.get("city"),
        "cuisine": qp.get("cuisine"),
        "query": qp.get("query"),
        "limit": int(qp["limit"]) if qp.get("limit") else 20,
    }
    if qp.get("min_rating"):
        filters["min_rating"] = float(qp["min_rating"])
    if qp.get("max_eta_minutes"):
        filters["max_eta_minutes"] = float(qp["max_eta_minutes"])
    return search_restaurants(user, filters)


@app.get("/api/restaurants/{restaurant_id}/menu")
async def restaurant_menu(restaurant_id: str, request: Request):
    user = _optional_user(request) or _guest_user(request.query_params.get("city"))
    return get_menu(user, {"restaurant_id": restaurant_id})


@app.post("/api/cart/items")
async def cart_add(request: Request):
    user = _require_user(request)
    body = await _json_body(request)
    return add_to_cart(user, body.get("dish_id"), body.get("quantity"), bool(body.get("replace_cart")))


@app.get("/api/cart")
async def cart_get(request: Request):
    user = _require_user(request)
    return view_cart(user)


@app.post("/api/orders/preview")
async def orders_preview(request: Request):
    user = _require_user(request)
    body = await _json_body(request)
    return preview_order(user, bool(body.get("confirm_high_value")))


@app.post("/api/orders")
async def orders_place(request: Request):
    user = _require_user(request)
    body = await _json_body(request)
    return JSONResponse(place_order(user, body.get("confirmation_id")), status_code=201)


@app.get("/api/orders")
async def orders_list(request: Request):
    user = _require_user(request)
    return list_orders(user)


@app.get("/api/orders/{order_id}")
async def orders_track(order_id: str, request: Request):
    user = _require_user(request)
    return track_order(user, order_id)


@app.post("/api/orders/{order_id}/cancel")
async def orders_cancel(order_id: str, request: Request):
    user = _require_user(request)
    body = await _json_body(request)
    return cancel_order(user, order_id, body.get("reason"))


@app.post("/api/orders/{order_id}/advance")
async def orders_advance(order_id: str, request: Request):
    user = _require_user(request)
    order = next((o for o in db()["orders"] if o["id"] == order_id and o["user_id"] == user["id"]), None)
    if not order:
        raise CommerceError("ORDER_NOT_FOUND", f"No order {order_id} for this user.", 404)
    commerce.force_next_status(order)
    return {"order": order_view(order)}


@app.get("/api/orders/{order_id}/stream")
async def orders_stream(order_id: str, request: Request):
    """Live order status via Server-Sent Events (G3)."""
    token = bearer_from_header(request.headers.get("authorization")) or request.query_params.get("token") or ""
    user = user_from_token(token) if token else None
    if not user:
        return JSONResponse({"error": "UNAUTHORIZED"}, status_code=401)
    order = next((o for o in db()["orders"] if o["id"] == order_id and o["user_id"] == user["id"]), None)
    if not order:
        return JSONResponse({"error": "ORDER_NOT_FOUND"}, status_code=404)

    async def gen():
        advance_order(order)
        queue = subscribe_order(order_id)
        try:
            yield f"event: order\ndata: {json.dumps(order_view(order))}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    view = await asyncio.wait_for(queue.get(), timeout=10.0)
                    yield f"event: order\ndata: {json.dumps(view)}\n\n"
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            unsubscribe_order(order_id, queue)

    return StreamingResponse(gen(), media_type="text/event-stream", headers=SSE_HEADERS)


@app.get("/healthz")
async def healthz():
    enabled = config.llm_config()["enabled"]
    return {
        "ok": True,
        "restaurants": len(commerce.RESTAURANTS),
        "dishes": len(commerce.DISHES),
        "users": len(db()["users"]),
        "llm": bool(enabled),
        "storage": storage_mode(),
    }


@app.get("/api/weather")
async def weather_now(request: Request):
    user = _optional_user(request)
    if user:
        profile = user["profile"]
    else:
        city = request.query_params.get("city")
        c = commerce.sanitize_city(city) if city else "Bengaluru"
        if c not in config.CITY_CENTERS:
            c = "Bengaluru"
        center = config.CITY_CENTERS[c]
        profile = {"city": c, "lat": center["lat"], "lng": center["lng"]}
    return weather.context_for_profile(profile)


# ---------------------------------------------------------------------------
# Voice transcription (offline, Vosk)
# ---------------------------------------------------------------------------

_VOSK_MODEL = None


def _vosk_model():
    global _VOSK_MODEL
    if _VOSK_MODEL is not None:
        return _VOSK_MODEL
    if not _VOSK_AVAILABLE:
        return None
    import os
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    model_dir = os.path.join(base, "models", "vosk-model-small-en-us-0.15")
    if not os.path.isdir(model_dir):
        return None
    _VOSK_MODEL = vosk.Model(model_dir)
    return _VOSK_MODEL


@app.post("/api/transcribe")
async def transcribe(request: Request):
    user = _require_user(request)
    body = await request.body()
    if not body:
        raise CommerceError("EMPTY_AUDIO", "No audio received.", 400)
    model = _vosk_model()
    if model is None:
        raise CommerceError("NO_MODEL", "Speech model is not available on the server.", 503)
    rec = vosk.KaldiRecognizer(model, 16000)
    rec.AcceptWaveform(body)
    result = json.loads(rec.FinalResult())
    return {"text": (result.get("text") or "").strip()}


# ---------------------------------------------------------------------------
# Genie chat routes (M4)
# ---------------------------------------------------------------------------

def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@app.get("/api/sessions/{session_id}")
async def session_get(session_id: str, request: Request):
    user = _require_user(request)
    session = db()["sessions"].get(session_id)
    if not session or session["user_id"] != user["id"]:
        raise CommerceError("SESSION_NOT_FOUND", "No such chat session.", 404)
    return {"session": public_session(session)}


@app.post("/api/chat")
async def chat(request: Request):
    user = _require_user(request)
    body = await _json_body(request)
    message = body.get("message")
    if not isinstance(message, str) or not message.strip():
        raise CommerceError("INVALID_MESSAGE", "message must be a non-empty string.", 400)
    if len(message) > 2000:
        raise CommerceError("INVALID_MESSAGE", "message is too long (max 2000 characters).", 400)
    session_id = body.get("session_id") if isinstance(body.get("session_id"), str) else None
    session = get_or_create_session(user, session_id)
    base_url = os.environ.get("INTERNAL_BASE_URL") or str(request.base_url).rstrip("/")

    if body.get("stream") is False:
        events: list[dict] = []

        def collect(event: str, data: dict) -> None:
            events.append({"event": event, "data": data})

        result = await handle_chat(user, session, message, collect, base_url=base_url)
        return {**result, "events": events}

    queue: asyncio.Queue = asyncio.Queue()

    def emit(event: str, data: dict) -> None:
        queue.put_nowait((event, data))

    async def runner() -> None:
        try:
            await handle_chat(user, session, message, emit, base_url=base_url)
        except Exception as exc:  # surface as SSE error event
            print(f"[chat error] {exc}", flush=True)
            queue.put_nowait(("error", {"message": str(exc)}))
        finally:
            queue.put_nowait(None)

    async def gen():
        yield ": connected\n\n"
        task = asyncio.create_task(runner())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                event, data = item
                yield _sse(event, data)
        finally:
            await task

    return StreamingResponse(gen(), media_type="text/event-stream", headers=SSE_HEADERS)


# ---------------------------------------------------------------------------
# Static Genie web app + MCP mount (MCP last so it does not shadow API routes)
# ---------------------------------------------------------------------------

# The browser must ask for the files each time, so a changed page shows at once.
NO_CACHE = {"Cache-Control": "no-store"}


def _asset_hash(name: str) -> str:
    """Short hash of a static file, so a changed file gets a new URL."""
    return hashlib.sha1((config.PUBLIC_DIR / name).read_bytes()).hexdigest()[:10]


@app.get("/")
async def index():
    # Put the current content hash in the asset URLs. The browser then cannot
    # keep old code after a change, and nobody has to bump a version by hand.
    html = (config.PUBLIC_DIR / "index.html").read_text(encoding="utf-8")
    html = (
        html.replace("__MR_HASH__", _asset_hash("message-renderer.js"))
        .replace("__JS_HASH__", _asset_hash("app.js"))
        .replace("__CSS_HASH__", _asset_hash("styles.css"))
    )
    return HTMLResponse(html, headers=NO_CACHE)


@app.get("/message-renderer.js")
async def message_renderer_js():
    return FileResponse(config.PUBLIC_DIR / "message-renderer.js", media_type="application/javascript", headers=NO_CACHE)


@app.get("/app.js")
async def app_js():
    return FileResponse(config.PUBLIC_DIR / "app.js", media_type="application/javascript", headers=NO_CACHE)


@app.get("/styles.css")
async def styles_css():
    return FileResponse(config.PUBLIC_DIR / "styles.css", media_type="text/css", headers=NO_CACHE)


app.mount("/", McpAuthMiddleware(mcp_app))


if __name__ == "__main__":
    uvicorn.run(app, host=config.HOST, port=config.PORT, log_level="info")
