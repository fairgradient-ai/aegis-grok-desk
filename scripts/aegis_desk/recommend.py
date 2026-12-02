"""Recommendation decisions: one action per held group, from the owner's fired rules (verdict and plan) and the
structuring results.

Pure: no I/O, no network, no price arithmetic. Inputs are facts the tools printed in their JSON envelopes, joined
with the adopted rulebook; the output is a Decision the card renderer turns into text. One table, first match wins
(docs/RECOMMEND.md). Portfolio- and underlying-scope rules never reach decide(): see book_notes().

The table, in order (each row is one branch of decide() and at least one line of tests/fixtures/recommend/cases.csv):

    1a  the group is quarantined                                  CHECK_DATA    group_quarantined
    1b  quotes worse than min_quote_grade, outside the window     CHECK_DATA    quotes_unusable
    2   a fired rule's plan is close (every window)                CLOSE         rule_close
    3   short at risk, tagged #assign-ok                          LET_ASSIGN    expiry_assign_ok
    4   long at risk, tagged #exercise-ok                         LET_EXERCISE  long_exercise_ok
    4a  quotes unusable inside the window                         DECIDE        expiry_quotes_unusable
    4a  stock price unknown inside the window                     DECIDE        expiry_spot_unknown
    5   an exit signal, exit_signal_action = close                 CLOSE         exit_signal_close
    6   an exit signal, exit_signal_action = decide                DECIDE        exit_signal_decide
    7   short at risk, a roll passed                              ROLL          expiry_roll
    8   short at risk, rolls not priced                           DECIDE        expiry_unpriced
    9   short at risk, complete with no roll                      CLOSE         expiry_close
    10  long at risk, a fired rule asks for a roll, a roll passed ROLL          expiry_hedge_roll
    11  long at risk                                              CLOSE         long_expiry_close
    12  roll review, a roll passed                                ROLL          rule_roll
    13  roll review, rolls not priced                             UNPRICED      roll_unpriced
    14  roll review, complete with no roll, fallback close        CLOSE         no_roll_close
    15  roll review, complete with no roll                        HOLD          no_roll_hold
    16  a watch                                                   HOLD          rule_hold
    17  nothing fired                                             ON_TRACK      on_track

The desk never places, modifies or cancels orders: a Decision is advice the owner acts on in their brokerage account.
"""

from __future__ import annotations

import dataclasses
from decimal import Decimal
from typing import Any, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Tuple

ACTIONS: Tuple[str, ...] = ("ROLL", "CLOSE", "LET_ASSIGN", "LET_EXERCISE", "HOLD", "DECIDE", "UNPRICED",
                            "ON_TRACK", "CHECK_DATA", "OPEN")
REASONS: Tuple[str, ...] = ("group_quarantined", "quotes_unusable", "rule_close", "expiry_assign_ok",
                            "long_exercise_ok", "expiry_quotes_unusable", "expiry_spot_unknown", "exit_signal_close",
                            "exit_signal_decide", "expiry_roll", "expiry_unpriced", "expiry_close",
                            "expiry_hedge_roll", "long_expiry_close", "rule_roll", "roll_unpriced", "no_roll_close",
                            "no_roll_hold", "rule_hold", "on_track")
INTENT_RANK = {"close": 4, "exit": 3, "roll": 2, "watch": 1}
EXPIRY_MECHANICS_METRICS = frozenset({"auto_exercise_itm"})   # pinned against exit_rules.METRICS by a test
GRADES = "ABCDEF"
ROLLABLE = frozenset({"covered_call", "protective_put", "cash_secured_put", "collar"})  # = structuring.ROLL_SECTIONS
ROLL_STATES: Tuple[str, ...] = ("passed", "none_passed", "not_offered", "not_allowed", "not_priced")
COMPLETE_NO_ROLL = frozenset({"none_passed", "not_offered", "not_allowed"})
LETS = frozenset({"LET_ASSIGN", "LET_EXERCISE"})
FALLBACKS: Tuple[str, ...] = ("hold", "close")
EXIT_ACTIONS: Tuple[str, ...] = ("close", "decide")
ROLL_VERDICTS: Tuple[str, ...] = ("BEST", "NONE_QUALIFIES", "NOT_APPLICABLE", "NOTHING_TO_PROPOSE", "UNAVAILABLE",
                                  "REFUSED")


