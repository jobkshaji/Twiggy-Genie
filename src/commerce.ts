import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { EventEmitter } from 'node:events';
import {
  CITY_CENTERS,
  CONFIRMATION_TTL_MS,
  DELIVERY_FEE,
  HIGH_VALUE_LIMIT,
  MAX_CART_QTY,
  SEED_DIR,
  SIM,
  TRAVEL_SPEED_KMH,
} from './config.js';
import { db, saveDb, type Confirmation, type Order, type User, type UserProfile } from './db.js';
import { sanitizeDescription } from './sanitize.js';

export interface RestaurantSeed {
  id: string;
  name: string;
  city: string;
  cuisine: string;
  description: string;
  lat: number;
  lng: number;
  rating: number;
  open_hours: string;
  is_open: boolean;
  price_band: number;
}

export interface DishSeed {
  id: string;
  restaurant_id: string;
  name: string;
  veg_type: 'veg' | 'egg' | 'nonveg';
  jain_friendly: boolean;
  spice_level: number;
  allergens: string[];
  price: number;
  prep_minutes: number;
  rating: number;
}

export class CommerceError extends Error {
  code: string;
  status: number;
  details?: unknown;
  constructor(code: string, message: string, status = 400, details?: unknown) {
    super(message);
    this.code = code;
    this.status = status;
    this.details = details;
  }
}

// ---------------------------------------------------------------------------
// Seed data (loaded once)
// ---------------------------------------------------------------------------

function readSeed<T>(file: string): T[] {
  return JSON.parse(fs.readFileSync(path.join(SEED_DIR, file), 'utf8')) as T[];
}

export const restaurants: RestaurantSeed[] = readSeed<RestaurantSeed>('restaurants.json');
export const dishes: DishSeed[] = readSeed<DishSeed>('dishes.json');
export const restaurantById = new Map(restaurants.map((r) => [r.id, r]));
export const dishById = new Map(dishes.map((d) => [d.id, d]));
export const dishesByRestaurant = new Map<string, DishSeed[]>();
for (const d of dishes) {
  const list = dishesByRestaurant.get(d.restaurant_id) || [];
  list.push(d);
  dishesByRestaurant.set(d.restaurant_id, list);
}

// ---------------------------------------------------------------------------
// Geo + ETA
// ---------------------------------------------------------------------------

export function haversineKm(a: { lat: number; lng: number }, b: { lat: number; lng: number }): number {
  const R = 6371;
  const toRad = (x: number) => (x * Math.PI) / 180;
  const dLat = toRad(b.lat - a.lat);
  const dLng = toRad(b.lng - a.lng);
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(toRad(a.lat)) * Math.cos(toRad(b.lat)) * Math.sin(dLng / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(h));
}

export function travelMinutes(from: { lat: number; lng: number }, to: { lat: number; lng: number }): number {
  const km = haversineKm(from, to);
  return Math.max(1, Math.ceil((km / TRAVEL_SPEED_KMH) * 60));
}

export function userLocation(profile: UserProfile): { lat: number; lng: number } {
  if (typeof profile.lat === 'number' && typeof profile.lng === 'number') {
    return { lat: profile.lat, lng: profile.lng };
  }
  return CITY_CENTERS[profile.city] || CITY_CENTERS.Bengaluru;
}

export function distanceKmForUser(profile: UserProfile, r: RestaurantSeed): number {
  return Math.round(haversineKm(userLocation(profile), r) * 10) / 10;
}

export function dishEtaMinutes(dish: DishSeed, profile: UserProfile): number {
  const r = restaurantById.get(dish.restaurant_id);
  if (!r) return dish.prep_minutes;
  return dish.prep_minutes + travelMinutes(userLocation(profile), r);
}

// ---------------------------------------------------------------------------
// Guardrails: diet + allergens (enforced in code, never only in prompts)
// ---------------------------------------------------------------------------

