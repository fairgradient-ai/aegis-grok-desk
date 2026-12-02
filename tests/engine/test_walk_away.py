"""The walk-away net (``aegis_desk.walk_away``): read from the owner's criteria, never from a quote; and the Thin
comparison, which is never printed as a number."""

from __future__ import annotations

# isort: off
import tests._path  # noqa: F401
# isort: on

import unittest
from decimal import Decimal

from aegis_desk import walk_away as w

D = Decimal


class WalkAwayFigure(unittest.TestCase):
    def test_credit_only_roll_is_zero(self) -> None:
        got = w.walk_away("covered_call", "ROLL", {"roll": {"credit_only": True}})
        self.assertEqual(got, w.WalkAway(D("0"), "your credit-only rule"))
        got = w.walk_away("cash_secured_put", "ROLL", {"roll": {"roll_test": "credit"}})
        self.assertEqual(got.net, D("0"))

    def test_open_covered_call_uses_min_credit(self) -> None:
        got = w.walk_away("covered_call", "OPEN", {"covered_call": {"min_credit": D("0.50")}})
        self.assertEqual((got.net, got.words), (D("0.50"), "your min credit"))
        self.assertIsNone(w.walk_away("covered_call", "OPEN", {}))

    def test_open_put_idea_reuses_roll_min_credit(self) -> None:
        got = w.walk_away("cash_secured_put", "OPEN", {"roll": {"min_credit": "0.35"}, "covered_call": {"min_credit": 9}})
        self.assertEqual(got.net, D("0.35"))

    def test_protective_put_has_no_limit(self) -> None:
        self.assertIsNone(w.walk_away("protective_put", "ROLL", {"roll": {"credit_only": True}}))

    def test_collar_max_net_debit(self) -> None:
        got = w.walk_away("collar", "ROLL", {"collar": {"max_net_debit": D("1.50")}})
        self.assertEqual((got.net, got.words), (D("-1.50"), "your max net debit"))

    def test_net_time_value_moves_with_the_stock(self) -> None:
        crit = {"roll": {"roll_test": "net_time_value"}}
        old, new = {"right": "C", "strike": "105"}, {"right": "C", "strike": "115"}
        got = w.walk_away("covered_call", "ROLL", crit, old, new, D("108"), "WMT")
        self.assertEqual(got, w.WalkAway(D("-3"), "your time-value rule", "WMT"))
        self.assertEqual(w.walk_away("covered_call", "ROLL", crit, old, new, D("104.23"), "WMT").net, D("0"))
        put = w.walk_away("cash_secured_put", "ROLL", crit, {"right": "P", "strike": "50"},
                          {"right": "P", "strike": "45"}, D("47"), "XYZ")
        self.assertEqual(put.net, D("-3"))
        self.assertIsNone(w.walk_away("covered_call", "ROLL", crit, old, new, None))

    def test_roll_test_none(self) -> None:
        self.assertIsNone(w.walk_away("covered_call", "ROLL", {"roll": {"roll_test": "none"}}))
        self.assertIsNone(w.walk_away("covered_call", "ROLL", {"roll": {"credit_only": False}}))


class Thin(unittest.TestCase):
    def test_open_against_min_credit(self) -> None:
        limit = w.WalkAway(D("0.50"), "your min credit")
        self.assertFalse(w.thin(D("0.62"), "B", limit))
        self.assertTrue(w.thin(D("0.55"), "B", limit))

    def test_credit_only_roll(self) -> None:
        limit = w.WalkAway(D("0"), "your credit-only rule")
        self.assertTrue(w.thin(D("0.05"), "B", limit))
        self.assertFalse(w.thin(D("0.40"), "B", limit))
        self.assertTrue(w.thin(D("0.40"), "B", limit, new_leg_bid=D("0.55"), min_credit=D("0.50")))

    def test_grade_c_is_always_thin(self) -> None:
        self.assertTrue(w.thin(D("5.00"), "C", None))

    def test_no_limit_is_not_thin(self) -> None:
        self.assertFalse(w.thin(D("0.01"), "A", None))


if __name__ == "__main__":
    unittest.main()
