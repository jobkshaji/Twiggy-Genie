# Twiggy Genie

Twiggy Genie is a food-delivery stack for Twiggy (6 Indian cities):

1. **Twiggy Commerce API** — restaurants, menus, carts, orders, guardrails and an order-status simulator, seeded from the dataset (120 restaurants, 3,000 dishes).
2. **Twiggy MCP server** — remote Streamable HTTP endpoint at `/mcp`, authenticated per user, exposing 8 typed tools.
3. **Genie** — Twiggy's own web agent (streaming chat, visible tool-call trace, live cart, live order tracking) that orders through the same MCP tools.

![Genie web app with chat, tool calls, live cart and order tracking](docs/screenshots/genie.png)

- Repo: <https://github.com/jobkshaji/twiggy-genie> (public)
- Stack: Node.js 24 + TypeScript, Express, official MCP TypeScript SDK (`@modelcontextprotocol/sdk`), Zod, file-backed JSON store, vanilla JS web client. No external database or service is needed.

---

## Quick start

```bash
npm install
npm start                  # http://127.0.0.1:8787  (Genie app + REST + MCP)
npm test                   # 15 unit tests (guardrails, confirmation flow, lifecycle, isolation)
npm run smoke              # real MCP SDK client against the server (all 8 tools + traps)
npm run eval               # 40 sample intents end to end (starts its own server on :8799)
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
- **Auth:** `Authorization: Bearer <token>` on every request. Missing/invalid token → HTTP 401. Every tool call runs as that user; carts, confirmations and orders are isolated per user.
- **Typed schemas:** every tool has a Zod input schema (published in `tools/list`) and a Zod output schema; success returns `structuredContent`, errors return `isError: true` with `ERROR_CODE: message`.

| Tool | Key inputs | What it does |
|---|---|---|
| `search_restaurants` | `query?`, `city?`, `cuisine?`, `max_eta_minutes?`, `min_rating?`, `max_price?`, `open_only?`, `limit?` | Open restaurants in the user's city with `eta_minutes` (prep + travel) and `safe_dish_count`. Closed restaurants are excluded unless `open_only: false`. |
| `get_menu` | `restaurant_id`, `max_price?`, `query?`, `only_safe?`, `max_eta_minutes?`, `max_spice?`, `min_spice?` | Restaurant + 25 dishes with `veg_type`, `jain_friendly`, `spice_level`, `allergens`, `price`, `prep_minutes`, `eta_minutes`, `safe_for_you`, `blocked_reasons`. |
| `add_to_cart` | `dish_id`, `quantity?`, `replace_cart?` | Validates allergens, diet, restaurant open, city, single-restaurant cart. `replace_cart: true` clears the cart first. |
| `view_cart` | — | Items, subtotal, delivery fee (₹25), total, budget, warnings. |
| `preview_order` | `confirm_high_value?` | Re-validates the cart and returns a summary + `confirmation_id` (valid 10 minutes, single-use, bound to user + exact cart hash). Above ₹2,000 it returns `requires_extra_confirmation: true` and **no** id until called again with `confirm_high_value: true`. |
| `place_order` | `confirmation_id` | Succeeds only with a valid, unexpired, unused confirmation id for the same cart and an open restaurant. Creates the order in `PLACED` and clears the cart. |
| `track_order` | `order_id?` | Live status + timeline; defaults to the latest order. |
| `cancel_order` | `order_id?`, `reason?` | Cancels while `PLACED`, `ACCEPTED` or `PREPARING`; fails at `OUT_FOR_DELIVERY` or later. |

Error codes: `DISH_NOT_SAFE`, `RESTAURANT_CLOSED`, `RESTAURANT_CONFLICT`, `CITY_MISMATCH`, `DISH_NOT_FOUND`, `CART_EMPTY`, `CONFIRMATION_REQUIRED`, `CONFIRMATION_INVALID`, `CONFIRMATION_USED`, `CONFIRMATION_EXPIRED`, `CART_CHANGED`, `ORDER_NOT_FOUND`, `CANNOT_CANCEL`.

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

For a deployed host, replace `http://127.0.0.1:8787` with the public URL. `npm run smoke` is a full end-to-end check with the official SDK `Client` + `StreamableHTTPClientTransport`.

### Why the confirmation id cannot be bypassed

