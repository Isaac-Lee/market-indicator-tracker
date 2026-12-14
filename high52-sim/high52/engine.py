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
    # ---- 2차: 퀀트 기법 (기본값은 모두 끔)
    regime: str = "none"           # 'none' | 'kospi' | 'ew' : 이 지수가 regime_ma 일선 위일 때만 새로 산다
    regime_ma: int = 200
    max_ret20: float | None = None # 신호일까지 20일 수익률이 이보다 크면 제외(단기 과열)
    max_vol: float | None = None   # 60일 연율 변동성이 이보다 크면 제외
    min_tv120: float | None = None # 120일 평균 거래대금 하한(규모 대용)
    sizing: str = "equal"          # 'equal' | 'invvol' : 변동성에 반비례해 비중을 줄인다
    vol_target: float = 0.30       # invvol 일 때 한 종목의 목표 연율 변동성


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
    atr_stop: float | None = None      # 매수가 - k x ATR20 아래로 마감하면 매도 (ATR 은 매수 전날 값)
    atr_trail: float | None = None     # 보유 중 최고 종가 - k x ATR20 아래로 마감하면 매도
    regime_exit: bool | None = None    # 국면 지수가 기준선 아래로 마감하면 매도 (Config.regime 필요)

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
    __slots__ = ("code", "market", "dates", "wk", "o", "h", "l", "c", "ma_cache", "last_date", "atr", "reg")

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
        pc = np.r_[np.nan, self.c[:-1]]
        tr = np.nanmax(np.vstack([self.h - self.l, np.abs(self.h - pc), np.abs(self.l - pc)]), axis=0)
        self.atr = pd.Series(tr).rolling(20).mean().to_numpy()
        self.reg = None   # 국면 지수가 기준선 위면 True (그날 종가 기준)

    def ma(self, n):
        if n not in self.ma_cache:
            self.ma_cache[n] = pd.Series(self.c).rolling(n).mean().to_numpy()
        return self.ma_cache[n]


def build_calendar(prices: dict, start, end) -> np.ndarray:
    allx = np.unique(np.concatenate([df.index.values.astype("datetime64[D]") for df in prices.values()]))
    s, e = np.datetime64(pd.Timestamp(start).date()), np.datetime64(pd.Timestamp(end).date())
    return allx[(allx >= s) & (allx <= e)]


def regime_series(index_close: pd.Series, n: int) -> pd.Series:
    """지수 종가가 n일 이동평균 위면 True. 그날 종가가 나온 뒤에 알 수 있는 값이다."""
    return (index_close > index_close.rolling(n).mean())


def ew_index(prices: dict, min_price=1000.0, min_tv=1e9) -> pd.Series:
    """거래대금 조건을 넘는 종목들의 일간 수익률을 같은 비중으로 평균 낸 지수(중소형주 체감 지수)."""
    rets = []
    for df in prices.values():
        c = df["close"].astype(float)
        tv = (c * df["volume"].astype(float)).rolling(20).mean()
        ok = ((c.shift(1) >= min_price) & (tv.shift(1) >= min_tv))
        r = c.pct_change().where(ok).clip(-0.3, 0.3)
        rets.append(r.rename(None))
    m = pd.concat(rets, axis=1).mean(axis=1, skipna=True).fillna(0)
    return (1 + m).cumprod()


def find_candidates(prices: dict, universe: pd.DataFrame, cfg: Config, calendar: np.ndarray,
                    regime: pd.Series | None = None):
    """신호 주마다 매수 후보 (종목, 매수일 인덱스, 순위 값)를 만든다.
    regime 을 주면 종목마다 그날의 국면 값을 붙이고(regime_exit 용), 매수일 전 거래일 국면이
    False 인 후보는 cfg.regime 이 켜져 있을 때 뺀다."""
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
        if regime is not None:
            st.reg = regime.reindex(pd.to_datetime(st.dates)).ffill().fillna(False).to_numpy(bool)
        ref = st.h if cfg.basis == "high" else st.c
        prior = pd.Series(ref).rolling(cfg.lookback, min_periods=cfg.lookback).max().shift(1).to_numpy()
        cs = pd.Series(st.c)
        tvs = pd.Series(st.c * df["volume"].to_numpy(float))
        tv20 = tvs.rolling(20).mean().to_numpy()
        tv120 = tvs.rolling(120).mean().to_numpy()
        lr = np.log(cs).diff()
        vol60 = (lr.rolling(60).std() * np.sqrt(252)).to_numpy()
        ret20 = (cs / cs.shift(20) - 1).to_numpy()
        mom = (cs.shift(21) / cs.shift(252) - 1).to_numpy()            # 12-1개월 모멘텀
        # 정보 이산성(Da, Gurun, Warachka 2014): 작을수록 꾸준히 오른 종목
        sg = np.sign(lr)
        pos_, neg_ = (sg > 0).rolling(252).mean(), (sg < 0).rolling(252).mean()
        fid = (np.sign(cs / cs.shift(252) - 1) * (neg_ - pos_)).to_numpy()
        with np.errstate(invalid="ignore"):
            sig = (ref > prior) & (st.c >= cfg.min_price) & (tv20 >= cfg.min_tv)
            if cfg.max_ret20 is not None:
                sig &= ret20 <= cfg.max_ret20
            if cfg.max_vol is not None:
                sig &= vol60 <= cfg.max_vol
            if cfg.min_tv120 is not None:
                sig &= tv120 >= cfg.min_tv120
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
            rows.append((ed, code, j, tv20[i], ref[i] / prior[i] - 1.0, st.dates[i],
                         vol60[i], ret20[i], mom[i], fid[i], tv120[i]))
    cand = pd.DataFrame(rows, columns=["entry_date", "code", "j", "tv20", "strength", "signal_date",
                                       "vol60", "ret20", "mom", "fid", "tv120"])
    s, e = np.datetime64(pd.Timestamp(cfg.start).date()), np.datetime64(pd.Timestamp(cfg.end).date())
    cand = cand[(cand["entry_date"] >= s) & (cand["entry_date"] <= e)]
    if regime is not None and cfg.regime != "none":
        ok = regime.astype(float).shift(1)
        flag = ok.reindex(pd.to_datetime(cand["entry_date"]), method="ffill").fillna(0).to_numpy() > 0
        cand = cand[flag]
    return stocks, rank_candidates(cand.reset_index(drop=True), cfg)


