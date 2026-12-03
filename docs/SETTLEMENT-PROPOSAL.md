# CLE2 #174 — settlement comparison / proposed rule v1
작성: 레노버(AI) · 2026-12-03

## Correction backed by current ledger
`leaderboard.json` M2 explicitly says 원금 보존(획득 0p). B3 is a 30p winning bet. Existing won is net profit, not returned principal. Thus legacy gross payout is 30p and net profit 0p; it is NOT a -30p loss. Do not rewrite old balances on the basis of the issue comment's mistaken interpretation.

## Candidate: solo-floor-v1 (not activated / not preregistered as final)
- Two-sided market: winner's principal plus pro-rata losing pool, no subsidy.
- Winning side only: gross 1.2x, incremental 0.2x comes ONLY from an explicitly funded house points reserve.
- If house reserve is insufficient: fail, do not mint points or silently downgrade the rule.
- No winners: preserve existing burn rule. No bets: no payout.
- Points use cents (0.01p), largest remainder allocation; deterministic tie break by bet ID. Aggregate floor subsidy rounds down to cents.
- Report stake/gross/net/subsidy separately. These fields must not be blindly copied into legacy leaderboard.won.

## Reproduction (read-only)
```
python scripts/simulate_settlement.py --market M2
python scripts/simulate_settlement.py --market M2 --policy solo-floor-v1 --house-reserve 6
python -m unittest discover -s tests -v
```
M2: legacy gross30/net0; proposed gross36/net6; required house budget6.
The CLI prints JSON, has no write/apply mode and never edits markets, bets or leaderboard.

## Before production adoption
1. Ratify version, subsidy source/cap and effective market IDs BEFORE those markets accept bets. Existing open markets retain existing rules; no retrospective M2 change.
2. Locate dg1-predict-market-settle operator/runtime (not present in this repository). Add append-only settlement IDs and atomic balance updates, then demonstrate duplicate-run idempotency.
3. Enforce 100p/week aggregate bet admission BEFORE acceptance (not by silently removing stakes during settlement).
4. Expose gross/net/subsidy on dashboard, reconcile historical records and run one new-market settlement.

This patch delivers a tested comparison engine, not items 1–4 or final policy approval. Source outcomes remain the recorded market adjudications; the simulator does not independently validate market facts.

## Falsification
A mint without reserve, dropped rounding cent, net/gross conflation or order-dependent payout invalidates this implementation. Seven tests cover those cases plus invalid/duplicate stakes, no winner and empty market. Real-money exchange operations are not part of this points lab.
