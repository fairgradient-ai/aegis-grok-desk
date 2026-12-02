#!/usr/bin/env python3
"""rec.py: the owner's replies to recommendation cards, by card number (``journal/recs.jsonl``).

Usage::

    python3 scripts/rec.py reply "41d 3.50 3.57"
    python3 scripts/rec.py show 41
    python3 scripts/rec.py done 41 [--fill "3.50 3.57"] --owner-tapped
    python3 scripts/rec.py let-happen 88 --owner-tapped
    python3 scripts/rec.py alert-set 42 | skip 41 [--reason WORD] | undo 41 | choices 41 | retry 45
    python3 scripts/rec.py recommend on|off --owner-tapped
        (every form also takes --desk-root DIR, --offline, --now ISO-8601-UTC, --json, --schema and --timeout)

The cards are the ones ``compose.py`` posted and numbered in ``state/recs/open.json`` (a number is never reused).

* ``reply`` only resolves: it runs ``aegis_desk.recs.parse_reply`` on the owner's message and prints the one command it
  maps to (``python3 scripts/rec.py done 41 --fill "3.50 3.57" --owner-tapped``), the question to ask (``41d`` with no
  prices), or the refusal. It never runs the command and writes nothing, so it is safe on the Allow list. A refusal
  is exit 20. ``show`` prints the card as posted and the reply that stands on it; it writes nothing.
* ``done`` (Ask-first) reads the fill (``aegis_desk.recs.parse_fill``): both leg prices (the leg you close first),
  a part fill ``1@3.50 3.57``, a one-leg card's price, ``net est`` (split from the posted quote of the leg closed,
  refused more than 0.50 a share from the card's net; the rows carry ``#split-est``), ``other`` or a choice (``c2``:
  Position Control takes the fill). It drafts the positions-file lines (``aegis_desk.recs.draft_rows``) and records
  the card as done; it never writes ``positions.csv``: Position Control saves the printed draft verbatim on the
  owner's tap. A net alone saves nothing: the answer repeats the net and shows the full code to type. A part fill
  leaves the card open ("1 of 2 done").
* ``let-happen`` (Ask-first) accepts assignment or exercise on a forced card. ``alert-set`` (HOLD cards) and ``skip``
  (refused on a forced card) quiet a card until it changes materially. ``undo`` removes the last reply on a card made
  today (not ``done``: the positions file holds it). The Close lists the day's replies with their undo.
* ``choices`` and ``retry`` write nothing: they print the read-only ``roll_analysis.py`` command for that position
  (``retry`` only on a retryable unpriced line).
* ``recommend on|off`` (Ask-first) sets ``[recommend] enabled`` in ``structuring.toml`` and, for ``on``, adds the
  ``recommend-v1 <date>`` disclosure to ``desk.toml``; acknowledge the change with ``ack.py config --owner-tapped``.

``done``, ``let-happen`` and ``recommend`` require ``--owner-tapped`` (``ASK_FIRST``): the signature of the owner's
tap on the Ask-first card that runs them; routines never run ``rec.py``. Every recorded reply appends one record to
``journal/recs.jsonl``: ``{utc, number, trade_id, command, identity, net, direction, reason, fill, part, rows}``.
Exit 0 on an answer, 20 on a refusal (nothing written), 1 on an error, 2 on usage. The desk never places, modifies or
cancels orders.
"""

from __future__ import annotations

from aegis_desk import contract

contract.python_floor_check(tool="rec")

import datetime  # noqa: E402
import hashlib  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import sys  # noqa: E402
from decimal import Decimal  # noqa: E402
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple  # noqa: E402

from aegis_desk import desk_paths, market_clock, recs, signals, state  # noqa: E402
from aegis_desk.version import release_version  # noqa: E402

TOOL = "rec"
DESCRIPTION = ("the owner's replies to recommendation cards by card number: resolve a typed reply, show a card, record "
               "done (drafting the positions-file lines), let it happen, alert set, skip or undo, print the choices "
               "or retry command, and switch recommendations on or off")
