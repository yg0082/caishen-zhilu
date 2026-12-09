#!/usr/bin/env python3
"""Build today's daily bars from the Sina quote snapshot (hq.sinajs.cn).

Fallback ONLY (2026-12-01): East Money's push2/push2his quote servers are
rate-limiting this IP all day (kline 16/16 fail at midday, 57/57 fail in the
evening; AKShare Push2RateLimitError, cooldown must not be disturbed). Sina
is an independent source carrying the same real market data for today:
open/prev_close/price/high/low/volume/amount, dated 2026-12-01.
Units: Sina volume is in shares, kline volume in lots -> divide by 100
(verified: 600519 Sina 3856033 shares = kline 38560 lots; amount matches).
Source is marked explicitly (sina_fallback:hq.sinajs.cn). Only codes in
data/stock_list.parquet with status 上市 are pulled (same universe as
fetch_daily_live.py). Merges into data/daily_bars_live.parquet with
(code,date) dedup keep="last", idempotent.

Cross-check: prints the Sina values for 600519 next to the real kline probe
bar already in daily_bars_live.parquet (from 22:29).

Turnover is NOT in the Sina quote -> None for today (features treat it as
missing for one day; LightGBM handles NaN). Suspended rows (open<=0) get
OHLC filled from prev_close, mirroring a flat kline bar.

Usage: ./venv/bin/python build_daily_bars_sina_fallback.py [YYYYMMDD]
"""
import os
import re
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone

import pandas as pd

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("CAISHEN_DATA_DIR") or os.path.join(BASE, "data")
OUT = os.path.join(DATA, "daily_bars_live.parquet")
LOGF = os.path.join(DATA, "fetch_daily_live.log")
STOCK_LIST = os.path.join(DATA, "stock_list.parquet")
BATCH = 500


def log(msg):
    line = f"{datetime.now(timezone(timedelta(hours=8))).strftime('%H:%M:%S')} {msg}"
    with open(LOGF, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    print(line, flush=True)


def prefix(code):
    if code[0] in ("0", "3"):
        return "sz"
    if code[0] in ("6", "9"):
        return "sh"
    return "bj"  # 4/8: Beijing


def fetch_batch(syms):
    req = urllib.request.Request(
        "http://hq.sinajs.cn/list=" + ",".join(syms),
        headers={"Referer": "https://finance.sina.com.cn"})
    raw = urllib.request.urlopen(req, timeout=30).read().decode("gbk", "ignore")
    out = {}
    for m in re.finditer(r'hq_str_(?:sz|sh|bj)(\d+)="([^"]*)"', raw):
        out[m.group(1)] = m.group(2)
    return out


def main():
    day = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1].isdigit() \
        else date.today().strftime("%Y%m%d")
    day_iso = f"{day[:4]}-{day[4:6]}-{day[6:]}"
    log(f"SINA FALLBACK start day={day}")
    sl = pd.read_parquet(STOCK_LIST)
    codes = sorted(sl.loc[sl["status"] == "上市", "code"]
                   .astype(str).str.zfill(6).tolist())
    log(f"universe listed codes: {len(codes)}")
    rows = []
    stale = 0
    for i in range(0, len(codes), BATCH):
        chunk = codes[i:i + BATCH]
        syms = [prefix(c) + c for c in chunk]
        try:
            got = fetch_batch(syms)
        except Exception as e:
            log(f"batch {i//BATCH} fetch error: {e!r}")
            continue
        for code, s in got.items():
            f = s.split(",")
            if len(f) < 32:
                continue
            qdate = f[30].strip()
            if qdate != day_iso:
                stale += 1
                continue
            try:
                o = float(f[1]); pc = float(f[2]); c = float(f[3])
                h = float(f[4]); lo = float(f[5])
                vol = float(f[8]) / 100.0; amt = float(f[9])
            except ValueError:
                continue
            if c <= 0 or pc <= 0:
                continue
            if o <= 0:
                o = pc
                h = max(o, c)
                lo = min(o, c)
            rows.append({
                "code": code, "date": day_iso, "open": o, "close": c,
                "high": h, "low": lo, "volume": vol, "amount": amt,
                "amplitude": round((h - lo) / pc * 100, 2),
                "pct_chg": round((c - pc) / pc * 100, 2),
                "change": round(c - pc, 2),
                "turnover": None, "f62": None, "f63": None, "f64": None,
                "source": "sina_fallback:hq.sinajs.cn",
                "pulled_at": datetime.now(
                    timezone(timedelta(hours=8))).strftime(
                        "%Y-%m-%d %H:%M:%S+08:00"),
            })
        time.sleep(1)
    log(f"sina rows parsed: {len(rows)} stale-date skipped: {stale}")
    if not rows:
        log("ERROR no rows from Sina")
        return 1
    df = pd.DataFrame(rows)
    # cross-check vs the kline probe bar for 600519 (if present)
    if os.path.exists(OUT):
        old = pd.read_parquet(OUT)
        probe = old[(old["code"] == "600519") & (old["date"] == day_iso)]
        s = df[df["code"] == "600519"]
        if len(probe) and len(s):
            p = probe.iloc[0]
            s = s.iloc[0]
            log(f"CROSS-CHECK 600519 probe(kline) open={p['open']} "
                f"close={p['close']} high={p['high']} low={p['low']} "
                f"vol={p['volume']} amt={p['amount']} | sina "
                f"open={s['open']} close={s['close']} high={s['high']} "
                f"low={s['low']} vol={s['volume']} amt={s['amount']}")
            match = all(abs(float(p[k]) - float(s[k])) < 1.0
                        for k in ["open", "close", "high", "low", "volume"])
            log(f"CROSS-CHECK 600519 OHLCV match (tol 1.0): {match}")
    if os.path.exists(OUT):
        old = pd.read_parquet(OUT)
        merged = pd.concat([old, df], ignore_index=True)
    else:
        merged = df
    merged = merged.drop_duplicates(subset=["code", "date"], keep="last")
    merged.to_parquet(OUT, index=False)
    today = merged[merged["date"] == day_iso]
    log(f"MERGED new_rows={len(df)} total_rows={len(merged)} "
        f"today_rows={len(today)} -> {OUT}")
    print(f"DONE day={day} today_rows={len(today)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