@dataclasses.dataclass(frozen=True)
class Playbook:
    """The [recommend] section of structuring.toml; every key optional, these are the documented defaults.
    enabled defaults to False: an absent section, or an absent structuring.toml, recommends nothing."""
    enabled: bool = False
    min_quote_grade: str = "C"
    expiry_force_days: int = 1
    no_roll_fallback: str = "hold"          # "hold" | "close"
    exit_signal_action: str = "close"       # "close" | "decide": an EXIT_SIGNAL whose plan is hold_review
    max_ideas_per_day: int = 2
    watchlist: Tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True)
class FiredRule:
    """One group-scope or leg-scope rule fired now, joined with the adopted rulebook by recommend.py."""
    rule_id: str
    plan: str                               # close | roll_review | hold_review
    verdict: str                            # EXIT_SIGNAL | WATCH
    expiry_mechanics: bool = False          # every condition reads a metric in EXPIRY_MECHANICS_METRICS


@dataclasses.dataclass(frozen=True)
class GroupFacts:
    trade_id: str
    structure: str                          # covered_call, protective_put, cash_secured_put, collar, vertical_*
    worst_grade: str                        # worst quote grade over the group's open legs, "A".."F"
    quarantined: bool
    fired: Tuple[FiredRule, ...]            # group and leg scope only; book-scope rules never appear here
    short_at_risk: bool                     # a short leg ITM or inside the pin band (from the book snapshot)
    long_itm: bool                          # a long option leg ITM (expiry_checklist's ITM line, side "long")
    trading_days_left: Optional[int]        # nearest option leg's last trading day, None without options
    tags: Tuple[str, ...]                   # row tags without "#", e.g. ("assign-ok",)
    at_risk_unknown: bool = False           # a leg in the force window whose itm is null (no usable stock quote)


@dataclasses.dataclass(frozen=True)
class RollChoice:
    """roll_analysis payload.best, as printed: the numbers stay strings the tool emitted."""
    candidate_id: str                       # the new leg's OCC symbol
    net_text: str                           # e.g. "credit 0.05" exactly as emitted
    net_per_share: Decimal                  # signed: + credit, - debit (for comparison only, never printed)


@dataclasses.dataclass(frozen=True)
class RollResult:
    """Five states, one per meaning; roll_result_from_envelope() maps every roll verdict onto one."""
    status: str                             # one of ROLL_STATES
    best: Optional[RollChoice] = None       # set only when status == "passed"
    cause: str = ""                         # the tool's cause code, or chain_budget / not_requested
    reason_words: str = ""                  # the tool's own words for not_offered / not_allowed / not_priced
    retryable: bool = False                 # not_priced only: can a later run succeed without your help?


NOT_PRICED = RollResult("not_priced", cause="not_requested", retryable=True)
BUDGET_SKIPPED = RollResult("not_priced", cause="chain_budget", retryable=True)
SETUP_CAUSES = frozenset({"criteria_missing", "config_unacknowledged", "positions_quarantined",
                          "group_quarantined", "dividend_unknown"})   # you must act; a retry cannot fix these


def roll_result_from_envelope(envelope: Optional[Mapping[str, Any]]) -> RollResult:
    """The only place a roll_analysis --json envelope becomes a RollResult. Unknown verdicts raise, so a new
    verdict fails the mapping test instead of being guessed."""
    if envelope is None:
        return NOT_PRICED
    payload = envelope["payload"]
    verdict, cause, words = payload["verdict"], payload.get("cause") or "", payload.get("reason") or ""
    if verdict == "BEST":
        best = next(c for c in payload["candidates"] if c["id"] == payload["best"])   # best is a candidate id
        if best.get("net_credit") is not None:
            choice = RollChoice(best["id"], "credit " + best["net_credit"], Decimal(best["net_credit"]))
        else:
            choice = RollChoice(best["id"], "debit " + best["net_debit"], -Decimal(best["net_debit"]))
        return RollResult("passed", choice)
    if verdict == "NONE_QUALIFIES":
        return RollResult("none_passed", cause=cause)
    if verdict in ("NOT_APPLICABLE", "NOTHING_TO_PROPOSE"):
        return RollResult("not_offered", cause=cause, reason_words=words)
    if verdict == "REFUSED":
        return RollResult("not_allowed", cause=cause, reason_words=words)
    if verdict == "UNAVAILABLE":
        return RollResult("not_priced", cause=cause, reason_words=words, retryable=cause not in SETUP_CAUSES)
    raise ValueError("unmapped roll verdict: %s" % verdict)


