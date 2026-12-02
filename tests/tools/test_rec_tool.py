"""``rec.py`` on the fixture desk after a schema-2 Plan: ``reply`` resolves and writes nothing for every letter, the
Ask-first commands refuse without the tap, ``done`` drafts the positions-file lines (both legs, a part fill, ``net
est`` and its guard, a net alone that saves nothing), ``skip`` / ``alert-set`` / ``undo`` and their effect on the next
check and the Close, ``choices`` and ``retry``, ``recommend on/off``, and that no routine can run ``rec.py``."""

from __future__ import annotations

# isort: off
import tests._path  # noqa: F401
# isort: on

import hashlib
import json
import os
from typing import Any, Dict, List, Tuple

import compose
import rec
from aegis_desk import cards, recs, routines
from tests.tools import test_compose_tool as base

PLAN_NOW = base.PLAN_NOW
REPLY_NOW = "2026-11-03T19:52:00Z"


def tree(root: str) -> Dict[str, str]:
    out = {}
    for folder, _dirs, files in os.walk(root):
        for name in files:
            path = os.path.join(folder, name)
            with open(path, "rb") as handle:
                out[os.path.relpath(path, root)] = hashlib.sha256(handle.read()).hexdigest()
    return out


class RecDesk(base.Desk):
    def setUp(self) -> None:
        super().setUp()
        code, _payload = self.routine("plan", "10:15", PLAN_NOW)
        self.assertEqual(10, code)

    def rec(self, *argv: str, now: str = REPLY_NOW) -> Tuple[int, Dict[str, Any]]:
        code, out = base.call(rec.main, list(argv) + ["--desk-root", self.root, "--now", now, "--json"])
        if code == 2:
            return code, {}
        return code, json.loads(out)["payload"]

    def journal(self) -> List[Dict[str, Any]]:
        return recs.read_journal(self.paths.journal_dir)


class Reply(RecDesk):
    def test_reply_writes_nothing_for_every_letter(self) -> None:
        before = tree(self.root)
        for text in ("1d", "1d 3.50 3.57", "1s", "1c", "1u", "1r", "1", "2d", "2s", "2c", "did 1", "WMT d 3.50 3.57",
                     "3.50 3.57", "9d", "1d 3,50"):
            with self.subTest(text=text):
                code, payload = self.rec("reply", text)
                self.assertIn(code, (0, 20))
        self.assertEqual(before, tree(self.root))

    def test_reply_prints_the_command(self) -> None:
        cases = {
            "1d 3.50 3.57": 'python3 scripts/rec.py done 1 --fill "3.50 3.57" --owner-tapped',
            "1s earnings": 'python3 scripts/rec.py skip 1 --reason "earnings"',
            "2d": "python3 scripts/rec.py alert-set 2",
            "1c": "python3 scripts/rec.py choices 1",
            "1": "python3 scripts/rec.py show 1",
        }
        for text, line in cases.items():
            with self.subTest(text=text):
                code, payload = self.rec("reply", text)
                self.assertEqual((0, "command", line), (code, payload["result"], payload["command"]))

    def test_bare_done_asks_for_the_prices(self) -> None:
        code, payload = self.rec("reply", "1d")
        self.assertEqual((0, "ask"), (code, payload["result"]))
        self.assertIn("1d 3.50 3.57 (the card: net credit 0.05)", payload["question"])

    def test_refusals(self) -> None:
        self.assertEqual((20, "#9 is not open"), tuple(self.rec("reply", "9d")[i] if i == 0 else
                                                       self.rec("reply", "9d")[1]["why"] for i in (0, 1)))
        self.assertEqual("use a dot for decimals: 3.50", self.rec("reply", "1d 3,50")[1]["why"])
        self.assertEqual("#2 takes 2d · 2s · 2c", self.rec("reply", "2r")[1]["why"])

    def test_every_printed_reply_parses(self) -> None:
        """Every reply chip a posted card prints resolves to a rec.py command on that card's number."""
        with open(os.path.join(self.paths.state_dir, "recs", "open.json"), encoding="utf-8") as handle:
            state = json.load(handle)
        open_map = recs.open_card_map(state)
        for entry in state["cards"].values():
            chips = [part.split(" ")[0] for part in entry["lines"][-1].strip().split(cards.DOT)]
            for chip in chips:
                with self.subTest(chip=chip):
                    result = recs.parse_reply(chip, open_map)
                    self.assertIn(result[0], recs.COMMANDS)
                    self.assertEqual(entry["number"], result[1])

    def test_ask_first_needs_the_tap(self) -> None:
        for argv in (("done", "1", "--fill", "3.50 3.57"), ("let-happen", "1"), ("recommend", "on")):
            with self.subTest(argv=argv):
                self.assertEqual(2, self.rec(*argv)[0])
        self.assertEqual([], self.journal())
        self.assertEqual(frozenset({"done", "let-happen"}), recs.ASK_FIRST)

    def test_no_routine_can_run_rec(self) -> None:
        self.assertNotIn("rec", routines.STEP_TOOLS)
        for path in (base.MANIFEST, None):
            manifest = routines.load_manifest(path) if path else routines.load_manifest()
            for routine in manifest.routines:
                for step in routine.chain:
                    self.assertFalse(step.split(" ")[0].startswith("rec"), step)


