"""The owner's replies to recommendation cards (2.0 section D, 2.1 section 4.3): the parser, the fill grammar, the
replies journal and the lifecycle rule. Pure apart from :func:`read_journal`; ``scripts/rec.py`` is the only writer
of ``journal/recs.jsonl`` and ``scripts/compose.py`` the only writer of ``state/recs/open.json``.

* :func:`parse_reply` maps a typed reply to one ``rec.py`` command, never guesses and never binds a message to a card
  it does not name. One meaning per letter: ``d`` "I did what the card says", ``s`` "no" (on a forced card "let it
  happen", which asks the owner's tap), ``c`` other choices, ``u`` undo, ``r`` retry (unpriced lines only).
* :func:`parse_fill` reads the words after ``41d``: both leg prices, a net, ``net est``, a part fill ``1@...``, a
  choice ``c2 ...`` or ``other``.
* :func:`effective_replies` folds the journal into the reply that stands on each card (an ``undo`` record removes
  the last reply of that card made the same ET day; ``done`` cannot be undone, the positions file records it).
* :func:`resolved` is the lifecycle: ``done`` and ``let-happen`` end a card; ``skip`` and ``alert-set`` dismiss it
  until it changes materially (:func:`aegis_desk.recommend.changed_materially`, measured from the net the reply saw);
  a forced card is dismissed only by ``done`` or ``let-happen``.
* :func:`draft_rows` turns a :class:`Fill` into the positions-file lines Position Control saves verbatim (no tool
  writes ``positions.csv``).
"""

from __future__ import annotations

import csv
import datetime
import io
import os
import re
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Mapping, NamedTuple, Optional, Sequence, Tuple, Union

from . import market_clock, signals
from .recommend import Identity, changed_materially

# ---------------------------------------------------------------------------------------------------------------
# The parser (2.1 section 4.3, verbatim)

# One meaning per letter: d = "I did what the card says", s = "no" (on a forced card: "let it happen", which raises
# the Ask-first tap), c = other choices. u = undo (printed in the Close), r = retry (unpriced lines only).
CARD_LETTERS = {
    "trade":    {"d": "done", "s": "skip", "c": "choices", "u": "undo"},
    "hold":     {"d": "alert-set", "s": "skip", "c": "choices", "u": "undo"},
    "forced":   {"d": "done", "s": "let-happen", "c": "choices", "u": "undo"},
    "let":      {"c": "choices", "d": "done"},
    "settle":   {"d": "done", "s": "skip", "u": "undo"},
    "unpriced": {"r": "retry"},
}
# Words are accepted before or after the number. "no" is not a word reply: it is ambiguous on a forced card.
WORDS = {"did": "d", "done": "d", "set": "d", "skip": "s", "let": "s", "choices": "c", "other": "c",
         "undo": "u", "retry": "r", "show": ""}
# On a forced card only "let" (or the letter s) may mean "let it happen"; "skip" there is refused with an explanation.
FORCED_REFUSED_WORDS = frozenset({"skip"})
_NUM_FIRST = re.compile(r"^#?(\d{1,6})(?:\s*([a-z])(?=\s|$))?(?:\s+(.+))?$")
_LETTER_FIRST = re.compile(r"^([a-z])\s*#?(\d{1,6})(?:\s+(.+))?$")
_WORD_FIRST = re.compile(r"^([a-z]+)\s+#?(\d{1,6})(?:\s+(.+))?$")
_SYMBOL_FIRST = re.compile(r"^([a-z][a-z.]{0,5})\s+([a-z])(?=\s|$)(?:\s+(.+))?$")
_CHOICE_NOTE = re.compile(r"^c[1-3](?:\s|$)")
# A message that is only prices or "est" (the answer to a question, typed without the card): never bound to a card.
_BARE_ANSWER = re.compile(r"^(?:\d*[.,]?\d+(?:\s*[ ,/]\s*\d*[.,]?\d+)*|est)$")


class Card(NamedTuple):
    kind: str          # a key of CARD_LETTERS
    symbol: str        # underlying, upper case


