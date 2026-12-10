import importlib.util
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("fetcher", ROOT / "scripts" / "fetch_polymarket.py")
f = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(f)

NOW = datetime(2026, 12, 11, 0, 0, tzinfo=timezone.utc)


def market(**kw):
    base = {
        "question": "Will X happen?",
        "slug": "will-x",
        "outcomes": '["Yes", "No"]',
        "outcomePrices": '["0.62", "0.38"]',
        "volume24hr": 1000,
        "volumeNum": 5000,
        "liquidityNum": 700,
        "endDate": "2027-01-01T00:00:00Z",
        "closed": False,
    }
    base.update(kw)
    return base


class OutcomeTests(unittest.TestCase):
    def test_yes_is_found_even_when_second(self):
        row = f.build_row(market(outcomes='["No", "Yes"]', outcomePrices='["0.3", "0.7"]'), now=NOW)
        self.assertEqual(row["probLabel"], "Yes")
        self.assertEqual(row["prob"], 70.0)
        self.assertEqual(row["prices"], [30.0, 70.0])

    def test_team_outcomes_keep_labels(self):
        row = f.build_row(
            market(
                question="Natus Vincere vs Team Liquid",
                outcomes='["Natus Vincere", "Team Liquid"]',
                outcomePrices='["0.0005", "0.9995"]',
            ),
            now=NOW,
        )
        self.assertEqual(row["probLabel"], "Natus Vincere")
        self.assertEqual(row["prob"], 0.05)
        self.assertEqual(row["outcomes"], ["Natus Vincere", "Team Liquid"])
        self.assertEqual(row["prices"], [0.05, 99.95])

    def test_list_payloads_and_missing_prices(self):
        row = f.build_row(
            market(outcomes=["Yes", "No"], outcomePrices=[0.4], volume24hr="12.5", liquidityNum=None),
            now=NOW,
        )
        self.assertEqual(row["prob"], 40.0)
        self.assertEqual(row["prices"], [40.0, None])
        self.assertEqual(row["vol24h"], 12)  # round() of 12.5 is banker's rounding -> 12
        self.assertEqual(row["liquidity"], 0)

    def test_kst_end_time(self):
        self.assertEqual(f.kst_text("2026-12-10T15:00:00Z"), "2026-12-11 00:00")
        self.assertEqual(f.kst_text("2026-12-10T15:00:00+00:00"), "2026-12-11 00:00")
        self.assertIsNone(f.kst_text("not-a-date"))
        self.assertIsNone(f.kst_text(None))


class CategoryTests(unittest.TestCase):
    def test_priority_buckets(self):
        cases = [
            ([{"label": "Sports"}, {"label": "Soccer"}], "스포츠"),
            ([{"label": "Esports"}, {"label": "Dota 2"}], "스포츠"),
            ([{"label": "Fed"}, {"label": "fomc"}], "경제"),
            ([{"label": "Crypto"}, {"label": "Bitcoin"}], "암호화폐"),
            ([{"label": "French Election"}, {"label": "Politics"}], "정치"),
            ([{"label": "Middle East"}], "세계"),
            ([{"label": "Culture"}, {"label": "Movies"}], "문화"),
            ([{"label": "Rewards 20, 4.5, 50"}], "기타"),
        ]
        for tags, expected in cases:
            self.assertEqual(f.categorize(tags), expected, tags)

    def test_event_tags_become_category(self):
        event = {"title": "Fed Decision", "tags": [{"label": "Fed"}]}
        row = f.build_row(market(), event=event, now=NOW)
        self.assertEqual(row["category"], "경제")
        self.assertEqual(row["event"], "Fed Decision")


class BuildRowsTests(unittest.TestCase):
    def test_filters_and_sorting(self):
        events = [
            {
                "title": "E",
                "tags": [{"label": "Esports"}],
                "markets": [
                    market(slug="a", volume24hr=10),
                    market(slug="b", volume24hr=900),
                    market(slug="closed", closed=True),
                    market(slug="stale", endDate="2026-12-01T00:00:00Z"),
                    market(slug="b", volume24hr=1200, question="duplicate higher"),
                ],
            }
        ]
        rows = f.build_rows(events=events, now=NOW, limit=10)
        self.assertEqual([r["slug"] for r in rows], ["b", "a"])
        self.assertEqual(rows[0]["question"], "duplicate higher")
        self.assertEqual(rows[0]["category"], "스포츠")

    def test_limit(self):
        markets = [market(slug="m%d" % i, volume24hr=i) for i in range(10)]
        rows = f.build_rows(markets=markets, now=NOW, limit=3)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["slug"], "m9")


class DeltaTests(unittest.TestCase):
    def test_delta_in_percentage_points(self):
        rows = f.build_rows(markets=[market(outcomePrices='["0.62", "0.38"]')], now=NOW,
                            previous={"will-x": {"prob": 55.0, "label": "Yes"}})
        self.assertEqual(rows[0]["prevProb"], 55.0)
        self.assertAlmostEqual(rows[0]["delta"], 7.0)

    def test_delta_skipped_when_primary_label_changed(self):
        rows = f.build_rows(markets=[market(outcomePrices='["0.62", "0.38"]')], now=NOW,
                            previous={"will-x": {"prob": 40.0, "label": "No"}})
        self.assertIsNone(rows[0]["delta"])
        self.assertEqual(rows[0]["prevProb"], 40.0)

    def test_delta_none_without_previous_probability(self):
        rows = f.build_rows(markets=[market()], now=NOW, previous={})
        self.assertIsNone(rows[0]["delta"])
        self.assertIsNone(rows[0]["prevProb"])


class RunTests(unittest.TestCase):
    def test_failure_does_not_clobber_existing_snapshot(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "data.json"
            out.write_text('{"count": 1, "markets": [{"question": "keep me"}]}', encoding="utf-8")

            original = f.fetch_json

            def boom(*args, **kwargs):
                raise f.FetchError("network down")

            f.fetch_json = boom
            try:
                code = f.run(out, now=NOW)
            finally:
                f.fetch_json = original
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["markets"][0]["question"], "keep me")

    def test_run_records_previous_snapshot_and_delta(self):
        events = [{"title": "E", "tags": [{"label": "Crypto"}], "markets": [market(outcomePrices='["0.62", "0.38"]')]}]
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "data.json"
            out.write_text(json.dumps({"fetchedAt": "2026-12-10T00:00:00Z",
                                       "markets": [{"slug": "will-x", "prob": 50.0, "probLabel": "Yes"}]}))
            original = f.fetch_json
            f.fetch_json = lambda *a, **k: events
            try:
                code = f.run(out, now=NOW)
            finally:
                f.fetch_json = original
            self.assertEqual(code, 0)
            payload = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(payload["previousFetchedAt"], "2026-12-10T00:00:00Z")
            self.assertAlmostEqual(payload["markets"][0]["delta"], 12.0)

    def test_success_writes_payload(self):
        events = [{"title": "E", "tags": [{"label": "Crypto"}], "markets": [market()]}]
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "data.json"
            original = f.fetch_json
            f.fetch_json = lambda *a, **k: events
            try:
                code = f.run(out, now=NOW)
            finally:
                f.fetch_json = original
            self.assertEqual(code, 0)
            payload = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(payload["count"], 1)
            self.assertEqual(payload["source"], "gamma-api.polymarket.com")
            self.assertEqual(payload["markets"][0]["category"], "암호화폐")
            self.assertRegex(payload["fetchedAt"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


if __name__ == "__main__":
    unittest.main()