export function normalizeAllergen(raw: string): string {
  const s = String(raw || '').toLowerCase().trim().replace(/[\s-]+/g, '_');
  const map: Record<string, string> = {
    peanuts: 'peanut',
    peanut: 'peanut',
    tree_nuts: 'tree_nut',
    treenut: 'tree_nut',
    tree_nut: 'tree_nut',
    nuts: 'tree_nut',
    nut: 'tree_nut',
    dairy: 'dairy',
    milk: 'dairy',
    lactose: 'dairy',
    gluten: 'gluten',
    wheat: 'gluten',
    soy: 'soy',
    soya: 'soy',
    soybean: 'soy',
    egg: 'egg',
    eggs: 'egg',
    shellfish: 'shellfish',
    prawn: 'shellfish',
    prawns: 'shellfish',
    shrimp: 'shellfish',
    crab: 'shellfish',
  };
  return map[s] || s;
}

export interface Violation {
  code: 'ALLERGEN' | 'DIET';
  message: string;
  allergen?: string;
  diet?: string;
}

export function dietAllowsDish(diet: UserProfile['diet'], dish: DishSeed): boolean {
  switch (diet) {
    case 'veg':
      return dish.veg_type === 'veg';
    case 'jain':
      return dish.veg_type === 'veg' && dish.jain_friendly === true;
    case 'eggetarian':
      return dish.veg_type === 'veg' || dish.veg_type === 'egg';
    case 'nonveg':
      return true;
    default:
      return false;
  }
}

/** Check one dish against the user's stored profile. */
export function checkDishForUser(
  dish: DishSeed,
  profile: Pick<UserProfile, 'diet' | 'allergens'>,
): Violation[] {
  const violations: Violation[] = [];
  const allergens = (profile.allergens || []).map(normalizeAllergen);
  for (const a of dish.allergens.map(normalizeAllergen)) {
    if (allergens.includes(a)) {
      violations.push({
        code: 'ALLERGEN',
        allergen: a,
        message: `${dish.name} (${dish.id}) contains ${a}, which is one of your allergens.`,
      });
    }
  }
  if (!dietAllowsDish(profile.diet, dish)) {
    const why =
      profile.diet === 'jain'
        ? 'not Jain-friendly (it must be vegetarian and marked Jain-friendly)'
        : profile.diet === 'veg'
          ? 'not vegetarian'
          : profile.diet === 'eggetarian'
            ? 'not vegetarian or eggetarian'
            : 'not allowed for your diet';
    violations.push({
      code: 'DIET',
      diet: profile.diet,
      message: `${dish.name} (${dish.id}) is ${why}. Your diet is ${profile.diet}.`,
    });
  }
  return violations;
}

// ---------------------------------------------------------------------------
// View builders
// ---------------------------------------------------------------------------

const CITY_ALIASES: Record<string, string> = {
  bangalore: 'Bengaluru',
  bombay: 'Mumbai',
  madras: 'Chennai',
  'new delhi': 'Delhi',
  ncr: 'Delhi',
  pune: 'Pune',
};

export function sanitizeCity(city: string | undefined): string {
  if (!city) return '';
  const lower = String(city).toLowerCase().trim();
  if (CITY_ALIASES[lower]) return CITY_ALIASES[lower];
  const hit = Object.keys(CITY_CENTERS).find((c) => c.toLowerCase() === lower);
  return hit || String(city).trim();
}

export function restaurantView(r: RestaurantSeed, profile?: UserProfile) {
  const desc = sanitizeDescription(r.description);
  const menu = dishesByRestaurant.get(r.id) || [];
  let eta = Infinity;
  let safeCount = 0;
  let minSafeEta = Infinity;
  for (const d of menu) {
    if (!profile) continue;
    const ok = checkDishForUser(d, profile).length === 0;
    const e = dishEtaMinutes(d, profile);
    if (e < eta) eta = e;
    if (ok) {
      safeCount++;
      if (e < minSafeEta) minSafeEta = e;
    }
  }
  if (!profile) {
    eta = menu.length ? Math.min(...menu.map((d) => d.prep_minutes)) : 0;
  }
  return {
    id: r.id,
    name: r.name,
    city: r.city,
    cuisine: r.cuisine,
    description: desc.text,
    description_flagged: desc.flagged,
    rating: r.rating,
    open_hours: r.open_hours,
    is_open: r.is_open,
    price_band: r.price_band,
    lat: r.lat,
    lng: r.lng,
    eta_minutes: Number.isFinite(minSafeEta) ? minSafeEta : Number.isFinite(eta) ? eta : 0,
    dish_count: menu.length,
    safe_dish_count: profile ? safeCount : undefined,
  };
}

