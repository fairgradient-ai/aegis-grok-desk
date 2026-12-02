"""Schema 2 of ``aegis_desk.routines``: the manifest rules, the certain slot and the status line, missed runs counted
from the schedule, and the deadline-day gate (2.0 section C, 2.1 section 4.4). The manifest under test is
``tests/fixtures/routines/manifest_v2.toml``."""

from __future__ import annotations

# isort: off
import tests._path  # noqa: F401
# isort: on

import datetime
import os
import unittest
from typing import Any, Dict, List

from aegis_desk import alert_lint, market_clock, routines

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MANIFEST = os.path.join(ROOT, "tests", "fixtures", "routines", "manifest_v2.toml")


def et(text: str) -> datetime.datetime:
    return market_clock.from_et(datetime.datetime.fromisoformat(text))


def load() -> routines.Manifest:
    return routines.load_manifest(MANIFEST)


def text() -> str:
    with open(MANIFEST, encoding="utf-8") as handle:
        return handle.read()


def record(routine_id: str, slot: str, when: str, quiet: bool = False) -> Dict[str, Any]:
    return {"routine_id": routine_id, "scheduled_et": slot, "run_utc": et(when).isoformat(),
            "message_sha256": None if quiet else "0" * 64}


class ManifestSchema2(unittest.TestCase):
    def test_parses(self) -> None:
        manifest = load()
        self.assertEqual(2, manifest.schema_version)
        self.assertEqual(("plan", "check", "close", "weekly"), manifest.routine_ids)
        self.assertEqual(21, routines.budget(manifest, "lean"))
        self.assertEqual(routines.budget(manifest, "lean"), routines.budget(manifest, "active"))
        check = manifest.by_id("check")
        self.assertEqual(("11:45", "14:15"), check.slots())
        self.assertEqual(("14:15",), check.early_close_skip)
        self.assertEqual(("compose",), check.post)
        self.assertEqual(routines.SCHEMA_VERSION_2, check.schema)
        self.assertLessEqual(len(manifest.routines), 5)

    def test_refusals(self) -> None:
        cases = {
            "compose not last": ('"decisions --run plan", "compose --plan"]', '"compose --plan", "decisions --run plan"]'),
            "book_check": ('"desk_doctor --quick", "csv_recon"', '"desk_doctor --quick", "book_check --post"'),
            "posts": ('posts = "changes"', 'posts = "fired"'),
            "skip slot": ('early_close_skip = ["14:15"]', 'early_close_skip = ["13:00"]'),
            "unknown key": ('posts = "changes"', 'posts = "changes"\nprofiles = ["lean"]'),
            "delay window": ('et = ["10:15"]', 'et = ["09:45"]'),
            "json flag": ('"assignment_watch", "decisions --run plan"', '"assignment_watch --json", "decisions --run plan"'),
        }
        for name, (old, new) in cases.items():
            with self.subTest(name=name):
                self.assertIn(old, text())
                with self.assertRaises(routines.ManifestError):
                    routines.parse_manifest_text(text().replace(old, new, 1))

    def test_schema_1_keys_refused_in_schema_2(self) -> None:
        with self.assertRaises(routines.ManifestError):
            routines.parse_manifest_text(text().replace("schema_version = 2", "schema_version = 2\n[profiles]"))

    def test_shipped_manifest_still_parses(self) -> None:
        self.assertEqual(1, routines.load_manifest().schema_version)

    def test_shipped_v2_schedule_is_the_fixture(self) -> None:
        """``routines/manifest-v2.toml`` (the one Bot's schedule) is the fixture under test, comments aside."""
        shipped = routines.load_manifest(routines.manifest_v2_path())
        self.assertEqual(load().routines, shipped.routines)
        self.assertEqual(os.path.join(ROOT, "routines", "manifest-v2.toml"), routines.manifest_v2_path())

    def test_routine_reads_each_id_from_its_manifest(self) -> None:
        import routine
        self.assertEqual(2, routine.load_for("plan").schema_version)
        self.assertEqual(2, routine.load_for("weekly").schema_version)
        self.assertEqual(1, routine.load_for("book-check").schema_version)
        self.assertEqual(1, routine.load_for(None).schema_version)