def parse_reply(text: str, open_cards: Mapping[int, Card], last_asked: Optional[int] = None
                ) -> Tuple[str, Optional[int], str]:
    """("command", card, note), ("show", card, ""), or ("refuse", card_or_None, why). Never guesses, never binds a
    message to a card it does not name. last_asked (the card the desk last asked for prices, from the replies
    journal) only shapes the refusal text."""
    t = " ".join(text.strip().lower().split())
    if _BARE_ANSWER.match(t) and not re.match(r"^\d{1,6}$", t):
        if last_asked is not None and last_asked in open_cards:
            return ("refuse", None, "nothing saved: put the card first, for example %dd %s" % (last_asked, t))
        return ("refuse", None, "nothing saved: put the card first, for example 41d %s" % t)
    number: Optional[int] = None
    letter: Optional[str] = None
    word: Optional[str] = None
    note = ""
    m = _NUM_FIRST.match(t)
    if m:
        number, letter, note = int(m.group(1)), m.group(2), m.group(3) or ""
        if letter is None and note:
            first, _, rest = note.partition(" ")
            if first not in WORDS:
                return ("refuse", number, "add a letter: %dd, %ds or %dc" % (number, number, number))
            word, letter, note = first, WORDS[first] or None, rest
    elif _LETTER_FIRST.match(t):
        m = _LETTER_FIRST.match(t)
        assert m is not None
        letter, number, note = m.group(1), int(m.group(2)), m.group(3) or ""
    elif _WORD_FIRST.match(t) and _WORD_FIRST.match(t).group(1) in WORDS:  # type: ignore[union-attr]
        m = _WORD_FIRST.match(t)
        assert m is not None
        word = m.group(1)
        letter, number, note = WORDS[word] or None, int(m.group(2)), m.group(3) or ""
    elif _SYMBOL_FIRST.match(t):
        m = _SYMBOL_FIRST.match(t)
        assert m is not None
        symbol, letter, note = m.group(1).upper(), m.group(2), m.group(3) or ""
        hits = sorted(n for n, card in open_cards.items() if card.symbol == symbol)
        if len(hits) != 1:
            why = "no open card for %s" % symbol if not hits else \
                "%s has %d open cards: use the number (%s)" % (symbol, len(hits), ", ".join("#%d" % n for n in hits))
            return ("refuse", None, why)
        number = hits[0]
    else:
        return ("refuse", None, "not a reply: type the card number and a letter, for example 41d")
    card = open_cards.get(number)
    if card is None:
        return ("refuse", number, "#%d is not open" % number)
    if letter is None:
        return ("show", number, "")
    if card.kind == "forced" and word in FORCED_REFUSED_WORDS:
        return ("refuse", number, "#%d cannot be skipped: %ds lets it happen (asks your tap) · %dd if you traded"
                % (number, number, number))
    if card.kind == "let" and letter == "d" and not _CHOICE_NOTE.match(note):
        return ("refuse", number, "#%d needs no reply; to act on a choice type %dd c1 (see %dc)" % (number, number, number))
    command = CARD_LETTERS[card.kind].get(letter)
    if command is None:
        offered = " · ".join("%d%s" % (number, k) for k in CARD_LETTERS[card.kind] if k != "u")
        return ("refuse", number, "#%d takes %s" % (number, offered))
    return (command, number, note)


class Fill(NamedTuple):
    choice: Optional[int]             # 1..3 from the card's "c" list; None = the card's own legs
    quantity: Optional[int]           # None = all contracts on the card
    net: Optional[Decimal]            # per share, in the card's direction unless flipped
    flipped: bool                     # "debit"/"db" on a credit card, or "credit"/"cr" on a debit card
    legs: Tuple[Decimal, ...]         # per-leg prices in the card's leg order (the leg you close first)
    other: bool                       # traded something else: the normal positions-edit path takes over
    estimate: bool                    # "0.07 est": split from a fresh quote, rows tagged #split-est


_PRICE = r"(?:\d+(?:\.\d{1,4})?|\.\d{1,4})"
_FILL = re.compile(r"^(?:(\d+)\s*@\s*)?(" + _PRICE + r")(?:\s*(credit|cr|debit|db))?(\s+est)?$")
_LEGS = re.compile(r"^(?:(\d+)\s*@\s*)?(" + _PRICE + r")\s*(?:\s|,\s|/)\s*(" + _PRICE + r")$")
_LEGS_TIGHT_COMMA = re.compile(r"^(?:(\d+)\s*@\s*)?(\d*\.\d{1,4}),(\d*\.\d{1,4})$")
_DECIMAL_COMMA = re.compile(r"(?<![\d.])\d+,\d{1,4}(?![\d.])")
_CHOICE = re.compile(r"^c([1-3])(?:\s+(.*))?$")


