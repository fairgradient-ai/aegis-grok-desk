#!/usr/bin/env python3
"""desk_status.py: is the desk running? The status block, from the schedule and the run records (on demand).

Usage::

    python3 scripts/desk_status.py [--json] [--schema] [--timeout S] [--desk-root DIR] [--offline] [--now ISO-8601-UTC]

Reads the schema-2 routine manifest, the heartbeat history (``state/heartbeat/history.jsonl``) and the open cards
(``state/recs/open.json``) and prints the block the owner gets on "status"::

    AEGIS STATUS · Wed Nov 4 · 13:02 ET · Desk on
    Running. Last run: 11:45 check (started 11:58, quiet).
    Today: Plan 10:24 posted · 11:45 quiet · 14:15 next · Close 16:40 certain
    This week: 6 of 6 runs · open cards: #42
    Next certain: Close · no message by Wed 17:30 ET means stopped

The state word is "Desk late" when a slot of this week has no run record 45 minutes after it
(``routines.missed_slots``: counted from the schedule, never from the wall clock alone), else "Desk on". Slots before
the desk's first schema-2 run are never missed and are left out of the day (a desk updated in the afternoon is not
late for that morning). Prose is laid out in Markdown (``aegis_desk.present``); ``--json`` keeps the plain text.
The status line is the same function every message ends with (``routines.status_line``); the deadline day is the
one compose recorded today in ``state/recs/day.json``. Writes nothing; makes no network request. Exit codes: 0, or
20 when a run was missed this week; 1 when the manifest cannot be read. ``--json`` payload: as ``--schema``
describes. The desk never places, modifies or cancels orders.
"""

from __future__ import annotations

from aegis_desk import contract

contract.python_floor_check(tool="desk_status")

import datetime  # noqa: E402
import sys  # noqa: E402
from typing import Any, Dict, List, Optional, Sequence, Tuple  # noqa: E402

import compose  # noqa: E402
from aegis_desk import cards, desk_paths, market_clock, present, routines, state  # noqa: E402
from aegis_desk.version import release_version  # noqa: E402

TOOL = "desk_status"
DESCRIPTION = ("is the desk running: last run, today's slots, this week's runs, open cards and the next message that "
               "is certain to come, from the schedule and the run records")
NETWORK_ACCESS = "none"
OUTPUT: Dict[str, Any] = {
    "desk_state": "on | late",
    "last_run": "{routine, slot, started_et, posted} | null",
    "today": [{"routine": "string", "slot": "HH:MM", "words": "posted | quiet | next | certain | missed | later"}],
    "week": {"ran": "integer", "expected": "integer (slots due so far this week)"},
    "missed": ["'<routine> <HH:MM> <YYYY-MM-DD>'"],
    "open_cards": ["integer"],
    "deadline_day": "boolean (as compose recorded it today)",
    "message": "string (the block printed)",
    "emitted": ["string"],
}


def build_parser(version: str) -> contract.ReadOnlyParser:
    return contract.ReadOnlyParser(tool=TOOL, tool_version=version, description=DESCRIPTION)


def _runs(records: Sequence[Dict[str, Any]], ids: Sequence[str]) -> List[Tuple[datetime.datetime, Dict[str, Any]]]:
    out = []
    for record in records:
        if record.get("routine_id") not in ids:
            continue
        try:
            out.append((contract.parse_utc_instant(record.get("run_utc"), "run_utc"), record))
        except ValueError:
            continue
    return sorted(out, key=lambda item: item[0])