class StatusLine(unittest.TestCase):
    def line(self, when: str, deadline: bool = False, heartbeat: bool = False) -> str:
        return routines.status_line(load(), et(when), deadline, heartbeat)

    def test_spec_samples(self) -> None:
        dot = " · "
        samples = {
            ("2026-11-03T10:22", False): "Quiet checks 11:45, 14:15" + dot + "Next certain: Close" + dot +
            "no message by Tue 17:30 ET means stopped",
            ("2026-11-18T14:46", False): "Next certain: Close" + dot + "no message by Wed 17:30 ET means stopped",
            ("2026-11-03T16:52", False): "Next certain: Plan" + dot + "no message by Wed 11:00 ET means stopped",
            ("2026-11-20T10:31", True): "Deadline day" + dot + "Next certain: 11:45 check" + dot +
            "no message by Fri 12:30 ET means stopped",
        }
        for (when, deadline), expected in samples.items():
            with self.subTest(when=when):
                line = self.line(when, deadline)
                self.assertEqual(expected, line)
                self.assertTrue(alert_lint.RECOMMENDATION_STATUS_RE.match(line))

    def test_deadman_rounds_up_to_the_half_hour(self) -> None:
        for slot, expected in (("10:15", "11:00"), ("11:45", "12:30"), ("14:15", "15:00"), ("16:40", "17:30"),
                               ("10:00", "11:00")):
            with self.subTest(slot=slot):
                self.assertEqual(expected, routines.deadman_et(et("2026-11-03T%s" % slot)).strftime("%H:%M"))

    def test_friday_close_names_the_weekly_and_saturday_names_monday(self) -> None:
        self.assertIn("Next certain: Weekly", self.line("2026-11-06T16:52"))
        self.assertIn("no message by Sat 11:00 ET", self.line("2026-11-06T16:52"))
        self.assertIn("Next certain: Plan · no message by Mon 11:00 ET", self.line("2026-11-07T10:20"))

    def test_holiday_is_skipped(self) -> None:
        self.assertIn("Plan \u00b7 no message by Fri 11:00 ET", self.line("2026-11-25T16:52"))  # Thanksgiving: no Plan

    def test_early_close_skips_the_1415_check(self) -> None:
        self.assertTrue(self.line("2026-11-27T10:20").startswith("Quiet check 11:45 ·"))
        self.assertIn("Deadline day · Next certain: 11:45 check", self.line("2026-11-27T10:20", True))
        self.assertIn("Next certain: Close", self.line("2026-11-27T12:00", True))

    def test_heartbeat_makes_checks_certain(self) -> None:
        self.assertIn("Next certain: 11:45 check", self.line("2026-11-03T10:22", heartbeat=True))

    def test_certain_slot_walk(self) -> None:
        """Every slot of a week: the slot the line names is one whose run cannot be quiet."""
        manifest = load()
        day = datetime.date(2026, 11, 16)
        for offset in range(7):
            date = day + datetime.timedelta(days=offset)
            for slot in routines.slots_on(manifest, date):
                for deadline in (False, True):
                    with self.subTest(slot=slot.scheduled_et, date=date, deadline=deadline):
                        certain = routines.next_certain_slot(manifest, slot.scheduled_utc, deadline)
                        self.assertIsNotNone(certain)
                        self.assertGreater(certain.scheduled_utc, slot.scheduled_utc)
                        same_day = market_clock.to_et(certain.scheduled_utc).date() == date
                        self.assertTrue(routines.is_certain(manifest, certain.routine_id, deadline and same_day,
                                                            False))
                        if not deadline:
                            self.assertNotEqual("check", certain.routine_id)

    def test_no_certain_slot_falls_back(self) -> None:
        empty = routines.parse_manifest_text("schema_version = 2\n")
        self.assertEqual(routines.FALLBACK_STATUS, routines.status_line(empty, et("2026-11-03T10:22"), False))


