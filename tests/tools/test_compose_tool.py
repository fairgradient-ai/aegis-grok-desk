"""``compose.py``, ``desk_status.py`` and ``routine.py`` on a schema-2 manifest: the fixture desk's Plan, a quiet and
a posting check, the Close's alert diff, the degraded lines, the crash fallbacks, missed runs and the status block.
Every message must pass ``alert_lint.check_recommendation``. The manifest is
``tests/fixtures/routines/manifest_v2.toml`` (the seams ``compose.MANIFEST_PATH`` and ``routine.MANIFEST_PATH``)."""

from __future__ import annotations

# isort: off
import tests._path  # noqa: F401
# isort: on

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from typing import Any, Dict, Sequence, Tuple
from unittest import mock

import ack as ack_tool
import compose
import decisions
import desk_init as desk_init_tool
import desk_status
import routine
from aegis_desk import alert_lint, cards, desk_paths, heartbeat, market_clock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FIXTURE_DESK = os.path.join(ROOT, "tests", "fixtures", "desk")
ANSWERS = os.path.join(ROOT, "tests", "fixtures", "init", "structuring-answers.json")
MANIFEST = os.path.join(ROOT, "tests", "fixtures", "routines", "manifest_v2.toml")
PLAN_NOW = "2026-11-03T19:50:00Z"
CHECK_NOW = "2026-11-03T19:55:00Z"
CLOSE_NOW = "2026-11-03T21:45:00Z"


def call(main: Any, argv: Sequence[str]) -> Tuple[int, str]:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(io.StringIO()):
        try:
            code = main(list(argv))
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
    return code, buffer.getvalue()


class Desk(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="aegis-compose-")
        self.addCleanup(self._tmp.cleanup)
        self.root = os.path.join(os.path.realpath(self._tmp.name), "desk")
        shutil.copytree(FIXTURE_DESK, self.root)
        self.paths = desk_paths.for_root(self.root)
        for module in (compose, routine):
            patcher = mock.patch.object(module, "MANIFEST_PATH", MANIFEST)
            patcher.start()
            self.addCleanup(patcher.stop)
        code, out = call(desk_init_tool.main, ["--answers", ANSWERS, "--desk-root", self.root, "--json"])
        self.assertEqual(0, code, out)
        with open(self.paths.structuring_toml, "a", encoding="utf-8") as handle:
            handle.write("\n[recommend]\nenabled = true\n")
        with open(self.paths.desk_toml, encoding="utf-8") as handle:
            text = handle.read()
        with open(self.paths.desk_toml, "w", encoding="utf-8") as handle:
            handle.write(text.replace("disclosures_acknowledged = [",
                                      'disclosures_acknowledged = ["recommend-v1 2026-11-03", '))
        code, out = call(ack_tool.main, ["config", "--owner-tapped", "--offline", "--desk-root", self.root, "--now",
                                         "2026-11-03T19:49:00Z", "--json"])
        self.assertEqual(0, code, out)

    def routine(self, routine_id: str, slot: str, now: str) -> Tuple[int, Dict[str, Any]]:
        code, out = call(routine.main, [routine_id, "--slot", slot, "--allow-dirty", "--offline", "--fixture-set",
                                        "regular", "--desk-root", self.root, "--now", now, "--json"])
        return code, json.loads(out)["payload"]

    def compose(self, kind: str, now: str) -> Dict[str, Any]:
        code, out = call(compose.main, ["--" + kind, "--offline", "--desk-root", self.root, "--now", now, "--json"])
        self.assertEqual(0, code, out)
        return json.loads(out)["payload"]

    def step_dir(self) -> str:
        return os.path.join(self.root, "reports", "routines", "2026-11-03", "steps")

    def assert_lints(self, text: str, emitted: Sequence[str]) -> None:
        result = alert_lint.check_recommendation(text, emitted)
        self.assertTrue(result.ok, result.problems)


