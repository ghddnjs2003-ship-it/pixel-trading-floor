"""킬스위치 + 진입 전 리스크 계산 — 실전 자동매매가 스스로 멈춰야 하는 조건과, 주문 크기를 정하기 전에
반드시 통과해야 하는 두 가지 검사(변동성 비중·청산까지 거리)를 한 곳에 모은 것.

왜 필요한가
- 룰 엔진(backend/strategy.py)은 신호를 낸다. 그러나 신호가 맞아도 계좌가 크게 다치면
  그날의 판단력·자본이 남지 않는다. 그래서 '무엇을 사고팔지'와 분리된 '오늘은 아예 하지 않는다'를 둔다.

감시하는 것
1) 일일 최대 손실 — 오늘 실현 손익이 계좌의 daily_loss_pct%를 넘으면 당일 중단
2) 연속 손절     — 연속 max_consecutive_losses번 손절하면 당일 중단
3) 일일 거래 수   — max_daily_trades를 넘으면 당일 중단(과매매 방지)
4) 급변 감지     — 최근 봉들이 volatility_pause_atr_pct% 넘게 움직이면 cooldown_minutes 동안 일시 중단
5) 수동 정지     — 사용자가 멈추면 직접 풀기 전까지 진입 금지

진입 전 계산(2026-12-03 추가 — 코인 가이드북 ⑦㉔·쇼츠 '청산까지 거리')
- size_scale()      : ATR%가 최근 20봉 중앙값의 1.5배면 위험 절반, 2배면 진입하지 않는다
- liquidation_guard(): 손절보다 청산가가 가까우면(= 예산을 다 잃기 전에 계좌가 사라지면) 진입하지 않는다
  한도는 env(RISK_MIN_LIQ_GAP_MULT·RISK_MIN_LIQ_GAP_PCT·RISK_MMR)로 고정할 수 있다.

상태
- state_path(기본 backend/state/killswitch.json)에 남긴다. 날짜가 바뀌면(KST 기준) 자동 초기화.
- 파일이 없거나 깨졌으면 새 상태로 시작하고 그 사실을 status()에 남긴다(조용히 초기화하지 않음).

이 모듈은 주문을 내지 않는다. 진입 가능 여부(allow_entry)만 답한다.
"""

import json
import os
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from statistics import median
from typing import Dict, Optional, Sequence

KST = timezone(timedelta(hours=9))


@dataclass
class KillSwitchRules:
    daily_loss_pct: float = 3.0            # 오늘 손실이 계좌의 3%면 중단
    max_consecutive_losses: int = 3        # 3연속 손절이면 중단
    max_daily_trades: int = 20             # 하루 20회 초과 중단
    volatility_pause_atr_pct: float = 2.5  # 최근 봉 ATR이 가격의 2.5%를 넘으면
    cooldown_minutes: int = 30             # 30분 쉼
    min_equity_pct: float = 90.0           # 시작 자본의 90% 아래로 내려가면 무기한 중단(사람 확인 필요)

    def to_dict(self) -> Dict:
        return asdict(self)


def _now() -> datetime:
    return datetime.now(KST)


