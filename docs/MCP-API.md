# MCP and REST reference

Twiggy Genie exposes the same commerce logic through two surfaces:

- an MCP server at `/mcp`, used by the Genie agent and by external MCP clients;
- a REST API under `/api`, used by the web client.

Both call the functions in `app/commerce.py`, so the guardrails apply to both.

## MCP server

- **Endpoint:** `http://<host>:8787/mcp` (Streamable HTTP, stateless, JSON responses).
- **Auth:** `Authorization: Bearer <token>` on every request. A missing or invalid token gets HTTP 401 before the MCP layer runs. Every tool call runs as the user of that token, so carts, confirmations and orders are separated per user.
- **Typed schemas:** each tool has an input schema from Python type hints (printed by `tools/list`) and an output schema from a Pydantic model. Success returns `structuredContent`. Errors return `isError: true` with `ERROR_CODE: message`.

| Tool | Key inputs | What it does |
|---|---|---|
| `search_restaurants` | `query?`, `city?`, `cuisine?`, `max_eta_minutes?`, `min_rating?`, `max_price?`, `open_only?`, `limit?` | Open restaurants in the user's city with `eta_minutes` (prep + travel) and `safe_dish_count`. Closed restaurants are excluded unless `open_only: false`. |
| `get_menu` | `restaurant_id`, `max_price?`, `query?`, `only_safe?`, `max_eta_minutes?`, `max_spice?`, `min_spice?` | Restaurant + 25 dishes with `veg_type`, `jain_friendly`, `spice_level`, `allergens`, `price`, `prep_minutes`, `eta_minutes`, `safe_for_you`, `blocked_reasons`. |
| `add_to_cart` | `dish_id`, `quantity?`, `replace_cart?` | Validates allergens, diet, restaurant open, city, single-restaurant cart. `replace_cart: true` clears the cart first. |
| `view_cart` | — | Items, subtotal, delivery fee (₹25), total, budget, warnings. |
| `preview_order` | `confirm_high_value?` | Re-validates the cart and returns a summary + `confirmation_id` (valid 10 minutes, single use, bound to user + exact cart hash). Above ₹2,000 it returns `requires_extra_confirmation: true` and **no** id until it is called again with `confirm_high_value: true`. |
| `place_order` | `confirmation_id` | Succeeds only with a valid, unexpired, unused confirmation id for the same cart and an open restaurant. Creates the order in `PLACED` and clears the cart. |
| `track_order` | `order_id?` | Live status + timeline. Defaults to the latest order. |
| `cancel_order` | `order_id?`, `reason?`, `dish_id?` | Cancels while `PLACED`, `ACCEPTED` or `PREPARING` and removes the order items from the live cart. With no active order it empties the live cart. `dish_id` removes only that dish line. Fails at `OUT_FOR_DELIVERY` or later. |

Error codes: `DISH_NOT_SAFE`, `RESTAURANT_CLOSED`, `RESTAURANT_CONFLICT`, `CITY_MISMATCH`, `DISH_NOT_FOUND`, `CART_EMPTY`, `CART_ITEM_NOT_FOUND`, `CONFIRMATION_REQUIRED`, `CONFIRMATION_INVALID`, `CONFIRMATION_USED`, `CONFIRMATION_EXPIRED`, `CART_CHANGED`, `ORDER_NOT_FOUND`, `CANNOT_CANCEL`.

### Using a real MCP client

**MCP Inspector** (works in any browser):

```bash
npx @modelcontextprotocol/inspector
# Transport: Streamable HTTP
# URL: http://127.0.0.1:8787/mcp
# Add header: Authorization: Bearer <token>
```

**Claude Desktop / Cursor** (stdio bridge to the remote server):

```json
{
  "mcpServers": {
    "twiggy": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://127.0.0.1:8787/mcp", "--header", "Authorization: Bearer <TOKEN>"]
    }
  }
}
```