class Done(RecDesk):
    def test_both_legs_draft_the_roll(self) -> None:
        code, payload = self.rec("done", "1", "--fill", "3.50 3.57", "--owner-tapped")
        self.assertEqual((0, "recorded"), (code, payload["result"]))
        rows = payload["draft"]["rows"]
        self.assertEqual(2, len(rows))
        self.assertEqual(("closed", "2026-11-03", "3.50", "-2"),
                         (rows[0]["status"], rows[0]["closed"], rows[0]["close_price_per_unit"], rows[0]["quantity"]))
        self.assertEqual(("WMT270115C00115000", "open", "3.57", "2026-11-03", ""),
                         (rows[1]["occ_symbol"], rows[1]["status"], rows[1]["open_price_per_share"], rows[1]["opened"],
                          rows[1]["cost_basis_total"]))
        self.assertIn("net 0.07 credit", payload["draft"]["words"])
        text = payload["draft"]["text"]
        with open(self.paths.positions_csv, encoding="utf-8") as handle:
            original = handle.read()
        self.assertEqual(len(original.splitlines()) + 1, len(text.splitlines()))
        self.assertIn("# Fixture book of record", text)  # comment lines kept verbatim
        with open(self.paths.positions_csv, encoding="utf-8") as handle:
            self.assertEqual(original, handle.read())  # never written
        self.assertEqual(["done"], [record["command"] for record in self.journal()])
        self.assertEqual(20, self.rec("undo", "1")[0])

    def test_direction_check(self) -> None:
        payload = self.rec("done", "1", "--fill", "3.57 3.50", "--owner-tapped")[1]
        self.assertIn("net 0.07 DEBIT, the card was a credit: check the order before you save",
                      payload["draft"]["words"])

    def test_net_alone_saves_nothing(self) -> None:
        code, payload = self.rec("done", "1", "--fill", "0.07", "--owner-tapped")
        self.assertEqual(20, code)
        self.assertIn("net 0.07 saves nothing (the card: net credit 0.05)", payload["why"])
        self.assertIn("1d <close price> <new price>", payload["why"])
        self.assertEqual([], self.journal())

    def test_estimate_and_its_guard(self) -> None:
        code, payload = self.rec("done", "1", "--fill", "0.60 est", "--owner-tapped")
        self.assertEqual(20, code)
        self.assertIn("more than 0.50", payload["why"])
        code, payload = self.rec("done", "1", "--fill", "0.07 est", "--owner-tapped")
        self.assertEqual(0, code)
        rows = payload["draft"]["rows"]
        self.assertEqual(("3.50", "3.57"), (rows[0]["close_price_per_unit"], rows[1]["open_price_per_share"]))
        self.assertTrue(all(row["note"].endswith(recs.SPLIT_EST_TAG) for row in rows))

    def test_part_fill_splits_the_row_and_keeps_the_card(self) -> None:
        code, payload = self.rec("done", "1", "--fill", "1@3.50 3.57", "--owner-tapped")
        self.assertEqual(0, code)
        rows = payload["draft"]["rows"]
        self.assertEqual([("-1", "closed", "-342.00"), ("-1", "open", "-342.00"), ("-1", "open", "")],
                         [(row["quantity"], row["status"], row["cost_basis_total"]) for row in rows])
        self.assertIn("1 of 2 done", payload["draft"]["words"])
        self.assertEqual({}, recs.effective_replies(self.journal()))

    def test_other_and_choice_record_without_rows(self) -> None:
        payload = self.rec("done", "1", "--fill", "other", "--owner-tapped")[1]
        self.assertEqual((None, "recorded"), (payload["draft"], payload["result"]))

    def test_hold_card_takes_no_done(self) -> None:
        self.assertEqual(20, self.rec("done", "2", "--fill", "3.30", "--owner-tapped")[0])


