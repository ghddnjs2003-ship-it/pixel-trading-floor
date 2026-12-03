"""진입 전 리스크 계산 테스트 — 변동성 비중(size_scale)과 청산까지 거리(liquidation_guard).

코인 가이드북 ⑦㉔과 쇼츠 '청산까지 거리' 원칙을 코드로 옮긴 부분이다.
숫자 문턱(평소의 1.5배 → 절반, 2배 → 진입 금지 / 손절의 1.5배 안쪽 청산가 → 거부)을 고정한다.
"""

import os
import unittest

from backend.risk import (atr_pct_list, liquidation_guard, liquidation_price, median_atr_pct,
                          size_scale)


class SizeScaleTests(unittest.TestCase):
    def test_normal_volatility_keeps_full_size(self):
        out = size_scale(0.9, 1.0)
        self.assertEqual(out["scale"], 1.0)
        self.assertFalse(out["blocked"])

    def test_one_and_a_half_times_halves_risk(self):
        out = size_scale(1.5, 1.0)
        self.assertEqual(out["scale"], 0.5)
        self.assertFalse(out["blocked"])
        self.assertIn("절반", out["reason"])

    def test_two_times_blocks_entry(self):
        out = size_scale(2.0, 1.0)
        self.assertEqual(out["scale"], 0.0)
        self.assertTrue(out["blocked"])

    def test_missing_reference_does_not_invent_a_scale(self):
        out = size_scale(1.2, None)
        self.assertEqual(out["scale"], 1.0)
        self.assertFalse(out["blocked"])
        self.assertIsNone(out["ratio"])

    def test_median_ignores_outlier_and_needs_samples(self):
        self.assertIsNone(median_atr_pct([None, 0.5], span=20))
        self.assertAlmostEqual(median_atr_pct([0.4, 0.5, 0.6, 9.9], span=20), 0.55)

    def test_atr_pct_list_handles_missing_values(self):
        self.assertEqual(atr_pct_list([None, 10.0], [100.0, 200.0]), [None, 5.0])


class LiquidationTests(unittest.TestCase):
    def tearDown(self):
        for key in ("RISK_MIN_LIQ_GAP_MULT", "RISK_MIN_LIQ_GAP_PCT", "RISK_MMR"):
            os.environ.pop(key, None)

    def test_liquidation_price_direction(self):
        long_liq = liquidation_price(60_000, "LONG", 3)
        short_liq = liquidation_price(60_000, "SHORT", 3)
        self.assertLess(long_liq, 60_000)
        self.assertGreater(short_liq, 60_000)
        self.assertAlmostEqual(long_liq, 60_000 * (1 - 1 / 3 + 0.005), places=2)
        self.assertIsNone(liquidation_price(60_000, "SIDEWAYS", 3))

    def test_normal_stop_is_far_inside_liquidation(self):
        out = liquidation_guard(60_000, "LONG", 58_800, leverage=3, atr=600)
        self.assertTrue(out["ok"])
        self.assertLess(out["liq_price"], 58_800)
        self.assertGreater(out["gap_atr"], 1)

    def test_high_leverage_near_stop_is_rejected(self):
        # 20배·손절 2% → 청산 거리 약 4.5%: 손절의 1.5배(3%)보다는 멀지만 50배에서는 가깝다
        tight = liquidation_guard(60_000, "LONG", 58_800, leverage=50)
        self.assertFalse(tight["ok"])
        self.assertIn("청산", tight["reason"])

    def test_env_overrides_limits(self):
        os.environ["RISK_MIN_LIQ_GAP_MULT"] = "100"
        out = liquidation_guard(60_000, "LONG", 58_800, leverage=3)
        self.assertFalse(out["ok"])
        self.assertEqual(out["min_gap_mult"], 100.0)

    def test_absolute_minimum_gap_applies(self):
        # 손절 0.5%, 3배 → 청산은 33%라 통과해야 한다. 최소 간격을 40%로 올리면 거부.
        self.assertTrue(liquidation_guard(60_000, "LONG", 59_700, leverage=3)["ok"])
        os.environ["RISK_MIN_LIQ_GAP_PCT"] = "40"
        self.assertFalse(liquidation_guard(60_000, "LONG", 59_700, leverage=3)["ok"])

    def test_stop_on_wrong_side_is_rejected(self):
        out = liquidation_guard(60_000, "LONG", 60_100, leverage=3)
        self.assertFalse(out["ok"])
        self.assertIn("반대편", out["reason"])

    def test_short_mirror(self):
        out = liquidation_guard(60_000, "SHORT", 61_200, leverage=3, atr=600)
        self.assertTrue(out["ok"])
        self.assertGreater(out["liq_price"], 61_200)


if __name__ == "__main__":
    unittest.main()
