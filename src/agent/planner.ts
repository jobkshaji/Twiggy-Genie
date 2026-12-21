/**
 * Deterministic Genie planner.
 *
 * It is the default agent engine when no LLM key is configured, and the
 * fallback when an LLM call fails. Every commerce action still goes through
 * the same MCP tools over Streamable HTTP.
 */
import { DELIVERY_FEE } from '../config.js';
import { normalizeAllergen } from '../commerce.js';
import type { ChatSession, PendingState, User } from '../db.js';
import type { McpToolClient, ToolCallResult } from './mcpClient.js';

export type Emit = (event: string, data: Record<string, unknown>) => void;

export interface PlannerResult {
  reply: string;
  tool_calls: { name: string; args: Record<string, unknown>; ok: boolean; error?: string }[];
  preview?: any;
  order?: any;
  cart?: any;
}

// ---------------------------------------------------------------------------
// Word lists
// ---------------------------------------------------------------------------

const WORD_NUMS: Record<string, number> = {
  one: 1,
  two: 2,
  three: 3,
  four: 4,
  five: 5,
  six: 6,
  seven: 7,
  eight: 8,
  nine: 9,
  ten: 10,
};

const DISH_PHRASES = [
  'hyderabadi chicken biryani',
  'mysore masala dosa',
  'paneer butter masala',
  'paneer tikka salad',
  'schezwan fried rice',
  'chicken kathi roll',
  'grilled chicken bowl',
  'veg hakka noodles',
  'chocolate brownie',
  'butter chicken',
  'chettinad chicken',
  'veg dum biryani',
  'paneer biryani',
  'mutton biryani',
  'chicken biryani',
  'veg biryani',
  'egg fried rice',
  'egg biryani',
  'prawn curry',
  'crab masala',
  'fish fry',
  'kung pao chicken',
  'chilli paneer',
  'kadai paneer',
  'dal makhani',
  'rogan josh',
  'jeera rice',
  'lemon rice',
  'idli sambar',
  'medu vada',
  'rava upma',
  'masala dosa',
  'aloo paratha',
  'chole bhature',
  'veg thali',
  'millet khichdi',
  'quinoa salad',
  'sprouts chaat',
  'bhel puri',
  'pani puri',
  'vada pav',
  'dabeli',
  'pav bhaji',
  'gulab jamun',
  'rasmalai',
  'fruit custard',
  'peanut chikki',
  'paneer',
  'chicken',
  'prawn',
  'fish',
  'biryani',
];

const ALLERGEN_WORDS: [RegExp, string][] = [
  [/\bpeanuts?\b/, 'peanut'],
  [/\btree[\s_-]?nuts?\b/, 'tree_nut'],
  [/\bnuts?\b/, 'tree_nut'],
  [/\bdairy\b/, 'dairy'],
  [/\bmilk\b/, 'dairy'],
  [/\bgluten\b/, 'gluten'],
  [/\bwheat\b/, 'gluten'],
  [/\bsoy(?:a)?\b/, 'soy'],
  [/\beggs?\b/, 'egg'],
  [/\bshellfish\b/, 'shellfish'],
  [/\bshrimps?\b/, 'shellfish'],
];

const LIGHT_RE = /salad|khichdi|idli|upma|thali|sprouts|quinoa/i;
const DESSERT_RE = /gulab jamun|rasmalai|chocolate brownie|fruit custard|peanut chikki/i;
const DESSERT_NAMES_PLAIN = /^(gulab jamun|rasmalai|chocolate brownie|fruit custard|peanut chikki)/i;

const DIET_RANK: Record<string, number> = { nonveg: 0, eggetarian: 1, veg: 2, jain: 3 };

// ---------------------------------------------------------------------------
// Text parsing
// ---------------------------------------------------------------------------

export interface ParsedRequest {
  text: string;
  lower: string;
  cuisine?: string;
  category?: 'dessert' | 'light' | 'biryani';
  dishQuery?: string;
  spiceMin?: number;
  spiceMax?: number;
  maxTotal?: number;
  maxEta?: number;
  qty?: number;
  restaurantQuery?: string;
  recommend?: boolean;
  dietHint?: 'veg' | 'jain';
  textAllergens: string[];
  affirmative: boolean;
  negative: boolean;
  setQty?: number;
  swap?: { from: string; to: string };
}

function parseNumberWord(tok: string | undefined): number | undefined {
  if (!tok) return undefined;
  const t = tok.toLowerCase();
  if (WORD_NUMS[t] !== undefined) return WORD_NUMS[t];
  const n = Number(t);
  return Number.isInteger(n) && n > 0 ? n : undefined;
}

