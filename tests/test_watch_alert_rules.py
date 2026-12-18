import sys
import time
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import watch_alerts as alerts  # noqa: E402


class WatchAlertRulesTest(unittest.TestCase):
    def setUp(self):
        now = int(time.time())
        self.row = {
            "range": "320-339",
            "parsed": (320, 339),
            "price": 5.0,
            "last_price": 5.0,
            "spread": 2.0,
            "model_probability": 0.2,
            "vr": 0.04,
            "token_id": "candidate-token",
        }
        self.center = {
            **self.row,
            "range": "300-319",
            "parsed": (300, 319),
            "price": 40.0,
            "model_probability": 35.0,
            "vr": 0.875,
            "token_id": "center-token",
        }
        self.market = {
            "title": "test market",
            "hours_remaining": 0.4,
            "event_url": "https://example.com",
        }
        self.history = [
            {"ts": now - 14 * 60, "price": 5.0},
            {"ts": now - 6 * 60, "price": 5.5},
            {"ts": now, "price": 12.0},
        ]
        self.meta = {
            "overall_daily": 43,
            "recent_daily": 48,
            "scenario_mu": 329,
        }
        self.stats = {"total": 319}

    def test_count_one_tweet_below_interval_creates_boundary_alert(self):
        boundary = alerts.boundary_state(self.row, self.stats["total"])
        self.assertEqual(boundary["state"], "approaching")
        self.assertEqual(boundary["tweets_away"], 1)
        self.assertTrue(
            alerts.should_alert_boundary(
                self.market, self.row, self.stats["total"], 298, boundary
            )
        )
        self.assertFalse(
            alerts.should_alert_boundary(
                {**self.market, "hours_remaining": 73},
                self.row,
                self.stats["total"],
                298,
                boundary,
            )
        )

    def test_live_tweet_count_counts_as_support_inside_range(self):
        progress, required, inside = alerts.row_progress(
            self.row, 321, self.market["hours_remaining"]
        )
        self.assertTrue(inside)
        self.assertEqual(required, 0)
        self.assertIn("已经落在该区间内", progress)

    def test_high_odds_radar_ranks_live_low_price_candidate(self):
        candidate = {
            **self.row,
        }
        ranked = alerts.build_opportunity_candidates(
            [self.center, candidate],
            self.stats,
            self.meta,
            24,
            298,
        )
        self.assertEqual(ranked[0]["range"], "320-339")
        self.assertEqual(ranked[0]["boundary"]["state"], "approaching")

    def test_current_count_can_still_reach_next_interval(self):
        current = {
            **self.center,
            "range": "120-139",
            "parsed": (120, 139),
            "price": 45.0,
            "model_probability": 55.0,
            "vr": 1.22,
        }
        target = {
            **self.row,
            "range": "140-159",
            "parsed": (140, 159),
            "price": 8.0,
            "model_probability": 12.0,
            "vr": 1.5,
        }
        meta = {
            "overall_daily": 43,
            "recent_daily": 48,
            "scenario_mu": 155,
        }
        reachability = alerts.reachability_state(
            target,
            [current, target],
            130,
            meta,
            10,
            135,
        )
        self.assertIsNotNone(reachability)
        self.assertTrue(reachability["reachable"])
        self.assertTrue(reachability["recent_reaches"])
        self.assertTrue(alerts.should_alert_reachability(target, reachability))
        ranked = alerts.build_opportunity_candidates(
            [current, target],
            {"total": 130},
            meta,
            10,
            135,
        )
        self.assertEqual(ranked[0]["range"], "140-159")
        self.assertTrue(ranked[0]["reachability"]["reachable"])
        captured = []
        original_send = alerts.send_tg
        alerts.send_tg = lambda message: captured.append(message) or True
        try:
            alerts.send_reachability_alert(
                {**self.market, "hours_remaining": 10},
                target,
                reachability,
                [current, target],
                current,
                135,
                {"total": 130},
                meta,
            )
        finally:
            alerts.send_tg = original_send
        self.assertIn("剩余时间可达提醒", captured[0])
        self.assertIn("还差 10 条", captured[0])
        self.assertIn("近24h节奏推演到 ~150 条", captured[0])
        self.assertIn("买价 8.0¢", captured[0])

    def test_messages_include_count_boundary_center_and_morphology(self):
        candidate = alerts.build_opportunity_candidates(
            [self.center, {**self.row}],
            self.stats,
            self.meta,
            24,
            298,
        )[0]
        boundary = alerts.boundary_state(candidate, self.stats["total"])
        pattern = alerts.predict_morphology(
            [0.04] * 20 + [0.05, 0.06, 0.08, 0.25, 0.65],
            [0.55] * 25,
        )
        captured = []
        original_send = alerts.send_tg
        alerts.send_tg = lambda message: captured.append(message) or True
        try:
            alerts.send_boundary_alert(
                self.market,
                self.row,
                boundary,
                [self.center, candidate],
                self.center,
                298,
                self.stats,
                self.meta,
                pattern,
            )
            alerts.send_opportunity_radar(
                self.market,
                [candidate],
                self.center,
                298,
                self.stats,
                self.meta,
                [self.center, candidate],
                pattern,
            )
        finally:
            alerts.send_tg = original_send
        self.assertIn("当前累计：319 条", captured[0])
        self.assertIn("当前计数所在区间：`300-319`", captured[0])
        self.assertIn("只差 1 条", captured[0])
        self.assertIn("300-319", captured[0])
        self.assertIn("形态参考", captured[0])
        self.assertIn("当前累计：319 条", captured[1])
        self.assertIn("D · 末期追赶型", captured[1])

    def test_morphology_uses_recorded_hourly_state(self):
        base = int(time.time()) - 6 * 3600
        primary_history = [
            {"ts": base + hour * 3600, "price": price}
            for hour, price in enumerate([4, 4, 5, 6, 12, 25])
        ]
        comparison_history = [
            {"ts": base + hour * 3600, "price": 55}
            for hour in range(6)
        ]
        state = {
            "ranges": {
                "320-339": {"history": primary_history},
                "300-319": {"history": comparison_history},
            }
        }
        result = alerts.morphology_for_pair(
            self.row,
            self.center,
            {},
            state,
        )
        self.assertIsNotNone(result)
        self.assertEqual(result["window_hours"], 6)
        self.assertIn(result["code"], {"D", "E"})


if __name__ == "__main__":
    unittest.main()
