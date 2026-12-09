#!/usr/bin/env python3
"""Build today's daily bars from the East Money spot-quote snapshot.

Fallback ONLY (2026-12-01): the push2his kline endpoint has been
rate-limiting this IP all day (midday 16/16 fail; evening full-market pull
57/57 fail; AKShare raises Push2RateLimitError and says NOT to repeat calls
during the cooldown). The spot snapshot (push2 clist, one call) carries the
same real market data for today: open/high/low/close/volume/amount/pct_chg.
Source is marked explicitly (spot_fallback:stock_zh_a_spot_em) so provenance
is visible; nothing is invented. Only codes in data/stock_list.parquet are
kept (same universe as fetch_daily_live.py). Merges into
data/daily_bars_live.parquet with (code,date) dedup keep="last", idempotent.

Cross-check: the kline probe earlier tonight got a real bar for 600519;
this script prints the spot values for 600519 next to the probe bar.

Usage: ./venv/bin/python build_daily_bars_spot_fallback.py [YYYYMMDD]
"""
import os
import sys
from datetime import date, datetime, timedelta, timezone

import pandas as pd

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("CAISHEN_DATA_DIR") or os.path.join(BASE, "data")
OUT = os.path.join(DATA, "daily_bars_live.parquet")
LOGF = os.path.join(DATA, "fetch_daily_live.log")
STOCK_LIST = os.path.join(DATA, "stock_list.parquet")


def log(msg):
    line = f"{datetime.now(timezone(timedelta(hours=8))).strftime('%H:%M:%S')} {msg}"
    with open(LOGF, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    print(line, flush=True)


def main():
    day = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1].isdigit() \
        else date.today().strftime("%Y%m%d")
    day_iso = f"{day[:4]}-{day[4:6]}-{day[6:]}"
    log(f"SPOT FALLBACK start day={day} (one spot snapshot call)")
    import akshare as ak
    spot = ak.stock_zh_a_spot_em()
    log(f"spot rows: {len(spot)} cols: {list(spot.columns)}")
    need = {"代码": "code", "最新价": "close", "涨跌幅": "pct_chg",
            "涨跌额": "change", "成交量": "volume", "成交额": "amount",
            "振幅": "amplitude", "最高": "high", "最低": "low",
            "今开": "open", "昨收": "prev_close", "换手率": "turnover"}
    missing = [c for c in need if c not in spot.columns]
    if missing:
        log(f"ERROR missing spot columns: {missing}")
        return 1
    df = spot[list(need)].rename(columns=need).copy()
    df["code"] = df["code"].astype(str).str.zfill(6)
    # universe filter (same as fetch_daily_live)
    uni = pd.read_parquet(STOCK_LIST, columns=["code"])
    uni_codes = set(uni["code"].astype(str).str.zfill(6))
    before = len(df)
    df = df[df["code"].isin(uni_codes)].copy()
    log(f"universe filter: {before} -> {len(df)}")
    for c in ["close", "pct_chg", "change", "volume", "amount",
              "amplitude", "high", "low", "open", "prev_close", "turnover"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    # suspended / no-trade rows: 今开为 0 时用昨收补齐 OHLC (与 kline 平盘 bar 一致)
    flat = df["open"].fillna(0) <= 0
    df.loc[flat, "open"] = df.loc[flat, "prev_close"]
    df.loc[flat, "high"] = df.loc[flat, ["open", "close"]].max(axis=1)
    df.loc[flat, "low"] = df.loc[flat, ["open", "close"]].min(axis=1)
    bad = df["close"].isna() | (df["close"] <= 0)
    log(f"drop {int(bad.sum())} rows with no valid close")
    df = df[~bad].copy()
    df["date"] = day_iso
    df["f62"] = None
    df["f63"] = None
    df["f64"] = None
    df["source"] = "spot_fallback:stock_zh_a_spot_em"
    df["pulled_at"] = datetime.now(
        timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S+08:00")
    cols = ["code", "date", "open", "close", "high", "low", "volume",
            "amount", "amplitude", "pct_chg", "change", "turnover",
            "f62", "f63", "f64", "source", "pulled_at"]
    df = df[cols]
    # cross-check vs the kline probe bar for 600519 (if present)
    if os.path.exists(OUT):
        old = pd.read_parquet(OUT)
        probe = old[(old["code"] == "600519") & (old["date"] == day_iso)]
        if len(probe):
            p = probe.iloc[0]
            s = df[df["code"] == "600519"]
            if len(s):
                s = s.iloc[0]
                log(f"CROSS-CHECK 600519 probe(kline) open={p['open']} "
                    f"close={p['close']} high={p['high']} low={p['low']} "
                    f"vol={p['volume']} amt={p['amount']} | spot "
                    f"open={s['open']} close={s['close']} high={s['high']} "
                    f"low={s['low']} vol={s['volume']} amt={s['amount']}")
                match = all(abs(float(p[k]) - float(s[k])) < 1e-6
                            for k in ["open", "close", "high", "low"])
                log(f"CROSS-CHECK 600519 OHLC match: {match}")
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
