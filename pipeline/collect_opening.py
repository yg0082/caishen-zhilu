"""Collect 09:25 opening-auction data for the FULL A-share market.

Scope (user 2026-11-30): whole market -- the model picks from all A-shares.
Collection is per TRADING day, not per calendar day:
  - the script first checks the trading calendar (AKShare
    calendar_trade_date_hist_sina); on a non-trading day (weekend/holiday)
    it exits silently (exit 0, no collection, no error);
  - the cron runs on weekdays; this check is the second layer.
  - if the calendar cannot be fetched, fall back to weekday
    (Mon-Fri = trading, Sat/Sun = not trading) and log a warning.

Source: AKShare stock_zh_a_hist_pre_min_em (verified 2026-11-30 in
data-feasibility.md: 256 rows 09:15-15:00, ~3.2s/stock serial, no date
parameter -- only today's data).

Verified trap (do NOT "fix"): rows are labelled by minute start. The 09:25
bar itself has volume 0 (indicative price only); the call-auction matched
volume sits in the 09:26 bar (09:27-09:30 are 0, 09:31 is the first
continuous minute). So "9:25 opening volume" = the 09:26 row's
volume/amount. Reading the 09:25 row's volume would give 0 for every stock.
Verified on 102 stocks 2026-11-30: 09:25 vol == 0 in 84/84 ok rows,
09:26 vol > 0 in 84/84 ok rows.

Full-market timing (measured 2026-11-30, 5581 codes): ~0.45s/stock with
20 workers -> ~42 min for one pass; failures are mostly transient
(JSONDecodeError empty responses, ~18-28% first pass) and a retry recovers
most (16/18 in test). With up to 3 attempts the run takes ~45-50 min, so
it does NOT fit a 09:30-10:00 window -- but the window is soft: the 09:26
bar persists all day, so collection only needs to start after 09:26 and
finish whenever. Default workers=20, attempts=3.

Code list: exchange official lists via AKShare (NOT push2, so the Eastmoney
push2 rate limit does not affect it): SH main + STAR + SZ A + BSE.
Cached to data/code_list.csv; on a partial refresh failure the cached BSE
codes are merged in, and if a major source fails the cached list is used.
A single snapshot route was tested and rejected 2026-11-30: direct push2
clist returned HTTP 302 with an empty body (still unavailable), and even
when available its volume is cumulative day volume, not auction volume --
it would only be valid if captured at ~09:30 sharp.

Usage:
    python3 collect_opening.py              # full market (default)
    python3 collect_opening.py 000001 600519   # only these codes (test)
    python3 collect_opening.py --workers 10    # full market, 10 workers
Output: data/opening_<YYYYMMDD>.csv (one row per stock) and, if any stock
fails after all attempts, data/opening_<YYYYMMDD>.failed.txt.
Run with the project venv: ~/workspace/a-share-model/venv/bin/python
"""
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date

import akshare as ak
import pandas as pd

WORKERS_DEFAULT = 20
ATTEMPTS_DEFAULT = 3
RETRY_BACKOFF_S = 2
# Absolute paths based on this file, so the cron does not depend on cwd.
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("CAISHEN_DATA_DIR") or os.path.join(BASE_DIR, "data")
CODE_LIST_CACHE = os.path.join(DATA_DIR, "code_list.csv")
MIN_CODES_SANE = 4000  # a major source failing drops the list well below this


def is_trading_day(today_str: str) -> bool:
    """Check the trading calendar; fall back to weekday if unreachable."""
    try:
        cal_fn = getattr(ak, "calendar_trade_date_hist_sina", None) or getattr(
            ak, "tool_trade_date_hist_sina"
        )
        df = cal_fn()
        # Calendar dates come as "2026-11-30"; today_str is "20261130".
        cal = {str(d).replace("-", "") for d in df["trade_date"]}
        return today_str in cal
    except Exception as e:  # noqa: BLE001 - calendar endpoint down
        print(f"WARNING: trading calendar fetch failed ({e}); "
              f"falling back to weekday check")
        wd = date.today().weekday()  # Mon=0 .. Sun=6
        return wd < 5


