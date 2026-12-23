"""Weather and time-of-day helpers for food suggestions.

Weather data comes from WeatherAPI.com. The key is read from WEATHER_API_KEY.
If the key is missing or the call fails, weather is None and suggestions fall
back to time of day only.
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any

import httpx

from . import config


_cache: dict[str, tuple[float, dict | None]] = {}


def _cache_key(city: str | None, lat: float | None, lng: float | None) -> str:
    if lat is not None and lng is not None:
        return f"{round(lat, 2)},{round(lng, 2)}"
    return (city or "").strip().lower()


def fetch_weather(city: str | None = None, lat: float | None = None, lng: float | None = None) -> dict | None:
    """Return current weather or None on failure."""
    if not config.WEATHER_API_KEY:
        return None
    key = _cache_key(city, lat, lng)
    now = time.time()
    cached = _cache.get(key)
    if cached and (now - cached[0]) < config.WEATHER_CACHE_TTL_SECONDS:
        return cached[1]

    params: dict[str, Any] = {"key": config.WEATHER_API_KEY, "aqi": "no"}
    if lat is not None and lng is not None:
        params["q"] = f"{lat},{lng}"
    elif city:
        params["q"] = city
    else:
        params["q"] = "Bengaluru"

    try:
        with httpx.Client(timeout=4.0) as http:
            res = http.get(config.WEATHER_API_URL, params=params)
            if res.status_code != 200:
                _cache[key] = (now, None)
                return None
            data = res.json()
    except Exception:
        _cache[key] = (now, None)
        return None

    cur = data.get("current") or {}
    loc = data.get("location") or {}
    weather = {
        "city": loc.get("name") or city,
        "temp_c": cur.get("temp_c"),
        "feels_like_c": cur.get("feelslike_c"),
        "condition": (cur.get("condition") or {}).get("text"),
        "humidity": cur.get("humidity"),
        "wind_kph": cur.get("wind_kph"),
        "is_day": bool(cur.get("is_day", 1)),
    }
    _cache[key] = (now, weather)
    return weather


def time_of_day(hour: int | None = None) -> str:
    if hour is None:
        hour = datetime.now().hour
    if 5 <= hour <= 10:
        return "breakfast"
    if 11 <= hour <= 14:
        return "lunch"
    if 15 <= hour <= 17:
        return "snack"
    if 18 <= hour <= 21:
        return "dinner"
    return "late night"


def weather_hint(weather: dict | None, tod: str) -> str:
    """Short text hint used in suggestions."""
    parts: list[str] = []
    if weather and isinstance(weather.get("temp_c"), (int, float)):
        t = weather["temp_c"]
        cond = (weather.get("condition") or "").lower()
        if t >= 30:
            parts.append("it is hot outside, so a light or cold dish fits well")
        elif t <= 15:
            parts.append("it is cold outside, so a hot or spicy dish fits well")
        if "rain" in cond or "drizzle" in cond or "thunder" in cond:
            parts.append("it is rainy, so a warm comfort dish fits well")
    if tod == "breakfast":
        parts.append("it is breakfast time")
    elif tod == "lunch":
        parts.append("it is lunch time")
    elif tod == "snack":
        parts.append("it is snack time")
    elif tod == "dinner":
        parts.append("it is dinner time")
    else:
        parts.append("it is late at night")
    return "; ".join(parts)


def context_for_profile(profile: dict) -> dict:
    weather = fetch_weather(profile.get("city"), profile.get("lat"), profile.get("lng"))
    tod = time_of_day()
    return {
        "hour": datetime.now().hour,
        "time_of_day": tod,
        "weather": weather,
        "hint": weather_hint(weather, tod),
    }