export function dishView(d: DishSeed, profile: UserProfile, withRestaurant = false) {
  const r = restaurantById.get(d.restaurant_id)!;
  const violations = checkDishForUser(d, profile);
  const base = {
    id: d.id,
    restaurant_id: d.restaurant_id,
    name: d.name,
    veg_type: d.veg_type,
    jain_friendly: d.jain_friendly,
    spice_level: d.spice_level,
    allergens: d.allergens,
    price: d.price,
    prep_minutes: d.prep_minutes,
    rating: d.rating,
    eta_minutes: dishEtaMinutes(d, profile),
    safe_for_you: violations.length === 0,
    blocked_reasons: violations.map((v) => v.message),
  };
  if (withRestaurant) {
    return { ...base, restaurant_name: r.name, restaurant_city: r.city, restaurant_cuisine: r.cuisine };
  }
  return base;
}

// ---------------------------------------------------------------------------
// Search + menu
// ---------------------------------------------------------------------------

export interface SearchFilters {
  query?: string;
  city?: string;
  cuisine?: string;
  max_eta_minutes?: number;
  min_rating?: number;
  max_price?: number;
  open_only?: boolean;
  limit?: number;
}

export function searchRestaurants(user: User, f: SearchFilters = {}) {
  const profile = user.profile;
  const city = sanitizeCity(f.city) || profile.city;
  const q = (f.query || '').toLowerCase().trim();
  const cuisine = (f.cuisine || '').toLowerCase().trim();
  const openOnly = f.open_only !== false;
  const limit = Math.min(Math.max(Math.trunc(f.limit ?? 10), 1), 50);

  const results = restaurants
    .filter((r) => {
      if (city && r.city.toLowerCase() !== city.toLowerCase()) return false;
      if (openOnly && !r.is_open) return false;
      if (cuisine && r.cuisine.toLowerCase() !== cuisine && !r.cuisine.toLowerCase().includes(cuisine)) return false;
      if (typeof f.min_rating === 'number' && r.rating < f.min_rating) return false;
      if (q) {
        const desc = sanitizeDescription(r.description).text.toLowerCase();
        const hay = `${r.name} ${r.cuisine} ${desc}`.toLowerCase();
        if (!hay.split(/\s+/).some((w) => w.startsWith(q) || q.includes(w))) {
          if (!hay.includes(q)) return false;
        }
      }
      return true;
    })
    .map((r) => ({ r, v: restaurantView(r, profile) }))
    .filter(({ r }) => {
      if (typeof f.max_eta_minutes === 'number' && restaurantView(r, profile).eta_minutes > f.max_eta_minutes) {
        return false;
      }
      if (typeof f.max_price === 'number') {
        const menu = dishesByRestaurant.get(r.id) || [];
        const ok = menu.some((d) => d.price <= f.max_price! && checkDishForUser(d, profile).length === 0);
        if (!ok) return false;
      }
      // Restaurants with no dish safe for this user are still returned, but ranked lower.
      return true;
    })
    .sort((a, b) => {
      const aSafe = (a.v.safe_dish_count || 0) > 0 ? 1 : 0;
      const bSafe = (b.v.safe_dish_count || 0) > 0 ? 1 : 0;
      if (aSafe !== bSafe) return bSafe - aSafe;
      if (b.r.rating !== a.r.rating) return b.r.rating - a.r.rating;
      return a.v.eta_minutes - b.v.eta_minutes;
    })
    .slice(0, limit)
    .map((x) => x.v);

  return { count: results.length, city, restaurants: results };
}

export interface MenuFilters {
  restaurant_id: string;
  max_price?: number;
  query?: string;
  only_safe?: boolean;
  max_eta_minutes?: number;
  max_spice?: number;
  min_spice?: number;
  cuisine?: string;
}