NETWORK_ACCESS = "none"
ACTIONS: Tuple[str, ...] = ("reply",) + recs.COMMANDS + ("recommend",)
NUMBER_ACTIONS: Tuple[str, ...] = recs.COMMANDS
OWNER_TAPPED_ACTIONS: Tuple[str, ...] = tuple(sorted(recs.ASK_FIRST)) + ("recommend",)
OWNER_TAP_MESSAGE = ("%s requires --owner-tapped: the signature of the owner's tap on the Ask-first card that runs "
                     "it (routines never run it)")
DISCLOSURE_ID = "recommend-v1"
SCRIPT = "python3 scripts/rec.py"
ROLL_TOOL = "python3 scripts/roll_analysis.py --trade %s"
OUTPUT: Dict[str, Any] = {
    "action": " | ".join(ACTIONS),
    "result": "command | show | ask | refuse | recorded | printed | switched",
    "command": "(reply) the rec.py command line the reply maps to | null",
    "number": "integer | null (the card)",
    "why": "(refuse) string",
    "question": "(ask) string",
    "card": "(show) the open.json entry of the card",
    "standing": "(show) the reply that stands on the card | null",
    "record": "(recorded) the journal/recs.jsonl record",
    "draft": "(done) {rows: [row], text: the whole positions.csv after the change, words: [string]} | null",
    "path": "(recorded, switched) desk-root relative paths written",
    "lines": ["string (the text output)"],
}


class Refusal(Exception):
    """An answer that does nothing: exit 20, nothing written."""


class ToolError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def build_parser(version: str) -> contract.ReadOnlyParser:
    parser = contract.ReadOnlyParser(tool=TOOL, tool_version=version, description=DESCRIPTION)
    parser.add_argument("action", nargs="?", default=None, choices=ACTIONS,
                        help=" | ".join(ACTIONS) + " (required except with --schema)")
    parser.add_argument("target", nargs="?", default=None, metavar="NUMBER|TEXT|on|off",
                        help="the card number; the owner's message (reply); on or off (recommend)")
    parser.add_argument("--fill", default=None, metavar="WORDS", help="done: the fill, as typed after 41d")
    parser.add_argument("--reason", default=None, metavar="WORD", help="skip: an optional word for the journal")
    parser.add_argument("--owner-tapped", action="store_true",
                        help="the owner tapped the Ask-first card (required by done, let-happen and recommend)")
    return parser


def validate(parser: contract.ReadOnlyParser, args: Any) -> None:
    if args.action is None:
        parser.error("an action is required: %s" % " | ".join(ACTIONS))
    if args.target is None:
        parser.error("%s needs %s" % (args.action, "the message" if args.action == "reply" else
                                      "on or off" if args.action == "recommend" else "a card number"))
    if args.action in NUMBER_ACTIONS:
        if not re.match(r"^#?\d{1,6}$", args.target.strip()):
            parser.error("%s needs a card number, got %r" % (args.action, args.target))
        args.number = int(args.target.strip().lstrip("#"))
    if args.action == "recommend" and args.target not in ("on", "off"):
        parser.error("recommend takes on or off")
    if args.fill is not None and args.action != "done":
        parser.error("--fill applies only to done")
    if args.reason is not None and args.action != "skip":
        parser.error("--reason applies only to skip")
    if args.action in OWNER_TAPPED_ACTIONS and not args.owner_tapped:
        parser.error(OWNER_TAP_MESSAGE % args.action)


# ---------------------------------------------------------------------------------------------------------------
# Reading the desk


class Desk:
    def __init__(self, paths: desk_paths.DeskPaths, now: datetime.datetime) -> None:
        self.paths = paths
        self.now = now
        self.et_date = market_clock.to_et(now).date()
        raw, _status = state.read_json(os.path.join(paths.state_dir, "recs", "open.json"))
        self.open_state: Dict[str, Any] = raw if isinstance(raw, dict) else {}
        self.records = recs.read_journal(paths.journal_dir)
        self.standing = recs.effective_replies(self.records)

    def open_cards(self) -> Dict[int, recs.Card]:
        return recs.open_card_map(self.open_state)

    def entry(self, number: int) -> Dict[str, Any]:
        entry = recs.entry_by_number(self.open_state, number)
        if entry is None or not entry.get("open"):
            raise Refusal("#%d is not open" % number)
        return entry

    def last_asked(self) -> Optional[int]:
        asked = [record for record in self.records if record.get("command") == "asked"]
        return int(asked[-1]["number"]) if asked else None

    def append(self, record: Dict[str, Any]) -> str:
        desk_paths.ensure_runtime_dirs(self.paths)
        path = recs.journal_path(self.paths.journal_dir)
        with state.locked(self.paths.lock_path):
            signals.append_record(path, record)
        return self.paths.relative(path)