def fetch_code_list() -> list:
    """Full A-share code list from exchange lists (not push2)."""
    parts = []

    def timed(name, fn):
        try:
            t0 = time.time()
            df = fn()
            print(f"  code list {name}: {len(df)} rows in {time.time()-t0:.1f}s")
            return df
        except Exception as e:  # noqa: BLE001
            print(f"  code list {name}: FAILED {type(e).__name__}: "
                  f"{str(e)[:120]}")
            return None

    sh = timed("SH main",
               lambda: ak.stock_info_sh_name_code(symbol="主板A股"))
    if sh is not None:
        parts.append(sh[["证券代码", "证券简称"]].rename(
            columns={"证券代码": "code", "证券简称": "name"}))
    kcb = timed("SH STAR",
                lambda: ak.stock_info_sh_name_code(symbol="科创板"))
    if kcb is not None:
        parts.append(kcb[["证券代码", "证券简称"]].rename(
            columns={"证券代码": "code", "证券简称": "name"}))
    sz = timed("SZ A", lambda: ak.stock_info_sz_name_code(symbol="A股列表"))
    if sz is not None:
        sz = sz.copy()
        sz["A股代码"] = sz["A股代码"].astype(str).str.zfill(6)
        parts.append(sz[["A股代码", "A股简称"]].rename(
            columns={"A股代码": "code", "A股简称": "name"}))
    bse_ok = True
    bse = timed("BSE", ak.stock_info_bj_name_code)
    if bse is not None:
        parts.append(bse[["证券代码", "证券简称"]].rename(
            columns={"证券代码": "code", "证券简称": "name"}))
    else:
        bse_ok = False

    codes = []
    if parts:
        all_df = pd.concat(parts, ignore_index=True)
        all_df["code"] = all_df["code"].astype(str).str.zfill(6)
        codes = sorted(set(all_df["code"].tolist()))

    if len(codes) < MIN_CODES_SANE and os.path.exists(CODE_LIST_CACHE):
        # A major source failed; trust yesterday's cached list instead.
        print(f"WARNING: only {len(codes)} codes fetched (< {MIN_CODES_SANE}); "
              f"falling back to cached code list")
        cached = pd.read_csv(CODE_LIST_CACHE, dtype=str)
        codes = sorted(set(cached["code"].astype(str).str.zfill(6).tolist()))
        print(f"  cached code list: {len(codes)} codes")
        return codes

    if not bse_ok and os.path.exists(CODE_LIST_CACHE):
        # Merge cached BSE codes (92xxxx/43xxxx) so a BSE outage
        # does not silently drop the whole board.
        cached = pd.read_csv(CODE_LIST_CACHE, dtype=str)
        bse_cached = [c for c in cached["code"].astype(str).str.zfill(6)
                      if c.startswith(("92", "43"))]
        codes = sorted(set(codes) | set(bse_cached))
        print(f"  merged {len(bse_cached)} cached BSE codes")

    if codes:
        os.makedirs(DATA_DIR, exist_ok=True)
        pd.DataFrame({"code": codes}).to_csv(
            CODE_LIST_CACHE, index=False)
    return codes


