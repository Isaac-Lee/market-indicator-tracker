"""데이터 점검: 받은 일봉이 수정주가인지, 이상한 하루 변동이 있는지 확인한다."""
import sys
from pathlib import Path
import numpy as np
import pandas as pd

cache = Path(sys.argv[1] if len(sys.argv) > 1 else "cache") / "prices"
out = Path(sys.argv[2] if len(sys.argv) > 2 else "out")

s = pd.read_csv(cache / "005930.csv", index_col=0, parse_dates=True)
print("삼성전자 2018-04-25~05-08 (50:1 분할 전후):")
print(s.loc["2018-04-25":"2018-05-08"].to_string())

big, rows = 0, []
for p in cache.glob("*.csv"):
    df = pd.read_csv(p, index_col=0, parse_dates=True)
    r = df["close"].pct_change()
    m = r[(r > 0.31) | (r < -0.31)]
    for d, v in m.items():
        rows.append((p.stem, d.date(), round(v, 3)))
print(f"하루 ±31% 넘는 변동(상하한가 밖): {len(rows)}건, 종목 {len({r[0] for r in rows})}개")
for r in sorted(rows, key=lambda x: x[2])[:15]:
    print("  ", r)
for r in sorted(rows, key=lambda x: -x[2])[:10]:
    print("  ", r)

t = pd.read_csv(out / "trades_hold4.csv", dtype={"code": str})
print("hold4 거래 수익률 분포:", t["ret"].describe().round(3).to_dict())
print(t.sort_values("ret").head(15)[["code", "entry_date", "exit_date", "entry_px", "exit_px", "ret", "reason"]].to_string())
print(t.sort_values("ret").tail(5)[["code", "entry_date", "exit_date", "entry_px", "exit_px", "ret", "reason"]].to_string())
