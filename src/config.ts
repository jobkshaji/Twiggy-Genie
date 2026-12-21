import path from 'node:path';
import fs from 'node:fs';

export const ROOT = process.cwd();
export const DATA_DIR = process.env.DATA_DIR || path.join(ROOT, 'data');
export const SEED_DIR = process.env.SEED_DIR || path.join(DATA_DIR, 'seed');
export const DB_FILE = process.env.DB_FILE || path.join(DATA_DIR, 'db.json');
export const PUBLIC_DIR = path.join(ROOT, 'public');
export const PORT = Number(process.env.PORT || 8787);
export const HOST = process.env.HOST || '127.0.0.1';
export const AUTH_SECRET = process.env.AUTH_SECRET || '';
export const TOKEN_TTL_SECONDS = 60 * 60 * 24 * 30; // 30 days

/** Delivery pricing. Tax is included in dish prices. */
export const DELIVERY_FEE = Number(process.env.DELIVERY_FEE ?? 25);
/** Orders above this value need an extra confirmation. */
export const HIGH_VALUE_LIMIT = 2000;
/** Delivery travel speed used for ETA = prep_minutes + travel minutes. */
export const TRAVEL_SPEED_KMH = 30;
/** Confirmation ids from preview_order expire after this many milliseconds. */
export const CONFIRMATION_TTL_MS = Number(process.env.CONFIRMATION_TTL_MS ?? 10 * 60 * 1000);
export const MAX_CART_QTY = 50;

/** Order-status simulator timings, in milliseconds after placement. */
export const SIM = {
  accepted: Number(process.env.SIM_ACCEPT_MS ?? 10_000),
  preparing: Number(process.env.SIM_PREPARE_MS ?? 25_000),
  outForDelivery: Number(process.env.SIM_OUT_MS ?? 45_000),
  delivered: Number(process.env.SIM_DELIVERED_MS ?? 75_000),
};

export const CITY_CENTERS: Record<string, { lat: number; lng: number }> = {
  Bengaluru: { lat: 12.9716, lng: 77.5946 },
  Mumbai: { lat: 19.076, lng: 72.8777 },
  Delhi: { lat: 28.6139, lng: 77.209 },
  Hyderabad: { lat: 17.385, lng: 78.4867 },
  Chennai: { lat: 13.0827, lng: 80.2707 },
  Pune: { lat: 18.5204, lng: 73.8567 },
};

export const DIETS = ['veg', 'jain', 'eggetarian', 'nonveg'] as const;
export type Diet = (typeof DIETS)[number];

export const KNOWN_ALLERGENS = ['peanut', 'tree_nut', 'dairy', 'gluten', 'soy', 'egg', 'shellfish'] as const;

/** LLM configuration (OpenAI-compatible). Empty key -> deterministic planner. */
export function llmConfig() {
  const explicitKey = process.env.LLM_API_KEY || '';
  const explicitBase = process.env.LLM_BASE_URL || '';
  const explicitModel = process.env.LLM_MODEL || '';
  if (explicitKey) {
    return {
      enabled: true,
      apiKey: explicitKey,
      baseUrl: (explicitBase || 'https://api.openai.com/v1').replace(/\/$/, ''),
      model: explicitModel || 'gpt-4o-mini',
      provider: 'openai-compatible' as const,
    };
  }
  if (process.env.OPENROUTER_API_KEY) {
    return {
      enabled: true,
      apiKey: process.env.OPENROUTER_API_KEY,
      baseUrl: 'https://openrouter.ai/api/v1',
      model: explicitModel || 'google/gemini-2.5-flash',
      provider: 'openrouter' as const,
    };
  }
  if (process.env.GROQ_API_KEY) {
    return {
      enabled: true,
      apiKey: process.env.GROQ_API_KEY,
      baseUrl: 'https://api.groq.com/openai/v1',
      model: explicitModel || 'llama-3.3-70b-versatile',
      provider: 'groq' as const,
    };
  }
  if (process.env.GEMINI_API_KEY) {
    return {
      enabled: true,
      apiKey: process.env.GEMINI_API_KEY,
      baseUrl: 'https://generativelanguage.googleapis.com/v1beta/openai',
      model: explicitModel || 'gemini-2.5-flash',
      provider: 'gemini' as const,
    };
  }
  return { enabled: false, apiKey: '', baseUrl: '', model: 'rules', provider: 'rules' as const };
}

export function ensureDataDir() {
  fs.mkdirSync(DATA_DIR, { recursive: true });
}