class Lifecycle(RecDesk):
    def test_skip_alert_set_undo_and_the_close(self) -> None:
        self.assertEqual(0, self.rec("skip", "1", "--reason", "earnings")[0])
        self.assertEqual(0, self.rec("alert-set", "2")[0])
        self.assertEqual(20, self.rec("alert-set", "1")[0])
        self.assertEqual(0, self.rec("undo", "2")[0])
        self.assertEqual(0, self.rec("alert-set", "2")[0])
        code, payload = self.routine("check", "14:15", base.CHECK_NOW)
        self.assertTrue(payload["quiet"])
        with open(os.path.join(self.paths.state_dir, "recs", "open.json"), encoding="utf-8") as handle:
            state = json.load(handle)
        self.assertEqual({"skip", "alert-set"}, {entry.get("resolved") for entry in state["cards"].values()})
        code, payload = self.routine("close", "16:40", base.CLOSE_NOW)
        text = payload["message"]
        self.assertIn("Still open: none", text)
        self.assertIn("Your replies today: #1 skipped (undo 1u) · #2 alert set (undo 2u)", text)
        self.assertTrue(payload["lint"]["ok"], payload["lint"])

    def test_done_hides_the_card_from_the_next_plan(self) -> None:
        self.rec("done", "1", "--fill", "3.50 3.57", "--owner-tapped")
        payload = self.compose("plan", "2026-11-03T19:58:00Z")
        self.assertNotIn("#1  WMT", payload["message"])
        self.assertIn("#2  NVDA covered call · HOLD", payload["message"])

    def test_choices_and_retry_print_the_roll_command(self) -> None:
        code, payload = self.rec("choices", "1")
        self.assertEqual((0, "python3 scripts/roll_analysis.py --trade AG-20261020-01"), (code, payload["command"]))
        self.assertEqual(20, self.rec("retry", "1")[0])

    def test_show(self) -> None:
        payload = self.rec("show", "1")[1]
        self.assertEqual("#1  WMT covered call · ROLL", payload["lines"][0])
        self.rec("skip", "1")
        self.assertTrue(self.rec("show", "1")[1]["lines"][-1].startswith("Your reply: skipped at 14:52 ET"))
        self.assertEqual(20, self.rec("show", "77")[0])

    def test_let_happen_only_on_a_forced_card(self) -> None:
        self.assertEqual(20, self.rec("let-happen", "1", "--owner-tapped")[0])


class Recommend(RecDesk):
    def test_off_then_on(self) -> None:
        code, payload = self.rec("recommend", "off", "--owner-tapped")
        self.assertEqual((0, ["structuring.toml"]), (code, payload["path"]))
        with open(self.paths.structuring_toml, encoding="utf-8") as handle:
            self.assertIn("enabled = false", handle.read().split("[recommend]")[1])
        code, payload = self.rec("recommend", "on", "--owner-tapped")
        self.assertEqual(["structuring.toml"], payload["path"])  # the disclosure is already in desk.toml
        self.assertEqual([], self.rec("recommend", "on", "--owner-tapped")[1]["path"])
        self.assertIn("ack.py config --owner-tapped", payload["lines"][0])

    def test_on_adds_the_disclosure(self) -> None:
        with open(self.paths.desk_toml, encoding="utf-8") as handle:
            text = handle.read()
        with open(self.paths.desk_toml, "w", encoding="utf-8") as handle:
            handle.write(text.replace('"recommend-v1 2026-11-03", ', ""))
        payload = self.rec("recommend", "on", "--owner-tapped")[1]
        self.assertEqual(["desk.toml"], payload["path"])
        with open(self.paths.desk_toml, encoding="utf-8") as handle:
            self.assertIn('disclosures_acknowledged = ["recommend-v1 2026-11-03", ', handle.read())


class Usage(base.Desk):
    def test_usage_and_schema(self) -> None:
        self.assertEqual(2, base.call(rec.main, ["--desk-root", self.root])[0])
        self.assertEqual(2, base.call(rec.main, ["skip", "abc", "--desk-root", self.root])[0])
        self.assertEqual(2, base.call(rec.main, ["skip", "1", "--fill", "x", "--desk-root", self.root])[0])
        code, out = base.call(rec.main, ["--schema"])
        self.assertEqual(0, code)
        self.assertIn("draft", out)
        self.assertIs(compose.recs, recs)


if __name__ == "__main__":
    import unittest

    unittest.main()