def status(desk_root: str, now: datetime.datetime) -> Dict[str, Any]:
    paths = desk_paths.for_root(desk_root)
    schedule = compose.manifest()
    records = compose.history(paths)
    runs = [item for item in _runs(records, schedule.routine_ids) if item[0] <= now]
    et_now = market_clock.to_et(now).replace(tzinfo=None)
    today = et_now.date()
    day = compose.read_state(paths, "day.json")
    deadline = day.get("et_date") == today.isoformat() and bool(day.get("deadline_day"))
    week_start = today - datetime.timedelta(days=today.weekday())
    started = runs[0][0] if runs else now
    since = max(market_clock.from_et(datetime.datetime.combine(week_start, datetime.time(0, 0))), started)
    missed = routines.missed_slots(schedule, records, since, now)
    done = {(record.get("routine_id"), market_clock.to_et(when).date(), record.get("scheduled_et")): (when, record)
            for when, record in runs}
    certain = routines.next_certain_slot(schedule, now, deadline)
    rows: List[Dict[str, Any]] = []
    shown: List[Tuple[str, str]] = []
    first_next = True
    for slot in routines.slots_on(schedule, today):
        if slot.scheduled_utc < started and (slot.routine_id, today, slot.scheduled_et) not in done:
            continue                             # before the desk's first run: not a slot it could miss
        name = routines.CertainSlot(slot.routine_id, slot.scheduled_et, slot.scheduled_utc).name
        found = done.get((slot.routine_id, today, slot.scheduled_et))
        if found is not None:
            words = "quiet" if found[1].get("message_sha256") is None else "posted"
            label = name if slot.routine_id != "check" else slot.scheduled_et
            text = ("%s %s" % (market_clock.to_et(found[0]).strftime("%H:%M"), words)) if slot.routine_id != "check" \
                else words
        elif slot in missed:
            words, label, text = "missed", name if slot.routine_id != "check" else slot.scheduled_et, "missed"
        elif certain is not None and slot.routine_id == certain.routine_id and slot.scheduled_et == certain.scheduled_et:
            words, label, text = "certain", name if slot.routine_id != "check" else slot.scheduled_et, \
                "%s certain" % slot.scheduled_et if slot.routine_id != "check" else "certain"
        elif first_next:
            words, label, text = "next", name if slot.routine_id != "check" else slot.scheduled_et, "next"
        else:
            words, label, text = "later", name if slot.routine_id != "check" else slot.scheduled_et, "later"
        if words in ("next", "certain"):
            first_next = False
        rows.append({"routine": slot.routine_id, "slot": slot.scheduled_et, "words": words})
        shown.append((label, text))
    expected = sum(1 for offset in range(7) for slot in routines.slots_on(schedule, week_start
                                                                        + datetime.timedelta(days=offset))
                   if started <= slot.scheduled_utc <= now)
    ran_week = sum(1 for key in done if week_start <= key[1] <= today)
    last = None
    if runs:
        when, record = runs[-1]
        rid = str(record.get("routine_id"))
        name = routines.CertainSlot(rid, str(record.get("scheduled_et")), when).name
        last = (name, market_clock.to_et(when).strftime("%H:%M"),
                "quiet" if record.get("message_sha256") is None else "posted")
    numbers = [int(entry["number"]) for entry in compose.open_cards(compose.read_state(paths, "open.json"))]
    desk_state = "late" if missed else "on"
    line = routines.status_line(schedule, now, deadline)
    text, emitted = cards.render_status(et_now=et_now, last_run=last, today=shown,
                                        week=(ran_week, max(expected, ran_week)), open_numbers=numbers,
                                        status_line=line, desk_state=desk_state)
    return {"desk_state": desk_state,
            "last_run": None if last is None else {"routine": runs[-1][1].get("routine_id"),
                                                   "slot": runs[-1][1].get("scheduled_et"), "started_et": last[1],
                                                   "posted": last[2] == "posted"},
            "today": rows, "week": {"ran": ran_week, "expected": max(expected, ran_week)},
            "missed": ["%s %s %s" % (slot.routine_id, slot.scheduled_et,
                                     market_clock.to_et(slot.scheduled_utc).date().isoformat()) for slot in missed],
            "open_cards": numbers, "deadline_day": deadline, "message": text, "emitted": emitted}


def main(argv: Optional[Sequence[str]] = None) -> int:
    version = release_version()
    parser = build_parser(version)
    args = parser.parse_args(argv)
    if args.schema:
        print(contract.json_dumps(parser.schema(OUTPUT, NETWORK_ACCESS)))
        return contract.EXIT_QUIET
    now = args.now or state.utc_now()
    try:
        payload = status(args.desk_root, now)
    except routines.ManifestError as exc:
        if args.json:
            print(contract.json_dumps(contract.error_envelope(TOOL, version, "manifest_invalid", str(exc),
                                                              contract.STATUS_ERROR, generated_at=now)))
        else:
            print("error: %s" % exc)
        return contract.EXIT_ERROR
    code = contract.EXIT_UNAVAILABLE if payload["missed"] else contract.EXIT_QUIET
    if args.json:
        print(contract.json_dumps(contract.envelope(TOOL, version, payload, generated_at=now,
                                                    status=contract.status_for(code) if code else contract.STATUS_OK)))
    else:
        print(present.markdown(payload["message"]))
    return code


if __name__ == "__main__":
    sys.exit(main())
