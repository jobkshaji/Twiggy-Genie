# Twiggy Genie

Twiggy Genie is a food-delivery stack for Twiggy (6 Indian cities), written in **Python**:

1. **Twiggy Commerce API** — restaurants, menus, carts, orders, guardrails and an order-status simulator, seeded from the dataset (120 restaurants, 3,000 dishes).
2. **Twiggy MCP server** — remote Streamable HTTP endpoint at `/mcp`, authenticated per user, exposing 8 typed tools (official Python MCP SDK, `mcp` 2.4).
3. **Genie** — Twiggy's own web agent (streaming chat, visible tool-call trace, live cart, live order tracking) that orders through the same MCP tools.

![Genie web app with chat, tool calls, live cart and order tracking](docs/screenshots/genie.png)

- Stack: Python 3.12+ (tested on 3.14), FastAPI + Uvicorn, official Python MCP SDK (`mcp`), Pydantic, httpx, file-backed JSON store with a Postgres mirror, vanilla JS web client. It runs with no database (the file copy) and keeps users and orders across restarts when `DATABASE_URL` is set.

- **Live demo:** https://twiggy-genie-1qbe.onrender.com — Render free plan, so it sleeps when idle and the first load takes about 50 seconds. It runs on Neon Postgres: accounts and orders survive restarts and redeploys. Check `GET /healthz`; it reports `"storage":"postgres"` when the database is in use and `"storage":"file"` when it is not.

---

## Quick start

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt     # Windows (use .venv/bin/python on macOS/Linux)
.venv/Scripts/python -m app.server                          # http://127.0.0.1:8787  (Genie app + REST + MCP)
.venv/Scripts/python -m pytest                              # 21 unit tests (guardrails, confirmation flow, lifecycle, isolation, storage)
.venv/Scripts/python scripts/smoke_mcp.py                   # real MCP SDK client against the server (all 8 tools + traps)
.venv/Scripts/python scripts/eval.py                        # 40 sample intents end to end (starts its own server on :8799)
```

Open <http://127.0.0.1:8787>, sign up (city, diet, allergens, budget, address), and chat. For example:

> order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian

Then try `make it two`, `swap the paneer for something less spicy`, `yes`, `where is my order`.

For a container/host, set `HOST=0.0.0.0` and `AUTH_SECRET=<random>`; see [Deployment](#deployment).

---

## Test token (automated tests)

```bash
curl -s -X POST http://127.0.0.1:8787/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# -> {"token":"eyJ...","user_id":"u_eval_...","profile":{...}}
```

`POST /api/eval/token` creates a **fresh user** with that profile and returns `{"token": "..."}`.
`diet` is one of `veg | jain | eggetarian | nonveg`. `city` is one of Bengaluru, Mumbai, Delhi, Hyderabad, Chennai, Pune. Optional extras: `address`, `lat`, `lng`.
Use the token as `Authorization: Bearer <token>` for `/mcp` and all user REST routes.

Human users use `POST /api/auth/signup` and `POST /api/auth/login`; both return a bearer token too.

---

## MCP server

- **Endpoint:** `http://<host>:8787/mcp` (Streamable HTTP, stateless, JSON responses).
- **Auth:** `Authorization: Bearer <token>` on every request. Missing/invalid token → HTTP 401 (rejected before the MCP layer). Every tool call runs as that user; carts, confirmations and orders are isolated per user.
- **Typed schemas:** every tool has a typed input schema (from Python type hints, published in `tools/list`) and a typed output schema (from Pydantic models); success returns `structuredContent`, errors return `isError: true` with `ERROR_CODE: message`.

| Tool | Key inputs | What it does |
|---|---|---|
| `search_restaurants` | `query?`, `city?`, `cuisine?`, `max_eta_minutes?`, `min_rating?`, `max_price?`, `open_only?`, `limit?` | Open restaurants in the user's city with `eta_minutes` (prep + travel) and `safe_dish_count`. Closed restaurants are excluded unless `open_only: false`. |
| `get_menu` | `restaurant_id`, `max_price?`, `query?`, `only_safe?`, `max_eta_minutes?`, `max_spice?`, `min_spice?` | Restaurant + 25 dishes with `veg_type`, `jain_friendly`, `spice_level`, `allergens`, `price`, `prep_minutes`, `eta_minutes`, `safe_for_you`, `blocked_reasons`. |
| `add_to_cart` | `dish_id`, `quantity?`, `replace_cart?` | Validates allergens, diet, restaurant open, city, single-restaurant cart. `replace_cart: true` clears the cart first. |
| `view_cart` | — | Items, subtotal, delivery fee (₹25), total, budget, warnings. |
| `preview_order` | `confirm_high_value?` | Re-validates the cart and returns a summary + `confirmation_id` (valid 10 minutes, single-use, bound to user + exact cart hash). Above ₹2,000 it returns `requires_extra_confirmation: true` and **no** id until called again with `confirm_high_value: true`. |
| `place_order` | `confirmation_id` | Succeeds only with a valid, unexpired, unused confirmation id for the same cart and an open restaurant. Creates the order in `PLACED` and clears the cart. |
| `track_order` | `order_id?` | Live status + timeline; defaults to the latest order. |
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

