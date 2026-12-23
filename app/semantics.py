"""Semantic helpers for Genie.

Humans type fast and make mistakes. These helpers let the server match by
meaning and tolerate small typos, instead of exact word-for-word checks:

- `correct_typos`: fixes common misspellings of food words ("desert" -> "dessert",
  "paner" -> "paneer", "briyani" -> "biryani").
- `semantic_match(dish_name, query)`: True when a dish means the same as the
  query (substring, typo-tolerant tokens, or synonyms).
- `semantic_text_match(haystack, query)`: the same for free text such as
  restaurant name/cuisine/description.
- `is_action_phrase(query)`: True when a query only holds action words
  ("add", "cart", "add to cart") and is not a food request.
"""
from __future__ import annotations

import json
import re
from difflib import SequenceMatcher

from .config import SEED_DIR

# Action words and small glue words. A query made only from these is not food.
ACTION_WORDS = {
    "add", "put", "insert", "include", "plus", "cart", "basket", "it", "this", "that",
    "them", "these", "those", "my", "the", "a", "an", "to", "in", "into", "on", "of",
    "for", "me", "please", "pls", "plz", "now", "also", "and", "some", "order", "orders",
    "buy", "get", "give", "bring", "want", "need", "like", "items", "item", "dish",
    "dishes", "food", "something", "anything", "yes", "no", "ok", "okay", "cancel",
    "remove", "delete", "clear", "empty", "drop", "checkout", "confirm", "place",
    "show", "view", "my", "again", "more", "one", "1", "2",
}

STOPWORDS = ACTION_WORDS | {
    "with", "without", "under", "below", "budget", "rupees", "rs", "inr", "only",
    "just", "cheap", "best", "good", "nice", "tasty", "delicious", "which", "what",
    "from", "at", "by", "about", "around", "within", "min", "mins", "minute", "minutes",
    "sorry", "else", "different", "other", "others", "instead", "change", "changed",
    "mind", "decide", "decided", "maybe", "actually", "wait", "first", "second", "last",
    "previous", "sure", "really", "oh", "well", "hmm", "um", "uh", "alright",
    "leave", "forget", "nevermind", "stop", "i", "you", "we", "they", "he", "she",
    "swap", "replace", "switch", "keep", "use",
    "provide", "offer", "serve", "suggest", "recommend", "option", "options",
    "prefer", "preference", "based", "diet",
    # Conversational / greeting words: never a dish or restaurant name.
    "hi", "hello", "hey", "howdy", "how", "are", "morning", "afternoon", "evening",
    "night", "day", "bye", "goodbye", "greetings", "greeting", "who", "going", "bored",
    "right", "great", "fine", "am", "im", "m", "up", "whats", "what's", "r", "u",
    "have", "nice", "lovely", "awesome", "cool", "thanks", "thank",
}

# Extra food words that are not in the dish seed but are common in chat.
EXTRA_VOCAB = {
    "dessert", "desserts", "sweet", "sweets", "mithai", "pudding", "cake", "icecream",
    "healthy", "light", "snack", "snacks", "drink", "drinks", "beverage", "juice",
    "coffee", "tea", "breakfast", "lunch", "dinner", "vegetarian", "nonveg", "veggie",
    "spicy", "mild", "chinese", "indian", "north", "south", "street", "seafood",
    "jain", "eggetarian", "egg", "eggs", "chilly", "chili", "parota", "parotta",
    "gulab", "jamun", "sandwich", "burger", "pizza", "pasta", "noodle", "noodles",
    "momo", "momos", "roll", "wrap", "soup", "cake", "pancake", "pancakes", "sushi",
    "taco", "tacos", "fries", "milkshake", "lassi", "tasty", "yummy", "spices",
}

# Words that name a listing or a browse choice, not a dish. A misspelling of
# these words ("restauraunts", "resturants", "menues") is fixed to the plain
# word, so "show all available restauraunts" is a listing request and never a
# dish called "restauraunts".
INTENT_WORDS = {
    "restaurant", "restaurants", "menu", "menus", "cuisine", "cuisines",
    "option", "options", "choice", "choices", "outlet", "outlets",
    "eatery", "eateries", "joint", "joints", "cafe", "cafes", "shop", "shops",
    "place", "places", "vendor", "vendors",
}

