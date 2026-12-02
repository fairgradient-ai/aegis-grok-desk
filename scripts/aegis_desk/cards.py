"""Card messages: the Plan and a check, built from typed parts, never from concatenated tool prose.

Pure: no I/O. The input is the decisions payload ``scripts/decisions.py`` emits (every number in it a string a tool
printed, or one the tool computed from the book), the card numbers and the status line. Every number this module puts
in a message goes through :class:`Text`, which records it, so the message and its emitted list leave together and
``alert_lint.check_recommendation`` can prove that no number was made up here.

The shapes are those of the 2.1 screens (docs/RECOMMEND.md): the header ``AEGIS PLAN · Tue Nov 3 · 10:22 ET · Desk
on``, the book line with the open P/L on one basis and "of cost", one card per decision of at most
:data:`MAX_CARD_LINES` lines of at most :data:`MAX_LINE_CHARS` characters, the one-liners, the status line, and on the
Plan the closing line.

Layout (``render``), nothing ever dropped and the least urgent part shrinking first:

1. Forced cards (a leg at risk inside the force window), nearest act-by first, always in full.
2. The fixed lines: header, book line, setup line, Book lines, data line, status line and the closing line.
3. Then the other cards in full while the message stays within ``max_lines`` (blank lines not counted, one line kept
   for each later card and for the one-liners); a card that does not fit becomes one line with its number, name, action and ``reply 41 for the card``.
4. Then the one-liners (rolls not priced, on track); when they do not fit they fold into a count.

Recommendations off (``mode = "facts_only"``): the same cards with no action word and no order to type: the rule
that fired, the deadline, what doing nothing means, and the replies alert set / not now / choices.

Also here: :func:`alert_diff` (the Close's broker-alert diff against the standing set: a level is removed only with
a proven cause) and :func:`fallback_message` / :data:`LAYER2_TEXT`, the messages a crash still posts.

The desk never places, modifies or cancels orders: a card is advice you act on in your brokerage account.
"""

from __future__ import annotations

import datetime
import re
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, FrozenSet, Iterable, List, Mapping, NamedTuple, Optional, Sequence, Set, Tuple

MAX_LINES = 22
MAX_CARD_LINES = 7
MAX_LINE_CHARS = 110
DOT = " · "
CLOSING_LINE = "You place every trade yourself."
FIRST_ALERTS_HEAD = "Broker alerts to set (your first Close, so every level is listed):"
RUN_TITLES = {"plan": "PLAN", "close": "CLOSE", "weekly": "WEEKLY", "status": "STATUS"}
KIND_WORD = {"plan": "PLAN", "check": "CHECK", "close": "CLOSE", "weekly": "WEEKLY", "status": "STATUS"}
ACTION_LABELS = {"ROLL": "ROLL", "CLOSE": "CLOSE", "LET_ASSIGN": "LET ASSIGN", "LET_EXERCISE": "LET EXERCISE",
                 "HOLD": "HOLD", "DECIDE": "DECIDE"}
CARD_ACTIONS = frozenset(ACTION_LABELS)
URGENCY = {"CLOSE": 0, "ROLL": 1, "DECIDE": 2, "HOLD": 3, "LET_ASSIGN": 4, "LET_EXERCISE": 5}
STRUCTURE_WORDS = {"covered_call": "covered call", "protective_put": "protective put",
                   "cash_secured_put": "cash-secured put", "collar": "collar", "long_call": "long call",
                   "long_put": "long put", "short_call": "short call", "short_put": "short put",
                   "long_stock": "shares", "vertical_credit_call": "credit call vertical",
                   "vertical_credit_put": "credit put vertical", "vertical_debit_call": "debit call vertical",
                   "vertical_debit_put": "debit put vertical"}
WHY_WORDS = {
    "rule_close": "your close rule", "exit_signal_close": "your exit signal", "exit_signal_decide": "your exit signal",
    "expiry_roll": "in the money or pinned on its last trading days",
    "expiry_unpriced": "in the money on its last trading days; rolls not priced",
    "expiry_close": "in the money on its last trading days",
    "expiry_hedge_roll": "your hedge is in the money on its last trading days",
    "long_expiry_close": "in the money on its last trading days", "rule_roll": "your roll review",
    "no_roll_close": "your roll review", "no_roll_hold": "your roll review", "rule_hold": "your watch rule",
    "expiry_assign_ok": "your #assign-ok", "long_exercise_ok": "your #exercise-ok",
    "expiry_quotes_unusable": "the option quotes are not usable on its last trading days",
    "expiry_spot_unknown": "the stock quote is stale on its last trading days",
}
EXPIRY_REASONS = frozenset(reason for reason in WHY_WORDS if reason.startswith(("expiry", "long_expiry")))
ROLL_STATUS_WORDS = {"none_passed": "none of the rolls passes your criteria",
                     "not_offered": "the desk does not price rolls for this structure",
                     "not_allowed": "a roll is above your approval level"}
UNPRICED_WORDS = {"chain_budget": "data cap for this run", "not_requested": "not asked this run",
                  "chain_not_served": "chain not served",
                  "criteria_missing": "set up your criteria first: say \"set up criteria\"",
                  "config_unacknowledged": "a changed desk file waits for your tap",
                  "positions_quarantined": "your positions file needs a fix",
                  "group_quarantined": "this position needs a fix in your positions file",
                  "dividend_unknown": "a dividend yield is missing: say \"update the calendar\""}
_CLOCK_RE = re.compile(r"\b[0-9]{2}:[0-9]{2}\b")
LAYER2_TEXT = ("AEGIS %s · Desk degraded · %s UTC\n"
               "The desk could not build this message or its schedule. Say \"status\"; if nothing answers, the desk "
               "is stopped.\n"
               "Next certain: unknown · say \"status\"")
"""The layer-2 crash message: two ``%s`` fields (the kind word and ``HH:MM`` UTC), no other dependency."""