class KillSwitch:
    def __init__(self, rules: Optional[KillSwitchRules] = None,
                 state_path: Optional[str] = None, now=None):
        self.rules = rules or KillSwitchRules()
        self.state_path = state_path
        self._now = now or _now
        self.note = ""            # _load가 남기는 안내를 덮어쓰지 않도록 먼저 초기화한다
        self.state = self._load()

    # ------------------------------------------------------------------ 상태

    def _blank(self) -> Dict:
        return {
            "date": self._now().date().isoformat(),
            "start_equity": None,
            "equity": None,
            "realized_pnl": 0.0,
            "trades": 0,
            "wins": 0,
            "losses": 0,
            "consecutive_losses": 0,
            "tripped": False,
            "trip_reason": "",
            "tripped_until": None,
            "manual_stop": False,
            "last_update": self._now().isoformat(timespec="seconds"),
        }

    def _load(self) -> Dict:
        state = self._blank()
        if not self.state_path or not os.path.isfile(self.state_path):
            return state
        try:
            with open(self.state_path, encoding="utf-8") as fh:
                saved = json.load(fh)
            if isinstance(saved, dict):
                state.update({k: v for k, v in saved.items() if k in state})
            else:
                self.note = "상태 파일 형식이 달라 새로 시작했습니다"
        except (OSError, json.JSONDecodeError):
            self.note = "상태 파일을 읽지 못해 새로 시작했습니다"
        return state

    def save(self) -> None:
        self.state["last_update"] = self._now().isoformat(timespec="seconds")
        if not self.state_path:
            return
        os.makedirs(os.path.dirname(os.path.abspath(self.state_path)), exist_ok=True)
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.state, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, self.state_path)

    def _roll_if_new_day(self) -> None:
        today = self._now().date().isoformat()
        if self.state.get("date") != today:
            keep = {k: self.state.get(k) for k in ("manual_stop", "start_equity")}
            self.state = self._blank()
            if keep.get("manual_stop"):
                self.state["manual_stop"] = True
            if keep.get("equity") is not None:
                self.state["start_equity"] = keep.get("equity")
                self.state["equity"] = keep.get("equity")
            self.save()

    # ------------------------------------------------------------------ 이벤트

    def start_day(self, equity: float) -> None:
        """그날 첫 체크. 그날의 시작 자본을 기록한다(없을 때만)."""
        self._roll_if_new_day()
        self.state["equity"] = equity
        if self.state.get("start_equity") is None:
            self.state["start_equity"] = equity
        self.save()

    def record_trade(self, pnl: float, equity: Optional[float] = None) -> Dict:
        """청산 1건 반영. 손실이면 연속 손절 수가 늘고, 규칙을 넘으면 그 자리에서 멈춘다."""
        self._roll_if_new_day()
        self.state["trades"] += 1
        self.state["realized_pnl"] = round(self.state["realized_pnl"] + pnl, 2)
        if equity is not None:
            self.state["equity"] = equity
        if pnl < 0:
            self.state["losses"] += 1
            self.state["consecutive_losses"] += 1
        elif pnl > 0:
            self.state["wins"] += 1
            self.state["consecutive_losses"] = 0

        r = self.rules
        if r.max_consecutive_losses and self.state["consecutive_losses"] >= r.max_consecutive_losses:
            self.trip(f"연속 {self.state['consecutive_losses']}회 손절")
        elif r.max_daily_trades and self.state["trades"] >= r.max_daily_trades:
            self.trip(f"당일 거래 {self.state['trades']}회 도달")
        else:
            loss_pct = self._loss_pct()
            if r.daily_loss_pct and loss_pct is not None and loss_pct >= r.daily_loss_pct:
                self.trip(f"당일 손실 {loss_pct:.2f}% (기준 {r.daily_loss_pct}%)")
            elif r.min_equity_pct and self.state.get("start_equity") and self.state.get("equity"):
                keep = self.state["equity"] / self.state["start_equity"] * 100
                if keep <= r.min_equity_pct:
                    self.trip(f"자본 {keep:.1f}%까지 하락 — 사람 확인 전까지 중단")
        self.save()
        return self.status()

    def _loss_pct(self) -> Optional[float]:
        start = self.state.get("start_equity")
        if not start:
            return None
        return max(0.0, -self.state["realized_pnl"] / start * 100)

    def trip(self, reason: str, minutes: Optional[int] = None) -> None:
        self.state["tripped"] = True
        self.state["trip_reason"] = reason
        until = self._now() + timedelta(minutes=minutes if minutes is not None else self.rules.cooldown_minutes)
        self.state["tripped_until"] = until.isoformat(timespec="seconds")

    def check_volatility(self, atr: Optional[float], price: Optional[float]) -> bool:
        """급변 감지 — ATR/가격이 기준을 넘으면 일시 중단. 넘으면 True."""
        r = self.rules
        if not atr or not price or price <= 0 or not r.volatility_pause_atr_pct:
            return False
        pct = atr / price * 100
        if pct >= r.volatility_pause_atr_pct:
            self.trip(f"급변 — ATR {pct:.2f}% (기준 {r.volatility_pause_atr_pct}%)", minutes=r.cooldown_minutes)
            self.save()
            return True
        return False

    def manual_stop(self, on: bool = True, reason: str = "사용자 정지") -> Dict:
        self.state["manual_stop"] = bool(on)
        if on:
            self.state["trip_reason"] = reason
            self.state["tripped"] = True
            self.state["tripped_until"] = None      # 직접 풀기 전까지
        else:
            self.state["tripped"] = False
            self.state["trip_reason"] = ""
            self.state["tripped_until"] = None
        self.save()
        return self.status()

    def reset(self) -> Dict:
        """사람이 확인하고 다시 켤 때. 그날의 손실·연속 손절만 지운다(수동 정지는 유지)."""
        keep_manual = self.state.get("manual_stop", False)
        equity = self.state.get("equity")
        self.state = self._blank()
        self.state["manual_stop"] = keep_manual
        if equity is not None:
            self.state["start_equity"] = equity
            self.state["equity"] = equity
        self.save()
        return self.status()

    # ------------------------------------------------------------------ 판단

    def allow_entry(self) -> Dict:
        """지금 진입해도 되는가 — (ok, 사유, 남은 시간)."""
        self._roll_if_new_day()
        if self.state.get("manual_stop"):
            return {"ok": False, "reason": "수동 정지 중", "until": None}
        if self.state.get("tripped"):
            until = self.state.get("tripped_until")
            if until:
                try:
                    until_dt = datetime.fromisoformat(until)
                except ValueError:
                    until_dt = None
                if until_dt and self._now() < until_dt:
                    left = int((until_dt - self._now()).total_seconds() // 60)
                    return {"ok": False, "reason": self.state.get("trip_reason", "중단"), "until": until,
                            "minutes_left": max(1, left)}
                self.state["tripped"] = False
                self.state["trip_reason"] = ""
                self.state["tripped_until"] = None
                self.state["consecutive_losses"] = 0
                self.save()
            else:
                return {"ok": False, "reason": self.state.get("trip_reason", "중단"), "until": None}
        return {"ok": True, "reason": "정상", "until": None}

    def status(self) -> Dict:
        return {
            "rules": self.rules.to_dict(),
            "state": dict(self.state),
            "loss_pct": None if self._loss_pct() is None else round(self._loss_pct(), 2),
            "entry": self.allow_entry(),
            "note": self.note,
        }


# ---------------------------------------------------------------------- 변동성 비중

SIZING_HALF_AT = 1.5          # ATR%가 중앙값의 1.5배면 위험을 절반으로
SIZING_SKIP_AT = 2.0          # 2배면 진입하지 않는다
SIZING_MIN_BARS = 3           # 중앙값을 낼 최소 표본


def atr_pct_list(atr: Sequence[Optional[float]],
                 closes: Sequence[Optional[float]]) -> list:
    """ATR 시리즈와 종가 시리즈 → ATR%(=ATR/종가×100). 값이 모자란 자리는 None."""
    out = []
    for a, c in zip(atr or [], closes or []):
        out.append(round(float(a) / float(c) * 100, 4) if a and c else None)
    return out


def median_atr_pct(values: Sequence[Optional[float]], span: int = 20) -> Optional[float]:
    """최근 span봉 ATR%의 중앙값 — 한 봉의 튐에 흔들리지 않는 '평소 변동성' 기준."""
    vals = [float(v) for v in (values or [])[-int(span):] if v is not None]
    if len(vals) < SIZING_MIN_BARS:
        return None
    return round(median(vals), 4)


def size_scale(atr_pct: Optional[float], ref_pct: Optional[float], *,
               half_at: float = SIZING_HALF_AT, skip_at: float = SIZING_SKIP_AT) -> Dict:
    """변동성 기반 포지션 스케일 — (계수, 진입금지, 사유).

    같은 신호라도 평소보다 변동성이 크면 손절이 노이즈에 맞으므로 위험을 줄인다.
    - ATR% < 기준 × half_at      → 1.0 (그대로)
    - half_at 이상 ~ skip_at 미만 → 0.5 (위험 절반)
    - skip_at 이상               → 0.0 · blocked=True (진입하지 않는다)
    기준이 없으면(표본 부족) 1.0으로 두되 사유에 남긴다 — 지어내지 않는다.
    """
    if atr_pct is None or ref_pct is None or float(ref_pct) <= 0:
        return {"scale": 1.0, "blocked": False, "ratio": None,
                "reason": "변동성 기준을 낼 수 없어 기본 비중"}
    ratio = round(float(atr_pct) / float(ref_pct), 2)
    if ratio >= skip_at:
        return {"scale": 0.0, "blocked": True, "ratio": ratio,
                "reason": f"ATR% {float(atr_pct):.3f}가 평소({float(ref_pct):.3f})의 {ratio:g}배 — "
                          f"{skip_at:g}배 이상이라 진입하지 않음"}
    if ratio >= half_at:
        return {"scale": 0.5, "blocked": False, "ratio": ratio,
                "reason": f"ATR% {ratio:g}배(평소 {float(ref_pct):.3f}) — 위험 절반"}
    return {"scale": 1.0, "blocked": False, "ratio": ratio,
            "reason": f"ATR% {ratio:g}배 — 기본 비중"}


# ---------------------------------------------------------------------- 청산까지 거리

def _env_float(name: str, default: float) -> float:
    try:
        raw = os.getenv(name)
        return float(raw) if raw not in (None, "") else float(default)
    except (TypeError, ValueError):
        return float(default)


def liquidation_price(entry: float, side: str, leverage: float,
                      mmr: Optional[float] = None) -> Optional[float]:
    """격리 마진 청산가 근사 — 롱 entry×(1−1/레버리지+유지증거금률), 숏 entry×(1+1/레버리지−유지증거금률).

    거래소의 정확한 공식(수수료·단계별 유지증거금)과는 다르므로 **보수적 근사**로만 쓴다.
    """
    try:
        entry_f, lev = float(entry), float(leverage)
    except (TypeError, ValueError):
        return None
    if entry_f <= 0 or lev < 1:
        return None
    rate = _env_float("RISK_MMR", 0.005) if mmr is None else float(mmr)
    side_u = str(side or "").upper()
    if side_u in ("LONG", "BUY"):
        return entry_f * (1 - 1.0 / lev + rate)
    if side_u in ("SHORT", "SELL"):
        return entry_f * (1 + 1.0 / lev - rate)
    return None


def liquidation_guard(entry: float, side: str, stop: float, *, leverage: float,
                      mmr: Optional[float] = None, min_gap_mult: Optional[float] = None,
                      min_gap_pct: Optional[float] = None, atr: Optional[float] = None) -> Dict:
    """진입 전 '청산가까지 거리' 검사.

    손절이 먼저 닿는 구조인지 본다. 손절 거리와 청산 거리가 너무 가까우면(기본 1.5배 미만)
    작은 변동 한 번에 손절 대신 **청산**으로 끝나므로 진입하지 않는다.
    한도는 env로 고정: RISK_MIN_LIQ_GAP_MULT(기본 1.5) · RISK_MIN_LIQ_GAP_PCT(기본 1.0%) · RISK_MMR(0.005).
    """
    mult = _env_float("RISK_MIN_LIQ_GAP_MULT", 1.5) if min_gap_mult is None else float(min_gap_mult)
    gap_min = _env_float("RISK_MIN_LIQ_GAP_PCT", 1.0) if min_gap_pct is None else float(min_gap_pct)
    side_u = str(side or "").upper()
    side_n = "LONG" if side_u in ("LONG", "BUY") else ("SHORT" if side_u in ("SHORT", "SELL") else None)
    base = {"ok": False, "side": side_n, "leverage": leverage, "liq_price": None,
            "stop_distance_pct": None, "liq_distance_pct": None, "gap_pct": None,
            "gap_atr": None, "min_gap_mult": mult, "min_gap_pct": gap_min, "reason": ""}
    if side_n is None:
        return {**base, "reason": "방향을 알 수 없음"}
    try:
        entry_f, stop_f = float(entry), float(stop)
    except (TypeError, ValueError):
        return {**base, "reason": "진입가·손절가가 숫자가 아님"}
    if entry_f <= 0 or stop_f <= 0:
        return {**base, "reason": "진입가·손절가가 0 이하"}
    if (side_n == "LONG" and stop_f >= entry_f) or (side_n == "SHORT" and stop_f <= entry_f):
        return {**base, "reason": "손절가가 진입가 반대편이 아님"}
    liq = liquidation_price(entry_f, side_n, leverage, mmr)
    if liq is None or liq <= 0:
        return {**base, "reason": "청산가를 계산할 수 없음"}
    stop_pct = abs(entry_f - stop_f) / entry_f * 100
    liq_pct = abs(entry_f - liq) / entry_f * 100
    gap_pct = liq_pct - stop_pct
    out = {**base, "liq_price": round(liq, 2), "stop_distance_pct": round(stop_pct, 3),
           "liq_distance_pct": round(liq_pct, 3), "gap_pct": round(gap_pct, 3)}
    if atr and float(atr) > 0:
        out["gap_atr"] = round(abs(liq - stop_f) / float(atr), 2)
    if gap_pct <= 0 or liq_pct < stop_pct * mult:
        return {**out, "reason": f"청산가 {liq:,.1f}가 손절({stop_pct:.2f}%)의 {mult:g}배 안"
                                 f"(청산 {liq_pct:.2f}%) — 변동 한 번에 청산될 수 있어 진입하지 않음"}
    if gap_pct < gap_min:
        return {**out, "reason": f"손절과 청산가 사이가 {gap_pct:.2f}%뿐(최소 {gap_min:g}%) — 진입하지 않음"}
    return {**out, "ok": True, "reason": f"청산가까지 {liq_pct:.2f}% (손절 {stop_pct:.2f}%의 {liq_pct / stop_pct:.1f}배)"}