# Words that must never be "corrected" into a food word.
COMMON_WORDS = {
    "the", "this", "that", "these", "those", "with", "without", "from", "under", "below",
    "over", "above", "about", "around", "within", "between", "after", "before", "please",
    "pls", "plz", "thanks", "thank", "hello", "hey", "what", "which", "where", "when",
    "menu", "menus", "restaurant", "restaurants", "cuisine", "cuisines", "available",
    "want", "need", "like", "love", "have", "give", "make", "take", "find", "show",
    "some", "something", "anything", "nothing", "order", "orders", "cancel", "remove",
    "delete", "clear", "empty", "cart", "basket", "place", "confirm", "checkout",
    "track", "status", "history", "account", "total", "price", "budget", "cheap",
    "spicy", "mild", "less", "more", "only", "just", "also", "then", "than", "very",
    "really", "actually", "today", "tonight", "now", "fast", "quick", "soon", "time",
    "minutes", "minute", "mins", "delivery", "deliver", "address", "city", "open",
    "closed", "safe", "allergy", "allergic", "diet", "veg", "nonveg", "vegetarian",
    "jain", "light", "healthy", "sweet", "sweets", "dessert", "desserts", "another",
    "same", "usual", "last", "previous", "instead", "change", "swap", "replace",
    "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "mind", "sorry", "else", "different", "other", "others", "instead", "changed",
    "decide", "decided", "leave", "forget", "nevermind", "actually", "maybe", "wait",
    "hi", "hello", "hey", "howdy", "how", "morning", "afternoon", "evening", "night",
    "day", "bye", "goodbye", "who", "going", "bored", "right", "great", "fine",
    "have", "nice", "lovely", "awesome", "cool", "thanks", "thank", "up",
}

# Synonym groups: words in one group mean the same thing for search.
SYNONYM_GROUPS: dict[str, set[str]] = {
    "dessert": {"dessert", "desserts", "sweet", "sweets", "mithai", "pudding", "cake", "cakes", "icecream"},
    "light": {"light", "healthy", "salad", "diet"},
    "drink": {"drink", "drinks", "beverage", "juice", "shake", "coffee", "tea"},
    "bread": {"bread", "roti", "naan", "paratha", "paratha", "pav", "bun"},
    "rice": {"rice", "chawal", "pulao"},
    "curry": {"curry", "gravy", "masala"},
    "spicy": {"spicy", "hot", "chatpata", "fiery"},
    "veg": {"veg", "vegetarian", "veggie"},
    "chicken": {"chicken", "murgh", "murg"},
    "mutton": {"mutton", "lamb", "goat"},
    "prawn": {"prawn", "prawns", "shrimp", "shrimps"},
    "fish": {"fish", "machli"},
    "egg": {"egg", "eggs", "omelette", "omelet"},
    "cheese": {"cheese", "paneer"},
    "chilli": {"chilli", "chili", "chillies", "chilies"},
    "biryani": {"biryani", "biriyani", "briyani"},
    "chaat": {"chaat", "chat"},
}

_SYN_CANON: dict[str, str] = {}
for _canon, _words in SYNONYM_GROUPS.items():
    for _w in _words:
        _SYN_CANON[_w] = _canon


def _load_vocab() -> set[str]:
    vocab = set(EXTRA_VOCAB)
    try:
        dishes = json.loads((SEED_DIR / "dishes.json").read_text(encoding="utf-8"))
        restaurants = json.loads((SEED_DIR / "restaurants.json").read_text(encoding="utf-8"))
    except Exception:  # pragma: no cover - seed is always present
        dishes, restaurants = [], []
    for d in dishes:
        for w in re.findall(r"[a-z]+", d.get("name", "").lower()):
            if len(w) >= 3:
                vocab.add(w)
    for r in restaurants:
        for w in re.findall(r"[a-z]+", f"{r.get('cuisine', '')} {r.get('name', '')}".lower()):
            if len(w) >= 3:
                vocab.add(w)
    return vocab


VOCAB = _load_vocab()


def edit_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    if abs(len(a) - len(b)) > 2:
        return 3
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _too_far(word: str, target: str) -> bool:
    dist = edit_distance(word, target)
    if len(target) <= 6:
        return dist > 1
    return dist > 2


def correct_word(word: str) -> str:
    """Fix a small typo in one food or listing word. Unrelated words stay the same."""
    w = word.lower()
    if len(w) < 4 or w in VOCAB or w in COMMON_WORDS:
        return word
    # A listing word such as "restauraunts" or "menue" comes back as the plain
    # word before any food word is tried.
    if len(w) >= 5:
        intent_best: tuple[int, float, str] | None = None
        for v in INTENT_WORDS:
            if abs(len(v) - len(w)) > 2:
                continue
            dist = edit_distance(w, v)
            if dist > 2:
                continue
            ratio = SequenceMatcher(None, w, v).ratio()
            if ratio < 0.8 or w[0] != v[0]:
                continue
            cand = (dist, -ratio, v)
            if intent_best is None or cand < intent_best:
                intent_best = cand
        if intent_best:
            return intent_best[2]
    best: tuple[int, float, str] | None = None
    for v in VOCAB:
        if abs(len(v) - len(w)) > 2:
            continue
        dist = edit_distance(w, v)
        if dist == 0:
            return v
        if len(v) <= 6 and dist > 1:
            continue
        if len(v) > 6 and dist > 2:
            continue
        ratio = SequenceMatcher(None, w, v).ratio()
        if ratio < 0.75:
            continue
        # Keep the first letter unless the word is long (for example "panner").
        if w[0] != v[0] and len(w) < 6:
            continue
        cand = (dist, -ratio, v)
        if best is None or cand < best:
            best = cand
    return best[2] if best else word


