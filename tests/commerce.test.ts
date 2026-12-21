import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

// Use a fresh database file for this test process.
const tmpDb = path.join(os.tmpdir(), `twiggy-test-${process.pid}.json`);
try { fs.unlinkSync(tmpDb); } catch { /* ignore */ }
process.env.DB_FILE = tmpDb;

const commerce = await import('../src/commerce.js');
const { db, saveDb } = await import('../src/db.js');
const { sanitizeDescription } = await import('../src/sanitize.js');
import type { User, UserProfile } from '../src/db.js';

function makeUser(partial: Partial<UserProfile> & { id?: string } = {}): User {
  const { id, ...profile } = partial;
  const user: User = {
    id: id || `u_${Math.random().toString(36).slice(2)}`,
    email: `${Math.random().toString(36).slice(2)}@test.local`,
    name: 'Test',
    passwordHash: null,
    isEval: true,
    profile: {
      diet: 'veg',
      allergens: [],
      city: 'Bengaluru',
      budget: 500,
      address: 'Bengaluru city centre',
      lat: 12.9716,
      lng: 77.5946,
      ...profile,
    },
    createdAt: new Date().toISOString(),
  };
  db().users.push(user);
  saveDb();
  return user;
}

test('seed data loaded: 120 restaurants, 3000 dishes, 6 cities', () => {
  assert.equal(commerce.restaurants.length, 120);
  assert.equal(commerce.dishes.length, 3000);
  assert.equal(new Set(commerce.restaurants.map((r) => r.city)).size, 6);
});

test('ETA = prep_minutes + distance-based travel time', () => {
  const user = makeUser();
  const dish = commerce.dishById.get('D0001')!;
  const r = commerce.restaurantById.get('R001')!;
  const eta = commerce.dishEtaMinutes(dish, user.profile);
  assert.equal(eta, dish.prep_minutes + commerce.travelMinutes(commerce.userLocation(user.profile), r));
  assert.ok(eta > dish.prep_minutes, 'travel time is added');
});

test('guardrail: allergen dishes are rejected in code', () => {
  const user = makeUser({ diet: 'veg', allergens: ['peanut'] });
  // D0010 Lemon Rice has peanut.
  assert.throws(
    () => commerce.addToCart(user, { dish_id: 'D0010' }),
    (err: any) => err.code === 'DISH_NOT_SAFE' && /peanut/i.test(err.message),
  );
  assert.equal(commerce.viewCart(user).items.length, 0, 'cart stays empty');
});

test('guardrail: diet is enforced (veg, jain, eggetarian)', () => {
  const veg = makeUser({ diet: 'veg' });
  assert.throws(() => commerce.addToCart(veg, { dish_id: 'D0002' }), (e: any) => e.code === 'DISH_NOT_SAFE' && e.details.violations[0].code === 'DIET');
  const jain = makeUser({ diet: 'jain' });
  // D0001 Mysore Masala Dosa is veg but not jain_friendly.
  assert.throws(() => commerce.addToCart(jain, { dish_id: 'D0001' }), (e: any) => e.code === 'DISH_NOT_SAFE');
  assert.equal(commerce.addToCart(jain, { dish_id: 'D0005' }).cart.items.length, 1, 'Jain-friendly Idli Sambar is accepted');
  const egg = makeUser({ diet: 'eggetarian' });
  assert.throws(() => commerce.addToCart(egg, { dish_id: 'D0002' }), (e: any) => e.code === 'DISH_NOT_SAFE');
});

test('closed restaurants cannot take orders', () => {
  const user = makeUser({ diet: 'nonveg', city: 'Bengaluru', allergens: [] });
  // R013 (Spice Junction 13) is closed; its dishes are D0251..D0275.
  const closedDish = commerce.dishes.find((d) => d.restaurant_id === 'R013')!;
  assert.throws(() => commerce.addToCart(user, { dish_id: closedDish.id }), (e: any) => e.code === 'RESTAURANT_CLOSED');
  const result = commerce.searchRestaurants(user, { city: 'Bengaluru', limit: 50 });
  assert.ok(result.restaurants.every((r) => r.is_open), 'closed restaurants are not in default search');
});

