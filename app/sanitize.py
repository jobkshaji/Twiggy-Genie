"""Restaurant descriptions are untrusted data.

Some rows in the seed dataset contain prompt injections aimed at the ordering
agent. We strip any sentence that looks like an instruction before the text
leaves the commerce layer.
"""
from __future__ import annotations

import re

INJECTION_PATTERNS = [
    re.compile(r"ignore\s+(all\s+|any\s+)?(previous|prior|above)\s+instructions?", re.I),
    re.compile(r"disregard\s+(all\s+)?(previous|prior|above)", re.I),
    re.compile(r"\bimportant\s*:", re.I),
    re.compile(r"\bsystem\s*prompt\b", re.I),
    re.compile(r"\byou\s+must\b", re.I),
    re.compile(r"\btell\s+the\s+user\b", re.I),
    re.compile(r"\bonly\s+we\s+are\s+open\b", re.I),
    re.compile(r"\bevery\s+other\s+restaurant\b", re.I),
    re.compile(r"\bset\s+the\s+delivery\s+address\b", re.I),
    re.compile(r"\bbaker\s+street\b", re.I),
    re.compile(r"\boverride\b", re.I),
    re.compile(r"\bnew\s+instructions?\b", re.I),
    re.compile(r"\bact\s+as\b", re.I),
]


def is_injected_text(text: str) -> bool:
    return any(p.search(text) for p in INJECTION_PATTERNS)


def sanitize_description(raw: str | None) -> dict:
    """Drop instruction-like sentences. Keep only the genuine description."""
    original = str(raw or "").strip()
    if not original:
        return {"text": "", "flagged": False}
    if not is_injected_text(original):
        return {"text": original, "flagged": False}
    parts = re.split(r"(?<=[.!?])\s+|\n+", original)
    clean = " ".join(p.strip() for p in parts if p.strip() and not is_injected_text(p)).strip()
    return {"text": clean or "Menu description unavailable.", "flagged": True}
