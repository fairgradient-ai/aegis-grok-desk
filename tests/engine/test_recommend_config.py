"""The optional ``[recommend]`` section of ``structuring.toml`` (rule 10 of ``aegis_desk.structuring_config``): absent
means off with the file unchanged; every key optional with the Playbook default; anything unexpected refused."""

from __future__ import annotations

# isort: off
import tests._path  # noqa: F401
# isort: on

import os
import unittest

from aegis_desk import recommend, structuring_config

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EXPECTED_INIT = os.path.join(ROOT, "tests", "fixtures", "init", "expected_structuring.toml")


def base() -> str:
    with open(EXPECTED_INIT, encoding="utf-8") as handle:
        return handle.read()


def parse(extra: str) -> structuring_config.StructuringConfig:
    return structuring_config.parse_structuring_toml_text(base() + "\n" + extra)


class RecommendSection(unittest.TestCase):
    def test_absent_is_off_and_unchanged(self) -> None:
        config = structuring_config.parse_structuring_toml_text(base())
        self.assertIsNone(config.recommend)
        self.assertEqual(config.playbook, recommend.Playbook())
        self.assertFalse(config.playbook.enabled)
        self.assertNotIn("recommend", config.as_dict())

    def test_empty_section_is_defaults(self) -> None:
        self.assertEqual(parse("[recommend]\n").recommend, recommend.Playbook())

    def test_every_key(self) -> None:
        config = parse('[recommend]\nenabled = true\nmin_quote_grade = "B"\nexpiry_force_days = 2\n'
                       'no_roll_fallback = "close"\nexit_signal_action = "decide"\nmax_ideas_per_day = 0\n'
                       'watchlist = ["KO", "PEP"]\n')
        self.assertEqual(config.playbook, recommend.Playbook(True, "B", 2, "close", "decide", 0, ("KO", "PEP")))

    def test_refusals(self) -> None:
        for text in ('enabled = "yes"', 'min_quote_grade = "F"', "expiry_force_days = 6", 'no_roll_fallback = "roll"',
                     'exit_signal_action = "hold"', "max_ideas_per_day = -1", 'watchlist = ["ko"]',
                     'watchlist = ["A", "B", "C", "D"]', 'watchlist = ["KO", "KO"]', "colour = 1"):
            with self.subTest(text=text):
                with self.assertRaises(structuring_config.StructuringConfigError):
                    parse("[recommend]\n%s\n" % text)

    def test_not_a_table(self) -> None:
        with self.assertRaises(structuring_config.StructuringConfigError):
            structuring_config.parse_structuring_toml_text("recommend = 1\n" + base())


if __name__ == "__main__":
    unittest.main()
