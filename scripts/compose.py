#!/usr/bin/env python3
"""compose.py: the last step of every schema-2 routine: the one message it posts, never silent.

Usage::

    python3 scripts/compose.py (--plan | --check | --close | --weekly) [--json] [--schema] [--timeout S]
        [--desk-root DIR] [--offline] [--now ISO-8601-UTC]

Reads the step artifacts this routine run wrote (``reports/routines/<ET date>/steps/<slug>.json``: ``decisions-run-
plan``, ``book-snapshot``, ``trigger_levels-from-snapshot``, ``csv_recon`` ...), the card numbers in
``state/recs/open.json``, the day state ``state/recs/day.json``, the heartbeat history and the routine manifest, and
prints exactly one message through ``aegis_desk.cards``, ending in the status line of ``aegis_desk.routines``.

* ``--plan`` and ``--check``: the cards of ``decisions.py``, numbered once and kept (``cards.ensure_numbers``). A
  check prints ``quiet`` unless it has news: a new or changed card, a forced card, a data problem, a Book line, a
  missed run, or a deadline day (a check is certain to post on a deadline day, so the status line can name it).
* ``--close``: the open P/L, the cards still open, the broker-alert diff against the standing set
  (``cards.alert_diff``: a level is removed only with a proven cause), the runs today and the status line.
* ``--weekly``: the P/L, the week's runs, whether the positions reconciled, the cards still open.

A missing or failed step artifact is never an error: its renderer prints its degraded line (no P/L line, "Desk
degraded", "expiry facts not available", "not refreshed tonight"). Missed runs are counted from the schedule
(``routines.missed_slots``) and lead the message. Any exception still prints a message: layer 1
(``cards.fallback_message``, which needs only the manifest and the clock), else layer 2 (``cards.LAYER2_TEXT``,
standard library only). The deadline-day gate (``routines.deadline_day``) is sticky for the ET day in
``state/recs/day.json``.

Writes only under ``state/recs/`` (``open.json``, ``day.json``, ``alerts.json``), under the desk lock. Exit code is
always 0: the promised message must post. ``--json`` payload: as ``--schema`` describes. The desk never places,
modifies or cancels orders.
"""

from __future__ import annotations

from aegis_desk import contract

contract.python_floor_check(tool="compose")

import datetime  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import sys  # noqa: E402
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple  # noqa: E402

from aegis_desk import cards, desk_paths, heartbeat, market_clock, recs, routines, signals, state  # noqa: E402
from aegis_desk.version import release_version  # noqa: E402

TOOL = "compose"
DESCRIPTION = ("the one message of a schema-2 routine (Plan, check, Close, Weekly) from this run's step artifacts, "
               "ending in the status line; never silent: a crash still prints a fallback message")
NETWORK_ACCESS = "none (reads this run's step artifacts and the desk's state files)"
KINDS: Tuple[str, ...] = ("plan", "check", "close", "weekly")
MANIFEST_PATH: Optional[str] = None
"""The manifest compose reads; ``None`` is this checkout's ``routines/manifest-v2.toml`` (the test seam)."""
RUNS_SUBDIR = "routines"
STEPS_SUBDIR = "steps"
QUIET_LINE = "quiet"
EXPIRY_UNKNOWN_LINE = "Expiry facts not available: check your broker for anything expiring today"
NO_DECISIONS_LINE = "Cards not re-checked this run (the decisions step failed); open cards: %s"
OUTPUT: Dict[str, Any] = {
    "kind": " | ".join(KINDS),
    "message": "string (the text the routine posts; 'quiet' for a check with no news)",
    "emitted": ["string (every number the message prints: the recommendation lint's list)"],
    "quiet": "boolean",
    "deadline_day": "boolean (sticky for the ET day)",
    "missed": ["'<routine> <HH:MM> <YYYY-MM-DD>' (slots with no run record since the last run)"],
    "layer": "0 (normal) | 1 (fallback) | 2 (fallback, standard library only)",
    "error": "string | null (the exception's class when a fallback printed)",
    "written": ["desk-root relative paths written"],
}


