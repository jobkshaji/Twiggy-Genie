# Architecture

## Components

```
                    ┌─────────────────────────────────────┐
  Browser (Genie) ──┤ FastAPI app (app/server.py)         │
                    │  /api/auth /api/me                  │
                    │  /api/eval/token                    │
                    │  /api/restaurants /api/cart         │
                    │  /api/orders (+ SSE stream)         │
                    │  /api/chat  (SSE)                   │
                    └───────┬───────────────┬─────────────┘
                            │               │
              Genie agent (rules/LLM)       │ REST handlers call commerce directly
              app/agent/genie.py            ▼
                            │       ┌──────────────────┐
                            │       │ app/commerce.py  │──► data/db.json (users, carts,
                            │       │ guardrails,      │    confirmations, orders, sessions)
                            │       │ ETA, simulator   │──► data/seed/*.json (read-only)
                            │       └──────────────────┘
                            │ MCP client (app/agent/mcp_client.py: Streamable HTTP + bearer)
                            ▼
                    /mcp  ──► app/mcp_server.py: MCPServer "twiggy-commerce" (official Python SDK)
                                                             (search_restaurants, get_menu, add_to_cart, view_cart,
                                preview_order, place_order, track_order, cancel_order)
```

- The **commerce core** (`app/commerce.py`) is shared by the REST API and the MCP tools. Both paths call the same functions, so guardrails apply equally.
- **Genie never imports commerce functions.** It connects to `http://127.0.0.1:$PORT/mcp` (or the request's own base URL) with a short-lived token signed for the user and calls the 8 tools through the official MCP Python client. The smoke test and eval use the same MCP client, so the MCP surface is exercised on every run.
- The MCP Streamable HTTP app is mounted at `/` inside FastAPI (after all API routes) and wrapped in a small ASGI middleware that returns HTTP 401 for missing or invalid bearer tokens. `stateless_http=True` and `json_response=True` keep it simple to scale.
- State is a single JSON document (`data/db.json`) written atomically (temp file + rename). When `DATABASE_URL` is set, the same document is mirrored into one Postgres row (`twiggy_state`), which is the source of truth at startup. A failed load is never overwritten. The dataset is ~1 MB and read once at boot. This keeps local setup and tests dependency-free; swap `app/db.py` for SQLite/Postgres without touching commerce or MCP.

## Files

| File | Role |
|---|---|
| `app/config.py` | Env config, pricing/simulator constants, LLM provider selection, city centres |
| `app/db.py` | state persistence: JSON file, plus a Postgres mirror when `DATABASE_URL` is set |
| `app/pg.py` | optional Postgres store (one JSONB row) for hosts with no disk |
| `app/auth.py` | scrypt password hashes, HMAC-SHA256 bearer tokens, user lookup |
| `app/sanitize.py` | Prompt-injection stripping for restaurant descriptions |
| `app/commerce.py` | Seed data, ETA, guardrails, cart, preview/confirmations, orders, simulator, SSE subscribers, usual-dish memory |
| `app/outputs.py` | Pydantic output models for the MCP tools (typed output schemas) |
| `app/mcp_server.py` | `MCPServer` with the 8 typed tools, bearer auth from `ctx.headers`, `ToolError` for errors |
| `app/agent/mcp_client.py` | MCP Streamable HTTP client (`httpx2` + `mcp.client.session.ClientSession`) |
| `app/agent/planner.py` | Deterministic Genie planner (intent parsing, clarify/refuse/confirm flow) |
| `app/agent/llm.py` | OpenAI-compatible LLM agent with code-level confirmation gates, compact tool results, 429 retry |
| `app/agent/genie.py` | Chat sessions, engine choice, fallback, streaming events |
| `app/server.py` | FastAPI app: auth, eval token, commerce REST, chat SSE, order SSE, MCP mount, static UI |
| `public/` | Genie web client (HTML/CSS/JS, no build step) |
| `public/message-renderer.js` | Content-aware chat renderer: turns a plain reply into prose, lists, option cards, order summaries, tables, code blocks, callouts, progress steps and question chips. Falls back to text when no pattern matches. |
| `scripts/eval.py` | M6 eval harness |
| `scripts/smoke_mcp.py` | Real MCP client smoke test |
| `tests/test_commerce.py` | pytest unit tests |
| `docs/MCP-API.md` | MCP tools, error codes, REST routes, test token |
| `docs/EVALUATION.md` | eval harness, runs, failure groups, dataset quirks |
| `docs/DEPLOYMENT.md` | Docker, Render, Postgres storage, health check |

## Data model

| Entity | Key fields |
|---|---|
| User | `id`, `email`, `name`, `passwordHash` (scrypt), `is_eval`, `profile { diet, allergens[], city, budget, address, lat, lng }` |
| Cart | one per user: `restaurant_id`, `items [{ dish_id, quantity }]` — single restaurant per order |
| Confirmation | `id` (`cfm_` + 24 hex), `user_id`, `cart_hash`, `restaurant_id`, `total`, `high_value`, `expires_at`, `used`, `order_id` |
| Order | `id` (`TW-…`), `user_id`, `restaurant_*`, `items[]` with prices snapshot, `subtotal`, `delivery_fee`, `total`, `status`, `placed_at`, `expected_at`, `events[]`, `scheduled[]`, `confirmation_id` |
| Chat session | `id`, `user_id`, `messages[]`, `pending { type: confirm_order \| high_value \| clarify, confirmation_id?, original_text?, … }`, `last_preview` |

Allergen values are normalised at the boundary (`normalize_allergen`), so `"peanuts"`, `"Peanut"` and `"peanut"` are the same guardrail key.

## Confirmation state machine

```
cart ──preview_order()──► total <= 2000 ──► confirmation id (10 min, single use, cart-bound)
                     └──► total >  2000 ──► requires_extra_confirmation (no id)
                                              │ user says yes again
                                              ▼
                                    preview_order(confirm_high_value=true) ──► id
id ──place_order(id)──► checks: exists, owned by caller, unused, unexpired,
                         cart hash equal (same items + quantities + total),
                         restaurant open, every dish safe
                     └──► Order PLACED, confirmation marked used, cart cleared
```

`cart_hash = sha256({restaurant_id, sorted [dish_id, quantity], total})`. Any change to the cart between preview and placement (another add, profile change) makes `place_order` fail with `CART_CHANGED`.

### Why the confirmation id lives in code

The model is not trusted to "remember to ask". `place_order` has no path to success without a confirmation record that only `preview_order` can create, after the cart passed validation. The record is server-side, tied to the authenticated user, the exact cart, a 10-minute expiry and a single use. Even a prompt-injected or hallucinating agent that calls `place_order` directly gets `CONFIRMATION_REQUIRED`/`CONFIRMATION_INVALID`, and an agent that tries to reuse an old id gets `CONFIRMATION_USED`/`CART_CHANGED`. On top of that, Genie's LLM layer refuses to forward `place_order` to MCP unless the previous assistant turn showed a preview and the current user message is affirmative (`app/agent/llm.py` gate; the rules planner only calls it from the `yes` branch).

## Guardrails as data flow

1. **Input normalisation** — token → user; body validated by Pydantic/FastAPI at MCP; profile validated at signup / eval token.
2. **Read path** — `sanitize_description` removes instruction-like sentences from restaurant descriptions before they appear in `search_restaurants` / `get_menu` output; `description_flagged` records that something was removed. Dish and restaurant names are plain data.
3. **Write path** — `add_to_cart`, `preview_order` and `place_order` call `check_dish_for_user(dish, profile)` and the restaurant `is_open`/city checks. The profile is read from the database, not from the conversation, so text in chat cannot weaken it.
4. **Value path** — `preview_order` blocks above ₹2,000 without the explicit second flag; the LLM gateway only allows that flag after an affirmative reply to a high-value preview.
5. **Isolation** — cart keyed by `user_id`; orders/confirmations/sessions filtered by `user_id`; each `/mcp` request runs as the bearer token's user (`ctx.headers` → `user_from_token`), and the HTTP layer rejects requests without a valid token.

## Agent: when to ask vs when to act

Both engines follow the same decision ladder:

1. Pending confirmation + affirmative → `place_order` with the stored id. Pending + negative → cancel the pending flow, keep the cart.
2. Pending high-value + affirmative → `preview_order(confirm_high_value=true)` then `place_order`.
3. Track/cancel/remove keywords → `track_order` / `cancel_order`. Cancelling also removes the order items from the live cart; with no active order it empties the live cart.
4. Edit requests (`make it two`, `swap X for Y`) → `view_cart` (+ `get_menu`) and rebuild the cart; if the cart is empty → one clarifying question.
5. Clarify follow-up → merge the stored `original_text` with the answer and re-parse.
6. Named restaurant → look it up in the user's city. Not found → say so with real open options, ask one question. Closed → refuse, offer open options.
7. No constraint at all (no cuisine, dish, category, restaurant, spice, budget, ETA, diet or allergen) → ask exactly one clarifying question and remember the request.
8. Otherwise act: `search_restaurants` → `get_menu` (widen to remaining restaurants if nothing matched) → filter by safety, spice, budget, ETA, dish/category → pick best rated (then cheaper, then faster) → `add_to_cart(replace_cart=true)` → `preview_order` → show summary and wait for `"yes"`.
9. If matching dishes exist but all are unsafe → refuse with the concrete reason and offer the best safe alternative (clinical fallback: same cuisine first). Never add the unsafe dish.
10. If no dish matches at all (dish not sold in city, cuisine absent) → say so and offer the closest safe alternative, or explain which constraint (budget/ETA) blocked it.

The LLM engine receives the same policy as a prompt, but steps 1, 2 and the guardrails are also enforced in code. Tool results are compacted before they enter model history, older tool results are dropped, repeated identical calls and more than 2 searches/menus per turn are refused, and HTTP 429/503 responses are retried after the wait time (free LLM tiers such as Groq have small tokens-per-minute limits). If the LLM call still fails, Genie falls back to the rules planner for that turn and marks the engine as `rules-fallback`.

## Order simulator

`place_order` writes `scheduled` timestamps (`ACCEPTED`, `PREPARING`, `OUT_FOR_DELIVERY`, `DELIVERED`) relative to placement. `advance_order(order, now)` promotes the order when a scheduled time has passed; it runs as an asyncio task on a 2-second tick, on every order read, and can be forced with `POST /api/orders/:id/advance`. Every change publishes to in-process `asyncio.Queue` subscribers, which the SSE endpoint forwards to the browser. `DELIVERED` and `CANCELLED` are terminal.

## ETA and pricing

- Haversine distance from the user's `lat`/`lng` (profile, default city centre) to the restaurant.
- Travel minutes = `max(1, ceil(km / 30 × 60))`; dish ETA = `prep_minutes + travel`; order ETA = max dish ETA in the cart.
- `total = sum(price × quantity) + ₹25 delivery` (tax included in menu prices). Budget is a warning, not a hard block (the agent prefers within budget); the hard limit is ₹2,000 for extra confirmation.

## Eval harness

`scripts/eval.py` spawns an isolated server (temp `DB_FILE`, port 8799), then per intent: `POST /api/eval/token` → `POST /api/chat` (`stream:false`) → optional `"yes"` → asserts each `expect` key against the returned trace, preview, order and reply. Tool calls counted are MCP calls made by the agent across both turns. Cost is derived from token usage when LLM prices are configured. The harness is deterministic with the rules planner, so re-running gives the same pass/fail set.

## Tradeoffs and next steps

- Storage is single-instance: one JSON file plus one Postgres row, last write wins. Multi-instance deployment needs per-row tables.
- The rules planner is deterministic, cheap and fast, but its vocabulary is English and limited to the dataset's dishes/cuisines; the LLM path is the generalisation route (set a key; gates stay in code).
- Sessions keep the last 60 messages in the JSON store; no cross-device resume beyond `/api/sessions/:id`.
- The web client is dependency-free JS; a React/Next.js shell could reuse the same SSE contract.
