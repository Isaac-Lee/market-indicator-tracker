import numpy as np
import pandas as pd
import pytest

from high52 import engine
from high52.engine import Config, SellRule


def make(prices, start="2020-01-06", vol=1e7, drop_dates=()):
    """prices: 종가 리스트. 시가=전날 종가와 같게, 고가=max(o,c), 저가=min(o,c)."""
    idx = pd.bdate_range(start, periods=len(prices))
    c = np.array(prices, float)
    o = np.r_[c[0], c[:-1]]
    df = pd.DataFrame({"open": o, "high": np.maximum(o, c), "low": np.minimum(o, c), "close": c,
                       "volume": vol}, index=idx)
    return df.drop(index=pd.to_datetime(list(drop_dates)), errors="ignore")


def setup(df, cfg=None, code="000010"):
    cfg = cfg or Config(start="2020-01-01", end="2030-01-01", min_tv=0, slippage=0, fee=0, tax=0)
    prices = {code: df}
    uni = pd.DataFrame({"code": [code], "name": ["x"], "market": ["KOSPI"]})
    cal = engine.build_calendar(prices, cfg.start, cfg.end)
    stocks, cand = engine.find_candidates(prices, uni, cfg, cal)
    return cfg, cal, stocks, cand


def base(n=260, px=10000):
    return [px] * n


def test_signal_buys_next_week_first_open():
    p = base() + [10000, 10000, 11000, 11000, 11000, 11500, 11600]   # 신호: 3번째 날
    df = make(p)
    sig_day = df.index[262]
    cfg, cal, stocks, cand = setup(df)
    assert len(cand) >= 1
    first = cand.iloc[0]
    assert pd.Timestamp(first.signal_date) == sig_day
    ed = pd.Timestamp(first.entry_date)
    assert ed.weekday() == 0 and ed > sig_day and (ed - sig_day).days <= 7


def test_holiday_monday_moves_to_next_trading_day():
    p = base() + [10000] * 2 + [11000] + [11000] * 10
    df = make(p)
    sig_day = df.index[262]
    monday = sig_day + pd.offsets.Week(weekday=0)
    df2 = df.drop(index=[monday])
    cfg, cal, stocks, cand = setup(df2)
    ed = pd.Timestamp(cand.iloc[0].entry_date)
    assert ed == monday + pd.Timedelta(days=1)


def test_no_lookahead_in_signal():
    # 신호 이후 가격을 바꿔도 매수일·매수 후보는 같아야 한다.
    p1 = base() + [10000, 10000, 11000, 11000, 11000] + [12000] * 10
    p2 = base() + [10000, 10000, 11000, 11000, 11000] + [5000] * 10
    _, _, _, c1 = setup(make(p1))
    _, _, _, c2 = setup(make(p2))
    assert c1.iloc[0].entry_date == c2.iloc[0].entry_date
    assert c1.iloc[0].j == c2.iloc[0].j


def test_stop_loss_sells_next_open():
    p = base() + [10000, 10000, 11000, 11000, 11000] + [11000] * 3 + [9800, 9000, 9500, 9500]
    df = make(p)
    cfg, cal, stocks, cand = setup(df)
    st = stocks["000010"]
    j = int(cand.iloc[0].j)
    rule = SellRule("sl", stop_loss=0.08)
    xi, xpx, reason, when = engine.compute_exit(st, j, rule, cfg, cal[-1])
    entry = st.o[j]
    k = next(i for i in range(j, len(st.c)) if st.c[i] <= entry * 0.92)
    assert reason == "stop_loss" and xi == k + 1 and xpx == st.o[k + 1] and when == "open"


def test_hold_weeks_exit_on_first_day_of_week_n():
    p = base() + [10000, 10000, 11000, 11000, 11000] + [11000] * 60
    df = make(p)
    cfg, cal, stocks, cand = setup(df)
    st = stocks["000010"]
    j = int(cand.iloc[0].j)
    xi, xpx, reason, when = engine.compute_exit(st, j, SellRule("h4", hold_weeks=4), cfg, cal[-1])
    assert reason == "hold_weeks"
    assert pd.Timestamp(st.dates[xi]) == pd.Timestamp(st.dates[j]) + pd.Timedelta(weeks=4)


def test_trailing_stop():
    up = [11000 + 200 * i for i in range(10)]          # 최고 종가 12800
    p = base() + [10000, 10000, 11000, 11000, 11000] + up + [12000, 11500, 10800, 10500, 10500]
    df = make(p)
    cfg, cal, stocks, cand = setup(df)
    st = stocks["000010"]
    j = int(cand.iloc[0].j)
    xi, xpx, reason, _ = engine.compute_exit(st, j, SellRule("t", trail=0.15), cfg, cal[-1])
    peak = max(st.c[j:xi])
    assert reason == "trail" and st.c[xi - 1] <= peak * 0.85
    assert all(st.c[k] > max(st.c[j:k + 1]) * 0.85 for k in range(j, xi - 1))