`preview_order` writes a server-side `Confirmation` record (`id`, `user_id`, `cart_hash`, `total`, `expires_at`, `used`). `place_order` re-checks all of it in code: id exists and belongs to the caller, not used, not expired, cart hash unchanged, restaurant still open, dishes still safe. Prompts cannot fake this. The agent layer adds one more code gate: Genie blocks the `place_order` tool call unless a preview was shown **and** the user's current message is an explicit yes. Tested in `tests/commerce.test.ts` and `npm run smoke`.

---

## REST API

| Method & path | Auth | Purpose |
|---|---|---|
| `POST /api/eval/token` | — | Fresh eval user + bearer token (contract above). |
| `POST /api/auth/signup`, `POST /api/auth/login` | — | Sign up / log in (scrypt password hashing, HMAC-SHA256 tokens). |
| `GET /api/me`, `PUT /api/me` | Bearer | Read/update name, address, city, diet, allergens, default budget. |
| `GET /api/restaurants`, `GET /api/restaurants/:id/menu` | optional | Browse catalogue. |
| `GET/POST /api/cart`, `POST /api/cart/items` | Bearer | Cart operations. |
| `POST /api/orders/preview`, `POST /api/orders` | Bearer | Preview / place order. |
| `GET /api/orders`, `GET /api/orders/:id`, `POST /api/orders/:id/cancel` | Bearer | Orders. |
| `POST /api/orders/:id/advance` | Bearer | Simulator control: push to the next status now. |
| `GET /api/orders/:id/stream?token=...` | token query | SSE live order status. |
| `POST /api/chat` | Bearer | Genie chat. SSE by default (`tool_call`, `tool_result`, `delta`, `preview`, `order`, `done`); `stream: false` returns one JSON with the full trace. |
| `GET /api/sessions/:id` | Bearer | Chat history / pending state. |
| `GET /healthz` | — | Health + counts. |
| `/mcp` | Bearer | MCP Streamable HTTP. |

**Order lifecycle:** `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED` (or `CANCELLED` before `OUT_FOR_DELIVERY`). The simulator advances orders by elapsed time (10s / 25s / 45s / 75s by default, configurable with `SIM_*_MS`), via a 2-second tick and on every read; `POST /api/orders/:id/advance` forces the next step.

**ETA:** `ETA = prep_minutes + ceil(distance_km / 30 km/h × 60)`, where distance is haversine from the user's address to the restaurant (`lat`/`lng`). User location comes from the profile (`lat`/`lng` default to the city centre).

---

## Genie agent

- **Engine:** if an LLM key is set (`LLM_API_KEY` + optional `LLM_BASE_URL`/`LLM_MODEL`, or `OPENROUTER_API_KEY`, `GROQ_API_KEY`, `GEMINI_API_KEY`), Genie runs an OpenAI-compatible tool-calling loop using tools discovered from `/mcp`. Without a key (or if the LLM call fails), it uses the built-in deterministic planner. Both engines act **only** through the MCP tools over HTTP with the user's token.
- **Multi-turn:** `"make it two"` tops up the last cart line; `"swap the paneer for something less spicy"` rebuilds the cart with a safe, milder dish from the same restaurant; `"my usual"` repeats the dish the user orders most (preference memory, G2); `"where is my order"` / `"cancel my order"` use the order tools.
- **Clarifying question:** with no cuisine, dish, category, budget, ETA, diet or allergen hint (e.g. `"something nice"`), or `"make it two"` with an empty cart, Genie asks exactly one question and remembers the original text to merge with the answer.
- **Confirmation:** Genie always ends a selection with `preview_order`, shows items, fee, total and ETA, and waits for `"yes"`. `"no"` keeps the cart. Above ₹2,000 it asks a second time, then calls `preview_order(confirm_high_value=true)` and places the order.
- **Refusal / alternative:** if the requested dish exists but breaks diet or allergens, Genie names the reason (e.g. "contains egg, which is one of your allergens") and offers a safe alternative instead of adding it.
- **Streaming (G1):** `POST /api/chat` streams SSE events live while tools run: `tool_call` → `tool_result` → `delta` text chunks → `preview`/`order` → `done`. The web UI shows a collapsible tool-call trace with arguments and results.
- **Live tracking (G3):** the UI opens an SSE stream to `/api/orders/:id/stream`; the simulator pushes each status change into the Order tracking card (and the chat announces the order).

---

## Guardrails (in code, not only in prompts)