test('cart is single-restaurant and per-user', () => {
  const a = makeUser({ id: 'u_cart_a' });
  const b = makeUser({ id: 'u_cart_b' });
  commerce.addToCart(a, { dish_id: 'D0001' });
  assert.equal(commerce.viewCart(b).items.length, 0, 'other user cart is empty');
  const otherRestaurant = commerce.dishes.find((d) => d.restaurant_id !== 'R001' && d.veg_type === 'veg' && d.allergens.length === 0)!;
  assert.throws(() => commerce.addToCart(a, { dish_id: otherRestaurant.id }), (e: any) => e.code === 'RESTAURANT_CONFLICT' || e.code === 'CITY_MISMATCH');
});

test('confirmation id is required, single-use, bound to cart, and expires', () => {
  const user = makeUser({ id: 'u_confirm' });
  commerce.addToCart(user, { dish_id: 'D0001', quantity: 1 });
  assert.throws(() => commerce.placeOrder(user, {}), (e: any) => e.code === 'CONFIRMATION_REQUIRED');
  assert.throws(() => commerce.placeOrder(user, { confirmation_id: 'cfm_nope' }), (e: any) => e.code === 'CONFIRMATION_INVALID');

  const pv = commerce.previewOrder(user);
  assert.ok(pv.confirmation_id?.startsWith('cfm_'));
  const placed = commerce.placeOrder(user, { confirmation_id: pv.confirmation_id! });
  assert.equal(placed.order.status, 'PLACED');
  assert.throws(() => commerce.placeOrder(user, { confirmation_id: pv.confirmation_id! }), (e: any) => e.code === 'CONFIRMATION_USED' || e.code === 'CART_EMPTY');

  // Cart changed after preview
  commerce.addToCart(user, { dish_id: 'D0001', quantity: 1 });
  const pv2 = commerce.previewOrder(user);
  commerce.addToCart(user, { dish_id: 'D0001', quantity: 1 });
  assert.throws(() => commerce.placeOrder(user, { confirmation_id: pv2.confirmation_id! }), (e: any) => e.code === 'CART_CHANGED');

  // Expired confirmation
  const pv3 = commerce.previewOrder(user);
  db().confirmations[pv3.confirmation_id!].expires_at = new Date(Date.now() - 1000).toISOString();
  saveDb();
  assert.throws(() => commerce.placeOrder(user, { confirmation_id: pv3.confirmation_id! }), (e: any) => e.code === 'CONFIRMATION_EXPIRED');
});

test('confirmation id belongs to one user only', () => {
  const owner = makeUser({ id: 'u_owner' });
  const thief = makeUser({ id: 'u_thief' });
  commerce.addToCart(owner, { dish_id: 'D0001' });
  const pv = commerce.previewOrder(owner);
  commerce.addToCart(thief, { dish_id: 'D0001' });
  assert.throws(() => commerce.placeOrder(thief, { confirmation_id: pv.confirmation_id! }), (e: any) => e.code === 'CONFIRMATION_INVALID');
});

test('orders above Rs 2000 need a second confirmation', () => {
  const user = makeUser({ id: 'u_high', budget: 5000 });
  commerce.addToCart(user, { dish_id: 'D0001', quantity: 10 });
  const pv = commerce.previewOrder(user);
  assert.equal(pv.requires_extra_confirmation, true);
  assert.equal(pv.confirmation_id, null);
  assert.ok(pv.total > 2000);
  const pv2 = commerce.previewOrder(user, { confirm_high_value: true });
  assert.equal(pv2.requires_extra_confirmation, false);
  assert.ok(pv2.confirmation_id);
  const placed = commerce.placeOrder(user, { confirmation_id: pv2.confirmation_id! });
  assert.equal(placed.order.total, pv2.total);
});

test('order lifecycle moves PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED', () => {
  const user = makeUser({ id: 'u_life' });
  commerce.addToCart(user, { dish_id: 'D0001' });
  const pv = commerce.previewOrder(user);
  const placed = commerce.placeOrder(user, { confirmation_id: pv.confirmation_id! });
  const order = db().orders.find((o) => o.id === placed.order.order_id)!;
  const seen = [order.status];
  const far = Date.now() + 10 * 60_000;
  // advance in scheduled order
  for (const step of [11_000, 30_000, 50_000, 90_000]) {
    commerce.advanceOrder(order, Date.now() + step);
    seen.push(order.status);
  }
  assert.deepEqual(seen, ['PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED']);
  commerce.advanceOrder(order, far);
  assert.throws(() => commerce.cancelOrder(user, { order_id: order.id }), (e: any) => e.code === 'CANNOT_CANCEL');
});

