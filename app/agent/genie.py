"""Genie chat orchestration: sessions, engine choice, fallback, streaming events."""
from __future__ import annotations

import re
from typing import Any, Callable

from .. import config
from ..auth import sign_token
from ..commerce import get_usual
from ..db import db, new_id, now_iso, save
from .llm import run_llm_agent
from .mcp_client import McpToolClient
from .planner import parse_request, run_planner

Emit = Callable[[str, dict], None]


def internal_base_url() -> str:
    import os

    return os.environ.get("INTERNAL_BASE_URL") or f"http://127.0.0.1:{config.PORT}"


def get_or_create_session(user: dict, session_id: str | None = None) -> dict:
    store = db()
    if session_id:
        existing = store["sessions"].get(session_id)
        if existing and existing["user_id"] == user["id"]:
            return existing
    session = {
        "id": new_id("chat"),
        "user_id": user["id"],
        "messages": [],
        "pending": None,
        "last_preview": None,
        "updated_at": now_iso(),
    }
    store["sessions"][session["id"]] = session
    save()
    return session


def estimate_cost(usage: dict | None) -> float:
    """Estimate LLM cost in rupees. Zero unless prices are configured."""
    import os

    if not usage:
        return 0.0
    in_price = float(os.environ.get("LLM_PRICE_IN_PER_M") or 0)
    out_price = float(os.environ.get("LLM_PRICE_OUT_PER_M") or 0)
    if not in_price and not out_price:
        return 0.0
    return ((usage.get("prompt_tokens") or 0) * in_price + (usage.get("completion_tokens") or 0) * out_price) / 1_000_000


async def handle_chat(user: dict, session: dict, message: str, emit: Emit, base_url: str | None = None) -> dict:
    # Preference memory (G2): "my usual" repeats the dish this user orders most.
    if re.search(r"^(?:my|the)\s+usual\b|\b(?:same as last time|order the usual|repeat my last order)\b", message.strip(), re.I):
        usual = get_usual(user["id"], user["profile"].get("city"))
        if usual:
            message = f"order {usual['name']} from {usual['restaurant_name']}"

    cfg = config.llm_config()
    try:
        client = await McpToolClient.connect(base_url or internal_base_url(), sign_token(user["id"], 300))
    except Exception as exc:
        return {
            "session_id": session["id"],
            "reply": f"I cannot reach the Twiggy tools right now ({exc}). Please try again.",
            "engine": "error",
            "tool_calls": [],
            "pending": session.get("pending"),
        }

    engine = f"llm:{cfg['provider']}:{cfg['model']}" if cfg["enabled"] else "rules"
    try:
        if cfg["enabled"]:
            emit("status", {"engine": engine})
            try:
                outcome = await run_llm_agent(client, user, session, message, emit)
                # If the LLM did not reach a preview or order for an order-like
                # request, use the deterministic planner so the user still gets a
                # concrete result instead of a vague reply.
                if not outcome.get("preview") and not outcome.get("order"):
                    parsed = parse_request(message)
                    order_like = bool(
                        parsed.dish_query
                        or parsed.cuisine
                        or parsed.category
                        or parsed.spice_min is not None
                        or parsed.spice_max is not None
                        or parsed.max_total is not None
                        or parsed.max_eta is not None
                        or re.search(r"\b(order|get me|i want|i'd like|make it)\b", message, re.I)
                    )
                    if order_like:
                        print("[genie] LLM produced no preview; using rules fallback", flush=True)
                        emit("status", {"engine": "rules-fallback"})
                        engine = "rules-fallback"
                        outcome = await run_planner(client, user, session, message, emit)
            except Exception as exc:
                print(f"[genie] LLM failed, using rules fallback: {exc}", flush=True)
                emit("status", {"engine": "rules-fallback", "error": str(exc)})
                engine = "rules-fallback"
                outcome = await run_planner(client, user, session, message, emit)
        else:
            emit("status", {"engine": "rules"})
            outcome = await run_planner(client, user, session, message, emit)
    finally:
        await client.close()

    now = now_iso()
    session["messages"].append({"role": "user", "content": message, "at": now})
    session["messages"].append({"role": "assistant", "content": outcome["reply"], "at": now})
    session["updated_at"] = now
    if len(session["messages"]) > 60:
        session["messages"] = session["messages"][-60:]
    save()

    # Chunked delivery of the reply text over SSE.
    reply = outcome["reply"]
    chunks = re.findall(r"[\s\S]{1,28}", reply) or [reply]
    for chunk in chunks:
        emit("delta", {"text": chunk})

    result: dict[str, Any] = {
        "session_id": session["id"],
        "reply": reply,
        "engine": engine,
        "tool_calls": outcome["tool_calls"],
        "pending": session.get("pending"),
        "preview": outcome.get("preview"),
        "order": outcome.get("order"),
        "usage": outcome.get("usage"),
    }
    emit("done", result)
    return result
