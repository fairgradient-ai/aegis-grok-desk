"""The recommendation engine (``aegis_desk.recommend``): the decision table over the case file, the needs_roll
invariant that bounds chain requests, the roll-verdict mapping, the one definition of "changed", the chain budget
and the Book lines. A new situation is one line in tests/fixtures/recommend/cases.csv, not a new test method."""

from __future__ import annotations

# isort: off
import tests._path  # noqa: F401
# isort: on

import csv
import os
import unittest
from decimal import Decimal
from typing import Iterator, Optional, Tuple

from aegis_desk import exit_rules, structuring
from aegis_desk import recommend as r

CASES = os.path.join(os.path.dirname(__file__), "..", "fixtures", "recommend", "cases.csv")
VERDICTS = {"E": "EXIT_SIGNAL", "W": "WATCH", "X": "EXIT_SIGNAL"}
PASSED = r.RollResult("passed", r.RollChoice("X", "credit 0.05", Decimal("0.05")))
ROLL_INPUTS = (None, PASSED, r.RollResult("none_passed"), r.RollResult("not_offered"),
               r.RollResult("not_allowed"), r.RollResult("not_priced", cause="chain_budget", retryable=True),
               r.RollResult("not_priced", cause="criteria_missing"))


def fired_of(cell: str) -> Tuple[r.FiredRule, ...]:
    out = []
    for item in cell.split(";"):
        if item:
            rule_id, plan, code = item.split(":")
            out.append(r.FiredRule(rule_id, plan, VERDICTS[code], expiry_mechanics=code == "X"))
    return tuple(out)


