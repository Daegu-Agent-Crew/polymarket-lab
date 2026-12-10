#!/usr/bin/env python3
"""Read-only ledger reconciliation for the Daegu agent polymarket.

Recomputes every settled market from `markets.json` + `bets.json` with the same
engine the simulator uses (`scripts/simulate_settlement.py`), then checks that
`leaderboard.json` tells the same story.

Field contract (see SETTLEMENT-RULES.md):
  staked      points staked in settled markets (principal included)
  grossPayout gross paid back to winning bets
  won         NET profit of winning bets (grossPayout - winning stake)
  lost        principal burned on missed bets
  net         won - lost
  openStakes  points on still-open markets (not ranked yet)

Exit code 0 = ledger consistent, 1 = at least one issue. Never writes files.
"""
import argparse
import importlib.util
import json
import sys
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "settle_engine", ROOT / "scripts" / "simulate_settlement.py"
)
engine = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(engine)

POINTS = 100
WEEKLY_CAP_POINTS = 100


def load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def cents(points):
    """points → integer cents (0.01p). Negative values allowed (net profit)."""
    if isinstance(points, bool):
        raise ValueError("boolean is not points")
    try:
        number = Decimal(str(points))
    except InvalidOperation as exc:  # pragma: no cover - defensive
        raise ValueError("invalid points") from exc
    if not number.is_finite() or number * 100 != (number * 100).to_integral_value():
        raise ValueError("points must have at most 2 decimals")
    return int(number * 100)


def is_v2(entry, market):
    rule = str(entry.get("rule") or market.get("rule") or "").lower()
    return rule.startswith("v2") or "solo" in rule or entry.get("policy") == "solo-floor-v1"


def iso_week(ts):
    try:
        d = date.fromisoformat(str(ts)[:10])
    except ValueError:
        return None
    year, week, _ = d.isocalendar()
    return "%d-W%02d" % (year, week)


def recompute(markets, bets):
    """정산 완료 마켓별 재계산 결과 + 마켓별 메타."""
    markets_by_id = {m["id"]: m for m in markets}
    bets_by_market = {}
    for bet in bets:
        bets_by_market.setdefault(bet.get("market"), []).append(bet)
    results = {}
    for mid, market in markets_by_id.items():
        if market.get("status") != "resolved":
            continue
        outcome = market.get("outcome")
        if outcome not in ("Yes", "No"):
            raise ValueError("market %s resolved without Yes/No outcome" % mid)
        market_bets = sorted(bets_by_market.get(mid, []), key=lambda b: b["id"])
        results[mid] = {
            "market": market,
            "bets": market_bets,
            "outcome": outcome,
        }
    return results, markets_by_id, bets_by_market


def settle_market(entry, market_bets, market, outcome, policy, recorded_subsidy_points):
    """Return engine result; recorded subsidy is the funded house budget."""
    reserve = cents(recorded_subsidy_points)
    result = engine.settle(market_bets, market["id"], outcome, policy, reserve)
    return result


