"""델타 전략 테스트 — 거래량 델타, EMA12/26 교차, 1h·2ATR·반대크로스 청산 프리셋.

실제 분석 보고서(analysis/2026-12-03-코인가이드북-전수분석.md)의 재현값과 구현이 같은지도
저장된 1h BTC 데이터로 확인한다(파일이 없으면 그 테스트만 건너뛴다).

확인하는 것
1) bar_delta / delta_series — 매수 우세도와 창 합산 비율의 부호·경계
2) ema_cross_series — 거래량 확인과 무관한 '원' 교차(청산용)
3) ema_cross_delta_signals — 교차 + 델타 확인, 2ATR 손절, 확인 약하면 신호 없음
4) backtest_delta — 다음 봉 시가 진입, 손절 우선, 반대 크로스에서 다음 봉 시가 청산·반대 진입
5) 실데이터 재현 — 수수료만 넣으면 IS 1.20 / OOS 1.21 (분석과 같은 값)
"""

import json
import os
import unittest

from backend.strategy import (DeltaBacktestConfig, DeltaParams, backtest_delta, bar_delta,
                              delta_series, ema_cross_delta_signals, ema_cross_series)

TF = 3_600_000
START = (1_790_000_000_000 // TF) * TF
DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "data", "btc_60m_65000.json")


def candles_from(prices, spread=4.0, volume=20.0, start=START):
    """가격 목록 → 봉. 몸통이 봉 범위의 대부분인 봉(델타가 실리는 봉)을 만든다."""
    out = []
    prev = prices[0]
    for i, close in enumerate(prices):
        out.append({"t": start + i * TF, "o": prev, "h": max(prev, close) + spread / 2,
                    "l": min(prev, close) - spread / 2, "c": close, "v": volume})
        prev = close
    return out


def rally_prices(up_bars=40):
    """150봉 하락 뒤 상승 — EMA12/26 상향 교차가 한 번 난다(델타 확인도 통과)."""
    return [60_000 - i for i in range(150)] + [59_850 + 10 * i for i in range(up_bars)]


class DeltaSeriesTests(unittest.TestCase):
    def test_bar_delta_is_body_share_times_volume(self):
        bar = {"o": 100.0, "h": 110.0, "l": 90.0, "c": 105.0, "v": 50.0}
        # (105-100)/(110-90)=0.25 → 0.25×50 = 12.5
        self.assertAlmostEqual(bar_delta(bar), 12.5)
        self.assertEqual(bar_delta({"o": 100, "h": 100, "l": 100, "c": 100, "v": 10}), 0.0)
        self.assertLess(bar_delta({"o": 105, "h": 110, "l": 90, "c": 95, "v": 50}), 0)

    def test_delta_series_needs_full_window(self):
        bars = candles_from([100 + i for i in range(10)], spread=1.0, volume=10.0)
        series = delta_series(bars, vol_len=6)
        self.assertEqual(series[:5], [None] * 5)
        self.assertIsNotNone(series[5])
        # 모두 양봉이고 몸통이 범위의 절반 → 합산 비율은 +0.5
        self.assertGreater(series[-1], 0.4)

    def test_delta_series_without_volume_is_zero(self):
        bars = candles_from([100, 101, 102], spread=1.0, volume=0.0)
        self.assertEqual(delta_series(bars, vol_len=2)[-1], 0.0)


class SignalTests(unittest.TestCase):
    def setUp(self):
        self.candles = candles_from(rally_prices())
        self.signals = ema_cross_delta_signals(self.candles)

    def test_signal_shape_and_2atr_stop(self):
        self.assertTrue(self.signals, "상향 교차에서 신호가 서야 한다")
        sig = self.signals[0]
        self.assertEqual(sig["side"], "LONG")
        self.assertEqual(sig["kind"], "DELTA")
        self.assertAlmostEqual(sig["stop_atr"], 2.0)
        self.assertIsNone(sig["target"])                  # 목표 없이 반대 크로스로 청산
        self.assertAlmostEqual(sig["stop"], sig["entry"] - 2.0 * sig["atr"])
        self.assertIn("델타", sig["label"])
        self.assertGreater(sig["delta_ratio"], 0.15)

    def test_weak_volume_delta_is_filtered_out(self):
        # 같은 가격 경로지만 몸통이 거의 없는 봉(도지) — 델타 비율이 0.15를 못 넘는다
        doji = []
        for bar in self.candles:
            mid = (bar["o"] + bar["c"]) / 2
            doji.append({**bar, "o": mid - 0.5, "c": mid + 0.5})
        self.assertEqual(ema_cross_delta_signals(doji), [])

    def test_raw_cross_is_available_without_volume_filter(self):
        doji = [{**bar, "o": (bar["o"] + bar["c"]) / 2 - 0.5, "c": (bar["o"] + bar["c"]) / 2 + 0.5}
                for bar in self.candles]
        crosses = ema_cross_series(doji)
        self.assertIn("LONG", crosses)                    # 청산용 원 교차는 남아 있다
        self.assertEqual(ema_cross_delta_signals(doji), [])

    def test_short_side_mirror(self):
        prices = [40_000 + i for i in range(150)] + [40_150 - 10 * i for i in range(40)]
        sigs = ema_cross_delta_signals(candles_from(prices))
        self.assertTrue(sigs)
        self.assertEqual(sigs[0]["side"], "SHORT")
        self.assertAlmostEqual(sigs[0]["stop"], sigs[0]["entry"] + 2.0 * sigs[0]["atr"])

    def test_custom_stop_atr(self):
        sigs = ema_cross_delta_signals(self.candles, DeltaParams(stop_atr=3.0))
        self.assertAlmostEqual(sigs[0]["stop"], sigs[0]["entry"] - 3.0 * sigs[0]["atr"])

    def test_one_side_only(self):
        sigs = ema_cross_delta_signals(self.candles, DeltaParams(allow_sides=("SHORT",)))
        self.assertEqual([s for s in sigs if s["side"] == "LONG"], [])