class RoutineRuns(Desk):
    def test_plan_posts_cards(self) -> None:
        code, payload = self.routine("plan", "10:15", PLAN_NOW)
        self.assertEqual(10, code)
        self.assertTrue(payload["lint"]["ok"], payload["lint"])
        text = payload["message"]
        self.assertTrue(text.startswith("AEGIS PLAN · Tue Nov 3 · 14:50 ET · Desk on"))
        self.assertIn("#1  WMT covered call · ROLL", text)
        self.assertIn("#2  NVDA covered call · HOLD", text)
        self.assertIn("Next certain: Close · no message by Tue 17:30 ET means stopped", text)
        self.assertTrue(text.endswith(cards.CLOSING_LINE))
        self.assertEqual(["compose"], [step["tool"] for step in payload["steps"]][-1:])
        with open(os.path.join(self.paths.state_dir, "recs", "open.json"), encoding="utf-8") as handle:
            numbers = {k: v["number"] for k, v in json.load(handle)["cards"].items()}
        self.assertEqual([1, 2], sorted(numbers.values()))

    def test_check_with_no_news_is_quiet_and_keeps_numbers(self) -> None:
        self.routine("plan", "10:15", PLAN_NOW)
        code, payload = self.routine("check", "14:15", CHECK_NOW)
        self.assertTrue(payload["quiet"])
        self.assertIsNone(payload["message"])
        self.assertEqual(10, code)

    def test_close_lists_open_cards_alerts_and_runs(self) -> None:
        self.routine("plan", "10:15", PLAN_NOW)
        self.routine("check", "14:15", CHECK_NOW)
        code, payload = self.routine("close", "16:40", CLOSE_NOW)
        self.assertTrue(payload["lint"]["ok"], payload["lint"])
        text = payload["message"]
        self.assertIn("Still open: #1 WMT covered call ROLL · did you do it? 1d · or 1s", text)
        self.assertIn(cards.FIRST_ALERTS_HEAD + "\n   ", text)
        self.assertIn("Ran today: Plan 14:50 · 14:15 quiet · none missed", text)  # 11:45 came before the first run
        self.assertTrue(text.split("\n")[-1].startswith("Next certain: Plan · no message by Wed 11:00 ET"))
        again = self.compose("close", "2026-11-03T21:50:00Z")
        self.assertIn('Broker alerts: no change (', again["message"])
        self.assert_lints(again["message"], again["emitted"])

    def test_close_never_counts_itself_missed(self) -> None:
        self.routine("plan", "10:15", PLAN_NOW)
        code, payload = self.routine("close", "16:40", "2026-11-03T23:02:00Z")  # 18:02 ET, run by hand
        self.assertTrue(payload["lint"]["ok"], payload["lint"])
        text = payload["message"]
        self.assertTrue(text.startswith("AEGIS CLOSE · Tue Nov 3 · 18:02 ET · Desk on"), text)
        self.assertNotIn("Desk was off", text)
        self.assertIn("Ran today: Plan 14:50 · none missed", text)

    def test_prose_is_the_markdown_layout(self) -> None:
        code, out = call(routine.main, ["plan", "--slot", "10:15", "--allow-dirty", "--offline", "--fixture-set",
                                        "regular", "--desk-root", self.root, "--now", PLAN_NOW])
        self.assertEqual(10, code)
        self.assertTrue(out.startswith("**AEGIS PLAN** · Tue Nov 3 · 14:50 ET · Desk on"), out)
        self.assertIn("**#1 WMT covered call** · `ROLL`", out)
        self.assertIn("Reply `1d` did it", out)
        self.assertNotIn("```", out)

    def test_early_close_skips_the_1415_check(self) -> None:
        code, payload = self.routine("check", "14:15", "2026-11-27T19:20:00Z")
        self.assertEqual((0, True, True, []), (code, payload["quiet"], payload["early_close"], payload["steps"]))

    def test_unlintable_message_posts_the_layer2_fallback(self) -> None:
        with mock.patch.object(alert_lint, "check_recommendation",
                               side_effect=[alert_lint.LintResult(False, ["x"], [], 0),
                                            alert_lint.LintResult(True, [], [], 0)]):
            code, payload = self.routine("plan", "10:15", PLAN_NOW)
        self.assertEqual(1, code)
        self.assertTrue(payload["message"].startswith("AEGIS PLAN · Desk degraded · 19:50 UTC"))
        self.assertTrue(any(path.endswith("plan-message.md") for path in payload["incidents"]))


