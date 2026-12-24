# Twiggy Genie

**This is a demo. Orders, payments and delivery tracking are simulated.** Nothing is dispatched to a real restaurant or delivery partner, and no payment is taken.

Twiggy Genie is a food-delivery stack for a fictional service called Twiggy, with 120 restaurants and 3,000 dishes across 6 Indian cities. It is written in Python and has three parts:

1. **Twiggy Commerce API** — restaurants, menus, carts, orders, guardrails and an order-status simulator.
2. **Twiggy MCP server** — remote Streamable HTTP endpoint at `/mcp`, with 8 typed tools and bearer auth per user.
3. **Genie** — Twiggy's web agent: streaming chat, a visible tool-call trace, a live cart and live order tracking. It orders through the same MCP tools.

Stack: Python 3.12+ (tested on 3.14), FastAPI + Uvicorn, the official Python MCP SDK (`mcp`), Pydantic, httpx, a file-backed JSON store with an optional Postgres mirror, and a vanilla JS web client with no build step.

## Live demo

<https://twiggy-genie-1qbe.onrender.com>

- The demo runs on the Render free plan, so it sleeps when idle. The first load takes about 50 seconds.
- **Use test data only.** This is a demo with no privacy or retention policy. Do not enter real personal details, addresses or passwords you use elsewhere. Accounts, profiles and orders are stored in the app database until they are deleted, and `POST /api/eval/token` is open on the live site.
- It runs on Neon Postgres, so accounts and orders survive restarts and redeploys.

![Genie web app with chat, tool calls, live cart and order tracking](docs/screenshots/genie.png)

## Quick start

You need Python 3.12+ and git.

**Windows (PowerShell)**

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m app.server
```

**macOS / Linux**

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m app.server
```

Open <http://127.0.0.1:8787>, sign up (city, diet, allergens, budget, address), and chat. For example:

> order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian

Then try `make it two`, `swap the paneer for something less spicy`, `yes`, `where is my order`.

### Test logins

There are no demo accounts. The user table starts empty.

- **Web UI:** sign up with any test email and a password of 6 or more characters. The same form logs you in after that. Use test details only on the live demo.
- **API or MCP:** `POST /api/eval/token` makes a fresh test user and returns a bearer token. These users have no password, so you cannot log in as them in the browser. See [docs/MCP-API.md](docs/MCP-API.md).

Voice input is optional. To enable the mic button locally, download the speech model once (about 68 MB unpacked):

```bash
.venv\Scripts\python scripts/fetch_model.py models
```

(`.venv/bin/python` on macOS/Linux.) The Docker image already includes the model.

### Checks in a second terminal

Keep the server running in the first terminal. Run these in a second terminal, in the project folder:

**Windows (PowerShell)**

```powershell
.venv\Scripts\python -m pytest
.venv\Scripts\python scripts\smoke_mcp.py
.venv\Scripts\python scripts\eval.py
```

**macOS / Linux**

```bash
.venv/bin/python -m pytest
.venv/bin/python scripts/smoke_mcp.py
.venv/bin/python scripts/eval.py
```

- `pytest` needs no server: 21 unit tests (guardrails, confirmation flow, lifecycle, isolation, storage).
- `smoke_mcp.py` needs the server on port 8787. It is a real MCP client check: 401 without a token, all 8 tools and output schemas, traps, confirmation flow, isolation, injection, cart-changed invalidation.
- `eval.py` starts its own server on port 8799, so port 8799 must be free. It does not use the server in the first terminal.

## Storage: file by default, Postgres optional

Local development needs no database. State is one JSON document, `data/db.json` in `DATA_DIR`, written atomically. The seed data in `data/seed/` is read-only.

Postgres is optional. Set `DATABASE_URL` to a Postgres connection string to keep users and orders across restarts on a host with no disk. The app then mirrors the state into one row and loads it from Postgres at boot. If that load fails, the app serves from the file and does not write to Postgres. Without `DATABASE_URL` nothing touches a database. See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

## Confirmation: server rule vs Genie gate

Two different checks exist. They are not the same thing.

**1. Commerce server rule (in code, tested).** `preview_order` returns a `confirmation_id` that is valid for 10 minutes, single use, bound to the user and the exact cart hash. `place_order` needs that id. Above ₹2,000, `preview_order` returns `requires_extra_confirmation: true` and no id; an id is created only when it is called again with `confirm_high_value: true`. The tests in `tests/test_commerce.py` cover this rule.

**2. Genie conversational gate (agent layer).** The rules planner and the LLM agent both check for an explicit `"yes"` from the user before they call `place_order`, and the LLM agent blocks `preview_order(confirm_high_value=true)` unless a high-value preview was already waiting and the current message is affirmative.

What the confirmation id proves: that a preview was made for that exact cart by that user. It does **not** prove that a human approved the order. A direct REST or MCP caller with a valid token can pass `confirm_high_value: true` and place the order without any human in the loop. The human check lives only in the Genie agent.

**High-value orders, current status.** In a historical LLM eval run, Genie skipped the second confirmation on a bulk order (see [docs/EVALUATION.md](docs/EVALUATION.md)). The agent layer now has code paths that ask again and gate the flag. There is **no regression test** for that agent flow and it was not re-run against the failing case. Treat the agent-level high-value flow as unverified. `ARCHITECTURE.md` has the state machine.

## Evals (project-run results)

These are our own numbers on our sample intents. They are not an independent benchmark. The hidden 15-task suite was not available to us.

| Run (historical) | Intents | Success | Constraint violations | Avg tool calls | Avg latency | Cost |
|---|---|---|---|---|---|---|
| Rules planner (2026-12-21) | 40 | 40 (100%) | 0 | 12.95 | 466 ms | Not estimated |
| Groq `openai/gpt-oss-20b` | 5 | 4 (80%) | 1 | 2.2 | 37.0 s | Not estimated |
| Inferway `qwen/qwen4-35b-a3b-uncensored` | 40 | 24 (60%) | 16 | 5.42 | 18.6 s | Not estimated |

