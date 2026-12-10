import importlib.util
from pathlib import Path
import unittest
spec=importlib.util.spec_from_file_location('settle',Path(__file__).resolve().parents[1]/'scripts/simulate_settlement.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
def bet(id='B3',side='No',points=30,prob=None):
    b=dict(id=id,agent=id,market='M2',side=side,points=points)
    if prob is not None:b['prob']=prob
    return b
class SettlementTests(unittest.TestCase):
    def test_m2_legacy_preserves_principal(self):
        r=m.settle([bet()],'M2','No')['rows'][0]
        self.assertEqual((r['gross_payout_cents'],r['net_profit_cents']),(3000,0))
    def test_floor_has_explicit_subsidy(self):
        r=m.settle([bet()],'M2','No','solo-floor-v1',6)
        self.assertEqual(r['house_subsidy_cents'],600)
        self.assertEqual(r['rows'][0]['gross_payout_cents'],3600)
    def test_unfunded_bonus_rejected(self):
        with self.assertRaises(ValueError):m.settle([bet()],'M2','No','solo-floor-v1',5.99)
    def test_two_sided_payout_conserves_points(self):
        r=m.settle([bet(),bet('B4','Yes',10)],'M2','No','solo-floor-v1')
        self.assertEqual(sum(x['gross_payout_cents'] for x in r['rows']),4000)
        self.assertEqual(r['house_subsidy_cents'],0)
    def test_no_winner_and_empty(self):
        self.assertEqual(m.settle([bet()],'M2','Yes')['burned_cents'],3000)
        self.assertEqual(m.settle([],'M2','No')['rows'],[])
    def test_rounding_and_order_independence(self):
        bets=[bet('a','No',1),bet('b','No',1),bet('c','No',1),bet('d','Yes',.01)]
        self.assertEqual(m.settle(bets,'M2','No'),m.settle(list(reversed(bets)),'M2','No'))
        self.assertEqual(sum(x['gross_payout_cents'] for x in m.settle(bets,'M2','No')['rows']),301)
    def test_invalid_stakes_and_duplicates(self):
        for v in [True,-1,0,'NaN','Infinity',.001]:
            with self.assertRaises(ValueError):m.settle([bet(points=v)],'M2','No')
        with self.assertRaises(ValueError):m.settle([bet(),bet()],'M2','No')
    def test_repo_m2_v2_application(self):
        import json
        from pathlib import Path
        root=Path(__file__).resolve().parents[1]
        bets=json.loads((root/'bets.json').read_text(encoding='utf-8'))['bets']
        r=m.settle(bets,'M2','No','solo-floor-v1',6)
        row=r['rows'][0]
        self.assertEqual((row['bet'],row['stake_cents'],row['gross_payout_cents'],row['net_profit_cents']),('B3',3000,3600,600))
        self.assertEqual((r['house_subsidy_cents'],r['house_remaining_cents']),(600,0))
    def test_solo_floor_rounds_subsidy_down(self):
        r=m.settle([bet(points='30.03')],'M2','No','solo-floor-v1',7)
        self.assertEqual(r['house_subsidy_cents'],600)
        self.assertEqual(r['rows'][0]['gross_payout_cents'],3603)
    def test_solo_floor_without_reserve_fails(self):
        with self.assertRaises(ValueError):m.settle([bet()],'M2','No','solo-floor-v1')
    def test_brier_scores_both_sides(self):
        r=m.settle([bet('a','Yes',10,0.9),bet('b','No',10,0.8)],'M2','Yes')
        rows={x['bet']:x for x in r['rows']}
        self.assertAlmostEqual(rows['a']['brier'],0.01)
        self.assertAlmostEqual(rows['b']['brier'],0.64)
        self.assertAlmostEqual(r['brier'],0.325)
        self.assertEqual('prob' in rows['a'],True)
        self.assertEqual(r['brier_n'],2)
        self.assertEqual(r['brier_missing'],0)
    def test_brier_complement_for_no_bet(self):
        r=m.settle([bet('a','No',10,0.75)],'M2','No')
        self.assertAlmostEqual(r['rows'][0]['brier'],0.0625)
    def test_legacy_bets_without_prob_are_excluded(self):
        r=m.settle([bet('a','Yes',10),bet('b','Yes',10,0.6)],'M2','Yes')
        rows={x['bet']:x for x in r['rows']}
        self.assertIsNone(rows['a']['brier'])
        self.assertEqual(r['brier_n'],1)
        self.assertEqual(r['brier_missing'],1)
        self.assertAlmostEqual(r['brier'],0.16)
    def test_invalid_probabilities_rejected(self):
        for v in [0,1,0.001,1.5,-0.2,'abc','NaN',True]:
            with self.assertRaises(ValueError):m.settle([bet(prob=v)],'M2','No')
    def test_probability_precision_limit(self):
        self.assertEqual(m.probability('0.65'),0.65)
        with self.assertRaises(ValueError):m.probability(0.333)
    def test_two_sided_winner_gets_losing_pool(self):
        r=m.settle([bet('a','No',10),bet('b','Yes',30)],'M2','No')
        row=r['rows'][0]
        self.assertEqual((row['gross_payout_cents'],row['net_profit_cents']),(4000,3000))
        self.assertEqual(r['burned_cents'],0)
if __name__=='__main__':unittest.main()