class MissedSlots(unittest.TestCase):
    def missed(self, records: List[Dict[str, Any]], since: str, now: str) -> List[str]:
        found = routines.missed_slots(load(), records, et(since), et(now))
        return ["%s %s %s" % (slot.routine_id, slot.scheduled_et, market_clock.to_et(slot.scheduled_utc).date())
                for slot in found]

    def test_normal_weekend(self) -> None:
        records = [record("close", "16:40", "2026-11-06T16:45"), record("weekly", "10:00", "2026-11-07T10:05")]
        self.assertEqual([], self.missed(records, "2026-11-06T16:45", "2026-11-09T10:20"))

    def test_holiday_monday(self) -> None:
        records = [record("close", "16:40", "2026-01-16T16:45"), record("weekly", "10:00", "2026-01-17T10:05")]
        self.assertEqual([], self.missed(records, "2026-01-16T16:45", "2026-01-20T10:20"))

    def test_wednesday_to_friday_pause(self) -> None:
        records = [record("check", "11:45", "2026-11-04T11:50")]
        got = self.missed(records, "2026-11-04T11:50", "2026-11-06T10:20")
        self.assertEqual(["check 14:15 2026-11-04", "close 16:40 2026-11-04", "plan 10:15 2026-11-05",
                          "check 11:45 2026-11-05", "check 14:15 2026-11-05", "close 16:40 2026-11-05"], got)

    def test_grace_before_counting(self) -> None:
        self.assertEqual([], self.missed([], "2026-11-03T10:00", "2026-11-03T10:59"))
        self.assertEqual(["plan 10:15 2026-11-03"], self.missed([], "2026-11-03T10:00", "2026-11-03T11:00"))


class DeadlineGate(unittest.TestCase):
    @staticmethod
    def leg(delta: Any = 0.05, itm: Any = False, quality: str = "ok", **extra: Any) -> Dict[str, Any]:
        leg = {"itm": itm, "greeks_quality": quality, "greeks": {"delta": delta}}
        leg.update(extra)
        return leg

    def test_leg_in_play(self) -> None:
        self.assertTrue(routines.leg_in_play(self.leg(0.06)))
        self.assertTrue(routines.leg_in_play(self.leg(-0.01)))
        self.assertFalse(routines.leg_in_play(self.leg(0.009)))
        self.assertFalse(routines.leg_in_play(self.leg(0.001)))
        self.assertTrue(routines.leg_in_play(self.leg(0.001, itm=True)))
        self.assertTrue(routines.leg_in_play(self.leg(0.001, itm=None)))
        self.assertTrue(routines.leg_in_play(self.leg(0.001, quality="failed")))
        self.assertTrue(routines.leg_in_play(self.leg(None)))
        self.assertTrue(routines.leg_in_play(self.leg(0.001, quarantined=True)))
        self.assertTrue(routines.leg_in_play(self.leg(0.001, near_boundary=True)))
        self.assertFalse(routines.leg_in_play(self.leg(0.009), min_delta=0.01))
        self.assertTrue(routines.leg_in_play(self.leg(0.0001), min_delta=0))

    def test_deadline_day(self) -> None:
        far = [self.leg(0.001)]
        self.assertFalse(routines.deadline_day(far, 0, False, True))
        self.assertTrue(routines.deadline_day(far, 0, True, True))       # sticky
        self.assertTrue(routines.deadline_day(far, 1, False, True))      # dividend tier
        self.assertTrue(routines.deadline_day(far, 0, False, False))     # no snapshot
        self.assertFalse(routines.deadline_day([], 0, False, False))     # nothing expiring
        self.assertTrue(routines.deadline_day([self.leg(0.07)], 0, False, True))  # the attack day's WMT call


if __name__ == "__main__":
    unittest.main()