"Not estimated" means no token prices were configured. The rules planner makes no LLM calls; the LLM runs used free tiers. The real failures, the dataset quirks and the full history are in [docs/EVALUATION.md](docs/EVALUATION.md).

## Feature status

| Area | Status |
|---|---|
| Commerce API: restaurants, menus, cart, orders, cancel, tracking | Done |
| MCP server: 8 typed tools, bearer auth per user | Done |
| Genie chat: streaming reply, tool-call trace, live cart, live order view | Done |
| Guardrails: diet, allergens, restaurant open, one restaurant per order | Done |
| LLM agent: budget cap, strict `yes`, high-value second confirmation | Written, but the high-value agent flow has no test |
| Postgres storage | Done on the live demo |
| Voice input (English, offline) | Optional, needs the speech model |
| Weather and time-of-day suggestions | Optional, needs `WEATHER_API_KEY` |
| Rate limiting, privacy policy, data deletion | Not built |
| Payments, real restaurant dispatch, real tracking | Simulated only |

## How AI was used

- **In the product:** with an LLM key set, Genie calls an OpenAI-compatible model (`LLM_API_KEY` or a provider key). Without a key it uses the built-in rules planner. The eval runs used the models listed in [docs/EVALUATION.md](docs/EVALUATION.md).
- **In development:** an AI coding assistant wrote and reviewed code and docs from the author's instructions. The author chose the design, ran the tests and the evals, and checked each change.
- **Data:** the restaurant and dish data is synthetic. Orders, payments and tracking are simulated, not real.

## Security and known limits

What the code does:

- Passwords are hashed with scrypt. Bearer tokens are HMAC-SHA256 and last 30 days. With `AUTH_SECRET` empty, the secret is generated and stored in the state document.
- `/mcp` rejects missing or invalid tokens with HTTP 401. Carts, confirmations, sessions and orders are filtered by user id.
- Allergen and diet rules, restaurant-open checks and the single-restaurant rule run in `app/commerce.py` for both REST and MCP calls.
- Restaurant descriptions are stripped of instruction-like text before they reach the agent.
- In the LLM agent, `place_order` is blocked unless Genie showed a preview and the user's current message is affirmative.

What the code does **not** do:

- **No rate limiting** on login, signup, chat or `/api/eval/token`. The only limits are in the LLM agent: tool-call step caps and duplicate-call refusal.
- **`POST /api/eval/token` is open.** Anyone who can reach the server can create users. It is a test hook, not a feature.
- **No privacy or retention policy.** Do not put real personal data into the demo.
- CORS allows any origin (`allow_origins=["*"]`, no credentials). That lets other web pages call the API. It is **not** an authentication control; auth is the bearer token on each request.
- Storage is single-instance, last write wins (one JSON file, one Postgres row). It is not built for many app instances at once.
- Everything about orders, payments, delivery and tracking is simulated.

## Configuration

See [.env.example](.env.example). Main variables: `PORT`, `HOST`, `AUTH_SECRET`, `DATA_DIR`, `DB_FILE`, `DATABASE_URL`, `DELIVERY_FEE`, `CONFIRMATION_TTL_MS`, `SIM_ACCEPT_MS`, `SIM_PREPARE_MS`, `SIM_OUT_MS`, `SIM_DELIVERED_MS`, `WEATHER_API_KEY`, and one LLM provider (`LLM_API_KEY` with optional `LLM_BASE_URL` / `LLM_MODEL`, or `OPENROUTER_API_KEY` / `GROQ_API_KEY` / `GEMINI_API_KEY`). Without an LLM key, Genie uses the built-in rules planner.

## Deployment

The repo has a `Dockerfile` and `render.yaml`. The live demo runs on Render from `render.yaml` with `DATABASE_URL` pointing at Neon Postgres. Build steps, Render setup and the Postgres behavior are in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

## Docs and reference

- [docs/MCP-API.md](docs/MCP-API.md) — MCP tools, error codes, MCP client setup, REST routes, order lifecycle, ETA, test token.
- [docs/EVALUATION.md](docs/EVALUATION.md) — eval harness, all runs, failure groups, dataset quirks.
- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) — Docker, Render, Postgres storage, health check.
- [ARCHITECTURE.md](ARCHITECTURE.md) — components, data model, confirmation state machine, guardrails.

## Repository layout

```
app/config.py           env config, pricing/simulator constants, LLM provider selection
app/db.py               state persistence: JSON file, plus Postgres mirror when DATABASE_URL is set
app/pg.py               optional Postgres store (one JSONB row)
app/auth.py             scrypt passwords, HMAC-SHA256 tokens
app/sanitize.py         prompt-injection stripping for restaurant descriptions
app/commerce.py         seed data, ETA, guardrails, cart, preview/confirmations, orders, simulator
app/outputs.py          Pydantic output models for the MCP tools
app/mcp_server.py       MCP server (8 tools, typed schemas, bearer auth per user)
app/agent/              Genie: MCP client, rules planner, LLM agent, chat sessions
app/server.py           FastAPI app: auth, eval token, commerce REST, chat SSE, /mcp mount, UI
app/weather.py          optional time-of-day and weather suggestions
app/semantics.py        intent parsing helpers used by the agent
public/                 Genie web client (HTML/CSS/JS, no build step)
scripts/                eval harness, MCP smoke test, speech-model download
tests/                  21 unit tests
data/seed/              dataset (restaurants, dishes, intents) and DATASET_README.md
docs/                   screenshot, MCP/REST reference, eval results, deployment
```