class Text:
    """Collects the number strings a message prints: ``n()`` returns its argument and records it."""

    def __init__(self) -> None:
        self.emitted: List[str] = []

    def n(self, value: Any) -> str:
        text = str(value)
        if text not in self.emitted:
            self.emitted.append(text)
        return text

    def money(self, value: Any, signed: bool = False) -> str:
        amount = _dec(value)
        if amount is None:
            return "n/a"
        body = "{:,.2f}".format(abs(amount))
        sign = ("+" if amount >= 0 else "-") if signed else ("-" if amount < 0 else "")
        return self.n(sign + "$" + body)


def _dec(value: Any) -> Optional[Decimal]:
    if value is None:
        return None
    try:
        return Decimal(str(value).replace(",", ""))
    except InvalidOperation:
        return None


def strike_text(value: Any) -> str:
    amount = _dec(value)
    if amount is None:
        return str(value)
    text = format(amount.normalize(), "f")
    return text if "." not in text else text.rstrip("0").rstrip(".")


def price_text(value: Any) -> str:
    amount = _dec(value)
    return str(value) if amount is None else "%.2f" % amount


def capitalised(text: str) -> str:
    return text[:1].upper() + text[1:]


def _date(iso: Any) -> Optional[datetime.date]:
    try:
        return datetime.date.fromisoformat(str(iso))
    except ValueError:
        return None


def day_words(iso: Any, today: Optional[datetime.date] = None, weekday: bool = False) -> str:
    """``Nov 20``, ``Fri Nov 20``, and ``Mar 19, 2027`` when the year is not today's (lint: a month-day date)."""
    day = _date(iso)
    if day is None:
        return str(iso)
    text = "%s %d" % (day.strftime("%b"), day.day)
    if weekday:
        text = day.strftime("%a ") + text
    if today is not None and day.year != today.year:
        text += ", %d" % day.year
    return text


def fit(line: str, limit: int = MAX_LINE_CHARS) -> str:
    """A card line within ``limit`` characters: trailing `` · `` parts go first, the first part always stays."""
    while len(line) > limit and DOT in line:
        line = line.rsplit(DOT, 1)[0]
    return line


# ---------------------------------------------------------------------------------------------------------------
# Legs


def _quantity(leg: Mapping[str, Any]) -> Decimal:
    return _dec(leg.get("open_quantity")) or Decimal(0)


def is_option(leg: Mapping[str, Any]) -> bool:
    return leg.get("instrument_type") == "option"


def is_call(leg: Mapping[str, Any]) -> bool:
    return str(leg.get("right") or "").upper().startswith("C")


def leg_name(t: Text, leg: Mapping[str, Any], today: datetime.date) -> str:
    """``WMT Nov 20 105C``; ``WMT shares`` for stock."""
    symbol = leg.get("underlying") or "?"
    if not is_option(leg):
        return "%s shares" % symbol
    return "%s %s %s%s" % (symbol, day_words(leg.get("expiry")), t.n(strike_text(leg.get("strike"))),
                           "C" if is_call(leg) else "P")


def leg_order(t: Text, leg: Mapping[str, Any], closing: bool, today: datetime.date, buy_back: bool = False) -> str:
    """``buy 2 WMT Nov 20 105C`` (closing a short), ``sell your 1 SPY Dec 18 620P`` (closing a long),
    ``sell 2 WMT Jan 15 115C`` / ``buy 1 SPY Mar 19 610P`` (opening)."""
    quantity = _quantity(leg)
    count = t.n(strike_text(abs(quantity)))
    short = quantity < 0
    if closing:
        verb = ("buy back" if buy_back else "buy") if short else "sell your"
    else:
        verb = "sell" if short else "buy"
    return "%s %s %s" % (verb, count, leg_name(t, leg, today))


def outcome_words(t: Text, leg: Mapping[str, Any], today: datetime.date, spot: Any = None,
                  with_spot: bool = False) -> str:
    """What the leg does at its expiry if nothing is done, as the two-row Do nothing / Roll pair prints it."""
    symbol = leg.get("underlying") or "?"
    strike = t.n(strike_text(leg.get("strike")))
    when = day_words(leg.get("expiry"), today)
    now = " (now %s)" % t.n(price_text(spot)) if with_spot and spot is not None else ""
    if _quantity(leg) < 0:
        if is_call(leg):
            return "called at %s on %s if %s is at or above %s%s" % (strike, when, symbol, strike, now)
        return "assigned at %s on %s if %s is at or below %s%s" % (strike, when, symbol, strike, now)
    if is_call(leg):
        return "the right to buy %s at %s until %s" % (symbol, strike, when)
    return "protected at %s until %s" % (strike, when)


