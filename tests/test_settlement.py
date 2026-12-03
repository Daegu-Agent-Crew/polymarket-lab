import importlib.util
from pathlib import Path
import unittest
spec=importlib.util.spec_from_file_location('settle',Path(__file__).resolve().parents[1]/'scripts/simulate_settlement.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
def bet(id='B3',side='No',points=30):return dict(id=id,agent=id,market='M2',side=side,points=points)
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
if __name__=='__main__':unittest.main()