def record_of(desk: Desk, entry: Mapping[str, Any], command: str, **extra: Any) -> Dict[str, Any]:
    record = {"utc": desk.now.astimezone(datetime.timezone.utc).isoformat().replace("+00:00", "Z"),
              "number": int(entry["number"]), "trade_id": entry.get("trade_id"), "command": command,
              "identity": entry.get("identity"), "net": entry.get("net"), "direction": entry.get("direction") or None,
              "reason": None, "fill": None, "part": False, "rows": 0}
    record.update(extra)
    return record


def command_line(command: str, number: int, note: str) -> str:
    parts = [SCRIPT, command, str(number)]
    if command == "done" and note:
        parts.extend(["--fill", '"%s"' % note])
    if command == "skip" and note:
        parts.extend(["--reason", '"%s"' % note.split(" ")[0]])
    if command in recs.ASK_FIRST:
        parts.append("--owner-tapped")
    return " ".join(parts)


def price_question(entry: Mapping[str, Any]) -> str:
    number = int(entry["number"])
    legs = entry.get("legs") or []
    if len(legs) >= 2:
        return ("#%d: what did you get? Type both prices, the leg you close first, for example %dd 3.50 3.57%s"
                % (number, number, "" if not entry.get("net") else " (the card: net %s %s)"
                   % (entry["direction"], entry["net"])))
    return "#%d: what price did you get? For example %dd 3.50" % (number, number)


# ---------------------------------------------------------------------------------------------------------------
# The actions


def do_reply(desk: Desk, text: str) -> Tuple[Dict[str, Any], List[str]]:
    result, number, note = recs.parse_reply(text, desk.open_cards(), desk.last_asked())
    if result == "refuse":
        raise Refusal(note)
    if result == "show":
        line = command_line("show", number, "")  # type: ignore[arg-type]
        return {"result": "command", "command": line, "number": number}, [line]
    if result == "done":
        entry = desk.entry(number)  # type: ignore[arg-type]
        fill = recs.parse_fill(note, entry.get("direction") or "credit")
        if isinstance(fill, recs.Unreadable):
            raise Refusal(fill.why)
        if fill.choice is None and not fill.other and fill.net is None and not fill.legs:
            question = price_question(entry)
            return {"result": "ask", "question": question, "number": number}, [question]
    line = command_line(result, number, note)  # type: ignore[arg-type]
    return {"result": "command", "command": line, "number": number}, [line]


def do_show(desk: Desk, number: int) -> Tuple[Dict[str, Any], List[str]]:
    entry = recs.entry_by_number(desk.open_state, number)
    if entry is None:
        raise Refusal("#%d is not a card" % number)
    lines = list(entry.get("lines") or ["#%d  %s %s" % (number, entry.get("title") or "", entry.get("label") or "")])
    standing = desk.standing.get(number)
    if not entry.get("open"):
        lines.append("#%d is no longer open" % number)
    elif standing:
        lines.append("Your reply: %s at %s" % (recs.PAST.get(standing["command"], standing["command"]),
                                              _et_clock(standing.get("utc"))))
    return {"result": "show", "number": number, "card": entry, "standing": standing}, lines


def _et_clock(utc: Any) -> str:
    try:
        when = datetime.datetime.fromisoformat(str(utc).replace("Z", "+00:00"))
    except ValueError:
        return "?"
    return market_clock.to_et(when).strftime("%H:%M ET")


def _signed(amount: Optional[str], direction: Optional[str]) -> Optional[Decimal]:
    if amount is None:
        return None
    value = Decimal(str(amount))
    return -value if direction == "debit" else value