class BacktestTests(unittest.TestCase):
    def test_exit_on_opposite_cross_and_reverse_entry(self):
        # 손절을 넓게 두어(100ATR) 반대 교차까지 버티게 한 뒤, 청산·반대 진입만 본다
        prices = (rally_prices(40) + [60_240 - 20 * i for i in range(40)]
                  + [59_460 + 20 * i for i in range(40)])
        res = backtest_delta(candles_from(prices), DeltaParams(stop_atr=100.0))
        trades = res["trades"]
        self.assertGreaterEqual(len(trades), 2)
        self.assertEqual(trades[0]["side"], "LONG")
        self.assertEqual(trades[0]["reason"], "CROSS")     # 첫 거래는 반대 크로스로 청산
        self.assertEqual(trades[1]["side"], "SHORT")       # 같은 시가에서 반대 진입
        self.assertEqual(trades[1]["entry_time"], trades[0]["exit_time"])
        # 신호 다음 봉 시가 청산 (미래 봉을 당겨 쓰지 않는다)
        self.assertGreater(trades[0]["exit_time"], trades[0]["entry_time"])

    def test_gap_through_stop_exits_beyond_one_r(self):
        sig = ema_cross_delta_signals(candles_from(rally_prices()))[0]
        base = candles_from(rally_prices())[:sig["index"] + 1]
        last_close = base[-1]["c"]
        b1 = {"t": base[-1]["t"] + TF, "o": last_close, "h": last_close + 3,
              "l": last_close + 0.5, "c": last_close + 2, "v": 20.0}
        stop = last_close - 2 * sig["atr"]
        b2 = {"t": b1["t"] + TF, "o": stop - 50, "h": stop - 40,
              "l": stop - 100, "c": stop - 60, "v": 20.0}
        trade = backtest_delta(base + [b1, b2])["trades"][0]
        self.assertLessEqual(trade["exit"], stop)          # 갭 시가에 체결(손절가보다 불리)
        self.assertLess(trade["r"], -1.0)                 # 1R보다 큰 손실을 감추지 않는다

    def test_time_exit_when_configured(self):
        candles = candles_from(rally_prices(up_bars=25))
        res = backtest_delta(candles, cfg=DeltaBacktestConfig(max_bars=3))
        self.assertTrue(res["trades"])
        self.assertEqual(res["trades"][0]["reason"], "TIME")

    def test_costs_reduce_r(self):
        candles = candles_from(rally_prices(up_bars=40) + [62_000 - 20 * i for i in range(40)])
        free = backtest_delta(candles, cfg=DeltaBacktestConfig(fee_bps=0.0, slippage_bps=0.0))
        paid = backtest_delta(candles)
        self.assertLess(paid["stats"]["total_r"], free["stats"]["total_r"])


@unittest.skipUnless(os.path.isfile(DATA), "data/btc_60m_65000.json 없음(로컬 실험 데이터)")
class RealDataReproductionTests(unittest.TestCase):
    """분석 스크립트와 같은 값이 나오는지 — 구현이 프리셋에서 벗어나면 여기서 잡힌다."""

    @classmethod
    def setUpClass(cls):
        with open(DATA, encoding="utf-8") as fh:
            cls.candles = json.load(fh)
        cls.candles.sort(key=lambda c: c["t"])
        split_ms = 1_704_067_200_000                  # 2024-01-01 UTC
        cut = max(i for i, c in enumerate(cls.candles) if c["t"] < split_ms)
        cls.is_candles = cls.candles[:cut + 1]
        cls.os_candles = cls.candles[cut + 1:]

    def test_fee_only_matches_report(self):
        # 분석 보고서: 2ATR 손절 IS 1.20 / OOS 1.21 (수수료 왕복 0.10%, 슬리피지 미반영)
        cfg = DeltaBacktestConfig(slippage_bps=0.0)
        full = backtest_delta(self.candles, cfg=cfg)["stats"]
        is_ = backtest_delta(self.is_candles, cfg=cfg)["stats"]
        os_ = backtest_delta(self.os_candles, cfg=cfg)["stats"]
        self.assertGreater(full["trades"], 1400)
        for pf in (full["profit_factor"], is_["profit_factor"], os_["profit_factor"]):
            self.assertAlmostEqual(pf, 1.2, delta=0.06)

    def test_default_costs_stay_above_one(self):
        # 슬리피지 2bp까지 넣으면 엣지가 얇아진다 — 그래도 1을 넘는지(데모 검증의 기준선)
        full = backtest_delta(self.candles)["stats"]
        os_ = backtest_delta(self.os_candles)["stats"]
        self.assertGreater(full["profit_factor"], 1.0)
        self.assertGreater(os_["profit_factor"], 1.0)
        self.assertGreater(full["trades"], 1400)


if __name__ == "__main__":
    unittest.main()
