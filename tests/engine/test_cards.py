"""``aegis_desk.cards``: the 2.1 card messages against golden files, every golden through the lint's recommendation
mode, the card limits, card numbering, the Close's alert diff (2.1 section 4.7) and the crash fallbacks.

The inputs under ``tests/fixtures/cards/*.json`` are ``decisions.py --json`` payloads of the fixture desk (regular
day, expiry day, stale quotes, recommendations off). Regenerate a golden with ``AEGIS_WRITE_GOLDEN=1``; the diff is
then the review."""

from __future__ import annotations

# isort: off
import tests._path  # noqa: F401
# isort: on

import datetime
import json
import os
import unittest
from typing import Any, Dict, List, Tuple

from aegis_desk import alert_lint, cards

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FIXTURES = os.path.join(ROOT, "tests", "fixtures", "cards")
WRITE = os.environ.get("AEGIS_WRITE_GOLDEN") == "1"
WMT = "AG-20261020-01"
NVDA = "AG-20261022-02"
SPY = "AG-20261028-03"

# name -> (payload fixture, run, ET instant, check slot, max lines)
CASES: Dict[str, Tuple[str, str, str, Any, int]] = {
    "regular_plan": ("regular_plan", "plan", "2026-11-03T10:22", None, cards.MAX_LINES),
    "regular_check": ("regular_plan", "check", "2026-11-03T14:46", "14:15", cards.MAX_LINES),
    "regular_plan_overflow": ("regular_plan", "plan", "2026-11-03T10:22", None, 14),
    "regular_plan_tight": ("regular_plan", "plan", "2026-11-03T10:22", None, 9),
    "expiry_day_plan": ("expiry_day_plan", "plan", "2026-11-20T10:31", None, cards.MAX_LINES),
    "stale_check": ("stale_check", "check", "2026-11-03T11:58", "11:45", cards.MAX_LINES),
    "facts_only_plan": ("facts_only_plan", "plan", "2026-11-03T10:22", None, cards.MAX_LINES),
}


def load(name: str) -> Dict[str, Any]:
    with open(os.path.join(FIXTURES, name + ".json"), encoding="utf-8") as handle:
        return json.load(handle)


def numbers_for(payload: Dict[str, Any], start: int = 41) -> Dict[str, int]:
    identities = {d["trade_id"]: cards.identity_key(d) for d in payload["decisions"]}
    numbers, _state = cards.ensure_numbers({"next": start}, cards.numbers_needed(payload), identities)
    return numbers


def build(case: str) -> Tuple[str, List[str], Dict[str, Any]]:
    fixture, run, et, slot, max_lines = CASES[case]
    et_now = datetime.datetime.fromisoformat(et)
    payload = load(fixture)
    prefix = ["Quiet checks 11:45, 14:15"] if run == "plan" else []
    status = cards.status_line("Close", et_now.replace(hour=17, minute=30), prefix=prefix)
    text, emitted = cards.render(payload, numbers_for(payload), run=run, et_now=et_now, status_line=status,
                                 check_slot=slot, max_lines=max_lines)
    return text, emitted, payload


def card_blocks(text: str) -> List[List[str]]:
    blocks, current = [], []  # type: List[List[str]], List[str]
    for line in text.split("\n"):
        if line.startswith("#") and "reply" not in line.split(cards.DOT)[-1]:
            current = [line]
            blocks.append(current)
        elif current and line.startswith("   "):
            current.append(line)
        else:
            current = []
    return blocks


