"""``scripts/decisions.py``: one decision per held group from the fired rules and the roll analysis.

Every run is in-process (``main(argv)``) on a copy of ``tests/fixtures/desk`` with the offline flags and a fixed
``--now``; the copy gets its ``structuring.toml`` as a journey does (``desk_init.py --answers`` then ``ack.py config
--owner-tapped``). Pinned here: recommendations are off by default, off when enabled without the ``recommend-v1``
acknowledgement and on only with both; the WMT roll (ROLL at a 0.05 credit, walk away at even, Thin) and the NVDA
HOLD (none of the rolls passes); the day cache; ``--no-rolls``; the expiry-day and stale sets; the plain text never
carries the forbidden language of the base lint."""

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
from typing import Any, Dict, List, Sequence, Tuple

import ack as ack_tool
import desk_init as desk_init_tool
import decisions as tool  # the tool scripts/decisions.py
from aegis_desk import alert_lint, desk_paths

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FIXTURE_DESK = os.path.join(ROOT, "tests", "fixtures", "desk")
ANSWERS = os.path.join(ROOT, "tests", "fixtures", "init", "structuring-answers.json")
REGULAR_NOW = "2026-11-03T19:50:00Z"
ACK_NOW = "2026-11-03T19:49:00Z"
EXPIRY_DAY_NOW = "2026-11-20T19:50:00Z"
WMT = "AG-20261020-01"
NVDA = "AG-20261022-02"
SPY = "AG-20261028-03"


def call(main: Any, argv: Sequence[str]) -> Tuple[int, str]:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(io.StringIO()):
        try:
            code = main(list(argv))
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
    return code, buffer.getvalue()


def order_shaped(text: str) -> List[str]:
    return [pattern.pattern for pattern in alert_lint.FORBIDDEN_PATTERNS if pattern.search(text)]


