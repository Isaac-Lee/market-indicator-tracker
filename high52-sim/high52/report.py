"""실행 결과를 한 장짜리 HTML 로 쓴다 (외부 파일 없이 열림)."""
from __future__ import annotations

import html
import math

import numpy as np
import pandas as pd

PALETTE = ["#2563eb", "#dc2626", "#16a34a", "#9333ea", "#ea580c", "#0891b2", "#be185d",
           "#4d7c0f", "#7c3aed", "#b45309", "#0f766e", "#e11d48", "#1d4ed8", "#65a30d", "#c026d3"]


def _pct(x, d=1):
    return "-" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x * 100:.{d}f}%"


def _num(x, d=2):
    return "-" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x:.{d}f}"


def _svg(eqdf: pd.DataFrame, w=900, h=360):
    df = eqdf.resample("W").last().dropna(how="all")
    lg = np.log10(df.clip(lower=1))
    lo, hi = np.nanmin(lg.values), np.nanmax(lg.values)
    xs = np.linspace(50, w - 10, len(df))
    def y(v):
        return h - 30 - (v - lo) / (hi - lo + 1e-9) * (h - 50)
    parts = [f'<svg viewBox="0 0 {w} {h}" width="100%" role="img">']
    for k in range(int(math.floor(lo)), int(math.ceil(hi)) + 1):
        for m in (1, 2, 5):
            v = k + math.log10(m)
            if lo <= v <= hi:
                parts.append(f'<line x1="50" x2="{w-10}" y1="{y(v):.1f}" y2="{y(v):.1f}" stroke="#ddd"/>'
                             f'<text x="46" y="{y(v)+4:.1f}" font-size="10" text-anchor="end">{10**v/1e8:.1f}억</text>')
    years = df.index.year
    for i in range(1, len(df)):
        if years[i] != years[i - 1]:
            parts.append(f'<text x="{xs[i]:.1f}" y="{h-12}" font-size="10" text-anchor="middle">{years[i]}</text>')
    for i, col in enumerate(df.columns):
        color = "#111" if col == "KOSPI" else PALETTE[i % len(PALETTE)]
        dash = ' stroke-dasharray="5 3"' if col == "KOSPI" else ""
        pts = " ".join(f"{xs[t]:.1f},{y(v):.1f}" for t, v in enumerate(lg[col]) if not np.isnan(v))
        parts.append(f'<polyline fill="none" stroke="{color}" stroke-width="1.4"{dash} points="{pts}">'
                     f'<title>{html.escape(col)}</title></polyline>')
    parts.append("</svg>")
    legend = " ".join(
        f'<span style="color:{"#111" if c == "KOSPI" else PALETTE[i % len(PALETTE)]}">■ {html.escape(c)}</span>'
        for i, c in enumerate(df.columns))
    return "".join(parts) + f'<div class="legend">{legend}</div>'


def write_report(path, meta, results, eqdf, yearly):
    rows = []
    for r in results:
        p, e = r.get("portfolio", {}), r.get("events", {})
        rows.append(
            f"<tr><td>{html.escape(r['name'])}</td><td>{html.escape(r.get('label', ''))}</td>"
            f"<td>{_pct(p.get('cagr'))}</td><td>{_pct(p.get('cagr_p10'))} ~ {_pct(p.get('cagr_p90'))}</td><td>{_pct(p.get('mdd'))}</td><td>{_num(p.get('sharpe'))}</td>"
            f"<td>{_num(p.get('calmar'))}</td><td>{_pct(p.get('win_rate'))}</td><td>{_pct(p.get('avg_ret'), 2)}</td>"
            f"<td>{_num(p.get('avg_days'), 0)}</td><td>{p.get('trades', '-')}</td>"
            f"<td>{_pct(e.get('avg_ret'), 2)}</td><td>{_pct(e.get('win_rate'))}</td><td>{e.get('trades', '-')}</td></tr>")
    yt = yearly.copy()
    yhead = "".join(f"<th>{html.escape(str(c))}</th>" for c in yt.columns)
    ybody = "".join(
        "<tr><td>" + str(idx) + "</td>" + "".join(f"<td>{_pct(v)}</td>" for v in row) + "</tr>"
        for idx, row in yt.iterrows())
    cfg = meta["config"]
    doc = f"""<!doctype html><html lang="ko"><meta charset="utf-8">
<title>52주 신고가 매매 시뮬레이션 결과</title>
<style>body{{font-family:system-ui,sans-serif;margin:24px;color:#111}}table{{border-collapse:collapse;font-size:13px}}
td,th{{border:1px solid #ddd;padding:4px 8px;text-align:right}}td:nth-child(2),td:first-child{{text-align:left}}
.legend{{font-size:12px;line-height:1.8}}.legend span{{margin-right:10px}}</style>
<h1>52주 신고가 매매 시뮬레이션 결과</h1>
<p>기간 {meta['calendar'][0]} ~ {meta['calendar'][1]} · 데이터 {meta['source']} · 시장 {meta['markets']} ·
가격 받은 종목 {meta['stocks_with_prices']}개 · 매수 후보 {meta['candidates']}건</p>
<p>신고가 기준 {cfg['basis']} · 매수 {cfg['entry']} · 최대 {cfg['max_positions']}종목 · 순위 {cfg['rank']} ·
최소 주가 {cfg['min_price']:,.0f}원 · 20일 평균 거래대금 {cfg['min_tv']/1e8:,.0f}억원 이상 ·
수수료 {cfg['fee']*100:.3f}% · 슬리피지 {cfg['slippage']*100:.2f}% · 거래세 연도별</p>
<h2>자산 곡선(로그 축)</h2>{_svg(eqdf)}
<h2>규칙별 성과</h2>
<table><tr><th>이름</th><th>규칙</th><th>연복리(중앙값)</th><th>연복리 범위(하위~상위 10%)</th><th>MDD</th><th>샤프</th><th>칼마</th><th>승률</th>
<th>평균 수익</th><th>평균 보유일</th><th>거래 수</th><th>신호 전체 평균 수익</th><th>신호 전체 승률</th><th>신호 거래 수</th></tr>
{''.join(rows)}</table>
<h2>연도별 수익률</h2><table><tr><th>연도</th>{yhead}</tr>{ybody}</table>
</html>"""
    with open(path, "w", encoding="utf-8") as f:
        f.write(doc)