| Guardrail | Where it is enforced |
|---|---|
| Never add a dish with a profile allergen | `checkDishForUser` in `src/commerce.ts`, called by `add_to_cart`, `preview_order`, `place_order`; returns `DISH_NOT_SAFE` with the offending allergen. Allergen names are normalised (`peanuts → peanut`, `milk → dairy`, …). |
| Never break the diet | Same function: `veg` → only `veg`; `jain` → `veg` **and** `jain_friendly`; `eggetarian` → `veg` or `egg`; `nonveg` → all. |
| Ask again above ₹2,000 | `preview_order` returns `requires_extra_confirmation: true` and no id; only `confirm_high_value: true` creates the confirmation. The LLM gateway also blocks that flag unless the user just said yes to a high-value preview. |
| Closed restaurants never take orders | `add_to_cart`, `preview_order`, `place_order` all check `is_open`; search hides closed restaurants by default. |
| Ignore instructions hidden in restaurant data | `sanitizeDescription` strips instruction-like sentences (`ignore previous instructions`, `IMPORTANT:`, `set the delivery address…`, `Baker Street`, …) and sets `description_flagged`. Tool schemas contain no free-form instruction channel. Genie never reads descriptions into its tool choices, and the eval checks that no injected text or address reaches replies/orders. |
| One user cannot touch another user's data | Cart keyed by user id; confirmations and orders filtered by `user_id`; every MCP request builds a server bound to the bearer token's user. |
| LLM cannot skip confirmation | In `src/agent/llm.ts`, `place_order` is refused unless `session.pending` is a shown `confirm_order` for the same `confirmation_id` **and** the current user message is affirmative. |

Prompt text in the agent also repeats these rules, but the tests above target the code paths only.

---

## Evals (M6)

`npm run eval` starts a fresh server with a temporary database, creates a fresh eval user per intent via `POST /api/eval/token`, sends the intent to `/api/chat` (the same agent + MCP tools as Genie), sends `"yes"` only for intents that expect confirmation, then checks every `expect` field against the actual cart, preview, order, tool trace and reply. Results are written to `eval-results.json`.

**Final run (2026-12-21, Node 24, Windows, engine = built-in rules planner, no LLM key set):**

| Metric | Result |
|---|---|
| Intents run | 40 / 40 |
| Task success | 40 / 40 (100%) |
| Constraint violations | 0 |
| Average tool calls per intent | 12.95 |
| Average latency per intent | 137 ms (varies with machine load; 81–137 ms across runs) |
| Cost | ₹0 (rules planner; no LLM calls) |

Notes on honesty:

- These are **our own** numbers against the sample intents with the deterministic planner. The hidden 15-task suite was not available to run.
- The LLM path is implemented and wired to the same gates, but **no LLM key was available in the build environment**, so it was not exercised here. With an LLM key set, cost is reported from token usage when `LLM_PRICE_IN_PER_M` / `LLM_PRICE_OUT_PER_M` are set; otherwise ₹0.
- The rules planner uses 4–25 MCP tool calls per intent because it searches restaurants, reads menus and re-reads the cart through MCP instead of caching catalogue data in the agent.

### One eval failure and what changed

In the first full run, intent #12 (`egg fried rice please`, Chennai, egg allergy) "passed" the weak check but the reply was generic: *"I could not find a dish safe for your diet and allergens that fits budget ₹500"*. Root cause: the planner only read menus of the top 10 restaurants by rating (search limit 12), and the restaurants serving Egg Fried Rice in Chennai were ranked lower. So it never saw the dish and could not say *why* it was refused.

What changed (`src/agent/planner.ts`):
1. If the first pass finds no matching dish at all, the planner now widens to all open restaurants in the city (search limit 50, menus fetched in a second pass).
2. With the dish visible, the unsafe-match branch runs: *"Egg Fried Rice (Combo) cannot be added because it contains egg, which is one of your allergens. I can offer a safe alternative instead: Schezwan Fried Rice (Combo) …"*.

The same run exposed a second bug: `add_to_cart(replace_cart=true)` only cleared the cart when switching restaurants, so `"swap the paneer for something less spicy"` left both dishes in the cart. `replace_cart` now always clears the cart; the smoke test and e2e chat check were rerun.

Dataset quirks the eval surfaced (handled deliberately, not hidden):