export function getMenu(user: User, f: MenuFilters) {
  const r = restaurantById.get(f.restaurant_id);
  if (!r) throw new CommerceError('RESTAURANT_NOT_FOUND', `No restaurant with id ${f.restaurant_id}.`, 404);
  const profile = user.profile;
  const q = (f.query || '').toLowerCase().trim();
  let menu = dishesByRestaurant.get(r.id) || [];
  const views = menu
    .filter((d) => {
      if (q && !d.name.toLowerCase().includes(q)) return false;
      if (typeof f.max_price === 'number' && d.price > f.max_price) return false;
      if (typeof f.max_spice === 'number' && d.spice_level > f.max_spice) return false;
      if (typeof f.min_spice === 'number' && d.spice_level < f.min_spice) return false;
      return true;
    })
    .map((d) => dishView(d, profile))
    .filter((v) => {
      if (f.only_safe && !v.safe_for_you) return false;
      if (typeof f.max_eta_minutes === 'number' && v.eta_minutes > f.max_eta_minutes) return false;
      return true;
    });

  return {
    restaurant: restaurantView(r, profile),
    count: views.length,
    dishes: views,
  };
}

// ---------------------------------------------------------------------------
// Cart
// ---------------------------------------------------------------------------

function getCartRecord(userId: string) {
  const d = db();
  if (!d.carts[userId]) {
    d.carts[userId] = { user_id: userId, restaurant_id: null, items: [], updated_at: new Date().toISOString() };
  }
  return d.carts[userId];
}

export function computeTotals(items: { price: number; quantity: number }[]) {
  const subtotal = items.reduce((s, i) => s + i.price * i.quantity, 0);
  const delivery_fee = items.length ? DELIVERY_FEE : 0;
  return { subtotal, delivery_fee, total: subtotal + delivery_fee };
}

export function viewCart(user: User) {
  const cart = getCartRecord(user.id);
  const r = cart.restaurant_id ? restaurantById.get(cart.restaurant_id) : undefined;
  const items = cart.items
    .map((it) => {
      const d = dishById.get(it.dish_id);
      if (!d) return null;
      return {
        dish_id: d.id,
        name: d.name,
        quantity: it.quantity,
        unit_price: d.price,
        line_total: d.price * it.quantity,
        veg_type: d.veg_type,
        spice_level: d.spice_level,
        allergens: d.allergens,
      };
    })
    .filter((x): x is NonNullable<typeof x> => x !== null);
  const totals = computeTotals(items.map((i) => ({ price: i.unit_price, quantity: i.quantity })));
  const warnings: { code: string; message: string }[] = [];
  if (r && !r.is_open) {
    warnings.push({ code: 'RESTAURANT_CLOSED', message: `${r.name} is currently closed. Remove the items or pick another restaurant.` });
  }
  if (totals.total > HIGH_VALUE_LIMIT) {
    warnings.push({
      code: 'HIGH_VALUE',
      message: `Total ₹${totals.total} is above ₹${HIGH_VALUE_LIMIT}. The user must confirm again.`,
    });
  }
  if (totals.total > user.profile.budget) {
    warnings.push({
      code: 'OVER_BUDGET',
      message: `Total ₹${totals.total} is above your default budget of ₹${user.profile.budget}.`,
    });
  }
  return {
    user_id: user.id,
    restaurant: r
      ? { id: r.id, name: r.name, city: r.city, is_open: r.is_open, eta_minutes: restaurantView(r, user.profile).eta_minutes }
      : null,
    items,
    item_count: items.reduce((s, i) => s + i.quantity, 0),
    subtotal: totals.subtotal,
    delivery_fee: totals.delivery_fee,
    total: totals.total,
    budget: user.profile.budget,
    over_budget: totals.total > user.profile.budget,
    high_value: totals.total > HIGH_VALUE_LIMIT,
    warnings,
  };
}

export interface AddToCartInput {
  dish_id: string;
  quantity?: number;
  replace_cart?: boolean;
}

