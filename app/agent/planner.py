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
from .mcp_client import McpToolClient, ToolCallResult

Emit = Callable[[str, dict], None]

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

DISH_PHRASES = [
    "hyderabadi chicken biryani",
    "mysore masala dosa",
    "paneer butter masala",
    "paneer tikka salad",
    "schezwan fried rice",
    "chicken kathi roll",
    "grilled chicken bowl",
    "veg hakka noodles",
    "chocolate brownie",
    "butter chicken",
    "chettinad chicken",
    "veg dum biryani",
    "paneer biryani",
    "mutton biryani",
    "chicken biryani",
    "veg biryani",
    "egg fried rice",
    "egg biryani",
    "prawn curry",
    "crab masala",
    "fish fry",
    "kung pao chicken",
    "chilli paneer",
    "kadai paneer",
    "dal makhani",
    "rogan josh",
    "jeera rice",
    "lemon rice",
    "idli sambar",
    "medu vada",
    "rava upma",
    "masala dosa",
    "aloo paratha",
    "chole bhature",
    "veg thali",
    "millet khichdi",
    "quinoa salad",
    "sprouts chaat",
    "bhel puri",
    "pani puri",
    "vada pav",
    "dabeli",
    "pav bhaji",
    "gulab jamun",
    "rasmalai",
    "fruit custard",
    "peanut chikki",
    "paneer",
    "chicken",
    "prawn",
    "fish",
    "biryani",
]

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
    spice_min: int | None = None
    spice_max: int | None = None
    max_total: int | None = None
    max_eta: int | None = None
    qty: int | None = None
    restaurant_query: str | None = None
    recommend: bool = False
    diet_hint: str | None = None
    text_allergens: list[str] = field(default_factory=list)
    affirmative: bool = False
    negative: bool = False
    set_qty: int | None = None
    swap: dict[str, str] | None = None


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
    r"^(yes|yeah|yep|yup|ok(?:ay)?|sure|confirm(?: it| order)?|place(?: it| the order)?|order(?: it)?|go ahead|do it|please do|haan|ha|thik hai|theek hai|sounds good|looks good|proceed)\b"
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


