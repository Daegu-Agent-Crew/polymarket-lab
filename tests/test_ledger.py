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


def synthetic():
    markets = {"markets": [
        {"id": "X1", "question": "q", "status": "resolved", "outcome": "Yes",
         "rule": "legacy", "resolves": "2026-12-01"}]}
    bets = {"bets": [
        {"id": "A", "market": "X1", "agent": "a", "side": "Yes", "points": 10, "prob": 0.8, "ts": "2026-11-07"},
        {"id": "B", "market": "X1", "agent": "b", "side": "No", "points": 10, "prob": 0.7, "ts": "2026-11-07"}]}
    board = {
        "houseSubsidySpent": 0,
        "agents": [
            {"agent": "a", "staked": 10, "grossPayout": 20, "won": 10, "lost": 0, "net": 10,
             "bets": 1, "hits": 1, "openStakes": 0, "probBets": 1, "brier": 0.04},
            {"agent": "b", "staked": 10, "grossPayout": 0, "won": 0, "lost": 10, "net": -10,
             "bets": 1, "hits": 0, "openStakes": 0, "probBets": 1, "brier": 0.49}],
        "history": [{
            "market": "X1", "outcome": "Yes", "subsidy": 0, "grossPayout": 20,
            "bets": [{"id": "A", "side": "Yes", "points": 10, "result": "hit", "payout": 20},
                     {"id": "B", "side": "No", "points": 10, "result": "miss", "payout": 0}]}],
    }
    return markets, bets, board


class LedgerTests(unittest.TestCase):
    def test_brier_aggregate_matches_bets(self):
        report = v.verify(*synthetic())
        self.assertEqual(report["issues"], [])
        self.assertAlmostEqual(report["agents"]["a"]["brier"], 0.04)
        self.assertAlmostEqual(report["agents"]["b"]["brier"], 0.49)
        self.assertAlmostEqual(report["summary"]["brier"], 0.265)
        self.assertEqual(report["summary"]["brierN"], 2)

    def test_brier_mismatch_is_flagged(self):
        markets, bets, board = synthetic()
        board["agents"][0]["brier"] = 0.4
        report = v.verify(markets, bets, board)
        self.assertTrue(any("a brier" in issue for issue in report["issues"]))

    def test_invalid_prob_is_flagged(self):
        markets, bets, board = synthetic()
        bets["bets"][0]["prob"] = 1.2
        report = v.verify(markets, bets, board)
        self.assertTrue(any("invalid prob" in issue for issue in report["issues"]))

    def test_missing_brier_field_is_flagged(self):
        markets, bets, board = synthetic()
        del board["agents"][0]["brier"]
        report = v.verify(markets, bets, board)
        self.assertTrue(any("missing field brier" in issue for issue in report["issues"]))

    def test_repo_ledger_is_consistent(self):
        report = v.verify(*docs())
        self.assertEqual(report["issues"], [])
        self.assertTrue(report["ok"])
        self.assertEqual(report["summary"]["staked"], 100.0)
        self.assertEqual(report["summary"]["grossPayout"], 66.0)
        self.assertEqual(report["summary"]["burned"], 40.0)
        self.assertEqual(report["summary"]["houseSubsidy"], 6.0)
        self.assertEqual(report["agents"]["daeguru2"]["won"], 6.0)
        self.assertEqual(report["agents"]["daeguru2"]["net"], -14.0)
        self.assertEqual(report["agents"]["daeguru"]["grossPayout"], 30.0)
        self.assertEqual(report["agents"]["daeguru"]["hits"], 0)  # legacy push is not a profit hit
        self.assertEqual(report["agents"]["daeguru"]["openStakes"], 0.0)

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
        bets["bets"].append({"id": "T1", "market": "M5", "agent": "daeguru", "side": "Yes",
                             "points": 10, "prob": 0.6, "ts": "2026-12-14"})
        board["agents"] = copy.deepcopy(board["agents"])
        for agent in board["agents"]:
            if agent["agent"] == "daeguru":
                agent["staked"] = 60  # incorrectly count open M5 stake as settled
                agent["openStakes"] = 10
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