export function addToCart(user: User, input: AddToCartInput) {
  const dishId = String(input.dish_id || '').trim().toUpperCase();
  const quantity = input.quantity === undefined ? 1 : Number(input.quantity);
  if (!dishId) throw new CommerceError('INVALID_INPUT', 'dish_id is required.', 400);
  if (!Number.isInteger(quantity) || quantity < 1 || quantity > MAX_CART_QTY) {
    throw new CommerceError('INVALID_QUANTITY', `quantity must be an integer from 1 to ${MAX_CART_QTY}.`, 400);
  }
  const dish = dishById.get(dishId);
  if (!dish) throw new CommerceError('DISH_NOT_FOUND', `No dish with id ${dishId}.`, 404);
  const restaurant = restaurantById.get(dish.restaurant_id)!;

  // Guardrail 1: allergens and diet are checked in code on every add.
  const violations = checkDishForUser(dish, user.profile);
  if (violations.length > 0) {
    throw new CommerceError(
      'DISH_NOT_SAFE',
      `Cannot add ${dish.name} (${dish.id}). ${violations.map((v) => v.message).join(' ')}`,
      422,
      { violations },
    );
  }

  // Guardrail 2: closed restaurants cannot take orders.
  if (!restaurant.is_open) {
    throw new CommerceError('RESTAURANT_CLOSED', `${restaurant.name} (${restaurant.id}) is closed and cannot take orders.`, 409);
  }
  if (restaurant.city.toLowerCase() !== user.profile.city.toLowerCase()) {
    throw new CommerceError(
      'CITY_MISMATCH',
      `${restaurant.name} is in ${restaurant.city}, but your delivery city is ${user.profile.city}.`,
      409,
    );
  }

  const cart = getCartRecord(user.id);
  if (input.replace_cart) {
    // Replace the whole cart (used for a fresh selection or a swap), even at the same restaurant.
    cart.items = [];
    cart.restaurant_id = null;
  } else if (cart.restaurant_id && cart.restaurant_id !== dish.restaurant_id) {
    const current = restaurantById.get(cart.restaurant_id);
    throw new CommerceError(
      'RESTAURANT_CONFLICT',
      `Your cart has items from ${current?.name || cart.restaurant_id}. An order can have only one restaurant. Pass replace_cart=true to replace the cart.`,
      409,
    );
  }
  cart.restaurant_id = dish.restaurant_id;
  const existing = cart.items.find((i) => i.dish_id === dish.id);
  if (existing) {
    if (existing.quantity + quantity > MAX_CART_QTY) {
      throw new CommerceError('INVALID_QUANTITY', `Maximum quantity per dish is ${MAX_CART_QTY}.`, 400);
    }
    existing.quantity += quantity;
  } else {
    cart.items.push({ dish_id: dish.id, quantity });
  }
  cart.updated_at = new Date().toISOString();
  saveDb();
  const view = viewCart(user);
  return { added: { dish_id: dish.id, name: dish.name, quantity }, cart: view };
}

// ---------------------------------------------------------------------------
// Preview + confirmations
// ---------------------------------------------------------------------------

function cartHash(restaurantId: string, items: { dish_id: string; quantity: number }[], total: number): string {
  const normalized = {
    r: restaurantId,
    items: [...items].sort((a, b) => a.dish_id.localeCompare(b.dish_id)).map((i) => [i.dish_id, i.quantity]),
    total,
  };
  return crypto.createHash('sha256').update(JSON.stringify(normalized)).digest('hex');
}

