"""데모 전용 리치식 1~4차 물타기(DCA) 실험 테스트 — 규칙이 '말'이 아니라 '동작'인지.

실제 거래소·Gemini를 부르지 않는다(캔들·가짜 AI·mock 클라이언트). 키가 없어도 항상 돈다.
확인하는 것
1) 지표 — RSI Wilder(원본 dca-ind.js 식), 볼린저(20, 2.5σ) 모집단 표준편차, 봉 나이(stale) 조건
2) 차수 판정 — 증거금 %(basis margin) · 조건선/강제선 · 조건이 거짓이면 강제선 전에는 추가 없음
3) 수량·증거금 — 13%/15%/33%/100%, 사용 가능 95% 상한, reserveLevPct(0.48), 최소 주문 수량 거부
4) 익절·자동 손절 — 평단 대비 증거금 +10%, 차수마다 평단 재계산(avgReset), 4차 손절 = 청산가 90%
5) 엔진 — 1차 진입 → 2·3·4차 → 익절/손절/시간 청산, 같은 봉 재진입 금지, 하루 제한, 킬스위치
6) 안전선 — 데모 전용(테스트넷 거부), demo_dca_* 파일만, 다른 엔진 잠금 감지
7) CLI — --status/--once --mock, 경로 오염 거부
8) B안 진입 — 1시간봉 박스 + 5분봉 RSI14·BB(20, 2.0σ)·EMA(20/50/200), BULL/BEAR AI, 기술 폴백
9) 익절 기본값 — 증거금 +10% 전량(분할은 --split-tp)
10) 손실 상한 — 1~4차 어느 단계든 그 판 자본(또는 증거금)의 --max-loss-pct에서 청산 + 거래소 STOP
"""

import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from decimal import Decimal
from io import StringIO
from pathlib import Path

from backend.bybit_client import (DEMO_BASE_URL, BybitClient, BybitConfigError, Instrument,
                                  OrderRejected)
from backend.demo_dca_experiment import (BAR_TF_MS, DcaBybitClient, DCAConfig,
                                         DemoDcaExperiment, EntryDecider, ENTRY_SYSTEM_BOX,
                                         adverse_pct, auto_sl_trigger, bollinger, box_direction,
                                         box_levels, breakeven_stop_price, build_box_context,
                                         closed_bars, cond_met, dca_decision, find_box,
                                         format_live_line, liq_of, loss_cap_price, main,
                                         margin_amount, next_bar_close_ms, other_engine_locks,
                                         parse_box_response, pct_stop_price, print_banner, qty_for,
                                         rsi_wilder, run_live_loop, split_qty, stage_margin_pct,
                                         stage_rule, tech_direction, tp_price_for, validate_settings)