class Goldens(unittest.TestCase):
    def test_each_golden(self) -> None:
        for case in CASES:
            with self.subTest(case=case):
                text, emitted, _payload = build(case)
                path = os.path.join(FIXTURES, case + ".txt")
                if WRITE:
                    with open(path, "w", encoding="utf-8") as handle:
                        handle.write(text + "\n")
                with open(path, encoding="utf-8") as handle:
                    self.assertEqual(handle.read(), text + "\n")
                result = alert_lint.check_recommendation(text, emitted)
                self.assertTrue(result.ok, result.problems)

    def test_card_limits(self) -> None:
        for case in CASES:
            text, _emitted, _payload = build(case)
            for block in card_blocks(text):
                with self.subTest(case=case, card=block[0]):
                    self.assertLessEqual(len(block), cards.MAX_CARD_LINES)
                    for line in block:
                        self.assertLessEqual(len(line), cards.MAX_LINE_CHARS, line)
            non_blank = [line for line in text.split("\n") if line.strip()]
            self.assertLessEqual(len(non_blank), CASES[case][4], case)

    def test_regular_plan_content(self) -> None:
        text, _emitted, _payload = build("regular_plan")
        lines = text.split("\n")
        self.assertEqual("AEGIS PLAN · Tue Nov 3 · 10:22 ET · Desk on", lines[0])
        self.assertTrue(lines[1].startswith("2 to decide · open P/L +$4,097.00 ("))
        self.assertIn("closed this year +$425.00", lines[1])
        self.assertIn("Book: SPY is 26.32 % of the book; your CONC fired", text)
        self.assertIn("#41  WMT covered call · ROLL", text)
        self.assertIn("Buy 2 WMT Nov 20 105C and sell 2 WMT Jan 15 115C as one order", text)
        self.assertIn("Net 0.05 credit ($10.00)", text)
        self.assertIn("walk away below even", text)
        self.assertIn("Thin: 1 of 20 rolls passes, and only just", text)
        self.assertIn("Do nothing: called at 105 on Nov 20 if WMT is at or above 105 (now 104.23)", text)
        self.assertIn("max profit $3,994.00 · breakeven 95.03", text)
        self.assertIn("41d did it · 41s skip · 41c choices", text)
        self.assertIn("#42  NVDA covered call · HOLD · set one alert", text)
        self.assertIn("alert at NVDA 150.01 or above", text)
        self.assertIn("On track: SPY protective put", text)
        self.assertEqual(cards.CLOSING_LINE, lines[-1])

    def test_check_has_no_closing_line(self) -> None:
        text, _emitted, _payload = build("regular_check")
        self.assertTrue(text.startswith("AEGIS CHECK 14:15 · Tue Nov 3 · 14:46 ET"))
        self.assertNotIn(cards.CLOSING_LINE, text)
        self.assertTrue(text.split("\n")[-1].startswith("Next certain: Close"))

    def test_expiry_day(self) -> None:
        text, _emitted, _payload = build("expiry_day_plan")
        self.assertIn("expiry today", text.split("\n")[1])
        self.assertIn("#41  NVDA covered call · CLOSE · buy back by 16:00 ET today", text)
        self.assertIn("41s let it happen (asks your tap)", text)
        self.assertIn("LET ASSIGN", text)
        self.assertIn("reply 43r to retry", text)

    def test_forced_cards_come_first(self) -> None:
        text, _emitted, payload = build("expiry_day_plan")
        forced = [d for d in payload["decisions"] if d["forced"]]
        self.assertTrue(forced)
        first = card_blocks(text)[0][0]
        self.assertIn(forced[0]["underlying"], first)

    def test_stale_check_has_only_the_data_line(self) -> None:
        text, _emitted, _payload = build("stale_check")
        self.assertIn("Data: no call on WMT, NVDA, SPY", text)
        self.assertEqual([], card_blocks(text))

    def test_facts_only_has_no_action_word(self) -> None:
        text, _emitted, _payload = build("facts_only_plan")
        for word in (" ROLL", " HOLD", "did it", "as one order", "Thin", "walk away"):
            self.assertNotIn(word, text)
        self.assertIn("41d alert set · 41s not now · 41c choices", text)

    def test_overflow_shrinks_least_urgent_first(self) -> None:
        text, _emitted, _payload = build("regular_plan_overflow")
        self.assertIn("Buy 2 WMT Nov 20 105C", text)
        self.assertIn("#42  NVDA covered call \u00b7 HOLD \u00b7 reply 42 for the card", text)
        self.assertIn("On track: SPY protective put", text)

    def test_tight_budget_keeps_every_card(self) -> None:
        text, _emitted, _payload = build("regular_plan_tight")
        self.assertIn("#41  WMT covered call \u00b7 ROLL \u00b7 reply 41 for the card", text)
        self.assertIn("#42  NVDA covered call \u00b7 HOLD \u00b7 reply 42 for the card", text)
        self.assertIn("On track: SPY protective put", text)

    def test_one_liners_fold_into_a_count(self) -> None:
        payload = load("regular_plan")
        spy = next(d for d in payload["decisions"] if d["trade_id"] == SPY)
        payload["decisions"] = [d for d in payload["decisions"] if d["action"] == "ROLL"]
        payload["decisions"] += [dict(spy, action="UNPRICED", cause="chain_budget", retryable=False)] * 2
        status = cards.status_line("Close", datetime.datetime(2026, 11, 3, 17, 30))
        text, emitted = cards.render(payload, numbers_for(payload), run="check",
                                     et_now=datetime.datetime(2026, 11, 3, 11, 58), status_line=status,
                                     check_slot="11:45", max_lines=6)
        self.assertIn('Also: 2 positions with no card \u00b7 reply "book"', text)
        self.assertTrue(alert_lint.check_recommendation(text, emitted).ok)

    def test_no_order_shaped_text_in_facts_mode(self) -> None:
        text, _emitted, _payload = build("facts_only_plan")
        self.assertEqual([], [p.pattern for p in alert_lint.FORBIDDEN_PATTERNS if p.search(text)
                              and "recommend" not in p.pattern])


