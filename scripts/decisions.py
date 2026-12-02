#!/usr/bin/env python3
"""decisions.py: one decision per held group, from your fired rules and the roll analysis, deadlines first.

Usage::

    python3 scripts/decisions.py [--run plan|check|close] [--no-rolls] [--fixture-set NAME] [--json] [--schema]
        [--timeout S] [--desk-root DIR] [--offline] [--now ISO-8601-UTC]

Builds the book from quotes (``book.load_book``, the path ``exit_check.py`` uses), evaluates the adopted rulebook
against it with the recorded rule state (read, never written), joins every fired rule id with the rulebook (its
verdict, plan and the metrics of its conditions) and decides one action per group through the table of
``aegis_desk.recommend`` (docs/RECOMMEND.md). Portfolio- and underlying-scope rules become Book lines, never a card.

Rolls are priced only where the table reads them (``recommend.needs_roll``), whole groups only, deadlines first, at
most ``quote_cache.PER_RUN_MAX_CHAINS`` chains a run (``recommend.budget_plan``): each funded group runs
``roll_analysis.py --trade`` in-process, and its envelope is mapped by ``recommend.roll_result_from_envelope``. A
priced answer holds for the ET day in ``state/recs/priced.json`` (the one file this tool writes, under the desk lock)
until the group's fired rules change or its stock moves more than 2 % from the priced spot. ``--no-rolls`` prices
nothing: every roll is "not priced", which the table never reads as "none passed".

Recommendations are off until both hold: ``[recommend] enabled = true`` in ``structuring.toml`` and the
``recommend-v1`` entry in ``desk.toml``'s ``disclosures_acknowledged``. Off, the same decisions are emitted with
``mode = "facts_only"`` and no action word in the text; enabled without the acknowledgement adds the one setup line.

The desk never places, modifies or cancels orders: every decision is advice you act on in your brokerage account.

Exit codes: 10 a decision needs you (an action other than ON_TRACK, CHECK_DATA and UNPRICED, or any forced card); 20
the book could not be built or a group's data is unusable and nothing needs you; 0 otherwise; 1 a desk file that
cannot be used; 2 usage. ``--json`` payload: as ``--schema`` describes.
"""

from __future__ import annotations

from aegis_desk import contract

contract.python_floor_check(tool="decisions")

import contextlib  # noqa: E402
import dataclasses  # noqa: E402
import datetime  # noqa: E402
import io  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import sys  # noqa: E402
from decimal import Decimal, InvalidOperation  # noqa: E402
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple  # noqa: E402

import exit_check  # noqa: E402
import roll_analysis  # noqa: E402
from aegis_desk import desk_config, desk_paths, exit_rules, market_clock, quote_cache, rule_state, state  # noqa: E402
from aegis_desk import recommend as rec  # noqa: E402
from aegis_desk import structuring, structuring_config, walk_away  # noqa: E402
from aegis_desk.version import release_version  # noqa: E402

TOOL = "decisions"
DESCRIPTION = ("one decision per held group from your fired rules and the roll analysis (ROLL, CLOSE, LET ASSIGN, "
               "HOLD, DECIDE ...), deadlines first; rolls priced only where the table reads them; facts only until "
               "you switch recommendations on")
NETWORK_ACCESS = "GET market data through quote_cache (the book's one quotes batch, then at most four chains a run)"
RUN_KINDS: Tuple[str, ...] = ("plan", "check", "close")
DISCLOSURE_ID = "recommend-v1"
SETUP_LINE = ("Recommendations are switched on in your criteria but the disclosure is not acknowledged: "
              "say 'recommend on'")
SETUP_TEXT = "setup: the playbook is enabled in structuring.toml, its disclosure is not acknowledged in desk.toml"
REPRICE_SPOT_MOVE = Decimal("0.02")
HELD_FIELDS = ("occ", "right", "strike", "expiration", "contracts", "close_side", "mid", "bid", "ask", "as_of",
               "symbol")