def short_options(legs: Iterable[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    return [leg for leg in legs if is_option(leg) and _quantity(leg) < 0]


def long_options(legs: Iterable[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    return [leg for leg in legs if is_option(leg) and _quantity(leg) > 0]


def close_legs(decision: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    """The legs a CLOSE card names: the whole group for a close rule, an exit signal or a vertical; the short
    option on a short expiry close; the long option in the money on a long expiry close."""
    legs = list((decision.get("card") or {}).get("legs") or ())
    reason = decision["reason"]
    if reason in ("rule_close", "exit_signal_close", "exit_signal_decide") or \
            str(decision.get("structure") or "").startswith("vertical"):
        return legs
    options = [leg for leg in legs if is_option(leg)]
    if reason == "long_expiry_close":
        return [leg for leg in long_options(options) if leg.get("itm")] or long_options(options) or options
    if reason in ("expiry_close", "no_roll_close"):
        return short_options(options) or options
    return options


# ---------------------------------------------------------------------------------------------------------------
# Cards


def card_title(decision: Mapping[str, Any]) -> str:
    structure = str(decision.get("structure"))
    return "%s %s" % (decision.get("underlying") or decision["trade_id"], STRUCTURE_WORDS.get(structure, structure))


def deadline_words(decision: Mapping[str, Any], today: datetime.date, mode: str) -> str:
    """``sell by 16:00 ET today`` / ``act by 16:00 ET today`` / ``by Fri Nov 20``; empty when not forced."""
    if not decision.get("forced"):
        return ""
    verb = "act by"
    if mode == "recommend" and decision["action"] == "CLOSE":
        legs = close_legs(decision)
        if legs and all(_quantity(leg) > 0 for leg in legs):
            verb = "sell by"
        elif legs and all(_quantity(leg) < 0 for leg in legs):
            verb = "buy back by"
    elif mode == "recommend" and decision["action"] in ("ROLL", "LET_ASSIGN", "LET_EXERCISE", "HOLD"):
        verb = "by"
    act_by = _date(decision.get("act_by"))
    if act_by is None:
        return "%s the close" % verb
    if act_by == today:
        return "%s 16:00 ET today" % verb
    return "%s %s" % (verb, day_words(decision.get("act_by"), today, weekday=True))


def roll_count_words(t: Text, decision: Mapping[str, Any]) -> str:
    counts = (decision.get("card") or {}).get("roll_counts") or {}
    total = counts.get("total")
    if not total:
        return ""
    passed = counts.get("passed") or 0
    if passed == 0:
        return "%s rolls checked, none passes" % t.n(total)
    verb = "passes" if passed == 1 else "pass"
    return "%s of %s rolls %s" % (t.n(passed), t.n(total), verb)


def why_line(t: Text, decision: Mapping[str, Any], mode: str = "recommend") -> str:
    """``Why: your DTE21 fired (13 trading days left) · Thin: 1 of 20 rolls passes, and only just``."""
    rules = list(decision.get("rule_ids") or ())
    reason = decision["reason"]
    parts: List[str] = []
    if reason in EXPIRY_REASONS:
        parts.append(WHY_WORDS[reason])
    if rules:
        fired = "your %s fired" % ", ".join(rules)
        days = decision.get("trading_days_left")
        if isinstance(days, int) and reason not in EXPIRY_REASONS:
            fired += " (%s trading days left)" % t.n(days)
        parts.append(fired)
    elif reason not in EXPIRY_REASONS:
        parts.append(WHY_WORDS.get(reason, reason))
    status = decision.get("roll_status")
    counted = roll_count_words(t, decision)
    if decision["action"] == "ROLL" and counted:
        thin = decision.get("thin") and mode == "recommend"
        parts.append(("Thin: %s, and only just" % counted) if thin else counted + " your criteria")
    elif status == "none_passed" and counted:
        parts.append(counted)
    elif status in ROLL_STATUS_WORDS and reason not in ("rule_close", "exit_signal_close", "exit_signal_decide"):
        parts.append(decision.get("roll_reason") or ROLL_STATUS_WORDS[status])
    return "Why: " + DOT.join(parts)


def replies(number: int, decision: Mapping[str, Any], mode: str) -> str:
    action = decision["action"]
    if mode != "recommend":
        chips = [("d", "alert set"), ("s", "not now"), ("c", "choices")]
    elif action in ("LET_ASSIGN", "LET_EXERCISE"):
        chips = [("d", "ok"), ("c", "choices")]
    elif action == "HOLD":
        chips = [("d", "alert set"), ("s", "skip"), ("c", "choices")]
    else:
        chips = [("d", "did it"), ("s", "skip"), ("c", "choices")]
    if decision.get("forced"):
        chips = [(letter, "let it happen (asks your tap)" if letter == "s" else words) for letter, words in chips]
    return "   " + DOT.join("%d%s %s" % (number, letter, words) for letter, words in chips)


def do_nothing_words(t: Text, decision: Mapping[str, Any], today: datetime.date) -> str:
    """What happens if you do nothing, from the legs: assignment or exercise at the close inside the force window,
    else the payoff of the held leg and the group's max profit."""
    card = decision.get("card") or {}
    legs = card.get("legs") or ()
    reason = decision["reason"]
    if reason in ("long_expiry_close", "long_exercise_ok", "expiry_hedge_roll"):
        for leg in long_options(legs):
            strike = t.n(strike_text(leg.get("strike")))
            words = "sells" if not is_call(leg) else "buys"
            shares = "%s of your %s shares" % (t.n(strike_text(abs(_quantity(leg)) * 100)), leg.get("underlying")) \
                if not is_call(leg) else "%s %s shares" % (t.n(strike_text(abs(_quantity(leg)) * 100)),
                                                           leg.get("underlying"))
            return "automatic exercise at the close %s %s at %s" % (words, shares, strike)
    if reason in EXPIRY_REASONS:
        for leg in short_options(legs):
            strike = t.n(strike_text(leg.get("strike")))
            if is_call(leg):
                return "if %s closes at or above %s, your shares can be called at %s after the close" % (
                    leg.get("underlying"), strike, strike)
            return "if %s closes at or below %s, you can be assigned the shares at %s after the close" % (
                leg.get("underlying"), strike, strike)
    parts = []
    shorts = short_options(legs)
    longs = long_options(legs)
    held = (shorts or longs or [None])[0]
    if held is not None:
        parts.append(outcome_words(t, held, today, card.get("spot"), with_spot=bool(shorts)))
    if card.get("max_profit"):
        parts.append("max profit %s" % t.money(card["max_profit"]))
    return DOT.join(parts)


def roll_lines(t: Text, decision: Mapping[str, Any], today: datetime.date) -> List[str]:
    card = decision.get("card") or {}
    roll = card.get("roll") or {}
    held, new = roll.get("held") or {}, roll.get("new") or {}
    lines: List[str] = []
    if held and new:
        joiner = " and " if _quantity(held) < 0 else ", "
        lines.append("   %s%s%s as one order" % (capitalised(leg_order(t, held, True, today)), joiner,
                                                 leg_order(t, new, False, today)))
    net = decision["roll"]["net_text"] if decision.get("roll") else ""
    kind, _, amount = net.partition(" ")
    total = roll.get("net_total")
    money = " (%s)" % t.money(abs(_dec(total) or 0)) if total is not None else ""
    quotes = " at %s quotes" % t.n(roll.get("quotes_et") or card["quotes_et"]) if (roll.get("quotes_et") or
                                                                                  card.get("quotes_et")) else ""
    walk = decision.get("walk_away")
    if walk:
        floor = _dec(walk["net"]) or Decimal(0)
        level = "even" if floor == 0 else ("%s %s" % (t.n("%.2f" % abs(floor)), "credit" if floor > 0 else "debit"))
        walk_words = "walk away below %s (%s)" % (level, walk["words"])
    else:
        walk_words = "your criteria set no price limit"
    lines.append("   Net %s %s%s%s%s%s%sstart at the live mid" % (t.n(amount), kind, money, quotes, DOT, walk_words,
                                                                    DOT))
    lines.append("   " + why_line(t, decision))
    before, after = roll.get("before") or {}, roll.get("after") or {}
    if held:
        text = "Do nothing: " + outcome_words(t, held, today, card.get("spot"), with_spot=_quantity(held) < 0)
        if before.get("max_profit"):
            text += DOT + "max profit %s" % t.money(before["max_profit"])
        lines.append("   " + text)
    if new:
        text = "Roll: " + outcome_words(t, new, today)
        if after.get("max_profit"):
            text += DOT + "max profit %s" % t.money(after["max_profit"])
        if after.get("breakeven"):
            text += DOT + "breakeven %s" % t.n(after["breakeven"])
        lines.append("   " + text)
    return lines


def close_lines(t: Text, decision: Mapping[str, Any], today: datetime.date) -> List[str]:
    legs = close_legs(decision)
    lines: List[str] = []
    if legs:
        orders = []
        for leg in legs:
            side = "bid" if _quantity(leg) > 0 else "ask"
            orders.append("%s at the live %s or better" % (leg_order(t, leg, True, today, buy_back=True), side))
        lines.append("   " + capitalised(", ".join(orders)))
    lines.append("   " + why_line(t, decision))
    words = do_nothing_words(t, decision, today)
    if words:
        lines.append("   Do nothing: " + words)
    return lines


def decide_lines(t: Text, decision: Mapping[str, Any], today: datetime.date) -> List[str]:
    card = decision.get("card") or {}
    lines: List[str] = []
    shorts = short_options(card.get("legs") or ())
    if decision["reason"] in ("expiry_spot_unknown", "expiry_quotes_unusable") and shorts:
        leg = shorts[0]
        symbol = leg.get("underlying")
        expires = "today" if _date(leg.get("expiry")) == today else "on %s" % day_words(leg.get("expiry"), today)
        quote = ""
        if card.get("spot"):
            quote = " (%s%s, grade %s)" % (t.n(card["spot"]), (" at %s ET" % card["spot_et"])
                                           if card.get("spot_et") else "", card.get("spot_grade") or "?")
        stale = "stale" if decision["reason"] == "expiry_spot_unknown" else "usable, the option quotes are not"
        lines.append("   Your %s expires %s; %s quote is %s%s" % (leg_name(t, leg, today), expires, symbol, stale,
                                                                   quote))
        lines.append("   " + capitalised(do_nothing_words(t, decision, today)))
        lines.append("   Check %s in your broker now. To keep the shares: buy back the call at the live ask"
                     % symbol if is_call(leg) else "   Check %s in your broker now" % symbol)
        return lines
    lines.append("   " + why_line(t, decision))
    words = do_nothing_words(t, decision, today)
    if words:
        lines.append("   Do nothing: " + words)
    return lines


def hold_lines(t: Text, decision: Mapping[str, Any]) -> List[str]:
    alert = (decision.get("card") or {}).get("alert") or {}
    lines: List[str] = []
    if alert:
        text = "In your broker: alert at %s %s %s (%s)" % (alert["symbol"], t.n(alert["level"]), alert["direction"],
                                                          alert["words"])
        if alert.get("ask"):
            text += DOT + "buy-back ask now %s" % t.n(price_text(alert["ask"]))
        lines.append("   " + text)
    lines.append("   " + why_line(t, decision))
    return lines


def let_lines(t: Text, decision: Mapping[str, Any], today: datetime.date) -> List[str]:
    lines = []
    words = do_nothing_words(t, decision, today)
    if words:
        lines.append("   " + capitalised(words))
    lines.append("   " + why_line(t, decision))
    return lines


def facts_lines(t: Text, decision: Mapping[str, Any], today: datetime.date) -> List[str]:
    lines = ["   " + why_line(t, decision, "facts_only")]
    words = do_nothing_words(t, decision, today)
    if words:
        lines.append("   Do nothing: " + words)
    return lines


def render_card(t: Text, number: int, decision: Mapping[str, Any], mode: str, today: datetime.date) -> List[str]:
    """One card: the head line, at most five body lines, the replies; every line within MAX_LINE_CHARS."""
    action = decision["action"]
    head = [card_title(decision)]
    if mode == "recommend":
        label = ACTION_LABELS[action]
        if action == "HOLD" and (decision.get("card") or {}).get("alert"):
            label += DOT + "set one alert"
        head.append(label)
    elif decision.get("forced"):
        head.append("decision due")
    deadline = deadline_words(decision, today, mode)
    if deadline:
        head.append(deadline)
    body: List[str]
    if mode != "recommend":
        body = facts_lines(t, decision, today)
    elif action == "ROLL":
        body = roll_lines(t, decision, today)
    elif action == "CLOSE":
        body = close_lines(t, decision, today)
    elif action == "DECIDE":
        body = decide_lines(t, decision, today)
    elif action == "HOLD":
        body = hold_lines(t, decision)
    else:
        body = let_lines(t, decision, today)
    lines = ["#%d  %s" % (number, DOT.join(head))] + body[:MAX_CARD_LINES - 2] + [replies(number, decision, mode)]
    return [fit(line) for line in lines]


def one_line(t: Text, number: int, decision: Mapping[str, Any], mode: str, today: datetime.date) -> str:
    parts = [card_title(decision)]
    if mode == "recommend":
        parts.append(ACTION_LABELS.get(decision["action"], decision["action"]))
    deadline = deadline_words(decision, today, mode)
    if deadline:
        parts.append(deadline)
    parts.append("reply %s for the card" % t.n(number))
    return fit("#%d  %s" % (number, DOT.join(parts)))


def unpriced_line(t: Text, number: Optional[int], decision: Mapping[str, Any]) -> str:
    rules = ", ".join(decision.get("rule_ids") or ()) or "roll review"
    cause = UNPRICED_WORDS.get(decision.get("cause") or "", decision.get("roll_reason") or decision.get("cause") or "")
    text = "%s: your %s fired; rolls not priced (%s)" % (card_title(decision), rules, cause)
    if decision.get("retryable") and number is not None:
        text = "#%d  %s%sreply %dr to retry" % (number, text, DOT, number)
    return fit(text)


# ---------------------------------------------------------------------------------------------------------------
# The message


def card_sort_key(decision: Mapping[str, Any]) -> Tuple[int, str, int, str]:
    return (0 if decision.get("forced") else 1, decision.get("act_by") or "~", URGENCY.get(decision["action"], 9),
            decision["trade_id"])


def header_line(run: str, check_slot: Optional[str], et_now: datetime.datetime, desk_state: str) -> str:
    """``AEGIS PLAN · Tue Nov 3 · 10:22 ET · Desk on`` (a check: ``AEGIS CHECK 14:15 · ...``)."""
    title = RUN_TITLES.get(run) or ("CHECK %s" % (check_slot or et_now.strftime("%H:%M")))
    return "AEGIS %s%s%s%s%s ET%sDesk %s" % (title, DOT, day_words(et_now.date().isoformat(), weekday=True), DOT,
                                            et_now.strftime("%H:%M"), DOT, desk_state)


def book_line(t: Text, book: Mapping[str, Any], to_decide: int, expiry_today: bool) -> str:
    """``2 to decide · open P/L +$4,097.00 (+3.69 % of cost) · closed this year +$425.00``."""
    parts = ["%s to decide" % t.n(to_decide) if to_decide else "nothing to decide"]
    if expiry_today:
        parts.append("expiry today")
    if book.get("open_pl") is not None:
        text = "open P/L %s" % t.money(book["open_pl"], signed=True)
        if book.get("open_pct") is not None:
            text += " (%s %% of cost)" % t.n(book["open_pct"])
        parts.append(text)
    else:
        parts.append("P/L not available this run")
    if book.get("closed_ytd") is not None:
        parts.append("closed this year %s" % t.money(book["closed_ytd"], signed=True))
    return DOT.join(parts)


def book_note_lines(t: Text, notes: Sequence[Mapping[str, Any]], book: Mapping[str, Any]) -> List[str]:
    """``Book: SPY is 26.32 % of the book; your CONC fired``: a portfolio or underlying rule, never a card."""
    out = []
    largest = book.get("largest") or {}
    for note in notes:
        if not note.get("post"):
            continue
        fired = "your %s %s" % (note["rule_id"], "exit signal fired" if note.get("exit_signal") else "fired")
        if note["rule_id"].startswith("CONC") and largest:
            out.append("Book: %s is %s %% of the book; %s" % (largest["symbol"], t.n(largest["pct"]), fired))
        else:
            out.append("Book: " + fired)
    return out


def data_line(t: Text, decisions: Sequence[Mapping[str, Any]]) -> Optional[str]:
    stale = [d for d in decisions if d["action"] == "CHECK_DATA"]
    if not stale:
        return None
    names = ", ".join(d.get("underlying") or d["trade_id"] for d in stale)
    fixes = [d for d in stale if d["reason"] == "group_quarantined"]
    if fixes and len(fixes) == len(stale):
        return "Data: %s not checked (positions rows disagree: say \"positions check\")" % names
    return "Data: no call on %s: quotes not usable; your broker alerts still stand" % names


def render(payload: Mapping[str, Any], numbers: Mapping[str, int], *, run: str, et_now: datetime.datetime,
           status_line: str, desk_state: str = "on", check_slot: Optional[str] = None,
           max_lines: int = MAX_LINES, lead: Sequence[str] = ()) -> Tuple[str, List[str]]:
    """``(text, emitted)`` of one Plan or check. ``numbers`` maps a trade id to its card number. A check with
    nothing new still prints its header and status line: the caller decides whether a check posts. ``lead`` lines
    (the missed-run line, a degraded-input line) follow the header; their numbers are the caller's to record."""
    t = Text()
    if run == "check" and check_slot:
        t.n(check_slot)                          # the slot's clock in the header, from the manifest
    mode = payload.get("mode", "facts_only")
    today = et_now.date()
    decisions = list(payload.get("decisions") or ())
    cards = sorted((d for d in decisions if d["action"] in CARD_ACTIONS), key=card_sort_key)
    forced = [d for d in cards if d.get("forced")]
    others = [d for d in cards if not d.get("forced")]
    unpriced = [d for d in decisions if d["action"] == "UNPRICED"]
    on_track = [d for d in decisions if d["action"] == "ON_TRACK"]
    book = payload.get("book") or {}
    expiry_today = any(_date(d.get("act_by")) == today for d in forced)

    head = [header_line(run, check_slot, et_now, desk_state)] + list(lead) + [
        book_line(t, book, len(cards), expiry_today)]
    if payload.get("setup_line"):
        head.append(payload["setup_line"])
    head.extend(book_note_lines(t, payload.get("book_notes") or (), book))
    data = data_line(t, decisions)
    if data:
        head.append(data)
    tail = [status_line] + ([CLOSING_LINE] if run == "plan" else [])
    for clock in _CLOCK_RE.findall(status_line):
        t.n(clock)                               # the schedule's slots, from the manifest

    blocks: List[List[str]] = [render_card(t, numbers[d["trade_id"]], d, mode, today) for d in forced]
    used = len(head) + len(tail) + sum(len(block) for block in blocks)
    rest: List[List[str]] = []
    single_floor = 1 if (unpriced or on_track) else 0
    for index, decision in enumerate(others):
        number = numbers[decision["trade_id"]]
        full = render_card(Text(), number, decision, mode, today)
        reserved = len(others) - index - 1 + single_floor   # one line each for what comes after
        if used + len(full) + reserved <= max_lines:
            rest.append(render_card(t, number, decision, mode, today))
            used += len(full)
        else:
            rest.append([one_line(t, number, decision, mode, today)])
            used += 1
    singles = [unpriced_line(t, numbers.get(d["trade_id"]), d) for d in unpriced]
    if on_track:
        singles.append("On track: " + ", ".join(card_title(d) for d in on_track))
    if singles and used + len(singles) > max_lines:
        count = len(unpriced) + len(on_track)
        singles = ["Also: %s position%s with no card%sreply \"book\"" % (t.n(count), "" if count == 1 else "s", DOT)]

    lines = list(head)
    for block in blocks + rest:
        lines.append("")
        lines.extend(block)
    if singles:
        lines.append("")
        lines.extend(singles)
    lines.extend(tail)
    return "\n".join(lines), t.emitted


def status_line(next_name: str, deadline_et: datetime.datetime, prefix: Sequence[str] = (),
                suffix: Sequence[str] = ()) -> str:
    """``[prefix · ]Next certain: <name> · no message by <Ddd HH:MM> ET means stopped[ · suffix]``."""
    core = "Next certain: %s%sno message by %s ET means stopped" % (next_name, DOT, deadline_et.strftime("%a %H:%M"))
    return DOT.join(list(prefix) + [core] + list(suffix))


def numbers_needed(payload: Mapping[str, Any]) -> List[str]:
    """The trade ids that get a card number: every card, and every retryable unpriced line."""
    out = []
    for decision in payload.get("decisions") or ():
        if decision["action"] in CARD_ACTIONS or (decision["action"] == "UNPRICED" and decision.get("retryable")):
            out.append(decision["trade_id"])
    return out


def identity_key(decision: Mapping[str, Any]) -> str:
    """A card keeps its number while this holds: the action and its reason."""
    return "%s/%s" % (decision["action"], decision["reason"])


def ensure_numbers(existing: Mapping[str, Any], wanted: Iterable[str], identities: Mapping[str, str]
                   ) -> Tuple[Dict[str, int], Dict[str, Any]]:
    """Card numbers are never reused: a trade keeps its number while its identity (action and reason) holds, and a
    new identity takes the next number. Returns ``(numbers, new_state)``."""
    state: Dict[str, Any] = {"next": int(existing.get("next") or 1), "cards": dict(existing.get("cards") or {})}
    numbers: Dict[str, int] = {}
    seen: Set[str] = set()
    for trade_id in wanted:
        if trade_id in seen:
            continue
        seen.add(trade_id)
        known = state["cards"].get(trade_id)
        if known and known.get("identity") == identities.get(trade_id):
            numbers[trade_id] = int(known["number"])
            continue
        number = state["next"]
        state["next"] = number + 1
        state["cards"][trade_id] = {"number": number, "identity": identities.get(trade_id)}
        numbers[trade_id] = number
    return numbers, state


# ---------------------------------------------------------------------------------------------------------------
# The Close's broker alerts (2.1 section 4.7)

Key = Tuple[str, str, str]
"""(trade id, rule id, leg: OCC symbol or underlying)."""


class Level(NamedTuple):
    text: str                                    # "WMT at or below 92.00 (your stop)", as trigger_levels printed it
    level: str                                   # the level string, compared as text: no arithmetic here
    near: bool


class AlertDiff(NamedTuple):
    new: List[Level]
    changed: List[Tuple[Level, Level]]
    removed: List[Tuple[Level, str]]             # (level, the proven cause in words)
    standing: Dict[Key, Level]                   # written into tonight's Close record
    first: bool = False                          # no standing set yet: tonight lists every level as new


def alert_diff(previous: Optional[Mapping[Key, Level]], tonight: Mapping[Key, Level],
               closed_legs: Mapping[str, str], retired_rules: FrozenSet[Tuple[str, str]],
               files_ok: bool) -> AlertDiff:
    """previous: the standing set from the last Close record (None: print everything as new).
    closed_legs: leg -> cause words, for legs closed or rolled in the saved positions.csv since that record.
    retired_rules: (trade id, rule id) no longer adopted. files_ok False: no Remove line tonight. A level missing
    from tonight's list for any other reason (out of the near window, crossed, unknown) stays standing."""
    previous_missing = previous is None
    previous = dict(previous or {})
    new = [lv for k, lv in tonight.items() if k not in previous]
    changed = [(previous[k], lv) for k, lv in tonight.items() if k in previous and previous[k].level != lv.level]
    removed: List[Tuple[Level, str]] = []
    standing: Dict[Key, Level] = {}
    for k, lv in previous.items():
        if k in tonight:
            continue
        trade_id, rule_id, leg = k
        if files_ok and leg in closed_legs:
            removed.append((lv, closed_legs[leg]))
        elif files_ok and (trade_id, rule_id) in retired_rules:
            removed.append((lv, "rule %s retired" % rule_id))
        else:
            standing[k] = lv
    standing.update(tonight)
    return AlertDiff(new, changed, removed, standing, previous_missing)


def alert_lines(t: Text, diff: AlertDiff) -> List[str]:
    """``New broker alerts:`` and one level per line under it (the first Close: :data:`FIRST_ALERTS_HEAD`), with
    its Remove and changed lines, or ``Broker alerts: no change (3 standing; say "alerts")``.
    The level texts are trigger_levels' own, so their numbers are recorded as emitted."""
    unchanged = len(diff.standing) - len(diff.new) - len(diff.changed)
    if not (diff.new or diff.changed or diff.removed):
        return ["Broker alerts: no change (%s standing; say \"alerts\")" % t.n(len(diff.standing))]
    lines: List[str] = []
    for level in [lv for lv in diff.new] + [after for _before, after in diff.changed] + \
            [lv for lv, _cause in diff.removed] + [before for before, _after in diff.changed]:
        for token in _numbers_in(level.text):
            t.n(token)
    if diff.first and diff.new:
        lines.append(FIRST_ALERTS_HEAD)
    else:
        lines.append("New broker alerts:" if diff.new else "Broker alerts:")
    lines.extend("   " + level.text for level in diff.new)
    for before, after in diff.changed:
        lines.append("   Change: %s, was %s" % (after.text, before.level))
    for level, cause in diff.removed:
        lines.append("   Remove: %s%s%s" % (level.text, DOT, cause))
    if unchanged > 0:
        lines.append("   %s standing, unchanged" % t.n(unchanged))
    return lines


def _numbers_in(text: str) -> List[str]:
    out, current = [], ""
    for char in text + " ":
        if char.isdigit() or (char == "." and current):
            current += char
        else:
            if current:
                out.append(current.rstrip("."))
            current = ""
    return out


# ---------------------------------------------------------------------------------------------------------------
# Crash fallbacks (2.1 section E3)


def fallback_message(kind: str, error_name: str, open_numbers: Sequence[int], *, et_now: datetime.datetime,
                     status: str) -> str:
    """Layer 1: the header, one line naming the failure and the open cards, the status line. Reads nothing."""
    title = KIND_WORD.get(kind, "PLAN")
    header = "AEGIS %s%s%s%s%s ET%sDesk degraded" % (title, DOT, day_words(et_now.date().isoformat(), weekday=True),
                                                   DOT, et_now.strftime("%H:%M"), DOT)
    word = {"plan": "Plan", "check": "check", "close": "Close", "weekly": "Weekly"}.get(kind, "message")
    body = "The %s could not be built (%s in compose)." % (word, error_name)
    if open_numbers:
        body += " Open cards: %s (reply a number to see one)." % ", ".join("#%d" % n for n in open_numbers)
    body += " Say \"status\"."
    return "\n".join([header, body, status])


def layer2_message(kind: str, utc_now: datetime.datetime) -> str:
    return LAYER2_TEXT % (KIND_WORD.get(kind, "PLAN"), utc_now.strftime("%H:%M"))


# ---------------------------------------------------------------------------------------------------------------
# Facts shared by the renderers


def book_facts(document: Mapping[str, Any]) -> Dict[str, Any]:
    """The book line's facts from a book document (``book --snapshot`` or the decisions tool's book): open P/L at
    mid, its share of the cost of the groups with usable data, closed this year, the largest concentration."""
    portfolio = document.get("portfolio") or {}
    open_pl = _dec(portfolio.get("unrealized_pl_mid"))
    cost = sum((abs(_dec(group.get("net_cost")) or Decimal(0)) for group in document.get("groups") or ()
                if group.get("data_quality") == "ok"), Decimal(0))
    pct = None
    if open_pl is not None and cost:
        pct = (open_pl / cost * 100).quantize(Decimal("0.01"))
    shares = ((portfolio.get("concentration") or {}).get("by_underlying") or {})
    largest = None
    if shares:
        symbol = max(sorted(shares), key=lambda key: _dec(shares[key]) or Decimal(0))
        largest = {"symbol": symbol, "pct": str(shares[symbol])}
    return {"open_pl": None if portfolio.get("unrealized_pl_mid") is None else str(portfolio["unrealized_pl_mid"]),
            "open_pct": None if pct is None else ("+" if pct >= 0 else "") + str(pct),
            "closed_ytd": None if portfolio.get("realized_pl_ytd") is None else str(portfolio["realized_pl_ytd"]),
            "largest": largest}


def levels_from_trigger_payload(payload: Mapping[str, Any]) -> Dict[Key, Level]:
    """Tonight's broker-alert levels from ``trigger_levels --json``: every line with a level that can still fire
    (resting-eligible or alert level), keyed by (trade id, rule id, underlying). The text is built here from the
    level string, never copied from the sheet."""
    out: Dict[Key, Level] = {}
    for group in payload.get("groups") or ():
        subject = group.get("underlying") or "?"
        trade = group.get("trade_id") or group.get("group_id") or "?"
        for line in group.get("lines") or ():
            level = line.get("level")
            if line.get("status") not in ("resting_eligible", "alert_level") or not isinstance(level, str):
                continue
            rule = line.get("rule_id") or "?"
            what = "%s option" % subject if line.get("kind") in ("option_price", "spread_price") else subject
            out[(trade, rule, subject)] = Level("%s at %s (your %s)" % (what, level, rule), level, True)
    return out


# ---------------------------------------------------------------------------------------------------------------
# The Close and the Weekly


def open_card_line(t: Text, open_cards: Sequence[Mapping[str, Any]]) -> str:
    """``Still open: #41 WMT covered call ROLL · did you do it? 41d · or 41s`` / ``Still open: none``."""
    if not open_cards:
        return "Still open: none"
    first = open_cards[0]
    text = "Still open: #%d %s" % (first["number"], first.get("title") or "")
    if first.get("label"):
        text += " " + first["label"]
    text += "%sdid you do it? %dd%sor %ds" % (DOT, first["number"], DOT, first["number"])
    if len(open_cards) > 1:
        text += DOT + "also %s" % ", ".join("#%d" % card["number"] for card in open_cards[1:])
    return fit(text, 200)


def replies_line(t: Text, replies: Sequence[Tuple[int, str, bool]]) -> str:
    """``Your replies today: #41 done · #42 skipped (undo 42u)``: ``replies`` holds (number, words, undoable)."""
    parts = []
    for number, words, undoable in replies:
        text = "#%d %s" % (number, words)
        if undoable:
            text += " (undo %du)" % number
        parts.append(text)
    return fit("Your replies today: " + DOT.join(parts), 200)


def ran_today_line(ran: Sequence[Tuple[str, str]], missed: Sequence[str]) -> str:
    """``Ran today: Plan 10:22 · 11:45 quiet · 14:15 quiet · none missed``. ``ran`` holds (label, words)."""
    parts = ["%s %s" % (label, words) for label, words in ran]
    parts.append("none missed" if not missed else "missed %s" % ", ".join(missed))
    return "Ran today: " + DOT.join(parts)


def render_close(*, et_now: datetime.datetime, book: Optional[Mapping[str, Any]],
                 open_cards: Sequence[Mapping[str, Any]], diff: Optional[AlertDiff], ran: Sequence[Tuple[str, str]],
                 missed: Sequence[str], status_line: str, lead: Optional[str] = None, desk_state: str = "on",
                 notes: Sequence[str] = (), replies: Sequence[Tuple[int, str, bool]] = ()) -> Tuple[str, List[str]]:
    """``(text, emitted)`` of the Close: header, P/L, still open, broker alerts, runs today, status line. ``book``
    None (the snapshot failed) prints the degraded P/L line; ``diff`` None prints the not-refreshed alert line."""
    t = Text()
    for clock in _CLOCK_RE.findall(status_line + " " + " ".join("%s %s" % pair for pair in ran) + " " +
                                   " ".join(missed)):
        t.n(clock)
    lines = [header_line("close", None, et_now, desk_state)]
    if lead:
        lines.append(lead)
    if book is None:
        lines.append("P/L not available this run (book failed)")
    else:
        text = "Open P/L %s" % t.money(book.get("open_pl"), signed=True) if book.get("open_pl") is not None \
            else "Open P/L not available"
        if book.get("open_pct") is not None:
            text += " (%s %% of cost)" % t.n(book["open_pct"])
        if book.get("closed_ytd") is not None:
            text += DOT + "closed this year %s" % t.money(book["closed_ytd"], signed=True)
        lines.append(text)
    lines.append(open_card_line(t, open_cards))
    if replies:
        lines.append(replies_line(t, replies))
    if diff is None:
        lines.append("Broker alerts: not refreshed tonight (your standing ones still apply)")
    else:
        lines.extend(alert_lines(t, diff))
    lines.extend(notes)
    lines.append(ran_today_line(ran, missed))
    lines.append(status_line)
    return "\n".join(lines), t.emitted


def render_weekly(*, et_now: datetime.datetime, book: Optional[Mapping[str, Any]],
                  open_cards: Sequence[Mapping[str, Any]], runs: Tuple[int, int], reconciled: Optional[bool],
                  status_line: str, desk_state: str = "on") -> Tuple[str, List[str]]:
    """``(text, emitted)`` of the Weekly: header, P/L, the week's runs, positions reconciled, open cards, status."""
    t = Text()
    for clock in _CLOCK_RE.findall(status_line):
        t.n(clock)
    lines = [header_line("weekly", None, et_now, desk_state)]
    if book is not None and book.get("open_pl") is not None:
        lines.append("Open P/L %s%sclosed this year %s" % (t.money(book["open_pl"], signed=True), DOT,
                                                         t.money(book.get("closed_ytd"), signed=True)))
    ran, expected = runs
    lines.append("This week: %s of %s runs" % (t.n(ran), t.n(expected)))
    if reconciled is None:
        lines.append("Positions not reconciled this week (the check did not run)")
    else:
        lines.append("Positions reconciled with your file" if reconciled else
                     "Positions: edits are waiting in your file (say \"positions check\")")
    lines.append(open_card_line(t, open_cards))
    lines.append(status_line)
    return "\n".join(lines), t.emitted


def missed_lead(t: Text, missed: Sequence[Tuple[str, datetime.datetime]]) -> Optional[str]:
    """``Desk was off: 6 runs missed (Wed 14:15 to Thu Close)``; ``missed`` holds (name, ET instant) in order."""
    if not missed:
        return None
    first, last = missed[0], missed[-1]
    span = "%s %s" % (first[1].strftime("%a"), first[0]) if len(missed) == 1 else "%s %s to %s %s" % (
        first[1].strftime("%a"), first[0], last[1].strftime("%a"), last[0])
    for clock in _CLOCK_RE.findall(span):
        t.n(clock)
    return "Desk was off: %s run%s missed (%s)" % (t.n(len(missed)), "" if len(missed) == 1 else "s", span)


def render_status(*, et_now: datetime.datetime, last_run: Optional[Tuple[str, str, str]],
                  today: Sequence[Tuple[str, str]], week: Tuple[int, int], open_numbers: Sequence[int],
                  status_line: str, desk_state: str = "on") -> Tuple[str, List[str]]:
    """``(text, emitted)`` of the on-demand status block (``desk_status.py``). ``last_run`` is (name, started HH:MM,
    posted | quiet); ``today`` holds (label, words) per slot in time order; ``week`` is (ran, expected)."""
    t = Text()
    for clock in _CLOCK_RE.findall(status_line + " " + " ".join("%s %s" % pair for pair in today) + " " +
                                   (" ".join(last_run) if last_run else "")):
        t.n(clock)
    lines = [header_line("status", None, et_now, desk_state)]
    if last_run is None:
        lines.append("No run recorded yet.")
    else:
        lines.append("%s. Last run: %s (started %s, %s)." % ("Running" if desk_state == "on" else "Behind schedule",
                                                           last_run[0], last_run[1], last_run[2]))
    if today:
        lines.append("Today: " + DOT.join("%s %s" % pair for pair in today))
    ran, expected = week
    cards_words = ", ".join("#%d" % number for number in open_numbers) or "none"
    lines.append("This week: %s of %s runs%sopen cards: %s" % (t.n(ran), t.n(expected), DOT, cards_words))
    lines.append(status_line)
    return "\n".join(lines), t.emitted