def test_portfolio_matches_single_trade():
    p = base() + [10000, 10000, 11000, 11000, 11000] + [11000] * 3 + [9800, 9000, 9500, 9500, 9500]
    df = make(p)
    cfg, cal, stocks, cand = setup(df)
    cfg.max_positions = 1
    rule = SellRule("sl", stop_loss=0.08)
    ev, cache = engine.run_events(stocks, cand, rule, cfg, cal)
    eq, tr, pos = engine.run_portfolio(stocks, cand, rule, cfg, cal, cache)
    t = ev.iloc[0]
    sh = tr.iloc[0]["shares"]
    expect = cfg.initial - sh * t.buy_cost + sh * t.sell_net
    assert eq.iloc[-1] == pytest.approx(expect)


def test_costs_reduce_return():
    p = base() + [10000, 10000, 11000, 11000, 11000] + [11000] * 30
    df = make(p)
    cfg = Config(start="2020-01-01", end="2030-01-01", min_tv=0)
    cfg, cal, stocks, cand = setup(df, cfg)
    ev, _ = engine.run_events(stocks, cand, SellRule("h4", hold_weeks=4), cfg, cal)
    assert ev.iloc[0].ret < 0     # 가격이 그대로면 비용만큼 손해


def test_week_key_monday():
    d = np.array(["2026-12-14", "2026-12-18", "2026-12-20", "2026-12-21"], dtype="datetime64[D]")
    assert list(engine.week_key(d).astype(str)) == ["2026-12-14", "2026-12-14", "2026-12-14", "2026-12-21"]


def test_atr_stop_uses_entry_atr():
    # 가격이 매일 1%씩 흔들리다 신고가 -> 매수 후 크게 하락
    base_p = [10000 + (100 if i % 2 else -100) for i in range(260)]
    p = base_p + [10500, 10600, 10700, 10800, 10900, 11000, 10000, 9000, 8000, 8000, 8000, 8000]
    df = make(p)
    cfg, cal, stocks, cand = setup(df)
    rule = SellRule("a", atr_stop=2)
    r = cand.iloc[0]
    st = stocks[r.code]
    xi, px, why, when = engine.compute_exit(st, r.j, rule, cfg, cal[-1])
    assert why == "atr_stop"
    entry = st.o[r.j]
    k = xi - 1
    assert st.c[k] <= entry - 2 * st.atr[r.j - 1]
    assert all(st.c[i] > entry - 2 * st.atr[r.j - 1] for i in range(r.j, k))


def test_regime_filter_and_exit():
    p = base() + [10000, 10000, 11000, 11000, 11000] + [11500] * 30
    df = make(p)
    cfg = Config(start="2020-01-01", end="2030-01-01", min_tv=0, slippage=0, fee=0, tax=0, regime="kospi")
    prices = {"000010": df}
    uni = pd.DataFrame({"code": ["000010"], "name": ["x"], "market": ["KOSPI"]})
    cal = engine.build_calendar(prices, cfg.start, cfg.end)
    off = pd.Series(False, index=df.index)
    _, cand = engine.find_candidates(prices, uni, cfg, cal, regime=off)
    assert len(cand) == 0                      # 국면이 꺼져 있으면 사지 않는다
    reg = pd.Series(True, index=df.index)
    reg.iloc[275:] = False
    stocks, cand = engine.find_candidates(prices, uni, cfg, cal, regime=reg)
    r = cand.iloc[0]
    xi, _, why, _ = engine.compute_exit(stocks[r.code], r.j, SellRule("r", regime_exit=True), cfg, cal[-1])
    assert why == "regime_exit" and xi == 276  # 국면이 꺼진 날 종가 확인 -> 다음 날 시가


def test_invvol_sizing_is_smaller_for_volatile_stock():
    p = base() + [10000, 10000, 11000, 11000, 11000, 11500, 11600, 11700]
    df = make(p)
    cfg, cal, stocks, cand = setup(df)
    cand = cand.assign(vol60=0.6)
    rule = SellRule("h", hold_weeks=1)
    eq1, tr1, _ = engine.run_portfolio(stocks, cand, rule, cfg, cal)
    cfg2 = Config(**{**cfg.__dict__, "sizing": "invvol", "vol_target": 0.3})
    eq2, tr2, _ = engine.run_portfolio(stocks, cand, rule, cfg2, cal)
    assert tr2.iloc[0]["shares"] == pytest.approx(tr1.iloc[0]["shares"] / 2, abs=1)