def est_prices(entry: Mapping[str, Any], fill: recs.Fill) -> Tuple[Decimal, Decimal]:
    legs = entry.get("legs") or []
    number = int(entry["number"])
    card_net = _signed(entry.get("net"), entry.get("direction"))
    if len(legs) != 2 or card_net is None:
        raise Refusal("#%d: est needs a roll card; type the price you got" % number)
    direction = entry.get("direction") or "credit"
    got_direction = direction if not fill.flipped else ("debit" if direction == "credit" else "credit")
    got = _signed(str(fill.net), got_direction)
    assert got is not None
    if abs(got - card_net) > recs.EST_GUARD:
        raise Refusal("#%d: net %s %s is more than %s from the card's %s %s: type both prices, for example %dd 3.50 "
                      "3.57" % (number, got_direction, fill.net, recs.EST_GUARD, direction, entry.get("net"), number))
    held = legs[0]
    short = (recs._dec(held.get("open_quantity")) or Decimal(0)) < 0
    quote = recs._dec(held.get("fresh_ask") if short else held.get("fresh_bid"))
    if quote is None:
        raise Refusal("#%d: no posted quote to split from: type both prices, for example %dd 3.50 3.57"
                      % (number, number))
    opened = quote + got if short else quote - got
    if opened <= 0:
        raise Refusal("#%d: the split gives no price for the new leg: type both prices" % number)
    return quote, opened


def do_done(desk: Desk, number: int, note: str) -> Tuple[Dict[str, Any], List[str]]:
    entry = desk.entry(number)
    if entry.get("kind") not in ("trade", "forced", "let", "settle"):
        raise Refusal("#%d takes %s" % (number, " · ".join("%d%s" % (number, k) for k in
                                                         recs.CARD_LETTERS.get(entry.get("kind") or "", {}) if k != "u")))
    fill = recs.parse_fill(note, entry.get("direction") or "credit")
    if isinstance(fill, recs.Unreadable):
        raise Refusal(fill.why)
    legs = entry.get("legs") or []
    if fill.other or fill.choice is not None:
        record = record_of(desk, entry, "done", fill=note)
        path = desk.append(record)
        what = "something else" if fill.other else "choice %d" % fill.choice
        line = ("#%d recorded as done (%s): tell Position Control the fill and it drafts the lines" % (number, what))
        return {"result": "recorded", "number": number, "record": record, "draft": None, "path": [path]}, [line]
    if fill.net is None and not fill.legs:
        raise Refusal(price_question(entry))
    words: List[str] = []
    if fill.legs:
        if len(fill.legs) != len(legs):
            raise Refusal("#%d names %d leg%s: type %s" % (number, len(legs), "" if len(legs) == 1 else "s",
                                                         "one price" if len(legs) == 1 else "both prices"))
        prices: Tuple[Decimal, ...] = fill.legs
        if len(legs) == 2 and legs[1].get("opens"):
            net, direction = recs.implied_net(legs, prices)
            words.append("net %s %s" % (_price(net), direction))
            if entry.get("direction") and direction != entry["direction"]:
                words.append("net %s %s, the card was a %s: check the order before you save" % (
                    _price(net), direction.upper(), entry["direction"]))
    elif fill.estimate:
        prices = est_prices(entry, fill)
        words.append("split from the %s quote: %s and %s, tagged %s until you correct it" % (
            "posted", _price(prices[0]), _price(prices[1]), recs.SPLIT_EST_TAG))
    elif len(legs) == 1:
        prices = (fill.net,)  # type: ignore[assignment]
    else:
        card = " (the card: net %s %s)" % (entry["direction"], entry["net"]) if entry.get("net") else ""
        got = "%s%s" % (_price(fill.net), " " + ("debit" if entry.get("direction") == "credit" else "credit")
                        if fill.flipped else "")  # type: ignore[arg-type]
        raise Refusal("#%d: net %s saves nothing%s; type both prices, the leg you close first: %dd <close price> "
                      "<new price>, or %dd %s est to split it from the posted quote" % (number, got, card, number,
                                                                                         number, got))
    if not legs:
        raise Refusal("#%d names no leg to record: tell Position Control the fill" % number)
    try:
        with open(desk.paths.positions_csv, encoding="utf-8") as handle:
            text = handle.read()
    except OSError as exc:
        raise ToolError("io_error", "cannot read positions.csv: %s" % exc) from None
    try:
        draft = recs.draft_rows(text, str(entry.get("group_id") or entry["trade_id"]), legs, prices, fill.quantity,
                                desk.et_date, fill.estimate)
    except recs.DraftRefused as exc:
        raise Refusal("#%d: %s" % (number, exc)) from None
    words.extend(draft.words)
    part = any(word.endswith(" done") for word in draft.words)
    record = record_of(desk, entry, "done", fill=note, part=part, rows=len(draft.rows),
                       positions_sha=hashlib.sha256(text.encode("utf-8")).hexdigest())
    path = desk.append(record)
    lines = ["#%d recorded as done%s. Draft for positions.csv (Position Control saves it on your tap):"
             % (number, " (%s)" % "; ".join(words) if words else "")]
    header = list(draft.rows[0]) if draft.rows else []
    lines.append(",".join(header))
    lines.extend(",".join(row.get(name, "") for name in header) for row in draft.rows)
    if part:
        lines.append("#%d stays open: %s" % (number, "; ".join(word for word in draft.words if word.endswith(" done"))))
    payload = {"result": "recorded", "number": number, "record": record, "path": [path],
               "draft": {"rows": draft.rows, "text": draft.text, "words": words}}
    return payload, lines


