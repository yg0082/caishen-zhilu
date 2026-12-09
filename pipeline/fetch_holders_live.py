"""股东户数拉取（每日补齐管线专用）。

接口：ak.stock_hold_num_cninfo(date=季末YYYYMMDD)
（与 fetch_holders.py 同一接口、同一口径，季度披露）。
股东户数按季度披露：每天只查最近一个已结束的季度（季末日）；
该季度尚未披露返回空表，不算失败，记 0 行、下个交易日再试。
同时顺带查上一个季末（防漏）。输出 data/holders_live.parquet：
按（证券代码，变动日期）去重追加，幂等。列与冻结的
data/holders.parquet 一致（含 source、pulled_at）。
每次调用 3 次重试。日志 data/fetch_holders_live.log。

用法：
    ./venv/bin/python fetch_holders_live.py [YYYYMMDD]
缺省日期为今天（只用它定最近季末）。
"""
import os, sys, time
from datetime import date, datetime, timezone, timedelta
import pandas as pd
import akshare as ak

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("CAISHEN_DATA_DIR") or os.path.join(BASE, "data")
OUT = os.path.join(DATA, "holders_live.parquet")
LOGF = os.path.join(DATA, "fetch_holders_live.log")
KEYS = ["证券代码", "变动日期"]
PULLED_AT = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S+08:00")


def log(msg):
    line = f"{datetime.now(timezone(timedelta(hours=8))).strftime('%H:%M:%S')} {msg}"
    with open(LOGF, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    print(line, flush=True)


def quarter_ends(dt):
    """最近两个已结束的季末日（YYYYMMDD）。"""
    y, m = dt.year, dt.month
    ends = []
    for yy in (y, y - 1):
        for mm, dd in ((3, 31), (6, 30), (9, 30), (12, 31)):
            ends.append(f"{yy}{mm:02d}{dd:02d}")
    ends = sorted(set(ends))
    past = [e for e in ends if e <= dt.strftime("%Y%m%d")]
    return past[-2:]


def fetch_quarter(q):
    last_err = None
    for attempt in range(3):
        try:
            df = ak.stock_hold_num_cninfo(date=q)
            return df, None
        except Exception as e:  # noqa: BLE001
            last_err = repr(e)[:300]
            log(f"{q} try{attempt+1} FAIL {last_err}")
            time.sleep(5 * (attempt + 1))
    return None, last_err


def main():
    day = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1].isdigit() else date.today().strftime("%Y%m%d")
    dt = datetime.strptime(day, "%Y%m%d")  # validate
    qs = quarter_ends(dt)
    log(f"START day={day} quarters={qs}")
    frames, failed = [], []
    for q in qs:
        df, err = fetch_quarter(q)
        if df is None:
            failed.append(q)
            log(f"{q}: FAILED {err}")
            continue
        if len(df) == 0:
            log(f"{q}: 0 rows (not disclosed yet)")
            continue
        df = df.copy()
        df["source"] = "akshare:stock_hold_num_cninfo"
        df["pulled_at"] = PULLED_AT
        frames.append(df)
        log(f"{q}: {len(df)} rows")
    if failed:
        log(f"DONE day={day} status=fail quarters_failed={failed}")
        print(f"DONE day={day} status=fail", flush=True)
        return 1
    n_new = sum(len(f) for f in frames)
    total = None
    if frames:
        new_df = pd.concat(frames, ignore_index=True)
        if os.path.exists(OUT):
            old = pd.read_parquet(OUT)
            merged = pd.concat([old, new_df], ignore_index=True)
        else:
            merged = new_df
        merged = merged.drop_duplicates(subset=KEYS, keep="last")
        merged = merged.sort_values(["变动日期", "证券代码"]).reset_index(drop=True)
        merged.to_parquet(OUT, index=False)
        total = len(merged)
    else:
        total = len(pd.read_parquet(OUT)) if os.path.exists(OUT) else 0
    log(f"DONE day={day} status=ok new_rows={n_new} total_rows={total}")
    print(f"DONE day={day} status=ok new_rows={n_new} total_rows={total}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