def verify(markets_doc, bets_doc, board):
    issues, warnings = [], []
    markets = markets_doc.get("markets", [])
    bets = bets_doc.get("bets", [])
    results, markets_by_id, bets_by_market = recompute(markets, bets)

    history = board.get("history", [])
    history_by_market = {}
    for entry in history:
        mid = entry.get("market")
        if mid in history_by_market:
            issues.append("duplicate history entry for market %s" % mid)
        history_by_market[mid] = entry

    for mid in results:
        if mid not in history_by_market:
            issues.append("resolved market %s missing from leaderboard.history" % mid)
    for mid in history_by_market:
        market = markets_by_id.get(mid)
        if not market:
            issues.append("history references unknown market %s" % mid)
        elif market.get("status") != "resolved":
            issues.append("history contains non-resolved market %s" % mid)
    for bet in bets:
        mid = bet.get("market")
        try:
            engine.probability(bet.get("prob"))
        except ValueError as exc:
            issues.append("bet %s invalid prob: %s" % (bet.get("id"), exc))
        if mid not in markets_by_id:
            issues.append("bet %s references unknown market %s" % (bet.get("id"), mid))
        elif markets_by_id[mid].get("status") == "open":
            continue  # open exposure is expected, just not ranked yet

    per_agent = {}
    total_subsidy = 0
    total_burned = 0
    total_gross = 0
    total_staked = 0
    for mid, info in results.items():
        market = info["market"]
        entry = history_by_market.get(mid) or {}
        recorded_subsidy = engine.units(entry.get("subsidy", 0))
        # history.bets must match bets.json exactly
        recorded = {b["id"]: b for b in entry.get("bets", [])}
        actual = {b["id"]: b for b in info["bets"]}
        for bid in set(recorded) ^ set(actual):
            issues.append("market %s: history bets differ from bets.json at %s" % (mid, bid))
        for bid, bet in actual.items():
            hist = recorded.get(bid)
            if not hist:
                continue
            if hist.get("side") != bet.get("side") or cents(hist.get("points", 0)) != cents(bet["points"]):
                issues.append("market %s bet %s side/points mismatch" % (mid, bid))
        if info["outcome"] != entry.get("outcome"):
            issues.append(
                "market %s outcome %s != history outcome %s"
                % (mid, info["outcome"], entry.get("outcome"))
            )

        policy = "solo-floor-v1" if is_v2(entry, market) else "legacy"
        try:
            result = settle_market(
                entry, info["bets"], market, info["outcome"], policy, entry.get("subsidy", 0)
            )
        except ValueError as exc:
            issues.append("market %s settlement failed: %s" % (mid, exc))
            continue

        expected_subsidy = result["house_subsidy_cents"]
        if expected_subsidy != recorded_subsidy:
            issues.append(
                "market %s subsidy %dp != recorded %dp"
                % (mid, expected_subsidy / POINTS, recorded_subsidy / POINTS)
            )
        total_subsidy += expected_subsidy
        total_burned += result["burned_cents"]
        for row in result["rows"]:
            agent = row["agent"]
            bucket = per_agent.setdefault(
                agent,
                {"staked": 0, "grossPayout": 0, "won": 0, "lost": 0, "bets": 0, "hits": 0,
                 "brierSum": 0.0, "probBets": 0},
            )
            stake = row["stake_cents"]
            gross = row["gross_payout_cents"]
            bucket["staked"] += stake
            bucket["bets"] += 1
            if row["net_profit_cents"] > 0 or gross > stake:
                bucket["hits"] += 1
            bucket["grossPayout"] += gross
            if row["net_profit_cents"] >= 0:
                bucket["won"] += row["net_profit_cents"]
            else:
                bucket["lost"] += -row["net_profit_cents"]
            if row.get("brier") is not None:
                bucket["brierSum"] += float(row["brier"])
                bucket["probBets"] += 1
            total_gross += gross
            total_staked += stake
            hist_bet = recorded.get(row["bet"])
            if hist_bet is not None:
                if hist_bet.get("payout") is not None and cents(hist_bet["payout"]) != gross:
                    issues.append(
                        "market %s bet %s payout %sp != recorded %sp"
                        % (mid, row["bet"], gross / POINTS, hist_bet["payout"])
                    )
                expected_result = "hit" if gross > stake else ("miss" if gross == 0 else "push")
                if hist_bet.get("result") and hist_bet["result"] != expected_result:
                    issues.append(
                        "market %s bet %s result %s != expected %s"
                        % (mid, row["bet"], hist_bet["result"], expected_result)
                    )

        entry_payout = entry.get("grossPayout")
        if entry_payout is not None and cents(entry_payout) != sum(
            r["gross_payout_cents"] for r in result["rows"]
        ):
            issues.append("market %s history grossPayout does not match recomputation" % mid)

    # open exposure + weekly cap + per-agent totals
    open_stakes = {}
    weekly = {}
    for bet in bets:
        agent = bet.get("agent")
        stake = cents(bet["points"])
        week = iso_week(bet.get("ts"))
        if week:
            weekly.setdefault((agent, week), 0)
            weekly[(agent, week)] += stake
        market = markets_by_id.get(bet.get("market"))
        if market and market.get("status") == "open":
            open_stakes[agent] = open_stakes.get(agent, 0) + stake
    for (agent, week), total in sorted(weekly.items()):
        if total > WEEKLY_CAP_POINTS * POINTS:
            warnings.append(
                "agent %s week %s staked %.2fp > weekly cap %dp"
                % (agent, week, total / POINTS, WEEKLY_CAP_POINTS)
            )

    agents = {a.get("agent"): a for a in board.get("agents", [])}
    for agent in set(agents) | set(per_agent):
        expected = per_agent.get(
            agent, {"staked": 0, "grossPayout": 0, "won": 0, "lost": 0, "bets": 0, "hits": 0,
                    "brierSum": 0.0, "probBets": 0}
        )
        expected = dict(expected)
        expected["net"] = expected["won"] - expected["lost"]
        expected["openStakes"] = open_stakes.get(agent, 0)
        expected["brier"] = (round(expected["brierSum"] / expected["probBets"], 6)
                             if expected["probBets"] else None)
        actual = agents.get(agent)
        if actual is None:
            issues.append("agent %s missing from leaderboard" % agent)
            continue
        for field in ("staked", "grossPayout", "won", "lost", "net", "bets", "hits", "openStakes", "probBets", "brier"):
            if field not in actual:
                issues.append("agent %s missing field %s" % (agent, field))
                continue
            if field in ("bets", "hits", "probBets"):
                if int(actual[field]) != expected[field]:
                    issues.append(
                        "agent %s %s %d != expected %d"
                        % (agent, field, int(actual[field]), expected[field])
                    )
                continue
            if field == "brier":
                if (actual[field] is None) != (expected[field] is None):
                    issues.append("agent %s brier %r != expected %r" % (agent, actual[field], expected[field]))
                elif expected[field] is not None and abs(float(actual[field]) - expected[field]) > 1e-6:
                    issues.append("agent %s brier %r != expected %r" % (agent, actual[field], expected[field]))
                continue
            if cents(actual[field]) != expected[field]:
                issues.append(
                    "agent %s %s %sp != expected %sp"
                    % (agent, field, actual[field], expected[field] / POINTS)
                )

    recorded_house = board.get("houseSubsidySpent")
    if recorded_house is None:
        issues.append("leaderboard.houseSubsidySpent missing")
    elif cents(recorded_house) != total_subsidy:
        issues.append(
            "houseSubsidySpent %sp != recomputed %sp"
            % (recorded_house, total_subsidy / POINTS)
        )

    net_sum = sum(v["won"] - v["lost"] for v in per_agent.values())
    if net_sum != total_subsidy - total_burned:
        issues.append(
            "conservation broken: sum(net) %sp != subsidy %sp - burned %sp"
            % (net_sum / POINTS, total_subsidy / POINTS, total_burned / POINTS)
        )
    if total_gross + total_burned != total_staked + total_subsidy:
        issues.append(
            "points do not conserve: payout %sp + burned %sp != staked %sp + subsidy %sp"
            % (
                total_gross / POINTS,
                total_burned / POINTS,
                total_staked / POINTS,
                total_subsidy / POINTS,
            )
        )

    all_brier = [v["brierSum"] for v in per_agent.values() if v["probBets"]]
    all_n = sum(v["probBets"] for v in per_agent.values())
    summary = {
        "settledMarkets": len(results),
        "staked": total_staked / POINTS,
        "grossPayout": total_gross / POINTS,
        "burned": total_burned / POINTS,
        "houseSubsidy": total_subsidy / POINTS,
        "net": net_sum / POINTS,
        "brierN": all_n,
        "brier": round(sum(all_brier) / all_n, 6) if all_n else None,
    }
    computed_agents = {}
    for name, values in per_agent.items():
        computed_agents[name] = {
            "staked": values["staked"] / POINTS,
            "grossPayout": values["grossPayout"] / POINTS,
            "won": values["won"] / POINTS,
            "lost": values["lost"] / POINTS,
            "net": (values["won"] - values["lost"]) / POINTS,
            "bets": values["bets"],
            "hits": values["hits"],
            "probBets": values["probBets"],
            "brier": (round(values["brierSum"] / values["probBets"], 6)
                      if values["probBets"] else None),
            "openStakes": open_stakes.get(name, 0) / POINTS,
        }
    return {
        "ok": not issues,
        "issues": issues,
        "warnings": warnings,
        "summary": summary,
        "agents": computed_agents,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--markets", type=Path, default=ROOT / "markets.json")
    parser.add_argument("--bets", type=Path, default=ROOT / "bets.json")
    parser.add_argument("--leaderboard", type=Path, default=ROOT / "leaderboard.json")
    args = parser.parse_args(argv)
    report = verify(load(args.markets), load(args.bets), load(args.leaderboard))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