def _price(value: Optional[Decimal]) -> str:
    return "?" if value is None else "%.2f" % value if value == value.quantize(Decimal("0.01")) else str(value)


def do_simple(desk: Desk, command: str, number: int, reason: Optional[str]) -> Tuple[Dict[str, Any], List[str]]:
    entry = desk.entry(number)
    kind = entry.get("kind") or ""
    allowed = {"let-happen": ("forced",), "alert-set": ("hold",), "skip": ("trade", "hold", "settle")}[command]
    if kind not in allowed:
        if command == "skip" and kind == "forced":
            raise Refusal("#%d cannot be skipped: %ds lets it happen (asks your tap) · %dd if you traded"
                          % (number, number, number))
        offered = " · ".join("%d%s" % (number, k) for k in recs.CARD_LETTERS.get(kind, {}) if k != "u")
        raise Refusal("#%d takes %s" % (number, offered))
    record = record_of(desk, entry, command, reason=reason)
    path = desk.append(record)
    words = {"let-happen": "recorded: you let it happen; the card stops",
             "alert-set": "recorded: alert set; the card stays quiet until it changes materially",
             "skip": "skipped until it changes materially"}[command]
    return {"result": "recorded", "number": number, "record": record, "path": [path]}, \
        ["#%d %s · undo %du today" % (number, words, number)]


def do_undo(desk: Desk, number: int) -> Tuple[Dict[str, Any], List[str]]:
    last, why = recs.undoable(desk.records, number, desk.et_date)
    if last is None:
        raise Refusal(why)
    entry = recs.entry_by_number(desk.open_state, number) or {"number": number, "trade_id": last.get("trade_id")}
    record = record_of(desk, entry, "undo", undoes=last.get("command"))
    path = desk.append(record)
    return {"result": "recorded", "number": number, "record": record, "path": [path]}, \
        ["#%d: %s undone; the card posts again at the next run" % (number, recs.PAST.get(str(last.get("command")),
                                                                                         last.get("command")))]


def do_print(desk: Desk, command: str, number: int) -> Tuple[Dict[str, Any], List[str]]:
    entry = desk.entry(number)
    if command == "retry" and entry.get("kind") != "unpriced":
        raise Refusal("#%d is a card, not an unpriced line: %dc for other choices" % (number, number))
    if command == "choices" and entry.get("kind") not in ("trade", "hold", "forced", "let"):
        raise Refusal("#%d: %dr to retry the pricing" % (number, number))
    line = ROLL_TOOL % (entry.get("group_id") or entry["trade_id"])
    return {"result": "printed", "number": number, "command": line}, [line]