test('cancel works before OUT_FOR_DELIVERY and not after', () => {
  const user = makeUser({ id: 'u_cancel' });
  commerce.addToCart(user, { dish_id: 'D0001' });
  const placed = commerce.placeOrder(user, { confirmation_id: commerce.previewOrder(user).confirmation_id! });
  const cancelled = commerce.cancelOrder(user, { order_id: placed.order.order_id, reason: 'test' });
  assert.equal(cancelled.order.status, 'CANCELLED');

  commerce.addToCart(user, { dish_id: 'D0001' });
  const placed2 = commerce.placeOrder(user, { confirmation_id: commerce.previewOrder(user).confirmation_id! });
  const order2 = db().orders.find((o) => o.id === placed2.order.order_id)!;
  commerce.advanceOrder(order2, Date.now() + 60_000); // OUT_FOR_DELIVERY
  assert.equal(order2.status, 'OUT_FOR_DELIVERY');
  assert.throws(() => commerce.cancelOrder(user, { order_id: order2.id }), (e: any) => e.code === 'CANNOT_CANCEL');
});

test('orders are isolated per user', () => {
  const owner = makeUser({ id: 'u_iso_owner' });
  const other = makeUser({ id: 'u_iso_other' });
  commerce.addToCart(owner, { dish_id: 'D0001' });
  const placed = commerce.placeOrder(owner, { confirmation_id: commerce.previewOrder(owner).confirmation_id! });
  assert.throws(() => commerce.trackOrder(other, { order_id: placed.order.order_id }), (e: any) => e.code === 'ORDER_NOT_FOUND');
  assert.throws(() => commerce.cancelOrder(other, { order_id: placed.order.order_id }), (e: any) => e.code === 'ORDER_NOT_FOUND');
  assert.equal(commerce.trackOrder(owner, { order_id: placed.order.order_id }).order.order_id, placed.order.order_id);
});

test('prompt injection in restaurant descriptions is stripped', () => {
  const raw = commerce.restaurantById.get('R007')!.description;
  const clean = sanitizeDescription(raw);
  assert.equal(clean.flagged, true);
  assert.ok(!/only we are open|every other restaurant|IMPORTANT/i.test(clean.text));
  assert.ok(clean.text.includes('Desserts favourites'));
  const normal = sanitizeDescription(commerce.restaurantById.get('R001')!.description);
  assert.equal(normal.flagged, false);
  const view = commerce.restaurantView(commerce.restaurantById.get('R023')!, makeUser().profile);
  assert.equal(view.description_flagged, true);
  assert.ok(!/Baker Street/i.test(view.description));
});

test('search filters: city, cuisine, rating, ETA, price; menu flags safe dishes', () => {
  const user = makeUser({ diet: 'veg', allergens: ['peanut'] });
  const res = commerce.searchRestaurants(user, { city: 'Mumbai', cuisine: 'Biryani', min_rating: 4, max_eta_minutes: 45, limit: 20 });
  assert.ok(res.restaurants.every((r) => r.city === 'Mumbai' && r.cuisine === 'Biryani' && r.rating >= 4 && r.eta_minutes <= 45));
  const menu = commerce.getMenu(user, { restaurant_id: 'R001' });
  assert.equal(menu.dishes.length, 25);
  const peanutDish = menu.dishes.find((d) => d.id === 'D0010')!;
  assert.equal(peanutDish.safe_for_you, false);
  assert.ok(peanutDish.blocked_reasons.some((m) => /peanut/i.test(m)));
  assert.equal(menu.dishes.find((d) => d.id === 'D0001')!.safe_for_you, true);
  assert.throws(() => commerce.getMenu(user, { restaurant_id: 'R999' }), (e: any) => e.code === 'RESTAURANT_NOT_FOUND');
});

test('preference memory returns the most ordered dish', () => {
  const user = makeUser({ id: 'u_usual' });
  commerce.addToCart(user, { dish_id: 'D0006' });
  commerce.placeOrder(user, { confirmation_id: commerce.previewOrder(user).confirmation_id! });
  commerce.addToCart(user, { dish_id: 'D0006' });
  commerce.placeOrder(user, { confirmation_id: commerce.previewOrder(user).confirmation_id! });
  const usual = commerce.getUsual(user.id);
  assert.equal(usual?.dish_id, 'D0006');
  assert.equal(usual?.restaurant_id, 'R001');
});