def rank_candidates(cand: pd.DataFrame, cfg: Config) -> pd.DataFrame:
    """자리가 모자랄 때 먼저 살 순서.
    tv: 거래대금 큰 순 / tv_low: 거래대금 작은 순 / strength: 돌파 폭 큰 순 / random: 무작위(cfg.seed)"""
    cand = cand.copy()
    cand["random"] = np.random.default_rng(cfg.seed).random(len(cand))
    if "mom" in cand and len(cand):
        g = cand.groupby("entry_date")
        # 종합 점수: 같은 매수일 후보 안에서 모멘텀은 클수록, 변동성과 정보 이산성은 작을수록 좋게
        cand["score"] = (g["mom"].rank(pct=True) + g["vol60"].rank(pct=True, ascending=False)
                         + g["fid"].rank(pct=True, ascending=False))
    key, asc = {"tv": ("tv20", False), "tv_low": ("tv20", True), "strength": ("strength", False),
                "random": ("random", True), "mom": ("mom", False), "lowvol": ("vol60", True),
                "fip": ("fid", True), "score": ("score", False), "size": ("tv120", False)}[cfg.rank]
    return cand.sort_values(["entry_date", key], ascending=[True, asc]).reset_index(drop=True)


def market_filter(cand: pd.DataFrame, bench_close: pd.Series, n: int) -> pd.DataFrame:
    """참고용: 매수일 전 거래일에 지수 종가가 n일 이동평균 위인 후보만 남긴다."""
    ok = (bench_close > bench_close.rolling(n).mean()).astype(float).shift(1)
    flag = ok.reindex(pd.to_datetime(cand["entry_date"]), method="ffill").fillna(0).to_numpy() > 0
    return cand[flag].reset_index(drop=True)


# ------------------------------------------------------------------ 매도 시점
REASON_ORDER = ["stop_loss", "atr_stop", "trail", "atr_trail", "regime_exit", "ma", "stall_weeks",
                "take_profit", "hold_weeks"]


def compute_exit(st: Stock, j: int, rule: SellRule, cfg: Config, end_date: np.datetime64):
    """매수 인덱스 j 의 매도 인덱스·가격·이유를 정한다. 종가 확인 → 다음 날 시가 매도."""
    entry_px = st.o[j] if cfg.entry == "open" else st.c[j]
    first = j if cfg.entry == "open" else j + 1     # 종가에 샀으면 그날 종가로는 판단하지 않음
    n = len(st.c)
    last_ok = np.searchsorted(st.dates, end_date, side="right") - 1  # 백테스트 종료일까지만
    chunk = 260
    a = first
    runmax_prev, last_high_prev = entry_px, st.dates[j]
    atr0 = st.atr[j - 1] if j >= 1 else np.nan
    need_max = rule.trail is not None or rule.stall_weeks is not None or rule.atr_trail is not None
    while a <= last_ok:
        b = min(a + chunk, last_ok + 1)
        cs = st.c[a:b]
        conds = {}
        if rule.stop_loss is not None:
            conds["stop_loss"] = cs <= entry_px * (1 - rule.stop_loss)
        if rule.take_profit is not None:
            conds["take_profit"] = cs >= entry_px * (1 + rule.take_profit)
        if rule.atr_stop is not None and np.isfinite(atr0):
            conds["atr_stop"] = cs <= entry_px - rule.atr_stop * atr0
        if rule.regime_exit and st.reg is not None:
            conds["regime_exit"] = ~st.reg[a:b]
        if need_max:
            runmax = np.maximum.accumulate(np.maximum(cs, runmax_prev))
            if rule.atr_trail is not None and np.isfinite(atr0):
                conds["atr_trail"] = cs <= runmax - rule.atr_trail * atr0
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
            if need_max:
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
            target0 = equity_prev / cfg.max_positions
            for r in g.itertuples(index=False):
                target = target0
                if cfg.sizing == "invvol":
                    v = getattr(r, "vol60", np.nan)
                    if np.isfinite(v) and v > 0:
                        target = target0 * min(1.0, cfg.vol_target / v)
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