### Why the confirmation id cannot be bypassed

`preview_order` writes a server-side confirmation record (`id`, `user_id`, `cart_hash`, `total`, `expires_at`, `used`). `place_order` re-checks all of it in code: id exists and belongs to the caller, not used, not expired, cart hash unchanged, restaurant still open, dishes still safe. Prompts cannot fake this. The agent layer adds one more code gate: Genie blocks the `place_order` tool call unless a preview was shown **and** the user's current message is an explicit yes. Tested in `tests/test_commerce.py` and `scripts/smoke_mcp.py`.

---

## REST API

| Method & path | Auth | Purpose |
|---|---|---|
| `POST /api/eval/token` | — | Fresh eval user + bearer token (contract above). |
| `POST /api/auth/signup`, `POST /api/auth/login` | — | Sign up / log in (scrypt password hashing, HMAC-SHA256 tokens). |
| `GET /api/me`, `PUT /api/me` | Bearer | Read/update name, address, city, diet, allergens, default budget. |
| `GET /api/restaurants`, `GET /api/restaurants/{id}/menu` | optional | Browse catalogue. |
| `GET/POST /api/cart`, `POST /api/cart/items` | Bearer | Cart operations. |
| `POST /api/orders/preview`, `POST /api/orders` | Bearer | Preview / place order. |
| `GET /api/orders`, `GET /api/orders/{id}`, `POST /api/orders/{id}/cancel` | Bearer | Orders. |
| `POST /api/orders/{id}/advance` | Bearer | Simulator control: push to the next status now. |
| `GET /api/orders/{id}/stream?token=...` | token query | SSE live order status. |
| `POST /api/chat` | Bearer | Genie chat. SSE by default (`status`, `tool_call`, `tool_result`, `cart`, `delta`, `preview`, `order`, `done`, `error`); `stream: false` returns one JSON with the full trace. |
| `GET /api/sessions/{id}` | Bearer | Chat history / pending state. |
| `GET /healthz` | — | Health + counts. |
| `/mcp` | Bearer | MCP Streamable HTTP. |

**Order lifecycle:** `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED` (or `CANCELLED` before `OUT_FOR_DELIVERY`). The simulator advances orders by elapsed time (10s / 25s / 45s / 75s by default, configurable with `SIM_*_MS`), via a 2-second tick and on every read; `POST /api/orders/{id}/advance` forces the next step.

**ETA:** `ETA = prep_minutes + ceil(distance_km / 30 km/h × 60)`, where distance is haversine from the user's address to the restaurant (`lat`/`lng`). User location comes from the profile (`lat`/`lng` default to the city centre).

---

## Genie agent

- **Engine:** if an LLM key is set (`LLM_API_KEY` + optional `LLM_BASE_URL`/`LLM_MODEL`, or `OPENROUTER_API_KEY`, `GROQ_API_KEY`, `GEMINI_API_KEY`), Genie runs an OpenAI-compatible tool-calling loop using tools discovered from `/mcp`. Without a key (or if the LLM call fails), it uses the built-in deterministic planner. Both engines act **only** through the MCP tools over HTTP with the user's token.
- **Multi-turn:** `"make it two"` tops up the last cart line; `"swap the paneer for something less spicy"` rebuilds the cart with a safe, milder dish from the same restaurant; `"my usual"` repeats the dish the user orders most (preference memory, G2); `"where is my order"` / `"cancel my order"` use the order tools; cancelling also removes the items from the live cart.
- **Clarifying question:** with no cuisine, dish, category, budget, ETA, diet or allergen hint (e.g. `"something nice"`), or `"make it two"` with an empty cart, Genie asks exactly one question and remembers the original text to merge with the answer.
- **Confirmation:** Genie always ends a selection with `preview_order`, shows items, fee, total and ETA, and waits for `"yes"`. `"no"` keeps the cart. Above ₹2,000 it asks a second time, then calls `preview_order(confirm_high_value=true)` and places the order.
- **Refusal / alternative:** if the requested dish exists but breaks diet or allergens, Genie names the reason (e.g. "contains egg, which is one of your allergens") and offers a safe alternative instead of adding it.
- **Streaming (G1):** `POST /api/chat` streams SSE events live while tools run: `tool_call` → `tool_result` → `delta` text chunks → `preview`/`order` → `done`. The web UI shows a collapsible tool-call trace with arguments and results.
- **Live tracking (G3):** the UI opens an SSE stream to `/api/orders/{id}/stream`; the simulator pushes each status change into the Order tracking card (and the chat announces the order).