SPOT_FIELDS = ("symbol", "mid", "as_of", "grade")
PAYOFF_FIELDS = ("max_profit", "breakeven")
ALERT_STEP = Decimal("0.01")
NEEDS_YOU = frozenset(rec.ACTIONS) - {"ON_TRACK", "CHECK_DATA", "UNPRICED"}
DECISION_SHAPE = {
    "trade_id": "string", "group_id": "string", "underlying": "string | null", "structure": "string | null",
    "action": " | ".join(rec.ACTIONS), "reason": " | ".join(rec.REASONS), "rule_ids": ["rule id"],
    "roll_status": " | ".join(rec.ROLL_STATES), "forced": "boolean", "cause": "string", "retryable": "boolean",
    "roll": "{candidate_id, net_text} | null (ROLL only, as roll_analysis emitted it)",
    "roll_reason": "string | null (the roll tool's own words for not_offered / not_allowed / not_priced)",
    "priced_utc": "ISO-8601 UTC | null (when the roll was priced; earlier today = the day cache)",
    "walk_away": "{net, words, moves_with} | null (from your criteria; ROLL only)", "thin": "boolean | null",
    "act_by": "YYYY-MM-DD | null (the expiry of the leg at risk)", "worst_grade": "A-F | empty",
    "trading_days_left": "integer | null",
    "card": {"legs": [{"occ": "string | null", "underlying": "string", "instrument_type": "option | stock",
                       "right": "CALL | PUT | null", "strike": "string | null", "expiry": "YYYY-MM-DD | null",
                       "open_quantity": "string (signed)", "fresh_bid": "string | null", "fresh_ask": "string | null",
                       "itm": "boolean | null"}],
             "spot": "string | null", "spot_grade": "A-F | null", "spot_et": "HH:MM | null",
             "max_profit": "string | null (the group's, from the book)",
             "roll": "{held, new, net_total, quotes_et, before{max_profit, breakeven}, after{...}} | null (ROLL)",
             "roll_counts": "{passed, total} | null (when rolls were checked)", "quotes_et": "HH:MM | null",
             "alert": "{symbol, level, direction, words, ask} | null (HOLD: the short strike 0.01 beyond)"},
}
OUTPUT: Dict[str, Any] = {
    "run": " | ".join(RUN_KINDS),
    "mode": "recommend | facts_only (recommendations off: no action word in the text)",
    "enabled": "boolean ([recommend] enabled)", "disclosure_acknowledged": "boolean (recommend-v1 in desk.toml)",
    "setup_line": "string | null (enabled without the acknowledgement)",
    "playbook": {"enabled": "boolean", "min_quote_grade": "A-E", "expiry_force_days": "integer",
                 "no_roll_fallback": "hold | close", "exit_signal_action": "close | decide",
                 "max_ideas_per_day": "integer", "watchlist": ["symbol"]},
    "decisions": [DECISION_SHAPE],
    "book": {"open_pl": "string | null (unrealized at mid)", "open_pct": "signed string | null (of the cost of "
             "the groups with usable data)", "closed_ytd": "string | null", "largest": "{symbol, pct} | null"},
    "book_notes": [{"rule_id": "string", "exit_signal": "boolean", "new": "boolean", "post": "boolean"}],
    "budget": {"chains_left": "integer", "chains_used": "integer", "funded": ["trade id"], "skipped": ["trade id"],
               "cached": ["trade id (served from today's day cache)"]},
    "rulebook": {"version": "X.Y.Z", "sha256": "hex"},
    "exit_code": "0 | 10 | 20",
    "message": "string (the text printed)",
    "as_of": "RFC 3339 (the book's instant)",
}


def build_parser(version: str) -> contract.ReadOnlyParser:
    parser = contract.ReadOnlyParser(tool=TOOL, tool_version=version, description=DESCRIPTION)
    parser.add_argument("--run", choices=RUN_KINDS, default="plan",
                        help="the message this run feeds: plan (10:15), check (11:45, 14:15) or close (16:40)")
    parser.add_argument("--no-rolls", action="store_true", help="price no roll: every roll is 'not priced'")
    parser.add_argument("--fixture-set", metavar="NAME", default=None,
                        help="recorded fixture set under <desk-root>/fixtures/alpaca/ (default regular; --offline only)")
    return parser


def fail(args: Any, version: str, now: datetime.datetime, code: str, message: str, exit_code: int) -> int:
    if args.json:
        print(contract.json_dumps(contract.error_envelope(TOOL, version, code, message, contract.status_for(exit_code),
                                                          generated_at=now)))
    else:
        print("error: %s" % message)
    return exit_code