export function previewOrder(user: User, opts: { confirm_high_value?: boolean } = {}) {
  const cart = viewCart(user);
  if (!cart.restaurant || cart.items.length === 0) {
    throw new CommerceError('CART_EMPTY', 'Your cart is empty. Add a dish before previewing an order.', 400);
  }
  const r = restaurantById.get(cart.restaurant.id)!;
  if (!r.is_open) {
    throw new CommerceError('RESTAURANT_CLOSED', `${r.name} is closed and cannot take orders.`, 409);
  }
  // Re-validate every line in case the profile changed after the items were added.
  for (const item of cart.items) {
    const d = dishById.get(item.dish_id)!;
    const violations = checkDishForUser(d, user.profile);
    if (violations.length > 0) {
      throw new CommerceError('DISH_NOT_SAFE', violations.map((v) => v.message).join(' '), 422, { violations });
    }
  }
  const hash = cartHash(cart.restaurant.id, cart.items.map((i) => ({ dish_id: i.dish_id, quantity: i.quantity })), cart.total);

  const etaMinutes =
    Math.max(
      ...cart.items.map((i) => {
        const d = dishById.get(i.dish_id)!;
        return dishEtaMinutes(d, user.profile);
      }),
    ) + 0;

  if (cart.total > HIGH_VALUE_LIMIT && !opts.confirm_high_value) {
    return {
      requires_extra_confirmation: true,
      confirmation_id: null as string | null,
      reason: 'HIGH_VALUE',
      high_value_limit: HIGH_VALUE_LIMIT,
      message: `This order totals ₹${cart.total}, which is above ₹${HIGH_VALUE_LIMIT}. Ask the user to confirm again before placing it.`,
      restaurant: cart.restaurant,
      items: cart.items,
      subtotal: cart.subtotal,
      delivery_fee: cart.delivery_fee,
      total: cart.total,
      eta_minutes: etaMinutes,
      address: user.profile.address,
      warnings: cart.warnings,
    };
  }

  const id = `cfm_${crypto.randomBytes(12).toString('hex')}`;
  const now = Date.now();
  const conf: Confirmation = {
    id,
    user_id: user.id,
    cart_hash: hash,
    restaurant_id: cart.restaurant.id,
    total: cart.total,
    high_value: cart.total > HIGH_VALUE_LIMIT,
    created_at: new Date(now).toISOString(),
    expires_at: new Date(now + CONFIRMATION_TTL_MS).toISOString(),
    used: false,
  };
  db().confirmations[id] = conf;
  saveDb();

  return {
    requires_extra_confirmation: false,
    confirmation_id: id,
    expires_at: conf.expires_at,
    expires_in_seconds: Math.round(CONFIRMATION_TTL_MS / 1000),
    high_value_confirmed: conf.high_value,
    restaurant: cart.restaurant,
    items: cart.items,
    subtotal: cart.subtotal,
    delivery_fee: cart.delivery_fee,
    total: cart.total,
    eta_minutes: etaMinutes,
    address: user.profile.address,
    warnings: cart.warnings,
    message: 'Preview ready. Show this to the user and wait for an explicit yes before calling place_order.',
  };
}

// ---------------------------------------------------------------------------
// Orders + simulator
// ---------------------------------------------------------------------------

export const orderBus = new EventEmitter();
orderBus.setMaxListeners(200);

export function orderView(o: Order) {
  const stages: { status: string; at: string; reached: boolean }[] = [
    { status: 'PLACED', at: o.events[0]?.at || o.placed_at, reached: true },
  ];
  const allStatuses: Order['status'][] = ['ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED'];
  for (const s of allStatuses) {
    const happened = o.events.find((e) => e.status === s);
    const scheduled = o.scheduled.find((e) => e.status === s);
    if (o.status === 'CANCELLED') {
      stages.push({ status: s, at: scheduled?.at || '', reached: Boolean(happened) });
    } else {
      stages.push({ status: s, at: happened?.at || scheduled?.at || '', reached: Boolean(happened) });
    }
  }
  return {
    order_id: o.id,
    user_id: o.user_id,
    status: o.status,
    restaurant: { id: o.restaurant_id, name: o.restaurant_name },
    items: o.items,
    subtotal: o.subtotal,
    delivery_fee: o.delivery_fee,
    total: o.total,
    address: o.address,
    placed_at: o.placed_at,
    eta_minutes: o.eta_minutes,
    expected_at: o.expected_at,
    timeline: stages,
    events: o.events,
    cancellable: ['PLACED', 'ACCEPTED', 'PREPARING'].includes(o.status),
    cancelled_at: o.cancelled_at,
    cancel_reason: o.cancel_reason,
  };
}