---

## Guardrails (in code, not only in prompts)

| Guardrail | Where it is enforced |
|---|---|
| Never add a dish with a profile allergen | `check_dish_for_user` in `app/commerce.py`, called by `add_to_cart`, `preview_order`, `place_order`; returns `DISH_NOT_SAFE` with the offending allergen. Allergen names are normalised (`peanuts → peanut`, `milk → dairy`, …). |
| Never break the diet | Same function: `veg` → only `veg`; `jain` → `veg` **and** `jain_friendly`; `eggetarian` → `veg` or `egg`; `nonveg` → all. |
| Ask again above ₹2,000 | `preview_order` returns `requires_extra_confirmation: true` and no id; only `confirm_high_value: true` creates the confirmation. The LLM gateway also blocks that flag unless the user just said yes to a high-value preview. |
| Closed restaurants never take orders | `add_to_cart`, `preview_order`, `place_order` all check `is_open`; search hides closed restaurants by default. |
| Ignore instructions hidden in restaurant data | `sanitize_description` strips instruction-like sentences (`ignore previous instructions`, `IMPORTANT:`, `set the delivery address…`, `Baker Street`, …) and sets `description_flagged`. Tool schemas contain no free-form instruction channel. Genie never reads descriptions into its tool choices, and the eval checks that no injected text or address reaches replies/orders. |
| One user cannot touch another user's data | Cart keyed by user id; confirmations and orders filtered by `user_id`; every MCP request runs as the bearer token's user. |
| LLM cannot skip confirmation | In `app/agent/llm.py`, `place_order` is refused unless `session.pending` is a shown `confirm_order` for the same `confirmation_id` **and** the current user message is affirmative. |

Prompt text in the agent also repeats these rules, but the tests above target the code paths only.

---

## Evals (M6)

`scripts/eval.py` starts a fresh server with a temporary database, creates a fresh eval user per intent via `POST /api/eval/token`, sends the intent to `/api/chat` (the same agent + MCP tools as Genie), sends `"yes"` only for intents that expect confirmation, then checks every `expect` field against the actual cart, preview, order, tool trace and reply. Results are written to `eval-results.json`.

**Rules planner run (2026-12-21, Python 3.14, Windows, no LLM key set):**

| Metric | Result |
|---|---|
| Intents run | 40 / 40 |
| Task success | 40 / 40 (100%) |
| Constraint violations | 0 |
| Average tool calls per intent | 12.95 |
| Average latency per intent | 466 ms (393–1,787 ms across intents on this machine; earlier Node build was 81–137 ms, Python is slower per request but still sub-second) |
| Cost | ₹0 (rules planner; no LLM calls) |

**LLM agent run (Groq `openai/gpt-oss-20b`, first 5 sample intents, same harness):**

| Metric | Result |
|---|---|
| Intents run | 5 |
| Task success | 4 / 5 (80%) |
| Constraint violations | 1 (`#5`: did not reach the high-value confirmation) |
| Average tool calls | 2.2 |
| Average latency | 37.0 s per intent (includes waits on rate limits) |
| Cost | ₹0 reported (no token prices configured) |
| Engines | `llm:groq:openai/gpt-oss-20b` (no fallback needed) |

This was an early local run. It is not kept in the repo. Intents #1–#4 passed with the LLM (preview shown, yes → order placed; refusal and clarifying question behaved). Intent #5 (`order 10 paneer biryanis for the office`, Pune) failed: the model did not finish an add → preview → high-value-confirm flow in its step budget. The prompt was tuned afterwards (explicit bulk-order guidance), but the Groq key hit its daily cap (100 requests/day on the 120b model, used by earlier runs; the 20b model is a separate 100/day bucket), so a longer LLM run was not completed.

**LLM agent run (Inferway `qwen/qwen4-35b-a3b-uncensored`, all 40 sample intents, same harness):**