# ---------------------------------------------------------------------------------------------------------------
# Facts


def _dec(value: Any) -> Optional[Decimal]:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def disclosure_acknowledged(cfg: desk_config.DeskConfig) -> bool:
    return any(item == DISCLOSURE_ID or item.startswith(DISCLOSURE_ID + " ")
               for item in cfg.owner.disclosures_acknowledged)


def fired_rules(verdict: exit_rules.GroupVerdict, rules: Mapping[str, exit_rules.Rule]) -> Tuple[rec.FiredRule, ...]:
    out = []
    for result in verdict.fired:
        if result.rule_id not in rules:
            raise exit_check.ToolError("rulebook_join", "fired rule %s is not in the adopted rulebook" % result.rule_id,
                                       contract.EXIT_ERROR)
        rule = rules[result.rule_id]
        out.append(rec.FiredRule(rule.id, rule.plan, rule.verdict,
                                 rec.expiry_mechanics(condition.metric for condition in rule.when)))
    return tuple(out)


def worst_grade(legs: Sequence[Mapping[str, Any]]) -> str:
    grades = [leg.get("quote_grade") for leg in legs]
    if not grades or any(grade not in tuple(rec.GRADES) for grade in grades):
        return ""
    return max(grades, key=rec.GRADES.index)


@dataclasses.dataclass(frozen=True)
class GroupInput:
    facts: rec.GroupFacts
    group_id: str
    underlying: Optional[str]
    spot: Optional[Decimal]
    act_by: Optional[str]


def group_input(verdict: exit_rules.GroupVerdict, document: Mapping[str, Any], rows: Sequence[Any],
                rules: Mapping[str, exit_rules.Rule], playbook: rec.Playbook, pin_band: Decimal) -> GroupInput:
    legs = [leg for leg in document.get("legs") or () if leg.get("group_id") == verdict.group_id
            and leg.get("status") == "open" and _dec(leg.get("open_quantity")) not in (None, Decimal(0))]
    options = [leg for leg in legs if leg.get("instrument_type") == "option"]
    underlying = verdict.underlying
    quote = (document.get("underlyings") or {}).get(underlying or "", {}) or {}
    spot = _dec(quote.get("mark_mid"))
    days = [leg["dte_trading"] for leg in options if isinstance(leg.get("dte_trading"), int)]
    days_left = min(days) if days else None
    short_at_risk = long_itm = unknown = False
    act_by: Optional[str] = None
    for leg in options:
        in_window = isinstance(leg.get("dte_trading"), int) and leg["dte_trading"] <= playbook.expiry_force_days
        short = _dec(leg.get("open_quantity")) < 0
        strike = _dec(leg.get("strike"))
        itm = leg.get("itm")
        if itm is None:
            if in_window:
                unknown = True
                short_at_risk = short_at_risk or short
                long_itm = long_itm or not short
                act_by = act_by or leg.get("expiry")
            continue
        pinned = short and spot is not None and strike is not None and abs(spot - strike) <= pin_band
        if short and (itm or pinned):
            short_at_risk = True
            if in_window:
                act_by = min(filter(None, (act_by, leg.get("expiry"))))
        if not short and itm:
            long_itm = True
            if in_window:
                act_by = min(filter(None, (act_by, leg.get("expiry"))))
    tags = sorted({tag for row in rows if getattr(row, "trade_id", None) == verdict.trade_id
                   and getattr(row, "status", "open") == "open" for tag in row.tags})
    facts = rec.GroupFacts(verdict.trade_id or verdict.group_id, verdict.structure or "custom", worst_grade(legs),
                           bool(verdict.quarantined), fired_rules(verdict, rules), short_at_risk, long_itm, days_left,
                           tuple(tags), at_risk_unknown=unknown)
    return GroupInput(facts, verdict.group_id, underlying, spot, act_by)


def chain_cost(structure: str, criteria: Optional[structuring_config.StructuringConfig], today: datetime.date) -> int:
    """The chains one roll analysis of this structure fetches: the expirations inside its section's dte window
    (standard monthlies, or Fridays with expirations = "weekly"); at least 1, at most the per-run cap."""
    if criteria is None or structure not in structuring.ROLL_SECTIONS:
        return 1
    section = criteria.section(structuring.ROLL_SECTIONS[structure])
    lo, hi = section.dte
    weekly = getattr(section, "expirations", structuring_config.EXPIRATIONS_MONTHLY) == "weekly"
    count = 0
    for offset in range(lo, hi + 1):
        day = today + datetime.timedelta(days=offset)
        if day.weekday() == 4 and (weekly or structuring.third_friday(day) == day):
            count += 1
    return max(1, min(count, quote_cache.PER_RUN_MAX_CHAINS))


