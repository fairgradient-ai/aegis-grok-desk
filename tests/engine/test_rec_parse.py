"""``aegis_desk.recs``: the reply parser and the fill grammar of 2.1 section 4.3 (the accepted and refused cases
listed there), the lifecycle rule (2.0 section D's replays) and the journal fold (undo)."""

from __future__ import annotations

# isort: off
import tests._path  # noqa: F401
# isort: on

import datetime
import unittest
from decimal import Decimal

from aegis_desk import recs

D = Decimal
OPEN = {
    41: recs.Card("trade", "WMT"),
    42: recs.Card("hold", "NVDA"),
    43: recs.Card("trade", "NVDA"),
    88: recs.Card("forced", "KO"),
    70: recs.Card("let", "T"),
    45: recs.Card("unpriced", "AAPL"),
    95: recs.Card("settle", "MSFT"),
    60: recs.Card("trade", "SPY"),
    61: recs.Card("hold", "SPY"),
}


class ParseReply(unittest.TestCase):
    def test_accepted(self) -> None:
        cases = {
            "41d": ("done", 41, ""), "41 d": ("done", 41, ""), "#41D": ("done", 41, ""), "d41": ("done", 41, ""),
            "D 41": ("done", 41, ""), "did 41": ("done", 41, ""), "41 did": ("done", 41, ""),
            "41 skip": ("skip", 41, ""), "skip 41": ("skip", 41, ""), "41d 0.07": ("done", 41, "0.07"),
            "41d 1@0.07": ("done", 41, "1@0.07"), "41d 3.50 3.57": ("done", 41, "3.50 3.57"),
            "41s earnings": ("skip", 41, "earnings"), "42d": ("alert-set", 42, ""), "88s": ("let-happen", 88, ""),
            "let 88": ("let-happen", 88, ""), "88 let": ("let-happen", 88, ""), "41": ("show", 41, ""),
            "WMT d 0.07": ("done", 41, "0.07"), "45r": ("retry", 45, ""), "70c": ("choices", 70, ""),
            "70d c1": ("done", 70, "c1"), "skip 41 earnings": ("skip", 41, "earnings"), "show 42": ("show", 42, ""),
            "41u": ("undo", 41, ""), "95d": ("done", 95, ""),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(expected, recs.parse_reply(text, OPEN))

    def test_refused(self) -> None:
        cases = ("99d", "70s", "70d", "45d", "41x", "spy d", "nvda s", "41 earnings", "is it running", "", "dd41",
                 "no 88", "skip 88", "88 skip", "3.50 3.57", "2.80", ".07", "est", "3,50")
        for text in cases:
            with self.subTest(text=text):
                self.assertEqual("refuse", recs.parse_reply(text, OPEN)[0])

    def test_refusal_words(self) -> None:
        self.assertEqual(("refuse", 99, "#99 is not open"), recs.parse_reply("99d", OPEN))
        self.assertIn("cannot be skipped: 88s lets it happen (asks your tap)", recs.parse_reply("skip 88", OPEN)[2])
        self.assertIn("cannot be skipped", recs.parse_reply("88 skip", OPEN)[2])
        self.assertEqual("nothing saved: put the card first, for example 41d 3.50 3.57",
                         recs.parse_reply("3.50 3.57", OPEN)[2])
        self.assertEqual("nothing saved: put the card first, for example 43d 2.80",
                         recs.parse_reply("2.80", OPEN, last_asked=43)[2])
        self.assertIn("SPY has 2 open cards: use the number (#60, #61)", recs.parse_reply("spy d", OPEN)[2])
        self.assertIn("no open card for IBM", recs.parse_reply("ibm d", OPEN)[2])
        self.assertEqual("#45 takes 45r", recs.parse_reply("45d", OPEN)[2])
        self.assertIn("needs no reply", recs.parse_reply("70d", OPEN)[2])
        self.assertEqual("add a letter: 41d, 41s or 41c", recs.parse_reply("41 earnings", OPEN)[2])

    def test_every_letter_on_every_kind_maps_to_a_command(self) -> None:
        for kind, letters in recs.CARD_LETTERS.items():
            for letter, command in letters.items():
                with self.subTest(kind=kind, letter=letter):
                    self.assertIn(command, recs.COMMANDS)
                    note = " c1" if kind == "let" and letter == "d" else ""
                    got = recs.parse_reply("7%s%s" % (letter, note), {7: recs.Card(kind, "X")})
                    self.assertEqual(command, got[0])


class ParseFill(unittest.TestCase):
    def fill(self, note: str, direction: str = "credit") -> object:
        return recs.parse_fill(note, direction)

    def test_cases(self) -> None:
        F = recs.Fill
        cases = {
            "": F(None, None, None, False, (), False, False),
            "0.07": F(None, None, D("0.07"), False, (), False, False),
            ".07": F(None, None, D(".07"), False, (), False, False),
            "0.07 est": F(None, None, D("0.07"), False, (), False, True),
            "0.07 debit": F(None, None, D("0.07"), True, (), False, False),
            "1@0.07": F(None, 1, D("0.07"), False, (), False, False),
            "3.50 3.57": F(None, None, None, False, (D("3.50"), D("3.57")), False, False),
            "3.50, 3.57": F(None, None, None, False, (D("3.50"), D("3.57")), False, False),
            "3.50,3.57": F(None, None, None, False, (D("3.50"), D("3.57")), False, False),
            "3.50/3.57": F(None, None, None, False, (D("3.50"), D("3.57")), False, False),
            "1@3.50 3.57": F(None, 1, None, False, (D("3.50"), D("3.57")), False, False),
            "other": F(None, None, None, False, (), True, False),
            "c2 2.95 3.01": F(2, None, None, False, (D("2.95"), D("3.01")), False, False),
        }
        for note, expected in cases.items():
            with self.subTest(note=note):
                self.assertEqual(expected, self.fill(note))
        self.assertFalse(self.fill("0.07 credit").flipped)  # type: ignore[union-attr]
        self.assertTrue(self.fill("0.07 cr", "debit").flipped)  # type: ignore[union-attr]

    def test_unreadable(self) -> None:
        for note in ("est", "3,50", "3,50 3,57", "3.50 3,57", "about seven cents", "3.50 3.57 3.6"):
            with self.subTest(note=note):
                self.assertIsInstance(self.fill(note), recs.Unreadable)
        self.assertEqual("use a dot for decimals: 3.50 3.57", self.fill("3,50 3,57").why)  # type: ignore[union-attr]
        self.assertEqual("est needs the net you got, for example 0.07 est", self.fill("est").why)  # type: ignore


class Lifecycle(unittest.TestCase):
    ENTRY = {"trade_id": "AG-1", "forced": False}

    def reply(self, command: str, net: str = "0.05", identity: str = "ROLL/rule_roll") -> dict:
        return {"command": command, "net": net, "identity": identity}

    def test_skipped_roll_stays_quiet_until_material(self) -> None:
        reply = self.reply("skip")
        for now in ("0.06", "0.12", "0.15", "0.05"):
            with self.subTest(now=now):
                self.assertTrue(recs.resolved(self.ENTRY, reply, "ROLL/rule_roll", now))
        self.assertFalse(recs.resolved(self.ENTRY, reply, "ROLL/rule_roll", "0.16"))
        self.assertFalse(recs.resolved(self.ENTRY, reply, "ROLL/rule_roll", "-0.06"))

    def test_one_cent_drift_never_reposts(self) -> None:
        reply = self.reply("skip")
        net = D("0.05")
        for _run in range(10):
            net += D("0.01")
            self.assertTrue(recs.resolved(self.ENTRY, reply, "ROLL/rule_roll", str(net)))

    def test_new_reason_posts(self) -> None:
        reply = self.reply("skip", None, "CLOSE/rule_close")  # type: ignore[arg-type]
        self.assertFalse(recs.resolved(self.ENTRY, reply, "CLOSE/expiry_close", None))

    def test_forced_cards_end_only_by_done_or_let_happen(self) -> None:
        forced = dict(self.ENTRY, forced=True)
        self.assertFalse(recs.resolved(forced, self.reply("skip"), "ROLL/rule_roll", "0.05"))
        self.assertTrue(recs.resolved(forced, self.reply("let-happen"), "ROLL/rule_roll", "0.05"))
        self.assertTrue(recs.resolved(forced, self.reply("done"), "ROLL/rule_roll", "9.99"))
        self.assertFalse(recs.resolved(forced, None, "ROLL/rule_roll", "0.05"))

    def test_undo_fold(self) -> None:
        records = [
            {"utc": "2026-11-03T15:00:00Z", "number": 41, "command": "skip"},
            {"utc": "2026-11-03T15:01:00Z", "number": 42, "command": "alert-set"},
            {"utc": "2026-11-03T15:02:00Z", "number": 41, "command": "undo"},
            {"utc": "2026-11-03T15:03:00Z", "number": 43, "command": "done", "part": True},
        ]
        standing = recs.effective_replies(records)
        self.assertEqual({42}, set(standing))
        today = datetime.date(2026, 11, 3)
        self.assertEqual("alert-set", recs.undoable(records, 42, today)[0]["command"])  # type: ignore[index]
        self.assertIsNone(recs.undoable(records, 42, datetime.date(2026, 11, 4))[0])
        self.assertIsNone(recs.undoable(records, 41, today)[0])
        done = records + [{"utc": "2026-11-03T15:04:00Z", "number": 44, "command": "done"}]
        self.assertIn("positions file", recs.undoable(done, 44, today)[1])

    def test_implied_net(self) -> None:
        short = [{"open_quantity": "-2"}, {"open_quantity": "-2", "opens": True}]
        self.assertEqual((D("0.07"), "credit"), recs.implied_net(short, (D("3.50"), D("3.57"))))
        self.assertEqual((D("0.07"), "debit"), recs.implied_net(short, (D("3.57"), D("3.50"))))
        long = [{"open_quantity": "1"}, {"open_quantity": "1", "opens": True}]
        self.assertEqual((D("1.00"), "credit"), recs.implied_net(long, (D("5.00"), D("4.00"))))


if __name__ == "__main__":
    unittest.main()
