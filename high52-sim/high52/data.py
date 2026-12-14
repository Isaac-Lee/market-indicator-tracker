"""가격 데이터 불러오기.

세 가지 출처를 지원한다.
- fdr   : FinanceDataReader (종목 목록은 KRX, 일봉은 네이버). 설치만 하면 된다.
          현재 상장 종목만 받으므로 생존 편향이 남는다.
- pykrx : KRX 정보데이터시스템. KRX_ID / KRX_PW 환경 변수가 필요하다.
          연도별 시점의 상장 종목을 모으므로 상장폐지 종목도 들어간다.
- csv   : 폴더에 {code}.csv (date,open,high,low,close,volume) 와
          universe.csv (code,name,market) 를 넣어 두면 그대로 읽는다.

어떤 출처든 결과는 같은 모양이다.
    prices : dict[code] -> DataFrame(index=DatetimeIndex, columns=open,high,low,close,volume)
    universe : DataFrame(columns=code,name,market)
받은 데이터는 cache_dir 에 csv 로 저장해 두고 다음 실행 때 다시 쓴다.
"""
from __future__ import annotations

import os
import concurrent.futures as cf
from pathlib import Path

import pandas as pd

COLS = ["open", "high", "low", "close", "volume"]


def _is_common_stock(code: str, name: str) -> bool:
    # 우선주(코드 끝자리가 0이 아님), 스팩, 리츠는 뺀다.
    if not code.isdigit() or code[-1] != "0":
        return False
    for word in ("스팩", "리츠"):
        if word in str(name):
            return False
    return True


def _clean(df: pd.DataFrame) -> pd.DataFrame:
    df = df.rename(columns=str.lower)
    df = df[[c for c in COLS if c in df.columns]].copy()
    df.index = pd.to_datetime(df.index)
    df = df.sort_index()
    df = df[~df.index.duplicated(keep="last")]
    # 거래정지일처럼 시가가 0으로 찍힌 날은 거래가 없던 날로 본다.
    df = df[(df["open"] > 0) & (df["close"] > 0)]
    return df.astype(float)


# ---------------------------------------------------------------- universe
def universe_fdr(markets=("KOSPI", "KOSDAQ"), include_delisted=True) -> pd.DataFrame:
    import FinanceDataReader as fdr

    rows = []
    try:
        cur = fdr.StockListing("KRX")
        cur = cur.rename(columns={"Code": "code", "Name": "name", "Market": "market"})
        rows.append(cur[["code", "name", "market"]])
    except Exception as e:  # KRX 사이트가 로그인을 요구하면 KIND 상장법인 목록으로 대신한다.
        print(f"[warn] KRX 종목 목록 실패({e}), KIND 목록으로 대신합니다")
        rows.append(universe_kind(markets))
    if include_delisted:
        try:
            dl = fdr.StockListing("KRX-DELISTING")
            dl = dl.rename(columns={"Symbol": "code", "Name": "name", "Market": "market"})
            rows.append(dl[["code", "name", "market"]])
        except Exception as e:  # 목록을 못 받아도 현재 상장 종목으로 계속한다.
            print(f"[warn] 상장폐지 목록을 받지 못했습니다: {e}")
    u = pd.concat(rows).drop_duplicates("code")
    u = u[u["market"].isin(markets)]
    u = u[[_is_common_stock(c, n) for c, n in zip(u["code"], u["name"])]]
    return u.reset_index(drop=True)


def universe_kind(markets=("KOSPI", "KOSDAQ")) -> pd.DataFrame:
    """KRX KIND 상장법인 목록(현재 상장 종목)."""
    import io
    import requests

    kind = {"KOSPI": "stockMkt", "KOSDAQ": "kosdaqMkt"}
    out = []
    for m in markets:
        url = f"https://kind.krx.co.kr/corpgeneral/corpList.do?method=download&marketType={kind[m]}"
        r = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
        r.encoding = "euc-kr"
        t = pd.read_html(io.StringIO(r.text))[0]
        out.append(pd.DataFrame({"code": t["종목코드"].astype(str).str.zfill(6), "name": t["회사명"], "market": m}))
    return pd.concat(out, ignore_index=True)


def universe_pykrx(start: str, end: str, markets=("KOSPI", "KOSDAQ")) -> pd.DataFrame:
    from pykrx import stock

    seen = {}
    for d in pd.date_range(start, end, freq="QS"):
        day = stock.get_nearest_business_day_in_a_week(d.strftime("%Y%m%d"))
        for m in markets:
            for code in stock.get_market_ticker_list(day, market=m):
                if code not in seen:
                    seen[code] = (stock.get_market_ticker_name(code), m)
    u = pd.DataFrame([(c, n, m) for c, (n, m) in seen.items()], columns=["code", "name", "market"])
    u = u[[_is_common_stock(c, n) for c, n in zip(u["code"], u["name"])]]
    return u.reset_index(drop=True)