# ---------------------------------------------------------------------------------------------------------------
# Rolls: the day cache, the budget, the in-process roll analysis


def priced_path(paths: desk_paths.DeskPaths) -> str:
    return os.path.join(paths.state_dir, "recs", "priced.json")


def load_priced(paths: desk_paths.DeskPaths, et_date: str) -> Dict[str, Any]:
    raw, status = state.read_json(priced_path(paths))
    if status != state.STATUS_OK or not isinstance(raw, dict) or raw.get("et_date") != et_date:
        return {}
    entries = raw.get("entries")
    return dict(entries) if isinstance(entries, dict) else {}


def cache_hit(entry: Optional[Mapping[str, Any]], inputs: GroupInput) -> bool:
    if not entry:
        return False
    if sorted(entry.get("rule_ids") or ()) != sorted(rule.rule_id for rule in inputs.facts.fired):
        return False
    priced_spot, spot = _dec(entry.get("spot")), inputs.spot
    if priced_spot is None or spot is None or priced_spot == 0:
        return priced_spot is None and spot is None
    return abs(spot - priced_spot) / priced_spot <= REPRICE_SPOT_MOVE


def run_roll_analysis(args: Any, trade_id: str) -> Optional[Dict[str, Any]]:
    """roll_analysis.py --trade <id> --json in-process; None when it printed no envelope."""
    argv = ["--trade", trade_id, "--json", "--desk-root", args.desk_root, "--timeout", str(args.timeout)]
    if args.now is not None:
        argv += ["--now", state.format_utc(args.now)]
    if args.offline:
        argv.append("--offline")
    if args.fixture_set is not None:
        argv += ["--fixture-set", args.fixture_set]
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        try:
            roll_analysis.main(argv)
        except SystemExit:
            pass
    try:
        envelope = json.loads(out.getvalue())
    except ValueError:
        return None
    if not isinstance(envelope, dict):
        return None
    if isinstance(envelope.get("error"), dict) and "payload" not in envelope:
        # an UNAVAILABLE printed through the error envelope (criteria_missing, config_unacknowledged, market data
        # refused): a status other than unavailable is the tool failing, which no retry is promised to fix
        error = envelope["error"]
        cause = error.get("code") if envelope.get("status") == contract.STATUS_UNAVAILABLE else "roll_tool_failed"
        return {"payload": {"verdict": "UNAVAILABLE", "cause": cause, "reason": error.get("message")}}
    if "payload" not in envelope:
        return None
    return envelope


def slim(envelope: Mapping[str, Any]) -> Dict[str, Any]:
    """The part of a roll envelope the decision and the card read, kept in the day cache."""
    payload = envelope["payload"]
    keep = {key: payload.get(key) for key in ("verdict", "cause", "reason", "best", "passed", "failed", "unpriced",
                                              "contracts")}
    best = payload.get("best")
    keep["candidates"] = [candidate for candidate in payload.get("candidates") or () if candidate.get("id") == best]
    for key, fields in (("held", HELD_FIELDS), ("spot", SPOT_FIELDS), ("before", PAYOFF_FIELDS),
                        ("after", PAYOFF_FIELDS)):
        if isinstance(payload.get(key), dict):
            keep[key] = {k: payload[key].get(k) for k in fields}
    return {"payload": keep}


# ---------------------------------------------------------------------------------------------------------------
# Output