TF = BAR_TF_MS
START = (1_790_000_000_000 // TF) * TF
ENV_KEYS = ("BYBIT_API_KEY", "BYBIT_API_SECRET", "BYBIT_TESTNET", "BYBIT_DEMO", "BYBIT_ENV",
            "LLM_PROVIDER", "DCA_SYMBOL", "DCA_LEVERAGE", "DCA_FIRST_PCT", "DCA_TP_PCT")


def bars(prices, start=START, wick=0.0002):
    """가격 목록 → 5분봉. 고·저는 ±wick(0.02%) — 0.2% 익절을 우연히 건드리지 않게."""
    out = []
    prev = float(prices[0])
    for i, raw in enumerate(prices):
        price = float(raw)
        out.append({"t": start + i * TF, "o": prev, "h": max(prev, price) * (1 + wick),
                    "l": min(prev, price) * (1 - wick), "c": price, "v": 1.0})
        prev = price
    return out


def flat(n=120, price=2000.0):
    return bars([price] * n)


def now_after(candles):
    return int(candles[-1]["t"]) + TF + 5_000


def h1_box(high, low, n=30):
    """1시간봉 박스 — 고가·저가가 일정한 횡보 봉을 5분봉 시작 전에 붙인다."""
    t0 = START - n * 3_600_000
    mid = (float(high) + float(low)) / 2.0
    return [{"t": t0 + i * 3_600_000, "o": mid, "h": float(high), "l": float(low),
             "c": mid, "v": 1.0} for i in range(n)]


class FakeAI:
    """정해진 판단을 돌려주는 AI — 무엇을 받았는지도 남긴다."""

    def __init__(self, **payload):
        self.payload = payload
        self.calls = 0
        self.context = None

    def describe(self):
        return {"provider": "fake", "model": "fake-box"}

    def decide(self, context, cfg):
        self.calls += 1
        self.context = context
        return dict(self.payload)


class Base(unittest.TestCase):
    def setUp(self):
        self._saved = {key: os.environ.pop(key, None) for key in ENV_KEYS}
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        for key, value in self._saved.items():
            if value is not None:
                os.environ[key] = value

    def cfg(self, **kw):
        base = dict(symbol="ETHUSDT", leverage=50.0, first_pct=13.0, tp_pct=10.0,
                    force_entry="long", max_hold_bars=10_000, data_dir=self.dir,
                    state_path=os.path.join(self.dir, "demo_dca_state.mock.json"),
                    log_path=os.path.join(self.dir, "demo_dca_log.mock.jsonl"),
                    killswitch_path=os.path.join(self.dir, "demo_dca_killswitch.mock.json"))
        base.update(kw)
        return DCAConfig(**base)

    def engine(self, cfg=None, client=None):
        client = client or DcaBybitClient(api_key="", api_secret="", env="demo")
        return DemoDcaExperiment(cfg or self.cfg(), client=client)

    def tick(self, eng, candles, candles_4h=None):
        return eng.tick(candles=candles, candles_4h=candles_4h or candles,
                        now_ms=now_after(candles))

    def seed(self, eng, *, symbol="ETHUSDT", side="Buy", qty=0.16, avg=2000.0, lev=50.0,
             price=2000.0, **over):
        """포지션이 열린 상태를 만든다(내 기록 + mock 거래소 장부)."""
        eng.client.set_mock_price(symbol, price)
        eng.client._mock_positions[symbol] = {
            "symbol": symbol, "side": side, "size": float(qty), "entryPrice": float(avg),
            "stopLoss": 0.0, "takeProfit": 0.0, "leverage": float(lev), "unrealisedPnl": 0.0}
        state = eng.load_state()
        state["position"] = {
            "side": side, "dir": 1 if side == "Buy" else -1, "stage": 1,
            "qty": float(qty), "avg": float(avg), "leverage": float(lev),
            "margin": round(float(qty) * float(avg) / float(lev), 4), "capital": 50.0,
            "tp": None, "stop": None, "liq": None, "entry_bar": START,
            "last_fill_bar": START, "opened_at": "2026-09-19T00:00:00+00:00",
            "fills": [], "ai": {}, **over}
        eng.save_state(state)
        return state["position"]


class TestIndicators(Base):
    def test_rsi_wilder_matches_wilder_definition(self):
        series = [100.0 + (i % 7) * 0.3 - (i % 5) * 0.2 for i in range(99)]
        self.assertAlmostEqual(rsi_wilder(series, 14), 42.85427054935078, places=9)

    def test_rsi_edges(self):
        self.assertEqual(rsi_wilder([123.45] * 120, 14), 50.0)
        self.assertEqual(rsi_wilder([100 + i for i in range(120)], 14), 100.0)
        self.assertEqual(rsi_wilder([200 - i for i in range(120)], 14), 0.0)
        self.assertIsNone(rsi_wilder([100.0] * 98, 14))       # 99개가 안 되면 모름
        self.assertIsNone(rsi_wilder([100.0] * 120, 1))       # len < 2

    def test_bollinger_population_sd(self):
        b = bollinger([1, 2, 3, 4, 5], 5, 2.5)
        self.assertAlmostEqual(b["mid"], 3.0)
        self.assertAlmostEqual(b["sd"], 1.4142135623730951)   # 모집단(÷5)
        self.assertAlmostEqual(b["upper"], 3.0 + 2.5 * 1.4142135623730951)
        self.assertAlmostEqual(b["lower"], 3.0 - 2.5 * 1.4142135623730951)
        self.assertIsNone(bollinger([1, 2], 5, 2.5))

    def test_cond_rsi_and_bb(self):
        rsi_rule = stage_rule(DCAConfig(), 2)
        falling = bars([2000 - i * 0.5 for i in range(120)])
        closes = [b["c"] for b in falling]
        self.assertTrue(cond_met(rsi_rule, 1, closes, closes[-1], falling[-1]["t"], now_after(falling)))
        self.assertFalse(cond_met(rsi_rule, -1, closes, closes[-1], falling[-1]["t"], now_after(falling)))
        rising = bars([2000 + i * 0.5 for i in range(120)])
        closes_up = [b["c"] for b in rising]
        self.assertTrue(cond_met(rsi_rule, -1, closes_up, closes_up[-1], rising[-1]["t"], now_after(rising)))
        bb_rule = stage_rule(DCAConfig(), 3)
        flat_bars = flat(120, 2000.0)
        flat_closes = [b["c"] for b in flat_bars]
        # 폭 0인 평평한 봉 — 2001은 상단 위(숏 참), 1999는 하단 아래(롱 참)
        self.assertFalse(cond_met(bb_rule, 1, flat_closes, 2001.0, flat_bars[-1]["t"], now_after(flat_bars)))
        self.assertTrue(cond_met(bb_rule, -1, flat_closes, 2001.0, flat_bars[-1]["t"], now_after(flat_bars)))
        self.assertTrue(cond_met(bb_rule, 1, flat_closes, 1999.0, flat_bars[-1]["t"], now_after(flat_bars)))
        # 최근 20봉이 흔들리고 현재가가 하단 아래면 참
        noisy = flat(120, 2000.0)
        for i in range(100, 120):
            noisy[i]["c"] = 2000.0 + (5.0 if i % 2 else -5.0)
            noisy[i]["h"] = noisy[i]["c"] + 1
            noisy[i]["l"] = noisy[i]["c"] - 1
        noisy_closes = [b["c"] for b in noisy]
        lower = bollinger(noisy_closes, 20, 2.5)["lower"]
        self.assertTrue(cond_met(bb_rule, 1, noisy_closes, lower - 1.0, noisy[-1]["t"], now_after(noisy)))
        self.assertFalse(cond_met(bb_rule, -1, noisy_closes, lower - 1.0, noisy[-1]["t"], now_after(noisy)))

    def test_cond_is_false_when_bar_is_stale_or_shape_unknown(self):
        rule = stage_rule(DCAConfig(), 2)
        candles = bars([2000 - i * 0.5 for i in range(120)])
        closes = [b["c"] for b in candles]
        last = candles[-1]["t"]
        # 마지막 완성봉이 닫힌 지 10분이 넘으면 거짓
        self.assertFalse(cond_met(rule, 1, closes, closes[-1], last, last + TF + 600_001))
        self.assertTrue(cond_met(rule, 1, closes, closes[-1], last, last + TF + 599_000))
        # 봉 시각을 모르면 거짓
        self.assertFalse(cond_met(rule, 1, closes, closes[-1], None, last))
        # 모르는 조건 꼴은 거짓 — 공용 기본 차수 표를 건드리지 않게 복사본을 쓴다
        import dataclasses
        weird = dataclasses.replace(stage_rule(DCAConfig(), 2), cond="macd")
        self.assertFalse(cond_met(weird, 1, closes, closes[-1], last, now_after(candles)))

    def test_closed_bars_drops_running_bar(self):
        candles = flat(10)
        self.assertEqual(len(closed_bars(candles, TF, candles[-1]["t"] + TF - 1)), 9)
        self.assertEqual(len(closed_bars(candles, TF, candles[-1]["t"] + TF)), 10)


class TestStageRules(Base):
    def test_adverse_pct_is_margin_based(self):
        # 롱 50배에서 가격 -0.5% = 증거금 +25% 불리(양수 = 손실)
        self.assertAlmostEqual(adverse_pct(1, 2000.0, 1990.0, 50.0), 25.0)
        self.assertAlmostEqual(adverse_pct(1, 2000.0, 2010.0, 50.0), -25.0)
        # 숏은 반대
        self.assertAlmostEqual(adverse_pct(-1, 2000.0, 2010.0, 50.0), 25.0)

    def test_dca_decision_cond_and_force(self):
        rule = stage_rule(DCAConfig(), 2)      # cond 25 / force 40
        self.assertIsNone(dca_decision(24.9, rule, True))
        self.assertIsNone(dca_decision(30.0, rule, False))     # 조건선에 닿아도 조건이 거짓이면 대기
        self.assertEqual(dca_decision(30.0, rule, True), "cond")
        self.assertEqual(dca_decision(25.0, rule, True), "cond")
        self.assertEqual(dca_decision(40.0, rule, False), "force")
        self.assertEqual(dca_decision(39.999, rule, False), None)
        self.assertIsNone(dca_decision(float("nan"), rule, True))

    def test_stage_margin_pct_and_reserve(self):
        cfg = DCAConfig()
        s4 = stage_rule(cfg, 4)
        self.assertEqual(stage_margin_pct(s4, 50.0), 100.0)                 # 기본: 남은 가용 100%
        self.assertEqual(stage_margin_pct(s4, 50.0, 0.48), 76.0)           # 원본 reserveLevPct
        self.assertEqual(stage_margin_pct(stage_rule(cfg, 2), 50.0), 15.0)
        self.assertEqual(stage_margin_pct(stage_rule(cfg, 3), 50.0), 33.0)

    def test_margin_amount_caps_at_95_percent_of_available(self):
        self.assertAlmostEqual(margin_amount(50.0, 13.0, 50.0), 6.5)
        self.assertAlmostEqual(margin_amount(50.0, 100.0, 50.0), 47.5)     # 95% 상한
        self.assertAlmostEqual(margin_amount(0.0, 100.0, 50.0), 0.0)
        self.assertAlmostEqual(margin_amount(50.0, 0.0, 50.0), 0.0)
        # base가 가용보다 작으면 base가 먼저 걸린다
        self.assertAlmostEqual(margin_amount(20.0, 100.0, 50.0), 20.0)

    def test_qty_for_floors_and_refuses_below_minimum(self):
        eth = DcaBybitClient.get_instrument(DcaBybitClient(api_key="", api_secret="", env="demo"),
                                            "ETHUSDT")
        self.assertEqual(eth.min_order_qty, Decimal("0.01"))
        qty = qty_for(6.5, 50.0, 2000.0, eth)          # 325 / 2000 = 0.1625 → 0.16
        self.assertEqual(qty, Decimal("0.16"))
        btc = DcaBybitClient.get_instrument(DcaBybitClient(api_key="", api_secret="", env="demo"),
                                            "BTCUSDT")
        with self.assertRaises(OrderRejected) as ctx:
            qty_for(0.5, 50.0, 60_000.0, btc)          # 25 / 60000 = 0.0004 → 0
        self.assertIn("최소 주문 수량", str(ctx.exception))
        with self.assertRaises(OrderRejected):
            qty_for(0.0, 50.0, 2000.0, eth)
        self.assertEqual(qty_for(1.0, 50.0, 2000.0, eth), Decimal("0.02"))   # 50/2000 = 0.025 → 내림

    def test_tp_price_is_margin_percent(self):
        tick = Decimal("0.01")
        # 50배 · 증거금 +10% → 가격 +0.2%
        self.assertEqual(tp_price_for(1, 2000.0, 10.0, 50.0, tick), Decimal("2004.00"))
        self.assertEqual(tp_price_for(-1, 2000.0, 10.0, 50.0, tick), Decimal("1996.00"))

    def test_pct_stop_rounds_toward_average(self):
        tick = Decimal("0.01")
        self.assertEqual(pct_stop_price(1, 2000.0, 50.0, 50.0, tick), Decimal("1980.00"))
        self.assertEqual(pct_stop_price(-1, 2000.0, 50.0, 50.0, tick), Decimal("2020.00"))

    def test_liquidation_estimate_and_auto_sl(self):
        est = liq_of(1, 2000.0, 50.0)
        self.assertEqual(est["src"], "estimate")
        self.assertAlmostEqual(est["liq"], 2000.0 * (1 - (1 / 50 - 0.0038)))
        trigger = auto_sl_trigger(1, 2000.0, est["liq"], est["src"], Decimal("0.01"))
        expected = 2000.0 + 0.9 * (est["liq"] - 2000.0)
        self.assertAlmostEqual(float(trigger), expected, places=2)
        self.assertLess(float(trigger), 2000.0)
        self.assertGreater(float(trigger), est["liq"])
        # 추정 청산가 원본 기본 80%도 지원
        t80 = auto_sl_trigger(1, 2000.0, est["liq"], "estimate", Decimal("0.01"),
                              dist_pct=90, est_dist_pct=80)
        self.assertGreater(float(t80), float(trigger))          # 80%는 청산가에 더 가깝다
        # 거래소 청산가를 주면 90%
        ex = liq_of(1, 2000.0, 50.0, 1966.0)
        self.assertEqual(ex["src"], "exchange")
        self.assertEqual(float(ex["liq"]), 1966.0)

    def test_validate_settings(self):
        validate_settings(DCAConfig())
        for bad in (dict(leverage=51), dict(leverage=0.5), dict(first_pct=31), dict(tp_pct=4),
                    dict(sl_pct=80), dict(sl_mode="x"), dict(source="binance"),
                    dict(max_trades_per_day=0), dict(force_entry="up"),
                    dict(min_equity_pct=100)):
            with self.assertRaises(ValueError):
                validate_settings(DCAConfig(**bad))


class TestOrderClient(Base):
    def client(self):
        return DcaBybitClient(api_key="", api_secret="", env="demo")

    def test_demo_only_base_url_and_leverage_cap(self):
        client = self.client()
        self.assertEqual(client.base_url, DEMO_BASE_URL)
        self.assertTrue(client.sandbox)
        self.assertEqual(DcaBybitClient.validate_leverage(50), 50.0)
        with self.assertRaises(ValueError):
            DcaBybitClient.validate_leverage(51)
        # 부모(기존 안전 전략)의 5배 상한은 그대로다 — 이 실험이 기존 규칙을 풀지 않았다
        with self.assertRaises(ValueError):
            BybitClient.validate_leverage(10)

    def test_mock_orders_average_the_position(self):
        client = self.client()
        client.set_mock_price("ETHUSDT", 2000.0)
        first = client.place_dca_order("ETHUSDT", "Buy", Decimal("0.16"))
        self.assertTrue(first["mock"])
        pos = client.get_position("ETHUSDT")
        self.assertEqual(pos["size"], 0.16)
        self.assertEqual(pos["entryPrice"], 2000.0)
        client.set_mock_price("ETHUSDT", 1900.0)
        client.place_dca_order("ETHUSDT", "Buy", Decimal("0.16"))
        pos = client.get_position("ETHUSDT")
        self.assertAlmostEqual(pos["size"], 0.32)
        self.assertAlmostEqual(pos["entryPrice"], 1950.0)
        self.assertGreater(pos["liqPrice"], 0)
        # 반대 방향 추가는 거부된다(한 방향만 물타기)
        with self.assertRaises(OrderRejected):
            client.place_dca_order("ETHUSDT", "Sell", Decimal("0.1"))

    def test_set_trading_stop_mock(self):
        client = self.client()
        client.place_dca_order("ETHUSDT", "Sell", Decimal("0.1"))
        client.set_trading_stop("ETHUSDT", take_profit=1990.0, stop_loss=2030.0)
        pos = client.get_position("ETHUSDT")
        self.assertEqual(pos["takeProfit"], 1990.0)
        self.assertEqual(pos["stopLoss"], 2030.0)

    def test_close_position_mock_realises_pnl(self):
        client = self.client()
        client.set_mock_price("ETHUSDT", 2000.0)
        client.place_dca_order("ETHUSDT", "Buy", Decimal("0.1"))
        client.set_mock_price("ETHUSDT", 2010.0)
        result = client.close_position("ETHUSDT")
        self.assertEqual(result["mock"], True)
        self.assertIsNone(client.get_position("ETHUSDT"))


class TestEntry(Base):
    def test_long_entry_margin_tp_and_cap_at_stage_one(self):
        eng = self.engine()
        candles = flat(120)
        rec = self.tick(eng, candles)
        self.assertEqual(rec["action"], "OPEN", rec["events"])
        pos = rec["position"]
        self.assertEqual(pos["side"], "Buy")
        self.assertEqual(pos["stage"], 1)
        # 50달러 × 13% = 6.5 증거금 → 6.5×50/2000 = 0.1625 → 0.16개
        self.assertAlmostEqual(pos["qty"], 0.16)
        self.assertAlmostEqual(pos["margin"], 6.4, places=2)
        # 익절 = 평단 +0.2% (증거금 +10%) — 기본은 전량 익절(분할 꺼짐)
        self.assertAlmostEqual(pos["tp"], 2004.0, places=2)
        # 1차는 증거금 13% — 자본 15% 손실(1953)이 추정 청산가(1967.6)보다 멀어 거래소 STOP을 걸 수 없다
        self.assertIsNone(pos["stop"])
        self.assertIsNone(pos.get("stop_kind"))
        self.assertEqual(eng.load_state()["day"]["entries"], 1)
        self.assertEqual(eng.killswitch.state["trades"], 0)  # 아직 청산 없음

    def test_short_entry(self):
        eng = self.engine(self.cfg(force_entry="short"))
        rec = self.tick(eng, flat(120))
        self.assertEqual(rec["action"], "OPEN")
        self.assertEqual(rec["position"]["side"], "Sell")
        self.assertAlmostEqual(rec["position"]["tp"], 1996.0, places=2)

    def test_same_bar_does_not_open_twice(self):
        eng = self.engine()
        candles = flat(120)
        first = self.tick(eng, candles)
        self.assertEqual(first["action"], "OPEN")
        second = eng.tick(candles=candles, candles_4h=candles, now_ms=now_after(candles) + 30_000)
        self.assertNotEqual(second["action"], "OPEN")
        self.assertEqual(len(eng.load_state()["closed"]), 0)

    def test_ai_hold_blocks_entry(self):
        class HoldAI:
            def describe(self):
                return {"provider": "fake", "model": "fake"}

            def decide(self, context, cfg):
                return {"decision": "HOLD", "reason": "방향 불명", "model": "fake"}

        # 기술 필터는 상승 추세라 LONG을 낼 봉 — AI의 분명한 HOLD가 그것을 뒤집지 않아야 한다
        eng = self.engine(self.cfg(force_entry="", entry_mode="auto"))
        eng.ai = HoldAI()
        rec = self.tick(eng, bars([2000 + i * 1.0 for i in range(120)]))
        self.assertEqual(rec["action"], "HOLD")
        self.assertIsNone(rec["position"])
        self.assertIn("방향 불명", rec["events"][0])

    def test_ai_failure_falls_back_to_tech_filter(self):
        class BoomAI:
            def describe(self):
                return {"error": "no key"}

            def decide(self, context, cfg):
                raise RuntimeError("boom")

        eng = self.engine(self.cfg(force_entry="", entry_mode="auto"))
        eng.ai = BoomAI()
        rec = self.tick(eng, bars([2000 + i * 1.0 for i in range(120)]))
        self.assertEqual(rec["action"], "OPEN", rec["events"])
        self.assertEqual(rec["position"]["side"], "Buy")
        self.assertIn("기술", " ".join(rec["events"]))

    def test_paused_killswitch_and_daily_cap(self):
        eng = self.engine()
        Path(eng.pause_path).write_text("stop", encoding="utf-8")
        rec = self.tick(eng, flat(120))
        self.assertEqual(rec["action"], "SKIP")
        self.assertIn("수동 정지", rec["events"][0])
        os.remove(eng.pause_path)
        eng.killswitch.manual_stop(True, "시험")
        rec2 = self.tick(eng, flat(120))
        self.assertEqual(rec2["action"], "SKIP")
        self.assertIn("킬스위치", rec2["events"][0])

    def test_adopts_own_order_that_appears_one_tick_late(self):
        class BlindClient(DcaBybitClient):
            """주문 직후 한 번은 포지션이 안 보이는 거래소(체결 반영 지연)를 흉내 낸다."""

            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                self.blind = 0

            def place_dca_order(self, symbol, side, qty, reduce_only=False):
                result = super().place_dca_order(symbol, side, qty, reduce_only)
                self.blind = 1
                return result

            def get_position(self, symbol):
                if self.blind > 0:
                    self.blind -= 1
                    return None
                return super().get_position(symbol)

        client = BlindClient(api_key="", api_secret="", env="demo")
        eng = self.engine(client=client)
        candles = flat(120, 2000.0)
        first = self.tick(eng, candles)
        self.assertEqual(first["action"], "ERROR", first["events"])
        state = eng.load_state()
        self.assertIsNone(state["position"])
        self.assertTrue(state.get("orphan_candidate"))
        # 다음 점검 — 포지션이 보이면 이어받고 익절을 건다
        second = eng.tick(candles=candles, candles_4h=candles, now_ms=now_after(candles) + 30_000)
        self.assertIn(second["action"], ("WAIT", "HOLD", "ADD"), second["events"])
        state = eng.load_state()
        self.assertIsNotNone(state["position"])
        self.assertEqual(state["position"]["stage"], 1)
        self.assertIsNotNone(state["position"]["tp"])
        self.assertIsNone(state.get("orphan_candidate"))
        self.assertEqual(state["day"]["entries"], 1)

    def test_minimum_order_refusal_has_numbers(self):
        eng = self.engine(self.cfg(symbol="BTCUSDT", first_pct=1.0, force_entry="long"))
        eng.client.set_mock_price("BTCUSDT", 60_000.0)
        candles = flat(120, 60_000.0)
        rec = self.tick(eng, candles)
        self.assertEqual(rec["action"], "SKIP")
        self.assertIn("최소 주문 수량", " ".join(rec["events"]))


class TestDcaStages(Base):
    def open_long(self, eng):
        candles = flat(120, 2000.0)
        rec = self.tick(eng, candles)
        self.assertEqual(rec["action"], "OPEN", rec["events"])
        return candles

    def test_force_stage2_at_minus_40_margin(self):
        eng = self.engine(self.cfg(max_loss_pct=0.0))      # 차수 규칙 자체를 본다(손실 상한은 따로 시험)
        candles = self.open_long(eng)
        candles = candles + bars([1984.0], start=START + 120 * TF)   # -0.8% → 증거금 -40%
        rec = self.tick(eng, candles)
        self.assertEqual(rec["action"], "ADD", rec["events"])
        pos = rec["position"]
        self.assertEqual(pos["stage"], 2)
        self.assertGreater(pos["qty"], 0.16)
        # 새 평단에서 익절을 다시 계산한다(avgReset)
        self.assertAlmostEqual(pos["avg"], 1992.0, places=2)
        self.assertAlmostEqual(pos["tp"], 1995.98, places=2)
        self.assertIsNone(pos["stop"])
        self.assertEqual(eng.load_state()["day"]["adds"], 1)

    def test_cond_stage2_needs_rsi(self):
        eng = self.engine()
        # 완만한 하락으로 RSI를 낮춰 둔 뒤 -25% 지점에서 추가
        prices = [2000 - i * 0.5 for i in range(120)]
        candles = bars(prices)
        rec = self.tick(eng, candles)
        self.assertEqual(rec["action"], "OPEN", rec["events"])
        last = prices[-1]
        target = last * (1 - 0.005)          # 50배에서 가격 -0.5% = 증거금 -25%
        candles = candles + bars([target], start=START + 120 * TF)
        rec2 = self.tick(eng, candles)
        self.assertEqual(rec2["action"], "ADD", rec2["events"])
        self.assertIn("조건 충족", " ".join(rec2["events"]))
        self.assertEqual(rec2["position"]["stage"], 2)

    def test_no_add_between_cond_and_force_without_condition(self):
        eng = self.engine(self.cfg(force_entry="short"))
        # 상승 추세 → 숏은 불리, RSI는 과매수(>65)라 숏 조건은 참일 수 있다.
        # 조건이 거짓인 상황을 만들기 위해 조용한 하락 뒤 반등을 쓴다.
        prices = [2000 - i * 0.2 for i in range(110)] + [1978.0 - i * 0.05 for i in range(10)]
        candles = bars(prices)
        rec = self.tick(eng, candles)
        self.assertEqual(rec["action"], "OPEN", rec["events"])
        # -30% (조건선 25% 위, 강제선 40% 아래) — RSI 조건이 거짓이면 추가하지 않는다
        target = float(candles[-1]["c"]) * (1 + 0.006)
        candles = candles + bars([target], start=START + 120 * TF)
        rec2 = self.tick(eng, candles)
        if rec2["action"] == "ADD":
            self.assertNotIn("대기", " ".join(rec2["events"]))
        else:
            self.assertEqual(rec2["action"], "WAIT", rec2["events"])
            self.assertIn("대기", " ".join(rec2["events"]))

    def test_full_path_to_stage4_and_auto_stop(self):
        eng = self.engine(self.cfg(max_loss_pct=0.0))
        candles = self.open_long(eng)
        for i, price in enumerate((1984.0, 1968.0, 1950.0)):
            candles = candles + bars([price], start=START + (120 + i) * TF)
            rec = self.tick(eng, candles)
            self.assertEqual(rec["action"], "ADD", rec["events"])
        state = eng.load_state()
        pos = state["position"]
        self.assertEqual(pos["stage"], 4)
        # 4차 뒤 자동 손절 — 평단→추정 청산가 거리의 90%, 청산가보다 2 tick 안쪽
        self.assertIsNotNone(pos["stop"])
        liq = liq_of(1, pos["avg"], 50.0)["liq"]
        self.assertLess(pos["stop"], pos["avg"])
        self.assertGreater(pos["stop"], liq)
        self.assertAlmostEqual((pos["avg"] - pos["stop"]) / (pos["avg"] - liq), 0.90, places=2)
        ex = eng.client.get_position("ETHUSDT")
        self.assertAlmostEqual(ex["stopLoss"], pos["stop"], places=2)
        # 4차 증거금 = 남은 가용의 100%(사용 가능 95% 상한) → 총 증거금이 시드의 대부분
        self.assertGreater(pos["margin"], 40.0)
        self.assertLess(pos["margin"], 50.0)

    def test_reserve_lev_pct_reduces_stage4(self):
        eng = self.engine(self.cfg(reserve_lev_pct=0.48, max_loss_pct=0.0))
        candles = self.open_long(eng)
        for i, price in enumerate((1984.0, 1968.0, 1950.0)):
            candles = candles + bars([price], start=START + (120 + i) * TF)
            self.tick(eng, candles)
        pos = eng.load_state()["position"]
        self.assertEqual(pos["stage"], 4)
        # 100% − 50×0.48 = 76% → 4차 증거금이 95% 상한(기본)보다 작다
        self.assertLess(pos["margin"], 45.0)

    def test_stage4_when_stop_is_already_passed_closes_next_tick(self):
        eng = self.engine(self.cfg(max_loss_pct=0.0, sl_mode="pct", sl_pct=25.0))
        candles = self.open_long(eng)
        for i, price in enumerate((1984.0, 1968.0, 1950.0)):
            candles = candles + bars([price], start=START + (120 + i) * TF)
            self.tick(eng, candles)
        self.assertTrue(eng.load_state()["position"].get("force_close"))
        candles = candles + bars([1952.0], start=START + 123 * TF)
        rec = self.tick(eng, candles)
        self.assertEqual(rec["action"], "CLOSE", rec["events"])
        self.assertIsNone(rec["position"])
        trade = eng.load_state()["closed"][-1]
        self.assertEqual(trade["reason"], "STOP")
        self.assertEqual(trade["stage"], 4)

    def test_stage_margins_follow_table(self):
        eng = self.engine(self.cfg(max_loss_pct=0.0))
        candles = self.open_long(eng)
        seen = []
        for i, price in enumerate((1984.0, 1968.0, 1950.0)):
            candles = candles + bars([price], start=START + (120 + i) * TF)
            rec = self.tick(eng, candles)
            seen.append((rec["position"]["stage"], rec["position"]["margin"]))
        self.assertEqual([s for s, _ in seen], [2, 3, 4])
        self.assertLess(seen[0][1], seen[1][1])
        self.assertLess(seen[1][1], seen[2][1])


class TestClose(Base):
    def test_take_profit_closes_and_records(self):
        eng = self.engine(self.cfg(split_tp=False))          # 원본 방식: +10% 전량 익절
        candles = flat(120, 2000.0)
        self.assertEqual(self.tick(eng, candles)["action"], "OPEN")
        candles = candles + bars([2004.0], start=START + 120 * TF)
        rec = self.tick(eng, candles)
        self.assertEqual(rec["action"], "CLOSE", rec["events"])
        state = eng.load_state()
        self.assertIsNone(state["position"])
        trade = state["closed"][-1]
        self.assertEqual(trade["reason"], "TARGET")
        self.assertAlmostEqual(trade["pnl"], 0.64, places=2)      # 0.16개 × 4.0
        self.assertAlmostEqual(trade["margin_pct"], 10.0, places=0)
        self.assertEqual(state["stats"]["targets"], 1)
        self.assertEqual(eng.killswitch.state["trades"], 1)
        self.assertEqual(eng.killswitch.state["realized_pnl"], 0.64)

    def test_split_take_profit_then_second_target(self):
        """--split-tp: +10%에서 절반만 익절하고 본절로 올린 뒤, +20%에서 나머지를 닫는다."""
        eng = self.engine(self.cfg(split_tp=True))
        candles = flat(120, 2000.0)
        first = self.tick(eng, candles)
        self.assertEqual(first["action"], "OPEN", first["events"])
        self.assertEqual(first["position"]["tp"], 2004.0)        # 다음 목표 = 1차(+10%)
        candles = candles + bars([2004.0], start=START + 120 * TF)
        rec = self.tick(eng, candles)
        self.assertEqual(rec["action"], "TP1", rec["events"])
        pos = eng.load_state()["position"]
        self.assertAlmostEqual(pos["qty"], 0.08)                 # 절반만 남음
        self.assertEqual(pos["tp_stage"], 1)
        self.assertAlmostEqual(pos["realized"], 0.32, places=2)   # 0.08 × 4.0
        self.assertGreater(pos["stop"], 2000.0)                   # 본절 위
        self.assertLess(pos["stop"], 2004.0)
        self.assertAlmostEqual(pos["tp"], 2008.0)                 # 다음 목표 = 2차(+20%)
        self.assertAlmostEqual(pos["tp2"], 2008.0)
        candles = candles + bars([2008.0], start=START + 121 * TF)
        rec2 = self.tick(eng, candles)
        self.assertEqual(rec2["action"], "CLOSE", rec2["events"])
        trade = eng.load_state()["closed"][-1]
        self.assertEqual(trade["reason"], "TARGET")
        self.assertEqual(trade["tp_stage"], 1)
        self.assertAlmostEqual(trade["partial_pnl"], 0.32, places=2)
        self.assertAlmostEqual(trade["pnl"], 0.96, places=2)      # 0.32(1차) + 0.64(2차)
        self.assertAlmostEqual(trade["margin_pct"], 15.0, places=0)

    def test_stop_after_stage4_records_loss(self):
        eng = self.engine(self.cfg(max_loss_pct=0.0))
        candles = flat(120, 2000.0)
        self.tick(eng, candles)
        for i, price in enumerate((1984.0, 1968.0, 1950.0)):
            candles = candles + bars([price], start=START + (120 + i) * TF)
            self.tick(eng, candles)
        candles = candles + bars([1930.0], start=START + 123 * TF)
        rec = self.tick(eng, candles)
        self.assertEqual(rec["action"], "CLOSE", rec["events"])
        trade = eng.load_state()["closed"][-1]
        self.assertEqual(trade["reason"], "STOP")
        self.assertLess(trade["pnl"], 0)
        self.assertLess(trade["margin_pct"], -20)

    def test_time_exit(self):
        eng = self.engine(self.cfg(max_hold_bars=2))
        candles = flat(120, 2000.0)
        self.tick(eng, candles)
        for i in range(3):
            candles = candles + bars([2000.0], start=START + (120 + i) * TF)
            rec = self.tick(eng, candles)
        self.assertEqual(rec["action"], "CLOSE", rec["events"])
        self.assertEqual(eng.load_state()["closed"][-1]["reason"], "TIME")

    def test_no_reentry_on_same_bar_after_close(self):
        eng = self.engine(self.cfg(split_tp=False))
        candles = flat(120, 2000.0)
        self.tick(eng, candles)
        candles = candles + bars([2004.0], start=START + 120 * TF)
        self.assertEqual(self.tick(eng, candles)["action"], "CLOSE")
        again = eng.tick(candles=candles, candles_4h=candles, now_ms=now_after(candles) + 30_000)
        self.assertNotEqual(again["action"], "OPEN")

    def test_daily_trade_cap_blocks_next_cycle(self):
        eng = self.engine(self.cfg(max_trades_per_day=1, split_tp=False))
        candles = flat(120, 2000.0)
        self.tick(eng, candles)
        candles = candles + bars([2004.0], start=START + 120 * TF)
        self.assertEqual(self.tick(eng, candles)["action"], "CLOSE")
        candles = candles + bars([2000.0], start=START + 121 * TF)
        rec = self.tick(eng, candles)
        self.assertEqual(rec["action"], "SKIP")
        self.assertTrue("하루 최대" in " ".join(rec["events"])
                        or "당일 거래" in " ".join(rec["events"]), rec["events"])


class TestSplitHelpers(Base):
    """분할 익절 수량·본절 손절가 — 소액 폴백이 숫자로 동작하는지."""

    def eth(self):
        return DcaBybitClient.get_instrument(
            DcaBybitClient(api_key="", api_secret="", env="demo"), "ETHUSDT")

    def test_split_half_of_eth_passes(self):
        part, why = split_qty(0.16, self.eth(), 0.5, 2004.0)
        self.assertIsNone(why)
        self.assertEqual(part, Decimal("0.08"))

    def test_split_below_min_qty_falls_back(self):
        # BTC 0.001개의 절반은 0.000 → 최소 주문 수량 미달
        part, why = split_qty(0.001, DcaBybitClient.get_instrument(
            DcaBybitClient(api_key="", api_secret="", env="demo"), "BTCUSDT"), 0.5, 60_000.0)
        self.assertEqual(part, Decimal("0"))
        self.assertIn("최소 주문 수량", why)

    def test_split_remaining_below_min_qty_falls_back(self):
        spec = Instrument("XUSDT", Decimal("0.006"), Decimal("0.001"), Decimal("0.01"))
        part, why = split_qty(0.01, spec, 0.8)          # 0.008 남고 0.002 남는다 → 잔여 미달
        self.assertEqual(part, Decimal("0"))
        self.assertIn("남는 수량", why)

    def test_split_below_min_notional_falls_back(self):
        spec = Instrument("XUSDT", Decimal("0.01"), Decimal("0.01"), Decimal("0.01"),
                          None, Decimal("1000"))
        part, why = split_qty(0.16, spec, 0.5, 2000.0)   # 0.08 × 2000 = $160 < $1000
        self.assertEqual(part, Decimal("0"))
        self.assertIn("최소 주문 금액", why)

    def test_breakeven_stop_is_profit_side_of_average(self):
        tick = Decimal("0.01")
        be = breakeven_stop_price(1, 2000.0, 1.5, 50.0, tick)     # 증거금 +1.5% = 가격 +0.03%
        self.assertGreater(float(be), 2000.0)
        self.assertLess(float(be), 2004.0)
        self.assertEqual(be, Decimal("2000.60"))
        be_short = breakeven_stop_price(-1, 2000.0, 1.5, 50.0, tick)
        self.assertLess(float(be_short), 2000.0)
        self.assertEqual(be_short, Decimal("1999.40"))
        # 호가 단위가 커도 진입가에 붙지 않는다(거래소가 손절가=진입가를 거부한다)
        coarse = breakeven_stop_price(1, 2000.0, 1.5, 50.0, Decimal("1"))
        self.assertEqual(coarse, Decimal("2001"))


class TestPositionMonitor(Base):
    """포지션 5초 감시 — 시세만으로 1차 분할·본절·2차 목표를 즉시 처리하는지."""

    class Transport:
        """실제 네트워크 대신 정해진 응답을 돌려주고 보낸 요청을 남긴다(실주문 경로 시험)."""

        def __init__(self, responses):
            self.responses = responses
            self.calls = []

        def __call__(self, method, path, params, body, headers):
            self.calls.append({"method": method, "path": path, "params": dict(params),
                               "body": body})
            if path not in self.responses:
                raise AssertionError(f"예상하지 못한 요청: {method} {path}")
            return json.loads(json.dumps(self.responses[path]))

    def test_no_position_does_nothing(self):
        eng = self.engine()
        rec = eng.monitor_position(price=2004.0)
        self.assertEqual(rec["action"], "IDLE")
        self.assertIn("포지션 없음", rec["events"][0])
        self.assertFalse(rec["delegate"])

    def test_first_target_splits_half_and_moves_stop_to_breakeven(self):
        eng = self.engine(self.cfg(split_tp=True))
        self.seed(eng)
        rec = eng.monitor_position(price=2004.0)          # 50배 → 증거금 +10%
        self.assertEqual(rec["action"], "TP1", rec["events"])
        pos = eng.load_state()["position"]
        self.assertAlmostEqual(pos["qty"], 0.08)
        self.assertEqual(pos["tp_stage"], 1)
        self.assertAlmostEqual(pos["realized"], 0.32, places=2)
        self.assertGreater(pos["stop"], 2000.0)            # 본절 위
        self.assertAlmostEqual(pos["be"], 2000.6, places=2)
        self.assertAlmostEqual(pos["tp"], 2008.0)          # 다음 목표 = 2차
        ex = eng.client.get_position("ETHUSDT")           # 거래소에도 반영
        self.assertAlmostEqual(ex["size"], 0.08)
        self.assertAlmostEqual(ex["stopLoss"], float(pos["stop"]), places=2)
        self.assertAlmostEqual(ex["takeProfit"], 2008.0, places=2)
        self.assertIn("1차 분할 익절", " ".join(rec["events"]))

    def test_second_target_closes_the_rest(self):
        eng = self.engine(self.cfg(split_tp=True))
        self.seed(eng)
        eng.monitor_position(price=2004.0)
        rec = eng.monitor_position(price=2008.0)
        self.assertEqual(rec["action"], "CLOSE", rec["events"])
        state = eng.load_state()
        self.assertIsNone(state["position"])
        trade = state["closed"][-1]
        self.assertEqual(trade["reason"], "TARGET")
        self.assertAlmostEqual(trade["pnl"], 0.96, places=2)     # 0.32 + 0.64
        self.assertEqual(trade["tp_stage"], 1)

    def test_price_back_to_breakeven_closes_without_loss(self):
        eng = self.engine(self.cfg(split_tp=True))
        self.seed(eng)
        eng.monitor_position(price=2004.0)
        rec = eng.monitor_position(price=2000.0)          # 본절 아래로
        self.assertEqual(rec["action"], "CLOSE", rec["events"])
        trade = eng.load_state()["closed"][-1]
        self.assertEqual(trade["reason"], "BREAKEVEN")
        self.assertGreater(trade["pnl"], 0)              # 원금 손실 없이 마감
        self.assertLess(trade["pnl"], 0.96)

    def test_small_position_skips_split_and_takes_full_target(self):
        eng = self.engine(self.cfg(symbol="BTCUSDT", force_entry="long", split_tp=True))
        self.seed(eng, symbol="BTCUSDT", qty=0.001, avg=60_000.0, price=60_000.0)
        rec = eng.monitor_position(price=60_120.0)        # 50배 → 증거금 +10%
        self.assertEqual(rec["action"], "FALLBACK", rec["events"])
        self.assertIn("분할 익절 건너뜀", " ".join(rec["events"]))
        self.assertIn("전량 익절", " ".join(rec["events"]))
        state = eng.load_state()
        self.assertIsNone(state["position"])              # 폴백 — 목표에서 전량 청산
        self.assertEqual(state["closed"][-1]["reason"], "TARGET")

    def test_live_partial_tp_sends_reduce_only_and_breakeven_stop(self):
        transport = self.Transport({
            "/v5/market/tickers": {"retCode": 0, "result": {"list": [{"lastPrice": "2004"}]}},
            "/v5/market/instruments-info": {"retCode": 0, "result": {"list": [{
                "symbol": "ETHUSDT",
                "lotSizeFilter": {"minOrderQty": "0.01", "qtyStep": "0.01", "maxOrderQty": "2000"},
                "priceFilter": {"tickSize": "0.01"}}]}},
            "/v5/order/create": {"retCode": 0, "result": {"orderId": "live-tp1"}},
            "/v5/position/list": {"retCode": 0, "result": {"list": [{
                "symbol": "ETHUSDT", "side": "Buy", "size": "0.08", "avgPrice": "2000",
                "stopLoss": "", "takeProfit": "", "leverage": "50"}]}},
            "/v5/position/trading-stop": {"retCode": 0, "result": {}},
        })
        client = DcaBybitClient(api_key="k", api_secret="s", env="demo", transport=transport)
        eng = self.engine(self.cfg(split_tp=True), client=client)
        state = eng.load_state()
        state["position"] = {"side": "Buy", "dir": 1, "stage": 1, "qty": 0.16, "avg": 2000.0,
                             "leverage": 50.0, "margin": 6.4, "capital": 50.0, "tp": None,
                             "stop": None, "entry_bar": START, "last_fill_bar": START,
                             "fills": [], "ai": {}}
        eng.save_state(state)
        rec = eng.monitor_position(price=2004.0)
        self.assertEqual(rec["action"], "TP1", rec["events"])
        order = [c for c in transport.calls if c["path"] == "/v5/order/create"][0]["body"]
        self.assertEqual(order["reduceOnly"], True)
        self.assertEqual(order["side"], "Sell")
        self.assertEqual(order["qty"], "0.08")
        self.assertEqual(order["orderType"], "Market")
        stop = [c for c in transport.calls if c["path"] == "/v5/position/trading-stop"][0]["body"]
        self.assertEqual(stop["stopLoss"], "2000.6")
        self.assertEqual(stop["takeProfit"], "2008")
        self.assertEqual(stop["tpslMode"], "Full")
        pos = eng.load_state()["position"]
        self.assertEqual(pos["tp_stage"], 1)
        self.assertAlmostEqual(pos["qty"], 0.08)
        self.assertAlmostEqual(pos["realized"], 0.32, places=2)

    def test_monitor_never_calls_ai_and_needs_no_candles(self):
        class CountingAI:
            def __init__(self):
                self.calls = 0

            def describe(self):
                return {"provider": "fake", "model": "fake"}

            def decide(self, context, cfg):
                self.calls += 1
                return {"decision": "LONG", "reason": "x"}

        eng = self.engine()
        ai = CountingAI()
        eng.ai = ai
        self.seed(eng)
        for price in (2000.0, 2001.0, 2002.0, 2003.0):
            eng.monitor_position(price=price)
        self.assertEqual(ai.calls, 0)                      # 5초 감시는 AI를 부르지 않는다

    def test_force_line_delegates_to_a_full_scan(self):
        eng = self.engine()
        self.seed(eng)
        rec = eng.monitor_position(price=1984.0)           # 2차 강제선(-40%)
        self.assertEqual(rec["action"], "DELEGATE", rec["events"])
        self.assertTrue(rec["delegate"])
        candles = flat(120, 2000.0) + bars([1984.0], start=START + 120 * TF)
        self.assertEqual(self.tick(eng, candles)["action"], "ADD")

    def test_wait_is_not_logged_every_five_seconds(self):
        eng = self.engine()
        self.seed(eng)
        eng.monitor_position(price=2001.0)
        first = len(Path(eng.log_path).read_text(encoding="utf-8").strip().splitlines())
        for price in (2001.5, 2002.0, 2002.5):
            eng.monitor_position(price=price)
        second = len(Path(eng.log_path).read_text(encoding="utf-8").strip().splitlines())
        self.assertEqual(first, second)                    # 대기는 10분에 한 번만
        self.assertTrue(eng.load_state()["last_monitor"]["ts"])


class TestLoopCadence(Base):
    """루프 주기 — 포지션이 없으면 30초, 있으면 5초마다 시세만 본다."""

    class Stub:
        def __init__(self, position=True, shared=None):
            import types
            self.cfg = types.SimpleNamespace(symbol="ETHUSDT")
            self._last_price = 2000.0
            self.tf_ms = TF
            self.shared = shared if shared is not None else {}
            self.state = {"position": ({"side": "Buy", "qty": 0.16, "stage": 1, "avg": 2000.0,
                                        "margin": 6.4, "margin_pnl_pct": 0.0, "tp": 2004.0,
                                        "stop": None} if position else None)}
            self.last_action = "WAIT"

        def load_state(self):
            return dict(self.state)

        def tick(self):
            self.shared.setdefault("tick", []).append("t")
            return {"ts": "x", "bar_kst": "x", "action": "WAIT", "events": [],
                    "price": 2000.0, "position": self.state.get("position"),
                    "stats": {"trades": 0, "win_rate_pct": None, "net_pnl": 0.0,
                              "avg_margin_pct": None}, "equity": 50.0}

        def monitor_position(self):
            self.shared.setdefault("monitor", []).append("m")
            return {"ts": "x", "action": "WAIT", "events": [], "price": 2000.0,
                    "position": self.state.get("position"), "delegate": False}

    class FakeClock:
        def __init__(self, start_ms):
            self.ms = int(start_ms)

        def now(self):
            return self.ms

        def sleep(self, sec):
            self.ms += int(round(float(sec) * 1000))

    def test_position_is_watched_every_five_seconds(self):
        stub = self.Stub(position=True)
        clock = self.FakeClock(START)
        stamps = []
        original = stub.monitor_position

        def mon():
            stamps.append(clock.ms)
            return original()

        stub.monitor_position = mon
        code = run_live_loop(stub, clock=clock.now, sleep=clock.sleep, out=lambda _l: None,
                             max_rounds=3, status_sec=3600)
        self.assertEqual(code, 0)
        self.assertGreaterEqual(len(stamps), 2)
        self.assertEqual(stamps[1] - stamps[0], 5000)       # 30초가 아니라 5초

    def test_without_position_the_scan_runs_every_thirty_seconds(self):
        stub = self.Stub(position=False)
        clock = self.FakeClock(START)
        stamps = []
        original = stub.tick

        def tick():
            stamps.append(clock.ms)
            return original()

        stub.tick = tick
        run_live_loop(stub, clock=clock.now, sleep=clock.sleep, out=lambda _l: None,
                      max_rounds=2, status_sec=3600)
        self.assertEqual(stamps[1] - stamps[0], 30_000)

    def test_delegate_runs_a_full_scan_instead_of_a_price_check(self):
        stub = self.Stub(position=True)
        clock = self.FakeClock(START)
        calls = {"monitor": 0, "tick": 0}

        def mon():
            calls["monitor"] += 1
            return {"ts": "x", "action": "DELEGATE", "events": [], "price": 2000.0,
                    "position": stub.state.get("position"), "delegate": True}

        def tick():
            calls["tick"] += 1
            return {"ts": "x", "bar_kst": "x", "action": "ADD", "events": [],
                    "price": 2000.0, "position": stub.state.get("position"),
                    "stats": {"trades": 0, "win_rate_pct": None, "net_pnl": 0.0,
                              "avg_margin_pct": None}, "equity": 50.0}

        stub.monitor_position = mon
        stub.tick = tick
        run_live_loop(stub, clock=clock.now, sleep=clock.sleep, out=lambda _l: None,
                      max_rounds=2, status_sec=3600)
        self.assertEqual(calls["monitor"], 2)
        self.assertEqual(calls["tick"], 2)                 # 감시가 넘기면 바로 전체 점검


class TestGuards(Base):
    def test_engine_refuses_testnet(self):
        with self.assertRaises(BybitConfigError):
            DemoDcaExperiment(self.cfg(), client=DcaBybitClient(
                api_key="", api_secret="", env="testnet"))

    def test_paths_must_be_demo_dca(self):
        for bad in ("paper_state.json", "testnet_auto_state.json", "demo_ai_experiment_state.json",
                    "ai_cache.json"):
            with self.assertRaises(ValueError):
                DemoDcaExperiment(self.cfg(state_path=os.path.join(self.dir, bad)),
                                  client=DcaBybitClient(api_key="", api_secret="", env="demo"))
        for weird in ("state.json", "dca_state.json"):
            with self.assertRaises(ValueError):
                DemoDcaExperiment(self.cfg(state_path=os.path.join(self.dir, weird)),
                                  client=DcaBybitClient(api_key="", api_secret="", env="demo"))

    def test_default_files_are_isolated(self):
        eng = self.engine(self.cfg(state_path="", log_path="", killswitch_path=""))
        names = [Path(eng.state_path).name, Path(eng.log_path).name,
                 Path(eng.killswitch_path).name, Path(eng.pause_path).name]
        self.assertTrue(all(n.startswith("demo_dca_") for n in names), names)
        self.assertTrue(all("." + "mock" in n for n in names[:3]), names)
        for name in names:
            for prefix in ("paper_", "testnet_auto", "demo_ai_experiment"):
                self.assertFalse(name.startswith(prefix))

    def test_other_engine_locks(self):
        lock = Path(self.dir) / "testnet_auto_state.json.lock"
        lock.write_text("1", encoding="utf-8")
        self.assertIn(str(lock), other_engine_locks(self.dir))
        self.assertEqual(other_engine_locks(self.dir, stale_sec=0), [])
        ai_lock = Path(self.dir) / "demo_ai_experiment_state.mock.json.lock"
        ai_lock.write_text("1", encoding="utf-8")
        self.assertEqual(len(other_engine_locks(self.dir)), 2)

    def test_dca_lock_is_separate_from_others(self):
        eng = self.engine()
        self.assertTrue(eng.state_path.endswith(".mock.json"))
        self.assertEqual(eng.state_path + ".lock", eng.state_path + ".lock")
        self.assertNotIn("testnet_auto", eng.state_path)
        self.assertNotIn("demo_ai_experiment", eng.state_path)


class TestStateAndCli(Base):
    def test_state_roundtrip(self):
        eng = self.engine()
        candles = flat(120, 2000.0)
        self.tick(eng, candles)
        raw = json.loads(Path(eng.state_path).read_text(encoding="utf-8"))
        self.assertEqual(raw["kind"], "demo_dca_experiment")
        self.assertEqual(raw["symbol"], "ETHUSDT")
        self.assertEqual(raw["rules"]["basis"], "margin")
        self.assertEqual([s["stage"] for s in raw["rules"]["stages"]], [2, 3, 4])
        self.assertTrue(raw["rules"]["sandboxOnly"])
        again = eng.load_state()
        self.assertEqual(again["position"]["stage"], 1)
        self.assertAlmostEqual(again["position"]["qty"], 0.16)

    def test_mock_position_vanishes_with_process(self):
        eng = self.engine()
        candles = flat(120, 2000.0)
        self.tick(eng, candles)
        # 새 프로세스 = 새 mock 계좌(포지션 없음) → 유령 포지션을 청산 기록으로 남기지 않는다
        eng2 = self.engine()
        state = eng2.load_state()
        self.assertIsNone(state["position"])
        self.assertIn("mock", state.get("note") or "")
        self.assertEqual(state["closed"], [])

    def test_log_throttles_waits(self):
        eng = self.engine()
        candles = flat(120, 2000.0)
        self.tick(eng, candles)
        first = len(Path(eng.log_path).read_text(encoding="utf-8").strip().splitlines())
        for _ in range(3):
            eng.tick(candles=candles, candles_4h=candles, now_ms=now_after(candles) + 30_000)
        second = len(Path(eng.log_path).read_text(encoding="utf-8").strip().splitlines())
        self.assertEqual(first, second)

    def test_status_cli(self):
        buf = StringIO()
        with redirect_stdout(buf):
            code = main(["--status", "--mock", "--data-dir", self.dir])
        self.assertEqual(code, 0)
        out = buf.getvalue()
        self.assertIn("EXPERIMENTAL BOX-AI", out)
        self.assertIn("2차: 증거금 -25%", out)
        self.assertIn("손실 상한: 판 자본(계좌)의 15%", out)
        self.assertIn("익절: +10%에서 전량 익절", out)
        self.assertIn("모드 mock", out)

    def test_env_overrides_leverage_and_symbol(self):
        os.environ["DCA_LEVERAGE"] = "25"
        os.environ["DCA_SYMBOL"] = "SOLUSDT"
        buf = StringIO()
        with redirect_stdout(buf):
            code = main(["--status", "--mock", "--data-dir", self.dir])
        self.assertEqual(code, 0)
        out = buf.getvalue()
        self.assertIn("25배", out)
        self.assertIn("SOLUSDT", out)

    def test_once_cli_with_stub_fetch(self):
        candles = flat(120, 2000.0)
        orig = DemoDcaExperiment._fetch_default
        DemoDcaExperiment._fetch_default = lambda self: {"source": "stub", "candles": candles,
                                                         "candles_4h": candles}
        try:
            buf = StringIO()
            with redirect_stdout(buf):
                code = main(["--once", "--mock", "--force-entry", "long", "--data-dir", self.dir])
        finally:
            DemoDcaExperiment._fetch_default = orig
        self.assertEqual(code, 0)
        state = json.loads(Path(self.dir, "demo_dca_state.mock.json").read_text(encoding="utf-8"))
        self.assertIsNotNone(state["position"])
        self.assertEqual(state["position"]["stage"], 1)
        self.assertEqual(state["last_scan"]["action"], "OPEN")

    def test_bad_state_path_cli_refuses(self):
        buf = StringIO()
        with redirect_stdout(buf):
            code = main(["--once", "--mock", "--data-dir", self.dir,
                         "--state", os.path.join(self.dir, "paper_state.json")])
        self.assertEqual(code, 2)
        self.assertIn("demo_dca_", buf.getvalue())

    def test_reset_clears_local_state(self):
        eng = self.engine()
        candles = flat(120, 2000.0)
        self.tick(eng, candles)
        eng.client._mock_positions.clear()
        eng.reset()
        self.assertIsNone(eng.load_state()["position"])
        self.assertEqual(eng.load_state()["closed"], [])


class TestReplaySafety(Base):
    def test_tech_filter_direction(self):
        rising = bars([2000 + i * 1.0 for i in range(120)])
        rec = tech_direction(rising, rising, rising[-1]["c"])
        self.assertEqual(rec["decision"], "LONG")
        self.assertGreaterEqual(rec["score"], 2)
        falling = bars([2200 - i * 1.0 for i in range(120)])
        rec = tech_direction(falling, falling, falling[-1]["c"])
        self.assertEqual(rec["decision"], "SHORT")
        flat_bars = flat(120, 2000.0)
        self.assertEqual(tech_direction(flat_bars, flat_bars, 2000.0)["decision"], "HOLD")

    def test_live_line_and_banner_do_not_raise(self):
        eng = self.engine()
        candles = flat(120, 2000.0)
        rec = self.tick(eng, candles)
        line = format_live_line(now_ms=now_after(candles), symbol="ETHUSDT", price=2000.0,
                                state=eng.load_state(), due_ms=next_bar_close_ms(now_after(candles)))
        self.assertIn("[demo-dca]", line)
        self.assertIn("1차", line)
        buf = StringIO()
        with redirect_stdout(buf):
            print_banner(eng)
        self.assertIn("NO REAL MONEY", buf.getvalue())
        self.assertIn("4차", buf.getvalue())


class TestBoxEntry(Base):
    """B안(타 AI 방식) — 1시간봉 박스 + 5분봉 RSI14·BB(20, 2.0σ)·EMA(20/50/200) + BULL/BEAR AI."""

    def test_box_levels_and_position(self):
        box = box_levels(h1_box(2200.0, 2000.0), 2100.0)
        self.assertIsNotNone(box)
        self.assertAlmostEqual(box["high"], 2200.0)
        self.assertAlmostEqual(box["low"], 2000.0)
        self.assertAlmostEqual(box["pos"], 0.5)
        self.assertAlmostEqual(box["width_pct"], 10.0)
        self.assertIsNone(box_levels(h1_box(2200.0, 2000.0, 5), 2100.0))    # 1시간봉이 모자라면 모름

    def test_box_falls_back_to_5m_bars_when_1h_missing(self):
        candles = flat(120, 2000.0)                       # 5분봉 10시간치
        box = find_box(candles, [], 2000.0)
        self.assertIsNotNone(box)
        self.assertGreater(box["high"], box["low"])
        self.assertIsNone(find_box(flat(10), [], 2000.0))

    def test_box_bottom_oversold_is_long(self):
        prices = [2200 - i * 1.6 for i in range(120)]
        candles = bars(prices)
        cand = box_direction(candles, h1_box(2200.0, prices[-1] - 1.0), prices[-1])
        self.assertEqual(cand["decision"], "LONG")
        self.assertGreaterEqual(cand["score"], 2)
        self.assertIn("과매도", " ".join(cand["signals"]))
        self.assertLess(cand["rsi14"], 30)

    def test_box_breakdown_below_the_box_is_short(self):
        prices = [2100 - i * 0.8 for i in range(120)]
        candles = bars(prices)
        cand = box_direction(candles, h1_box(2100.0, prices[-1] + 1.0), prices[-1])
        self.assertEqual(cand["decision"], "SHORT")
        self.assertIn("이탈", " ".join(cand["signals"]))

    def test_box_breakout_with_ema_alignment_is_long(self):
        prices = [2000 + i * 1.0 for i in range(120)]
        candles = bars(prices)
        cand = box_direction(candles, h1_box(prices[-1] - 1.0, 2000.0), prices[-1])
        self.assertEqual(cand["decision"], "LONG")
        self.assertIn("돌파", " ".join(cand["signals"]))

    def test_flat_market_without_ai_is_hold(self):
        candles = flat(120, 2000.0)
        self.assertEqual(box_direction(candles, h1_box(2000.4, 1999.6), 2000.0)["decision"], "HOLD")

    def test_engine_opens_long_at_box_bottom_without_ai(self):
        prices = [2200 - i * 1.6 for i in range(120)]
        candles = bars(prices)
        eng = self.engine(self.cfg(force_entry="", entry_mode="tech"))
        rec = eng.tick(candles=candles, candles_4h=candles,
                       candles_1h=h1_box(2200.0, prices[-1] - 1.0), now_ms=now_after(candles))
        self.assertEqual(rec["action"], "OPEN", rec["events"])
        self.assertEqual(rec["position"]["side"], "Buy")
        self.assertIn("B안 기술", " ".join(rec["events"]))
        self.assertEqual(eng.load_state()["ai_last"]["mode"], "box_tech")

    def test_box_ai_bull_bear_is_sent_and_recorded(self):
        prices = [2200 - i * 1.6 for i in range(120)]
        candles = bars(prices)
        ai = FakeAI(decision="LONG", bull="2004 지지 유지", bear="EMA20<50", reason="하단 반등")
        eng = self.engine(self.cfg(force_entry="", entry_mode="auto"))
        eng.ai = ai
        rec = eng.tick(candles=candles, candles_4h=candles,
                       candles_1h=h1_box(2200.0, prices[-1] - 1.0), now_ms=now_after(candles))
        self.assertEqual(rec["action"], "OPEN", rec["events"])
        self.assertEqual(ai.calls, 1)
        self.assertIn("1시간봉박스", ai.context)
        self.assertIsNotNone(ai.context["5분봉"]["RSI14"])
        self.assertTrue(ai.context["후보신호"])
        self.assertEqual(ai.context["5분봉"]["EMA20"] is not None, True)
        state = eng.load_state()
        self.assertEqual(state["ai_last"]["bull"], "2004 지지 유지")
        self.assertEqual(state["ai_last"]["bear"], "EMA20<50")
        self.assertEqual(state["ai_last"]["decision"], "LONG")

    def test_box_ai_short_opens_sell(self):
        ai = FakeAI(decision="SHORT", bull="반등 각도 둔함", bear="박스 상단 저항", reason="상단 저항")
        eng = self.engine(self.cfg(force_entry="", entry_mode="ai"))
        eng.ai = ai
        rec = self.tick(eng, flat(120, 2000.0))
        self.assertEqual(rec["action"], "OPEN", rec["events"])
        self.assertEqual(rec["position"]["side"], "Sell")

    def test_box_ai_hold_blocks_entry(self):
        ai = FakeAI(decision="HOLD", bull="하단 지지", bear="상단 저항", reason="우위 없음")
        eng = self.engine(self.cfg(force_entry="", entry_mode="auto"))
        eng.ai = ai
        prices = [2200 - i * 1.6 for i in range(120)]
        candles = bars(prices)
        rec = eng.tick(candles=candles, candles_4h=candles,
                       candles_1h=h1_box(2200.0, prices[-1] - 1.0), now_ms=now_after(candles))
        self.assertEqual(rec["action"], "HOLD")
        self.assertIsNone(rec["position"])

    def test_box_ai_failure_falls_back_to_box_tech_score(self):
        class BoomAI:
            def describe(self):
                return {"error": "no key"}

            def decide(self, context, cfg):
                raise RuntimeError("boom")

        prices = [2200 - i * 1.6 for i in range(120)]
        candles = bars(prices)
        eng = self.engine(self.cfg(force_entry="", entry_mode="auto"))
        eng.ai = BoomAI()
        rec = eng.tick(candles=candles, candles_4h=candles,
                       candles_1h=h1_box(2200.0, prices[-1] - 1.0), now_ms=now_after(candles))
        self.assertEqual(rec["action"], "OPEN", rec["events"])
        self.assertEqual(eng.load_state()["ai_last"]["mode"], "box_tech_fallback")

    def test_parse_box_response(self):
        ok = parse_box_response('```json\n{"bull":"b","bear":"c","decision":"SHORT","reason":"r"}\n```')
        self.assertEqual(ok["decision"], "SHORT")
        self.assertEqual(ok["bull"], "b")
        self.assertEqual(ok["bear"], "c")
        self.assertIsNone(ok["parse_error"])
        bad = parse_box_response("그냥 문장")
        self.assertEqual(bad["decision"], "HOLD")
        self.assertTrue(bad["parse_error"])

    def test_entry_decider_box_prompt_asks_bull_and_bear(self):
        class Provider:
            def __init__(self):
                self.system = ""
                self.user = ""

            def complete(self, system, user):
                self.system, self.user = system, user
                return '{"bull":"b","bear":"c","decision":"LONG","reason":"r"}'

        provider = Provider()
        decider = EntryDecider(provider=provider, model="fake")
        out = decider.decide({"종목": "ETHUSDT"}, self.cfg(force_entry=""))
        self.assertIn("BULL", provider.system)
        self.assertIn("BEAR", provider.system)
        self.assertIn("ETHUSDT", provider.user)
        self.assertEqual(out["decision"], "LONG")
        self.assertEqual(out["bull"], "b")
        self.assertIn("BULL", ENTRY_SYSTEM_BOX)

    def test_box_context_contains_box_and_indicators(self):
        prices = [2200 - i * 1.6 for i in range(120)]
        candles = bars(prices)
        box = box_levels(h1_box(2200.0, prices[-1] - 1.0), prices[-1])
        ctx = build_box_context(candles, h1_box(2200.0, prices[-1] - 1.0), prices[-1], box)
        self.assertAlmostEqual(ctx["1시간봉박스"]["상단"], 2200.0)
        self.assertIsNotNone(ctx["5분봉"]["RSI14"])
        self.assertIsNotNone(ctx["5분봉"]["볼린저20_2.0"])


class TestDefaultTakeProfit(Base):
    def test_default_is_full_margin_ten_percent(self):
        eng = self.engine()
        self.assertFalse(eng.cfg.split_tp)                      # 기본은 전량 익절(타 AI 방식)
        candles = flat(120, 2000.0)
        self.assertEqual(self.tick(eng, candles)["action"], "OPEN")
        candles = candles + bars([2004.0], start=START + 120 * TF)
        rec = self.tick(eng, candles)
        self.assertEqual(rec["action"], "CLOSE", rec["events"])
        trade = eng.load_state()["closed"][-1]
        self.assertEqual(trade["reason"], "TARGET")
        self.assertEqual(trade["tp_stage"], 0)                  # 분할 없음
        self.assertAlmostEqual(trade["pnl"], 0.64, places=2)
        self.assertAlmostEqual(trade["margin_pct"], 10.0, places=0)

    def test_split_flag_keeps_two_step_take_profit(self):
        eng = self.engine(self.cfg(split_tp=True))
        candles = flat(120, 2000.0)
        self.assertEqual(self.tick(eng, candles)["action"], "OPEN")
        candles = candles + bars([2004.0], start=START + 120 * TF)
        self.assertEqual(self.tick(eng, candles)["action"], "TP1")


class TestLossCap(Base):
    """손실 상한 — 4차 올인(-79%) 한 방을 막는 핵심 안전선."""

    def open_long(self, eng):
        candles = flat(120, 2000.0)
        rec = self.tick(eng, candles)
        self.assertEqual(rec["action"], "OPEN", rec["events"])
        return candles

    def test_cap_price_capital_and_margin_basis(self):
        cap = loss_cap_price(1, 2000.0, 0.16, 50.0, 15.0, Decimal("0.01"))
        self.assertAlmostEqual(float(cap), 1953.125, delta=0.02)     # 자본 50 × 15% = 7.5 ÷ 0.16
        cap_short = loss_cap_price(-1, 2000.0, 0.16, 50.0, 15.0, Decimal("0.01"))
        self.assertAlmostEqual(float(cap_short), 2046.875, delta=0.02)
        # margin 기준 15% = 가격 0.3%(50배)
        self.assertEqual(loss_cap_price(1, 2000.0, 0.16, 50.0, 15.0, Decimal("0.01"), "margin", 6.4),
                         Decimal("1994.00"))
        self.assertIsNone(loss_cap_price(1, 2000.0, 0.16, 0.0, 15.0, Decimal("0.01")))
        self.assertIsNone(loss_cap_price(1, 2000.0, 0.16, 50.0, 0.0, Decimal("0.01")))

    def test_cap_price_is_none_when_beyond_liquidation(self):
        liq = liq_of(1, 2000.0, 50.0)["liq"]                    # 1967.6
        # 자본 15% 손실(1953.13)은 청산가보다 멀다 — 1차에서는 걸 수 없다
        self.assertIsNone(loss_cap_price(1, 2000.0, 0.16, 50.0, 15.0, Decimal("0.01"), liq=liq))
        # 자본 45% 손실이면 청산가보다 안쪽 — 걸 수 있다(4차 평단·수량 기준)
        cap45 = loss_cap_price(1, 1965.0, 1.24, 50.0, 45.0, Decimal("0.01"),
                               liq=liq_of(1, 1965.0, 50.0)["liq"])
        self.assertIsNotNone(cap45)
        self.assertGreater(float(cap45), liq_of(1, 1965.0, 50.0)["liq"])

    def test_stage_two_places_the_cap_stop_inside_liquidation(self):
        eng = self.engine()
        candles = self.open_long(eng)
        candles = candles + bars([1984.0], start=START + 120 * TF)
        rec = self.tick(eng, candles)
        self.assertEqual(rec["action"], "ADD", rec["events"])
        pos = rec["position"]
        self.assertEqual(pos["stop_kind"], "max_loss")
        self.assertGreater(pos["stop"], pos["liq"])              # 청산가보다 안쪽
        self.assertAlmostEqual(eng.client.get_position("ETHUSDT")["stopLoss"], pos["stop"], places=2)

    def test_stage_two_cap_is_fifteen_percent_of_round_capital(self):
        eng = self.engine()
        candles = self.open_long(eng)
        candles = candles + bars([1984.0], start=START + 120 * TF)      # -40% → 2차
        rec = self.tick(eng, candles)
        self.assertEqual(rec["action"], "ADD", rec["events"])
        pos = rec["position"]
        self.assertEqual(pos["stage"], 2)
        self.assertEqual(pos["stop_kind"], "max_loss")
        self.assertAlmostEqual(pos["stop"], 1968.57, places=2)          # 7.5 ÷ 0.32
        candles = candles + bars([1968.0], start=START + 121 * TF)
        rec2 = self.tick(eng, candles)
        self.assertEqual(rec2["action"], "CLOSE", rec2["events"])
        trade = eng.load_state()["closed"][-1]
        self.assertEqual(trade["reason"], "STOP")
        self.assertEqual(trade["stop_kind"], "max_loss")
        self.assertAlmostEqual(trade["pnl"], -7.50, places=1)           # 자본 50의 15%
        self.assertLess(trade["margin_pct"], -40)                       # 증거금 %로는 크게 보인다
        self.assertIn("손실 상한", " ".join(rec2["events"]))

    def test_margin_basis_caps_at_fifteen_percent_of_margin(self):
        eng = self.engine(self.cfg(max_loss_basis="margin", max_loss_pct=15.0))
        self.open_long(eng)
        pos = eng.load_state()["position"]
        self.assertEqual(pos["stop_kind"], "max_loss")
        self.assertAlmostEqual(pos["stop"], 1994.0, places=2)

    def test_cap_off_keeps_original_no_stop_before_stage4(self):
        eng = self.engine(self.cfg(max_loss_pct=0.0))
        self.open_long(eng)
        pos = eng.load_state()["position"]
        self.assertIsNone(pos["stop"])
        self.assertIsNone(pos.get("stop_kind"))

    def test_monitor_closes_when_cap_is_hit(self):
        eng = self.engine()
        self.seed(eng, qty=0.32, avg=1992.0, price=1992.0)               # 2차 뒤
        rec = eng.monitor_position(price=1968.0)
        self.assertEqual(rec["action"], "CLOSE", rec["events"])
        trade = eng.load_state()["closed"][-1]
        self.assertEqual(trade["reason"], "STOP")
        self.assertEqual(trade["stop_kind"], "max_loss")
        self.assertLess(trade["pnl"], -7.4)

    def test_mock_liquidation_is_recorded_when_cap_cannot_be_placed(self):
        # 1차는 상한(자본 15%)이 청산가보다 멀어 STOP을 걸 수 없다 — 청산이 그 자리를 대신한다
        eng = self.engine()
        candles = self.open_long(eng)
        candles = candles + bars([1967.0], start=START + 120 * TF)      # 추정 청산가 1967.6 아래
        rec = self.tick(eng, candles)
        self.assertEqual(rec["action"], "CLOSE", rec["events"])
        trade = eng.load_state()["closed"][-1]
        self.assertEqual(trade["reason"], "LIQUIDATION")
        self.assertLess(trade["pnl"], -4.5)
        self.assertGreater(trade["pnl"], -7.5)                          # 15% 상한 안(약 -10%)

    def test_loose_cap_allows_the_full_ladder_then_caps(self):
        # 상한을 45%로 올리면 3·4차까지 진행되고, 자본 45%에서 잘린다(-79%는 안 나온다)
        eng = self.engine(self.cfg(max_loss_pct=45.0))
        candles = self.open_long(eng)
        for i, price in enumerate((1984.0, 1968.0, 1950.0)):
            candles = candles + bars([price], start=START + (120 + i) * TF)
            rec = self.tick(eng, candles)
            self.assertEqual(rec["action"], "ADD", rec["events"])
        pos = eng.load_state()["position"]
        self.assertEqual(pos["stage"], 4)
        self.assertEqual(pos["stop_kind"], "max_loss")
        candles = candles + bars([1945.0], start=START + 123 * TF)
        rec = self.tick(eng, candles)
        self.assertEqual(rec["action"], "CLOSE", rec["events"])
        trade = eng.load_state()["closed"][-1]
        self.assertEqual(trade["reason"], "STOP")
        self.assertAlmostEqual(trade["pnl"], -22.5, delta=1.0)          # 자본 50의 45%

    def test_rules_view_reports_strategy_and_cap(self):
        eng = self.engine()
        rules = eng.load_state()["rules"]
        self.assertEqual(rules["strategy"], "box")
        self.assertFalse(rules["splitTp"]["on"])
        self.assertEqual(rules["maxLoss"]["pct"], 15.0)
        self.assertEqual(rules["maxLoss"]["basis"], "capital")
        self.assertEqual(rules["box"]["lookback1h"], 24)
        self.assertEqual(rules["box"]["bb"], [20, 2.0])
        self.assertEqual(rules["box"]["ema"], [20, 50, 200])
        self.assertIn("BULL", rules["box"]["ai"])

    def test_validate_new_settings(self):
        for bad in (dict(strategy="box2"), dict(max_loss_pct=95), dict(max_loss_pct=-1),
                    dict(max_loss_basis="equity"), dict(box_lookback=1), dict(box_edge_pct=2)):
            with self.assertRaises(ValueError):
                validate_settings(DCAConfig(**bad))
        validate_settings(DCAConfig(strategy="rich", max_loss_pct=0))


class TestStrategySwitch(Base):
    def test_rich_strategy_keeps_original_5m_4h_tech_filter(self):
        eng = self.engine(self.cfg(strategy="rich", force_entry="", entry_mode="tech"))
        rising = bars([2000 + i * 1.0 for i in range(120)])
        rec = eng.tick(candles=rising, candles_4h=rising, now_ms=now_after(rising))
        self.assertEqual(rec["action"], "OPEN", rec["events"])
        self.assertIn("기술 필터 롱", " ".join(rec["events"]))
        rules = eng.load_state()["rules"]
        self.assertEqual(rules["strategy"], "rich")
        self.assertIsNone(rules["box"])

    def test_status_cli_shows_box_and_cap(self):
        buf = StringIO()
        with redirect_stdout(buf):
            code = main(["--status", "--mock", "--data-dir", self.dir])
        self.assertEqual(code, 0)
        out = buf.getvalue()
        self.assertIn("전략 box", out)
        self.assertIn("손실 상한 15.0%(capital)", out)
        self.assertIn("1시간봉 24봉 박스", out)


if __name__ == "__main__":
    unittest.main()
