"""Configuration loaded from environment variables."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Read .env so PORT, HOST and the LLM keys apply without exporting them first.
# A value already set in the shell wins over the file.
try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
except Exception:  # pragma: no cover - dotenv is optional
    pass

DATA_DIR = Path(os.environ.get("DATA_DIR") or (ROOT / "data"))
SEED_DIR = Path(os.environ.get("SEED_DIR") or (DATA_DIR / "seed"))
DB_FILE = Path(os.environ.get("DB_FILE") or (DATA_DIR / "db.json"))
PUBLIC_DIR = ROOT / "public"

PORT = int(os.environ.get("PORT") or 8787)
HOST = os.environ.get("HOST") or "127.0.0.1"
AUTH_SECRET = os.environ.get("AUTH_SECRET") or ""
TOKEN_TTL_SECONDS = 60 * 60 * 24 * 30  # 30 days

# Delivery pricing. Tax is included in dish prices.
DELIVERY_FEE = int(os.environ.get("DELIVERY_FEE") or 25)
# Orders above this value need an extra confirmation.
HIGH_VALUE_LIMIT = 2000
# Delivery travel speed used for ETA = prep_minutes + travel minutes.
TRAVEL_SPEED_KMH = 30
# Confirmation ids from preview_order expire after this many milliseconds.
CONFIRMATION_TTL_MS = int(os.environ.get("CONFIRMATION_TTL_MS") or 10 * 60 * 1000)
MAX_CART_QTY = 50

# Order-status simulator timings, in milliseconds after placement.
SIM = {
    "accepted": int(os.environ.get("SIM_ACCEPT_MS") or 10_000),
    "preparing": int(os.environ.get("SIM_PREPARE_MS") or 25_000),
    "out_for_delivery": int(os.environ.get("SIM_OUT_MS") or 45_000),
    "delivered": int(os.environ.get("SIM_DELIVERED_MS") or 75_000),
}

CITY_CENTERS = {
    "Bengaluru": {"lat": 12.9716, "lng": 77.5946},
    "Mumbai": {"lat": 19.0760, "lng": 72.8777},
    "Delhi": {"lat": 28.6139, "lng": 77.2090},
    "Hyderabad": {"lat": 17.3850, "lng": 78.4867},
    "Chennai": {"lat": 13.0827, "lng": 80.2707},
    "Pune": {"lat": 18.5204, "lng": 73.8567},
}

WEATHER_API_KEY = os.environ.get("WEATHER_API_KEY") or ""
WEATHER_API_URL = os.environ.get("WEATHER_API_URL") or "https://api.weatherapi.com/v1/current.json"
WEATHER_CACHE_TTL_SECONDS = int(os.environ.get("WEATHER_CACHE_TTL_SECONDS") or 600)

DIETS = ("veg", "jain", "eggetarian", "nonveg")
KNOWN_ALLERGENS = ("peanut", "tree_nut", "dairy", "gluten", "soy", "egg", "shellfish")


def llm_config() -> dict:
    """LLM configuration (OpenAI-compatible). Empty key -> deterministic planner."""
    explicit_key = os.environ.get("LLM_API_KEY") or ""
    explicit_base = os.environ.get("LLM_BASE_URL") or ""
    explicit_model = os.environ.get("LLM_MODEL") or ""
    if explicit_key:
        return {
            "enabled": True,
            "api_key": explicit_key,
            "base_url": (explicit_base or "https://api.openai.com/v1").rstrip("/"),
            "model": explicit_model or "gpt-4o-mini",
            "provider": "openai-compatible",
        }
    if os.environ.get("OPENROUTER_API_KEY"):
        return {
            "enabled": True,
            "api_key": os.environ["OPENROUTER_API_KEY"],
            "base_url": "https://openrouter.ai/api/v1",
            "model": explicit_model or "google/gemini-2.5-flash",
            "provider": "openrouter",
        }
    if os.environ.get("GROQ_API_KEY"):
        return {
            "enabled": True,
            "api_key": os.environ["GROQ_API_KEY"],
            "base_url": "https://api.groq.com/openai/v1",
            "model": explicit_model or "openai/gpt-oss-120b",
            "provider": "groq",
        }
    if os.environ.get("GEMINI_API_KEY"):
        return {
            "enabled": True,
            "api_key": os.environ["GEMINI_API_KEY"],
            "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
            "model": explicit_model or "gemini-2.5-flash",
            "provider": "gemini",
        }
    return {"enabled": False, "api_key": "", "base_url": "", "model": "rules", "provider": "rules"}