class Parts(unittest.TestCase):
    def test_day_words(self) -> None:
        today = datetime.date(2026, 11, 3)
        self.assertEqual("Nov 20", cards.day_words("2026-11-20", today))
        self.assertEqual("Fri Nov 20", cards.day_words("2026-11-20", today, weekday=True))
        self.assertEqual("Jan 15, 2027", cards.day_words("2027-01-15", today))
        self.assertEqual("soon", cards.day_words("soon", today))

    def test_fit_drops_trailing_parts_only(self) -> None:
        line = "a" * 60 + cards.DOT + "b" * 40 + cards.DOT + "c" * 30
        self.assertEqual("a" * 60 + cards.DOT + "b" * 40, cards.fit(line))
        self.assertEqual("x" * 200, cards.fit("x" * 200))

    def test_money_and_strikes(self) -> None:
        t = cards.Text()
        self.assertEqual("+$4,097.00", t.money("4097.00", signed=True))
        self.assertEqual("-$16.00", t.money("-16.00"))
        self.assertEqual("n/a", t.money(None))
        self.assertEqual("105", cards.strike_text("105.000"))
        self.assertEqual("102.5", cards.strike_text("102.50"))
        self.assertEqual(["+$4,097.00", "-$16.00"], t.emitted)

    def test_status_line_shape(self) -> None:
        line = cards.status_line("Plan", datetime.datetime(2026, 11, 4, 11, 0), prefix=["Deadline day"])
        self.assertEqual("Deadline day · Next certain: Plan · no message by Wed 11:00 ET means stopped", line)
        self.assertTrue(alert_lint.RECOMMENDATION_STATUS_RE.match(line))


