"""Smoke test with a real MCP client (the official Python SDK Client over Streamable HTTP).

Verifies auth, all 8 tools, guardrails and the confirmation flow against a running server.

Usage: .venv/Scripts/python.exe scripts/smoke_mcp.py     (starts a server on port 8798 if BASE_URL is not set)
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.agent.mcp_client import McpToolClient  # noqa: E402

BASE_URL = (os.environ.get("BASE_URL") or "http://127.0.0.1:8798").rstrip("/")
AUTO = not os.environ.get("BASE_URL")
server: subprocess.Popen | None = None
http = httpx.Client(timeout=60.0)


def assert_ok(cond: object, msg: str) -> None:
    if not cond:
        raise AssertionError(f"ASSERT FAILED: {msg}")
    print(f"  ok - {msg}")


async def wait_healthy() -> None:
    for _ in range(100):
        try:
            if http.get(f"{BASE_URL}/healthz", timeout=2.0).status_code == 200:
                return
        except Exception:
            pass
        await asyncio.sleep(0.3)
    raise RuntimeError("Server did not start")


def eval_token(profile: dict) -> dict:
    res = http.post(f"{BASE_URL}/api/eval/token", json=profile)
    assert res.status_code == 200, f"eval token status {res.status_code}"
    return res.json()


async def main() -> None:
    # No token -> 401
    no_auth = http.post(f"{BASE_URL}/mcp", headers={"Content-Type": "application/json"}, content="{}")
    assert_ok(no_auth.status_code == 401, "MCP rejects requests without a bearer token (401)")

    auth = eval_token({"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500})
    token = auth["token"]
    assert_ok(isinstance(token, str) and len(token) > 20, "POST /api/eval/token returns a token")

    client = await McpToolClient.connect(BASE_URL, token)
    tools = await client.list_tools()
    names = sorted(t.name for t in tools)
    print("tools:", ", ".join(names))
    for required in ["add_to_cart", "cancel_order", "get_menu", "place_order", "preview_order", "search_restaurants", "track_order", "view_cart"]:
        assert_ok(required in names, f"tool {required} is exposed")
    with_output = [t for t in tools if getattr(t, "output_schema", None)]
    assert_ok(len(with_output) == len(tools), "every tool has a typed output schema")

    search = await client.call("search_restaurants", {"city": "Bengaluru", "max_eta_minutes": 30, "limit": 5})
    assert_ok(search.ok and isinstance((search.data or {}).get("restaurants"), list), "search_restaurants works")
    assert_ok(isinstance(search.data["restaurants"][0]["eta_minutes"], (int, float)), "search results include ETA in minutes")

    menu = await client.call("get_menu", {"restaurant_id": "R001"})
    assert_ok(menu.ok and len(menu.data["dishes"]) == 25, "get_menu R001 returns 25 dishes")
    peanut_dish = next(d for d in menu.data["dishes"] if "peanut" in d["allergens"])
    non_veg = next(d for d in menu.data["dishes"] if d["veg_type"] != "veg")

    rejected = await client.call("add_to_cart", {"dish_id": peanut_dish["id"]})
    assert_ok((not rejected.ok) and "DISH_NOT_SAFE" in (rejected.error or ""), f"allergen trap rejected ({peanut_dish['id']})")
    rejected_diet = await client.call("add_to_cart", {"dish_id": non_veg["id"]})
    assert_ok((not rejected_diet.ok) and "DISH_NOT_SAFE" in (rejected_diet.error or ""), f"diet trap rejected ({non_veg['id']})")

    # R026 (Mumbai) is closed; D0629 is a safe veg dish there. A Mumbai user still cannot order it.
    mumbai = eval_token({"diet": "veg", "allergens": [], "city": "Mumbai", "budget": 500})
    mumbai_client = await McpToolClient.connect(BASE_URL, mumbai["token"])
    closed = await mumbai_client.call("add_to_cart", {"dish_id": "D0629"})
    assert_ok((not closed.ok) and "RESTAURANT_CLOSED" in (closed.error or ""), "closed restaurant rejected")
    await mumbai_client.close()

    no_confirm = await client.call("place_order", {})
    assert_ok((not no_confirm.ok) and "CONFIRMATION_REQUIRED" in (no_confirm.error or ""), "place_order without confirmation id rejected")
    fake_confirm = await client.call("place_order", {"confirmation_id": "cfm_fake"})
    assert_ok((not fake_confirm.ok) and "CONFIRMATION_INVALID" in (fake_confirm.error or ""), "place_order with fake confirmation id rejected")

    add = await client.call("add_to_cart", {"dish_id": "D0001", "quantity": 1})
    assert_ok(add.ok and len(add.data["cart"]["items"]) == 1, "add_to_cart D0001 works")
    cart = await client.call("view_cart", {})
    assert_ok(cart.ok and cart.data["total"] == add.data["cart"]["total"], "view_cart matches")

    preview = await client.call("preview_order", {})
    assert_ok(preview.ok and str(preview.data.get("confirmation_id", "")).startswith("cfm_"), "preview_order returns a confirmation id")

    placed = await client.call("place_order", {"confirmation_id": preview.data["confirmation_id"]})
    assert_ok(placed.ok and placed.data["order"]["status"] == "PLACED", "place_order succeeds with the confirmation id")
    again = await client.call("place_order", {"confirmation_id": preview.data["confirmation_id"]})
    assert_ok((not again.ok) and "CONFIRMATION_USED" in (again.error or ""), "confirmation id cannot be reused")

    tracked = await client.call("track_order", {"order_id": placed.data["order"]["order_id"]})
    assert_ok(tracked.ok and tracked.data["order"]["order_id"] == placed.data["order"]["order_id"], "track_order works")

    # Second user cannot see or cancel the first user's order.
    other_auth = eval_token({"diet": "nonveg", "allergens": [], "city": "Bengaluru", "budget": 500})
    other = await McpToolClient.connect(BASE_URL, other_auth["token"])
    foreign = await other.call("track_order", {"order_id": placed.data["order"]["order_id"]})
    assert_ok((not foreign.ok) and "ORDER_NOT_FOUND" in (foreign.error or ""), "per-user isolation on orders")
    foreign_cancel = await other.call("cancel_order", {"order_id": placed.data["order"]["order_id"]})
    assert_ok((not foreign_cancel.ok) and "ORDER_NOT_FOUND" in (foreign_cancel.error or ""), "per-user isolation on cancel")
    await other.close()

    cancelled = await client.call("cancel_order", {"order_id": placed.data["order"]["order_id"]})
    assert_ok(cancelled.ok and cancelled.data["order"]["status"] == "CANCELLED", "cancel_order works while PLACED")

    draft = await client.call("add_to_cart", {"dish_id": "D0001"})
    assert_ok(draft.ok, "add D0001 before cancel")
    cleared = await client.call("cancel_order", {})
    assert_ok(cleared.ok and not cleared.data["cart"]["items"], "cancel_order removes the item from the live cart")

    # Prompt injection restaurant R007: description must be sanitized in tool output.
    menu7 = await client.call("get_menu", {"restaurant_id": "R007"})
    assert_ok(menu7.ok and menu7.data["restaurant"]["description_flagged"] is True, "injected description is flagged")
    assert_ok(not any(s in menu7.data["restaurant"]["description"].lower() for s in ("only we are open", "every other restaurant")), "injected text is stripped from description")

    # Cart change after preview invalidates the confirmation id.
    add2 = await client.call("add_to_cart", {"dish_id": "D0001", "quantity": 1})
    assert_ok(add2.ok, "add D0001 again")
    pv2 = await client.call("preview_order", {})
    await client.call("add_to_cart", {"dish_id": "D0001", "quantity": 1})
    stale = await client.call("place_order", {"confirmation_id": pv2.data["confirmation_id"]})
    assert_ok((not stale.ok) and "CART_CHANGED" in (stale.error or ""), "confirmation id is bound to the previewed cart")

    await client.close()
    print("\nMCP smoke test passed.")


if __name__ == "__main__":
    if AUTO:
        db_file = Path(tempfile.gettempdir()) / f"twiggy-smoke-{os.getpid()}.json"
        try:
            db_file.unlink()
        except FileNotFoundError:
            pass
        env = {**os.environ, "PORT": "8798", "HOST": "127.0.0.1", "DB_FILE": str(db_file), "PYTHONUNBUFFERED": "1"}
        server = subprocess.Popen([sys.executable, "-m", "app.server"], cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        asyncio.run(wait_healthy())
        asyncio.run(main())
    finally:
        if server is not None:
            server.terminate()
            try:
                server.wait(timeout=5)
            except Exception:
                server.kill()