def rows() -> Iterator[Tuple[dict, r.GroupFacts, r.Playbook]]:
    with open(CASES, newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            facts = r.GroupFacts(row["case"], row["structure"], row["grade"], False, fired_of(row["fired"]),
                                 row["short_at_risk"] == "1", row["long_itm"] == "1", int(row["days_left"]),
                                 tuple(t for t in row["tags"].split(";") if t))
            playbook = r.Playbook(enabled=True, no_roll_fallback=row["fallback"],
                                  exit_signal_action=row["exit_action"])
            yield row, facts, playbook


def roll_of(cell: str) -> Optional[r.RollResult]:
    if cell == "-":
        return None
    kind, _, arg = cell.partition(":")
    if kind == "none":
        return r.RollResult("none_passed")
    if kind == "na":
        return r.RollResult("not_offered", cause=arg)
    if kind == "refused":
        return r.RollResult("not_allowed", cause=arg)
    if kind in ("unpriced", "setup"):
        return r.RollResult("not_priced", cause=arg, retryable=kind == "unpriced")
    return r.RollResult("passed", r.RollChoice(arg, "credit 0.05", Decimal("0.05")))


class DecideTable(unittest.TestCase):
    def test_case_file_has_every_row(self) -> None:
        names = [row["case"] for row, _facts, _playbook in rows()]
        self.assertEqual(len(names), 49)
        self.assertEqual(len(set(names)), len(names), "case names are unique")

    def test_every_case(self) -> None:
        for row, facts, playbook in rows():
            with self.subTest(case=row["case"]):
                got = r.decide(facts, roll_of(row["roll"]), playbook)
                self.assertEqual((got.action, got.reason), (row["expect_action"], row["expect_reason"]))
                self.assertEqual(r.needs_roll(facts, playbook), row["needs_roll"] == "1")
                self.assertIn(got.action, r.ACTIONS)
                self.assertIn(got.reason, r.REASONS)

    def test_every_reason_is_reached_by_a_case(self) -> None:
        reached = {row["expect_reason"] for row, _facts, _playbook in rows()}
        # group_quarantined and expiry_spot_unknown need facts the case reader does not build (QuoteAndQuarantine)
        self.assertEqual(set(r.REASONS) - reached, {"group_quarantined", "expiry_spot_unknown"})

    def test_needs_roll_is_exactly_when_decide_reads_the_roll(self) -> None:
        # The invariant behind the chain budget: needs_roll() is false exactly when no roll input can change
        # decide()'s answer. A future row that reads the roll without updating needs_roll() fails here.
        for row, facts, playbook in rows():
            if facts.structure not in r.ROLLABLE:
                continue                    # recommend.py never passes a roll for these: offline_roll answers
            with self.subTest(case=row["case"]):
                answers = {(d.action, d.reason) for d in (r.decide(facts, roll, playbook) for roll in ROLL_INPUTS)}
                self.assertEqual(len(answers) > 1, r.needs_roll(facts, playbook), answers)

    def test_exit_signal_is_never_hold(self) -> None:
        for row, facts, playbook in rows():
            if any(f.verdict == "EXIT_SIGNAL" and not f.expiry_mechanics for f in facts.fired):
                with self.subTest(case=row["case"]):
                    for roll in ROLL_INPUTS:
                        self.assertNotEqual(r.decide(facts, roll, playbook).action, "HOLD")

    def test_missing_roll_never_reads_as_none_passed(self) -> None:
        facts = r.GroupFacts("t", "covered_call", "B", False, (), True, False, 0, ())
        got = r.decide(facts, None, r.Playbook())
        self.assertNotIn(got.action, ("CLOSE", "LET_ASSIGN"))
        self.assertEqual(got.roll_status, "not_priced")
        self.assertTrue(got.retryable)

    def test_every_roll_verdict_is_mapped(self) -> None:
        # REFUSED is added by the roll_analysis tool (approval check), not by structuring.VERDICTS;
        # PRICED belongs to run_replacement (exit_ticket) and never reaches roll_analysis output.
        roll_verdicts = [v for v in structuring.VERDICTS if v != structuring.VERDICT_PRICED] + ["REFUSED"]
        self.assertEqual(sorted(roll_verdicts), sorted(r.ROLL_VERDICTS))
        for verdict in roll_verdicts:
            envelope = {"payload": {"verdict": verdict, "cause": None, "reason": None, "best": None,
                                    "candidates": []}}
            if verdict == "BEST":
                envelope["payload"].update(best="X", candidates=[{"id": "X", "net_credit": "0.05",
                                                                  "net_debit": None}])
            self.assertIn(r.roll_result_from_envelope(envelope).status, r.ROLL_STATES)
        with self.assertRaises(ValueError):
            r.roll_result_from_envelope({"payload": {"verdict": "SOMETHING_NEW"}})

    def test_envelope_mapping_values(self) -> None:
        def env(verdict: str, cause: Optional[str] = None, **extra: object) -> dict:
            payload = {"verdict": verdict, "cause": cause, "reason": "words"}
            payload.update(extra)
            return {"payload": payload}

        debit = r.roll_result_from_envelope(env("BEST", best="Y", candidates=[
            {"id": "Z", "net_credit": "0.40", "net_debit": None}, {"id": "Y", "net_credit": None, "net_debit": "0.12"}]))
        self.assertEqual((debit.status, debit.best.candidate_id, debit.best.net_text, debit.best.net_per_share),
                         ("passed", "Y", "debit 0.12", Decimal("-0.12")))
        self.assertEqual(r.roll_result_from_envelope(None), r.NOT_PRICED)
        budget = r.roll_result_from_envelope(env("UNAVAILABLE", "chain_not_served"))
        self.assertEqual((budget.status, budget.retryable), ("not_priced", True))
        for cause in sorted(r.SETUP_CAUSES):
            with self.subTest(cause=cause):
                got = r.roll_result_from_envelope(env("UNAVAILABLE", cause))
                self.assertEqual((got.status, got.retryable, got.reason_words), ("not_priced", False, "words"))
        self.assertEqual(r.roll_result_from_envelope(env("REFUSED", "approval_level")).status, "not_allowed")
        self.assertEqual(r.roll_result_from_envelope(env("NOTHING_TO_PROPOSE")).status, "not_offered")

    def test_setup_causes_are_real_structuring_causes(self) -> None:
        self.assertLessEqual(r.SETUP_CAUSES - {"criteria_missing", "config_unacknowledged"},
                             set(structuring.CAUSES))

    def test_close_rule_never_depends_on_the_roll(self) -> None:
        facts = r.GroupFacts("t", "cash_secured_put", "B", False, (r.FiredRule("LOSSX", "close", "EXIT_SIGNAL"),),
                             True, False, 1, ())
        for roll in ROLL_INPUTS:
            self.assertEqual(r.decide(facts, roll, r.Playbook()).action, "CLOSE")

    def test_playbook_is_off_by_default(self) -> None:
        self.assertFalse(r.Playbook().enabled)
        self.assertIn(r.Playbook().no_roll_fallback, r.FALLBACKS)
        self.assertIn(r.Playbook().exit_signal_action, r.EXIT_ACTIONS)

    def test_forced_is_one_boolean(self) -> None:
        for row, facts, playbook in rows():
            with self.subTest(case=row["case"]):
                got = r.decide(facts, roll_of(row["roll"]), playbook)
                short_forced, long_forced = r.at_risk(facts, playbook)
                expect = (short_forced or long_forced) and got.action not in ("LET_ASSIGN", "LET_EXERCISE",
                                                                             "CHECK_DATA")
                self.assertEqual(got.forced, expect)

    def test_roll_choice_rides_only_on_a_roll(self) -> None:
        for row, facts, playbook in rows():
            got = r.decide(facts, roll_of(row["roll"]), playbook)
            self.assertEqual(got.roll is not None, got.action == "ROLL", row["case"])


class Registries(unittest.TestCase):
    def test_expiry_mechanics_metrics_are_registered(self) -> None:
        self.assertLessEqual(r.EXPIRY_MECHANICS_METRICS, set(exit_rules.METRICS))

    def test_rollable_matches_structuring(self) -> None:
        self.assertEqual(r.ROLLABLE, frozenset(structuring.ROLL_SECTIONS))

    def test_expiry_mechanics_needs_every_condition(self) -> None:
        self.assertTrue(r.expiry_mechanics(["auto_exercise_itm"]))
        self.assertFalse(r.expiry_mechanics(["auto_exercise_itm", "dte"]))
        self.assertFalse(r.expiry_mechanics([]))

    def test_offline_roll_for_verticals(self) -> None:
        facts = r.GroupFacts("t", "vertical_credit_put", "B", False, (), False, False, 9, ())
        self.assertEqual(r.offline_roll(facts).status, "not_offered")
        self.assertIsNone(r.offline_roll(r.GroupFacts("t", "covered_call", "B", False, (), False, False, 9, ())))


class QuoteAndQuarantine(unittest.TestCase):
    def test_stale_expiry_is_forced(self) -> None:
        facts = r.GroupFacts("t", "covered_call", "F", False, (), True, False, 0, ())
        got = r.decide(facts, None, r.Playbook())
        self.assertEqual((got.action, got.forced), ("DECIDE", True))

    def test_quarantine_never_builds_a_card(self) -> None:
        for tags in ((), ("assign-ok",)):
            facts = r.GroupFacts("t", "covered_call", "B", True, (r.FiredRule("LOSSX", "close", "EXIT_SIGNAL"),),
                                 True, False, 0, tags)
            for roll in ROLL_INPUTS:
                got = r.decide(facts, roll, r.Playbook())
                self.assertEqual((got.action, got.reason, got.forced), ("CHECK_DATA", "group_quarantined", False))
            self.assertFalse(r.needs_roll(facts, r.Playbook()))

    def test_whole_feed_stale_on_expiry_still_forced(self) -> None:
        # stock quote stale too: recommend.py sets short_at_risk True and at_risk_unknown True (unknown = in play)
        facts = r.GroupFacts("t", "covered_call", "F", False, (), True, False, 0, (), at_risk_unknown=True)
        for roll in ROLL_INPUTS:
            got = r.decide(facts, roll, r.Playbook())
            self.assertEqual((got.action, got.reason, got.forced), ("DECIDE", "expiry_quotes_unusable", True))
        self.assertFalse(r.needs_roll(facts, r.Playbook()))

    def test_unknown_spot_never_sells_a_hedge(self) -> None:
        # option quotes usable, stock quote not: no CLOSE of the hedge and no roll priced on a guessed spot
        for structure, short, long_ in (("protective_put", False, True), ("covered_call", True, False)):
            facts = r.GroupFacts("t", structure, "B", False, (), short, long_, 0, (), at_risk_unknown=True)
            for roll in ROLL_INPUTS:
                got = r.decide(facts, roll, r.Playbook())
                self.assertEqual((got.action, got.reason, got.forced), ("DECIDE", "expiry_spot_unknown", True))
            self.assertFalse(r.needs_roll(facts, r.Playbook()))

    def test_unknown_spot_outside_window_changes_nothing(self) -> None:
        facts = r.GroupFacts("t", "covered_call", "B", False, (r.FiredRule("DTE21", "roll_review", "WATCH"),),
                             False, False, 9, (), at_risk_unknown=True)
        got = r.decide(facts, PASSED, r.Playbook())
        self.assertEqual(got.action, "ROLL")

    def test_tags_still_decide_first_when_spot_unknown(self) -> None:
        facts = r.GroupFacts("t", "covered_call", "F", False, (), True, False, 0, ("assign-ok",), at_risk_unknown=True)
        self.assertEqual(r.decide(facts, None, r.Playbook()).action, "LET_ASSIGN")


def ident(action: str = "ROLL", reason: str = "rule_roll") -> r.Identity:
    return r.Identity("WMT-CC", action, reason, "")


class ChangedMaterially(unittest.TestCase):
    """The WMT roll skipped at a 0.05 credit: quiet at 0.06, 0.12 and 0.15 and through the 115/110 swap; back at
    a 0.16 credit, a 0.06 debit, or a new action or reason."""

    def test_small_moves_stay_quiet(self) -> None:
        for now in ("0.05", "0.06", "0.12", "0.15", "-0.05"):
            with self.subTest(now=now):
                self.assertFalse(r.changed_materially(ident(), Decimal("0.05"), ident(), Decimal(now)))

    def test_candidate_swap_is_not_a_change(self) -> None:
        # the Jan 115 call posted at 0.05, the Jan 110 call now first at 0.06: Identity carries no contract
        posted = r.identity_of(r.Decision("WMT-CC", "ROLL", "rule_roll", ("DTE21",), "passed", False,
                                          r.RollChoice("WMT270115C00115000", "credit 0.05", Decimal("0.05"))))
        now = r.identity_of(r.Decision("WMT-CC", "ROLL", "rule_roll", ("DTE21",), "passed", False,
                                       r.RollChoice("WMT270115C00110000", "credit 0.06", Decimal("0.06"))))
        self.assertFalse(r.changed_materially(posted, Decimal("0.05"), now, Decimal("0.06")))

    def test_material_moves_repost(self) -> None:
        for now in ("0.16", "-0.06"):
            with self.subTest(now=now):
                self.assertTrue(r.changed_materially(ident(), Decimal("0.05"), ident(), Decimal(now)))

    def test_relative_threshold_on_a_large_net(self) -> None:
        self.assertFalse(r.changed_materially(ident(), Decimal("2.00"), ident(), Decimal("2.40")))
        self.assertTrue(r.changed_materially(ident(), Decimal("2.00"), ident(), Decimal("2.41")))

    def test_new_action_or_reason_reposts(self) -> None:
        self.assertTrue(r.changed_materially(ident(), Decimal("0.05"), ident("CLOSE", "expiry_close"), None))
        self.assertTrue(r.changed_materially(ident(), Decimal("0.05"), ident("ROLL", "expiry_roll"), Decimal("0.05")))
        self.assertTrue(r.changed_materially(r.Identity("A", "HOLD", "rule_hold", "92.00"), None,
                                             r.Identity("A", "HOLD", "rule_hold", "91.00"), None))

    def test_net_appearing_or_vanishing(self) -> None:
        self.assertFalse(r.changed_materially(ident(), None, ident(), None))
        self.assertTrue(r.changed_materially(ident(), None, ident(), Decimal("0.05")))
        self.assertTrue(r.changed_materially(ident(), Decimal("0.05"), ident(), None))

    def test_one_cent_drift_all_day_never_reposts(self) -> None:
        posted = Decimal("0.05")
        for step in range(1, 11):
            self.assertFalse(r.changed_materially(ident(), posted, ident(), posted + Decimal("0.01") * step))


class BudgetPlan(unittest.TestCase):
    def test_whole_groups_only_and_cheaper_still_funded(self) -> None:
        items = [r.BudgetItem("A", 3, at_risk=True, act_by_utc="2026-12-18T21:00:00Z"),
                 r.BudgetItem("B", 2, roll_review_unpriced=True),
                 r.BudgetItem("C", 1, roll_review_unpriced=True)]
        plan = r.budget_plan(items, 4)
        self.assertEqual((plan.funded, plan.skipped, plan.chains_used), (("A", "C"), ("B",), 4))

    def test_fixed_order(self) -> None:
        items = [r.BudgetItem("z-other", 1), r.BudgetItem("y-review", 1, roll_review_unpriced=True),
                 r.BudgetItem("x-changed", 1, state_changed=True),
                 r.BudgetItem("w-late", 1, at_risk=True, act_by_utc="2026-12-18T21:00:00Z"),
                 r.BudgetItem("v-soon", 1, at_risk=True, act_by_utc="2026-12-17T21:00:00Z")]
        self.assertEqual([item.trade_id for item in r.budget_order(items)],
                         ["v-soon", "w-late", "x-changed", "y-review", "z-other"])

    def test_ties_by_trade_id(self) -> None:
        plan = r.budget_plan([r.BudgetItem("KO", 2), r.BudgetItem("AAPL", 2), r.BudgetItem("PEP", 2)], 4)
        self.assertEqual(plan.funded, ("AAPL", "KO"))
        self.assertEqual(plan.skipped, ("PEP",))

    def test_nothing_half_fetched(self) -> None:
        plan = r.budget_plan([r.BudgetItem("A", 5, at_risk=True)], 4)
        self.assertEqual((plan.funded, plan.skipped, plan.chains_used), ((), ("A",), 0))

    def test_three_same_expiry_covered_calls_over_a_day(self) -> None:
        # the attack case: three groups of cost 2 and four chains a run; the day cache removes priced groups
        pending = ["CC1", "CC2", "CC3"]
        priced = []
        for _run in ("plan", "check1", "check2"):
            plan = r.budget_plan([r.BudgetItem(t, 2, roll_review_unpriced=True) for t in pending], 4)
            priced.extend(plan.funded)
            pending = list(plan.skipped)
        self.assertEqual((priced, pending), (["CC1", "CC2", "CC3"], []))


class BookNotes(unittest.TestCase):
    RULEBOOK = {"CONC": r.BookRule("CONC", "WATCH", "hold_review"),
                "DAILY": r.BookRule("DAILY", "WATCH", "hold_review"),
                "BOOKSTOP": r.BookRule("BOOKSTOP", "EXIT_SIGNAL", "hold_review")}

    def test_conc_leaves_spy_on_track_and_one_book_line(self) -> None:
        notes = r.book_notes({"verdict": "WATCH", "fired": ["CONC"], "new_signals": ["CONC"]}, self.RULEBOOK)
        self.assertEqual(notes, (r.BookNote("CONC", False, True),))
        spy = r.GroupFacts("SPY-PP", "protective_put", "A", False, (), False, False, 40, ())
        self.assertEqual(r.decide(spy, None, r.Playbook(enabled=True)).action, "ON_TRACK")

    def test_exit_signals_first(self) -> None:
        notes = r.book_notes({"fired": ["CONC", "BOOKSTOP"], "new_signals": []}, self.RULEBOOK)
        self.assertEqual([note.rule_id for note in notes], ["BOOKSTOP", "CONC"])
        self.assertTrue(notes[0].exit_signal)

    def test_check_posts_only_new(self) -> None:
        notes = r.book_notes({"fired": ["CONC", "DAILY"], "new_signals": ["DAILY"]}, self.RULEBOOK)
        self.assertEqual([n.rule_id for n in r.book_notes_to_post(notes, "check")], ["DAILY"])
        self.assertEqual(len(r.book_notes_to_post(notes, "plan")), 2)
        self.assertEqual(len(r.book_notes_to_post(notes, "close")), 2)

    def test_empty_and_unknown(self) -> None:
        self.assertEqual(r.book_notes(None, self.RULEBOOK), ())
        self.assertEqual(r.book_notes({"fired": []}, self.RULEBOOK), ())
        with self.assertRaises(KeyError):
            r.book_notes({"fired": ["NOPE"]}, self.RULEBOOK)


if __name__ == "__main__":
    unittest.main()
