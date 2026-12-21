import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { DB_FILE, ensureDataDir } from './config.js';

export interface UserProfile {
  diet: 'veg' | 'jain' | 'eggetarian' | 'nonveg';
  allergens: string[];
  city: string;
  budget: number;
  address: string;
  lat: number;
  lng: number;
}

export interface User {
  id: string;
  email: string;
  name: string;
  passwordHash: string | null;
  isEval: boolean;
  profile: UserProfile;
  createdAt: string;
}

export interface CartItem {
  dish_id: string;
  quantity: number;
}

export interface Cart {
  user_id: string;
  restaurant_id: string | null;
  items: CartItem[];
  updated_at: string;
}

export type OrderStatus =
  | 'PLACED'
  | 'ACCEPTED'
  | 'PREPARING'
  | 'OUT_FOR_DELIVERY'
  | 'DELIVERED'
  | 'CANCELLED';

export interface OrderItem {
  dish_id: string;
  name: string;
  quantity: number;
  unit_price: number;
  line_total: number;
}

export interface OrderEvent {
  status: OrderStatus;
  at: string;
}

export interface Order {
  id: string;
  user_id: string;
  restaurant_id: string;
  restaurant_name: string;
  items: OrderItem[];
  subtotal: number;
  delivery_fee: number;
  total: number;
  status: OrderStatus;
  address: string;
  placed_at: string;
  eta_minutes: number;
  expected_at: string;
  events: OrderEvent[];
  scheduled: { status: OrderStatus; at: string }[];
  cancelled_at?: string;
  cancel_reason?: string;
  confirmation_id: string;
}

export interface Confirmation {
  id: string;
  user_id: string;
  cart_hash: string;
  restaurant_id: string;
  total: number;
  high_value: boolean;
  created_at: string;
  expires_at: string;
  used: boolean;
  used_at?: string;
  order_id?: string;
}

export interface ChatTurn {
  role: 'user' | 'assistant';
  content: string;
  at: string;
}

export interface PendingState {
  type: 'confirm_order' | 'high_value' | 'clarify';
  message?: string;
  confirmation_id?: string;
  restaurant_id?: string;
  total?: number;
  summary?: string;
  original_text?: string;
}

export interface ChatSession {
  id: string;
  user_id: string;
  messages: ChatTurn[];
  pending: PendingState | null;
  last_preview: unknown | null;
  high_value_approved?: boolean;
  updated_at: string;
}

export interface Database {
  meta: { secret: string; order_seq: number; created_at: string };
  users: User[];
  carts: Record<string, Cart>;
  orders: Order[];
  confirmations: Record<string, Confirmation>;
  sessions: Record<string, ChatSession>;
}

let cache: Database | null = null;

function freshDb(): Database {
  return {
    meta: { secret: '', order_seq: 0, created_at: new Date().toISOString() },
    users: [],
    carts: {},
    orders: [],
    confirmations: {},
    sessions: {},
  };
}

export function db(): Database {
  if (cache) return cache;
  ensureDataDir();
  if (fs.existsSync(DB_FILE)) {
    try {
      const parsed = JSON.parse(fs.readFileSync(DB_FILE, 'utf8')) as Partial<Database>;
      cache = { ...freshDb(), ...parsed, meta: { ...freshDb().meta, ...(parsed.meta || {}) } };
    } catch {
      cache = freshDb();
    }
  } else {
    cache = freshDb();
  }
  return cache;
}

/** Persist the database atomically (write temp file, then rename). */
export function saveDb(): void {
  if (!cache) return;
  ensureDataDir();
  const tmp = `${DB_FILE}.${process.pid}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(cache));
  fs.renameSync(tmp, DB_FILE);
}

/** Test helper: drop the in-memory cache and reload from disk. */
export function resetDbCache(): void {
  cache = null;
}

export function newId(prefix: string, bytes = 9): string {
  return `${prefix}_${crypto.randomBytes(bytes).toString('base64url')}`;
}

/** Remove internal data of a session before sending it to a client. */
export function publicSession(s: ChatSession) {
  return {
    id: s.id,
    messages: s.messages,
    pending: s.pending,
    updated_at: s.updated_at,
  };
}

export function dbFilePath(): string {
  return path.resolve(DB_FILE);
}