class Unreadable(NamedTuple):
    why: str


def parse_fill(note: str, card_direction: str) -> Union[Fill, Unreadable]:
    """The words after "41d": "" (ask), "0.07" or ".07" (net: saves nothing, shows the code to type), "0.07 est",
    "0.07 debit", "1@0.07", "3.50 3.57", "3.50, 3.57" or "3.50/3.57" (both legs, the leg you close first), "other",
    each optionally led by a choice ("c2 2.95 3.01"). Returns a Fill, or Unreadable(why): nothing is drafted."""
    t = " ".join(note.strip().lower().split())
    choice: Optional[int] = None
    m = _CHOICE.match(t)
    if m:
        choice, t = int(m.group(1)), m.group(2) or ""
    if t == "":
        return Fill(choice, None, None, False, (), False, False)
    if t == "other":
        return Fill(None, None, None, False, (), True, False)
    if t == "est":
        return Unreadable("est needs the net you got, for example 0.07 est")
    if _DECIMAL_COMMA.search(t):
        return Unreadable("use a dot for decimals: %s" % _DECIMAL_COMMA.sub(lambda x: x.group(0).replace(",", "."), t))
    m = _FILL.match(t)
    if m:
        word = m.group(3) or ""
        flipped = bool(word) and (word.startswith("d") != (card_direction == "debit"))
        return Fill(choice, int(m.group(1)) if m.group(1) else None, Decimal(m.group(2)), flipped, (), False,
                    bool(m.group(4)))
    m = _LEGS.match(t) or _LEGS_TIGHT_COMMA.match(t)
    if m:
        return Fill(choice, int(m.group(1)) if m.group(1) else None, None, False,
                    (Decimal(m.group(2)), Decimal(m.group(3))), False, False)
    return Unreadable("type both prices, the leg you close first: for example 3.50 3.57")


# ---------------------------------------------------------------------------------------------------------------
# Commands and the card a reply sees

COMMANDS: Tuple[str, ...] = ("show", "done", "let-happen", "alert-set", "skip", "undo", "choices", "retry")
ASK_FIRST = frozenset({"done", "let-happen"})
"""Printed with ``--owner-tapped``; ``rec.py`` refuses them without it (the owner's tap signs them)."""
CLOSING = frozenset({"done", "let-happen"})
"""Replies that end a card for good."""
DISMISSING = frozenset({"skip", "alert-set"})
"""Replies that quiet a card until it changes materially."""
RECORDED = CLOSING | DISMISSING
EST_GUARD = Decimal("0.50")
"""``net est`` is refused when the net is more than this per share from the card's net."""
SPLIT_EST_TAG = "#split-est"
JOURNAL_NAME = "recs.jsonl"
PAST = {"done": "done", "let-happen": "let happen", "alert-set": "alert set", "skip": "skipped"}


def journal_path(journal_dir: str) -> str:
    return os.path.join(journal_dir, JOURNAL_NAME)


def reply_kind(decision: Mapping[str, Any], mode: str) -> Optional[str]:
    """The :data:`CARD_LETTERS` kind of a decision's card, or None when it has no number."""
    action = decision.get("action")
    if action == "UNPRICED":
        return "unpriced" if decision.get("retryable") else None
    if action not in ("ROLL", "CLOSE", "DECIDE", "HOLD", "LET_ASSIGN", "LET_EXERCISE"):
        return None
    if mode != "recommend":
        return "forced" if decision.get("forced") else "hold"
    if action in ("LET_ASSIGN", "LET_EXERCISE"):
        return "let"
    if decision.get("forced"):
        return "forced"
    if action == "HOLD":
        return "hold"
    return "trade"


def net_of(decision: Mapping[str, Any]) -> Tuple[Optional[str], str]:
    """``("0.05", "credit")`` from the posted roll net (``credit 0.05``), else ``(None, "")``."""
    text = str(((decision.get("roll") or {}).get("net_text")) or "")
    direction, _, amount = text.partition(" ")
    if direction not in ("credit", "debit") or _dec(amount) is None:
        return None, ""
    return amount, direction


def _dec(value: Any) -> Optional[Decimal]:
    if value is None or value == "":
        return None
    try:
        out = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return out if out.is_finite() else None