def parse_request(text: str) -> ParsedRequest:
    lower = text.lower().strip()
    out = ParsedRequest(text=text, lower=lower)

    out.affirmative = is_affirmative(lower)
    out.negative = bool(NEGATIVE_RE.search(lower))

    m = SET_QTY_RE.search(lower)
    if m:
        out.set_qty = _parse_number_word(m.group(1))
        return out

    m = SWAP_RE.search(lower)
    if m:
        out.swap = {"from": m.group(1).strip(), "to": m.group(2).strip()}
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
    if re.search(r"\bjain\b", lower):
        out.diet_hint = "jain"
    elif re.search(r"\bvegetarian\b|\bveg only\b|\bonly veg\b", lower):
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

    if re.search(r"\b(desserts?|sweets?|something sweet)\b", lower):
        out.category = "dessert"
    elif re.search(r"\b(light|healthy|lunch)\b", lower):
        out.category = "light"

    words = re.sub(r"[^a-z0-9\s]", " ", rest)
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

    return out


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
    return phrase in n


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
        return res

    def result(reply: str, **extra: Any) -> dict:
        out: dict[str, Any] = {"reply": reply, "tool_calls": trace}
        out.update(extra)
        return out

    async def finish_order_flow(preview_res: ToolCallResult) -> dict:
        if not preview_res.ok:
            session["pending"] = None
            return result(f"I could not preview the order: {preview_res.error}")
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

    parsed = parse_request(message)
    profile = user["profile"]
    eff_diet = _stricter_diet(profile["diet"], parsed.diet_hint)
    eff_allergens = list(
        dict.fromkeys([normalize_allergen(a) for a in (profile.get("allergens") or [])] + parsed.text_allergens)
    )

    # ------------------------------------------------------------------
    # 1. Pending confirmation: yes / no / other
    # ------------------------------------------------------------------
    pending = session.get("pending")
    if pending and pending.get("type") == "confirm_order" and parsed.affirmative:
        res = await call("place_order", {"confirmation_id": pending["confirmation_id"]})
        if not res.ok:
            session["pending"] = None
            return result(f"I could not place the order: {res.error}. Do you want me to preview it again?")
        session["pending"] = None
        session["last_preview"] = None
        emit("order", res.data["order"])
        return result(format_order(res.data["order"]), order=res.data["order"])
    if pending and pending.get("type") == "confirm_order" and parsed.negative:
        session["pending"] = None
        return result("Okay, I will not place the order. Your cart is still saved. Tell me what you want to change.")
    if pending and pending.get("type") == "high_value" and parsed.affirmative:
        pv = await call("preview_order", {"confirm_high_value": True})
        if not pv.ok or (pv.data or {}).get("requires_extra_confirmation") or not (pv.data or {}).get("confirmation_id"):
            session["pending"] = None
            return result("I could not get a confirmation for this order. Please check the cart and try again.")
        placed = await call("place_order", {"confirmation_id": pv.data["confirmation_id"]})
        session["pending"] = None
        session["last_preview"] = pv.data
        if not placed.ok:
            return result(f"I could not place the order: {placed.error}")
        emit("order", placed.data["order"])
        return result(format_order(placed.data["order"]), preview=pv.data, order=placed.data["order"])
    if pending and pending.get("type") == "high_value" and parsed.negative:
        session["pending"] = None
        return result("Okay, I will not place the high-value order. Your cart is still saved. Tell me what you want to change.")

    # ------------------------------------------------------------------
    # 1b. Track / cancel the latest order
    # ------------------------------------------------------------------
    if re.search(r"\b(where is my order|track (?:my |the )?order|order status|how is my order|track it)\b", parsed.lower):
        session["pending"] = None
        res = await call("track_order", {})
        if not res.ok:
            return result(f"I could not find an order to track: {res.error}")
        emit("order", res.data["order"])
        return result(format_tracking(res.data["order"]), order=res.data["order"])
    if re.search(r"\b(cancel (?:my |the )?(?:last |current )?order|cancel it|please cancel)\b", parsed.lower):
        session["pending"] = None
        res = await call("cancel_order", {})
        if not res.ok:
            return result(f"I could not cancel the order: {res.error}")
        emit("order", res.data["order"])
        return result(f"Order {res.data['order']['order_id']} is cancelled.", order=res.data["order"])

    # ------------------------------------------------------------------
    # 2. Multi-turn edits: "make it two", "swap the paneer for something less spicy"
    # ------------------------------------------------------------------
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
                return result(f"I could not update the cart: {add.error}")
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
            return result(f"I could not read the menu: {menu_res.error}")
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
            return result(f"I could not swap the dish: {add.error}")
        for o in others:
            add = await call("add_to_cart", {"dish_id": o["dish_id"], "quantity": o["quantity"]})
            if not add.ok:
                return result(f"I could not rebuild the cart: {add.error}")
        pv = await call("preview_order", {})
        prefix = f"Swapped {target['name']} (spice {target['spice_level']}) for {pick['name']} (spice {pick['spice_level']}, ₹{pick['price']}).\n"
        done = await finish_order_flow(pv)
        done["reply"] = prefix + done["reply"]
        return done

    # ------------------------------------------------------------------
    # 3. Clarification follow-up: merge the earlier text with the new answer
    # ------------------------------------------------------------------
    effective = parsed
    pending = session.get("pending")
    if pending and pending.get("type") == "clarify" and pending.get("original_text"):
        original = pending["original_text"]
        if parsed.affirmative:
            effective = parse_request(original)
        elif not parsed.negative and message.lower() not in original.lower():
            effective = parse_request(f"{original} {message}")
    session["pending"] = None

    # ------------------------------------------------------------------
    # 4. Locate restaurant (if named)
    # ------------------------------------------------------------------
    restaurant: dict | None = None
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
        return result(
            'Happy to order for you! What cuisine or dish would you like, and what is your budget? (For example: "a spicy veg biryani under ₹300".)'
        )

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
            return result(f"I could not read the menu: {menu.error}")
        for d in menu.data["dishes"]:
            consider(d, menu.data["restaurant"])
    else:
        search = await call(
            "search_restaurants",
            {"city": profile["city"], "cuisine": effective.cuisine, "open_only": True, "limit": 50},
        )
        if not search.ok:
            return result(f"I could not search restaurants: {search.error}")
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

    def sort_cands(arr: list[dict]) -> list[dict]:
        arr.sort(key=lambda c: (-c["dish"]["rating"], c["dish"]["price"], c["dish"]["eta_minutes"]))
        return arr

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
                alt_cands.append({"dish": d, "restaurant": m.data["restaurant"]})
        sort_cands(alt_cands)
        alt = alt_cands[0] if alt_cands else None
        session["pending"] = {
            "type": "clarify",
            "original_text": f"order {alt['dish']['name']} from {alt['restaurant']['name']}" if alt else effective.text,
            "message": f"Would you like {alt['dish']['name']} instead?" if alt else "What else would you like?",
        }
        if alt:
            return result(
                f"{why}. I can offer a safe alternative instead: {alt['dish']['name']} from {alt['restaurant']['name']} — "
                f"₹{alt['dish']['price']}, about {alt['dish']['eta_minutes']} min, spice level {alt['dish']['spice_level']}. Would you like that instead?"
            )
        return result(f"{why}. I could not find a safe alternative in {profile['city']} right now. What else would you like?")

    # ------------------------------------------------------------------
    # 8. Relaxed fallback when nothing matches at all
    # ------------------------------------------------------------------
    if not safe_cands and restaurant:
        menu = await call("get_menu", {"restaurant_id": restaurant["id"], "only_safe": True})
        all_safe: list[dict] = menu.data["dishes"] if menu.ok else []
        if not all_safe:
            return result(f"I could not find any dish at {restaurant['name']} that is safe for your diet and allergens.")
        relaxed = sorted(all_safe, key=lambda d: (-d["rating"], d["price"]))
        pick = next((d for d in relaxed if price_cap is None or d["price"] <= price_cap), relaxed[0])
        added = await call("add_to_cart", {"dish_id": pick["id"], "quantity": effective.qty or 1, "replace_cart": True})
        if not added.ok:
            return result(f"I could not add that dish: {added.error}")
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
                "original_text": f"order {alt['dish']['name']} from {alt['restaurant']['name']}" if alt else effective.text,
                "message": f"Would you like {alt['dish']['name']} instead?" if alt else "What else would you like?",
            }
            if alt:
                return result(
                    f"There is no {effective.cuisine} restaurant open in {profile['city']} right now. I can offer a safe alternative that fits your diet and allergens: "
                    f"{alt['dish']['name']} from {alt['restaurant']['name']} — ₹{alt['dish']['price']}, about {alt['dish']['eta_minutes']} min. Would you like that instead?"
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
            if fallback_cands:
                pick = fallback_cands[0]
                added = await call("add_to_cart", {"dish_id": pick["dish"]["id"], "quantity": effective.qty or 1, "replace_cart": True})
                if not added.ok:
                    return result(f"I could not add that dish: {added.error}")
                pv = await call("preview_order", {})
                done = await finish_order_flow(pv)
                done["reply"] = (
                    f'I could not find "{effective.dish_query}" in {profile["city"]}, so I picked the closest safe match: '
                    f"{pick['dish']['name']} from {pick['restaurant']['name']}.\n" + done["reply"]
                )
                return done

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
        loose: list[dict] = []
        for r in city_open[:5]:
            m = await call("get_menu", {"restaurant_id": r["id"], "only_safe": True})
            if not m.ok:
                continue
            for d in m.data["dishes"]:
                if effective.dish_query and not dish_matches(d["name"], effective.dish_query):
                    continue
                if effective.category and not matches_category(d["name"], effective.category):
                    continue
                loose.append({"dish": d, "restaurant": m.data["restaurant"]})
        loose.sort(key=lambda c: c["dish"]["price"])
        cheapest = loose[0] if loose else None
        if cheapest:
            session["pending"] = {
                "type": "clarify",
                "original_text": f"order {cheapest['dish']['name']} from {cheapest['restaurant']['name']}",
                "message": f"Would you like {cheapest['dish']['name']}?",
            }
            return result(
                f"I could not find a safe {what} that fits {' and '.join(reasons) or 'your request'} in {profile['city']}. "
                f"The closest safe option is {cheapest['dish']['name']} from {cheapest['restaurant']['name']} — "
                f"₹{cheapest['dish']['price']} (₹{cheapest['dish']['price'] + DELIVERY_FEE} with delivery), about {cheapest['dish']['eta_minutes']} min. "
                "Would you like that instead, or should I widen the budget or ETA?"
            )
        return result(
            f"I could not find a dish safe for your diet and allergens that fits {' and '.join(reasons) or 'your request'} in {profile['city']}. Please widen the budget or ETA, or try another dish."
        )

    # ------------------------------------------------------------------
    # 9. Pick the best candidate, add it, preview, ask for confirmation
    # ------------------------------------------------------------------
    sort_cands(safe_cands)
    pick = safe_cands[0]
    qty = effective.qty or 1
    added = await call("add_to_cart", {"dish_id": pick["dish"]["id"], "quantity": qty, "replace_cart": True})
    if not added.ok:
        return result(f"I could not add {pick['dish']['name']}: {added.error}")
    pv = await call("preview_order", {})
    done = await finish_order_flow(pv)
    notes = []
    if not effective.dish_query and effective.category == "biryani":
        notes.append(f"Picked {pick['dish']['name']} (spice {pick['dish']['spice_level']}) from {pick['restaurant']['name']}.")
    if notes:
        done["reply"] = "\n".join(notes + [done["reply"]])
    return done
