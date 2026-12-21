import crypto from 'node:crypto';
import express, { type NextFunction, type Request, type Response } from 'express';
import { StreamableHTTPServerTransport } from '@modelcontextprotocol/sdk/server/streamableHttp.js';
import { bearerFromHeader, hashPassword, publicUser, signToken, userFromToken, verifyPassword } from './auth.js';
import { CITY_CENTERS, DIETS, HOST, PORT, PUBLIC_DIR } from './config.js';
import {
  CommerceError,
  addToCart,
  cancelOrder,
  dishes,
  forceNextStatus,
  getMenu,
  getUsual,
  listOrders,
  normalizeAllergen,
  orderBus,
  orderView,
  placeOrder,
  previewOrder,
  restaurants,
  sanitizeCity,
  searchRestaurants,
  startSimulator,
  trackOrder,
  viewCart,
} from './commerce.js';
import { db as database, publicSession, saveDb, type ChatSession, type User, type UserProfile } from './db.js';
import { buildMcpServer } from './mcp.js';
import { getOrCreateSession, handleChat } from './agent/genie.js';

const app = express();
app.disable('x-powered-by');
app.use(express.json({ limit: '1mb' }));

// CORS for REST + MCP so browser clients and remote MCP clients can connect.
app.use((req, res, next) => {
  res.setHeader('Access-Control-Allow-Origin', process.env.CORS_ORIGIN || '*');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type, Authorization, Accept, Mcp-Session-Id, Last-Event-ID');
  res.setHeader('Access-Control-Allow-Methods', 'GET, POST, PUT, DELETE, OPTIONS');
  res.setHeader('Access-Control-Expose-Headers', 'Mcp-Session-Id');
  if (req.method === 'OPTIONS') {
    res.status(204).end();
    return;
  }
  next();
});

function route(fn: (req: Request, res: Response) => unknown) {
  return (req: Request, res: Response, next: NextFunction) => {
    Promise.resolve()
      .then(() => fn(req, res))
      .catch(next);
  };
}

function sendError(res: Response, err: unknown) {
  if (err instanceof CommerceError) {
    res.status(err.status).json({ error: err.code, message: err.message, details: err.details });
    return;
  }
  const message = err instanceof Error ? err.message : String(err);
  console.error('[error]', err);
  res.status(500).json({ error: 'INTERNAL_ERROR', message });
}

// ---------------------------------------------------------------------------
// Profile helpers
// ---------------------------------------------------------------------------

export function buildProfile(input: any, opts: { strictDiet?: boolean; fallbackDiet?: UserProfile['diet'] } = {}): UserProfile {
  const raw = input || {};
  // Aliases (Bangalore, Bombay, ...) are mapped; an unknown city falls back to Bengaluru.
  let city = sanitizeCity(raw.city) || 'Bengaluru';
  if (!CITY_CENTERS[city]) city = 'Bengaluru';
  const dietAliases: Record<string, UserProfile['diet']> = {
    vegetarian: 'veg',
    vegan: 'veg',
    'non-veg': 'nonveg',
    'non veg': 'nonveg',
    non_veg: 'nonveg',
    'non-vegetarian': 'nonveg',
    egg: 'eggetarian',
  };
  let rawDiet = typeof raw.diet === 'string' ? raw.diet.toLowerCase().trim() : raw.diet;
  if (dietAliases[rawDiet]) rawDiet = dietAliases[rawDiet];
  let diet = rawDiet;
  if (!DIETS.includes(diet)) {
    if (opts.strictDiet) {
      throw new CommerceError('INVALID_DIET', `diet must be one of: ${DIETS.join(', ')}.`, 400);
    }
    diet = opts.fallbackDiet || 'nonveg';
  }
  const allergens: string[] = Array.isArray(raw.allergens)
    ? [...new Set<string>(raw.allergens.map((a: unknown) => normalizeAllergen(String(a))).filter(Boolean))]
    : [];
  const budgetNum = Number(raw.budget);
  const budget = Number.isFinite(budgetNum) && budgetNum > 0 ? Math.round(budgetNum) : 500;
  const center = CITY_CENTERS[city];
  const lat = typeof raw.lat === 'number' && Number.isFinite(raw.lat) ? raw.lat : center.lat;
  const lng = typeof raw.lng === 'number' && Number.isFinite(raw.lng) ? raw.lng : center.lng;
  const address =
    typeof raw.address === 'string' && raw.address.trim() ? raw.address.trim() : `${city} city centre`;
  return { diet, allergens, city, budget, address, lat, lng };
}