class Desk(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="aegis-decisions-tool-")
        self.addCleanup(self._tmp.cleanup)
        self.root = os.path.join(os.path.realpath(self._tmp.name), "desk")
        shutil.copytree(FIXTURE_DESK, self.root)
        self.paths = desk_paths.for_root(self.root)

    def prepare(self, enabled: bool = False, acknowledged: bool = False, extra: str = "") -> None:
        code, out = call(desk_init_tool.main, ["--answers", ANSWERS, "--desk-root", self.root, "--json"])
        self.assertEqual(0, code, out)
        if enabled or extra:
            with open(self.paths.structuring_toml, "a", encoding="utf-8") as handle:
                handle.write("\n[recommend]\n%s%s" % ("enabled = true\n" if enabled else "", extra))
        if acknowledged:
            with open(self.paths.desk_toml, encoding="utf-8") as handle:
                text = handle.read()
            self.assertEqual(1, text.count("disclosures_acknowledged = ["))
            with open(self.paths.desk_toml, "w", encoding="utf-8") as handle:
                handle.write(text.replace("disclosures_acknowledged = [",
                                          'disclosures_acknowledged = ["recommend-v1 2026-11-03", '))
        code, out = call(ack_tool.main, ["config", "--owner-tapped", "--offline", "--desk-root", self.root, "--now",
                                         ACK_NOW, "--json"])
        self.assertEqual(0, code, out)

    def run_tool(self, *extra: str, now: str = REGULAR_NOW, fixture_set: str = "regular",
                 expected: int = 10) -> Dict[str, Any]:
        argv = ["--offline", "--desk-root", self.root, "--now", now, "--fixture-set", fixture_set, "--json"]
        code, out = call(tool.main, argv + list(extra))
        body = json.loads(out)
        self.assertEqual(expected, code, out[:2000])
        self.assertEqual("decisions", body["tool"])
        self.assertEqual("read-only", body["mode"])
        self.assertEqual([], order_shaped(body["payload"]["message"]))
        return body["payload"]

    @staticmethod
    def by_trade(payload: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        return {item["trade_id"]: item for item in payload["decisions"]}


class OffUntilOn(Desk):
    def test_no_section_is_facts_only(self) -> None:
        self.prepare()
        payload = self.run_tool()
        self.assertEqual(("facts_only", False, None), (payload["mode"], payload["enabled"], payload["setup_line"]))
        self.assertNotIn("action ROLL", payload["message"])
        self.assertIn("rules fired: DTE21", payload["message"])

    def test_enabled_without_acknowledgement(self) -> None:
        self.prepare(enabled=True)
        payload = self.run_tool()
        self.assertEqual("facts_only", payload["mode"])
        self.assertEqual(tool.SETUP_LINE, payload["setup_line"])
        self.assertIn(tool.SETUP_TEXT, payload["message"])
        self.assertNotIn("action ", payload["message"])

    def test_acknowledged_without_enabled(self) -> None:
        self.prepare(acknowledged=True)
        self.assertEqual("facts_only", self.run_tool()["mode"])

    def test_both_is_on(self) -> None:
        self.prepare(enabled=True, acknowledged=True)
        payload = self.run_tool()
        self.assertEqual(("recommend", True, True), (payload["mode"], payload["enabled"],
                                                     payload["disclosure_acknowledged"]))
        self.assertIn("action ROLL (rule_roll)", payload["message"])


class RegularDay(Desk):
    def setUp(self) -> None:
        super().setUp()
        self.prepare(enabled=True, acknowledged=True)

    def test_wmt_roll_nvda_hold_spy_on_track(self) -> None:
        payload = self.run_tool()
        got = self.by_trade(payload)
        wmt, nvda, spy = got[WMT], got[NVDA], got[SPY]
        self.assertEqual((wmt["action"], wmt["reason"], wmt["roll_status"]), ("ROLL", "rule_roll", "passed"))
        self.assertEqual(wmt["roll"], {"candidate_id": "WMT270115C00115000", "net_text": "credit 0.05"})
        self.assertEqual(wmt["walk_away"], {"net": "0.00", "words": "your credit-only rule", "moves_with": None})
        self.assertTrue(wmt["thin"])
        self.assertFalse(wmt["forced"])
        self.assertEqual((nvda["action"], nvda["reason"], nvda["roll_status"]), ("HOLD", "no_roll_hold", "none_passed"))
        self.assertIsNone(nvda["roll"])
        self.assertEqual((spy["action"], spy["reason"]), ("ON_TRACK", "on_track"))
        self.assertEqual(payload["budget"]["funded"], [WMT, NVDA])
        self.assertEqual(payload["budget"]["chains_used"], 4)
        self.assertEqual([note["rule_id"] for note in payload["book_notes"]], ["CONC"])
        self.assertEqual(payload["rulebook"]["version"], "1.0.0")

    def test_card_and_book_facts(self) -> None:
        payload = self.run_tool()
        self.assertEqual({"open_pl": "4097.00", "open_pct": "+3.67", "closed_ytd": "425.00",
                          "largest": {"symbol": "SPY", "pct": "26.32"}}, payload["book"])
        wmt = self.by_trade(payload)[WMT]["card"]
        self.assertEqual({"passed": 1, "total": 20}, wmt["roll_counts"])
        self.assertEqual(("WMT261120C00105000", "-2", "WMT270115C00115000", "-2"),
                         (wmt["roll"]["held"]["occ"], wmt["roll"]["held"]["open_quantity"],
                          wmt["roll"]["new"]["occ"], wmt["roll"]["new"]["open_quantity"]))
        self.assertEqual(("10.00", "14:31"), (wmt["roll"]["net_total"], wmt["roll"]["quotes_et"]))
        self.assertEqual({"max_profit": "3994.00", "breakeven": "95.03"}, wmt["roll"]["after"])
        self.assertEqual({"max_profit": "1984.00", "breakeven": "95.08"}, wmt["roll"]["before"])
        nvda = self.by_trade(payload)[NVDA]["card"]
        self.assertEqual({"symbol": "NVDA", "level": "150.01", "direction": "or above", "words": "your short strike",
                          "ask": "3.3"}, nvda["alert"])
        self.assertIsNone(nvda["roll"])
        self.assertIsNone(self.by_trade(payload)[SPY]["card"]["roll_counts"])

    def test_card_fixtures_are_current(self) -> None:
        """tests/fixtures/cards/regular_plan.json is this run's payload: regenerate it when the facts change."""
        payload = self.run_tool()
        with open(os.path.join(ROOT, "tests", "fixtures", "cards", "regular_plan.json"), encoding="utf-8") as handle:
            fixture = json.load(handle)
        for key in ("decisions", "book", "book_notes", "mode", "setup_line"):
            self.assertEqual(fixture[key], payload[key], key)

    def test_day_cache_serves_the_second_run(self) -> None:
        self.run_tool()
        self.assertTrue(os.path.isfile(tool.priced_path(self.paths)))
        second = self.run_tool(now="2026-11-03T19:55:00Z")
        self.assertEqual(second["budget"]["cached"], [WMT, NVDA])
        self.assertEqual((second["budget"]["funded"], second["budget"]["chains_used"]), ([], 0))
        self.assertEqual(self.by_trade(second)[WMT]["priced_utc"], "2026-11-03T19:50:00+00:00")
        self.assertEqual(self.by_trade(second)[WMT]["action"], "ROLL")

    def test_no_rolls_is_never_none_passed(self) -> None:
        payload = self.run_tool("--no-rolls", expected=0)
        got = self.by_trade(payload)
        for trade in (WMT, NVDA):
            self.assertEqual((got[trade]["action"], got[trade]["roll_status"], got[trade]["cause"],
                              got[trade]["retryable"]), ("UNPRICED", "not_priced", "chain_budget", True))
        self.assertEqual(payload["budget"]["skipped"], [WMT, NVDA])
        self.assertFalse(os.path.exists(tool.priced_path(self.paths)))

    def test_exit_code_zero_when_nothing_needs_you(self) -> None:
        payload = self.run_tool("--no-rolls", "--run", "check", expected=0)
        self.assertEqual(payload["run"], "check")
        self.assertEqual(payload["book_notes"][0]["post"], False)

    def test_plain_text(self) -> None:
        code, out = call(tool.main, ["--offline", "--desk-root", self.root, "--now", REGULAR_NOW,
                                     "--fixture-set", "regular"])
        self.assertEqual(10, code)
        self.assertEqual(out.splitlines()[0], "DECISIONS | plan run | playbook on | 14:50 ET")
        self.assertIn("%s | action ROLL (rule_roll) | rules fired: DTE21 | net credit 0.05" % WMT, out)
        self.assertEqual([], order_shaped(out))


class OtherDays(Desk):
    def setUp(self) -> None:
        super().setUp()
        self.prepare(enabled=True, acknowledged=True)

    def test_expiry_day(self) -> None:
        got = self.by_trade(self.run_tool(now=EXPIRY_DAY_NOW, fixture_set="expiry_day"))
        self.assertEqual((got[NVDA]["action"], got[NVDA]["reason"], got[NVDA]["forced"], got[NVDA]["act_by"]),
                         ("CLOSE", "expiry_close", True, "2026-11-20"))
        self.assertEqual((got[WMT]["action"], got[WMT]["reason"], got[WMT]["forced"]),
                         ("LET_ASSIGN", "expiry_assign_ok", False))
        self.assertEqual(got[SPY]["action"], "UNPRICED")
        self.assertEqual(got[SPY]["cause"], "chain_not_served")

    def test_forced_cards_sort_first(self) -> None:
        payload = self.run_tool(now=EXPIRY_DAY_NOW, fixture_set="expiry_day")
        self.assertEqual(payload["decisions"][0]["trade_id"], NVDA)

    def test_stale_quotes_are_check_data(self) -> None:
        payload = self.run_tool(fixture_set="stale", expected=20)
        self.assertEqual({item["action"] for item in payload["decisions"]}, {"CHECK_DATA"})
        self.assertEqual(payload["budget"]["chains_used"], 0)


class SetupCauses(Desk):
    def test_unacknowledged_config_is_a_setup_cause(self) -> None:
        payload = self.run_tool(expected=0)
        self.assertEqual("facts_only", payload["mode"])
        wmt = self.by_trade(payload)[WMT]
        self.assertEqual((wmt["action"], wmt["roll_status"], wmt["cause"], wmt["retryable"]),
                         ("UNPRICED", "not_priced", "config_unacknowledged", False))
        self.assertFalse(os.path.exists(tool.priced_path(self.paths)))


class Usage(Desk):
    def test_schema(self) -> None:
        code, out = call(tool.main, ["--schema"])
        self.assertEqual(0, code)
        self.assertIn("decisions", out)

    def test_fixture_set_needs_offline(self) -> None:
        code, _out = call(tool.main, ["--desk-root", self.root, "--fixture-set", "regular", "--json"])
        self.assertEqual(2, code)

    def test_missing_desk_toml(self) -> None:
        os.remove(self.paths.desk_toml)
        code, out = call(tool.main, ["--offline", "--desk-root", self.root, "--now", REGULAR_NOW, "--json"])
        self.assertEqual(1, code)
        self.assertEqual("config_missing", json.loads(out)["error"]["code"])

    def test_invalid_recommend_section(self) -> None:
        self.prepare(extra='no_roll_fallback = "roll"\n')
        code, out = call(tool.main, ["--offline", "--desk-root", self.root, "--now", REGULAR_NOW, "--json"])
        self.assertEqual(1, code)
        self.assertEqual("structuring_invalid", json.loads(out)["error"]["code"])


if __name__ == "__main__":
    unittest.main()