class Numbering(unittest.TestCase):
    def test_numbers_are_kept_and_never_reused(self) -> None:
        numbers, state = cards.ensure_numbers({}, ["A", "B"], {"A": "ROLL/rule_roll", "B": "HOLD/no_roll_hold"})
        self.assertEqual({"A": 1, "B": 2}, numbers)
        numbers, state = cards.ensure_numbers(state, ["A", "B"], {"A": "ROLL/rule_roll", "B": "CLOSE/expiry_close"})
        self.assertEqual({"A": 1, "B": 3}, numbers)
        self.assertEqual(4, state["next"])

    def test_numbers_needed(self) -> None:
        payload = load("expiry_day_plan")
        needed = cards.numbers_needed(payload)
        self.assertEqual({NVDA, WMT, SPY}, set(needed))
        self.assertEqual([], cards.numbers_needed(load("stale_check")))


def level(text: str, value: str) -> cards.Level:
    return cards.Level(text, value, True)


class AlertDiff(unittest.TestCase):
    STOP = (WMT, "STOP", "WMT")
    CAP_OLD = (WMT, "CAP", "WMT261120C00105000")
    CAP_NEW = (WMT, "CAP", "WMT270115C00115000")

    def previous(self) -> Dict[Any, cards.Level]:
        return {self.STOP: level("WMT at or below 92.00 (your stop)", "92.00"),
                self.CAP_OLD: level("WMT at or above 105.01 (CAP)", "105.01")}

    def test_out_of_window_stays_standing(self) -> None:
        tonight = {self.CAP_OLD: self.previous()[self.CAP_OLD]}
        diff = cards.alert_diff(self.previous(), tonight, {}, frozenset(), True)
        self.assertEqual(([], [], []), (diff.new, diff.changed, diff.removed))
        self.assertIn(self.STOP, diff.standing)

    def test_saved_roll_removes_with_cause(self) -> None:
        tonight = {self.STOP: self.previous()[self.STOP],
                   self.CAP_NEW: level("WMT at or above 115.01 (CAP on the Jan 15 115C)", "115.01")}
        closed = {"WMT261120C00105000": "its Nov 20 105C was closed (roll saved Nov 3)"}
        diff = cards.alert_diff(self.previous(), tonight, closed, frozenset(), True)
        self.assertEqual(["115.01"], [lv.level for lv in diff.new])
        self.assertEqual([("105.01", closed["WMT261120C00105000"])], [(lv.level, c) for lv, c in diff.removed])
        self.assertNotIn(self.CAP_OLD, diff.standing)
        lines = cards.alert_lines(cards.Text(), diff)
        self.assertEqual(["New broker alerts:", "   WMT at or above 115.01 (CAP on the Jan 15 115C)"], lines[:2])
        self.assertIn("Remove: WMT at or above 105.01", lines[2])

    def test_unreadable_files_keep_the_old_alert(self) -> None:
        tonight = {self.STOP: self.previous()[self.STOP],
                   self.CAP_NEW: level("WMT at or above 115.01 (CAP)", "115.01")}
        diff = cards.alert_diff(self.previous(), tonight, {"WMT261120C00105000": "closed"}, frozenset(), False)
        self.assertEqual([], diff.removed)
        self.assertIn(self.CAP_OLD, diff.standing)

    def test_moved_stop_is_changed(self) -> None:
        tonight = {self.STOP: level("WMT at or below 93.50 (your stop)", "93.50"),
                   self.CAP_OLD: self.previous()[self.CAP_OLD]}
        diff = cards.alert_diff(self.previous(), tonight, {}, frozenset(), True)
        self.assertEqual([("92.00", "93.50")], [(a.level, b.level) for a, b in diff.changed])

    def test_retired_rule_removes(self) -> None:
        diff = cards.alert_diff(self.previous(), {}, {}, frozenset({(WMT, "STOP")}), True)
        self.assertEqual(["rule STOP retired"], [cause for _lv, cause in diff.removed])

    def test_no_change_line(self) -> None:
        diff = cards.alert_diff(self.previous(), self.previous(), {}, frozenset(), True)
        t = cards.Text()
        self.assertEqual(['Broker alerts: no change (2 standing; say "alerts")'], cards.alert_lines(t, diff))
        self.assertEqual(["2"], t.emitted)