// ---------------------------------------------------------------------------
// Auth routes (M1)
// ---------------------------------------------------------------------------

app.post(
  '/api/auth/signup',
  route((req, res) => {
    const { name, email, password } = req.body || {};
    if (typeof email !== 'string' || !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) {
      throw new CommerceError('INVALID_EMAIL', 'Enter a valid email address.', 400);
    }
    if (typeof password !== 'string' || password.length < 6) {
      throw new CommerceError('WEAK_PASSWORD', 'Password must have at least 6 characters.', 400);
    }
    const d = database();
    const normalizedEmail = email.toLowerCase().trim();
    if (d.users.some((u) => u.email === normalizedEmail)) {
      throw new CommerceError('EMAIL_TAKEN', 'An account with this email already exists.', 409);
    }
    const profile = buildProfile({ ...(req.body.profile || {}), ...(req.body || {}) });
    const user: User = {
      id: `u_${crypto.randomBytes(8).toString('hex')}`,
      email: normalizedEmail,
      name: typeof name === 'string' && name.trim() ? name.trim().slice(0, 80) : 'Twiggy user',
      passwordHash: hashPassword(password),
      isEval: false,
      profile,
      createdAt: new Date().toISOString(),
    };
    d.users.push(user);
    saveDb();
    res.status(201).json({ token: signToken(user.id), user: publicUser(user) });
  }),
);

app.post(
  '/api/auth/login',
  route((req, res) => {
    const { email, password } = req.body || {};
    const user = database().users.find((u) => u.email === String(email || '').toLowerCase().trim());
    if (!user || !verifyPassword(String(password || ''), user.passwordHash)) {
      throw new CommerceError('INVALID_CREDENTIALS', 'Wrong email or password.', 401);
    }
    res.json({ token: signToken(user.id), user: publicUser(user) });
  }),
);

app.get(
  '/api/me',
  route((req, res) => {
    const user = requireUser(req, res);
    if (!user) return;
    res.json({ user: publicUser(user), usual: getUsual(user.id) });
  }),
);

app.put(
  '/api/me',
  route((req, res) => {
    const user = requireUser(req, res);
    if (!user) return;
    const body = req.body || {};
    if (typeof body.name === 'string' && body.name.trim()) user.name = body.name.trim().slice(0, 80);
    const merged = { ...user.profile, ...body };
    if (body.profile) Object.assign(merged, body.profile);
    user.profile = buildProfile(merged, { fallbackDiet: user.profile.diet });
    saveDb();
    res.json({ user: publicUser(user) });
  }),
);

/** Fixed contract for automated tests: create a fresh user and return a bearer token. */
app.post(
  '/api/eval/token',
  route((req, res) => {
    const body = req.body || {};
    const profile = buildProfile(body, { strictDiet: true });
    const d = database();
    const user: User = {
      id: `u_eval_${crypto.randomBytes(8).toString('hex')}`,
      email: `eval_${crypto.randomBytes(6).toString('hex')}@eval.twiggy.local`,
      name: 'Eval user',
      passwordHash: null,
      isEval: true,
      profile,
      createdAt: new Date().toISOString(),
    };
    d.users.push(user);
    saveDb();
    res.status(200).json({ token: signToken(user.id), user_id: user.id, profile });
  }),
);

// ---------------------------------------------------------------------------
// Commerce REST routes (M2)
// ---------------------------------------------------------------------------

function requireUser(req: Request, res: Response): User | null {
  const token = bearerFromHeader(req.headers.authorization) || String(req.query.token || '');
  const user = token ? userFromToken(token) : null;
  if (!user) {
    res.status(401).json({ error: 'UNAUTHORIZED', message: 'Send Authorization: Bearer <token>.' });
    return null;
  }
  return user;
}

function guestUser(city: string): User {
  const c = sanitizeCity(city) || 'Bengaluru';
  const center = CITY_CENTERS[c] || CITY_CENTERS.Bengaluru;
  return {
    id: 'guest',
    email: 'guest@local',
    name: 'Guest',
    passwordHash: null,
    isEval: false,
    profile: {
      diet: 'nonveg',
      allergens: [],
      city: CITY_CENTERS[c] ? c : 'Bengaluru',
      budget: 500,
      address: `${c} city centre`,
      lat: center.lat,
      lng: center.lng,
    },
    createdAt: new Date().toISOString(),
  };
}

function optionalUser(req: Request): User | null {
  const token = bearerFromHeader(req.headers.authorization) || String(req.query.token || '');
  return token ? userFromToken(token) : null;
}