def _leg(leg: Mapping[str, Any]) -> Dict[str, Any]:
    return {key: leg.get(key) for key in ("occ", "underlying", "instrument_type", "right", "strike", "expiry",
                                          "open_quantity", "fresh_bid", "fresh_ask")}


def card_entry(decision: Mapping[str, Any], mode: str, close_legs: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """What ``state/recs/open.json`` keeps of a posted card for ``rec.py``: its kind, symbol, the legs a fill names
    (the leg closed first, then the leg opened) and the posted net."""
    roll = (decision.get("card") or {}).get("roll") or {}
    if decision.get("action") == "ROLL" and roll.get("held") and roll.get("new"):
        held = dict(roll["held"])
        posted = next((leg for leg in (decision.get("card") or {}).get("legs") or ()
                       if leg.get("occ") and leg.get("occ") == held.get("occ")), {})
        held["fresh_bid"], held["fresh_ask"] = posted.get("fresh_bid"), posted.get("fresh_ask")
        legs = [_leg(held), dict(_leg(roll["new"]), opens=True)]
    else:
        legs = [_leg(leg) for leg in close_legs if leg.get("occ")]
    net, direction = net_of(decision)
    return {"kind": reply_kind(decision, mode), "symbol": str(decision.get("underlying") or "").upper(),
            "action": decision.get("action"), "reason": decision.get("reason"), "forced": bool(decision.get("forced")),
            "group_id": decision.get("group_id") or decision.get("trade_id"), "legs": legs, "net": net,
            "direction": direction, "retryable": bool(decision.get("retryable"))}


def open_card_map(open_state: Mapping[str, Any]) -> Dict[int, Card]:
    """The open cards of ``state/recs/open.json`` by number, for :func:`parse_reply`."""
    out: Dict[int, Card] = {}
    for entry in (open_state.get("cards") or {}).values():
        if entry.get("open") and entry.get("kind") in CARD_LETTERS and isinstance(entry.get("number"), int):
            out[entry["number"]] = Card(entry["kind"], str(entry.get("symbol") or "").upper())
    return out


def entry_by_number(open_state: Mapping[str, Any], number: int) -> Optional[Dict[str, Any]]:
    for trade_id, entry in (open_state.get("cards") or {}).items():
        if entry.get("number") == number:
            return dict(entry, trade_id=trade_id)
    return None


# ---------------------------------------------------------------------------------------------------------------
# The journal and the lifecycle


def read_journal(journal_dir: str) -> List[Dict[str, Any]]:
    records, _status, _bad = signals.read_journal(journal_path(journal_dir))
    return [record for record in records if isinstance(record, dict) and isinstance(record.get("number"), int)]


def et_date_of(record: Mapping[str, Any]) -> Optional[datetime.date]:
    try:
        when = datetime.datetime.fromisoformat(str(record.get("utc")).replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        return None
    return market_clock.to_et(when).date()


def reply_stacks(records: Sequence[Mapping[str, Any]]) -> Dict[int, List[Dict[str, Any]]]:
    """Every card's standing replies in order, after the undo records are applied."""
    stacks: Dict[int, List[Dict[str, Any]]] = {}
    for record in records:
        stack = stacks.setdefault(int(record["number"]), [])
        if record.get("command") == "undo":
            if stack:
                stack.pop()
        elif record.get("command") in RECORDED and not record.get("part"):
            stack.append(dict(record))
    return stacks


def effective_replies(records: Sequence[Mapping[str, Any]]) -> Dict[int, Dict[str, Any]]:
    """The reply that stands on each card: the last recorded one not undone."""
    return {number: stack[-1] for number, stack in reply_stacks(records).items() if stack}


def undoable(records: Sequence[Mapping[str, Any]], number: int, et_date: datetime.date
             ) -> Tuple[Optional[Dict[str, Any]], str]:
    """``(reply, "")`` when the last standing reply on the card can be undone today, else ``(None, why)``."""
    stack = reply_stacks(records).get(number) or []
    if not stack:
        return None, "#%d has no reply to undo" % number
    last = stack[-1]
    if last.get("command") == "done":
        return None, "#%d was recorded as done: your positions file holds it; tell Position Control to change it" \
            % number
    if et_date_of(last) != et_date:
        return None, "#%d: only a reply made today can be undone" % number
    return last, ""


def resolved(entry: Mapping[str, Any], reply: Optional[Mapping[str, Any]], identity: str,
             now_net: Optional[str]) -> bool:
    """Whether the standing reply keeps this card off the message: ``done`` and ``let-happen`` end it; ``skip`` and
    ``alert-set`` hold until the card changes materially (a new identity, or the net moved by more than
    max(0.10, 20 %) from the net the reply saw); a forced card is ended only by ``done`` or ``let-happen``."""
    if not reply:
        return False
    command = reply.get("command")
    if reply.get("identity") not in (None, identity):
        return False
    if command in CLOSING:
        return True
    if command not in DISMISSING or entry.get("forced"):
        return False
    action, _, reason = identity.partition("/")
    same = Identity(str(entry.get("trade_id") or ""), action, reason, "")
    return not changed_materially(same, _dec(reply.get("net")), same, _dec(now_net))


# ---------------------------------------------------------------------------------------------------------------
# Drafting the positions-file lines of a fill


class Draft(NamedTuple):
    rows: List[Dict[str, str]]        # every changed or new row, in the file's column order
    text: str                         # the whole file after the change, for the verbatim save
    words: List[str]                  # what the draft says (implied net, direction check, part fill)


class DraftRefused(Exception):
    """The fill cannot become rows here: the message says what to do instead."""


REQUIRED_COLUMNS = ("instrument_type", "quantity", "status", "closed", "close_price_per_unit", "opened",
                    "open_price_per_share", "trade_id")


def implied_net(legs: Sequence[Mapping[str, Any]], prices: Sequence[Decimal]) -> Tuple[Decimal, str]:
    """``(net per share, credit|debit)`` of closing ``legs[0]`` at ``prices[0]`` and opening ``legs[1]`` at
    ``prices[1]``: buying back a short and selling the new one is a credit when the new price is higher."""
    close_qty = _dec(legs[0].get("open_quantity")) or Decimal(0)
    received = prices[1] - prices[0] if close_qty < 0 else prices[0] - prices[1]
    return abs(received), "credit" if received >= 0 else "debit"


def _occ_of(row: Mapping[str, str]) -> str:
    occ = (row.get("occ_symbol") or "").strip().upper()
    if occ:
        return occ
    from .positions_csv import synthesize_occ_symbol
    try:
        expiration = datetime.date.fromisoformat((row.get("expiration") or "").strip())
        strike = Decimal((row.get("strike") or "").strip())
    except (ValueError, InvalidOperation):
        return ""
    right = (row.get("option_right") or "").strip().upper()[:1]
    symbol = (row.get("symbol") or "").strip().upper()
    if not symbol or right not in ("C", "P"):
        return ""
    return synthesize_occ_symbol(symbol, expiration, right, strike)


def _money(value: Decimal) -> str:
    return "%.2f" % value


def _price(value: Decimal) -> str:
    text = format(value.normalize(), "f")
    return text if "." in text and len(text.split(".")[1]) >= 2 else "%.2f" % value


def draft_rows(csv_text: str, group_id: str, legs: Sequence[Mapping[str, Any]], prices: Sequence[Decimal],
               quantity: Optional[int], today: datetime.date, estimate: bool = False) -> Draft:
    """The positions-file lines of a fill: each closed leg's row marked closed at its price (a part fill splits the
    row: a closed row and an open row of the contracts left, cost basis pro rata, same trade id), and for a leg the
    card opens a new row at its price. Only the owner's numbers and dates: no total is computed except the pro rata
    split of the owner's own cost basis."""
    from .positions_csv import pro_rata
    lines = csv_text.splitlines()
    table = [next(csv.reader([line]), []) if line.strip() else [] for line in lines]
    header_index = next((i for i, row in enumerate(table) if row and not row[0].lstrip().startswith("#")
                         and any(cell.strip() for cell in row)), None)
    if header_index is None:
        raise DraftRefused("positions.csv has no header")
    header = [cell.strip().lower() for cell in table[header_index]]
    missing = [name for name in REQUIRED_COLUMNS if name not in header]
    if missing:
        raise DraftRefused("positions.csv has no %s column: tell Position Control the fill" % ", ".join(missing))
    if "occ_symbol" not in header and not all(name in header for name in ("symbol", "expiration", "option_right",
                                                                          "strike")):
        raise DraftRefused("positions.csv names options neither by occ_symbol nor by their parts")

    def as_dict(row: Sequence[str]) -> Dict[str, str]:
        cells = list(row) + [""] * (len(header) - len(row))
        return {name: cells[i] for i, name in enumerate(header)}

    def as_row(values: Mapping[str, str]) -> List[str]:
        return [values.get(name, "") for name in header]

    def line_of(values: Mapping[str, str]) -> str:
        buffer = io.StringIO()
        csv.writer(buffer, lineterminator="").writerow(as_row(values))
        return buffer.getvalue()

    changed: List[Dict[str, str]] = []
    out: List[Any] = list(lines)
    appended: List[str] = []
    words: List[str] = []
    tag = " " + SPLIT_EST_TAG if estimate else ""
    for leg, price in zip(legs, prices):
        occ = str(leg.get("occ") or "").upper()
        leg_qty = _dec(leg.get("open_quantity")) or Decimal(0)
        if leg.get("opens"):
            template = next((as_dict(table[i]) for i in range(header_index + 1, len(table))
                             if table[i] and as_dict(table[i]).get("trade_id", "").strip() == group_id
                             and as_dict(table[i]).get("instrument_type", "").strip().lower() == "option"), None)
            if template is None:
                raise DraftRefused("no option row of %s to copy: tell Position Control the fill" % group_id)
            qty = leg_qty if quantity is None else (Decimal(quantity) * (1 if leg_qty > 0 else -1))
            new = dict(template)
            new.update({"quantity": str(qty), "opened": today.isoformat(), "open_price_per_share": _price(price),
                        "status": "open", "closed": "", "closed_quantity": "", "close_price_per_unit": "",
                        "cost_basis_total": ""})
            if "occ_symbol" in header and (template.get("occ_symbol") or "").strip():
                new["occ_symbol"] = occ
            else:
                new.update({"expiration": str(leg.get("expiry") or ""),
                            "option_right": str(leg.get("right") or ""), "strike": str(leg.get("strike"))})
            if "note" in header:
                new["note"] = ((template.get("note") or "").strip() + tag).strip()
            appended.append(line_of(new))
            changed.append({name: new.get(name, "") for name in header})
            continue
        hits = [i for i in range(header_index + 1, len(table)) if table[i]
                and not table[i][0].lstrip().startswith("#")
                and as_dict(table[i]).get("trade_id", "").strip() == group_id
                and as_dict(table[i]).get("status", "").strip().lower() == "open"
                and _occ_of(as_dict(table[i])) == occ]
        if len(hits) != 1:
            raise DraftRefused("%s has %s open row%s for %s: tell Position Control the fill"
                               % (group_id, len(hits) or "no", "" if len(hits) == 1 else "s", occ))
        index = hits[0]
        row = as_dict(table[index])
        if (row.get("closed_quantity") or "").strip():
            raise DraftRefused("the %s row is already part closed: tell Position Control the fill" % occ)
        row_qty = _dec(row.get("quantity")) or Decimal(0)
        part = abs(row_qty) if quantity is None else Decimal(quantity)
        if part > abs(row_qty) or part <= 0:
            raise DraftRefused("the fill names %s contracts; the %s row holds %s" % (part, occ, abs(row_qty)))
        note_tagged = ((row.get("note") or "").strip() + tag).strip()
        closing = dict(row, status="closed", closed=today.isoformat(), close_price_per_unit=_price(price))
        closing["closed_quantity"] = ""
        if "note" in header:
            closing["note"] = note_tagged
        if part == abs(row_qty):
            out[index] = line_of(closing)
            changed.append({name: closing.get(name, "") for name in header})
            continue
        sign = Decimal(1) if row_qty > 0 else Decimal(-1)
        left = abs(row_qty) - part
        cost = _dec(row.get("cost_basis_total"))
        closing["quantity"] = str(sign * part)
        rest = dict(row, quantity=str(sign * left))
        if cost is not None:
            closing["cost_basis_total"] = _money(pro_rata(cost, part, abs(row_qty)))
            rest["cost_basis_total"] = _money(cost - _dec(closing["cost_basis_total"]))  # type: ignore[operator]
        out[index] = [line_of(closing), line_of(rest)]
        changed.append({name: closing.get(name, "") for name in header})
        changed.append({name: rest.get(name, "") for name in header})
        words.append("%s of %s done" % (part, abs(row_qty)))
    flat: List[str] = []
    for item in out:
        flat.extend(item if isinstance(item, list) else [item])
    flat.extend(appended)
    return Draft(changed, "\n".join(flat) + "\n", words)