class Fallbacks(unittest.TestCase):
    def test_layer1_passes_the_lint(self) -> None:
        status = cards.status_line("Close", datetime.datetime(2026, 11, 3, 17, 30))
        text = cards.fallback_message("plan", "KeyError", [41, 42], et_now=datetime.datetime(2026, 11, 3, 10, 22),
                                      status=status)
        self.assertEqual("AEGIS PLAN · Tue Nov 3 · 10:22 ET · Desk degraded", text.split("\n")[0])
        self.assertIn("Open cards: #41, #42", text)
        result = alert_lint.check_recommendation(text, [])
        self.assertTrue(result.ok, result.problems)

    def test_layer1_without_cards(self) -> None:
        status = cards.status_line("Close", datetime.datetime(2026, 11, 3, 17, 30))
        text = cards.fallback_message("check", "ValueError", [], et_now=datetime.datetime(2026, 11, 3, 12, 0),
                                      status=status)
        self.assertNotIn("Open cards", text)

    def test_layer2_passes_the_lint(self) -> None:
        for kind in ("plan", "check", "close", "weekly", "unknown"):
            with self.subTest(kind=kind):
                text = cards.layer2_message(kind, datetime.datetime(2026, 11, 3, 15, 22))
                result = alert_lint.check_recommendation(text, [])
                self.assertTrue(result.ok, result.problems)
                self.assertEqual(3, len(text.split("\n")))


class RecommendationLint(unittest.TestCase):
    STATUS = "Next certain: Close · no message by Tue 17:30 ET means stopped"

    def message(self, body: str) -> str:
        return "AEGIS PLAN · Tue Nov 3 · 10:22 ET · Desk on\n%s\n%s\n%s" % (body, self.STATUS,
                                                                                    cards.CLOSING_LINE)

    def test_card_dates_and_refs_are_whitelisted(self) -> None:
        text = self.message("#41  WMT covered call · by Fri Nov 20 · until Mar 19, 2027\n   41d did it")
        self.assertTrue(alert_lint.check_recommendation(text, []).ok)

    def test_impossible_date_is_a_number(self) -> None:
        result = alert_lint.check_recommendation(self.message("expires Feb 30"), [])
        self.assertEqual([alert_lint.CODE_NUMBER], [f.code for f in result.findings])

    def test_unemitted_number(self) -> None:
        result = alert_lint.check_recommendation(self.message("Net 0.05 credit"), [])
        self.assertEqual([alert_lint.CODE_NUMBER], [f.code for f in result.findings])
        self.assertTrue(alert_lint.check_recommendation(self.message("Net 0.05 credit"), ["0.05"]).ok)

    def test_shape(self) -> None:
        result = alert_lint.check_recommendation("hello\nworld", [])
        self.assertIn(alert_lint.CODE_STRUCTURE, [f.code for f in result.findings])
        stale = self.message("x").replace("Tue 17:30", "17:30")
        self.assertIn(alert_lint.CODE_STRUCTURE, [f.code for f in alert_lint.check_recommendation(stale, []).findings])

    def test_alphabet(self) -> None:
        result = alert_lint.check_recommendation(self.message("WMT → roll"), [])
        self.assertIn(alert_lint.CODE_NON_ASCII, [f.code for f in result.findings])
        tight = self.message("a·b")
        self.assertIn(alert_lint.CODE_NON_ASCII, [f.code for f in alert_lint.check_recommendation(tight, []).findings])

    def test_claims_refused(self) -> None:
        for phrase in ("this is guaranteed", "it will profit", "no downside here", "most likely called"):
            with self.subTest(phrase=phrase):
                result = alert_lint.check_recommendation(self.message(phrase), [])
                self.assertFalse(result.ok)

    def test_empty(self) -> None:
        self.assertEqual([alert_lint.CODE_EMPTY], [f.code for f in alert_lint.check_recommendation("", []).findings])


if __name__ == "__main__":
    unittest.main()
