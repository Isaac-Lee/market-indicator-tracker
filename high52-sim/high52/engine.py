"""52주 신고가 매수 + 매도 규칙 백테스트 엔진.

매수 규칙
    어떤 주(월~금)에 하루라도 52주 신고가를 기록한 종목을, 그다음 주 첫 거래일(보통 월요일)
    시가(기본) 또는 종가에 산다. 신호는 그 주 금요일 장 마감까지 알 수 있는 정보만 쓴다.

    52주 신고가 판정: 당일 고가(basis='high') 또는 종가(basis='close')가
    직전 lookback(기본 250) 거래일의 최고치를 넘으면 신고가로 본다.
    직전 250 거래일이 다 차지 않은 신규 상장 종목은 판정하지 않는다.

매도 규칙
    SellRule 의 조건들을 매일 종가로 확인하고, 하나라도 걸리면 다음 거래일 시가에 판다.
    (장중 손절 주문을 가정하지 않는다. 그래서 갭 하락이 나면 손절선보다 더 잃을 수 있다.)

두 가지 결과를 낸다.
    1) 신호 전체 통계(event): 자금 제약 없이 모든 신호를 한 번씩 거래했다고 보고 계산.
       같은 종목은 앞 거래가 끝나기 전에는 다시 사지 않는다.
    2) 포트폴리오(portfolio): 최대 보유 종목 수만큼 자금을 나눠 담는 실제 운용 흉내.
       자리가 모자라면 rank 기준(기본: 20일 평균 거래대금)이 큰 종목부터 산다.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, asdict

import numpy as np
import pandas as pd

WEEK = np.timedelta64(7, "D")


# ------------------------------------------------------------------ 설정
@dataclass
class Config:
    start: str = "2012-01-01"
    end: str = "2026-12-31"
    basis: str = "high"            # 'high' | 'close' : 신고가 판정 기준
    lookback: int = 250            # 52주 = 약 250 거래일
    entry: str = "open"            # 'open' | 'close' : 다음 주 첫 거래일 시가 또는 종가
    min_price: float = 1000.0      # 신호일 종가가 이보다 싼 종목 제외(원)
    min_tv: float = 1e9            # 신호일 기준 20일 평균 거래대금 하한(원)
    max_positions: int = 20
    rank: str = "tv"               # 'tv' | 'tv_low' | 'strength' | 'random'
    initial: float = 100_000_000.0
    fee: float = 0.00015           # 매수·매도 각각의 증권사 수수료
    slippage: float = 0.001        # 매수·매도 각각 체결가 불리 가정
    tax: float | None = None       # None 이면 연도별 증권거래세(농특세 포함) 일정표 사용
    seed: int = 0                  # rank='random' 일 때 고르는 순서의 시드
    market_ma: int | None = None   # 참고용 매수 조건: 코스피가 n일선 위일 때만 매수(None 이면 끔)


@dataclass
class SellRule:
    name: str
    label: str = ""
    stop_loss: float | None = None     # 매수가 대비 -x 이하로 마감하면 매도 (0.08 = -8%)
    take_profit: float | None = None   # 매수가 대비 +x 이상으로 마감하면 매도
    trail: float | None = None         # 보유 중 최고 종가 대비 -x 이하로 마감하면 매도
    ma: int | None = None              # 종가가 n일 이동평균 아래로 마감하면 매도
    hold_weeks: int | None = None      # 매수 주로부터 n주 뒤 첫 거래일 시가에 매도
    stall_weeks: int | None = None     # 보유 중 최고 종가를 n주 동안 새로 쓰지 못하면 매도

    def to_dict(self):
        return {k: v for k, v in asdict(self).items() if v is not None}


def tax_rate(date: pd.Timestamp) -> float:
    """매도 시 증권거래세(농특세 포함). 코스피·코스닥 합산 세율을 같은 값으로 둔다."""
    y = date.year
    if date < pd.Timestamp("2019-05-30"):
        return 0.0030
    if y <= 2020:
        return 0.0025
    if y <= 2022:
        return 0.0023
    if y == 2023:
        return 0.0020
    if y == 2024:
        return 0.0018
    if y == 2025:
        return 0.0015
    return 0.0020  # 2026년부터 0.20%로 다시 올림(세법 개정 기준)


def week_key(dates: np.ndarray) -> np.ndarray:
    """날짜를 그 주 월요일 날짜로 바꾼다."""
    d = dates.astype("datetime64[D]")
    # 1970-01-01 은 목요일이다. 월요일 기준 요일 번호 = (days + 3) % 7
    dow = (d.astype("int64") + 3) % 7
    return d - dow.astype("timedelta64[D]")


# ------------------------------------------------------------------ 종목별 준비
class Stock:
    __slots__ = ("code", "market", "dates", "wk", "o", "h", "l", "c", "ma_cache", "last_date")

    def __init__(self, code, market, df: pd.DataFrame):
        self.code = code
        self.market = market
        self.dates = df.index.values.astype("datetime64[D]")
        self.wk = week_key(self.dates)
        self.o = df["open"].to_numpy(float)
        self.h = df["high"].to_numpy(float)
        self.l = df["low"].to_numpy(float)
        self.c = df["close"].to_numpy(float)
        self.ma_cache = {}
        self.last_date = self.dates[-1]

    def ma(self, n):
        if n not in self.ma_cache:
            self.ma_cache[n] = pd.Series(self.c).rolling(n).mean().to_numpy()
        return self.ma_cache[n]


def build_calendar(prices: dict, start, end) -> np.ndarray:
    allx = np.unique(np.concatenate([df.index.values.astype("datetime64[D]") for df in prices.values()]))
    s, e = np.datetime64(pd.Timestamp(start).date()), np.datetime64(pd.Timestamp(end).date())
    return allx[(allx >= s) & (allx <= e)]


def find_candidates(prices: dict, universe: pd.DataFrame, cfg: Config, calendar: np.ndarray):
    """신호 주마다 매수 후보 (종목, 매수일 인덱스, 순위 값)를 만든다."""
    market = dict(zip(universe["code"], universe["market"]))
    cal_wk = week_key(calendar)
    # 각 주(월요일 키) -> 다음 주 첫 거래일
    uniq_wk, first_idx = np.unique(cal_wk, return_index=True)
    next_first = {uniq_wk[i]: calendar[first_idx[i + 1]] for i in range(len(uniq_wk) - 1)}

    stocks, rows = {}, []
    for code, df in prices.items():
        if code not in market or len(df) <= cfg.lookback + 1:
            continue
        st = Stock(code, market.get(code, "KOSPI"), df)
        ref = st.h if cfg.basis == "high" else st.c
        prior = pd.Series(ref).rolling(cfg.lookback, min_periods=cfg.lookback).max().shift(1).to_numpy()
        tv20 = pd.Series(st.c * df["volume"].to_numpy(float)).rolling(20).mean().to_numpy()
        with np.errstate(invalid="ignore"):
            sig = (ref > prior) & (st.c >= cfg.min_price) & (tv20 >= cfg.min_tv)
        idx = np.nonzero(sig)[0]
        if not len(idx):
            continue
        stocks[code] = st
        pos_by_date = {d: i for i, d in enumerate(st.dates)}
        last_in_week = {}
        for i in idx:  # 같은 주에 여러 번 나오면 마지막 신호일 값을 쓴다
            last_in_week[st.wk[i]] = i
        for wk, i in last_in_week.items():
            ed = next_first.get(wk)
            if ed is None:
                continue
            j = pos_by_date.get(ed)
            if j is None:  # 그 날 거래정지 등으로 시세가 없으면 사지 않는다
                continue
            rows.append((ed, code, j, tv20[i], ref[i] / prior[i] - 1.0, st.dates[i]))
    cand = pd.DataFrame(rows, columns=["entry_date", "code", "j", "tv20", "strength", "signal_date"])
    s, e = np.datetime64(pd.Timestamp(cfg.start).date()), np.datetime64(pd.Timestamp(cfg.end).date())
    cand = cand[(cand["entry_date"] >= s) & (cand["entry_date"] <= e)]
    return stocks, rank_candidates(cand, cfg)


def rank_candidates(cand: pd.DataFrame, cfg: Config) -> pd.DataFrame:
    """자리가 모자랄 때 먼저 살 순서.
    tv: 거래대금 큰 순 / tv_low: 거래대금 작은 순 / strength: 돌파 폭 큰 순 / random: 무작위(cfg.seed)"""
    cand = cand.copy()
    cand["random"] = np.random.default_rng(cfg.seed).random(len(cand))
    key, asc = {"tv": ("tv20", False), "tv_low": ("tv20", True), "strength": ("strength", False),
                "random": ("random", True)}[cfg.rank]
    return cand.sort_values(["entry_date", key], ascending=[True, asc]).reset_index(drop=True)


def market_filter(cand: pd.DataFrame, bench_close: pd.Series, n: int) -> pd.DataFrame:
    """참고용: 매수일 전 거래일에 지수 종가가 n일 이동평균 위인 후보만 남긴다."""
    ok = (bench_close > bench_close.rolling(n).mean()).astype(float).shift(1)
    flag = ok.reindex(pd.to_datetime(cand["entry_date"]), method="ffill").fillna(0).to_numpy() > 0
    return cand[flag].reset_index(drop=True)


# ------------------------------------------------------------------ 매도 시점
REASON_ORDER = ["stop_loss", "trail", "ma", "stall_weeks", "take_profit", "hold_weeks"]


def compute_exit(st: Stock, j: int, rule: SellRule, cfg: Config, end_date: np.datetime64):
    """매수 인덱스 j 의 매도 인덱스·가격·이유를 정한다. 종가 확인 → 다음 날 시가 매도."""
    entry_px = st.o[j] if cfg.entry == "open" else st.c[j]
    first = j if cfg.entry == "open" else j + 1     # 종가에 샀으면 그날 종가로는 판단하지 않음
    n = len(st.c)
    last_ok = np.searchsorted(st.dates, end_date, side="right") - 1  # 백테스트 종료일까지만
    chunk = 260
    a = first
    runmax_prev, last_high_prev = entry_px, st.dates[j]
    while a <= last_ok:
        b = min(a + chunk, last_ok + 1)
        cs = st.c[a:b]
        conds = {}
        if rule.stop_loss is not None:
            conds["stop_loss"] = cs <= entry_px * (1 - rule.stop_loss)
        if rule.take_profit is not None:
            conds["take_profit"] = cs >= entry_px * (1 + rule.take_profit)
        if rule.trail is not None or rule.stall_weeks is not None:
            runmax = np.maximum.accumulate(np.maximum(cs, runmax_prev))
            if rule.trail is not None:
                conds["trail"] = cs <= runmax * (1 - rule.trail)
            if rule.stall_weeks is not None:
                is_new = cs >= runmax
                hd = np.where(is_new, st.dates[a:b], np.datetime64("1900-01-01"))
                hd = np.maximum.accumulate(np.maximum(hd, last_high_prev))
                conds["stall_weeks"] = (st.dates[a:b] - hd) >= rule.stall_weeks * WEEK
        if rule.ma is not None:
            m = st.ma(rule.ma)[a:b]
            with np.errstate(invalid="ignore"):
                conds["ma"] = cs < m
        if rule.hold_weeks is not None:
            nxt = np.concatenate([st.wk[a + 1:b + 1], [np.datetime64("2262-01-01")]])[: b - a]
            conds["hold_weeks"] = nxt >= st.wk[j] + rule.hold_weeks * WEEK
        if conds:
            trig = np.zeros(b - a, bool)
            for v in conds.values():
                trig |= v
            hit = np.nonzero(trig)[0]
            if len(hit):
                k = hit[0]
                reason = next(r for r in REASON_ORDER if r in conds and conds[r][k])
                xi = a + k + 1
                if xi > last_ok:       # 종료일(또는 마지막 거래일) 다음 시가가 없으면 그날 종가로 정리
                    why = "delisted" if st.last_date < end_date - np.timedelta64(10, "D") else "open"
                    return last_ok, st.c[last_ok], why, "close"
                return xi, st.o[xi], reason, "open"
            if rule.trail is not None or rule.stall_weeks is not None:
                runmax_prev = runmax[-1]
            if rule.stall_weeks is not None:
                last_high_prev = hd[-1]
        a = b
    xi = max(last_ok, j)
    reason = "delisted" if st.last_date < end_date - np.timedelta64(10, "D") else "open"
    return xi, st.c[xi], reason, "close"


# ------------------------------------------------------------------ 거래 기록
def _costs(cfg, price, side, date, market):
    if side == "buy":
        return price * (1 + cfg.slippage) * (1 + cfg.fee)
    tax = cfg.tax if cfg.tax is not None else tax_rate(pd.Timestamp(date))
    return price * (1 - cfg.slippage) * (1 - cfg.fee - tax)


def _trade(st, j, rule, cfg, end_date, cache):
    key = (st.code, j)
    if key not in cache:
        xi, xpx, reason, when = compute_exit(st, j, rule, cfg, end_date)
        entry_px = st.o[j] if cfg.entry == "open" else st.c[j]
        buy = _costs(cfg, entry_px, "buy", st.dates[j], st.market)
        sell = _costs(cfg, xpx, "sell", st.dates[xi], st.market)
        cache[key] = dict(code=st.code, entry_date=st.dates[j], exit_date=st.dates[xi],
                          entry_px=entry_px, exit_px=xpx, buy_cost=buy, sell_net=sell,
                          ret=sell / buy - 1.0, reason=reason, exit_when=when,
                          days=int((st.dates[xi] - st.dates[j]).astype(int)), xi=xi)
    return cache[key]


def run_events(stocks, cand, rule, cfg, calendar):
    end_date = calendar[-1]
    cache, out, busy_until = {}, [], {}
    for r in cand.itertuples(index=False):
        if r.code in busy_until and r.entry_date < busy_until[r.code]:
            continue
        t = _trade(stocks[r.code], r.j, rule, cfg, end_date, cache)
        busy_until[r.code] = t["exit_date"]
        out.append(t)
    return pd.DataFrame(out), cache


def run_portfolio(stocks, cand, rule, cfg, calendar, cache=None):
    end_date = calendar[-1]
    cache = {} if cache is None else cache
    by_day = {d: g for d, g in cand.groupby("entry_date", sort=False)}
    cash, equity_prev = cfg.initial, cfg.initial
    held = {}          # code -> (shares, trade)
    pending_close = []
    equity, npos, trades = [], [], []
    close_ptr = {}     # code -> 마지막으로 확인한 인덱스

    def last_close(st, d):
        i = close_ptr.get(st.code, 0)
        while i + 1 < len(st.dates) and st.dates[i + 1] <= d:
            i += 1
        close_ptr[st.code] = i
        return st.c[i]

    for d in calendar:
        # 1) 시가 매도
        for code in [c for c, (_, t) in held.items() if t["exit_date"] == d and t["exit_when"] == "open"]:
            sh, t = held.pop(code)
            cash += sh * t["sell_net"]
            trades.append({**t, "shares": sh})
        # 2) 매수
        g = by_day.get(d)
        if g is not None:
            target = equity_prev / cfg.max_positions
            for r in g.itertuples(index=False):
                if len(held) >= cfg.max_positions:
                    break
                if r.code in held:
                    continue
                t = _trade(stocks[r.code], r.j, rule, cfg, end_date, cache)
                sh = math.floor(min(target, cash) / t["buy_cost"])
                if sh < 1:
                    continue
                cash -= sh * t["buy_cost"]
                held[r.code] = (sh, t)
                close_ptr.pop(r.code, None)
        # 3) 종가 평가와 종가 매도(상장폐지·종료일)
        mv = 0.0
        for code, (sh, t) in list(held.items()):
            st = stocks[code]
            if t["exit_date"] == d and t["exit_when"] == "close":
                held.pop(code)
                cash += sh * t["sell_net"]
                trades.append({**t, "shares": sh})
                continue
            mv += sh * last_close(st, d)
        equity_prev = cash + mv
        equity.append(equity_prev)
        npos.append(len(held))
    eq = pd.Series(equity, index=pd.to_datetime(calendar), name=rule.name)
    pos = pd.Series(npos, index=eq.index)
    return eq, pd.DataFrame(trades), pos