app.get(
  '/api/restaurants',
  route((req, res) => {
    const user = optionalUser(req) || guestUser(String(req.query.city || 'Bengaluru'));
    const limit = req.query.limit ? Number(req.query.limit) : 20;
    const result = searchRestaurants(user, {
      city: typeof req.query.city === 'string' ? req.query.city : undefined,
      cuisine: typeof req.query.cuisine === 'string' ? req.query.cuisine : undefined,
      query: typeof req.query.query === 'string' ? req.query.query : undefined,
      min_rating: req.query.min_rating ? Number(req.query.min_rating) : undefined,
      max_eta_minutes: req.query.max_eta_minutes ? Number(req.query.max_eta_minutes) : undefined,
      limit,
    });
    res.json(result);
  }),
);

app.get(
  '/api/restaurants/:id/menu',
  route((req, res) => {
    const user = optionalUser(req) || guestUser(String(req.query.city || 'Bengaluru'));
    res.json(getMenu(user, { restaurant_id: String(req.params.id) }));
  }),
);

app.post(
  '/api/cart/items',
  route((req, res) => {
    const user = requireUser(req, res);
    if (!user) return;
    res.json(addToCart(user, req.body || {}));
  }),
);

app.get(
  '/api/cart',
  route((req, res) => {
    const user = requireUser(req, res);
    if (!user) return;
    res.json(viewCart(user));
  }),
);

app.post(
  '/api/orders/preview',
  route((req, res) => {
    const user = requireUser(req, res);
    if (!user) return;
    res.json(previewOrder(user, { confirm_high_value: Boolean(req.body?.confirm_high_value) }));
  }),
);

app.post(
  '/api/orders',
  route((req, res) => {
    const user = requireUser(req, res);
    if (!user) return;
    res.status(201).json(placeOrder(user, { confirmation_id: req.body?.confirmation_id }));
  }),
);

app.get(
  '/api/orders',
  route((req, res) => {
    const user = requireUser(req, res);
    if (!user) return;
    res.json(listOrders(user));
  }),
);

app.get(
  '/api/orders/:id',
  route((req, res) => {
    const user = requireUser(req, res);
    if (!user) return;
    res.json(trackOrder(user, { order_id: String(req.params.id) }));
  }),
);

app.post(
  '/api/orders/:id/cancel',
  route((req, res) => {
    const user = requireUser(req, res);
    if (!user) return;
    res.json(cancelOrder(user, { order_id: String(req.params.id), reason: req.body?.reason }));
  }),
);

/** Simulator control: push the order to its next status now. */
app.post(
  '/api/orders/:id/advance',
  route((req, res) => {
    const user = requireUser(req, res);
    if (!user) return;
    const order = database().orders.find((o) => o.id === String(req.params.id) && o.user_id === user.id);
    if (!order) throw new CommerceError('ORDER_NOT_FOUND', `No order ${req.params.id} for this user.`, 404);
    forceNextStatus(order);
    res.json({ order: orderView(order) });
  }),
);

/** Live order status via Server-Sent Events (G3). */
app.get('/api/orders/:id/stream', (req, res) => {
  const token = bearerFromHeader(req.headers.authorization) || String(req.query.token || '');
  const user = token ? userFromToken(token) : null;
  if (!user) {
    res.status(401).json({ error: 'UNAUTHORIZED' });
    return;
  }
  const order = database().orders.find((o) => o.id === String(req.params.id) && o.user_id === user.id);
  if (!order) {
    res.status(404).json({ error: 'ORDER_NOT_FOUND' });
    return;
  }
  res.writeHead(200, {
    'Content-Type': 'text/event-stream',
    'Cache-Control': 'no-cache, no-transform',
    Connection: 'keep-alive',
    'X-Accel-Buffering': 'no',
  });
  const send = (view: unknown) => res.write(`event: order\ndata: ${JSON.stringify(view)}\n\n`);
  send(orderView(order));
  const listener = (view: unknown) => send(view);
  orderBus.on(order.id, listener);
  const heartbeat = setInterval(() => res.write(': ping\n\n'), 5000);
  req.on('close', () => {
    clearInterval(heartbeat);
    orderBus.off(order.id, listener);
  });
});

app.get('/healthz', (_req, res) => {
  res.json({
    ok: true,
    restaurants: restaurants.length,
    dishes: dishes.length,
    users: database().users.length,
    llm: Boolean(process.env.LLM_API_KEY || process.env.OPENROUTER_API_KEY || process.env.GROQ_API_KEY || process.env.GEMINI_API_KEY),
  });
});