class ComposeDirect(Desk):
    def test_missing_artifacts_print_degraded_lines(self) -> None:
        payload = self.compose("plan", PLAN_NOW)
        self.assertEqual(0, payload["layer"])
        text = payload["message"]
        self.assertIn("Desk degraded", text.split("\n")[0])
        self.assertIn(compose.EXPIRY_UNKNOWN_LINE, text)
        self.assertIn("Cards not re-checked this run", text)
        self.assertIn("Deadline day", text)
        self.assert_lints(text, payload["emitted"])

    def test_check_posts_after_a_changed_card(self) -> None:
        os.makedirs(self.step_dir())
        code, out = call(decisions.main, ["--run", "check", "--offline", "--fixture-set", "regular", "--desk-root",
                                          self.root, "--now", CHECK_NOW, "--json"])
        with open(os.path.join(self.step_dir(), "decisions-run-check.json"), "w", encoding="utf-8") as handle:
            handle.write(out)
        for name in ("book-snapshot", "expiry_checklist-final-call"):
            with open(os.path.join(self.step_dir(), name + ".json"), "w", encoding="utf-8") as handle:
                json.dump({"status": "ok", "payload": {"legs": []}}, handle)
        first = self.compose("check", CHECK_NOW)
        self.assertFalse(first["quiet"])  # nothing posted yet today: every card is news
        self.assertTrue(first["message"].startswith("AEGIS CHECK 14:15 · Tue Nov 3 · 14:55 ET"))
        self.assert_lints(first["message"], first["emitted"])
        second = self.compose("check", "2026-11-03T19:58:00Z")
        self.assertTrue(second["quiet"])
        self.assertEqual("quiet", second["message"])

    def test_layer1_fallback(self) -> None:
        with mock.patch.object(compose, "render", side_effect=KeyError("x")):
            payload = self.compose("plan", PLAN_NOW)
        self.assertEqual((1, "KeyError"), (payload["layer"], payload["error"]))
        self.assertIn("The Plan could not be built (KeyError in compose).", payload["message"])
        self.assert_lints(payload["message"], payload["emitted"])

    def test_layer2_fallback(self) -> None:
        with mock.patch.object(compose, "render", side_effect=KeyError("x")), \
                mock.patch.object(cards, "fallback_message", side_effect=ValueError("y")):
            payload = self.compose("check", PLAN_NOW)
        self.assertEqual(2, payload["layer"])
        self.assertEqual(cards.LAYER2_TEXT % ("CHECK", "19:50"), payload["message"])
        self.assert_lints(payload["message"], [])

    def test_missed_runs_lead_the_message(self) -> None:
        heartbeat.write_heartbeat(self.paths, "check", now=market_clock.from_et(
            __import__("datetime").datetime(2026, 11, 4, 11, 50)), exit_code=0, status="quiet",
            started_utc=market_clock.from_et(__import__("datetime").datetime(2026, 11, 4, 11, 50)),
            finished_utc=market_clock.from_et(__import__("datetime").datetime(2026, 11, 4, 11, 50)),
            message_sha256=None, scheduled_et="11:45", tool_version="1.0.0")
        payload = self.compose("plan", "2026-11-06T15:20:00Z")
        self.assertIn("Desk was off: 6 runs missed (Wed 14:15 check to Thu Close)", payload["message"])
        self.assertEqual(6, len(payload["missed"]))
        self.assert_lints(payload["message"], payload["emitted"])

    def test_usage(self) -> None:
        code, _out = call(compose.main, ["--offline", "--desk-root", self.root, "--json"])
        self.assertEqual(2, code)
        code, out = call(compose.main, ["--schema"])
        self.assertEqual(0, code)
        self.assertIn("layer", out)


class DeskStatus(Desk):
    def test_status_block(self) -> None:
        self.routine("plan", "10:15", PLAN_NOW)
        self.routine("check", "14:15", CHECK_NOW)
        code, out = call(desk_status.main, ["--desk-root", self.root, "--now", "2026-11-03T20:02:00Z", "--json"])
        payload = json.loads(out)["payload"]
        self.assertEqual(0, code)  # Monday's runs and the 11:45 check came before the desk's first run
        text = payload["message"]
        self.assertTrue(text.startswith("AEGIS STATUS · Tue Nov 3 · 15:02 ET · Desk on"))
        self.assertIn("Last run: 14:15 check (started 14:55, quiet)", text)
        self.assertIn("Today: Plan 14:50 posted · 14:15 quiet · Close 16:40 certain", text)
        self.assertIn("open cards: #1, #2", text)
        self.assert_lints(text, payload["emitted"])

    def test_nothing_recorded(self) -> None:
        code, out = call(desk_status.main, ["--desk-root", self.root, "--now", "2026-11-02T14:00:00Z"])
        self.assertEqual(0, code)
        self.assertIn("No run recorded yet.", out)
        self.assertTrue(out.startswith("**AEGIS STATUS** · Mon Nov 2"), out)  # prose is the Markdown layout
        self.assertNotIn("missed", out)

    def test_a_slot_missed_after_the_first_run_is_late(self) -> None:
        self.routine("plan", "10:15", PLAN_NOW)
        code, out = call(desk_status.main, ["--desk-root", self.root, "--now", "2026-11-04T17:00:00Z", "--json"])
        payload = json.loads(out)["payload"]
        self.assertEqual(20, code)
        self.assertEqual("late", payload["desk_state"])
        self.assertIn("close 16:40 2026-11-03", payload["missed"])


if __name__ == "__main__":
    unittest.main()