@dataclasses.dataclass(frozen=True)
class Decision:
    trade_id: str
    action: str
    reason: str
    rule_ids: Tuple[str, ...]
    roll_status: str                        # carried to the card so the "why" line is the true one
    forced: bool                            # a leg at risk in the force window, and not a LET from your tag
    roll: Optional[RollChoice] = None
    cause: str = ""
    retryable: bool = False


def quotes_ok(facts: GroupFacts, playbook: Playbook) -> bool:
    return (facts.worst_grade in tuple(GRADES)          # one letter; "" or "AB" is not a grade
            and GRADES.index(facts.worst_grade) <= GRADES.index(playbook.min_quote_grade))


def usable(facts: GroupFacts, playbook: Playbook) -> bool:
    return not facts.quarantined and quotes_ok(facts, playbook)


def intent_of(rule: FiredRule) -> str:
    if rule.plan == "close":
        return "close"
    if rule.plan == "roll_review":
        return "roll"
    if rule.verdict == "EXIT_SIGNAL" and not rule.expiry_mechanics:
        return "exit"                       # USTOP, MONETIZE: an exit signal is never answered with HOLD
    return "watch"                          # WATCH + hold_review, and AUTOEX (the expiry rows decide it)


def intents(facts: GroupFacts) -> FrozenSet[str]:
    return frozenset(intent_of(rule) for rule in facts.fired)


def strongest(found: FrozenSet[str]) -> Optional[str]:
    return max(found, key=INTENT_RANK.__getitem__) if found else None


def expiry_mechanics(metrics: Iterable[str]) -> bool:
    """A fired rule is expiry mechanics when every one of its conditions reads such a metric (AUTOEX)."""
    seen = tuple(metrics)
    return bool(seen) and all(metric in EXPIRY_MECHANICS_METRICS for metric in seen)


def at_risk(facts: GroupFacts, playbook: Playbook) -> Tuple[bool, bool]:
    """(short at risk, long ITM), each only inside the force window."""
    window = facts.trading_days_left is not None and facts.trading_days_left <= playbook.expiry_force_days
    return window and facts.short_at_risk, window and facts.long_itm


def needs_roll(facts: GroupFacts, playbook: Playbook) -> bool:
    """True exactly when decide() would read the roll: bounds chain requests. Mirrors decide() row by row; the
    invariant test proves the two agree on every case."""
    if not usable(facts, playbook) or facts.structure not in ROLLABLE:
        return False                        # a vertical is not_offered without spending a chain
    found = intents(facts)
    top = strongest(found)
    short_forced, long_forced = at_risk(facts, playbook)
    if top in ("close", "exit"):
        return False                        # CLOSE or DECIDE; "Other choices" prices a roll on demand
    if short_forced and "assign-ok" in facts.tags:
        return False                        # row 3
    if long_forced and "exercise-ok" in facts.tags:
        return False                        # row 4
    if facts.at_risk_unknown and (short_forced or long_forced):
        return False                        # row 4a: no roll is priced against a stock price the desk lacks
    if short_forced:
        return True                         # rows 7 to 9
    if long_forced:
        return "roll" in found              # rows 10 and 11: no roll rule, no chain
    return top == "roll"                    # rows 12 to 15


def offline_roll(facts: GroupFacts) -> Optional[RollResult]:
    """The answer known without a fetch: verticals and other non-rollable structures."""
    if facts.structure not in ROLLABLE:
        return RollResult("not_offered", cause="structure",
                          reason_words="the desk does not price rolls for this structure")
    return None