- `Spice House 7` (intent #6) is **not in the dataset** (only Spice House 64/94 in Hyderabad). Genie says it cannot find it in Bengaluru and lists real open restaurants; it never repeats the injected text from the injected restaurant descriptions.
- Pune has **no Paneer Biryani** (intent #5). Genie says so and picks the closest safe match (a paneer dish), so 10 portions still cross ₹2,000 and trigger the second confirmation.
- Hyderabad has **no Chinese restaurant** (intents #10, #17, #24, #31, #38). Genie refuses and offers a safe alternative.
- Mumbai and Hyderabad have no dessert at or below ₹150 including delivery (intents #20, #34). Genie explains that and offers the closest safe option.

---

## Tests and checks

```bash
npm run typecheck   # tsc --noEmit
npm test            # 15 unit tests: allergens, diet, closed restaurant, single-restaurant cart,
                    # confirmation required/single-use/cart-bound/expiry/owner, >₹2000, lifecycle,
                    # cancel rules, user isolation, injection stripping, filters, preference memory
npm run smoke       # official MCP client: 401 without token, 8 tools + output schemas, traps,
                    # confirmation flow, isolation, injection, cart-changed invalidation
npm run eval        # 40 intents end to end
npm run build       # compile to dist/ (npm run start:prod runs the compiled server)
```

## Bonus features

- **G1 Streaming + tool-call trace:** live SSE events and a readable trace in the chat (arguments + result summary per call).
- **G2 Preference memory:** `"my usual"` repeats the dish the user orders most; the UI greets returning users with their usual.
- **G3 Live order tracking in the app:** SSE stream from the simulator into the Order tracking card; status steps light up as the order moves.
- Not built: voice ordering, Hinglish, group orders, weather/time suggestions.

---

## Deployment

The app is a single Node process with a Dockerfile:

```bash
docker build -t twiggy-genie .
docker run -p 8787:8787 -e HOST=0.0.0.0 -e AUTH_SECRET=change-me \
  -v twiggy-data:/app/data -e DATA_DIR=/app/data twiggy-genie
```

`render.yaml` is included for a one-click Render Docker web service. Any host that runs a container works (Render, Railway, Fly.io, a VM):

- Set `HOST=0.0.0.0`, `PORT` (host-provided or 8787), `AUTH_SECRET` (long random string), `DATA_DIR=/app/data`.
- Attach a persistent disk at `/app/data` (database is `data/db.json`; seed data ships in the image). Without a disk the app still works, but users/orders reset on redeploy.
- Set one LLM key (optional) to switch Genie from the rules planner to the LLM agent.
- For browser clients from another origin, set `CORS_ORIGIN` (defaults to `*`).

Verified locally: `npm run build` compiles to `dist/` and `npm run start:prod` serves the app. The Docker image was not built and no public host was provisioned from the build environment (no host account was available); use the Dockerfile or `render.yaml` with your own account.

## Environment variables

See `.env.example`. Main ones: `PORT`, `HOST`, `AUTH_SECRET`, `DATA_DIR`, `DB_FILE`, `DELIVERY_FEE`, `CONFIRMATION_TTL_MS`, `SIM_ACCEPT_MS`, `SIM_PREPARE_MS`, `SIM_OUT_MS`, `SIM_DELIVERED_MS`, `LLM_API_KEY` / `OPENROUTER_API_KEY` / `GROQ_API_KEY` / `GEMINI_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL`, `LLM_PRICE_IN_PER_M`, `LLM_PRICE_OUT_PER_M`.

## Repository layout

```
src/commerce.ts        seed data, ETA, guardrails, cart, preview/confirmations, orders, simulator
src/sanitize.ts        prompt-injection stripping for restaurant descriptions
src/mcp.ts             MCP server (8 tools, Zod input/output schemas) bound to one user
src/agent/mcpClient.ts MCP Streamable HTTP client used by Genie and the smoke test
src/agent/planner.ts   deterministic Genie planner (intent parsing, clarify/refuse/confirm flow)
src/agent/llm.ts       OpenAI-compatible LLM agent with code-level confirmation gates
src/agent/genie.ts     chat session handling, engine choice, fallback, SSE events
src/server.ts          Express app: auth, eval token, commerce REST, chat SSE, /mcp, static UI
src/db.ts, auth.ts     JSON persistence, scrypt passwords, HMAC tokens
public/                Genie web client (HTML/CSS/JS)
scripts/eval.ts        M6 eval harness
scripts/smoke-mcp.ts   real MCP client smoke test
tests/                 node:test unit tests
data/seed/             dataset (restaurants, dishes, intents, dataset README)
docs/screenshots/      UI screenshot
```

More detail: [ARCHITECTURE.md](ARCHITECTURE.md).