def walk_away_of(decision: rec.Decision, inputs: GroupInput, criteria: Optional[structuring_config.StructuringConfig],
                 entry: Optional[Mapping[str, Any]]) -> Tuple[Optional[Dict[str, Any]], Optional[bool]]:
    if decision.action != "ROLL" or decision.roll is None or criteria is None:
        return None, None
    sections = {name: _criteria_mapping(criteria, name) for name in ("covered_call", "roll", "collar")}
    payload = (entry or {}).get("payload") or {}
    held = payload.get("held") or {}
    candidate = next(iter(payload.get("candidates") or ()), {})
    new_leg = None
    legs = candidate.get("legs") or ()
    if legs and isinstance(legs[-1], dict):
        new_leg = {"right": (legs[-1].get("right") or "")[:1], "strike": legs[-1].get("strike")}
    old_leg = {"right": (held.get("right") or "")[:1], "strike": held.get("strike")} if held.get("strike") else None
    limit = walk_away.walk_away(inputs.facts.structure, "ROLL", sections, old_leg,
                                new_leg if new_leg and new_leg["strike"] else None, inputs.spot,
                                inputs.underlying or "")
    is_thin = walk_away.thin(decision.roll.net_per_share, inputs.facts.worst_grade, limit)
    if limit is None:
        return None, is_thin
    return {"net": "%.2f" % limit.net, "words": limit.words, "moves_with": limit.moves_with or None}, is_thin


def _criteria_mapping(criteria: structuring_config.StructuringConfig, name: str) -> Dict[str, Any]:
    section = criteria.section(name)
    out = {key: getattr(section, key) for key in structuring_config.SECTION_KEYS[name] if hasattr(section, key)}
    if name == "roll" and getattr(section, "roll_test", None) is not None:
        out["roll_test"] = section.roll_test
    return out


LEG_FIELDS = ("occ", "underlying", "instrument_type", "right", "strike", "expiry", "open_quantity", "fresh_bid",
              "fresh_ask", "itm")


def _text(value: Any) -> Optional[str]:
    return None if value is None else str(value)


def _et_clock(stamp: Any) -> Optional[str]:
    """``HH:MM`` in ET of an ISO-8601 instant as a tool printed it (``2026-11-03T19:31:12+00:00`` or with a space)."""
    if not stamp:
        return None
    try:
        instant = datetime.datetime.fromisoformat(str(stamp).replace(" ", "T").replace("Z", "+00:00"))
    except ValueError:
        return None
    if instant.tzinfo is None:
        return None
    return market_clock.to_et(instant).strftime("%H:%M")


def group_legs(document: Mapping[str, Any], group_id: str) -> List[Dict[str, Any]]:
    return [{key: _text(leg.get(key)) if key not in ("itm",) else leg.get(key) for key in LEG_FIELDS}
            for leg in document.get("legs") or () if leg.get("group_id") == group_id and leg.get("status") == "open"
            and _dec(leg.get("open_quantity")) not in (None, Decimal(0))]


def roll_card(entry: Optional[Mapping[str, Any]], underlying: Optional[str]) -> Tuple[Optional[Dict[str, Any]],
                                                                                    Optional[Dict[str, Any]]]:
    """``(roll, counts)`` for the card from a slimmed roll envelope: the held and the new leg in the book's leg
    shape, the net total, the before / after payoff figures, and how many rolls passed of how many checked."""
    payload = (entry or {}).get("payload") or {}
    counts = None
    if isinstance(payload.get("passed"), int):
        total = sum(payload.get(key) or 0 for key in ("passed", "failed", "unpriced"))
        counts = {"passed": payload["passed"], "total": total}
    held = payload.get("held") or {}
    candidate = next(iter(payload.get("candidates") or ()), None)
    if not held or not candidate:
        return None, counts
    contracts = _dec(held.get("contracts")) or Decimal(0)
    sign = -1 if held.get("close_side") == "ask" else 1
    quantity = str(sign * contracts)
    old = {"occ": held.get("occ"), "underlying": underlying, "instrument_type": "option", "right": held.get("right"),
           "strike": _text(held.get("strike")), "expiry": held.get("expiration"), "open_quantity": quantity}
    legs = [leg for leg in candidate.get("legs") or () if isinstance(leg, dict)]
    new = None
    if legs:
        last = legs[-1]
        new = {"occ": last.get("occ"), "underlying": underlying, "instrument_type": "option",
               "right": last.get("right"), "strike": _text(last.get("strike")),
               "expiry": last.get("expiration") or candidate.get("expiration"), "open_quantity": quantity}
    net_total = candidate.get("net_credit_total") or candidate.get("net_debit_total")
    if candidate.get("net_debit_total") and not candidate.get("net_credit_total"):
        net_total = "-" + str(candidate["net_debit_total"]).lstrip("-")
    roll = {"held": old, "new": new, "net_total": _text(net_total),
            "quotes_et": _et_clock(held.get("as_of") or (legs[-1].get("as_of") if legs else None)),
            "before": dict(payload.get("before") or {}),
            "after": dict(candidate.get("after") or payload.get("after") or {})}
    roll["after"] = {key: _text(roll["after"].get(key)) for key in PAYOFF_FIELDS}
    roll["before"] = {key: _text(roll["before"].get(key)) for key in PAYOFF_FIELDS}
    return roll, counts