def decide(facts: GroupFacts, roll: Optional[RollResult], playbook: Playbook) -> Decision:
    roll = roll or offline_roll(facts) or NOT_PRICED   # absent is "not priced", never "none passed"
    found = intents(facts)
    top = strongest(found)
    short_forced, long_forced = at_risk(facts, playbook)
    complete_no_roll = roll.status in COMPLETE_NO_ROLL

    def out(action: str, reason: str) -> Decision:
        forced = (short_forced or long_forced) and action not in ("LET_ASSIGN", "LET_EXERCISE", "CHECK_DATA")
        return Decision(facts.trade_id, action, reason, tuple(rule.rule_id for rule in facts.fired), roll.status,
                        forced, roll.best if action == "ROLL" else None, roll.cause,
                        roll.retryable if roll.status == "not_priced" else False)

    if facts.quarantined:
        return out("CHECK_DATA", "group_quarantined")                   # row 1a: facts the desk will not trust
    quotes = quotes_ok(facts, playbook)
    if not quotes and not (short_forced or long_forced):
        return out("CHECK_DATA", "quotes_unusable")                     # row 1b: outside the force window
    if top == "close":
        return out("CLOSE", "rule_close")                               # row 2: your close rule, every window
    if short_forced and "assign-ok" in facts.tags:
        return out("LET_ASSIGN", "expiry_assign_ok")                    # row 3
    if long_forced and "exercise-ok" in facts.tags:
        return out("LET_EXERCISE", "long_exercise_ok")                  # row 4
    if not quotes:
        return out("DECIDE", "expiry_quotes_unusable")                  # row 4a: an act-by never hides in a data line
    if facts.at_risk_unknown and (short_forced or long_forced):
        return out("DECIDE", "expiry_spot_unknown")                     # row 4a: in play is unknown, so it is forced
    if top == "exit":
        if playbook.exit_signal_action == "decide":
            return out("DECIDE", "exit_signal_decide")                  # row 6
        return out("CLOSE", "exit_signal_close")                        # row 5
    if short_forced:
        if roll.status == "passed":
            return out("ROLL", "expiry_roll")                           # row 7
        if roll.status == "not_priced":
            return out("DECIDE", "expiry_unpriced")                     # row 8
        return out("CLOSE", "expiry_close")                             # row 9
    if long_forced:
        if "roll" in found and roll.status == "passed":
            return out("ROLL", "expiry_hedge_roll")                     # row 10
        return out("CLOSE", "long_expiry_close")                        # row 11
    if top == "roll":
        if roll.status == "passed":
            return out("ROLL", "rule_roll")                             # row 12
        if not complete_no_roll:
            return out("UNPRICED", "roll_unpriced")                     # row 13
        if playbook.no_roll_fallback == "close":
            return out("CLOSE", "no_roll_close")                        # row 14
        return out("HOLD", "no_roll_hold")                              # row 15
    if top == "watch":
        return out("HOLD", "rule_hold")                                 # row 16
    return out("ON_TRACK", "on_track")                                  # row 17


# ---------------------------------------------------------------------------------------------------------------
# One definition of "changed": re-posting, Skip, Alert set and Not now all use it.


@dataclasses.dataclass(frozen=True)
class Identity:
    trade_id: str
    action: str                             # ROLL, CLOSE, HOLD, ...
    reason: str                             # rule_roll, expiry_close, ...
    alert_level: str = ""                   # the emitted alert level on a HOLD, "" otherwise
    # No contract symbol here on purpose: two candidates a cent apart swap rank on indicative quotes, and a skipped
    # roll must not come back because the 110 call now edges out the 115. What the owner decided about is the
    # action on this position for this reason; what changes it is the economics (the net) or a new reason.


MATERIAL_ABS = Decimal("0.10")              # per share
MATERIAL_REL = Decimal("0.20")


def identity_of(decision: Decision, alert_level: str = "") -> Identity:
    return Identity(decision.trade_id, decision.action, decision.reason, alert_level)


