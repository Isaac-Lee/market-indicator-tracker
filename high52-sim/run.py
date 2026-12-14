#!/usr/bin/env python3
"""52주 신고가 매매 시뮬레이터 실행기.

예)
  # 코스피+코스닥 전 종목, 2012년부터, 매도 규칙 전부 비교 (FinanceDataReader 로 데이터 받기)
  python run.py --source fdr --start 2012-01-01 --out out/

  # 코스피만, 규칙 두 개만, 최대 10종목
  python run.py --source fdr --markets KOSPI --rules trail15,hold26 --max-positions 10

  # 직접 만든 규칙 (JSON)
  python run.py --source fdr --rule-json '{"name":"my","stop_loss":0.07,"trail":0.12}'

  # 이미 받은 csv 폴더로
  python run.py --source csv --csv-dir data/prices --benchmark-csv data/kospi.csv
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

from high52 import data, engine, metrics
from high52.engine import Config, SellRule
from high52.rules import RULES, BY_NAME
from high52.report import write_report


def parse():
    p = argparse.ArgumentParser(description="52주 신고가 매매 시뮬레이터")
    p.add_argument("--source", default="fdr", choices=["fdr", "pykrx", "csv"])
    p.add_argument("--csv-dir")
    p.add_argument("--cache-dir", default="cache")
    p.add_argument("--benchmark-csv")
    p.add_argument("--start", default="2012-01-01")
    p.add_argument("--end", default=pd.Timestamp.today().strftime("%Y-%m-%d"))
    p.add_argument("--markets", default="KOSPI,KOSDAQ")
    p.add_argument("--rules", default="all", help="쉼표로 구분한 규칙 이름 또는 all")
    p.add_argument("--rule-json", action="append", default=[], help="SellRule 필드를 담은 JSON")
    p.add_argument("--basis", default="high", choices=["high", "close"])
    p.add_argument("--entry", default="open", choices=["open", "close"])
    p.add_argument("--max-positions", type=int, default=20)
    p.add_argument("--rank", default="tv", choices=["tv", "tv_low", "strength", "random"])
    p.add_argument("--min-price", type=float, default=1000)
    p.add_argument("--min-tv", type=float, default=1e9, help="20일 평균 거래대금 하한(원)")
    p.add_argument("--fee", type=float, default=0.00015)
    p.add_argument("--slippage", type=float, default=0.001)
    p.add_argument("--initial", type=float, default=1e8)
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--out", default="out")
    return p.parse_args()


def main():
    a = parse()
    cfg = Config(start=a.start, end=a.end, basis=a.basis, entry=a.entry, min_price=a.min_price,
                 min_tv=a.min_tv, max_positions=a.max_positions, rank=a.rank, initial=a.initial,
                 fee=a.fee, slippage=a.slippage)
    rules = RULES if a.rules == "all" else [BY_NAME[n] for n in a.rules.split(",") if n]
    rules = list(rules) + [SellRule(**json.loads(s)) for s in a.rule_json]
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    t0 = time.time()
    uni, prices = data.load(a.source, a.start, a.end, a.cache_dir, tuple(a.markets.split(",")),
                            csv_dir=a.csv_dir, workers=a.workers)
    print(f"가격 데이터 {len(prices)}종목 준비 ({time.time() - t0:.0f}초)")
    calendar = engine.build_calendar(prices, a.start, a.end)
    stocks, cand = engine.find_candidates(prices, uni, cfg, calendar)
    print(f"매수 후보 {len(cand)}건, 신호가 나온 종목 {len(stocks)}개")

    bench = None
    try:
        bench = data.load_benchmark(a.source, a.start, a.end, a.cache_dir, a.benchmark_csv)
    except Exception as e:
        print(f"[warn] 비교 지수를 받지 못했습니다: {e}")

    results, curves, yearly = [], {}, {}
    for rule in rules:
        t1 = time.time()
        ev, cache = engine.run_events(stocks, cand, rule, cfg, calendar)
        eq, tr, pos = engine.run_portfolio(stocks, cand, rule, cfg, calendar, cache)
        row = {"name": rule.name, "label": rule.label, "rule": rule.to_dict()}
        row["portfolio"] = {**metrics.equity_stats(eq), **metrics.trade_stats(tr),
                            "avg_positions": float(pos.mean())}
        row["events"] = metrics.trade_stats(ev)
        if not ev.empty:
            row["events"]["reasons"] = ev["reason"].value_counts().to_dict()
        results.append(row)
        curves[rule.name] = eq
        yearly[rule.name] = metrics.yearly_returns(eq)
        tr.drop(columns=["xi"], errors="ignore").to_csv(out / f"trades_{rule.name}.csv", index=False)
        p = row["portfolio"]
        print(f"  {rule.name:18s} CAGR {p.get('cagr', np.nan):7.2%}  MDD {p.get('mdd', np.nan):7.2%}  "
              f"승률 {p.get('win_rate', np.nan):6.1%}  거래 {p.get('trades', 0):5d}  ({time.time() - t1:.0f}초)")

    eqdf = pd.DataFrame(curves)
    if bench is not None:
        b = bench.reindex(eqdf.index).ffill()
        eqdf["KOSPI"] = b / b.dropna().iloc[0] * cfg.initial
        yearly["KOSPI"] = metrics.yearly_returns(eqdf["KOSPI"].dropna())
        results.append({"name": "KOSPI", "label": "코스피 지수 보유(비교용)",
                        "portfolio": metrics.equity_stats(eqdf["KOSPI"].dropna())})
    eqdf.to_csv(out / "equity.csv")
    pd.DataFrame(yearly).to_csv(out / "yearly.csv")
    meta = {"config": cfg.__dict__, "source": a.source, "markets": a.markets,
            "stocks_with_prices": len(prices), "candidates": int(len(cand)),
            "calendar": [str(calendar[0]), str(calendar[-1])]}
    (out / "results.json").write_text(json.dumps({"meta": meta, "results": results},
                                                 ensure_ascii=False, indent=2, default=float))
    write_report(out / "report.html", meta, results, eqdf, pd.DataFrame(yearly))
    print(f"완료: {out/'report.html'} ({time.time() - t0:.0f}초)")


if __name__ == "__main__":
    main()