# ---------------------------------------------------------------- prices
def _fetch_fdr(code, start, end):
    import FinanceDataReader as fdr

    return fdr.DataReader(code, start, end)


def _fetch_pykrx(code, start, end):
    from pykrx import stock

    df = stock.get_market_ohlcv(start.replace("-", ""), end.replace("-", ""), code, adjusted=True)
    return df.rename(columns={"시가": "open", "고가": "high", "저가": "low", "종가": "close", "거래량": "volume"})


def load_prices(source: str, universe: pd.DataFrame, start: str, end: str,
                cache_dir: str | Path, workers: int = 8, refresh: bool = False) -> dict:
    cache = Path(cache_dir) / "prices"
    cache.mkdir(parents=True, exist_ok=True)
    fetch = {"fdr": _fetch_fdr, "pykrx": _fetch_pykrx}.get(source)

    def one(code):
        path = cache / f"{code}.csv"
        if path.exists() and not refresh:
            df = pd.read_csv(path, index_col=0, parse_dates=True)
        elif fetch is None:
            return code, None
        else:
            try:
                df = fetch(code, start, end)
            except Exception as e:
                print(f"[warn] {code} 가격을 받지 못했습니다: {e}")
                return code, None
            if df is None or df.empty:
                return code, None
            df = _clean(df)
            df.to_csv(path)
        df = df.loc[start:end]
        return code, (df if len(df) else None)

    out = {}
    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        for i, (code, df) in enumerate(ex.map(one, universe["code"])):
            if df is not None:
                out[code] = df
            if (i + 1) % 200 == 0:
                print(f"  {i + 1}/{len(universe)} 종목 처리")
    return out


def load_csv_dir(folder: str | Path, start: str, end: str):
    folder = Path(folder)
    uni_path = folder / "universe.csv"
    if uni_path.exists():
        u = pd.read_csv(uni_path, dtype={"code": str})
    else:
        codes = [p.stem for p in folder.glob("*.csv")]
        u = pd.DataFrame({"code": codes, "name": codes, "market": "KOSPI"})
    prices = {}
    for code in u["code"]:
        p = folder / f"{code}.csv"
        if p.exists():
            df = _clean(pd.read_csv(p, index_col=0, parse_dates=True)).loc[start:end]
            if len(df):
                prices[code] = df
    return u[u["code"].isin(prices)].reset_index(drop=True), prices


def load_benchmark(source: str, start: str, end: str, cache_dir, csv_path: str | None = None):
    """비교 기준 지수(기본: 코스피). csv_path 를 주면 그 파일을 쓴다."""
    path = Path(csv_path) if csv_path else Path(cache_dir) / "benchmark_KS11.csv"
    df = pd.read_csv(path, index_col=0, parse_dates=True) if path.exists() else None
    # 국면 필터는 시작일보다 앞선 200일치가 필요하다. 캐시가 짧으면 2000년부터 다시 받는다.
    if df is None or (not csv_path and df.index.min() > pd.Timestamp(start) + pd.Timedelta(days=10)):
        import FinanceDataReader as fdr

        df = fdr.DataReader("KS11", "2000-01-01", end)
        df = _clean(df)
        df.to_csv(path)
    df = _clean(df)
    return df.loc[start:end, "close"]


def load(source: str, start: str, end: str, cache_dir: str | Path, markets=("KOSPI", "KOSDAQ"),
         csv_dir: str | None = None, workers: int = 8):
    if source == "csv":
        u, prices = load_csv_dir(csv_dir, "1990-01-01", end)
        u = u[u["market"].isin(markets)].reset_index(drop=True)
        return u, {c: prices[c] for c in u["code"]}
    # 신고가 판정에 1년치 과거가 필요하므로 시작일보다 400일 앞에서부터 받는다.
    fetch_start = (pd.Timestamp(start) - pd.Timedelta(days=400)).strftime("%Y-%m-%d")
    if source == "fdr":
        u = universe_fdr(markets)
    elif source == "pykrx":
        if not (os.environ.get("KRX_ID") and os.environ.get("KRX_PW")):
            raise SystemExit("pykrx 출처는 KRX_ID, KRX_PW 환경 변수가 필요합니다.")
        u = universe_pykrx(fetch_start, end, markets)
    else:
        raise SystemExit(f"모르는 출처: {source}")
    Path(cache_dir).mkdir(parents=True, exist_ok=True)
    u.to_csv(Path(cache_dir) / "universe.csv", index=False)
    print(f"종목 {len(u)}개 가격을 받습니다 ({source})")
    prices = load_prices(source, u, fetch_start, end, cache_dir, workers)
    u = u[u["code"].isin(prices)].reset_index(drop=True)
    return u, prices
