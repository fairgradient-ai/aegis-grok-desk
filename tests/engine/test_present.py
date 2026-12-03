"""``aegis_desk.present``: the posted look of the card messages (release 2.0.1). Every golden card message laid out
in Markdown against its ``.md`` golden, the numbers of each layout equal to the plain text's, the first Close's
broker alerts one per line under their stock, and the guard that posts the plain text when a layout would change a
number. Regenerate a golden with ``AEGIS_WRITE_GOLDEN=1``; the diff is then the review."""

from __future__ import annotations

# isort: off
import tests._path  # noqa: F401
# isort: on

import datetime
import os
import unittest
from typing import Dict, Tuple
from unittest import mock

from aegis_desk import cards, present

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FIXTURES = os.path.join(ROOT, "tests", "fixtures", "cards")
WRITE = os.environ.get("AEGIS_WRITE_GOLDEN") == "1"
PLAIN = ("regular_plan", "regular_check", "regular_plan_overflow", "regular_plan_tight", "expiry_day_plan",
         "stale_check", "facts_only_plan")
STATUS = "Next certain: Plan · no message by Thu 11:00 ET means stopped"
LEVELS: Tuple[Tuple[str, str], ...] = (
    ("NVDA option at 8.90 (your TP50)", "8.90"), ("NVDA option at 3.50 (your TP80)", "3.50"),
    ("NVDA at 85.81 (your MONETIZE)", "85.81"), ("NVDA at 119.99 (your FLOOR)", "119.99"),
    ("WMT option at 3.10 (your TP50)", "3.10"), ("WMT at 135.01 (your COVER)", "135.01"))


def read(name: str) -> str:
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as handle:
        return handle.read().rstrip("\n")


def tonight() -> Dict[cards.Key, cards.Level]:
    return {("T%d" % i, "R%d" % i, text.split()[0]): cards.Level(text, level, True)
            for i, (text, level) in enumerate(LEVELS)}


def first_close() -> str:
    diff = cards.alert_diff(None, tonight(), {}, frozenset(), True)
    text, _emitted = cards.render_close(
        et_now=datetime.datetime(2026, 12, 2, 18, 2), book={"open_pl": "4378.08", "open_pct": "+4.32",
                                                            "closed_ytd": "6218.00"},
        open_cards=[], diff=diff, ran=[("Close", "18:02")], missed=[], status_line=STATUS)
    return text


class Goldens(unittest.TestCase):
    def check(self, name: str, plain: str) -> None:
        got = present.markdown(plain)
        path = os.path.join(FIXTURES, name + ".md")
        if WRITE:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(got + "\n")
        self.assertEqual(read(name + ".md"), got)
        self.assertEqual(present.numbers_of(plain), present.numbers_of(got))
        self.assertNotIn("```", got)

    def test_card_messages(self) -> None:
        for name in PLAIN:
            with self.subTest(name=name):
                self.check(name, read(name + ".txt"))

    def test_first_close(self) -> None:
        self.check("first_close", first_close())


class Layout(unittest.TestCase):
    def test_plan_card_shape(self) -> None:
        got = present.markdown(read("regular_plan.txt"))
        self.assertTrue(got.startswith("**AEGIS PLAN** · Tue Nov 3"))
        self.assertIn("### Open P/L +$4,097.00 (+3.67 % of cost)", got)
        self.assertIn("**2 to decide** · closed this year +$425.00", got)
        self.assertIn("**#41 WMT covered call** · `ROLL`", got)
        self.assertIn("- **Buy** 2 WMT Nov 20 105C\n- **Sell** 2 WMT Jan 15 115C as one order", got)
        self.assertIn("- **Why:** your DTE21 fired", got)
        self.assertIn("Reply `41d` did it · `41s` skip · `41c` choices", got)
        self.assertIn("**Next certain:** Close · _no message by Tue 17:30 ET means stopped_", got)
        self.assertTrue(got.endswith("_You place every trade yourself._"))

    def test_first_close_lists_one_alert_per_line_under_its_stock(self) -> None:
        plain = first_close()
        self.assertIn(cards.FIRST_ALERTS_HEAD + "\n   NVDA option at 8.90 (your TP50)\n", plain)
        got = present.markdown(plain)
        self.assertIn("**NVDA**\n- option at **8.90** (your TP50)\n- option at **3.50** (your TP80)\n"
                      "- stock at **85.81** (your MONETIZE)", got)
        self.assertIn("**WMT**\n- option at **3.10** (your TP50)", got)
        self.assertIn("_These fire even if the desk is down._", got)

    def test_later_close_says_new_and_no_change(self) -> None:
        diff = cards.alert_diff(tonight(), tonight(), {}, frozenset(), True)
        self.assertFalse(diff.first)
        lines = cards.alert_lines(cards.Text(), diff)
        self.assertEqual(['Broker alerts: no change (6 standing; say "alerts")'], lines)
        self.assertEqual('**Broker alerts:** no change (6 standing; say "alerts")',
                         present.markdown("\n".join(["AEGIS CLOSE · Wed Dec 2 · 18:02 ET · Desk on"]
                                                    + lines + [STATUS])).split("\n\n")[1])

    def test_marks_in_words_are_escaped(self) -> None:
        got = present.markdown("AEGIS CLOSE · Wed Dec 2 · 18:02 ET · Desk on\nWhy: rule_a *b* `c`\n"
                               + STATUS)
        self.assertIn("**Why:** rule\\_a \\*b\\* \\`c\\`", got)

    def test_a_layout_that_changes_a_number_posts_the_plain_text(self) -> None:
        plain = read("regular_plan.txt")
        with mock.patch.object(present, "_blocks", return_value=["AEGIS PLAN 42"]):
            self.assertIs(plain, present.markdown(plain))
        self.assertEqual("", present.markdown(""))


if __name__ == "__main__":
    unittest.main()
