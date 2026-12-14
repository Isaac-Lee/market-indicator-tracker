"""성과 지표."""
from __future__ import annotations

import numpy as np
import pandas as pd


def equity_stats(eq: pd.Series) -> dict:
    eq = eq.dropna()
    if len(eq) < 2:
        return {}
    years = (eq.index[-1] - eq.index[0]).days / 365.25
    total = eq.iloc[-1] / eq.iloc[0] - 1
    cagr = (eq.iloc[-1] / eq.iloc[0]) ** (1 / years) - 1 if years > 0 else np.nan
    dd = eq / eq.cummax() - 1
    r = eq.pct_change().dropna()
    vol = r.std() * np.sqrt(252)
    sharpe = r.mean() / r.std() * np.sqrt(252) if r.std() > 0 else np.nan
    mdd = dd.min()
    # 고점에서 회복까지 가장 오래 걸린 기간(일)
    under = dd < 0
    longest, run_start = 0, None
    for t, u in under.items():
        if u and run_start is None:
            run_start = t
        elif not u and run_start is not None:
            longest = max(longest, (t - run_start).days)
            run_start = None
    if run_start is not None:
        longest = max(longest, (eq.index[-1] - run_start).days)
    return dict(total=total, cagr=cagr, mdd=mdd, vol=vol, sharpe=sharpe,
                calmar=(cagr / -mdd if mdd < 0 else np.nan), longest_dd_days=longest)


def trade_stats(tr: pd.DataFrame) -> dict:
    if tr is None or tr.empty:
        return dict(trades=0)
    r = tr["ret"]
    gains, losses = r[r > 0].sum(), -r[r < 0].sum()
    return dict(trades=len(tr), win_rate=(r > 0).mean(), avg_ret=r.mean(), med_ret=r.median(),
                avg_win=r[r > 0].mean(), avg_loss=r[r < 0].mean(),
                profit_factor=(gains / losses if losses > 0 else np.nan),
                avg_days=tr["days"].mean(), med_days=tr["days"].median(),
                best=r.max(), worst=r.min())


def yearly_returns(eq: pd.Series) -> pd.Series:
    y = eq.resample("YE").last()
    first = eq.iloc[0]
    prev = pd.concat([pd.Series([first], index=[eq.index[0]]), y.iloc[:-1]])
    return pd.Series(y.values / prev.values - 1, index=y.index.year)