def build_parser(version: str) -> contract.ReadOnlyParser:
    parser = contract.ReadOnlyParser(tool=TOOL, tool_version=version, description=DESCRIPTION)
    group = parser.add_mutually_exclusive_group()
    # Literal flags, one call each: check_manifests reads them statically to verify the manifest's chains.
    group.add_argument("--plan", dest="kind", action="store_const", const="plan", help="the plan message")
    group.add_argument("--check", dest="kind", action="store_const", const="check", help="the check message")
    group.add_argument("--close", dest="kind", action="store_const", const="close", help="the close message")
    group.add_argument("--weekly", dest="kind", action="store_const", const="weekly", help="the weekly message")
    return parser


# ---------------------------------------------------------------------------------------------------------------
# Inputs


def recs_path(paths: desk_paths.DeskPaths, name: str) -> str:
    return os.path.join(paths.state_dir, "recs", name)


def read_state(paths: desk_paths.DeskPaths, name: str) -> Dict[str, Any]:
    raw, status = state.read_json(recs_path(paths, name))
    return raw if status == state.STATUS_OK and isinstance(raw, dict) else {}


def load_step(paths: desk_paths.DeskPaths, et_date: datetime.date, slug: str) -> Optional[Dict[str, Any]]:
    """The payload of one step artifact of today's runs; None when missing, unparsable or an error envelope."""
    path = os.path.join(paths.reports_dir, RUNS_SUBDIR, et_date.isoformat(), STEPS_SUBDIR, slug + ".json")
    try:
        with open(path, encoding="utf-8") as handle:
            envelope = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(envelope, dict) or not isinstance(envelope.get("payload"), dict):
        return None
    return envelope["payload"]


def history(paths: desk_paths.DeskPaths) -> List[Dict[str, Any]]:
    records, _status, _bad = signals.read_journal(heartbeat.history_path(paths))
    return [record for record in records if isinstance(record, dict)]


def last_run_before(records: Sequence[Mapping[str, Any]], ids: Sequence[str],
                    now: datetime.datetime) -> Optional[datetime.datetime]:
    latest = None
    for record in records:
        if record.get("routine_id") not in ids:
            continue
        try:
            run = contract.parse_utc_instant(record.get("run_utc"), "run_utc")
        except ValueError:
            continue
        if run < now and (latest is None or run > latest):
            latest = run
    return latest


def manifest() -> routines.Manifest:
    return routines.load_manifest(MANIFEST_PATH if MANIFEST_PATH is not None else routines.manifest_v2_path())


# ---------------------------------------------------------------------------------------------------------------
# Facts


def deadline_today(paths: desk_paths.DeskPaths, et_date: datetime.date, snapshot: Optional[Mapping[str, Any]],
                   decisions: Optional[Mapping[str, Any]], day: Mapping[str, Any]) -> bool:
    """The gate of ``routines.deadline_day`` over the snapshot's option legs inside the force window; no decisions
    payload or no snapshot with legs to judge counts as a deadline day (unknown is in play)."""
    sticky = day.get("et_date") == et_date.isoformat() and bool(day.get("deadline_day"))
    force_days = int(((decisions or {}).get("playbook") or {}).get("expiry_force_days", 1))
    legs = [leg for leg in (snapshot or {}).get("legs") or () if leg.get("instrument_type") == "option"
            and leg.get("status") == "open" and isinstance(leg.get("dte_trading"), int)
            and leg["dte_trading"] <= force_days]
    forced = any(item.get("forced") for item in (decisions or {}).get("decisions") or ())
    if decisions is None:
        return True
    return forced or routines.deadline_day(legs, 0, sticky, snapshot is not None)