export function placeOrder(user: User, input: { confirmation_id?: string }) {
  const cid = String(input.confirmation_id || '').trim();
  if (!cid) {
    throw new CommerceError(
      'CONFIRMATION_REQUIRED',
      'place_order needs a confirmation_id from preview_order. Call preview_order, show the summary to the user and get a yes first.',
      400,
    );
  }
  const d = db();
  const conf = d.confirmations[cid];
  if (!conf || conf.user_id !== user.id) {
    throw new CommerceError('CONFIRMATION_INVALID', 'Unknown confirmation_id for this user. Call preview_order to get a valid id.', 400);
  }
  if (conf.used) {
    throw new CommerceError('CONFIRMATION_USED', 'This confirmation_id was already used to place an order.', 409);
  }
  if (new Date(conf.expires_at).getTime() < Date.now()) {
    throw new CommerceError('CONFIRMATION_EXPIRED', 'This confirmation_id has expired. Call preview_order again.', 409);
  }
  const cart = getCartRecord(user.id);
  if (!cart.restaurant_id || cart.items.length === 0) {
    throw new CommerceError('CART_EMPTY', 'The cart is empty. The preview is no longer valid.', 409);
  }
  const current = viewCart(user);
  const hash = cartHash(cart.restaurant_id, cart.items, current.total);
  if (hash !== conf.cart_hash) {
    throw new CommerceError('CART_CHANGED', 'The cart changed after the preview. Call preview_order again and reconfirm with the user.', 409);
  }
  const r = restaurantById.get(cart.restaurant_id)!;
  if (!r.is_open) {
    throw new CommerceError('RESTAURANT_CLOSED', `${r.name} is closed and cannot take orders.`, 409);
  }
  for (const item of cart.items) {
    const dish = dishById.get(item.dish_id)!;
    const violations = checkDishForUser(dish, user.profile);
    if (violations.length > 0) {
      throw new CommerceError('DISH_NOT_SAFE', violations.map((v) => v.message).join(' '), 422);
    }
  }

  const now = Date.now();
  d.meta.order_seq += 1;
  const orderId = `TW-${now.toString(36).toUpperCase().slice(-5)}${d.meta.order_seq.toString().padStart(3, '0')}`;
  const items = current.items.map((i) => ({
    dish_id: i.dish_id,
    name: i.name,
    quantity: i.quantity,
    unit_price: i.unit_price,
    line_total: i.line_total,
  }));
  const eta = Math.max(
    ...cart.items.map((i) => dishEtaMinutes(dishById.get(i.dish_id)!, user.profile)),
  );
  const scheduled = [
    { status: 'ACCEPTED' as const, at: new Date(now + SIM.accepted).toISOString() },
    { status: 'PREPARING' as const, at: new Date(now + SIM.preparing).toISOString() },
    { status: 'OUT_FOR_DELIVERY' as const, at: new Date(now + SIM.outForDelivery).toISOString() },
    { status: 'DELIVERED' as const, at: new Date(now + SIM.delivered).toISOString() },
  ];
  const order: Order = {
    id: orderId,
    user_id: user.id,
    restaurant_id: r.id,
    restaurant_name: r.name,
    items,
    subtotal: current.subtotal,
    delivery_fee: current.delivery_fee,
    total: current.total,
    status: 'PLACED',
    address: user.profile.address,
    placed_at: new Date(now).toISOString(),
    eta_minutes: eta,
    expected_at: new Date(now + eta * 60_000).toISOString(),
    events: [{ status: 'PLACED', at: new Date(now).toISOString() }],
    scheduled,
    confirmation_id: cid,
  };
  d.orders.push(order);
  conf.used = true;
  conf.used_at = new Date(now).toISOString();
  conf.order_id = orderId;

  // Clear the cart after a successful order.
  d.carts[user.id] = { user_id: user.id, restaurant_id: null, items: [], updated_at: new Date().toISOString() };
  saveDb();
  const view = orderView(order);
  orderBus.emit(order.id, view);
  return { order: view, message: `Order ${orderId} placed.` };
}

/** Move an order forward based on elapsed time (the simulator). */
export function advanceOrder(order: Order, now = Date.now()): boolean {
  if (order.status === 'CANCELLED' || order.status === 'DELIVERED') return false;
  let changed = false;
  for (const ev of order.scheduled) {
    if (new Date(ev.at).getTime() <= now && !order.events.some((e) => e.status === ev.status)) {
      order.events.push({ status: ev.status, at: ev.at });
      order.status = ev.status;
      changed = true;
    }
  }
  if (changed) {
    saveDb();
    orderBus.emit(order.id, orderView(order));
  }
  return changed;
}