def hold_alert(legs: Sequence[Mapping[str, Any]], structure: str) -> Optional[Dict[str, Any]]:
    """The one broker alert a HOLD card names: the short strike 0.01 beyond, the side it would be called or put."""
    shorts = [leg for leg in legs if leg.get("instrument_type") == "option" and (_dec(leg.get("open_quantity")) or 0) < 0
              and _dec(leg.get("strike")) is not None]
    if not shorts:
        return None
    leg = min(shorts, key=lambda item: item.get("expiry") or "")
    strike = _dec(leg["strike"])
    call = str(leg.get("right") or "").upper().startswith("C")
    level = strike + ALERT_STEP if call else strike - ALERT_STEP
    return {"symbol": leg.get("underlying"), "level": "%.2f" % level, "direction": "or above" if call else "or below",
            "words": "your short strike", "ask": _text(leg.get("fresh_ask"))}


def card_facts(item: GroupInput, document: Mapping[str, Any], action: str, entry: Optional[Mapping[str, Any]]
               ) -> Dict[str, Any]:
    """The facts one card prints, every number a string the book or the roll tool printed (cards.py does no
    arithmetic beyond formatting)."""
    legs = group_legs(document, item.group_id)
    group = next((g for g in document.get("groups") or () if g.get("group_id") == item.group_id), {}) or {}
    quote = (document.get("underlyings") or {}).get(item.underlying or "", {}) or {}
    roll, counts = roll_card(entry, item.underlying)
    as_of = next((leg.get("as_of") for leg in document.get("legs") or () if leg.get("group_id") == item.group_id
                  and leg.get("as_of")), None)
    return {"legs": legs, "spot": _text(quote.get("mark_mid")), "spot_grade": quote.get("quote_grade"),
            "spot_et": _et_clock(quote.get("as_of")), "max_profit": _text(group.get("max_profit")),
            "roll": roll if action == "ROLL" else None, "roll_counts": counts,
            "quotes_et": (roll or {}).get("quotes_et") or _et_clock(as_of),
            "alert": hold_alert(legs, item.facts.structure) if action == "HOLD" else None}


def book_facts(document: Mapping[str, Any]) -> Dict[str, Any]:
    """The book line: open P/L at mid, its share of the cost of the groups with usable data, closed this year, and
    the largest single-underlying concentration."""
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
    return {"open_pl": _text(portfolio.get("unrealized_pl_mid")),
            "open_pct": None if pct is None else ("+" if pct >= 0 else "") + str(pct),
            "closed_ytd": _text(portfolio.get("realized_pl_ytd")), "largest": largest}


def text_lines(run: str, mode: str, setup_line: Optional[str], decisions: Sequence[Dict[str, Any]],
               notes: Sequence[Dict[str, Any]], as_of: datetime.datetime) -> List[str]:
    """The tool's own plain text (the cards are cards.py's): one line per group, the action as its table code."""
    lines = ["DECISIONS | %s run | %s | %s" % (run, "playbook on" if mode == "recommend" else "facts only",
                                              market_clock.to_et(as_of).strftime("%H:%M ET"))]
    if setup_line:
        lines.append(SETUP_TEXT)
    for note in notes:
        if note["post"]:
            lines.append("Book: your %s %s" % (note["rule_id"], "exit signal fired" if note["exit_signal"]
                                               else "fired"))
    for item in decisions:
        parts = [item["trade_id"]]
        if mode == "recommend":
            parts.append("action %s (%s)" % (item["action"], item["reason"]))
        parts.append("rules fired: %s" % (", ".join(item["rule_ids"]) or "none"))
        if item["forced"]:
            parts.append("deadline %s" % item["act_by"] if item["act_by"] else "deadline")
        if mode == "recommend" and item["roll"]:
            parts.append("net %s" % item["roll"]["net_text"])
        lines.append(" | ".join(parts))
    if not decisions:
        lines.append("no open group")
    return lines