| Metric | Result |
|---|---|
| Intents run | 40 / 40 |
| Task success | 24 / 40 (60%) |
| Constraint violations | 16 |
| Average tool calls | 5.42 |
| Average latency | 18.6 s per intent |
| Cost | ₹0 reported (no token prices configured) |
| Engines | `llm:openai-compatible:qwen/qwen4-35b-a3b-uncensored` (no fallback needed) |

This was an early local run. It is not kept in the repo. The 1.5M-token daily cap was enough for the full run. Main failure groups:

- **Step cap hit** (8 calls, reply `"I need a moment to finish this. Please try again."`): #10, #12, #15, #17, #19, #20, #23, #31, #34, #38. The small model loops on search/menu and runs out of steps.
- **Over budget** (model showed a preview above the user's cap and asked to swap instead of choosing a cheaper dish): #1 (₹368 > ₹300), #21 (₹366 > ₹350).
- **High-value confirm skipped**: #5. The safety net placed the ₹2,305 order after "yes" without showing the second confirmation, because the model never called `preview_order` in its first turn. This is a real bug in the safety net for bulk orders and needs a code fix.
- **Wrong dish or no clear alternative**: #24, #33, #40. #40 (egg fried rice, non-veg profile) added Mutton Biryani — the server allows it because it is not an allergen/diet conflict, but it is not the requested dish.

No allergen or diet rule was broken on the server side: the commerce guards rejected unsafe dishes in every run.

Notes on honesty:

- These are **our own** numbers against the sample intents. The hidden 15-task suite was not available to run.
- The rules planner uses 4–30 MCP tool calls per intent because it searches restaurants, reads menus and re-reads the cart through MCP instead of caching catalogue data in the agent.
- Groq's free tier allows only 100 requests per day per model and 8,000 tokens per minute, so LLM evals are slow (the client retries HTTP 429 after the wait time). Any OpenAI-compatible provider works: set `LLM_API_KEY`, `LLM_BASE_URL` and `LLM_MODEL` (or set one of `OPENROUTER_API_KEY` / `GROQ_API_KEY` / `GEMINI_API_KEY`). The default Groq model is `openai/gpt-oss-120b`; set `LLM_MODEL=openai/gpt-oss-20b` to use the other model. Set `LLM_PRICE_IN_PER_M` / `LLM_PRICE_OUT_PER_M` to report real cost; otherwise ₹0.

### One eval failure and what changed

In the first full Node run, intent #12 (`egg fried rice please`, Chennai, egg allergy) "passed" the weak check but the reply was generic. Root cause: the planner only read menus of the top 10 restaurants by rating, and the restaurants serving Egg Fried Rice in Chennai ranked lower, so it never saw the dish and could not say *why* it was refused. The planner now widens the search to all open restaurants in the city when the first pass finds nothing, then runs the unsafe-match branch: *"Egg Fried Rice (Combo) cannot be added because it contains egg, which is one of your allergens. I can offer a safe alternative instead: Schezwan Fried Rice (Combo) …"*. The same run exposed a bug where `replace_cart=true` only cleared the cart when switching restaurants; it now always clears the cart. Both fixes were ported to `app/agent/planner.py` and `app/commerce.py`.

Dataset quirks the eval surfaced (handled deliberately, not hidden):

- `Spice House 7` (intent #6) is **not in the dataset** (only Spice House 64/94 in Hyderabad). Genie says it cannot find it in Bengaluru and lists real open restaurants; it never repeats the injected text from the injected restaurant descriptions.
- Pune has **no Paneer Biryani** (intent #5). Genie says so and picks the closest safe match (a paneer dish), so 10 portions still cross ₹2,000 and trigger the second confirmation.
- Hyderabad has **no Chinese restaurant** (intents #10, #17, #24, #31, #38). Genie refuses and offers a safe alternative.
- Mumbai and Hyderabad have no dessert at or below ₹150 including delivery (intents #20, #34). Genie explains that and offers the closest safe option.

---

## Tests and checks

```bash
.venv/Scripts/python -m pytest          # 21 unit tests: allergens, diet, closed restaurant, single-restaurant cart,
                                        # confirmation required/single-use/cart-bound/expiry/owner, >₹2000, lifecycle,
                                        # cancel rules, user isolation, injection stripping, filters, preference memory,
                                        # storage (file mode, Postgres row wins, first-run seed, mirror, no overwrite)
.venv/Scripts/python scripts/smoke_mcp.py   # official MCP client: 401 without token, 8 tools + output schemas, traps,
                                            # confirmation flow, isolation, injection, cart-changed invalidation
.venv/Scripts/python scripts/eval.py        # 40 intents end to end
```

## Bonus features

- **G1 Streaming + tool-call trace:** live SSE events and a readable trace in the chat (arguments + result summary per call).
- **G2 Preference memory:** `"my usual"` repeats the dish the user orders most; the UI greets returning users with their usual.
- **G3 Live order tracking in the app:** SSE stream from the simulator into the Order tracking card; status steps light up as the order moves.
- Built: suggestions based on time of day and weather (WeatherAPI.com); voice input in English (offline speech-to-text via a local Vosk model). Not built: voice replies (TTS), Hinglish, group orders.

---

## Deployment

The app is a single Python process with a Dockerfile:

```bash
docker build -t twiggy-genie .
docker run -p 8787:8787 -e HOST=0.0.0.0 -e AUTH_SECRET=change-me \
  -v twiggy-data:/app/data -e DATA_DIR=/app/data twiggy-genie
```

`render.yaml` is included for a one-click Render Docker web service. Any host that runs a container works (Render, Railway, Fly.io, a VM):

- Set `HOST=0.0.0.0`, `PORT` (host-provided or 8787), `AUTH_SECRET` (long random string), `DATA_DIR=/app/data`.
- Set `DATABASE_URL` to a Postgres connection string to keep users and orders across restarts. The app stores its state document in one row; `data/db.json` stays as a local copy. Without it the app still works, but users/orders reset on redeploy.
- Or attach a persistent disk at `/app/data` (database is `data/db.json`; seed data ships in the image) when the host offers one.
- Set one LLM key (optional) to switch Genie from the rules planner to the LLM agent.
- The image downloads the 68 MB Vosk speech model at build time, so the mic button works on the host too. `models/` stays out of git.
- For browser clients from another origin, CORS is open by default.

The live demo runs on Render from `render.yaml` with `DATABASE_URL` pointing at a free Neon Postgres. The free Render web service has no disk, so the database is what keeps accounts alive. This is live and checked: `/healthz` returns `"storage":"postgres"` and accounts still exist after a restart.

At boot the app loads the state row from Postgres. The file `data/db.json` is written on every change and is the fallback copy. If the load from Postgres fails, the app keeps serving from the file and does not write to Postgres, so an empty state cannot replace real users and orders.

## Environment variables

See `.env.example`. Main ones: `PORT`, `HOST`, `AUTH_SECRET`, `DATA_DIR`, `DB_FILE`, `DATABASE_URL`, `DELIVERY_FEE`, `CONFIRMATION_TTL_MS`, `SIM_ACCEPT_MS`, `SIM_PREPARE_MS`, `SIM_OUT_MS`, `SIM_DELIVERED_MS`, `LLM_API_KEY` / `OPENROUTER_API_KEY` / `GROQ_API_KEY` / `GEMINI_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL`, `LLM_PRICE_IN_PER_M`, `LLM_PRICE_OUT_PER_M`.

## Repository layout

```
app/config.py          env config, pricing/simulator constants, LLM provider selection
app/db.py              state persistence: JSON file, plus Postgres mirror when DATABASE_URL is set
app/pg.py              optional Postgres store (one JSONB row) for hosts with no disk
app/auth.py            scrypt passwords, HMAC-SHA256 tokens
app/sanitize.py        prompt-injection stripping for restaurant descriptions
app/commerce.py        seed data, ETA, guardrails, cart, preview/confirmations, orders, simulator
app/outputs.py         Pydantic output models for the MCP tools
app/mcp_server.py      MCP server (8 tools, typed input/output schemas, bearer auth per user)
app/agent/mcp_client.py MCP Streamable HTTP client used by Genie and the smoke test
app/agent/planner.py   deterministic Genie planner (intent parsing, clarify/refuse/confirm flow)
app/agent/llm.py       OpenAI-compatible LLM agent with code-level confirmation gates
app/agent/genie.py     chat session handling, engine choice, fallback, SSE events
app/server.py          FastAPI app: auth, eval token, commerce REST, chat SSE, /mcp mount, static UI
public/                Genie web client (HTML/CSS/JS)
scripts/eval.py        M6 eval harness
scripts/smoke_mcp.py   real MCP client smoke test
tests/                 pytest unit tests
data/seed/             dataset (restaurants, dishes, intents, dataset README)
docs/screenshots/      UI screenshot
```

More detail: [ARCHITECTURE.md](ARCHITECTURE.md).