def open_cards(open_state: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """The cards still open, by number (a retryable unpriced line has a number but is not a card)."""
    cards_state = open_state.get("cards") or {}
    out = [dict(entry, trade_id=trade_id) for trade_id, entry in cards_state.items() if entry.get("open")
           and entry.get("kind") != "unpriced"]
    return sorted(out, key=lambda entry: int(entry.get("number") or 0))


def missed_names(found: Sequence[routines.Slot], schedule: routines.Manifest) -> List[Tuple[str, datetime.datetime]]:
    out = []
    for slot in found:
        name = routines.CertainSlot(slot.routine_id, slot.scheduled_et, slot.scheduled_utc).name
        out.append((name, market_clock.to_et(slot.scheduled_utc)))
    return out


def ran_today(records: Sequence[Mapping[str, Any]], et_date: datetime.date, ids: Sequence[str]) -> List[Tuple[str, str]]:
    """(label, words) per run of a schema-2 routine today: ``("Plan", "10:22")``, ``("11:45", "quiet")``."""
    out = []
    seen = set()
    for record in records:
        if record.get("routine_id") not in ids:
            continue
        try:
            run = contract.parse_utc_instant(record.get("run_utc"), "run_utc")
        except ValueError:
            continue
        et_run = market_clock.to_et(run)
        key = (record.get("routine_id"), record.get("scheduled_et"))
        if et_run.date() != et_date or key in seen:
            continue
        seen.add(key)
        if record.get("routine_id") == "check":
            out.append((str(record.get("scheduled_et")), "quiet" if record.get("message_sha256") is None else "posted"))
        else:
            out.append((routines.SLOT_NAMES.get(str(record.get("routine_id")), str(record.get("routine_id"))),
                        et_run.strftime("%H:%M")))
    return out


# ---------------------------------------------------------------------------------------------------------------
# The renderers


class Run:
    """One compose run's inputs, read once."""

    def __init__(self, args: Any, now: datetime.datetime) -> None:
        self.args = args
        self.kind = args.kind
        self.now = now
        self.et_now = market_clock.to_et(now).replace(tzinfo=None)
        self.et_date = self.et_now.date()
        self.paths = desk_paths.for_root(args.desk_root)
        self.schedule = manifest()
        self.records = history(self.paths)
        self.ids = self.schedule.routine_ids
        self.day = read_state(self.paths, "day.json")
        self.open_state = read_state(self.paths, "open.json")
        self.written: List[str] = []

    def step(self, slug: str) -> Optional[Dict[str, Any]]:
        return load_step(self.paths, self.et_date, slug)

    def missed(self) -> List[routines.Slot]:
        since = last_run_before(self.records, self.ids, self.now)
        if since is None:
            return []
        own = [slot for slot in routines.missed_slots(self.schedule, self.records, since, self.now)]
        return [slot for slot in own if slot.scheduled_utc < self.now and not self.is_this_run(slot)]

    def is_this_run(self, slot: routines.Slot) -> bool:
        """The slot this compose run serves (its routine's latest slot today at or before now): recorded only after
        the message posts, so never missed by its own message, even when run late by hand."""
        routine = self.schedule.by_id(self.kind)
        if routine is None or slot.routine_id != self.kind:
            return False
        if market_clock.to_et(slot.scheduled_utc).date() != self.et_date:
            return False
        clock = self.et_now.strftime("%H:%M")
        earlier = [item for item in routine.slots() if item <= clock]
        return bool(earlier) and slot.scheduled_et == earlier[-1]

    def since_today(self) -> datetime.datetime:
        """Midnight ET today, or the desk's first schema-2 run when later (now, before any run): the slots before it
        are not missed (the routines did not exist yet)."""
        midnight = market_clock.from_et(datetime.datetime.combine(self.et_date, datetime.time(0, 0)))
        runs = []
        for record in self.records:
            if record.get("routine_id") not in self.ids:
                continue
            try:
                runs.append(contract.parse_utc_instant(record.get("run_utc"), "run_utc"))
            except ValueError:
                continue
        return max(midnight, min(runs) if runs else self.now)

    def save(self, name: str, document: Mapping[str, Any]) -> None:
        state.atomic_write_json(recs_path(self.paths, name), dict(document))
        self.written.append(os.path.relpath(recs_path(self.paths, name), self.paths.root))

    def check_slot(self) -> Optional[str]:
        routine = self.schedule.by_id("check")
        if routine is None:
            return None
        clock = self.et_now.strftime("%H:%M")
        earlier = [slot for slot in routine.slots() if slot <= clock]
        return earlier[-1] if earlier else routine.slots()[0]


def lifecycle(run: Run, decisions: Mapping[str, Any], numbers: Mapping[str, int], new_state: Dict[str, Any],
              identities: Mapping[str, str]) -> Tuple[set, bool]:
    """Fill each numbered card's ``open.json`` entry (what ``rec.py`` reads) and apply the owner's replies
    (``recs.resolved``): ``(hidden trade ids, whether a dismissed card came back)``."""
    mode = str(decisions.get("mode") or "")
    standing = recs.effective_replies(recs.read_journal(run.paths.journal_dir))
    hidden = set()
    reopened = False
    for decision in decisions.get("decisions") or ():
        trade_id = decision["trade_id"]
        entry = new_state["cards"].get(trade_id)
        if entry is None or trade_id not in numbers:
            continue
        legs = cards.close_legs(decision) if decision["action"] in ("CLOSE", "DECIDE") else []
        entry.update(recs.card_entry(decision, mode, legs))
        entry["title"] = cards.card_title(decision)
        entry["label"] = cards.ACTION_LABELS.get(decision["action"], "") if mode == "recommend" else ""
        entry["open"] = entry["kind"] is not None
        if decision["action"] in cards.CARD_ACTIONS:
            entry["lines"] = cards.render_card(cards.Text(), numbers[trade_id], decision, mode, run.et_date)
        entry.pop("resolved", None)
        reply = standing.get(int(entry["number"]))
        if entry["open"] and recs.resolved(dict(entry, trade_id=trade_id), reply, identities[trade_id],
                                           entry.get("net")):
            entry["open"] = False
            entry["resolved"] = reply["command"] if reply else None
            hidden.add(trade_id)
        elif reply and reply.get("command") in recs.DISMISSING and reply.get("identity") == identities[trade_id]:
            reopened = True
    return hidden, reopened


def replies_today(run: Run) -> List[Tuple[int, str, bool]]:
    """The replies standing today, for the Close: ``(number, words, undoable)``."""
    out = []
    for number, reply in sorted(recs.effective_replies(recs.read_journal(run.paths.journal_dir)).items()):
        if recs.et_date_of(reply) == run.et_date:
            out.append((number, recs.PAST.get(str(reply.get("command")), str(reply.get("command"))),
                        reply.get("command") != "done"))
    return out


def compose_cards(run: Run) -> Tuple[str, List[str], bool, bool, List[routines.Slot]]:
    """Plan or check: ``(text, emitted, quiet, deadline_day, missed)``."""
    decisions = run.step("decisions-run-%s" % run.kind)
    snapshot = run.step("book-snapshot")
    deadline = deadline_today(run.paths, run.et_date, snapshot, decisions, run.day)
    missed = run.missed()
    t = cards.Text()
    lead: List[str] = []
    words = cards.missed_lead(t, missed_names(missed, run.schedule))
    if words:
        lead.append(words)
    expiry_facts = run.step("expiry_checklist-week" if run.kind == "plan" else "expiry_checklist-final-call")
    if expiry_facts is None:
        lead.append(EXPIRY_UNKNOWN_LINE)
    status = routines.status_line(run.schedule, run.now, deadline)
    desk_state = "degraded" if decisions is None or snapshot is None else "late" if missed else "on"
    previous = run.open_state
    if decisions is None:
        open_now = open_cards(previous)
        numbers = ", ".join("#%d" % entry["number"] for entry in open_now) or "none"
        lead.append(NO_DECISIONS_LINE % numbers)
        payload: Dict[str, Any] = {"mode": "facts_only", "decisions": [], "book": cards.book_facts(snapshot or {})}
        text, emitted = cards.render(payload, {}, run=run.kind, et_now=run.et_now, status_line=status,
                                     desk_state=desk_state, check_slot=run.check_slot(), lead=lead)
        return text, emitted + t.emitted, False, deadline, missed
    identities = {d["trade_id"]: cards.identity_key(d) for d in decisions.get("decisions") or ()}
    numbers, new_state = cards.ensure_numbers(previous, cards.numbers_needed(decisions), identities)
    for trade_id, entry in new_state["cards"].items():
        entry["open"] = False
    hidden, reopened = lifecycle(run, decisions, numbers, new_state, identities)
    shown = dict(decisions, decisions=[d for d in decisions.get("decisions") or () if d["trade_id"] not in hidden])
    text, emitted = cards.render(shown, numbers, run=run.kind, et_now=run.et_now, status_line=status,
                                 desk_state=desk_state, check_slot=run.check_slot(), lead=lead)
    quiet = False
    if run.kind == "check":
        posted = run.day.get("posted") or {} if run.day.get("et_date") == run.et_date.isoformat() else {}
        changed = any(posted.get(trade_id) != identity for trade_id, identity in identities.items()
                      if identity.split("/")[0] in cards.CARD_ACTIONS and trade_id not in hidden)
        news = (changed or reopened or deadline or bool(missed) or expiry_facts is None
                or any((d.get("forced") and d["trade_id"] not in hidden) or d["action"] == "CHECK_DATA"
                       for d in decisions.get("decisions") or ())
                or any(note.get("post") for note in decisions.get("book_notes") or ()))
        quiet = not news
    with state.locked(run.paths.lock_path):
        run.save("open.json", new_state)
        posted_now = {trade_id: identity for trade_id, identity in identities.items()}
        run.save("day.json", {"et_date": run.et_date.isoformat(), "deadline_day": deadline, "posted": posted_now,
                              "standing": run.day.get("standing") if run.day.get("et_date") else None})
    return text, emitted + t.emitted, quiet, deadline, missed


def compose_close(run: Run) -> Tuple[str, List[str], bool, bool, List[routines.Slot]]:
    snapshot = run.step("book-snapshot-report")
    levels = run.step("trigger_levels-from-snapshot")
    missed = run.missed()
    t = cards.Text()
    lead = cards.missed_lead(t, missed_names(missed, run.schedule))
    alerts_state = read_state(run.paths, "alerts.json")
    previous = None
    if isinstance(alerts_state.get("standing"), list):
        previous = {tuple(item["key"]): cards.Level(item["text"], item["level"], bool(item.get("near")))
                    for item in alerts_state["standing"] if isinstance(item, dict) and len(item.get("key") or ()) == 3}
    diff = None
    if levels is not None:
        diff = cards.alert_diff(previous, cards.levels_from_trigger_payload(levels), {}, frozenset(), True)
    status = routines.status_line(run.schedule, run.now, False)
    today_missed = [slot.scheduled_et for slot in routines.missed_slots(run.schedule, run.records,
                                                                         run.since_today(), run.now)
                    if not run.is_this_run(slot)]
    text, emitted = cards.render_close(
        et_now=run.et_now, book=None if snapshot is None else cards.book_facts(snapshot),
        open_cards=open_cards(run.open_state), diff=diff, replies=replies_today(run), ran=ran_today(run.records, run.et_date, run.ids),
        missed=today_missed, status_line=status, lead=lead,
        desk_state="degraded" if snapshot is None else "late" if missed else "on")
    if diff is not None:
        with state.locked(run.paths.lock_path):
            run.save("alerts.json", {"et_date": run.et_date.isoformat(), "standing": [
                {"key": list(key), "text": level.text, "level": level.level, "near": level.near}
                for key, level in sorted(diff.standing.items())]})
    return text, emitted + t.emitted, False, False, missed


def compose_weekly(run: Run) -> Tuple[str, List[str], bool, bool, List[routines.Slot]]:
    recon = run.step("csv_recon")
    week_start = run.et_date - datetime.timedelta(days=run.et_date.weekday())
    expected = sum(len(routines.slots_on(run.schedule, week_start + datetime.timedelta(days=offset)))
                   for offset in range(7) if week_start + datetime.timedelta(days=offset) <= run.et_date)
    ran = set()
    for record in run.records:
        try:
            when = market_clock.to_et(contract.parse_utc_instant(record.get("run_utc"), "run_utc")).date()
        except ValueError:
            continue
        if record.get("routine_id") in run.ids and week_start <= when <= run.et_date:
            ran.add((record.get("routine_id"), when, record.get("scheduled_et")))
    reconciled = None if recon is None else recon.get("exit_code", 0) in (0, None) and not recon.get("edits")
    status = routines.status_line(run.schedule, run.now, False)
    text, emitted = cards.render_weekly(et_now=run.et_now, book=None, open_cards=open_cards(run.open_state),
                                        runs=(min(len(ran) + 1, expected), expected), reconciled=reconciled,
                                        status_line=status)
    return text, emitted, False, False, []


RENDERERS = {"plan": compose_cards, "check": compose_cards, "close": compose_close, "weekly": compose_weekly}


def render(args: Any, now: datetime.datetime) -> Dict[str, Any]:
    run = Run(args, now)
    text, emitted, quiet, deadline, missed = RENDERERS[run.kind](run)
    return {"kind": run.kind, "message": QUIET_LINE if quiet else text, "emitted": [] if quiet else emitted,
            "quiet": quiet, "deadline_day": deadline,
            "missed": ["%s %s %s" % (slot.routine_id, slot.scheduled_et,
                                     market_clock.to_et(slot.scheduled_utc).date().isoformat()) for slot in missed],
            "layer": 0, "error": None, "written": run.written}


def fallback(kind: str, exc: BaseException, args: Any, now: datetime.datetime) -> Dict[str, Any]:
    """Layer 1 (the manifest and the clock), else layer 2 (standard library only)."""
    name = type(exc).__name__
    try:
        numbers: List[int] = []
        try:
            numbers = [int(entry["number"]) for entry in open_cards(read_state(desk_paths.for_root(args.desk_root),
                                                                               "open.json"))]
        except Exception:  # noqa: BLE001 - the card list is optional in layer 1
            numbers = []
        status = routines.status_line(manifest(), now, True)
        text = cards.fallback_message(kind, name, numbers, et_now=market_clock.to_et(now).replace(tzinfo=None),
                                      status=status)
        layer = 1
    except Exception:  # noqa: BLE001 - layer 2 cannot fail the same way
        text = cards.LAYER2_TEXT % (cards.KIND_WORD.get(kind, "PLAN"), now.strftime("%H:%M"))
        layer = 2
    return {"kind": kind, "message": text, "emitted": [], "quiet": False, "deadline_day": True, "missed": [],
            "layer": layer, "error": name, "written": []}


def main(argv: Optional[Sequence[str]] = None) -> int:
    version = release_version()
    parser = build_parser(version)
    args = parser.parse_args(argv)
    if args.schema:
        print(contract.json_dumps(parser.schema(OUTPUT, NETWORK_ACCESS)))
        return contract.EXIT_QUIET
    if args.kind is None:
        parser.error("one of --plan, --check, --close, --weekly is required")
    now = args.now or state.utc_now()
    try:
        payload = render(args, now)
    except Exception as exc:  # noqa: BLE001 - the promised message must still post
        payload = fallback(args.kind, exc, args, now)
    if args.json:
        print(contract.json_dumps(contract.envelope(TOOL, version, payload, generated_at=now)))
    else:
        print(payload["message"])
    return contract.EXIT_QUIET


if __name__ == "__main__":
    sys.exit(main())