def main(argv: Optional[Sequence[str]] = None) -> int:
    version = release_version()
    parser = build_parser(version)
    args = parser.parse_args(argv)
    if args.schema:
        print(contract.json_dumps(parser.schema(OUTPUT, NETWORK_ACCESS)))
        return contract.EXIT_QUIET
    if args.fixture_set is not None and not args.offline:
        parser.error("--fixture-set needs --offline")
    now = args.now or state.utc_now()
    try:
        paths = exit_check.open_paths(args.desk_root)
        if not os.path.isfile(paths.desk_toml):
            return fail(args, version, now, "config_missing", "desk.toml not found under the desk root",
                        contract.EXIT_ERROR)
        cfg = desk_config.load_desk_config(paths.desk_toml)
        criteria = structuring_config.load_structuring_config_if_present(paths.structuring_toml)
        rulebook, _adopted = exit_check.load_rulebook_for(paths, None)
        source = exit_check.load_built_book(args.desk_root, now=now, offline=args.offline,
                                            fixture_set=args.fixture_set, timeout_s=args.timeout,
                                            agent=exit_check.user_agent(version, TOOL))
        entries, _status = rule_state.load_with_status(paths)
        evaluation = exit_check.evaluate_book(rulebook, source, entries, None)
    except exit_check.ToolError as exc:
        return fail(args, version, now, exc.code, exc.message, exc.exit_code)
    except desk_config.DeskConfigError as exc:
        return fail(args, version, now, "config_invalid", str(exc), contract.EXIT_ERROR)
    except structuring_config.StructuringConfigError as exc:
        return fail(args, version, now, "structuring_invalid", str(exc), contract.EXIT_ERROR)
    except OSError as exc:
        return fail(args, version, now, "io_error", "cannot read the desk files: %s" % exc, contract.EXIT_ERROR)

    playbook = criteria.playbook if criteria is not None else rec.Playbook()
    acknowledged = disclosure_acknowledged(cfg)
    mode = "recommend" if playbook.enabled and acknowledged else "facts_only"
    setup_line = SETUP_LINE if playbook.enabled and not acknowledged else None
    rules = {rule.id: rule for rule in rulebook.rules}
    et_date = source.session.et_date
    try:
        inputs = [group_input(verdict, source.document, source.rows or (), rules, playbook, cfg.market_data.pin_band)
                  for verdict in evaluation.groups]
    except exit_check.ToolError as exc:
        return fail(args, version, now, exc.code, exc.message, exc.exit_code)

    priced = load_priced(paths, et_date.isoformat())
    wanted = [item for item in inputs if rec.needs_roll(item.facts, playbook)]
    cached = [item.facts.trade_id for item in wanted if cache_hit(priced.get(item.facts.trade_id), item)]
    to_price = [item for item in wanted if item.facts.trade_id not in cached]
    chains_left = 0 if args.no_rolls else quote_cache.PER_RUN_MAX_CHAINS
    plan = rec.budget_plan([rec.BudgetItem(item.facts.trade_id, chain_cost(item.facts.structure, criteria, et_date),
                                           at_risk=any(rec.at_risk(item.facts, playbook)),
                                           act_by_utc=item.act_by or "",
                                           state_changed=item.facts.trade_id in priced,
                                           roll_review_unpriced=item.facts.trade_id not in priced)
                            for item in to_price], chains_left)
    rolls: Dict[str, rec.RollResult] = {}
    newly_priced = False
    for item in to_price:
        trade_id = item.facts.trade_id
        if trade_id not in plan.funded:
            continue
        envelope = run_roll_analysis(args, trade_id)
        result = rec.roll_result_from_envelope(envelope) if envelope is not None else rec.NOT_PRICED
        rolls[trade_id] = result
        if envelope is not None and result.status != "not_priced":
            priced[trade_id] = dict(slim(envelope), priced_utc=state.format_utc(now),
                                    rule_ids=sorted(rule.rule_id for rule in item.facts.fired),
                                    spot=None if item.spot is None else str(item.spot))
            newly_priced = True
    for trade_id in cached:
        rolls[trade_id] = rec.roll_result_from_envelope(priced[trade_id])
    for trade_id in plan.skipped:
        rolls[trade_id] = rec.BUDGET_SKIPPED

    decisions: List[Dict[str, Any]] = []
    for item in inputs:
        trade_id = item.facts.trade_id
        roll = rolls.get(trade_id)
        decision = rec.decide(item.facts, roll, playbook)
        entry = priced.get(trade_id) if trade_id in rolls and roll is not None and roll.status != "not_priced" else None
        limit, is_thin = walk_away_of(decision, item, criteria, entry)
        decisions.append({
            "trade_id": trade_id, "group_id": item.group_id, "underlying": item.underlying,
            "structure": item.facts.structure, "action": decision.action, "reason": decision.reason,
            "rule_ids": list(decision.rule_ids), "roll_status": decision.roll_status, "forced": decision.forced,
            "cause": decision.cause, "retryable": decision.retryable,
            "roll": None if decision.roll is None else {"candidate_id": decision.roll.candidate_id,
                                                        "net_text": decision.roll.net_text},
            "roll_reason": (roll.reason_words or None) if roll is not None else None,
            "priced_utc": (entry or {}).get("priced_utc"), "walk_away": limit, "thin": is_thin,
            "act_by": item.act_by, "worst_grade": item.facts.worst_grade,
            "trading_days_left": item.facts.trading_days_left,
            "card": card_facts(item, source.document, decision.action, entry)})
    order = {"forced": 0, "needs": 1, "other": 2}
    decisions.sort(key=lambda d: (order["forced" if d["forced"] else "needs" if d["action"] in NEEDS_YOU else "other"],
                                  d["act_by"] or "~", d["trade_id"]))

    book_rules = {rule.id: rec.BookRule(rule.id, rule.verdict, rule.plan) for rule in rulebook.rules
                  if rule.scope in ("portfolio", "underlying")}
    portfolio = {"fired": [result.rule_id for section in evaluation.sections for result in section.fired],
                 "new_signals": []}
    try:
        notes = rec.book_notes(portfolio, book_rules)
    except KeyError as exc:
        return fail(args, version, now, "rulebook_join", str(exc).strip("'\""), contract.EXIT_ERROR)
    posting = set(rec.book_notes_to_post(notes, args.run))
    note_rows = [{"rule_id": note.rule_id, "exit_signal": note.exit_signal, "new": note.new, "post": note in posting}
                 for note in notes]

    if newly_priced:
        try:
            with state.locked(paths.lock_path):
                state.atomic_write_json(priced_path(paths), {"et_date": et_date.isoformat(), "entries": priced})
        except (state.LockBusy, OSError) as exc:
            return fail(args, version, now, "io_error", "cannot write the day cache: %s" % exc, contract.EXIT_ERROR)

    needs_you = any(d["forced"] or d["action"] in NEEDS_YOU for d in decisions)
    unusable = source.data_exit_code == contract.EXIT_UNAVAILABLE or any(d["action"] == "CHECK_DATA"
                                                                          for d in decisions)
    exit_code = contract.EXIT_FIRED if needs_you else contract.EXIT_UNAVAILABLE if unusable else contract.EXIT_QUIET
    as_of = source.evaluated_at
    lines = text_lines(args.run, mode, setup_line, decisions, note_rows, as_of)
    if args.json:
        payload = {"run": args.run, "mode": mode, "enabled": playbook.enabled, "disclosure_acknowledged": acknowledged,
                   "setup_line": setup_line, "playbook": dataclasses.asdict(playbook), "decisions": decisions,
                   "book": book_facts(source.document),
                   "book_notes": note_rows,
                   "budget": {"chains_left": chains_left, "chains_used": plan.chains_used, "funded": list(plan.funded),
                              "skipped": list(plan.skipped), "cached": cached},
                   "rulebook": {"version": rulebook.rulebook_version, "sha256": rulebook.sha256},
                   "exit_code": exit_code, "message": "\n".join(lines), "as_of": as_of}
        print(contract.json_dumps(contract.envelope(TOOL, version, payload, source=source.source_label,
                                                    delay_min=source.delay_min, generated_at=now,
                                                    status=contract.status_for(exit_code) if exit_code
                                                    else contract.STATUS_OK)))
        return exit_code
    print("\n".join(lines))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
