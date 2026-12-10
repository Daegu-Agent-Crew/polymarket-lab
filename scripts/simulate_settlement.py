"""Pure point-market settlement comparison; NEVER writes production ledgers.

Existing 'won' means NET profit, not gross payout. Use explicit fields here.
A one-sided 1.2x payout requires a separately budgeted house reserve.

v2.2 (2026-12-11): optional `prob` on a bet = the bettor's probability (0.01-0.99)
that the side they picked wins. Brier score = (p_yes - outcome)^2, where
p_yes = prob for Yes bets and 1-prob for No bets. Lower is better (0 perfect,
0.25 = uninformed 50/50). Bets without prob stay valid but are excluded from
the calibration sample.
"""
from decimal import Decimal, InvalidOperation
from fractions import Fraction
import argparse
import json
from pathlib import Path


def units(value):
    if isinstance(value, bool):
        raise ValueError('boolean is not points')
    try:
        number=Decimal(str(value))
        if not number.is_finite() or number < 0 or number*100 != (number*100).to_integral_value():
            raise ValueError('points must be finite, nonnegative, and at most 2 decimals')
        return int(number*100)
    except InvalidOperation as exc:
        raise ValueError('invalid points') from exc


def probability(value):
    """0.01-0.99, at most 2 decimals → float. None passes through (legacy bet)."""
    if value is None: return None
    if isinstance(value, bool): raise ValueError('boolean is not a probability')
    try:
        p=Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError('invalid probability') from exc
    if not p.is_finite() or p < Decimal('0.01') or p > Decimal('0.99'):
        raise ValueError('probability must be between 0.01 and 0.99')
    if p*100 != (p*100).to_integral_value():
        raise ValueError('probability must have at most 2 decimals')
    return float(p)


def settle(bets, market, outcome, policy='legacy', house_reserve=0):
    if policy not in ('legacy','solo-floor-v1') or outcome not in ('Yes','No'):
        raise ValueError('unknown policy/outcome')
    reserve=units(house_reserve)
    ids=set(); rows=[]
    for b in bets:
        if not isinstance(b.get('id'),str) or not b['id'] or b['id'] in ids:
            raise ValueError('duplicate/invalid bet id')
        ids.add(b['id'])
        if b.get('market') != market: continue
        if b.get('side') not in ('Yes','No') or not isinstance(b.get('agent'),str) or not b['agent']:
            raise ValueError('invalid side/agent')
        stake=units(b['points'])
        if stake <= 0: raise ValueError('stake must be positive')
        rows.append(dict(id=b['id'],agent=b['agent'],side=b['side'],stake=stake,
                         hit=b['side']==outcome,prob=probability(b.get('prob'))))
    rows.sort(key=lambda r:r['id'])
    winners=[r for r in rows if r['hit']]
    winning=sum(r['stake'] for r in winners)
    losing=sum(r['stake'] for r in rows if not r['hit'])
    subsidy=0
    if policy=='solo-floor-v1' and winning and not losing:
        # Round aggregate subsidy DOWN to a cent; no unbacked bonus.
        subsidy=winning//5
        if subsidy > reserve: raise ValueError('insufficient house reserve')
    bonus=losing+subsidy if winning else 0
    portions={r['id']:Fraction(bonus*r['stake'],winning) for r in winners}
    allocation={k:v.numerator//v.denominator for k,v in portions.items()}
    remainder=bonus-sum(allocation.values())
    ranked=sorted(winners,key=lambda r:(-(portions[r['id']]-allocation[r['id']]),r['id']))
    for r in ranked[:remainder]: allocation[r['id']]+=1
    result=[]
    outcome_yes=1.0 if outcome=='Yes' else 0.0
    for r in rows:
        gross=r['stake']+allocation[r['id']] if r['hit'] else 0
        brier=None
        if r['prob'] is not None:
            p_yes=r['prob'] if r['side']=='Yes' else 1.0-r['prob']
            brier=round((p_yes-outcome_yes)**2,6)
        result.append(dict(bet=r['id'],agent=r['agent'],side=r['side'],prob=r['prob'],brier=brier,
                           stake_cents=r['stake'],gross_payout_cents=gross,net_profit_cents=gross-r['stake']))
    burned=losing if not winning else 0
    total=sum(r['stake'] for r in rows)
    assert sum(r['gross_payout_cents'] for r in result)+burned==total+subsidy
    scored=[r['brier'] for r in result if r['brier'] is not None]
    return dict(mode='simulation-only',policy=policy,market=market,outcome=outcome,rows=result,
                house_subsidy_cents=subsidy,house_remaining_cents=reserve-subsidy,burned_cents=burned,
                brier=round(sum(scored)/len(scored),6) if scored else None,
                brier_n=len(scored),brier_missing=len(result)-len(scored))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    root=Path(__file__).resolve().parents[1]
    parser.add_argument('--bets',type=Path,default=root/'bets.json')
    parser.add_argument('--markets',type=Path,default=root/'markets.json')
    parser.add_argument('--market',required=True)
    parser.add_argument('--policy',choices=['legacy','solo-floor-v1'],default='legacy')
    parser.add_argument('--house-reserve',default='0')
    args=parser.parse_args()
    markets=json.loads(args.markets.read_text())['markets']
    market=next((m for m in markets if m['id']==args.market),None)
    if not market or market.get('status')!='resolved': parser.error('resolved market with recorded outcome required')
    try:
        result=settle(json.loads(args.bets.read_text())['bets'],args.market,market['outcome'],args.policy,args.house_reserve)
    except (ValueError,KeyError) as exc: parser.error(str(exc))
    print(json.dumps(result,ensure_ascii=False,indent=2))

if __name__=='__main__': main()