def fetch_one(code: str, today_str: str, attempts: int = ATTEMPTS_DEFAULT):
    """Fetch one stock's auction row; retry transient failures."""
    last_err = ""
    for attempt in range(1, attempts + 1):
        try:
            df = ak.stock_zh_a_hist_pre_min_em(symbol=code)
            df["hhmm"] = df["时间"].astype(str).str[11:16]
            bar26 = df[df["hhmm"] == "09:26"]
            bar25 = df[df["hhmm"] == "09:25"]
            bar15 = df[df["hhmm"] == "09:15"]
            if bar26.empty or bar25.empty or bar15.empty:
                last_err = "missing 09:15/09:25/09:26 bar"
            else:
                r26, r25 = bar26.iloc[0], bar25.iloc[0]
                # Guard: on a holiday fallback the endpoint can return
                # the previous trading day's bars -- never mislabel them.
                # Bar time is "2026-11-30 09:26:00"; today_str "20261130".
                if str(r26["时间"])[:10].replace("-", "") != today_str:
                    last_err = (f"bar date {str(r26['时间'])[:10]} "
                                f"!= today {today_str}")
                else:
                    prev_close = float(bar15.iloc[0]["最新价"])
                    open_price = float(r26["开盘"])
                    return {
                        "code": code,
                        "date": today_str,
                        "open_price": open_price,
                        "prev_close": prev_close,
                        "open_pct": round(
                            (open_price / prev_close - 1) * 100, 2),
                        "auction_volume_hands": int(r26["成交量"]),
                        "auction_amount_yuan": float(r26["成交额"]),
                        "auction_0915_price": float(bar15.iloc[0]["收盘"]),
                        "auction_0925_price": float(r25["收盘"]),
                    }, ""
        except Exception as e:  # noqa: BLE001
            last_err = f"{type(e).__name__}: {str(e)[:120]}"
        if attempt < attempts:
            time.sleep(RETRY_BACKOFF_S)
    return None, last_err


def main() -> int:
    today = date.today()
    today_str = today.strftime("%Y%m%d")

    # Rule 1: trading days only. Non-trading day -> silent exit, no error.
    if not is_trading_day(today_str):
        print(f"非交易日 {today_str}，跳过")
        return 0

    args = sys.argv[1:]
    workers = WORKERS_DEFAULT
    codes = []
    for a in args:
        if a.startswith("--workers"):
            workers = int(a.split("=", 1)[1]) if "=" in a else WORKERS_DEFAULT
        elif a.isdigit() and len(a) == 6:
            codes.append(a)
        else:
            print(f"ignoring unknown arg: {a}")

    if codes:
        print(f"test mode: {len(codes)} codes, {workers} workers")
    else:
        print("full-market mode: fetching code list...")
        codes = fetch_code_list()
        print(f"code list: {len(codes)} codes")
        if len(codes) < MIN_CODES_SANE:
            print(f"ERROR: code list too small ({len(codes)}); aborting")
            return 1

    t0 = time.time()
    rows, failures = [], {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(fetch_one, c, today_str): c for c in codes}
        done = 0
        for f in as_completed(futs):
            row, err = f.result()
            done += 1
            if row:
                rows.append(row)
            else:
                failures[futs[f]] = err
            if done % 500 == 0:
                print(f"  progress {done}/{len(codes)} "
                      f"({time.time()-t0:.0f}s elapsed)")
    elapsed = time.time() - t0

    os.makedirs(DATA_DIR, exist_ok=True)
    if rows:
        path = os.path.join(DATA_DIR, f"opening_{today_str}.csv")
        pd.DataFrame(rows).sort_values("code").to_csv(
            path, index=False, encoding="utf-8-sig")
        print(f"saved {len(rows)} rows to {path}")
    if failures:
        fpath = os.path.join(DATA_DIR, f"opening_{today_str}.failed.txt")
        with open(fpath, "w", encoding="utf-8") as fh:
            for code in sorted(failures):
                fh.write(f"{code}\t{failures[code]}\n")
        print(f"{len(failures)} failed after {ATTEMPTS_DEFAULT} attempts "
              f"(see {fpath})")
    else:
        # Remove a stale failure file from an earlier run of the same day.
        fpath = os.path.join(DATA_DIR, f"opening_{today_str}.failed.txt")
        if os.path.exists(fpath):
            os.remove(fpath)
    print(f"done: {len(rows)}/{len(codes)} ok in {elapsed:.0f}s "
          f"({elapsed/60:.1f} min)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