def correct_typos(text: str) -> str:
    """Fix food-word typos in a sentence, keeping numbers and symbols."""
    if not text:
        return text
    out = []
    for tok in re.findall(r"[a-z]+|\d+|[^a-z\d]+", text.lower()):
        if tok.isalpha():
            out.append(correct_word(tok))
        else:
            out.append(tok)
    return "".join(out)


def canonical_token(tok: str) -> str:
    t = correct_word(tok.lower())
    if len(t) > 4 and t.endswith("s") and not t.endswith("ss"):
        t_sing = t[:-1]
        t = _SYN_CANON.get(t, _SYN_CANON.get(t_sing, t))
    else:
        t = _SYN_CANON.get(t, t)
    return t


def tokens(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w]


def _token_equiv(q: str, d: str) -> bool:
    qc, dc = canonical_token(q), canonical_token(d)
    if qc == dc:
        return True
    if len(qc) >= 4 and (dc.startswith(qc) or qc.startswith(dc)):
        return True
    if len(qc) >= 4 and len(dc) >= 4:
        dist = edit_distance(qc, dc)
        if dist <= (1 if min(len(qc), len(dc)) <= 6 else 2):
            if SequenceMatcher(None, qc, dc).ratio() >= 0.78:
                return True
        if SequenceMatcher(None, qc, dc).ratio() >= 0.88:
            return True
    return False


DESSERT_RE = re.compile(
    r"gulab jamun|rasmalai|chocolate brownie|fruit custard|peanut chikki|brownie|custard|jamun|chikki",
    re.I,
)
LIGHT_RE = re.compile(r"salad|khichdi|idli|upma|thali|sprouts|quinoa", re.I)


def query_category(query: str) -> str | None:
    """Read a food category from a word or phrase: 'sweet', 'desert' -> 'dessert'."""
    q = (query or "").strip().lower()
    if not q:
        return None
    toks = tokens(q)
    if not toks:
        return None
    if any(canonical_token(t) == "dessert" or t in ("dessert", "sweet", "sweets", "mithai") for t in toks):
        return "dessert"
    if any(t in ("light", "healthy") for t in toks):
        return "light"
    return None


def dish_category(name: str) -> str | None:
    if DESSERT_RE.search(name or ""):
        return "dessert"
    if LIGHT_RE.search(name or ""):
        return "light"
    return None


def semantic_match(dish_name: str, query: str) -> bool:
    """True when dish_name means the same as query (words, typos, synonyms)."""
    q = (query or "").strip().lower()
    if not q:
        return False
    name = dish_name.lower()
    if q in name:
        return True
    cat = query_category(q)
    if cat and dish_category(name) == cat:
        return True
    q_toks = [t for t in tokens(correct_typos(q)) if t not in STOPWORDS] or tokens(correct_typos(q))
    d_toks = tokens(name)
    if not q_toks or not d_toks:
        return False
    return all(any(_token_equiv(qt, dt) for dt in d_toks) for qt in q_toks)


def semantic_text_match(haystack: str, query: str) -> bool:
    """Fuzzy word match for restaurants: name, cuisine or description."""
    q = (query or "").strip().lower()
    if not q:
        return True
    hay = (haystack or "").lower()
    if q in hay:
        return True
    cat = query_category(q)
    if cat and cat in hay:
        return True
    q_toks = tokens(correct_typos(q))
    hay_toks = tokens(correct_typos(hay))
    if not q_toks or not hay_toks:
        return False
    return all(any(_token_equiv(qt, ht) for ht in hay_toks) for qt in q_toks)


def is_action_phrase(query: str | None) -> bool:
    """True when a query is only action/glue words, not a food or restaurant name."""
    if not query or not str(query).strip():
        return False
    toks = tokens(correct_typos(str(query)))
    if not toks:
        return True
    return all(t in ACTION_WORDS for t in toks)


def names_food(text: str | None) -> bool:
    """True when the text holds a real food, cuisine or restaurant word.

    A sentence like "how are you" or "thanks" has no such word, so it is not a
    food request and must not start a catalogue search. One unknown word is not
    enough here; a missing dish still names a known food word in most cases.
    """
    if not text or not str(text).strip():
        return False
    toks = [
        t
        for t in tokens(correct_typos(str(text)))
        if t not in STOPWORDS and t not in ACTION_WORDS and not t.isdigit()
    ]
    return any(t in VOCAB or (len(t) > 4 and t.endswith("s") and t[:-1] in VOCAB) for t in toks)


def is_food_query(query: str | None) -> bool:
    """True when a search query looks like a food, cuisine or restaurant name.

    A whole conversational sentence (for example a reply about changing one's
    mind) has several meaningful words and none of them is a known food or
    restaurant word. Such text must not be searched as a dish name. A single
    unknown word is still allowed so a real but missing dish can be refused.
    """
    if not query or not str(query).strip():
        return False
    toks = [
        t
        for t in tokens(correct_typos(str(query)))
        if t not in STOPWORDS and t not in ACTION_WORDS and not t.isdigit()
    ]
    if not toks:
        return False
    for t in toks:
        if t in VOCAB or (len(t) > 4 and t.endswith("s") and t[:-1] in VOCAB):
            return True
    return len(toks) == 1