def do_recommend(desk: Desk, switch: str) -> Tuple[Dict[str, Any], List[str]]:
    paths = desk.paths
    written: List[str] = []
    try:
        with open(paths.structuring_toml, encoding="utf-8") as handle:
            text = handle.read()
    except FileNotFoundError:
        raise ToolError("criteria_missing", "structuring.toml not found: set up your criteria first") from None
    value = "true" if switch == "on" else "false"
    section = re.search(r"(?m)^\[recommend\]\s*$", text)
    if section is None:
        new_text = text.rstrip("\n") + "\n\n[recommend]\nenabled = %s\n" % value
    else:
        end = re.search(r"(?m)^\[", text[section.end():])
        body_end = section.end() + (end.start() if end else len(text) - section.end())
        body = text[section.end():body_end]
        if re.search(r"(?m)^enabled\s*=", body):
            body = re.sub(r"(?m)^enabled\s*=.*$", "enabled = %s" % value, body, count=1)
        else:
            body = "\nenabled = %s" % value + body
        new_text = text[:section.end()] + body + text[body_end:]
    with state.locked(paths.lock_path):
        if new_text != text:
            state.atomic_write_text(paths.structuring_toml, new_text)
            written.append(paths.relative(paths.structuring_toml))
        if switch == "on":
            with open(paths.desk_toml, encoding="utf-8") as handle:
                desk_text = handle.read()
            if not re.search(r'"%s(?: [^"]*)?"' % re.escape(DISCLOSURE_ID), desk_text):
                entry = '"%s %s"' % (DISCLOSURE_ID, desk.et_date.isoformat())
                updated, count = re.subn(r"disclosures_acknowledged\s*=\s*\[\s*(\]?)",
                                         lambda m: "disclosures_acknowledged = [%s%s" % (
                                             entry, "]" if m.group(1) else ", "), desk_text, count=1)
                if count != 1:
                    raise ToolError("desk_toml", "desk.toml has no disclosures_acknowledged list")
                state.atomic_write_text(paths.desk_toml, updated)
                written.append(paths.relative(paths.desk_toml))
    line = ("Recommendations %s%s. Acknowledge the change: ack.py config --owner-tapped"
            % (switch, " (no change)" if not written else ""))
    return {"result": "switched", "path": written}, [line]


def fail(args: Any, version: str, now: datetime.datetime, code: str, message: str) -> int:
    if args.json:
        print(contract.json_dumps(contract.error_envelope(TOOL, version, code, message,
                                                          contract.status_for(contract.EXIT_ERROR),
                                                          generated_at=now)))
    else:
        print("error: %s: %s" % (code, message), file=sys.stderr)
    return contract.EXIT_ERROR


def main(argv: Optional[Sequence[str]] = None) -> int:
    version = release_version()
    parser = build_parser(version)
    args = parser.parse_args(argv)
    if args.schema:
        print(contract.json_dumps(parser.schema(OUTPUT, NETWORK_ACCESS)))
        return contract.EXIT_QUIET
    validate(parser, args)
    now = args.now or state.utc_now()
    try:
        paths = desk_paths.for_root(args.desk_root)
    except desk_paths.DeskPathsError as exc:
        return fail(args, version, now, "desk_root", str(exc))
    code = contract.EXIT_QUIET
    try:
        desk = Desk(paths, now)
        action = args.action
        if action == "reply":
            payload, lines = do_reply(desk, args.target)
        elif action == "show":
            payload, lines = do_show(desk, args.number)
        elif action == "done":
            payload, lines = do_done(desk, args.number, args.fill or "")
        elif action in ("let-happen", "alert-set", "skip"):
            payload, lines = do_simple(desk, action, args.number, args.reason)
        elif action == "undo":
            payload, lines = do_undo(desk, args.number)
        elif action in ("choices", "retry"):
            payload, lines = do_print(desk, action, args.number)
        else:
            payload, lines = do_recommend(desk, args.target)
    except Refusal as exc:
        payload, lines = {"result": "refuse", "why": str(exc), "number": getattr(args, "number", None)}, [str(exc)]
        code = contract.EXIT_UNAVAILABLE
    except ToolError as exc:
        return fail(args, version, now, exc.code, exc.message)
    except state.LockBusy as exc:
        return fail(args, version, now, "lock_busy", str(exc))
    except OSError as exc:
        return fail(args, version, now, "io_error", "cannot read or write under the desk root: %s" % exc)
    payload = dict(payload, action=args.action, lines=lines)
    if args.json:
        print(contract.json_dumps(contract.envelope(TOOL, version, payload, generated_at=now,
                                                   status=contract.status_for(code))))
    else:
        print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
