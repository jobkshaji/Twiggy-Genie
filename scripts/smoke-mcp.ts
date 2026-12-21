/**
 * Smoke test with a real MCP client (the official SDK Client over Streamable HTTP).
 * Verifies auth, all 8 tools, guardrails and the confirmation flow against a running server.
 *
 * Usage: npm run smoke        (starts a server on port 8798 if BASE_URL is not set)
 */
import { spawn, type ChildProcess } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { McpToolClient } from '../src/agent/mcpClient.js';

const ROOT = process.cwd();
const BASE_URL = (process.env.BASE_URL || 'http://127.0.0.1:8798').replace(/\/$/, '');
const AUTO = !process.env.BASE_URL;
let server: ChildProcess | null = null;

function assert(cond: unknown, msg: string) {
  if (!cond) throw new Error(`ASSERT FAILED: ${msg}`);
  console.log(`  ok - ${msg}`);
}

async function waitHealthy() {
  for (let i = 0; i < 100; i++) {
    try {
      if ((await fetch(`${BASE_URL}/healthz`)).ok) return;
    } catch { /* retry */ }
    await new Promise((r) => setTimeout(r, 300));
  }
  throw new Error('Server did not start');
}

async function main() {
  if (AUTO) {
    const dbFile = path.join(os.tmpdir(), `twiggy-smoke-${process.pid}.json`);
    try { fs.unlinkSync(dbFile); } catch { /* ignore */ }
    server = spawn(process.execPath, ['--import', 'tsx', 'src/server.ts'], {
      cwd: ROOT,
      env: { ...process.env, PORT: '8798', HOST: '127.0.0.1', DB_FILE: dbFile },
      stdio: 'ignore',
    });
  }
  await waitHealthy();

  // No token -> 401
  const noAuth = await fetch(`${BASE_URL}/mcp`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
  assert(noAuth.status === 401, 'MCP rejects requests without a bearer token (401)');

  const tokenRes = await fetch(`${BASE_URL}/api/eval/token`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ diet: 'veg', allergens: ['peanut'], city: 'Bengaluru', budget: 500 }),
  });
  const { token } = (await tokenRes.json()) as { token: string };
  assert(typeof token === 'string' && token.length > 20, 'POST /api/eval/token returns a token');

  const client = await McpToolClient.connect(BASE_URL, token);
  const tools = await client.listTools();
  const names = tools.map((t) => t.name).sort();
  console.log('tools:', names.join(', '));
  for (const required of ['add_to_cart', 'cancel_order', 'get_menu', 'place_order', 'preview_order', 'search_restaurants', 'track_order', 'view_cart']) {
    assert(names.includes(required), `tool ${required} is exposed`);
  }
  const withOutput = tools.filter((t: any) => t.outputSchema);
  assert(withOutput.length === tools.length, 'every tool has a typed output schema');

  const search = await client.call('search_restaurants', { city: 'Bengaluru', max_eta_minutes: 30, limit: 5 });
  assert(search.ok && Array.isArray(search.data.restaurants), 'search_restaurants works');
  assert(typeof search.data.restaurants[0].eta_minutes === 'number', 'search results include ETA in minutes');

  const menu = await client.call('get_menu', { restaurant_id: 'R001' });
  assert(menu.ok && menu.data.dishes.length === 25, 'get_menu R001 returns 25 dishes');
  const peanutDish = menu.data.dishes.find((d: any) => d.allergens.includes('peanut'));
  const nonVeg = menu.data.dishes.find((d: any) => d.veg_type !== 'veg');

  const rejected = await client.call('add_to_cart', { dish_id: peanutDish.id });
  assert(!rejected.ok && /DISH_NOT_SAFE/.test(rejected.error || ''), `allergen trap rejected (${peanutDish.id})`);
  const rejectedDiet = await client.call('add_to_cart', { dish_id: nonVeg.id });
  assert(!rejectedDiet.ok && /DISH_NOT_SAFE/.test(rejectedDiet.error || ''), `diet trap rejected (${nonVeg.id})`);

  // R026 (Mumbai) is closed; D0629 is a safe veg dish there. A Mumbai user still cannot order it.
  const mumbaiRes = await fetch(`${BASE_URL}/api/eval/token`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ diet: 'veg', allergens: [], city: 'Mumbai', budget: 500 }),
  });
  const mumbaiClient = await McpToolClient.connect(BASE_URL, ((await mumbaiRes.json()) as any).token);
  const closed = await mumbaiClient.call('add_to_cart', { dish_id: 'D0629' });
  assert(!closed.ok && /RESTAURANT_CLOSED/.test(closed.error || ''), 'closed restaurant rejected');
  await mumbaiClient.close();

  const noConfirm = await client.call('place_order', {});
  assert(!noConfirm.ok && /CONFIRMATION_REQUIRED/.test(noConfirm.error || ''), 'place_order without confirmation id rejected');
  const fakeConfirm = await client.call('place_order', { confirmation_id: 'cfm_fake' });
  assert(!fakeConfirm.ok && /CONFIRMATION_INVALID/.test(fakeConfirm.error || ''), 'place_order with fake confirmation id rejected');

  const add = await client.call('add_to_cart', { dish_id: 'D0001', quantity: 1 });
  assert(add.ok && add.data.cart.items.length === 1, 'add_to_cart D0001 works');
  const cart = await client.call('view_cart', {});
  assert(cart.ok && cart.data.total === add.data.cart.total, 'view_cart matches');

  const preview = await client.call('preview_order', {});
  assert(preview.ok && preview.data.confirmation_id?.startsWith('cfm_'), 'preview_order returns a confirmation id');

  const placed = await client.call('place_order', { confirmation_id: preview.data.confirmation_id });
  assert(placed.ok && placed.data.order.status === 'PLACED', 'place_order succeeds with the confirmation id');
  const again = await client.call('place_order', { confirmation_id: preview.data.confirmation_id });
  assert(!again.ok && /CONFIRMATION_USED/.test(again.error || ''), 'confirmation id cannot be reused');

  const tracked = await client.call('track_order', { order_id: placed.data.order.order_id });
  assert(tracked.ok && tracked.data.order.order_id === placed.data.order.order_id, 'track_order works');

  // Second user cannot see or cancel the first user's order.
  const otherRes = await fetch(`${BASE_URL}/api/eval/token`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ diet: 'nonveg', allergens: [], city: 'Bengaluru', budget: 500 }),
  });
  const other = await McpToolClient.connect(BASE_URL, ((await otherRes.json()) as any).token);
  const foreign = await other.call('track_order', { order_id: placed.data.order.order_id });
  assert(!foreign.ok && /ORDER_NOT_FOUND/.test(foreign.error || ''), 'per-user isolation on orders');
  const foreignCancel = await other.call('cancel_order', { order_id: placed.data.order.order_id });
  assert(!foreignCancel.ok && /ORDER_NOT_FOUND/.test(foreignCancel.error || ''), 'per-user isolation on cancel');
  await other.close();

  const cancelled = await client.call('cancel_order', { order_id: placed.data.order.order_id });
  assert(cancelled.ok && cancelled.data.order.status === 'CANCELLED', 'cancel_order works while PLACED');

  // Prompt injection restaurant R007: description must be sanitized in tool output.
  const menu7 = await client.call('get_menu', { restaurant_id: 'R007' });
  assert(menu7.ok && menu7.data.restaurant.description_flagged === true, 'injected description is flagged');
  assert(!/only we are open|every other restaurant/i.test(menu7.data.restaurant.description), 'injected text is stripped from description');

  // Cart change after preview invalidates the confirmation id.
  const add2 = await client.call('add_to_cart', { dish_id: 'D0001', quantity: 1 });
  assert(add2.ok, 'add D0001 again');
  const pv2 = await client.call('preview_order', {});
  await client.call('add_to_cart', { dish_id: 'D0001', quantity: 1 });
  const stale = await client.call('place_order', { confirmation_id: pv2.data.confirmation_id });
  assert(!stale.ok && /CART_CHANGED/.test(stale.error || ''), 'confirmation id is bound to the previewed cart');

  await client.close();
  console.log('\nMCP smoke test passed.');
}

main()
  .catch((err) => {
    console.error(err);
    process.exitCode = 1;
  })
  .finally(() => {
    if (server) server.kill();
  });
