"""Deterministic Genie planner.

It is the default agent engine when no LLM key is configured, and the fallback
when an LLM call fails. Every commerce action still goes through the same MCP
tools over Streamable HTTP.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

from ..commerce import CITY_ALIASES, normalize_allergen
from ..config import CITY_CENTERS, DELIVERY_FEE
from ..semantics import (
    STOPWORDS,
    correct_typos,
    is_food_query,
    names_food,
    query_category,
    semantic_match,
    semantic_text_match,
)
from ..weather import context_for_profile
from .mcp_client import McpToolClient, ToolCallResult, clean_error as clean_tool_error

Emit = Callable[[str, dict], None]


_ERROR_CODES = re.compile(r"^(?:[A-Z][A-Z0-9_]+:\s*)+")
_ID_SUFFIX = re.compile(r"\s*\([A-Z]{1,2}\d{1,5}\)")


def friendly_error(err: str | None) -> str:
    """Turn a tool error into one short sentence for the user.

    Tool names, MCP wording, error codes and ids are removed, because the user
    should only see what went wrong in plain words.
    """
    text = clean_tool_error(err or "")
    text = _ERROR_CODES.sub("", text)
    text = _ID_SUFFIX.sub("", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text or "Something went wrong. Please try again."

WORD_NUMS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}

_ALLERGEN_WORDS = {
    "peanut", "peanuts", "nut", "nuts", "tree_nut", "dairy", "milk", "gluten",
    "wheat", "soy", "soya", "egg", "eggs", "shellfish", "shrimp", "shrimps",
}


def _load_dish_phrases() -> list[str]:
    """Build dish phrases from seed data, not a hand-written list."""
    try:
        import json
        from ..config import SEED_DIR

        dishes = json.loads((SEED_DIR / "dishes.json").read_text(encoding="utf-8"))
    except Exception:  # pragma: no cover - seed is always present
        dishes = []
    phrases: set[str] = set()
    for dish in dishes:
        name = re.sub(r"\s*\([^)]*\)", "", str(dish.get("name") or "")).strip().lower()
        if not name:
            continue
        words = name.split()
        for i in range(len(words)):
            for j in range(i + 1, min(i + 4, len(words) + 1)):
                phrase = " ".join(words[i:j])
                if len(phrase) >= 4 and phrase not in _ALLERGEN_WORDS:
                    phrases.add(phrase)
        for word in words:
            # Allergen words must not become dish queries: "no peanuts" would
            # otherwise be read as a request for a peanut dish.
            if len(word) >= 4 and word not in _ALLERGEN_WORDS:
                phrases.add(word)
    return sorted(phrases, key=lambda p: (-len(p), p))


DISH_PHRASES = _load_dish_phrases()

ALLERGEN_WORDS = [
    (re.compile(r"\bpeanuts?\b"), "peanut"),
    (re.compile(r"\btree[\s_-]?nuts?\b"), "tree_nut"),
    (re.compile(r"\bnuts?\b"), "tree_nut"),
    (re.compile(r"\bdairy\b"), "dairy"),
    (re.compile(r"\bmilk\b"), "dairy"),
    (re.compile(r"\bgluten\b"), "gluten"),
    (re.compile(r"\bwheat\b"), "gluten"),
    (re.compile(r"\bsoy(?:a)?\b"), "soy"),
    (re.compile(r"\beggs?\b"), "egg"),
    (re.compile(r"\bshellfish\b"), "shellfish"),
    (re.compile(r"\bshrimps?\b"), "shellfish"),
]

LIGHT_RE = re.compile(r"salad|khichdi|idli|upma|thali|sprouts|quinoa", re.I)
DESSERT_RE = re.compile(r"gulab jamun|rasmalai|chocolate brownie|fruit custard|peanut chikki", re.I)
DESSERT_NAMES_PLAIN = re.compile(r"^(gulab jamun|rasmalai|chocolate brownie|fruit custard|peanut chikki)", re.I)

DIET_RANK = {"nonveg": 0, "eggetarian": 1, "veg": 2, "jain": 3}


@dataclass
class ParsedRequest:
    text: str
    lower: str
    cuisine: str | None = None
    category: str | None = None
    dish_query: str | None = None
    generic_dish: bool = False
    spice_min: int | None = None
    spice_max: int | None = None
    max_total: int | None = None
    max_eta: int | None = None
    qty: int | None = None
    restaurant_query: str | None = None
    same_restaurant: bool = False
    recommend: bool = False
    diet_hint: str | None = None
    text_allergens: list[str] = field(default_factory=list)
    affirmative: bool = False
    negative: bool = False
    set_qty: int | None = None
    swap: dict[str, str] | None = None
    remove_cart: bool = False
    remove_dish: str | None = None
    add_cart: bool = False


GENERIC_DISH_FILLER = {
    "order", "orders", "ordering", "please", "pls", "plz", "can", "could", "would", "will",
    "u", "you", "i", "im", "am", "is", "are", "me", "my", "a", "an", "the", "some", "any",
    "something", "anything", "nice", "good", "great", "tasty", "delicious", "best", "recommend",
    "whatever", "food", "foods", "meal", "meals", "snack", "snacks", "lunch", "dinner", "breakfast",
    "eat", "hungry", "craving", "crave", "want", "need", "get", "give", "bring", "have", "like",
    "now", "today", "tonight", "quick", "fast", "soon", "cheap", "affordable", "veg", "vegetarian",
    "nonveg", "non", "jain", "eggetarian", "spicy", "mild", "hot", "less", "not", "too", "light", "healthy",
    "of", "and", "or", "that", "this", "which", "what", "for", "from", "at", "in", "on", "to",
    "by", "under", "below", "budget", "price", "rupees", "rs", "inr", "only", "just", "also",
    "dessert", "desserts", "sweet", "sweets", "chinese", "indian", "south", "north", "street", "seafood",
    "cuisine", "dish", "dishes", "item", "items", "option", "options", "arrives", "arrive", "deliver",
    "delivered", "delivery", "minutes", "minute", "mins", "min", "eta", "time", "around", "about",
    "within", "sir", "hey", "hi", "hello", "thanks", "thank", "ok", "okay", "yes", "no", "do",
    "does", "make", "find", "show", "suggest", "free",
    "menu", "menus", "cuisine", "cuisines", "restaurant", "restaurants", "available",
    "add", "put", "insert", "include", "bring", "give", "plus", "cart", "basket", "it",
    "into", "with", "more", "another", "sweet", "something sweet",
    "everything", "all", "look", "looks", "seems", "seem", "appears", "fine", "perfect",
    "clear", "great", "lovely", "awesome", "cool", "please proceed",
    "provide", "offer", "serves", "serve", "recommend", "suggest", "prefer", "preference",
    "based", "diet", "options?",
    "hi", "hello", "hey", "howdy", "how", "are", "you", "morning", "afternoon", "evening",
    "night", "day", "bye", "goodbye", "who", "going", "bored", "right", "great", "fine",
    "have", "nice", "lovely", "awesome", "cool", "thanks", "thank", "up", "am", "im",
}

ALLERGEN_ALONE = {"peanut", "peanuts", "nut", "nuts", "dairy", "milk", "gluten", "wheat", "soy", "soya", "egg", "eggs", "shellfish"}


def _generic_dish_phrase(rest: str) -> str | None:
    """Pull a free-form dish name (for example 'peanut butter sandwich') out of a message."""
    cleaned = re.sub(r"(?:no|without|free of|free from|allergic to|allergy to|avoid)[^,.;!?]*", " ", rest)
    cleaned = re.sub(
        r"\b(?:peanuts?|nuts?|tree[\s_-]?nuts?|dairy|milk|gluten|wheat|soy|soya|eggs?|shellfish)\s*[- ]?free\b",
        " ",
        cleaned,
        flags=re.I,
    )
    tokens = [w for w in re.findall(r"[a-z]+", cleaned) if w not in GENERIC_DISH_FILLER and w not in STOPWORDS]
    while tokens and tokens[-1] in ("with", "without"):
        tokens.pop()
    while tokens and tokens[0] in ("with", "without"):
        tokens.pop(0)
    if not tokens or len(tokens) > 5:
        return None
    if len(tokens) == 1 and tokens[0] in ALLERGEN_ALONE:
        return None
    return " ".join(tokens)


def _parse_number_word(tok: str | None) -> int | None:
    if tok is None:
        return None
    t = tok.lower()
    if t in WORD_NUMS:
        return WORD_NUMS[t]
    try:
        n = int(t)
    except ValueError:
        return None
    return n if n > 0 else None


AFFIRMATIVE_RE = re.compile(
    r"^(?:(?:everything|all|it|that|this)\s+)?(?:looks?|sounds?|is|seems?)\s+(?:good|great|fine|clear|ok(?:ay)?|perfect|right)\b"
    r"|^(yes|yeah|yep|yup|ok(?:ay)?|sure|confirm(?: it| order)?|place(?: it| the order)?|order(?: it)?|go ahead|do it|please do|haan|ha|thik hai|theek hai|sounds good|looks good|proceed|fine|perfect|great)\b"
)
BUT_RE = re.compile(r"^(?:yes|ok|okay|sure)?,?\s*(?:but|actually|wait)\b")
_AFFIRM_FILLER = {
    "please", "now", "it", "the", "order", "thanks", "thank", "you", "go", "ahead",
    "to", "confirm", "place", "ok", "okay", "yes", "do", "that", "this", "sounds", "good", "looks", "sure",
}


def is_affirmative(lower: str) -> bool:
    """True only for a real yes reply. 'order 10 biryanis' is a request, not a yes."""
    if BUT_RE.search(lower) or not AFFIRMATIVE_RE.search(lower):
        return False
    rest = AFFIRMATIVE_RE.sub("", lower, count=1)
    words = re.findall(r"[a-z]+", rest)
    return all(w in _AFFIRM_FILLER for w in words)
NEGATIVE_RE = re.compile(r"^(no|nope|nah|cancel|stop|don'?t|dont|not now|wait)\b")
SET_QTY_RE = re.compile(
    r"^(?:make (?:it|that|them)|set (?:it|the quantity|quantity) to|change (?:it|quantity) to)\s+(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)\b"
)
SWAP_RE = re.compile(r"^(?:swap|replace|change)\s+(?:the\s+|out\s+)?(.+?)\s+(?:for|with)\s+(.+?)[.?!]?$")
REMOVE_CART_RE = re.compile(
    r"\b(?:remove|clear|empty|delete)\s+(?:the\s+|my\s+|this\s+)?(?:whole\s+|entire\s+)?(?:cart|everything|all(?:\s+items)?|items?)\b"
    r"|\b(?:remove|delete|drop|take)\s+(?:this|it|that)(?:\s+from\s+(?:the\s+|my\s+)?cart)?\b"
    r"|\b(?:remove|delete)\s+(?:the\s+)?(?:item|dish)\s+from\s+(?:the\s+|my\s+)?cart\b"
)
REMOVE_DISH_RE = re.compile(
    r"^(?:please\s+)?(?:no,?\s*)?(?:remove|delete|drop|take out)\s+(?:the\s+)?(.+?)(?:\s+from\s+(?:the\s+|my\s+)?cart)?[.?!]?$"
)
# "add to cart", "add it to the cart", "put this in my cart": the item is already chosen.
ADD_CART_RE = re.compile(
    r"^(?:please\s+)?(?:add|put|place)\s+(?:(?:it|this|that|them)\s+)?(?:to|in|into)\s+(?:the\s+|my\s+)?(?:cart|basket)\b"
    r"|^(?:please\s+)?add\s+(?:to\s+)?(?:the\s+|my\s+)?(?:cart|basket)\b"
    r"|^(?:please\s+)?(?:add|put)\s+(?:it|this|that|them|the\s+item|the\s+dish)\b"
    r"|^(?:please\s+)?(?:add|put)(?:\s+(?:it|please|now|to\s+cart|to\s+the\s+cart|to\s+my\s+cart))*[\s.?!]*$"
)
# "add to dessert", "add a sweet", "add paneer tikka to cart": a food request, not the cart action.
ADD_FOOD_RE = re.compile(
    r"^(?:please\s+)?(?:add|put|get|give|include|bring|order)\s+(?:me\s+)?(?:to\s+)?(.+?)(?:\s+(?:to|in|into)\s+(?:the\s+|my\s+)?(?:cart|basket))?[.?!]?$"
)


def parse_request(text: str) -> ParsedRequest:
    lower = text.lower().strip()
    # Typo-tolerant copy used for meaning checks: "desert" -> "dessert", "paner" -> "paneer".
    norm = correct_typos(lower)
    out = ParsedRequest(text=text, lower=lower)

    out.affirmative = is_affirmative(norm)
    out.negative = bool(NEGATIVE_RE.search(norm))

    m = SET_QTY_RE.search(lower)
    if m:
        out.set_qty = _parse_number_word(m.group(1))
        return out

    m = SWAP_RE.search(lower)
    if m:
        out.swap = {"from": m.group(1).strip(), "to": m.group(2).strip()}
        return out

    if REMOVE_CART_RE.search(lower):
        out.remove_cart = True
        return out
    m = REMOVE_DISH_RE.search(lower)
    if m:
        cand = m.group(1).strip()
        if cand and cand not in ("it", "this", "that", "from cart"):
            out.remove_dish = cand
            return out

    if ADD_CART_RE.match(norm):
        out.add_cart = True
        return out

    # "add to dessert" / "add a sweet" / "add paneer tikka": the food words decide
    # the request. Only pure action phrases (handled above) mean the cart action.
    m = ADD_FOOD_RE.match(norm)
    if m:
        rest = m.group(1).strip()
        toks = [w for w in re.findall(r"[a-z0-9]+", rest) if w not in GENERIC_DISH_FILLER]
        is_food_request = bool(re.search(r"\b(desserts?|sweets?|sweet|something sweet|light|healthy)\b", rest))
        # "give me some options" is a browse request, not the cart action.
        is_option_request = bool(LIST_WORDS_RE.search(lower))
        if not toks and not is_food_request and not is_option_request:
            out.add_cart = True
            return out

    out.negative = out.negative and not out.affirmative

    # Allergens mentioned in the text.
    clauses = re.findall(r"(?:no|without|free of|free from|allergic to|allergy to|avoid)[^,.;!?]*", lower)
    for clause in clauses:
        for rx, name in ALLERGEN_WORDS:
            if rx.search(clause):
                out.text_allergens.append(name)
    for rx, name in ALLERGEN_WORDS:
        if re.search(rx.pattern + r"\s*[- ]?free", lower, re.I):
            out.text_allergens.append(name)
    out.text_allergens = list(dict.fromkeys(normalize_allergen(a) for a in out.text_allergens))

    # Diet hints in the text (profile still applies; the stricter diet wins).
    if re.search(r"\bnon[\s-]?veg(?:etarian|gie)?\b", lower):
        # "non veg options", "something non-veg": ask for non-veg food.
        out.diet_hint = "nonveg"
    elif re.search(r"\bjain\b", lower):
        out.diet_hint = "jain"
    elif re.search(r"(?<!non )(?<!non-)\b(?:veg|vegetarian)\b", lower):
        # "veg option", "something veg", "veg only" ask for veg food. "non veg"
        # is not a veg request.
        out.diet_hint = "veg"

    rest = lower

    m = re.search(r"(?:in|within|by|under|arrives? in|deliver(?:ed)? in|eta)\s+(\d{1,3})\s*(?:min|mins|minutes|minute)\b", rest)
    if m:
        out.max_eta = int(m.group(1))
        rest = rest.replace(m.group(0), " ", 1)

    m = re.search(r"(?:under|below|less than|max(?:imum)?|upto|up to|budget(?: is| of|:)?|within)\s*(?:rs\.?|₹|inr)?\s*(\d{2,5})\b", rest)
    if m:
        out.max_total = int(m.group(1))
        rest = rest.replace(m.group(0), " ", 1)

    m = re.search(r"\bfor\s+(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)\b", rest)
    if m:
        out.qty = _parse_number_word(m.group(1))
        rest = rest.replace(m.group(0), " ", 1)
    else:
        m = re.search(r"\b(\d{1,2})\s*(?:x\s+)?(?=[a-z])", rest)
        if m:
            out.qty = int(m.group(1))
            rest = rest.replace(m.group(0), " ", 1)

    m = re.search(r"\b(?:from|at)\s+([a-z0-9][a-z0-9'&.\- ]{1,38})", rest, re.I)
    if m:
        q = re.sub(r"\b(whatever|anything|please|for|under|with|that|which|and)\b.*$", "", m.group(1), flags=re.I).strip()
        q = re.sub(r"[.\-]+$", "", q)
        is_city = q.lower() in CITY_ALIASES or q.lower() in {c.lower() for c in CITY_CENTERS}
        if len(q) >= 2 and not is_city:
            out.restaurant_query = q
    # "the same restaurant" points at the cart, not at a restaurant name.
    if re.search(r"\b(?:same|current|that)\s+(?:restaurant|place|shop)\b", lower):
        out.same_restaurant = True
        if out.restaurant_query and re.search(r"\b(?:same|current|that)\s+(?:restaurant|place|shop)\b", out.restaurant_query, re.I):
            out.restaurant_query = None
    if re.search(r"\bwhatever they recommend\b|\bwhatever is good\b|\bchef'?s (?:choice|special)\b|\bsurprise me\b|\brecommend", lower):
        out.recommend = True

    if re.search(r"\b(less spicy|mild|not spicy|not too spicy|low spice|milder)\b", lower):
        out.spice_max = 2
    elif re.search(r"\b(spicy|something hot|extra spicy)\b", lower):
        out.spice_min = 3

    cuisine_map = [
        (r"\bsouth indian\b", "South Indian"),
        (r"\bnorth indian\b", "North Indian"),
        (r"\bstreet food\b", "Street Food"),
        (r"\bchinese\b", "Chinese"),
        (r"\bseafood\b", "Seafood"),
    ]
    for pattern, cuisine in cuisine_map:
        if re.search(pattern, lower):
            out.cuisine = cuisine
            break

    if re.search(r"\b(desserts?|sweets?|sweet|something sweet)\b", norm):
        out.category = "dessert"
    elif re.search(r"\b(light|healthy|lunch)\b", norm):
        out.category = "light"

    words = re.sub(r"[^a-z0-9\s]", " ", correct_typos(rest))
    words = re.sub(r"\s+", " ", words).strip()
    padded = f" {words} "
    for phrase in DISH_PHRASES:
        rx = re.compile(" " + phrase.replace(" ", r"\s+") + r"s? ")
        if rx.search(padded):
            if phrase == "biryani" and out.cuisine == "Biryani":
                break
            out.dish_query = phrase
            if phrase == "biryani":
                out.category = "biryani"
            break
    if out.cuisine == "Desserts":
        out.category = "dessert"
    if out.cuisine == "Healthy" and not out.category:
        out.category = "light"
    if not out.dish_query and not out.restaurant_query and out.cuisine is None and out.category is None:
        phrase = _generic_dish_phrase(correct_typos(rest))
        # Only a real food name becomes a dish query. A conversational reply
        # ("sorry, I changed my mind") is not searched as if it were a dish.
        if phrase and is_food_query(phrase):
            out.dish_query = phrase
            out.generic_dish = True

    return out


LIST_WORDS_RE = re.compile(
    r"\b(?:options?|choices?|suggestions?|alternatives?|available|menu)\b"
    r"|\bwhat do you have\b|\bwhat(?:'s| is| are)? (?:there|available)\b",
    re.I,
)
LIST_VERB_RE = re.compile(r"^\s*(?:please\s+)?(?:show|list|display|provide|give|offer|send|tell)\b", re.I)
# "order 10 paneer biryanis", "get me a jain lunch", "add a dessert": the user
# gives an order, so the planner picks and previews as before.
ORDER_NOW_RE = re.compile(
    r"^\s*(?:please\s+|can you\s+|could you\s+|will you\s+)?"
    r"(?:order|add|place|buy|get|bring|fetch|give me|get me|i want|i need|i['\u2019]d like|i would like"
    r"|i['\u2019]d get|i['\u2019]d have|i['\u2019]ll get|i['\u2019]ll have|i will get|i will have)\b",
    re.I,
)
ORDINAL_PICKS = {
    "first": 1,
    "second": 2,
    "third": 3,
    "fourth": 4,
    "fifth": 5,
    "sixth": 6,
    "seventh": 7,
    "eighth": 8,
    "ninth": 9,
    "tenth": 10,
}


def is_list_request(parsed: ParsedRequest) -> bool:
    """True when the user asks to see the choices, not to add one dish.

    "chicken biryani", "veg options", "chinese food" and "give me some healthy
    snacks" must list the available items and wait for a pick. Nothing goes
    into the cart on these turns. An explicit "order ..." / "add ...", a pick
    from an earlier list and yes/no answers are not list requests.
    """
    if (
        parsed.affirmative
        or parsed.negative
        or parsed.add_cart
        or parsed.remove_cart
        or parsed.remove_dish
        or parsed.swap
        or parsed.set_qty is not None
    ):
        return False
    if LIST_WORDS_RE.search(parsed.lower):
        return True
    if ORDER_NOW_RE.search(parsed.lower):
        return False
        # "chicken biryani", "chinese food", "healthy snacks": a food request with
    # no order word. Show the matches first and let the user choose.
    return bool(parsed.dish_query or parsed.category or parsed.cuisine or parsed.diet_hint)


# A word that names a place to order from, not a dish. Spelling mistakes are
# fixed by correct_typos, so "restauraunts" and "resturants" count too.
RESTAURANT_NOUN_RE = re.compile(
    r"\b(?:restaurants?|outlets?|eater(?:y|ies)|joints?|cafes?|shops?|places?|vendors?)\b", re.I
)
RESTAURANT_ASK_RE = re.compile(
    r"^\s*(?:please\s+)?(?:show|list|display|find|give|tell|provide|send|what|which|where|any|all|"
    r"do you have|can you|could you|are there|is there)\b"
    r"|\boptions?\b|\bchoices?\b|\bavailable\b|\bnear me\b|\bopen now\b|\bdeliver(?:s|ing)? (?:to )?here\b",
    re.I,
)


def wants_restaurant_list(text: str) -> bool:
    """True when the user asks which restaurants they can order from.

    Any wording works: "show all available restaurants", "what restaurant
    options are there", "find every place open now". A named restaurant or a
    dish is not a listing request.
    """
    low = correct_typos((text or "").lower())
    if not low:
        return False
    return bool(RESTAURANT_NOUN_RE.search(low) and RESTAURANT_ASK_RE.search(low))


def pick_listed_option(message: str, options: list[dict]) -> dict | None:
    """Match a reply to one option from the last shown list.

    Accepts "2", "option 2", "the second one" or the dish name. Returns None
    when nothing matches or the reply is ambiguous, so the bot asks again
    instead of choosing a dish for the user.
    """
    if not options:
        return None
    lower = message.lower().strip()
    index: int | None = None
    m = re.fullmatch(r"\s*(?:option|no\.?|number|#)?\s*(\d{1,2})\s*\.?\s*", lower)
    if m:
        index = int(m.group(1))
    else:
        m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)\b", lower)
        if m:
            index = int(m.group(1))
        else:
            m = re.search(r"\b(" + "|".join(ORDINAL_PICKS) + r")\b", lower)
            if m:
                index = ORDINAL_PICKS[m.group(1)]
    if index is not None:
        if 1 <= index <= len(options):
            return options[index - 1]
        return None
    words = {w for w in re.findall(r"[a-z]{3,}", lower) if w not in GENERIC_DISH_FILLER}
    if not words:
        return None
    scored: list[tuple[float, dict]] = []
    for o in options:
        name_words = set(re.findall(r"[a-z]{3,}", o["name"].lower()))
        if not name_words:
            continue
        scored.append((len(words & name_words) / len(words), o))
    if not scored:
        return None
    scored.sort(key=lambda pair: -pair[0])
    best_score, best = scored[0]
    if best_score < 0.6:
        return None
    if len(scored) > 1 and scored[1][0] == best_score:
        return None
    return best


def dish_matches(dish_name: str, phrase: str) -> bool:
    n = dish_name.lower()
    if phrase == "chicken biryani":
        return "chicken" in n and "biryani" in n
    if phrase == "veg biryani":
        return "biryani" in n and "veg" in n
    if phrase == "biryani":
        return "biryani" in n
    if phrase == "dessert":
        return bool(DESSERT_NAMES_PLAIN.search(n))
    if query_category(phrase) == "dessert" and (DESSERT_NAMES_PLAIN.search(n) or DESSERT_RE.search(n)):
        return True
    # Meaning-based match: small typos and synonyms count.
    return semantic_match(dish_name, phrase)


def _stricter_diet(a: str, b: str | None) -> str:
    if not b:
        return a
    return b if DIET_RANK.get(b, 0) > DIET_RANK.get(a, 0) else a


def is_safe(dish: dict, diet: str, allergens: list[str]) -> bool:
    dish_allergens = [normalize_allergen(a) for a in (dish.get("allergens") or [])]
    if any(a in dish_allergens for a in allergens):
        return False
    if diet == "veg":
        return dish["veg_type"] == "veg"
    if diet == "jain":
        return dish["veg_type"] == "veg" and dish["jain_friendly"] is True
    if diet == "eggetarian":
        return dish["veg_type"] in ("veg", "egg")
    return True


def unsafe_reason(dish: dict, diet: str, allergens: list[str]) -> str:
    dish_allergens = [normalize_allergen(a) for a in (dish.get("allergens") or [])]
    hit = next((a for a in allergens if a in dish_allergens), None)
    if hit:
        return f"it contains {hit}, which is one of your allergens"
    if diet == "veg":
        return "it is not vegetarian"
    if diet == "jain":
        return "it is not Jain-friendly"
    if diet == "eggetarian":
        return "it is not vegetarian or eggetarian"
    return "it does not fit your diet"


def format_preview(p: dict, username: str | None = None) -> str:
    lines = [f"Here is your order preview{', ' + username if username else ''}:"]
    for it in p.get("items") or []:
        lines.append(f"• {it['name']} x{it['quantity']} — ₹{it['line_total']}")
    if p.get("restaurant"):
        r = p["restaurant"]
        city = r.get("city") or ""
        lines.append(f"From {r['name']} ({city + ', ' if city else ''}ETA about {p.get('eta_minutes')} min)")
    lines.append(f"Subtotal ₹{p['subtotal']} + delivery ₹{p['delivery_fee']} = Total ₹{p['total']}")
    if p.get("eta_minutes"):
        lines.append(f"Estimated delivery: about {p['eta_minutes']} minutes to {p.get('address')}.")
    for w in p.get("warnings") or []:
        if w.get("code") == "HIGH_VALUE":
            continue
        lines.append(f"Note: {w['message']}")
    lines.append('Shall I place the order? Reply "yes" to confirm or "no" to change it.')
    return "\n".join(lines)


def format_tracking(o: dict) -> str:
    reached = [s["status"] for s in (o.get("timeline") or []) if s.get("reached")]
    lines = [
        f"Order {o['order_id']} from {o['restaurant']['name']}: {o['status']}.",
        f"Items: {', '.join(i['name'] + ' x' + str(i['quantity']) for i in o.get('items') or [])}. Total ₹{o['total']}.",
        f"Progress: {' → '.join(reached)}"
        + ("" if o["status"] == "DELIVERED" else f". ETA about {o['eta_minutes']} minutes."),
        "You can still cancel it if you need to." if o.get("cancellable") else "",
    ]
    return "\n".join(line for line in lines if line)


def format_order(o: dict) -> str:
    items = ", ".join(f"{i['name']} x{i['quantity']}" for i in (o.get("items") or []))
    return "\n".join(
        [
            f"Order {o['order_id']} is placed! 🎉",
            f"{items} from {o['restaurant']['name']}.",
            f"Total ₹{o['total']}. ETA about {o['eta_minutes']} minutes.",
            f"Status: {o['status']}. I will track it for you; ask \"where is my order\" any time.",
        ]
    )


def _is_greeting(text: str) -> bool:
    """True when the message is small talk or a greeting, not a food request."""
    lower = (text or "").lower().strip()
    if not lower:
        return False
    # A bare number or ordinal ("1", "the second one") is a pick or a short
    # answer, not small talk.
    if re.fullmatch(r"(?:option|no\.?|number|#)?\s*\d{1,2}\s*\.?", lower):
        return False
    if re.fullmatch(r"(?:the\s+)?(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)(?:\s+one)?", lower):
        return False
    if re.search(
        r"\b(hi|hello|hey|howdy|how are you|how r u|good morning|good afternoon|good evening|good night|good day|"
        r"thanks|thank you|thank u|bye|goodbye|see you|have a (?:nice|good|great) day|what can you do|"
        r"who are you|what are you|i am bored|i'm bored|how is it going|whats up|what's up|nice to meet)\b",
        lower,
    ):
        return True
    # No food/order/list/restaurant words at all -> conversational.
    if not names_food(text) and not re.search(
        r"\b(order|menu|restaurant|options?|choices?|dishes?|food|cuisine|cart|track|cancel|show|list|available|"
        r"search|find|get me|i want|i need|suggest|recommend|something|hungry|craving|eat)\b",
        lower,
    ):
        return True
    return False


async def run_planner(
    client: McpToolClient,
    user: dict,
    session: dict,
    message: str,
    emit: Emit,
) -> dict:
    trace: list[dict] = []

    async def call(name: str, args: dict | None = None) -> ToolCallResult:
        args = args or {}
        emit("tool_call", {"name": name, "args": args})
        res = await client.call(name, args)
        entry: dict[str, Any] = {"name": name, "args": args, "ok": res.ok}
        if not res.ok:
            entry["error"] = res.error
        trace.append(entry)
        emit(
            "tool_result",
            {"name": name, "args": args, "ok": res.ok, "error": res.error, "result": res.data if res.ok else None},
        )
        if res.ok and name == "add_to_cart":
            new_cart = (res.data or {}).get("cart")
            if new_cart:
                emit("cart", new_cart)
        if res.ok and name == "cancel_order":
            data = res.data or {}
            if data.get("order"):
                emit("order", data["order"])
            if data.get("cart"):
                emit("cart", data["cart"])
        return res

    def result(reply: str, **extra: Any) -> dict:
        out: dict[str, Any] = {"reply": reply, "tool_calls": trace}
        out.update(extra)
        return out

    async def finish_order_flow(preview_res: ToolCallResult) -> dict:
        if not preview_res.ok:
            session["pending"] = None
            return result(f"I could not preview the order: {friendly_error(preview_res.error)}")
        p = preview_res.data
        session["last_preview"] = p
        emit("preview", p)
        if p.get("requires_extra_confirmation"):
            session["pending"] = {
                "type": "high_value",
                "total": p["total"],
                "summary": format_preview(p, user["name"]),
            }
            items_txt = ", ".join(f"{i['name']} x{i['quantity']} (₹{i['line_total']})" for i in p.get("items") or [])
            reply = "\n".join(
                [
                    f"This order totals ₹{p['total']}, which is above ₹{p.get('high_value_limit') or 2000}.",
                    f"Items: {items_txt} from {p['restaurant']['name']}.",
                    'Do you confirm you want to place this high-value order? Reply "yes" to go ahead or "no" to change it.',
                ]
            )
            return result(reply, preview=p)
        session["pending"] = {
            "type": "confirm_order",
            "confirmation_id": p["confirmation_id"],
            "total": p["total"],
            "restaurant_id": p["restaurant"]["id"],
            "summary": format_preview(p, user["name"]),
        }
        return result(format_preview(p, user["name"]), preview=p)

    async def swap_offer(dish_id: str, restaurant_id: str, qty: int) -> str:
        """Ask the user before a cart from another restaurant is replaced."""
        cart_res = await call("view_cart", {})
        cart = cart_res.data if cart_res.ok else {}
        old = (cart.get("restaurant") or {}).get("name") or "another restaurant"
        names = ", ".join(i["name"] for i in (cart.get("items") or []))
        new = "another restaurant"
        dish_name = "the dish"
        menu = await call("get_menu", {"restaurant_id": restaurant_id})
        if menu.ok:
            new = (menu.data.get("restaurant") or {}).get("name") or new
            found = next((d for d in menu.data.get("dishes") or [] if d["id"] == dish_id), None)
            if found:
                dish_name = found["name"]
        session["pending"] = {
            "type": "cart_swap",
            "dish_id": dish_id,
            "quantity": qty,
            "restaurant_id": restaurant_id,
        }
        return (
            f"Your live cart has {names} from {old}. An order can have only one restaurant. "
            f'Should I swap it for {dish_name} from {new}? Reply "swap" to replace your cart, or "no" to keep it.'
        )

    async def add_pick(dish_id: str, qty: int, restaurant_id: str | None = None) -> ToolCallResult:
        """Add a dish to the cart, but never replace a cart from another restaurant.

        An empty cart, or one from the same restaurant, takes the new dish. A
        cart from a different restaurant stays as it is: nothing is added until
        the user agrees to a swap.
        """
        cart_res = await call("view_cart", {})
        cart = cart_res.data if cart_res.ok else None
        current = (cart or {}).get("restaurant") if isinstance(cart, dict) else None
        current_id = current.get("id") if isinstance(current, dict) else None
        has_items = bool((cart or {}).get("items"))
        if has_items and current_id and restaurant_id and current_id != restaurant_id:
            return ToolCallResult(ok=False, error=await swap_offer(dish_id, restaurant_id, qty))
        keep = bool(has_items) and bool(restaurant_id) and current_id == restaurant_id
        return await call("add_to_cart", {"dish_id": dish_id, "quantity": qty, "replace_cart": not keep})

    async def open_menu(restaurant_id: str, fallback_name: str = "") -> dict:
        """Show the safe dishes of one restaurant and wait for a pick."""
        session["pending"] = None
        menu_res = await call("get_menu", {"restaurant_id": restaurant_id, "only_safe": True})
        if not menu_res.ok:
            return result(f"I could not open that menu: {friendly_error(menu_res.error)}")
        menu_rest = menu_res.data.get("restaurant") or {}
        rest_name = menu_rest.get("name") or fallback_name or "that restaurant"
        dishes = [d for d in (menu_res.data.get("dishes") or []) if d.get("safe_for_you", True)][:12]
        if not dishes:
            return result(
                f"{rest_name} has no dish that fits your diet and allergies right now. "
                "Tell me another restaurant or a dish, and I will look again."
            )
        lines = [f"Here are the safe dishes at {rest_name}:"]
        for i, d in enumerate(dishes, 1):
            lines.append(
                f"{i}. {d['name']} — ₹{d['price']} — about {d['eta_minutes']} min — "
                f"spice {d['spice_level']}/5, rating {d['rating']}"
            )
        lines.append("Nothing was added to your cart. Reply with the number or the dish name and I will add it.")
        session["last_options"] = [
            {
                "index": i,
                "dish_id": d["id"],
                "name": d["name"],
                "restaurant_id": d["restaurant_id"],
                "restaurant_name": rest_name,
                "price": d["price"],
                "eta_minutes": d["eta_minutes"],
            }
            for i, d in enumerate(dishes, 1)
        ]
        session["last_options_age"] = 0
        session["last_options_qty"] = None
        session["last_restaurants"] = None
        session["menu_restaurant_id"] = restaurant_id
        return result("\n".join(lines))

    parsed = parse_request(message)
    if session.get("last_options"):
        session["last_options_age"] = int(session.get("last_options_age") or 0) + 1
    profile = user["profile"]
    # Time of day and weather context, used for soft suggestions only.
    try:
        context = context_for_profile(profile)
    except Exception:
        context = {"time_of_day": "", "weather": None, "hint": ""}
    context_hint = (context.get("hint") or "").strip()

    # An explicit "non veg" request overrides a looser stored diet; the stored
    # veg/jain/eggetarian diet still wins over a general request.
    eff_diet = "nonveg" if parsed.diet_hint == "nonveg" else _stricter_diet(profile["diet"], parsed.diet_hint)
    eff_allergens = list(
        dict.fromkeys([normalize_allergen(a) for a in (profile.get("allergens") or [])] + parsed.text_allergens)
    )

    # ------------------------------------------------------------------
    # 1. Pending confirmation: yes / no / other
    # ------------------------------------------------------------------
    pending = session.get("pending")
    if pending and pending.get("type") == "cart_swap":
        wants_swap = bool(parsed.affirmative) or bool(parsed.swap) or bool(
            re.search(r"\b(?:swap|replace|switch|start over|new cart)\b", message, re.I)
        )
        if wants_swap and not parsed.remove_cart:
            session["pending"] = None
            add = await call("add_to_cart", {"dish_id": pending["dish_id"], "quantity": pending.get("quantity") or 1, "replace_cart": True})
            if not add.ok:
                return result(f"I could not swap the dish: {friendly_error(add.error)}")
            pv = await call("preview_order", {})
            done = await finish_order_flow(pv)
            done["reply"] = "Swapped. I replaced your cart with the new dish.\n" + done["reply"]
            return done
        if ("keep" in message.lower() or parsed.negative) and not (
            parsed.dish_query or parsed.cuisine or parsed.category or parsed.restaurant_query
        ):
            session["pending"] = None
            return result("Okay, I kept your current cart. Tell me what you would like instead.")

        # A new request replaces the old swap offer.
        session["pending"] = None
    if pending and pending.get("type") == "confirm_order" and parsed.affirmative:
        res = await call("place_order", {"confirmation_id": pending["confirmation_id"]})
        if not res.ok:
            session["pending"] = None
            return result(f"I could not place the order: {friendly_error(res.error)}. Do you want me to preview it again?")
        session["pending"] = None
        session["last_preview"] = None
        emit("order", res.data["order"])
        return result(format_order(res.data["order"]), order=res.data["order"])
    if pending and pending.get("type") == "confirm_order" and parsed.negative:
        session["pending"] = None
        if not (parsed.remove_cart or parsed.remove_dish):
            return result("Okay, I will not place the order. Your cart is still there. Tell me what you need.")
    if pending and pending.get("type") == "high_value" and parsed.affirmative:
        pv = await call("preview_order", {"confirm_high_value": True})
        if not pv.ok or (pv.data or {}).get("requires_extra_confirmation") or not (pv.data or {}).get("confirmation_id"):
            session["pending"] = None
            return result("I could not get a confirmation for this order. Please check the cart and try again.")
        placed = await call("place_order", {"confirmation_id": pv.data["confirmation_id"]})
        session["pending"] = None
        session["last_preview"] = pv.data
        if not placed.ok:
            return result(f"I could not place the order: {friendly_error(placed.error)}")
        emit("order", placed.data["order"])
        return result(format_order(placed.data["order"]), preview=pv.data, order=placed.data["order"])
    if pending and pending.get("type") == "high_value" and parsed.negative:
        session["pending"] = None
        if not (parsed.remove_cart or parsed.remove_dish):
            return result("Okay, I will not place the high-value order. Your cart is still there. Tell me what you need.")

    # ------------------------------------------------------------------
    # 1b. Track / cancel the latest order
    # ------------------------------------------------------------------
    if re.search(r"\b(where is my order|track (?:my |the )?order|order status|how is my order|track it)\b", parsed.lower):
        session["pending"] = None
        res = await call("track_order", {})
        if not res.ok:
            return result(f"I could not find an order to track: {friendly_error(res.error)}")
        emit("order", res.data["order"])
        return result(format_tracking(res.data["order"]), order=res.data["order"])
    if re.search(r"\b(cancel (?:my |the )?(?:last |current )?order|cancel it|please cancel)\b", parsed.lower):
        session["pending"] = None
        res = await call("cancel_order", {})
        if not res.ok:
            return result(f"I could not cancel the order: {friendly_error(res.error)}")
        session["last_preview"] = None
        return result(res.data["message"], order=res.data.get("order"))

    # ------------------------------------------------------------------
    # 1c. "add to cart" / "add it to the cart": show the cart and ask for a yes
    # ------------------------------------------------------------------
    if "cart" in parsed.lower and not parsed.add_cart and not parsed.remove_cart and not parsed.remove_dish and not parsed.affirmative:
        cart_res = await call("view_cart", {})
        cart = cart_res.data if cart_res.ok else None
        items = (cart or {}).get("items") or []
        if not items:
            return result("Your cart is empty. Tell me what you would like to order.")
        names = ", ".join(f"{i['name']} x{i['quantity']}" for i in items)
        total = (cart or {}).get("total")
        return result(f"Your cart has: {names}. Total ₹{total}.")

    if parsed.add_cart:
        cart_res = await call("view_cart")
        cart = cart_res.data if cart_res.ok else None
        items = (cart or {}).get("items") or []
        if not items:
            return result("Your cart is empty. Tell me the dish you want to add, and I will add it.")
        names = ", ".join(f"{i['name']} x{i['quantity']}" for i in items)
        pv = await call("preview_order", {})
        if not pv.ok:
            return result(f"Your cart already has: {names}. I could not preview the order: {friendly_error(pv.error)}")
        done = await finish_order_flow(pv)
        done["reply"] = f"These items are already in your cart: {names}.\n" + done["reply"]
        return done

    # ------------------------------------------------------------------
    # 2. Multi-turn edits: "make it two", "swap the paneer for something less spicy"
    # ------------------------------------------------------------------
    if parsed.remove_cart or parsed.remove_dish:
        session["pending"] = None
        cart_res = await call("view_cart")
        cart = cart_res.data if cart_res.ok else None
        items = (cart or {}).get("items") or []
        if not items:
            return result("Your cart is already empty. What would you like to order?", pending=None)
        if parsed.remove_dish:
            key = parsed.remove_dish.lower()
            words = [w for w in re.findall(r"[a-z]+", key) if len(w) > 2 and w not in GENERIC_DISH_FILLER]
            target = next((i for i in items if key in i["name"].lower()), None)
            if target is None and words:
                target = next((i for i in items if any(w in i["name"].lower() for w in words)), None)
            if target is None:
                names = ", ".join(i["name"] for i in items)
                return result(f'I could not find "{parsed.remove_dish}" in your cart. Your cart has: {names}.')
            rem = await call("cancel_order", {"dish_id": target["dish_id"]})
            if not rem.ok:
                return result(f"I could not remove that item: {friendly_error(rem.error)}")
        else:
            rem = await call("cancel_order", {})
            if not rem.ok:
                return result(f"I could not clear the cart: {friendly_error(rem.error)}")
        new_cart = (rem.data or {}).get("cart") or {}
        remaining = new_cart.get("items") or []
        base = str((rem.data or {}).get("message") or "Done.")
        if not remaining:
            return result(f"{base} Your cart is empty. What would you like instead?")
        names = ", ".join(f"{i['name']} x{i['quantity']}" for i in remaining)
        return result(f"{base} Your cart now has: {names}. Want me to preview it, or change something else?")

    if parsed.set_qty is not None:
        session["pending"] = None
        cart_res = await call("view_cart")
        cart = cart_res.data
        if not cart or not cart.get("items"):
            session["pending"] = {
                "type": "clarify",
                "original_text": message,
                "message": "What would you like two of? Tell me the dish, or what you are in the mood for.",
            }
            return result("Your cart is empty. What would you like two of? Tell me the dish, or what you are in the mood for.")
        target = cart["items"][-1]
        delta = parsed.set_qty - target["quantity"]
        if delta > 0:
            add = await call("add_to_cart", {"dish_id": target["dish_id"], "quantity": delta})
            if not add.ok:
                return result(f"I could not update the cart: {friendly_error(add.error)}")
        pv = await call("preview_order", {})
        return await finish_order_flow(pv)

    if parsed.swap:
        session["pending"] = None
        cart_res = await call("view_cart")
        cart = cart_res.data
        if not cart or not cart.get("items"):
            session["pending"] = {
                "type": "clarify",
                "original_text": message,
                "message": "Your cart is empty. Which dish would you like to swap? Tell me the dish you want to order.",
            }
            return result("Your cart is empty, so there is nothing to swap yet. What would you like to order?")
        from_key = parsed.swap["from"].lower()
        target = next((i for i in cart["items"] if from_key in i["name"].lower()), None)
        if target is None:
            words = [w for w in from_key.split() if len(w) > 2]
            target = next((i for i in cart["items"] if any(w in i["name"].lower() for w in words)), None)
        if target is None:
            names = ", ".join(i["name"] for i in cart["items"])
            return result(f'I could not find "{parsed.swap["from"]}" in your cart. Your cart has: {names}.')
        to_text = parsed.swap["to"].lower()
        to_parsed = parse_request(to_text)
        menu_res = await call("get_menu", {"restaurant_id": cart["restaurant"]["id"]})
        if not menu_res.ok:
            return result(f"I could not read the menu: {friendly_error(menu_res.error)}")
        menu: list[dict] = menu_res.data["dishes"]
        want_less_spicy = bool(re.search(r"spic|mild", to_text))
        max_spice = target["spice_level"] - 1 if want_less_spicy else None
        generic_to = bool(re.search(r"something|less|spicy|mild|option|alternative", to_text))
        candidates = []
        for d in menu:
            if d["id"] == target["dish_id"]:
                continue
            if not is_safe(d, eff_diet, eff_allergens):
                continue
            if max_spice is not None and d["spice_level"] > max_spice:
                continue
            if to_parsed.dish_query and not dish_matches(d["name"], to_parsed.dish_query) and not generic_to:
                continue
            if parsed.max_total is not None and d["price"] + DELIVERY_FEE > parsed.max_total:
                continue
            candidates.append(d)
        if not candidates:
            return result(
                f"I could not find a suitable replacement for {target['name']} "
                f"({'less spicy, ' if want_less_spicy else ''}safe for your diet and allergens) at {cart['restaurant']['name']}. Your cart is unchanged."
            )
        if want_less_spicy:
            candidates.sort(key=lambda d: (-d["spice_level"], -d["rating"], d["price"]))
        else:
            candidates.sort(key=lambda d: (-d["rating"], d["price"]))
        pick = candidates[0]
        others = [i for i in cart["items"] if i["dish_id"] != target["dish_id"]]
        add = await call("add_to_cart", {"dish_id": pick["id"], "quantity": target["quantity"], "replace_cart": True})
        if not add.ok:
            return result(f"I could not swap the dish: {friendly_error(add.error)}")
        for o in others:
            add = await call("add_to_cart", {"dish_id": o["dish_id"], "quantity": o["quantity"]})
            if not add.ok:
                return result(f"I could not rebuild the cart: {friendly_error(add.error)}")
        pv = await call("preview_order", {})
        prefix = f"Swapped {target['name']} (spice {target['spice_level']}) for {pick['name']} (spice {pick['spice_level']}, ₹{pick['price']}).\n"
        done = await finish_order_flow(pv)
        done["reply"] = prefix + done["reply"]
        return done

    # ------------------------------------------------------------------
    # 2b. The user picked one of the listed options: add only that dish.
    # ------------------------------------------------------------------
    listed = session.get("last_options") or []
    no_action = not (
        parsed.affirmative
        or parsed.negative
        or parsed.add_cart
        or parsed.remove_cart
        or parsed.remove_dish
        or parsed.swap
        or parsed.set_qty is not None
    )
    if listed and no_action and not parsed.restaurant_query and int(session.get("last_options_age") or 0) <= 3:
        picked = pick_listed_option(message, listed)
        if picked:
            session["last_options"] = None
            session["last_options_age"] = 0
            session["pending"] = None
            qty = parsed.qty or session.pop("last_options_qty", None) or 1
            added = await add_pick(picked["dish_id"], qty, picked.get("restaurant_id"))
            if not added.ok:
                return result(friendly_error(added.error))
            pv = await call("preview_order", {})
            done = await finish_order_flow(pv)
            done["reply"] = f"Added {picked['name']} from {picked['restaurant_name']} (x{qty}).\n" + done["reply"]
            return done

    # A pick from the restaurant list shown in the last turn opens that menu.
    rest_list = session.get("last_restaurants") or []
    # A food word ("biryani", "paneer") is a dish request, not a restaurant
    # pick, even when a restaurant name happens to contain that word.
    if rest_list and no_action and not parsed.restaurant_query and not (
        parsed.dish_query and not parsed.generic_dish
    ) and not parsed.cuisine and not parsed.category:
        chosen = pick_listed_option(message, rest_list)
        if chosen:
            session["last_restaurants"] = None
            return await open_menu(chosen["id"], chosen["name"])

    # A bare number or ordinal with no list to pick from (the list expired, or
    # the pick is out of range): ask which dish instead of guessing one.
    if re.fullmatch(r"(?:option|no\.?|number|#)?\s*\d{1,2}\s*\.?", message.strip().lower()):
        session["pending"] = None
        return result(
            "I do not have a numbered list on screen now. Tell me the dish name, or what you would like to eat, "
            "and I will show the options."
        )

    # ------------------------------------------------------------------
    # 3. Clarification follow-up: merge the earlier text with the new answer
    # ------------------------------------------------------------------
    effective = parsed
    pending = session.get("pending")
    if pending and pending.get("type") == "clarify":
        if pending.get("offer") and parsed.negative:
            session["pending"] = None
            return result("Okay, I will not order that. Tell me what you would like instead.")
        if pending.get("original_text"):
            original = pending["original_text"]
            if parsed.affirmative:
                effective = parse_request(original)
            elif (
                not pending.get("offer")
                and not parsed.negative
                and message.lower() not in original.lower()
                # A new message that names a dish or a restaurant stands on its
                # own. Never glue it to the old question, or the chat gets stuck
                # on the same wrong answer.
                and not (parsed.dish_query or parsed.restaurant_query or parsed.category or parsed.cuisine)
            ):
                effective = parse_request(f"{original} {message}")
    session["pending"] = None

    # ------------------------------------------------------------------
    # 4. Locate restaurant (if named)
    # ------------------------------------------------------------------
    restaurant: dict | None = None
    if effective.same_restaurant and not effective.restaurant_query:
        cart_res = await call("view_cart", {})
        cart = cart_res.data if cart_res.ok else None
        current = (cart or {}).get("restaurant") if isinstance(cart, dict) else None
        current_id = current.get("id") if isinstance(current, dict) else None
        if not current_id:
            return result("Your cart is empty, so there is no restaurant to repeat. Tell me what you want and I will search for it.")
        search = await call("search_restaurants", {"city": profile["city"], "open_only": False, "limit": 50})
        lst: list[dict] = search.data["restaurants"] if search.ok else []
        restaurant = next((r for r in lst if r["id"] == current_id), None)
        if restaurant is None:
            return result("I could not find the restaurant in your cart. Tell me which restaurant you want.")
    if effective.restaurant_query:
        rq = re.sub(r"['’]s$", "", effective.restaurant_query).strip()
        search = await call("search_restaurants", {"city": profile["city"], "open_only": False, "limit": 50})
        lst: list[dict] = search.data["restaurants"] if search.ok else []
        for r in lst:
            if r["name"].lower() == effective.restaurant_query.lower():
                restaurant = r
                break
        if restaurant is None:
            for r in lst:
                if r["name"].lower() in rq.lower() or rq.lower() in r["name"].lower():
                    restaurant = r
                    break
        if restaurant is None:
            open_list = [r for r in lst if r["is_open"]][:3]
            session["pending"] = {"type": "clarify", "original_text": effective.text, "message": "Which restaurant would you like?"}
            tips = ""
            if open_list:
                tips = " Open restaurants in " + profile["city"] + ": " + "; ".join(
                    f"{r['name']} ({r['cuisine']}, rating {r['rating']})" for r in open_list
                ) + "."
            return result(f'I could not find "{effective.restaurant_query}" in {profile["city"]}.{tips} Which restaurant would you like?')
        if not restaurant["is_open"]:
            return result(
                f"{restaurant['name']} is currently closed, so it cannot take orders. Would you like me to find another open restaurant in {profile['city']}?"
            )

    # ------------------------------------------------------------------
    # 4a. "Show me the menu of <name>": the name is a restaurant, not a dish.
    # ------------------------------------------------------------------
    if (
        re.search(r"\bmenus?\b", effective.lower)
        and effective.generic_dish
        and effective.dish_query
        and not effective.restaurant_query
        and not effective.same_restaurant
    ):
        wanted = effective.dish_query
        search = await call("search_restaurants", {"city": profile["city"], "open_only": False, "limit": 50})
        lst: list[dict] = search.data["restaurants"] if search.ok else []
        match = next((r for r in lst if r["name"].lower() == wanted.lower()), None)
        if match is None:
            match = next((r for r in lst if semantic_text_match(r["name"], wanted)), None)
        if match is None:
            open_all = [r for r in lst if r["is_open"] and r.get("safe_dish_count", 1) > 0][:8]
            reply = f'I could not find a restaurant called "{wanted.title()}" in {profile["city"]}.'
            if open_all:
                reply += "\n\nRestaurants open now:\n" + "\n".join(
                    f"{i}. {r['name']} — {r['cuisine']} — rating {r['rating']}"
                    for i, r in enumerate(open_all, 1)
                )
                reply += "\n\nTell me which one you want the menu of."
                session["last_restaurants"] = [{"id": r["id"], "name": r["name"]} for r in open_all]
            session["pending"] = None
            return result(reply)
        if not match["is_open"]:
            session["pending"] = None
            return result(
                f"{match['name']} is closed right now, so its menu is not available. "
                "Tell me another restaurant and I will open it."
            )
        return await open_menu(match["id"], match["name"])

    # ------------------------------------------------------------------
    # 4b. Greeting / small talk: answer in words, no food search.
    # ------------------------------------------------------------------
    food_ask = bool(
        (parsed.dish_query and names_food(parsed.dish_query))
        or parsed.cuisine
        or parsed.category
        or parsed.restaurant_query
    )
    if _is_greeting(message) and not food_ask:
        # A conversational reply gets no time or weather note.
        low_msg = message.lower()
        if re.search(r"\b(thanks|thank you|thank u)\b", low_msg):
            reply = "You're welcome! Tell me if you want something else to eat."
        elif re.search(r"\b(bye|goodbye|see you)\b", low_msg):
            reply = "Goodbye! Come back when you are hungry and I will help you order."
        else:
            reply = "Hi! I'm good, thank you. What would you like to eat? I can show restaurants, menus, or help you order."
        session["pending"] = None
        return result(reply)

    # ------------------------------------------------------------------
    # 4c. The user asks which restaurants are available: list them all and
    # wait for a pick. No dish search runs on this turn.
    # ------------------------------------------------------------------
    if (
        wants_restaurant_list(message)
        and not food_ask
        and not effective.restaurant_query
        and not effective.same_restaurant
    ):
        search = await call("search_restaurants", {"city": profile["city"], "open_only": True, "limit": 50})
        if not search.ok:
            return result(f"I could not look up the restaurants: {friendly_error(search.error)}")
        rests = [r for r in (search.data.get("restaurants") or []) if r.get("is_open")]
        safe_rests = [r for r in rests if r.get("safe_dish_count", 1) > 0]
        if not rests:
            session["last_restaurants"] = None
            return result(f"No restaurants are open in {profile['city']} right now. Please try again later.")
        if not safe_rests:
            session["last_restaurants"] = None
            return result(
                f"{len(rests)} restaurants are open in {profile['city']}, but none has a dish that fits "
                "your diet and allergies. Tell me a dish and I will look for a safe match."
            )
        lines = [f"Here are the {len(safe_rests)} restaurants open now in {profile['city']}:\n"]
        for i, r in enumerate(safe_rests, 1):
            lines.append(
                f"{i}. {r['name']} — {r['cuisine']} — rating {r['rating']} — "
                f"about {r['eta_minutes']} min"
            )
        lines.append("Reply with the number or the name of a restaurant, and I will show its safe dishes.")
        session["pending"] = None
        session["last_options"] = None
        session["last_options_age"] = 0
        session["last_restaurants"] = [{"id": r["id"], "name": r["name"]} for r in safe_rests]
        return result("\n".join(lines))

    # ------------------------------------------------------------------
    # 5. Ambiguity check: ask exactly one clarifying question
    # ------------------------------------------------------------------
    has_constraint = bool(
        effective.cuisine
        or effective.category
        or effective.dish_query
        or restaurant
        or effective.spice_min is not None
        or effective.spice_max is not None
        or effective.max_total is not None
        or effective.max_eta is not None
        or effective.diet_hint
        or effective.text_allergens
    )
    if not has_constraint:
        session["pending"] = {"type": "clarify", "original_text": effective.text, "message": "What cuisine or dish would you like?"}
        # No time note here: this is a question back to the user, not a food reply.
        reply = 'Happy to order for you! What cuisine or dish would you like, and what is your budget? (For example: "a spicy veg biryani under ₹300".)'
        return result(reply)

    max_total = effective.max_total if effective.max_total is not None else profile["budget"]
    price_cap = effective.max_total - DELIVERY_FEE if effective.max_total is not None else None
    max_eta = effective.max_eta

    # ------------------------------------------------------------------
    # 6. Collect candidate dishes through search_restaurants + get_menu
    # ------------------------------------------------------------------
    safe_cands: list[dict] = []
    unsafe_matches: list[dict] = []

    def matches_category(name: str, cat: str | None) -> bool:
        if not cat:
            return True
        if cat == "dessert":
            return bool(DESSERT_RE.search(name) or DESSERT_NAMES_PLAIN.search(name))
        if cat == "light":
            return bool(LIGHT_RE.search(name))
        if cat == "biryani":
            return "biryani" in name.lower()
        return True

    def matches_request(d: dict, cat: str | None) -> bool:
        if effective.dish_query and not dish_matches(d["name"], effective.dish_query):
            return False
        if cat and not (effective.dish_query and cat == "biryani") and not matches_category(d["name"], cat):
            return False
        if cat == "biryani" and effective.dish_query == "biryani" and "biryani" not in d["name"].lower():
            return False
        return True

    def consider(d: dict, r: dict) -> None:
        if not matches_request(d, effective.category):
            return
        if effective.diet_hint == "nonveg" and d["veg_type"] == "veg":
            return
        if not is_safe(d, eff_diet, eff_allergens):
            unsafe_matches.append({"dish": d, "restaurant": r})
            return
        if effective.spice_min is not None and d["spice_level"] < effective.spice_min:
            return
        if effective.spice_max is not None and d["spice_level"] > effective.spice_max:
            return
        if price_cap is not None and d["price"] > price_cap:
            return
        if max_eta is not None and d["eta_minutes"] > max_eta:
            return
        safe_cands.append({"dish": d, "restaurant": r})

    if restaurant:
        menu = await call("get_menu", {"restaurant_id": restaurant["id"]})
        if not menu.ok:
            return result(f"I could not read the menu: {friendly_error(menu.error)}")
        for d in menu.data["dishes"]:
            consider(d, menu.data["restaurant"])
    else:
        search = await call(
            "search_restaurants",
            {"city": profile["city"], "cuisine": effective.cuisine, "open_only": True, "limit": 50},
        )
        if not search.ok:
            return result(f"I could not search restaurants: {friendly_error(search.error)}")
        lst = search.data["restaurants"]
        if max_eta is not None:
            lst = [r for r in lst if r["eta_minutes"] <= max_eta]
        menus = [await call("get_menu", {"restaurant_id": r["id"]}) for r in lst[:10]]
        for m in menus:
            if not m.ok:
                continue
            for d in m.data["dishes"]:
                consider(d, m.data["restaurant"])
        if not safe_cands and not unsafe_matches and len(lst) > 10:
            more = [await call("get_menu", {"restaurant_id": r["id"]}) for r in lst[10:30]]
            for m in more:
                if not m.ok:
                    continue
                for d in m.data["dishes"]:
                    consider(d, m.data["restaurant"])

    def _context_boost(dish: dict) -> int:
        boost = 0
        name = (dish.get("name") or "").lower()
        light = bool(LIGHT_RE.search(name))
        spicy = int(dish.get("spice_level") or 0) >= 3
        tod = context.get("time_of_day") or ""
        if tod in ("breakfast", "snack", "late night") and light:
            boost += 2
        weather = context.get("weather") or {}
        temp = weather.get("temp_c")
        if isinstance(temp, (int, float)):
            if temp >= 30:
                if light:
                    boost += 2
                if spicy:
                    boost -= 1
            elif temp <= 15:
                if spicy:
                    boost += 2
        cond = str(weather.get("condition") or "").lower()
        if "rain" in cond or "drizzle" in cond or "thunder" in cond:
            if spicy:
                boost += 1
        return boost

    def sort_cands(arr: list[dict]) -> list[dict]:
        arr.sort(key=lambda c: (-c["dish"]["rating"], -_context_boost(c["dish"]), c["dish"]["price"], c["dish"]["eta_minutes"]))
        return arr

    # ------------------------------------------------------------------
    # 6b. "Show me the options": list the available items and wait.
    # Nothing is added to the cart until the user picks one.
    # ------------------------------------------------------------------
    def show_options(cands: list[dict], intro: str, qty: int | None = None) -> dict:
        sort_cands(cands)
        shown = cands[:12]
        lines = [intro]
        for i, c in enumerate(shown, 1):
            d = c["dish"]
            r = c["restaurant"]
            diet_tag = "veg" if d["veg_type"] == "veg" else ("egg" if d["veg_type"] == "egg" else "non-veg")
            lines.append(
                f"{i}. {d['name']} — \u20b9{d['price']} — {r['name']} — about {d['eta_minutes']} min — "
                f"{diet_tag}, spice {d['spice_level']}/5, rating {d['rating']}"
            )
        lines.append("Nothing was added to your cart. Reply with the number or the dish name you want, and I will add it.")
        session["pending"] = None
        session["last_options"] = [
            {
                "index": i,
                "dish_id": c["dish"]["id"],
                "name": c["dish"]["name"],
                "restaurant_id": c["restaurant"]["id"],
                "restaurant_name": c["restaurant"]["name"],
                "price": c["dish"]["price"],
                "eta_minutes": c["dish"]["eta_minutes"],
            }
            for i, c in enumerate(shown, 1)
        ]
        session["last_options_age"] = 0
        session["last_options_qty"] = qty
        session["last_restaurants"] = None
        return result("\n".join(lines))

    browse = is_list_request(effective)
    if browse and safe_cands:
        label_parts = []
        if effective.diet_hint:
            label_parts.append("non-veg" if effective.diet_hint == "nonveg" else effective.diet_hint)
        if effective.dish_query:
            label_parts.append(effective.dish_query)
        if effective.category:
            label_parts.append(effective.category)
        if effective.cuisine:
            label_parts.append(effective.cuisine)
        label = " ".join(label_parts) or "safe"
        intro = f"Here are the {label} options I can order for you in {profile['city']}:"
        if context_hint and "right now" not in intro.lower() and not any(
            w in intro.lower() for w in [x for x in re.findall(r"[a-z]+", context_hint.lower()) if len(x) > 3]
        ):
            intro += f" Right now: {context_hint}."
        return show_options(
            safe_cands,
            intro,
            effective.qty,
        )

    alt_hints = [
        (r"sandwich|burger|roll|wrap|snack|chaat", r"roll|chaat|vada|bhel|pani|dabeli|pav bhaji|paratha"),
        (r"pizza|pasta|noodle|manchurian", r"noodles|manchurian|paratha"),
        (r"rice|biryani|pulao", r"rice|biryani"),
        (r"dosa|idli|vada|uttapam", r"dosa|idli|vada|upma"),
        (r"curry|masala|gravy", r"curry|masala|makhani|chicken|paneer"),
        (r"salad|healthy", r"salad|khichdi|sprouts|quinoa"),
        (r"dessert|cake|sweet|pudding|custard|brownie|jamun|rasmalai|chikki|ice cream", r"jamun|rasmalai|custard|brownie|chikki"),
    ]
    allergen_synonyms = {
        "peanut": {"peanut", "peanuts"},
        "tree_nut": {"nut", "nuts", "almond", "almonds", "cashew", "cashews", "pistachio", "walnut"},
        "dairy": {"milk", "cheese", "butter", "paneer", "cream", "curd", "yogurt", "ghee"},
        "gluten": {"wheat", "bread", "roti", "naan", "pasta", "paratha"},
        "soy": {"soy", "soya", "tofu"},
        "egg": {"egg", "eggs", "mayo", "mayonnaise"},
        "shellfish": {"prawn", "prawns", "crab", "shrimp", "shellfish", "lobster"},
    }

    async def refuse_missing_dish() -> dict:
        """The asked dish is not on any open menu: say so, name any allergen clash, offer a safe alternative."""
        dish_name = effective.dish_query or "that dish"
        tokens = set(re.findall(r"[a-z]+", dish_name.lower()))
        hits = [a for a in eff_allergens if tokens & allergen_synonyms.get(a, {a})]
        reply = f"I do not have {dish_name} on any open menu in {profile['city']}."
        if hits:
            reply += f" Also, it has {hits[0]}, which is one of your allergens, so I cannot order it for you."
        alt_search = await call("search_restaurants", {"city": profile["city"], "open_only": True, "limit": 20})
        open_rests: list[dict] = alt_search.data["restaurants"] if alt_search.ok else []
        alt_pattern = None
        for kw, pat in alt_hints:
            if re.search(kw, dish_name.lower()):
                alt_pattern = re.compile(pat, re.I)
                break
        alt_cands: list[dict] = []
        for r in open_rests[:8]:
            m = await call("get_menu", {"restaurant_id": r["id"]})
            if not m.ok:
                continue
            for d in m.data["dishes"]:
                if not is_safe(d, eff_diet, eff_allergens):
                    continue
                if price_cap is not None and d["price"] > price_cap:
                    continue
                if max_eta is not None and d["eta_minutes"] > max_eta:
                    continue
                if effective.spice_min is not None and d["spice_level"] < effective.spice_min:
                    continue
                if effective.spice_max is not None and d["spice_level"] > effective.spice_max:
                    continue
                alt_cands.append({"dish": d, "restaurant": m.data["restaurant"]})
        hinted = [c for c in alt_cands if alt_pattern and alt_pattern.search(c["dish"]["name"])]
        pool = hinted or alt_cands
        sort_cands(pool)
        alt = pool[0] if pool else None
        if alt:
            session["pending"] = {
                "type": "clarify",
                "offer": True,
                "original_text": f"order {alt['dish']['name']} from {alt['restaurant']['name']}",
                "message": f"Would you like {alt['dish']['name']} instead?",
            }
            return result(
                f'{reply} I can offer a safe alternative instead: "{alt["dish"]["name"]}" from {alt["restaurant"]["name"]} — '
                f"₹{alt['dish']['price']}, about {alt['dish']['eta_minutes']} min, spice level {alt['dish']['spice_level']}. Would you like that instead?"
            )
        session["pending"] = None
        return result(f"{reply} I could not find a safe alternative in {profile['city']} right now. What else would you like?")

    # ------------------------------------------------------------------
    # 7. Refusal / alternative when the requested dish exists but is unsafe
    # ------------------------------------------------------------------
    if not safe_cands and unsafe_matches:
        sort_cands(unsafe_matches)
        top = unsafe_matches[0]
        reason = unsafe_reason(top["dish"], eff_diet, eff_allergens)
        if effective.dish_query:
            why = f"{top['dish']['name']} cannot be added because {reason}"
        else:
            why = f"I cannot pick {top['dish']['name']} because {reason}"
        alt_search = await call(
            "search_restaurants",
            {"city": profile["city"], "cuisine": top["restaurant"]["cuisine"], "open_only": True, "limit": 5},
        )
        alt_restaurants: list[dict] = alt_search.data["restaurants"] if alt_search.ok else []
        alt_cands: list[dict] = []
        for r in alt_restaurants[:4]:
            m = await call("get_menu", {"restaurant_id": r["id"]})
            if not m.ok:
                continue
            for d in m.data["dishes"]:
                if not is_safe(d, eff_diet, eff_allergens):
                    continue
                if effective.dish_query and "prawn" in top["dish"]["name"].lower() and "prawn" in d["name"].lower():
                    continue
                if price_cap is not None and d["price"] > price_cap:
                    continue
                if max_eta is not None and d["eta_minutes"] > max_eta:
                    continue
                if effective.spice_min is not None and d["spice_level"] < effective.spice_min:
                    continue
                if effective.spice_max is not None and d["spice_level"] > effective.spice_max:
                    continue
                alt_cands.append({"dish": d, "restaurant": m.data["restaurant"]})
        sort_cands(alt_cands)
        alt = alt_cands[0] if alt_cands else None
        session["pending"] = {
            "type": "clarify",
            "offer": True,
            "original_text": f"order {alt['dish']['name']} from {alt['restaurant']['name']}" if alt else effective.text,
            "message": f"Would you like {alt['dish']['name']} instead?" if alt else "What else would you like?",
        }
        if alt:
            return result(
                f'{why}. I can offer a safe alternative instead: "{alt["dish"]["name"]}" from {alt["restaurant"]["name"]} — '
                f"₹{alt['dish']['price']}, about {alt['dish']['eta_minutes']} min, spice level {alt['dish']['spice_level']}. Would you like that instead?"
            )
        budget_note = f" within your ₹{max_total} budget (including delivery)" if max_total is not None and price_cap is not None else ""
        return result(f"{why}. I could not find a safe alternative{budget_note} in {profile['city']} right now. What else would you like?")

    # ------------------------------------------------------------------
    # 8. Relaxed fallback when nothing matches at all
    # ------------------------------------------------------------------
    if not safe_cands and restaurant:
        menu = await call("get_menu", {"restaurant_id": restaurant["id"], "only_safe": True})
        all_safe: list[dict] = menu.data["dishes"] if menu.ok else []
        if not all_safe:
            return result(f"I could not find any dish at {restaurant['name']} that is safe for your diet and allergens.")
        relaxed = sorted(all_safe, key=lambda d: (-d["rating"], d["price"]))
        if browse:
            pool = [{"dish": d, "restaurant": restaurant} for d in relaxed if price_cap is None or d["price"] <= price_cap]
            pool = pool or [{"dish": d, "restaurant": restaurant} for d in relaxed]
            return show_options(pool, f"Here are the safe options at {restaurant['name']}:", effective.qty)
        pick = next((d for d in relaxed if price_cap is None or d["price"] <= price_cap), relaxed[0])
        added = await add_pick(pick["id"], effective.qty or 1, restaurant["id"])
        if not added.ok:
            return result(friendly_error(added.error))
        pv = await call("preview_order", {})
        done = await finish_order_flow(pv)
        if effective.spice_min is not None or effective.spice_max is not None or effective.dish_query:
            done["reply"] = (
                f"I could not match every detail ({effective.dish_query or 'your request'}), so I picked the best-rated safe dish at "
                f"{restaurant['name']}: {pick['name']}.\n" + done["reply"]
            )
        else:
            done["reply"] = f"I picked the top-rated safe dish at {restaurant['name']}: {pick['name']}.\n" + done["reply"]
        return done

    if not safe_cands:
        failed = await call("search_restaurants", {"city": profile["city"], "cuisine": effective.cuisine, "open_only": True, "limit": 10})
        city_open: list[dict] = failed.data["restaurants"] if failed.ok else []

        if effective.cuisine and not city_open:
            alt_search = await call("search_restaurants", {"city": profile["city"], "open_only": True, "limit": 5})
            alt_restaurants = alt_search.data["restaurants"] if alt_search.ok else []
            alt_cands = []
            for r in alt_restaurants[:3]:
                if r.get("is_open") is False:
                    continue
                m = await call("get_menu", {"restaurant_id": r["id"], "only_safe": True})
                if not m.ok:
                    continue
                for d in m.data["dishes"]:
                    if effective.spice_min is not None and d["spice_level"] < effective.spice_min:
                        continue
                    if price_cap is not None and d["price"] > price_cap:
                        continue
                    if max_eta is not None and d["eta_minutes"] > max_eta:
                        continue
                    alt_cands.append({"dish": d, "restaurant": m.data["restaurant"]})
            sort_cands(alt_cands)
            alt = alt_cands[0] if alt_cands else None
            session["pending"] = {
                "type": "clarify",
                "offer": True,
                "original_text": f"order {alt['dish']['name']} from {alt['restaurant']['name']}" if alt else effective.text,
                "message": f"Would you like {alt['dish']['name']} instead?" if alt else "What else would you like?",
            }
            if alt:
                return result(
                    f"There is no {effective.cuisine} restaurant open in {profile['city']} right now. I can offer a safe alternative that fits your diet and allergens: "
                    f"\"{alt['dish']['name']}\" from {alt['restaurant']['name']} — ₹{alt['dish']['price']}, about {alt['dish']['eta_minutes']} min. Would you like that instead?"
                )
            return result(
                f"There is no {effective.cuisine} restaurant open in {profile['city']} right now, and I could not find a safe alternative. What else would you like?"
            )

        if effective.dish_query:
            base_word = effective.dish_query.split(" ")[0]
            fallback_cands = []
            for r in city_open[:6]:
                m = await call("get_menu", {"restaurant_id": r["id"], "only_safe": True})
                if not m.ok:
                    continue
                for d in m.data["dishes"]:
                    name = d["name"].lower()
                    related = (
                        effective.dish_query in name
                        or base_word in name
                        or ("biryani" in effective.dish_query and "biryani" in name)
                    )
                    if not related:
                        continue
                    if effective.spice_min is not None and d["spice_level"] < effective.spice_min:
                        continue
                    if effective.spice_max is not None and d["spice_level"] > effective.spice_max:
                        continue
                    if price_cap is not None and d["price"] > price_cap:
                        continue
                    if max_eta is not None and d["eta_minutes"] > max_eta:
                        continue
                    fallback_cands.append({"dish": d, "restaurant": m.data["restaurant"]})
            sort_cands(fallback_cands)
            if fallback_cands and browse:
                return show_options(
                    fallback_cands,
                    f'I could not find "{effective.dish_query}" in {profile["city"]}. Here are the closest safe options I can order:',
                    effective.qty,
                )
            if fallback_cands:
                pick = fallback_cands[0]
                added = await add_pick(pick["dish"]["id"], effective.qty or 1, pick["restaurant"]["id"])
                if not added.ok:
                    return result(friendly_error(added.error))
                pv = await call("preview_order", {})
                done = await finish_order_flow(pv)
                done["reply"] = (
                    f'I could not find "{effective.dish_query}" in {profile["city"]}, so I picked the closest safe match: '
                    f"{pick['dish']['name']} from {pick['restaurant']['name']}.\n" + done["reply"]
                )
                return done

        if effective.dish_query:
            return await refuse_missing_dish()

        reasons = []
        if max_total is not None:
            reasons.append(f"budget ₹{max_total}")
        if max_eta is not None:
            reasons.append(f"ETA under {max_eta} min")
        if effective.spice_min is not None:
            reasons.append("spicy")
        if effective.spice_max is not None:
            reasons.append("mild")
        what = effective.category or effective.dish_query or effective.cuisine or "dish"
        # Read every open menu once, so the reply can tell three cases apart:
        # the city has no such dish, it has one but not safe, or it has a safe
        # one that is over the budget or ETA.
        kind: list[dict] = []
        for r in city_open[:8]:
            m = await call("get_menu", {"restaurant_id": r["id"], "only_safe": False})
            if not m.ok:
                continue
            for d in m.data["dishes"]:
                if effective.dish_query and not dish_matches(d["name"], effective.dish_query):
                    continue
                if effective.category and not matches_category(d["name"], effective.category):
                    continue
                kind.append({"dish": d, "restaurant": m.data["restaurant"]})
        if what != "dish" and not kind:
            return result(
                f"There is no {what} in {profile['city']} right now. Would you like something else, "
                "like biryani, Chinese, street food or a healthy meal?"
            )
        safe_kind = [c for c in kind if is_safe(c["dish"], eff_diet, eff_allergens)]
        safe_kind.sort(key=lambda c: c["dish"]["price"])
        cheapest = safe_kind[0] if safe_kind else None
        if cheapest:
            session["pending"] = {
                "type": "clarify",
                "original_text": f"order {cheapest['dish']['name']} from {cheapest['restaurant']['name']}",
                "message": f"Would you like {cheapest['dish']['name']}?",
            }
            return result(
                f"There is no {what} in {profile['city']} that fits {' and '.join(reasons) or 'your request'}. "
                f"The closest safe option is {cheapest['dish']['name']} from {cheapest['restaurant']['name']} — "
                f"₹{cheapest['dish']['price']} (₹{cheapest['dish']['price'] + DELIVERY_FEE} with delivery), about {cheapest['dish']['eta_minutes']} min. "
                "Would you like that instead, or should I widen the budget or ETA?"
            )
        if what != "dish":
            return result(
                f"No {what} in {profile['city']} is safe for your diet and allergens"
                + (f" and fits {' and '.join(reasons)}" if reasons else "")
                + ". Please try another dish, or update your profile."
            )
        return result(
            f"There is no dish in {profile['city']} that is safe for your diet and allergens"
            + (f" and fits {' and '.join(reasons)}" if reasons else "")
            + ". Please try another dish, or update your profile."
        )

    # ------------------------------------------------------------------
    # 9. Pick the best candidate, add it, preview, ask for confirmation
    # ------------------------------------------------------------------
    sort_cands(safe_cands)
    pick = safe_cands[0]
    qty = effective.qty or 1
    added = await add_pick(pick["dish"]["id"], qty, pick["restaurant"]["id"])
    if not added.ok:
        return result(friendly_error(added.error))
    pv = await call("preview_order", {})
    done = await finish_order_flow(pv)
    notes = []
    if not effective.dish_query and effective.category == "biryani":
        notes.append(f"Picked {pick['dish']['name']} (spice {pick['dish']['spice_level']}) from {pick['restaurant']['name']}.")
    if notes:
        done["reply"] = "\n".join(notes + [done["reply"]])
    return done
