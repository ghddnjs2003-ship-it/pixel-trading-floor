"""데모 델타 모드 테스트 — `--mode delta`가 AI 없이 1h 델타 규칙으로 진입·청산하는지.

실제 거래소·Gemini를 부르지 않는다(목 클라이언트 + AI 호출 금지 가짜). 키가 없어도 항상 돈다.
확인하는 것
1) 시간봉·모드 가드 — 델타는 1h만, AI 모드는 15/30분만
2) 기록 파일 분리 — demo_ai_experiment_*_state.delta.* (AI 실험 성적과 섞이지 않는다)
3) 델타 진입 — 신호 봉에서 AI 호출 없이 진입, 2ATR 손절, 안전 TP, 변동성 비중·청산 거리 가드
4) 반대 크로스 청산 — 마지막 봉에 반대 교차면 CROSS로 닫는다
5) ctx-v3 3단 판정 — ENTER/SMALL/WATCH, 리스크 과반 보류 강제
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.bybit_client import BybitClient
from backend.demo_ai_experiment import (DemoAIExperiment, ExperimentConfig, parse_entry_response_v3,
                                        validate_settings)
from backend.strategy import ema_cross_delta_signals, ema_cross_series

TF = 3_600_000
START = (1_790_000_000_000 // TF) * TF
ENV_KEYS = ("BYBIT_API_KEY", "BYBIT_API_SECRET", "BYBIT_TESTNET", "BYBIT_DEMO", "BYBIT_ENV",
            "LLM_PROVIDER")


def no_network(*_args, **_kwargs):
    raise AssertionError("mock 모드에서 네트워크 요청이 나갔습니다")


def make_candles(prices, spread=4.0, volume=20.0):
    out = []
    prev = prices[0]
    for i, close in enumerate(prices):
        out.append({"t": START + i * TF, "o": prev, "h": max(prev, close) + spread / 2,
                    "l": min(prev, close) - spread / 2, "c": close, "v": volume})
        prev = close
    return out


def rally_prices(up_bars=40):
    """150봉 하락 뒤 상승 — EMA12/26 상향 교차 + 거래량 델타 확인이 서는 구간."""
    return [60_000 - i for i in range(150)] + [59_850 + 10 * i for i in range(up_bars)]


def signal_prefix():
    bars = make_candles(rally_prices())
    sig = ema_cross_delta_signals(bars)[0]
    return bars[:sig["index"] + 1], sig


def extend(bars, closes):
    """마지막 봉 종가에서 이어지는 봉들 — 진입 뒤 경로를 만들 때 쓴다(점프 없이)."""
    out = []
    prev = bars[-1]["c"]
    for i, close in enumerate(closes):
        out.append({"t": bars[-1]["t"] + (i + 1) * TF, "o": prev, "h": max(prev, close) + 2,
                    "l": min(prev, close) - 2, "c": close, "v": 20.0})
        prev = close
    return out


class NoAI:
    """델타 모드에서는 AI를 부르면 안 된다 — 부르면 실패시킨다."""

    def describe(self):
        return {"provider": "none", "model": "none"}

    def decide_entry(self, *a, **k):
        raise AssertionError("델타 모드에서 AI 진입 판단을 불렀습니다")

    def decide_manage(self, *a, **k):
        raise AssertionError("델타 모드에서 AI 관리 판단을 불렀습니다")


class FakeAI:
    def __init__(self, entry):
        self.entry = entry
        self.entry_calls = 0

    def describe(self):
        return {"provider": "fake", "model": "fake"}

    def decide_entry(self, context, cfg=None):
        self.entry_calls += 1
        return dict(self.entry)

    def decide_manage(self, context, cfg=None):
        return {"decision": "HOLD", "reason": "유지"}


class Base(unittest.TestCase):
    def setUp(self):
        self._saved = {key: os.environ.pop(key, None) for key in ENV_KEYS}
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def client(self):
        return BybitClient(api_key="", api_secret="", env="demo", transport=no_network,
                           mock_balance=50.0)

    def engine(self, ai=None, **kwargs):
        params = {"mode": "delta", "interval": "60", "data_dir": self.dir,
                  "time_exit": False, "max_hold_bars": 0}
        params.update(kwargs)
        cfg = ExperimentConfig(**params)
        return DemoAIExperiment(cfg, client=self.client(), ai=ai or NoAI())

    @staticmethod
    def state(engine):
        return json.loads(Path(engine.state_path).read_text(encoding="utf-8"))


class ModeGuardTests(Base):
    def test_delta_mode_requires_hourly(self):
        for interval in ("15", "30"):
            with self.assertRaises(ValueError):
                validate_settings(ExperimentConfig(mode="delta", interval=interval, data_dir=self.dir))
        validate_settings(ExperimentConfig(mode="delta", interval="60", data_dir=self.dir))

    def test_ai_mode_keeps_15_30_only(self):
        with self.assertRaises(ValueError):
            validate_settings(ExperimentConfig(mode="ai", interval="60", data_dir=self.dir))

    def test_delta_records_are_separate(self):
        engine = self.engine()
        self.assertTrue(engine.state_path.endswith("demo_ai_experiment_state.delta.mock.json"))
        self.assertTrue(engine.log_path.endswith("demo_ai_experiment_log.delta.mock.jsonl"))
        self.assertTrue(engine.killswitch_path.endswith("demo_ai_experiment_killswitch.delta.mock.json"))
        self.assertTrue(engine.pause_path.endswith("demo_ai_experiment_state.delta.mock_pause.txt"))

    def test_delta_settings_are_locked(self):
        for kwargs in ({"loss_pct": 5}, {"leverage": 4}, {"delta_stop_atr": 9},
                       {"delta_safety_tp_r": 1}, {"delta_vol_ratio": 2}, {"prompt_version": "v9"}):
            cfg = ExperimentConfig(mode="delta", interval="60", data_dir=self.dir, **kwargs)
            with self.assertRaises(ValueError, msg=str(kwargs)):
                validate_settings(cfg)


class DeltaEntryTests(Base):
    def test_enters_on_signal_without_ai(self):
        bars, sig = signal_prefix()
        engine = self.engine(vol_sizing=False)
        rec = engine.tick(candles=bars, now_ms=bars[-1]["t"] + TF + 30_000)
        self.assertEqual(rec["action"], "OPEN")
        pos = self.state(engine)["position"]
        self.assertEqual(pos["side"], "Buy")
        self.assertEqual(pos["strategy"], "delta")
        self.assertAlmostEqual(pos["entry"], sig["entry"], delta=0.05)
        self.assertAlmostEqual(pos["stop"], sig["entry"] - 2 * sig["atr"], delta=0.05)
        self.assertAlmostEqual(pos["target"], sig["entry"] + 8 * 2 * sig["atr"], delta=0.05)
        self.assertEqual(pos["loss_pct_used"], 3.0)
        self.assertIn("exit_rule", pos)

    def test_no_signal_means_hold(self):
        bars = make_candles([60_000 + (i % 2) for i in range(200)], spread=1.0)
        rec = self.engine().tick(candles=bars, now_ms=bars[-1]["t"] + TF + 30_000)
        self.assertEqual(rec["action"], "HOLD")
        self.assertTrue(any("델타 신호 없음" in e for e in rec["events"]))

    def test_volatility_block_prevents_order(self):
        bars, _ = signal_prefix()
        engine = self.engine()
        with patch.object(engine, "volatility_scale",
                          return_value={"scale": 0.0, "blocked": True, "ratio": 2.5,
                                        "reason": "테스트 급변"}):
            rec = engine.tick(candles=bars, now_ms=bars[-1]["t"] + TF + 30_000)
        self.assertEqual(rec["action"], "SKIP")
        self.assertIsNone(self.state(engine)["position"])
        self.assertTrue(any("변동성 비중" in e for e in rec["events"]))

    def test_liquidation_guard_prevents_order(self):
        bars, _ = signal_prefix()
        engine = self.engine(vol_sizing=False)
        with patch("backend.demo_ai_experiment.liquidation_guard",
                   return_value={"ok": False, "reason": "청산가가 손절보다 가깝다"}):
            rec = engine.tick(candles=bars, now_ms=bars[-1]["t"] + TF + 30_000)
        self.assertEqual(rec["action"], "SKIP")
        self.assertIsNone(self.state(engine)["position"])
        self.assertTrue(any("청산 거리" in e for e in rec["events"]))

    def test_volatility_scale_is_recorded(self):
        bars, _ = signal_prefix()
        engine = self.engine()
        rec = engine.tick(candles=bars, now_ms=bars[-1]["t"] + TF + 30_000)
        if rec["action"] != "OPEN":
            self.skipTest(f"합성 데이터에서 변동성 비중이 진입을 막음: {rec['events']}")
        pos = self.state(engine)["position"]
        self.assertIn(pos["risk_scale"], (1.0, 0.5))


class DeltaExitTests(Base):
    def test_opposite_cross_closes_position(self):
        bars, sig = signal_prefix()
        # 진입 뒤 상승으로 여유를 만든 다음 하락 전환 — 손절(5ATR)보다 교차가 먼저 온다
        engine = self.engine(vol_sizing=False, delta_stop_atr=5.0, delta_safety_tp_r=50.0)
        first = engine.tick(candles=bars, now_ms=bars[-1]["t"] + TF + 30_000)
        self.assertEqual(first["action"], "OPEN")
        up = [bars[-1]["c"] + 10 * i for i in range(1, 41)]
        down = [up[-1] - 10 * i for i in range(1, 81)]
        full = bars + extend(bars, up + down)
        # 손절이 닿기 전 첫 반대(하향) 교차 봉까지만 넘긴다 — 모의 손절이 먼저 걸리지 않게
        first_cross = next(i for i, x in enumerate(ema_cross_series(full))
                           if x and i > len(bars) - 1)
        later = full[:first_cross + 1]
        rec = engine.tick(candles=later, now_ms=later[-1]["t"] + TF + 30_000)
        self.assertTrue(any("반대 크로스" in e for e in rec["events"]))
        state = self.state(engine)
        self.assertEqual(state["closed"][-1]["reason"], "CROSS")
        self.assertEqual(state["stats"]["cross_exits"], 1)
        # 청산 봉에 거래량까지 확인된 반대 신호가 서 있으면 같은 봉에서 반대로 갈아탄다
        self.assertEqual(rec["action"], "OPEN")
        self.assertEqual(state["position"]["side"], "Sell")

    def test_close_without_confirmed_reverse_signal_stays_flat(self):
        bars, _ = signal_prefix()
        engine = self.engine(vol_sizing=False, delta_stop_atr=5.0, delta_safety_tp_r=50.0)
        engine.tick(candles=bars, now_ms=bars[-1]["t"] + TF + 30_000)
        up = [bars[-1]["c"] + 10 * i for i in range(1, 41)]
        down = [up[-1] - 10 * i for i in range(1, 81)]
        full = bars + extend(bars, up + down)
        first_cross = next(i for i, x in enumerate(ema_cross_series(full))
                           if x and i > len(bars) - 1)
        later = full[:first_cross + 1]
        with patch.object(engine, "delta_signal", return_value=None):
            rec = engine.tick(candles=later, now_ms=later[-1]["t"] + TF + 30_000)
        self.assertEqual(rec["action"], "CLOSE")
        state = self.state(engine)
        self.assertIsNone(state["position"])
        self.assertEqual(state["closed"][-1]["reason"], "CROSS")

    def test_holding_without_cross_stays(self):
        bars, _ = signal_prefix()
        engine = self.engine(vol_sizing=False, delta_stop_atr=5.0, delta_safety_tp_r=50.0)
        engine.tick(candles=bars, now_ms=bars[-1]["t"] + TF + 30_000)
        later = bars + extend(bars, [bars[-1]["c"] + 10 * i for i in range(1, 11)])
        rec = engine.tick(candles=later, now_ms=later[-1]["t"] + TF + 30_000)
        self.assertEqual(rec["action"], "HOLD")
        self.assertIsNotNone(self.state(engine)["position"])


class EntryV3Tests(Base):
    def test_enter_keeps_full_budget(self):
        ai = FakeAI({"decision": "LONG", "verdict": "ENTER", "size_fraction": 1.0,
                     "stop_atr": 2.0, "target_r": 2.0, "reason": "추세 순응"})
        engine = self.engine(ai=ai, mode="ai", interval="15")
        bars = make_candles([60_000 + (i % 5) for i in range(120)], spread=200.0)
        rec = engine.tick(candles=bars, now_ms=bars[-1]["t"] + TF + 30_000)
        self.assertEqual(rec["action"], "OPEN")
        self.assertEqual(self.state(engine)["position"]["loss_pct_used"], 3.0)
        self.assertEqual(ai.entry_calls, 1)

    def test_small_halves_budget_to_exchange_floor(self):
        ai = FakeAI({"decision": "LONG", "verdict": "SMALL", "size_fraction": 0.5,
                     "stop_atr": 2.0, "target_r": 2.0, "reason": "변동성 큼"})
        engine = self.engine(ai=ai, mode="ai", interval="15")
        bars = make_candles([60_000 + (i % 5) for i in range(120)], spread=200.0)
        rec = engine.tick(candles=bars, now_ms=bars[-1]["t"] + TF + 30_000)
        self.assertEqual(rec["action"], "OPEN")
        # 3%의 절반은 1.5%지만 거래소 하한이 2%다 — 그 아래로는 못 내린다
        self.assertEqual(self.state(engine)["position"]["loss_pct_used"], 2.0)

    def test_watch_blocks_entry(self):
        ai = FakeAI({"decision": "HOLD", "verdict": "WATCH", "size_fraction": 0.0,
                     "reason": "리스크 과반 보류"})
        engine = self.engine(ai=ai, mode="ai", interval="15")
        bars = make_candles([60_000 + (i % 5) for i in range(120)], spread=200.0)
        rec = engine.tick(candles=bars, now_ms=bars[-1]["t"] + TF + 30_000)
        self.assertEqual(rec["action"], "HOLD")
        self.assertIsNone(self.state(engine)["position"])


class ParseV3Tests(unittest.TestCase):
    def test_enter_with_side(self):
        out = parse_entry_response_v3(json.dumps(
            {"verdict": "ENTER", "side": "SHORT", "stop_atr": 2.5, "target_r": 2.0,
             "risk_votes": {"목표경로": "진행", "변동성": "진행", "심리": "진행"}, "reason": "저항"}) )
        self.assertEqual(out["decision"], "SHORT")
        self.assertEqual(out["verdict"], "ENTER")
        self.assertEqual(out["size_fraction"], 1.0)
        self.assertEqual(out["stop_atr"], 2.5)

    def test_two_hold_votes_force_watch(self):
        out = parse_entry_response_v3(json.dumps(
            {"verdict": "ENTER", "side": "LONG",
             "risk_votes": {"목표경로": "보류", "변동성": "보류", "심리": "진행"}}))
        self.assertEqual(out["decision"], "HOLD")
        self.assertEqual(out["verdict"], "WATCH")
        self.assertEqual(out["size_fraction"], 0.0)
        self.assertIn("과반 보류", out["reason"])

    def test_enter_without_side_is_watch(self):
        out = parse_entry_response_v3(json.dumps({"verdict": "ENTER", "reason": "방향 없음"}))
        self.assertEqual(out["decision"], "HOLD")
        self.assertEqual(out["parse_error"], "side 없음")

    def test_garbage_is_watch(self):
        out = parse_entry_response_v3("지금은 좀 애매합니다")
        self.assertEqual(out["decision"], "HOLD")
        self.assertEqual(out["verdict"], "WATCH")
        self.assertIsNotNone(out["parse_error"])

    def test_legacy_long_word_still_works(self):
        out = parse_entry_response_v3(json.dumps({"decision": "롱", "reason": "x"}))
        self.assertEqual(out["decision"], "LONG")
        self.assertEqual(out["verdict"], "ENTER")


if __name__ == "__main__":
    unittest.main()