For a deployed host, replace `http://127.0.0.1:8787` with the public URL. `scripts/smoke_mcp.py` is a full end-to-end check with the official Python SDK client (`streamable_http_client` + `ClientSession`).

## REST API

| Method & path | Auth | Purpose |
|---|---|---|
| `POST /api/eval/token` | none | Fresh eval user + bearer token. It is open on any deployment that runs the app, so treat it as a test hook, not a feature. |
| `POST /api/auth/signup`, `POST /api/auth/login` | none | Sign up / log in (scrypt password hashing, HMAC-SHA256 tokens). |
| `GET /api/me`, `PUT /api/me` | Bearer | Read/update name, address, city, diet, allergens, default budget. |
| `GET /api/restaurants`, `GET /api/restaurants/{id}/menu` | optional | Browse the catalogue. |
| `GET /api/cart`, `POST /api/cart/items` | Bearer | Cart operations. |
| `POST /api/orders/preview`, `POST /api/orders` | Bearer | Preview / place order. |
| `GET /api/orders`, `GET /api/orders/{id}`, `POST /api/orders/{id}/cancel` | Bearer | Orders. |
| `POST /api/orders/{id}/advance` | Bearer | Simulator control: push to the next status now. |
| `GET /api/orders/{id}/stream?token=...` | token query | SSE live order status. |
| `POST /api/chat` | Bearer | Genie chat. SSE by default (`status`, `tool_call`, `tool_result`, `cart`, `delta`, `preview`, `order`, `done`, `error`); `stream: false` returns one JSON with the full trace. |
| `GET /api/sessions/{id}` | Bearer | Chat history / pending state. |
| `GET /healthz` | none | Health + counts + `storage` (`file` or `postgres`). |
| `/mcp` | Bearer | MCP Streamable HTTP. |

**Order lifecycle:** `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED` (or `CANCELLED` before `OUT_FOR_DELIVERY`). The simulator moves orders by elapsed time (10 s / 25 s / 45 s / 75 s by default, set by `SIM_*_MS`), on a 2-second tick and on every read. `POST /api/orders/{id}/advance` forces the next step.

**ETA:** `ETA = prep_minutes + ceil(distance_km / 30 km/h × 60)`, where distance is the haversine distance from the user's address to the restaurant (`lat`/`lng`). The user location comes from the profile and defaults to the city centre.

## Test token

```bash
curl -s -X POST http://127.0.0.1:8787/api/eval/token -H "Content-Type: application/json" -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# -> {"token":"eyJ...","user_id":"u_eval_...","profile":{...}}
```

`POST /api/eval/token` creates a **fresh user** with that profile and returns `{"token": "..."}`. `diet` is one of `veg | jain | eggetarian | nonveg`. `city` is one of Bengaluru, Mumbai, Delhi, Hyderabad, Chennai, Pune. Optional extras: `address`, `lat`, `lng`. Use the token as `Authorization: Bearer <token>` for `/mcp` and all user REST routes.

Human users use `POST /api/auth/signup` and `POST /api/auth/login`; both return a bearer token too.

## Confirmation records

`preview_order` writes a server-side record (`id`, `user_id`, `cart_hash`, `total`, `expires_at`, `used`). `place_order` re-checks all of it in code: the id exists and belongs to the caller, it is not used, it is not expired, the cart hash is unchanged, the restaurant is still open and every dish is still safe.

`cart_hash = sha256({restaurant_id, sorted [dish_id, quantity], total})`. Any cart change between preview and placement makes `place_order` fail with `CART_CHANGED`.

The confirmation id proves that a preview was made for that cart. It does **not** prove that a person agreed to the order: a direct REST or MCP caller with a valid token can call `preview_order(confirm_high_value=true)` and then `place_order` without any human in the loop. The conversational check sits in the Genie agent layer, not in the commerce server. See `ARCHITECTURE.md` for the state machine.