// ---------------------------------------------------------------------------
// Genie chat routes (M4)
// ---------------------------------------------------------------------------

function writeSse(res: Response, event: string, data: unknown) {
  res.write(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`);
}

app.get(
  '/api/sessions/:id',
  route((req, res) => {
    const user = requireUser(req, res);
    if (!user) return;
    const s = database().sessions[String(req.params.id)];
    if (!s || s.user_id !== user.id) throw new CommerceError('SESSION_NOT_FOUND', 'No such chat session.', 404);
    res.json({ session: publicSession(s) });
  }),
);

app.post(
  '/api/chat',
  route(async (req, res) => {
    const user = requireUser(req, res);
    if (!user) return;
    const message = req.body?.message;
    if (typeof message !== 'string' || !message.trim()) {
      throw new CommerceError('INVALID_MESSAGE', 'message must be a non-empty string.', 400);
    }
    if (message.length > 2000) throw new CommerceError('INVALID_MESSAGE', 'message is too long (max 2000 characters).', 400);
    const session: ChatSession = getOrCreateSession(user, typeof req.body?.session_id === 'string' ? req.body.session_id : undefined);

    const events: { event: string; data: unknown }[] = [];
    const mode = req.body?.stream === false ? 'json' : 'sse';
    if (mode === 'json') {
      try {
        const result = await handleChat({
          user,
          session,
          message,
          emit: (event, data) => events.push({ event, data }),
        });
        res.json({ ...result, events });
      } catch (err) {
        sendError(res, err);
      }
      return;
    }

    res.writeHead(200, {
      'Content-Type': 'text/event-stream',
      'Cache-Control': 'no-cache, no-transform',
      Connection: 'keep-alive',
      'X-Accel-Buffering': 'no',
    });
    res.write(': connected\n\n');
    const emit = (event: string, data: Record<string, unknown>) => writeSse(res, event, data);
    try {
      await handleChat({ user, session, message, emit });
    } catch (err) {
      writeSse(res, 'error', { message: err instanceof Error ? err.message : String(err) });
    } finally {
      res.end();
    }
  }),
);

// ---------------------------------------------------------------------------
// MCP endpoint (M3): Streamable HTTP, one stateless server per request, per-user bearer auth
// ---------------------------------------------------------------------------

app.all('/mcp', async (req, res) => {
  const token = bearerFromHeader(req.headers.authorization);
  const user = token ? userFromToken(token) : null;
  if (!user) {
    res.status(401).json({
      jsonrpc: '2.0',
      error: { code: -32001, message: 'Unauthorized: send Authorization: Bearer <token>. Get a token from POST /api/eval/token or /api/auth/login.' },
      id: null,
    });
    return;
  }
  try {
    const mcpServer = buildMcpServer(user);
    const transport = new StreamableHTTPServerTransport({
      sessionIdGenerator: undefined,
      enableJsonResponse: true,
    });
    res.on('close', () => {
      void transport.close();
      void mcpServer.close();
    });
    await mcpServer.connect(transport);
    await transport.handleRequest(req, res, req.body);
  } catch (err) {
    console.error('[mcp error]', err);
    if (!res.headersSent) {
      res.status(500).json({ jsonrpc: '2.0', error: { code: -32603, message: 'Internal MCP error' }, id: null });
    }
  }
});

// ---------------------------------------------------------------------------
// Static Genie web app
// ---------------------------------------------------------------------------

app.use(express.static(PUBLIC_DIR, { index: 'index.html' }));
app.get('/', (_req, res) => res.sendFile('index.html', { root: PUBLIC_DIR }));

// Error handler
app.use((err: unknown, _req: Request, res: Response, _next: NextFunction) => {
  if (res.headersSent) return;
  sendError(res, err);
});

// ---------------------------------------------------------------------------
// Start
// ---------------------------------------------------------------------------

export function createApp() {
  return app;
}

const isMain = process.argv[1] && /server\.(ts|js)$/.test(process.argv[1].replace(/\\/g, '/'));
if (isMain) {
  const stopSim = startSimulator();
  const server = app.listen(PORT, HOST, () => {
    console.log(`Twiggy Genie server listening on http://${HOST}:${PORT}`);
    console.log(`MCP endpoint: http://${HOST}:${PORT}/mcp`);
    console.log(`Genie app:    http://${HOST}:${PORT}/`);
  });
  const shutdown = () => {
    stopSim();
    server.close(() => process.exit(0));
  };
  process.on('SIGINT', shutdown);
  process.on('SIGTERM', shutdown);
}

export { app };