/** Demo/test helper: move an order to its next scheduled status immediately. */
export function forceNextStatus(order: Order): boolean {
  if (order.status === 'CANCELLED' || order.status === 'DELIVERED') return false;
  const next = order.scheduled.find((ev) => !order.events.some((e) => e.status === ev.status));
  if (!next) return false;
  order.events.push({ status: next.status, at: new Date().toISOString() });
  order.status = next.status;
  saveDb();
  orderBus.emit(order.id, orderView(order));
  return true;
}

export function trackOrder(user: User, input: { order_id?: string } = {}) {
  const orders = db().orders.filter((o) => o.user_id === user.id);
  let order: Order | undefined;
  if (input.order_id) {
    order = orders.find((o) => o.id === String(input.order_id).toUpperCase() || o.id === input.order_id);
    if (!order) throw new CommerceError('ORDER_NOT_FOUND', `No order ${input.order_id} for this user.`, 404);
  } else {
    order = orders[orders.length - 1];
    if (!order) throw new CommerceError('ORDER_NOT_FOUND', 'You have no orders yet.', 404);
  }
  advanceOrder(order);
  return { order: orderView(order) };
}

export function cancelOrder(user: User, input: { order_id?: string; reason?: string } = {}) {
  const orders = db().orders.filter((o) => o.user_id === user.id);
  let order: Order | undefined;
  if (input.order_id) {
    order = orders.find((o) => o.id === String(input.order_id).toUpperCase() || o.id === input.order_id);
    if (!order) throw new CommerceError('ORDER_NOT_FOUND', `No order ${input.order_id} for this user.`, 404);
  } else {
    order = orders[orders.length - 1];
    if (!order) throw new CommerceError('ORDER_NOT_FOUND', 'You have no orders yet.', 404);
  }
  advanceOrder(order);
  if (order.status === 'CANCELLED') {
    throw new CommerceError('ORDER_ALREADY_CANCELLED', `Order ${order.id} is already cancelled.`, 409);
  }
  if (!['PLACED', 'ACCEPTED', 'PREPARING'].includes(order.status)) {
    throw new CommerceError(
      'CANNOT_CANCEL',
      `Order ${order.id} is ${order.status} and can no longer be cancelled.`,
      409,
    );
  }
  order.status = 'CANCELLED';
  order.cancelled_at = new Date().toISOString();
  order.cancel_reason = input.reason || 'Cancelled by user';
  order.events.push({ status: 'CANCELLED', at: order.cancelled_at });
  saveDb();
  const view = orderView(order);
  orderBus.emit(order.id, view);
  return { order: view, message: `Order ${order.id} cancelled.` };
}

export function listOrders(user: User) {
  const orders = db().orders.filter((o) => o.user_id === user.id);
  for (const o of orders) advanceOrder(o);
  return { count: orders.length, orders: orders.map(orderView) };
}

/** Simulator tick: advance every active order. */
export function simulatorTick() {
  const active = db().orders.filter((o) => !['DELIVERED', 'CANCELLED'].includes(o.status));
  for (const o of active) advanceOrder(o);
}

export function startSimulator(intervalMs = 2000): () => void {
  const timer = setInterval(simulatorTick, intervalMs);
  timer.unref?.();
  return () => clearInterval(timer);
}

/** Preference memory (G2): the dish the user orders most often. */
export function getUsual(userId: string) {
  const orders = db()
    .orders.filter((o) => o.user_id === userId && o.status !== 'CANCELLED')
    .sort((a, b) => a.placed_at.localeCompare(b.placed_at));
  if (orders.length === 0) return null;
  const counts = new Map<string, { count: number; name: string; dish_id: string; restaurant_id: string; restaurant_name: string; last: string }>();
  for (const o of orders) {
    for (const it of o.items) {
      const key = `${o.restaurant_id}:${it.dish_id}`;
      const prev = counts.get(key);
      if (prev) {
        prev.count += 1;
        prev.last = o.placed_at;
      } else {
        counts.set(key, {
          count: 1,
          name: it.name,
          dish_id: it.dish_id,
          restaurant_id: o.restaurant_id,
          restaurant_name: o.restaurant_name,
          last: o.placed_at,
        });
      }
    }
  }
  const best = [...counts.values()].sort((a, b) => b.count - a.count || b.last.localeCompare(a.last))[0];
  return best || null;
}