def changed_materially(posted: Identity, posted_net: Optional[Decimal],
                       now: Identity, now_net: Optional[Decimal]) -> bool:
    """True when the owner should see this again: a different identity, or the net moved by more than
    max(0.10, 20 % of the posted net), measured from the net that was POSTED, not from the last run."""
    if posted != now:
        return True
    if posted_net is None or now_net is None:
        return (posted_net is None) != (now_net is None)
    return abs(now_net - posted_net) > max(MATERIAL_ABS, MATERIAL_REL * abs(posted_net))


# ---------------------------------------------------------------------------------------------------------------
# The chain budget: whole groups only, in a fixed order, deadlines first.


@dataclasses.dataclass(frozen=True)
class BudgetItem:
    trade_id: str
    cost: int                               # chains one roll analysis of this group fetches (monthlies in window)
    at_risk: bool = False                   # a leg at risk in the force window
    act_by_utc: str = ""                    # ISO-8601 UTC act-by of that leg ("" sorts last among at-risk groups)
    state_changed: bool = False             # its rule state changed since its last pricing
    roll_review_unpriced: bool = False      # a roll_review group not yet priced today


@dataclasses.dataclass(frozen=True)
class BudgetPlan:
    funded: Tuple[str, ...]
    skipped: Tuple[str, ...]
    chains_used: int


def budget_order(items: Sequence[BudgetItem]) -> List[BudgetItem]:
    def key(item: BudgetItem) -> Tuple[int, str, str]:
        if item.at_risk:
            return (0, item.act_by_utc or "~", item.trade_id)
        if item.state_changed:
            return (1, "", item.trade_id)
        if item.roll_review_unpriced:
            return (2, "", item.trade_id)
        return (3, "", item.trade_id)
    return sorted(items, key=key)


def budget_plan(items: Sequence[BudgetItem], chains_left: int) -> BudgetPlan:
    """Walk the fixed order and fund a group only if its whole cost fits: nothing is ever half-fetched, and a
    cheaper group further down may still fit after a skip. A zero-cost group is always funded."""
    funded: List[str] = []
    skipped: List[str] = []
    left = max(chains_left, 0)
    for item in budget_order(items):
        if item.cost <= left:
            funded.append(item.trade_id)
            left -= item.cost
        else:
            skipped.append(item.trade_id)
    return BudgetPlan(tuple(funded), tuple(skipped), max(chains_left, 0) - left)


# ---------------------------------------------------------------------------------------------------------------
# Book-scope rules: one home, never a position's card.


@dataclasses.dataclass(frozen=True)
class BookRule:
    """A portfolio- or underlying-scope rule from the adopted rulebook."""
    rule_id: str
    verdict: str                            # EXIT_SIGNAL | WATCH
    plan: str                               # close | roll_review | hold_review


@dataclasses.dataclass(frozen=True)
class BookNote:
    rule_id: str
    exit_signal: bool                       # an EXIT_SIGNAL or a close plan: first line, and it makes a check post
    new: bool                               # newly fired this run (book_check new_signals)


def book_notes(portfolio_section: Optional[Mapping[str, Any]], rulebook: Mapping[str, BookRule]) -> Tuple[BookNote, ...]:
    """book_check payload.portfolio -> Book lines, exit signals first, then in rule order. A fired id missing from
    the adopted rulebook raises: the join is never guessed."""
    if not portfolio_section:
        return ()
    new = frozenset(portfolio_section.get("new_signals") or ())
    notes = []
    for rule_id in portfolio_section.get("fired") or ():
        if rule_id not in rulebook:
            raise KeyError("fired rule %s is not in the adopted rulebook" % rule_id)
        rule = rulebook[rule_id]
        notes.append(BookNote(rule_id, rule.verdict == "EXIT_SIGNAL" or rule.plan == "close", rule_id in new))
    return tuple(sorted(notes, key=lambda note: not note.exit_signal))


def book_notes_to_post(notes: Sequence[BookNote], run_kind: str) -> Tuple[BookNote, ...]:
    """The Plan and the Close list every Book line; a check posts only the newly fired ones."""
    if run_kind in ("plan", "close"):
        return tuple(notes)
    return tuple(note for note in notes if note.new)