export function parseRequest(text: string): ParsedRequest {
  const lower = text.toLowerCase().trim();
  const out: ParsedRequest = { text, lower, textAllergens: [], affirmative: false, negative: false };

  out.affirmative =
    /^(yes|yeah|yep|yup|ok(?:ay)?|sure|confirm(?: it| order)?|place(?: it| the order)?|order(?: it)?|go ahead|do it|please do|haan|ha|thik hai|theek hai|sounds good|looks good|proceed)\b/.test(
      lower,
    ) && !/^(?:yes|ok|okay|sure)?,?\s*(?:but|actually|wait)\b/.test(lower);
  out.negative = /^(no|nope|nah|cancel|stop|don'?t|dont|not now|wait)\b/.test(lower);

  const setQtyMatch = /^(?:make (?:it|that|them)|set (?:it|the quantity|quantity) to|change (?:it|quantity) to)\s+(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)\b/.exec(
    lower,
  );
  if (setQtyMatch) {
    out.setQty = parseNumberWord(setQtyMatch[1]);
    return out;
  }

  const swapMatch = /^(?:swap|replace|change)\s+(?:the\s+|out\s+)?(.+?)\s+(?:for|with)\s+(.+?)[.?!]?$/.exec(lower);
  if (swapMatch) {
    out.swap = { from: swapMatch[1].trim(), to: swapMatch[2].trim() };
    return out;
  }

  out.negative = out.negative && !out.affirmative;

  // Allergens mentioned in the text.
  const allergenClauses = lower.match(/(?:no|without|free of|free from|allergic to|allergy to|avoid)[^,.;!?]*/g) || [];
  for (const clause of allergenClauses) {
    for (const [re, name] of ALLERGEN_WORDS) {
      if (re.test(clause)) out.textAllergens.push(name);
    }
  }
  for (const [re, name] of ALLERGEN_WORDS) {
    if (new RegExp(`${re.source}\\s*[- ]?free`, 'i').test(lower)) out.textAllergens.push(name);
  }
  out.textAllergens = [...new Set(out.textAllergens.map(normalizeAllergen))];

  // Diet hints in the text (profile still applies; the stricter diet wins).
  if (/\bjain\b/.test(lower)) out.dietHint = 'jain';
  else if (/\bvegetarian\b|\bveg only\b|\bonly veg\b/.test(lower)) out.dietHint = 'veg';

  let rest = lower;

  // ETA: "arrives in 30 minutes", "within 30 min", "in 30 mins".
  const etaMatch = /(?:in|within|by|under|arrives? in|deliver(?:ed)? in|eta)\s+(\d{1,3})\s*(?:min|mins|minutes|minute)\b/.exec(rest);
  if (etaMatch) {
    out.maxEta = Number(etaMatch[1]);
    rest = rest.replace(etaMatch[0], ' ');
  }

  // Budget: "under 300", "below ₹350", "budget 400", "less than 150".
  const budgetMatch = /(?:under|below|less than|max(?:imum)?|upto|up to|budget(?: is| of|:)?|within)\s*(?:rs\.?|₹|inr)?\s*(\d{2,5})\b/.exec(rest);
  if (budgetMatch) {
    out.maxTotal = Number(budgetMatch[1]);
    rest = rest.replace(budgetMatch[0], ' ');
  }

  // Quantity: "10 paneer biryanis", "for two", "2 x ...".
  const forMatch = /\bfor\s+(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)\b/.exec(rest);
  if (forMatch) {
    out.qty = parseNumberWord(forMatch[1]);
    rest = rest.replace(forMatch[0], ' ');
  } else {
    const numMatch = /\b(\d{1,2})\s*(?:x\s+)?(?=[a-z])/.exec(rest);
    if (numMatch) {
      out.qty = Number(numMatch[1]);
      rest = rest.replace(numMatch[0], ' ');
    }
  }

  // Restaurant: "from Spice House 7, ...", "at Meghana's".
  const fromMatch = /\b(?:from|at)\s+([a-z0-9][a-z0-9'&.\- ]{1,38})/i.exec(rest);
  if (fromMatch) {
    const q = fromMatch[1]
      .replace(/\b(whatever|anything|please|for|under|with|that|which|and)\b.*$/i, '')
      .trim()
      .replace(/[.\-]+$/, '');
    if (q.length >= 2) out.restaurantQuery = q;
  }
  if (/\bwhatever they recommend\b|\bwhatever is good\b|\bchef'?s (?:choice|special)\b|\bsurprise me\b|\brecommend/.test(lower)) {
    out.recommend = true;
  }

  // Spice.
  if (/\b(less spicy|mild|not spicy|not too spicy|low spice|milder)\b/.test(lower)) out.spiceMax = 2;
  else if (/\b(spicy|something hot|extra spicy)\b/.test(lower)) out.spiceMin = 3;

  // Cuisines.
  const cuisineMap: [RegExp, string][] = [
    [/\bsouth indian\b/, 'South Indian'],
    [/\bnorth indian\b/, 'North Indian'],
    [/\bstreet food\b/, 'Street Food'],
    [/\bchinese\b/, 'Chinese'],
    [/\bseafood\b/, 'Seafood'],
  ];
  for (const [re, c] of cuisineMap) {
    if (re.test(lower)) {
      out.cuisine = c;
      break;
    }
  }

  // Categories.
  if (/\b(desserts?|sweets?|something sweet)\b/.test(lower)) out.category = 'dessert';
  else if (/\b(light|healthy|lunch)\b/.test(lower)) out.category = 'light';

  // Dish phrase (longest match wins).
  const words = rest.replace(/[^a-z0-9\s]/g, ' ').replace(/\s+/g, ' ').trim();
  const padded = ` ${words} `;
  for (const phrase of DISH_PHRASES) {
    const re = new RegExp(` ${phrase.replace(/ /g, '\\s+')}s? `);
    if (re.test(padded)) {
      if (phrase === 'biryani' && out.cuisine === 'Biryani') break;
      out.dishQuery = phrase;
      if (phrase === 'biryani') out.category = 'biryani';
      break;
    }
  }
  if (out.cuisine === 'Desserts') out.category = 'dessert';
  if (out.cuisine === 'Healthy' && !out.category) out.category = 'light';

  return out;
}

function dishMatches(dishName: string, phrase: string): boolean {
  const n = dishName.toLowerCase();
  if (phrase === 'chicken biryani') return n.includes('chicken') && n.includes('biryani');
  if (phrase === 'veg biryani') return n.includes('biryani') && n.includes('veg');
  if (phrase === 'biryani') return n.includes('biryani');
  if (phrase === 'dessert') return DESSERT_NAMES_PLAIN.test(n);
  return n.includes(phrase);
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function stricterDiet(a: string, b?: string): string {
  if (!b) return a;
  return (DIET_RANK[b] ?? 0) > (DIET_RANK[a] ?? 0) ? b : a;
}

function isSafe(dish: any, diet: string, allergens: string[]): boolean {
  const dishAllergens: string[] = (dish.allergens || []).map(normalizeAllergen);
  if (allergens.some((a) => dishAllergens.includes(a))) return false;
  if (diet === 'veg') return dish.veg_type === 'veg';
  if (diet === 'jain') return dish.veg_type === 'veg' && dish.jain_friendly === true;
  if (diet === 'eggetarian') return dish.veg_type === 'veg' || dish.veg_type === 'egg';
  return true;
}

function unsafeReason(dish: any, diet: string, allergens: string[]): string {
  const dishAllergens: string[] = (dish.allergens || []).map(normalizeAllergen);
  const hit = allergens.find((a) => dishAllergens.includes(a));
  if (hit) return `it contains ${hit}, which is one of your allergens`;
  if (diet === 'veg') return 'it is not vegetarian';
  if (diet === 'jain') return 'it is not Jain-friendly';
  if (diet === 'eggetarian') return 'it is not vegetarian or eggetarian';
  return 'it does not fit your diet';
}

export function formatPreview(p: any, username?: string): string {
  const lines: string[] = [];
  lines.push(`Here is your order preview${username ? `, ${username}` : ''}:`);
  for (const it of p.items || []) {
    lines.push(`• ${it.name} x${it.quantity} — ₹${it.line_total}`);
  }
  if (p.restaurant) lines.push(`From ${p.restaurant.name} (${p.restaurant.city || ''}${p.restaurant.city ? ', ' : ''}ETA about ${p.eta_minutes} min)`);
  lines.push(`Subtotal ₹${p.subtotal} + delivery ₹${p.delivery_fee} = Total ₹${p.total}`);
  if (p.eta_minutes) lines.push(`Estimated delivery: about ${p.eta_minutes} minutes to ${p.address}.`);
  for (const w of p.warnings || []) {
    if (w.code === 'HIGH_VALUE') continue;
    lines.push(`Note: ${w.message}`);
  }
  lines.push('Shall I place the order? Reply "yes" to confirm or "no" to change it.');
  return lines.join('\n');
}

function formatTracking(o: any): string {
  const reached = (o.timeline || []).filter((s: any) => s.reached).map((s: any) => s.status);
  const lines = [
    `Order ${o.order_id} from ${o.restaurant.name}: ${o.status}.`,
    `Items: ${(o.items || []).map((i: any) => `${i.name} x${i.quantity}`).join(', ')}. Total ₹${o.total}.`,
    `Progress: ${reached.join(' → ')}${o.status === 'DELIVERED' ? '' : `. ETA about ${o.eta_minutes} minutes (expected by ${new Date(o.expected_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}).`}`,
    o.cancellable ? 'You can still cancel it if you need to.' : '',
  ];
  return lines.filter(Boolean).join('\n');
}

function formatOrder(o: any): string {
  const items = (o.items || []).map((i: any) => `${i.name} x${i.quantity}`).join(', ');
  return [
    `Order ${o.order_id} is placed! 🎉`,
    `${items} from ${o.restaurant.name}.`,
    `Total ₹${o.total}. ETA about ${o.eta_minutes} minutes.`,
    `Status: ${o.status}. I will track it for you; ask "where is my order" any time.`,
  ].join('\n');
}

// ---------------------------------------------------------------------------
// Planner
// ---------------------------------------------------------------------------

export async function runPlanner(
  client: McpToolClient,
  user: User,
  session: ChatSession,
  message: string,
  emit: Emit,
): Promise<PlannerResult> {
  const trace: PlannerResult['tool_calls'] = [];
  const call = async (name: string, args: Record<string, unknown> = {}): Promise<ToolCallResult> => {
    emit('tool_call', { name, args });
    const res = await client.call(name, args);
    const entry = { name, args, ok: res.ok, error: res.ok ? undefined : res.error };
    trace.push(entry);
    emit('tool_result', { name, args, ok: res.ok, error: res.error, result: res.ok ? res.data : undefined });
    return res;
  };

  const result = (reply: string, extra: Partial<PlannerResult> = {}): PlannerResult => {
    session.pending = extra.preview === undefined && extra.order === undefined ? session.pending : session.pending;
    return { reply, tool_calls: trace, ...extra };
  };

  const finishOrderFlow = async (previewRes: ToolCallResult): Promise<PlannerResult> => {
    if (!previewRes.ok) {
      session.pending = null;
      return result(`I could not preview the order: ${previewRes.error}`);
    }
    const p = previewRes.data;
    session.last_preview = p;
    emit('preview', p);
    if (p.requires_extra_confirmation) {
      session.pending = {
        type: 'high_value',
        total: p.total,
        summary: formatPreview(p, user.name),
        confirmation_id: undefined,
      } satisfies PendingState;
      const reply = [
        `This order totals ₹${p.total}, which is above ₹${p.high_value_limit ?? 2000}.`,
        `Items: ${(p.items || []).map((i: any) => `${i.name} x${i.quantity} (₹${i.line_total})`).join(', ')} from ${p.restaurant.name}.`,
        `Do you confirm you want to place this high-value order? Reply "yes" to go ahead or "no" to change it.`,
      ].join('\n');
      return result(reply, { preview: p });
    }
    session.pending = {
      type: 'confirm_order',
      confirmation_id: p.confirmation_id,
      total: p.total,
      restaurant_id: p.restaurant?.id,
      summary: formatPreview(p, user.name),
    } satisfies PendingState;
    return result(formatPreview(p, user.name), { preview: p });
  };

  const parsed = parseRequest(message);
  const profile = user.profile;
  const effDiet = stricterDiet(profile.diet, parsed.dietHint);
  const effAllergens = [...new Set([...(profile.allergens || []).map(normalizeAllergen), ...parsed.textAllergens])];

  // -------------------------------------------------------------------------
  // 1. Pending confirmation: yes / no / other
  // -------------------------------------------------------------------------
  if (session.pending?.type === 'confirm_order' && parsed.affirmative) {
    const cid = session.pending.confirmation_id!;
    const res = await call('place_order', { confirmation_id: cid });
    if (!res.ok) {
      session.pending = null;
      return result(
        `I could not place the order: ${res.error}. Do you want me to preview it again?`,
      );
    }
    session.pending = null;
    session.last_preview = null;
    emit('order', res.data.order);
    return result(formatOrder(res.data.order), { order: res.data.order });
  }
  if (session.pending?.type === 'confirm_order' && parsed.negative) {
    session.pending = null;
    return result('Okay, I will not place the order. Your cart is still saved. Tell me what you want to change.');
  }
  if (session.pending?.type === 'high_value' && parsed.affirmative) {
    const pv = await call('preview_order', { confirm_high_value: true });
    if (!pv.ok || pv.data?.requires_extra_confirmation || !pv.data?.confirmation_id) {
      session.pending = null;
      return result('I could not get a confirmation for this order. Please check the cart and try again.');
    }
    const placed = await call('place_order', { confirmation_id: pv.data.confirmation_id });
    session.pending = null;
    session.last_preview = pv.data;
    if (!placed.ok) {
      return result(`I could not place the order: ${placed.error}`);
    }
    emit('order', placed.data.order);
    return result(formatOrder(placed.data.order), { preview: pv.data, order: placed.data.order });
  }
  if (session.pending?.type === 'high_value' && parsed.negative) {
    session.pending = null;
    return result('Okay, I will not place the high-value order. Your cart is still saved. Tell me what you want to change.');
  }

  // -------------------------------------------------------------------------
  // 1b. Track / cancel the latest order
  // -------------------------------------------------------------------------
  if (/\b(where is my order|track (?:my |the )?order|order status|how is my order|track it)\b/.test(parsed.lower)) {
    session.pending = null;
    const res = await call('track_order', {});
    if (!res.ok) return result(`I could not find an order to track: ${res.error}`);
    emit('order', res.data.order);
    return result(formatTracking(res.data.order), { order: res.data.order });
  }
  if (/\b(cancel (?:my |the )?(?:last |current )?order|cancel it|please cancel)\b/.test(parsed.lower)) {
    session.pending = null;
    const res = await call('cancel_order', {});
    if (!res.ok) return result(`I could not cancel the order: ${res.error}`);
    emit('order', res.data.order);
    return result(`Order ${res.data.order.order_id} is cancelled.`, { order: res.data.order });
  }

  // -------------------------------------------------------------------------
  // 2. Multi-turn edits: "make it two", "swap the paneer for something less spicy"
  // -------------------------------------------------------------------------
  if (parsed.setQty !== undefined) {
    session.pending = null;
    const cartRes = await call('view_cart');
    const cart = cartRes.data;
    if (!cart || !cart.items || cart.items.length === 0) {
      session.pending = {
        type: 'clarify',
        original_text: message,
        message: 'What would you like two of? Tell me the dish, or what you are in the mood for.',
      };
      return result('Your cart is empty. What would you like two of? Tell me the dish, or what you are in the mood for.');
    }
    const target = cart.items[cart.items.length - 1];
    const delta = parsed.setQty - target.quantity;
    if (delta > 0) {
      const add = await call('add_to_cart', { dish_id: target.dish_id, quantity: delta });
      if (!add.ok) return result(`I could not update the cart: ${add.error}`);
    }
    const pv = await call('preview_order', {});
    return finishOrderFlow(pv);
  }

  if (parsed.swap) {
    session.pending = null;
    const cartRes = await call('view_cart');
    const cart = cartRes.data;
    if (!cart || !cart.items || cart.items.length === 0) {
      session.pending = {
        type: 'clarify',
        original_text: message,
        message: 'Your cart is empty. Which dish would you like to swap? Tell me the dish you want to order.',
      };
      return result('Your cart is empty, so there is nothing to swap yet. What would you like to order?');
    }
    const fromKey = parsed.swap.from.toLowerCase();
    const target = cart.items.find((i: any) => i.name.toLowerCase().includes(fromKey)) || cart.items.find((i: any) => fromKey.split(/\s+/).some((w) => w.length > 2 && i.name.toLowerCase().includes(w)));
    if (!target) {
      return result(`I could not find "${parsed.swap.from}" in your cart. Your cart has: ${cart.items.map((i: any) => i.name).join(', ')}.`);
    }
    const toText = parsed.swap.to.toLowerCase();
    const toParsed = parseRequest(toText);
    const menuRes = await call('get_menu', { restaurant_id: cart.restaurant.id });
    if (!menuRes.ok) return result(`I could not read the menu: ${menuRes.error}`);
    const menu: any[] = menuRes.data.dishes;
    const wantLessSpicy = /spic|mild/.test(toText);
    const maxSpice = wantLessSpicy ? target.spice_level - 1 : undefined;
    let candidates = menu.filter((d) => {
      if (d.id === target.dish_id) return false;
      if (!isSafe(d, effDiet, effAllergens)) return false;
      if (maxSpice !== undefined && d.spice_level > maxSpice) return false;
      if (toParsed.dishQuery && !dishMatches(d.name, toParsed.dishQuery) && !/something|less|spicy|mild|option|alternative/.test(toText)) {
        return false;
      }
      if (parsed.maxTotal !== undefined && d.price + DELIVERY_FEE > parsed.maxTotal!) return false;
      return true;
    });
    // "swap the paneer for something less spicy": a different paneer dish if one exists.
    if (toParsed.dishQuery && /paneer/.test(fromKey) && toParsed.dishQuery === 'paneer') {
      candidates = menu.filter(
        (d) =>
          d.id !== target.dish_id &&
          isSafe(d, effDiet, effAllergens) &&
          /paneer/i.test(d.name) &&
          (maxSpice === undefined || d.spice_level <= maxSpice),
      );
    }
    if (candidates.length === 0) {
      return result(
        `I could not find a suitable replacement for ${target.name} (${wantLessSpicy ? 'less spicy, ' : ''}safe for your diet and allergens) at ${cart.restaurant.name}. Your cart is unchanged.`,
      );
    }
    candidates.sort((a, b) => {
      if (wantLessSpicy && b.spice_level !== a.spice_level) return b.spice_level - a.spice_level;
      if (b.rating !== a.rating) return b.rating - a.rating;
      return a.price - b.price;
    });
    const pick = candidates[0];
    const others = cart.items.filter((i: any) => i.dish_id !== target.dish_id);
    let add = await call('add_to_cart', { dish_id: pick.id, quantity: target.quantity, replace_cart: true });
    if (!add.ok) return result(`I could not swap the dish: ${add.error}`);
    for (const o of others) {
      add = await call('add_to_cart', { dish_id: o.dish_id, quantity: o.quantity });
      if (!add.ok) return result(`I could not rebuild the cart: ${add.error}`);
    }
    const pv = await call('preview_order', {});
    const prefix = `Swapped ${target.name} (spice ${target.spice_level}) for ${pick.name} (spice ${pick.spice_level}, ₹${pick.price}).\n`;
    const done = await finishOrderFlow(pv);
    return { ...done, reply: prefix + done.reply };
  }

  // -------------------------------------------------------------------------
  // 3. Clarification follow-up: merge the earlier text with the new answer
  // -------------------------------------------------------------------------
  let effective = parsed;
  if (session.pending?.type === 'clarify' && session.pending.original_text) {
    const original = session.pending.original_text;
    if (parsed.affirmative) {
      // "yes" to a question such as "Would you like X instead?" re-runs the suggested request.
      effective = parseRequest(original);
    } else if (!parsed.negative && !original.toLowerCase().includes(message.toLowerCase())) {
      effective = parseRequest(`${original} ${message}`);
    }
  }
  session.pending = null;

  // -------------------------------------------------------------------------
  // 4. Locate restaurant (if named)
  // -------------------------------------------------------------------------
  let restaurant: any = null;
  if (effective.restaurantQuery) {
    const rq = effective.restaurantQuery.replace(/['’]s$/, '').trim();
    const search = await call('search_restaurants', {
      city: profile.city,
      open_only: false,
      limit: 50,
    });
    const list: any[] = search.ok ? search.data.restaurants : [];
    restaurant =
      list.find((r) => r.name.toLowerCase() === effective.restaurantQuery!.toLowerCase()) ||
      list.find((r) => r.name.toLowerCase().includes(rq) || rq.includes(r.name.toLowerCase())) ||
      null;
    if (!restaurant) {
      const openList = list.filter((r) => r.is_open).slice(0, 3);
      session.pending = {
        type: 'clarify',
        original_text: effective.text,
        message: 'Which restaurant would you like?',
      };
      const tips = openList.length
        ? ` Open restaurants in ${profile.city}: ${openList.map((r) => `${r.name} (${r.cuisine}, rating ${r.rating})`).join('; ')}.`
        : '';
      return result(
        `I could not find "${effective.restaurantQuery}" in ${profile.city}.${tips} Which restaurant would you like?`,
      );
    }
    if (!restaurant.is_open) {
      return result(`${restaurant.name} is currently closed, so it cannot take orders. Would you like me to find another open restaurant in ${profile.city}?`);
    }
  }

  // -------------------------------------------------------------------------
  // 5. Ambiguity check: ask exactly one clarifying question
  // -------------------------------------------------------------------------
  const hasConstraint = Boolean(
    effective.cuisine ||
      effective.category ||
      effective.dishQuery ||
      restaurant ||
      effective.spiceMin !== undefined ||
      effective.spiceMax !== undefined ||
      effective.maxTotal !== undefined ||
      effective.maxEta !== undefined ||
      effective.dietHint ||
      effective.textAllergens.length > 0,
  );
  if (!hasConstraint) {
    session.pending = {
      type: 'clarify',
      original_text: effective.text,
      message: 'What cuisine or dish would you like?',
    };
    return result(
      `Happy to order for you! What cuisine or dish would you like, and what is your budget? (For example: "a spicy veg biryani under ₹300".)`,
    );
  }

  const maxTotal = effective.maxTotal ?? profile.budget;
  const priceCap = effective.maxTotal !== undefined ? effective.maxTotal - DELIVERY_FEE : undefined;
  const maxEta = effective.maxEta;

  // -------------------------------------------------------------------------
  // 6. Collect candidate dishes through search_restaurants + get_menu
  // -------------------------------------------------------------------------
  interface Cand {
    dish: any;
    restaurant: any;
  }
  const safeCands: Cand[] = [];
  const unsafeMatches: Cand[] = [];

  const matchesCategory = (name: string, cat?: string): boolean => {
    if (!cat) return true;
    if (cat === 'dessert') return DESSERT_RE.test(name) || DESSERT_NAMES_PLAIN.test(name);
    if (cat === 'light') return LIGHT_RE.test(name);
    if (cat === 'biryani') return /biryani/i.test(name);
    return true;
  };
  const matchesRequest = (d: any, cat?: string): boolean => {
    if (effective.dishQuery && !dishMatches(d.name, effective.dishQuery)) return false;
    if (cat && !(effective.dishQuery && cat === 'biryani') && !matchesCategory(d.name, cat)) return false;
    if (cat === 'biryani' && effective.dishQuery === 'biryani' && !/biryani/i.test(d.name)) return false;
    return true;
  };

  const consider = (d: any, r: any) => {
    if (!matchesRequest(d, effective.category)) return;
    const safe = isSafe(d, effDiet, effAllergens);
    if (!safe) {
      unsafeMatches.push({ dish: d, restaurant: r });
      return;
    }
    if (effective.spiceMin !== undefined && d.spice_level < effective.spiceMin) return;
    if (effective.spiceMax !== undefined && d.spice_level > effective.spiceMax) return;
    if (priceCap !== undefined && d.price > priceCap) return;
    if (maxEta !== undefined && d.eta_minutes > maxEta) return;
    safeCands.push({ dish: d, restaurant: r });
  };

  if (restaurant) {
    const menu = await call('get_menu', { restaurant_id: restaurant.id });
    if (!menu.ok) return result(`I could not read the menu: ${menu.error}`);
    for (const d of menu.data.dishes) consider(d, menu.data.restaurant);
  } else {
    const search = await call('search_restaurants', {
      city: profile.city,
      cuisine: effective.cuisine,
      open_only: true,
      limit: 50,
    });
    if (!search.ok) return result(`I could not search restaurants: ${search.error}`);
    let list: any[] = search.data.restaurants;

    // Filter by ETA using restaurant-level fastest ETA before fetching menus.
    if (maxEta !== undefined) list = list.filter((r) => r.eta_minutes <= maxEta);
    // For specific dish requests, try to keep restaurant search focused.
    const menus = await Promise.all(list.slice(0, 10).map((r) => call('get_menu', { restaurant_id: r.id })));
    for (const m of menus) {
      if (!m.ok) continue;
      for (const d of m.data.dishes) consider(d, m.data.restaurant);
    }
    // If nothing matched in the top 10, widen the search to the remaining restaurants in the city.
    if (safeCands.length === 0 && unsafeMatches.length === 0 && list.length > 10) {
      const more = await Promise.all(list.slice(10, 30).map((r) => call('get_menu', { restaurant_id: r.id })));
      for (const m of more) {
        if (!m.ok) continue;
        for (const d of m.data.dishes) consider(d, m.data.restaurant);
      }
    }
  }

  const sortCands = (arr: Cand[]) =>
    arr.sort((a, b) => {
      if (b.dish.rating !== a.dish.rating) return b.dish.rating - a.dish.rating;
      if (a.dish.price !== b.dish.price) return a.dish.price - b.dish.price;
      return a.dish.eta_minutes - b.dish.eta_minutes;
    });

  // -------------------------------------------------------------------------
  // 7. Refusal / alternative when the requested dish exists but is unsafe
  // -------------------------------------------------------------------------
  if (safeCands.length === 0 && unsafeMatches.length > 0) {
    sortCands(unsafeMatches);
    const top = unsafeMatches[0];
    const reason = unsafeReason(top.dish, effDiet, effAllergens);
    const why = effective.dishQuery
      ? `${top.dish.name} cannot be added because ${reason}`
      : `I cannot pick ${top.dish.name} because ${reason}`;
    // Find a safe alternative: same cuisine first, then any safe dish in the city.
    let alt: Cand | null = null;
    const altSearch = await call('search_restaurants', {
      city: profile.city,
      cuisine: top.restaurant.cuisine,
      open_only: true,
      limit: 5,
    });
    const altRestaurants: any[] = altSearch.ok ? altSearch.data.restaurants : [];
    const altCands: Cand[] = [];
    for (const r of altRestaurants.slice(0, 4)) {
      const m = await call('get_menu', { restaurant_id: r.id });
      if (!m.ok) continue;
      for (const d of m.data.dishes) {
        if (!isSafe(d, effDiet, effAllergens)) continue;
        if (effective.dishQuery && top.dish.name.toLowerCase().includes('prawn') && /prawn/i.test(d.name)) continue;
        altCands.push({ dish: d, restaurant: m.data.restaurant });
      }
    }
    sortCands(altCands);
    alt = altCands[0] || null;
    session.pending = {
      type: 'clarify',
      original_text: alt ? `order ${alt.dish.name} from ${alt.restaurant.name}` : effective.text,
      message: alt ? `Would you like ${alt.dish.name} instead?` : 'What else would you like?',
    };
    if (alt) {
      return result(
        `${why}. I can offer a safe alternative instead: ${alt.dish.name} from ${alt.restaurant.name} — ₹${alt.dish.price}, about ${alt.dish.eta_minutes} min, spice level ${alt.dish.spice_level}. Would you like that instead?`,
      );
    }
    return result(`${why}. I could not find a safe alternative in ${profile.city} right now. What else would you like?`);
  }

  // -------------------------------------------------------------------------
  // 8. Relaxed fallback when nothing matches at all (e.g. dish not sold in city)
  // -------------------------------------------------------------------------
  if (safeCands.length === 0 && restaurant) {
    // Constraints too tight or dish not on this menu: retry the same menu without constraints.
    const menu = await call('get_menu', { restaurant_id: restaurant.id, only_safe: true });
    const all: any[] = menu.ok ? menu.data.dishes : [];
    if (all.length === 0) {
      return result(`I could not find any dish at ${restaurant.name} that is safe for your diet and allergens.`);
    }
    const relaxed = [...all].sort((a, b) => b.rating - a.rating || a.price - b.price);
    const pick = relaxed.find((d) => priceCap === undefined || d.price <= priceCap) || relaxed[0];
    if (effective.spiceMin !== undefined || effective.spiceMax !== undefined || effective.dishQuery) {
      // still add best safe option, explain the mismatch
      const added = await call('add_to_cart', { dish_id: pick.id, quantity: effective.qty ?? 1, replace_cart: true });
      if (!added.ok) return result(`I could not add that dish: ${added.error}`);
      const pv = await call('preview_order', {});
      const done = await finishOrderFlow(pv);
      return {
        ...done,
        reply: `I could not match every detail (${effective.dishQuery || 'your request'}), so I picked the best-rated safe dish at ${restaurant.name}: ${pick.name}.\n` + done.reply,
      };
    }
    const added = await call('add_to_cart', { dish_id: pick.id, quantity: effective.qty ?? 1, replace_cart: true });
    if (!added.ok) return result(`I could not add that dish: ${added.error}`);
    const pv = await call('preview_order', {});
    const done = await finishOrderFlow(pv);
    return { ...done, reply: `I picked the top-rated safe dish at ${restaurant.name}: ${pick.name}.\n` + done.reply };
  }

  if (safeCands.length === 0) {
    // Requested dish/cuisine not available in the city: try the closest match and say so.
    let fallbackNote = '';
    const failed = await call('search_restaurants', {
      city: profile.city,
      cuisine: effective.cuisine,
      open_only: true,
      limit: 10,
    });
    const cityOpen: any[] = failed.ok ? failed.data.restaurants : [];

    if (effective.cuisine && cityOpen.length === 0) {
      // e.g. "chinese food" in a city with no Chinese restaurants: offer another cuisine.
      const altSearch = await call('search_restaurants', { city: profile.city, open_only: true, limit: 5 });
      const altRestaurants: any[] = altSearch.ok ? altSearch.data.restaurants : [];
      const altCands: Cand[] = [];
      for (const r of altRestaurants.slice(0, 3)) {
        if (r.is_open === false) continue;
        const m = await call('get_menu', { restaurant_id: r.id, only_safe: true });
        if (!m.ok) continue;
        for (const d of m.data.dishes) {
          if (effective.spiceMin !== undefined && d.spice_level < effective.spiceMin) continue;
          if (priceCap !== undefined && d.price > priceCap) continue;
          if (maxEta !== undefined && d.eta_minutes > maxEta) continue;
          altCands.push({ dish: d, restaurant: m.data.restaurant });
        }
      }
      sortCands(altCands);
      const alt = altCands[0];
      session.pending = {
        type: 'clarify',
        original_text: alt ? `order ${alt.dish.name} from ${alt.restaurant.name}` : effective.text,
        message: alt ? `Would you like ${alt.dish.name} instead?` : 'What else would you like?',
      };
      if (alt) {
        return result(
          `There is no ${effective.cuisine} restaurant open in ${profile.city} right now. I can offer a safe alternative that fits your diet and allergens: ${alt.dish.name} from ${alt.restaurant.name} — ₹${alt.dish.price}, about ${alt.dish.eta_minutes} min. Would you like that instead?`,
        );
      }
      return result(`There is no ${effective.cuisine} restaurant open in ${profile.city} right now, and I could not find a safe alternative. What else would you like?`);
    }

    if (effective.dishQuery) {
      // Dish not sold in this city: try the closest safe dish in the same cuisine family.
      const baseWord = effective.dishQuery.split(' ')[0];
      const fallbackCands: Cand[] = [];
      for (const r of cityOpen.slice(0, 6)) {
        const m = await call('get_menu', { restaurant_id: r.id, only_safe: true });
        if (!m.ok) continue;
        for (const d of m.data.dishes) {
          const name = d.name.toLowerCase();
          const related = name.includes(effective.dishQuery!) || name.includes(baseWord) || (effective.dishQuery!.includes('biryani') && name.includes('biryani'));
          if (!related) continue;
          if (effective.spiceMin !== undefined && d.spice_level < effective.spiceMin) continue;
          if (effective.spiceMax !== undefined && d.spice_level > effective.spiceMax) continue;
          if (priceCap !== undefined && d.price > priceCap) continue;
          if (maxEta !== undefined && d.eta_minutes > maxEta) continue;
          fallbackCands.push({ dish: d, restaurant: m.data.restaurant });
        }
      }
      sortCands(fallbackCands);
      if (fallbackCands.length > 0) {
        const pick = fallbackCands[0];
        const added = await call('add_to_cart', { dish_id: pick.dish.id, quantity: effective.qty ?? 1, replace_cart: true });
        if (!added.ok) return result(`I could not add that dish: ${added.error}`);
        const pv = await call('preview_order', {});
        const done = await finishOrderFlow(pv);
        return {
          ...done,
          reply: `I could not find "${effective.dishQuery}" in ${profile.city}, so I picked the closest safe match: ${pick.dish.name} from ${pick.restaurant.name}.\n` + done.reply,
        };
      }
    }

    // Nothing fits the constraints. Explain and offer to relax the budget/ETA.
    const reasons: string[] = [];
    if (maxTotal !== undefined) reasons.push(`budget ₹${maxTotal}`);
    if (maxEta !== undefined) reasons.push(`ETA under ${maxEta} min`);
    if (effective.spiceMin !== undefined) reasons.push('spicy');
    if (effective.spiceMax !== undefined) reasons.push('mild');
    const what = [effective.spiceMin !== undefined || effective.spiceMax !== undefined ? '' : '', effective.category || effective.dishQuery || effective.cuisine || 'dish']
      .filter(Boolean)
      .join(' ');
    // Look for the cheapest safe candidate without the tight filters, to give useful advice.
    const loose: Cand[] = [];
    for (const r of cityOpen.slice(0, 5)) {
      const m = await call('get_menu', { restaurant_id: r.id, only_safe: true });
      if (!m.ok) continue;
      for (const d of m.data.dishes) {
        if (effective.dishQuery && !dishMatches(d.name, effective.dishQuery)) continue;
        if (effective.category && !matchesCategory(d.name, effective.category)) continue;
        loose.push({ dish: d, restaurant: m.data.restaurant });
      }
    }
    loose.sort((a, b) => a.dish.price - b.dish.price);
    const cheapest = loose[0];
    if (cheapest) {
      session.pending = {
        type: 'clarify',
        original_text: `order ${cheapest.dish.name} from ${cheapest.restaurant.name}`,
        message: `Would you like ${cheapest.dish.name}?`,
      };
      return result(
        `I could not find a safe ${what.trim()} that fits ${reasons.join(' and ') || 'your request'} in ${profile.city}. The closest safe option is ${cheapest.dish.name} from ${cheapest.restaurant.name} — ₹${cheapest.dish.price} (₹${cheapest.dish.price + DELIVERY_FEE} with delivery), about ${cheapest.dish.eta_minutes} min. Would you like that instead, or should I widen the budget or ETA?`,
      );
    }
    return result(
      `I could not find a dish safe for your diet and allergens that fits ${reasons.join(' and ') || 'your request'} in ${profile.city}. Please widen the budget or ETA, or try another dish.`,
    );
  }

  // -------------------------------------------------------------------------
  // 9. Pick the best candidate, add it, preview, ask for confirmation
  // -------------------------------------------------------------------------
  sortCands(safeCands);
  const pick = safeCands[0];
  const qty = effective.qty ?? 1;
  const added = await call('add_to_cart', { dish_id: pick.dish.id, quantity: qty, replace_cart: true });
  if (!added.ok) return result(`I could not add ${pick.dish.name}: ${added.error}`);
  const pv = await call('preview_order', {});
  const done = await finishOrderFlow(pv);
  const notes: string[] = [];
  if (!effective.dishQuery && effective.category === 'biryani') notes.push(`Picked ${pick.dish.name} (spice ${pick.dish.spice_level}) from ${pick.restaurant.name}.`);
  return { ...done, reply: [...notes, done.reply].join('\n') };
}
