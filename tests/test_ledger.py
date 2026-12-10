import copy
import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("verify_ledger", ROOT / "scripts" / "verify_ledger.py")
v = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(v)


def load(name):
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


def docs():
    return load("markets.json"), load("bets.json"), load("leaderboard.json")


class LedgerTests(unittest.TestCase):
    def test_repo_ledger_is_consistent(self):
        report = v.verify(*docs())
        self.assertEqual(report["issues"], [])
        self.assertTrue(report["ok"])
        self.assertEqual(report["summary"]["staked"], 70.0)
        self.assertEqual(report["summary"]["grossPayout"], 36.0)
        self.assertEqual(report["summary"]["burned"], 40.0)
        self.assertEqual(report["summary"]["houseSubsidy"], 6.0)
        self.assertEqual(report["agents"]["daeguru2"]["won"], 6.0)
        self.assertEqual(report["agents"]["daeguru2"]["net"], -14.0)
        self.assertEqual(report["agents"]["daeguru"]["openStakes"], 30.0)

    def test_gross_payout_in_won_is_rejected(self):
        markets, bets, board = docs()
        for agent in board["agents"]:
            if agent["agent"] == "daeguru2":
                agent["won"] = 36  # gross instead of net: the 2026-12-08 bug
        report = v.verify(markets, bets, board)
        self.assertFalse(report["ok"])
        self.assertTrue(any("daeguru2 won" in issue for issue in report["issues"]))

    def test_subsidy_must_be_recorded(self):
        markets, bets, board = docs()
        board["houseSubsidySpent"] = 0
        report = v.verify(markets, bets, board)
        self.assertTrue(any("houseSubsidySpent" in issue for issue in report["issues"]))

    def test_history_bet_payout_must_match(self):
        markets, bets, board = docs()
        for entry in board["history"]:
            if entry["market"] == "M2":
                entry["bets"][0]["payout"] = 30
        report = v.verify(markets, bets, board)
        self.assertTrue(any("payout" in issue for issue in report["issues"]))

    def test_missing_history_for_resolved_market(self):
        markets, bets, board = docs()
        board["history"] = [h for h in board["history"] if h["market"] != "M2"]
        report = v.verify(markets, bets, board)
        self.assertTrue(any("M2 missing" in issue for issue in report["issues"]))

    def test_open_market_must_not_be_ranked(self):
        markets, bets, board = docs()
        board["agents"] = copy.deepcopy(board["agents"])
        for agent in board["agents"]:
            if agent["agent"] == "daeguru":
                agent["staked"] = 50  # count the open M1 stake as settled
                agent["lost"] = 50
                agent["net"] = -50
        report = v.verify(markets, bets, board)
        self.assertFalse(report["ok"])
        self.assertTrue(any("daeguru staked" in issue for issue in report["issues"]))

    def test_weekly_cap_is_warned(self):
        markets, bets, board = docs()
        bets["bets"] = bets["bets"] + [
            {"id": "T1", "market": "M1", "agent": "laika", "side": "Yes", "points": 60, "ts": "2026-11-08"},
            {"id": "T2", "market": "M1", "agent": "laika", "side": "Yes", "points": 60, "ts": "2026-11-08"},
        ]
        report = v.verify(markets, bets, board)
        self.assertTrue(any("weekly cap" in w for w in report["warnings"]))

    def test_duplicate_bet_id_is_rejected_by_engine(self):
        with self.assertRaises(ValueError):
            v.engine.settle([{"id": "B1", "agent": "a", "market": "M2", "side": "No", "points": 1}] * 2, "M2", "No")

    def test_cents_rejects_sub_cent(self):
        with self.assertRaises(ValueError):
            v.cents(0.001)


if __name__ == "__main__":
    unittest.main()
