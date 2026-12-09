"""深市 ETF 份额快照拉取（每日补齐管线专用）。

接口：ak.fund_etf_scale_szse()，无日期参数，只能取当前快照
（与 fetch_etf_notices.py 的 etf_snapshot 同一接口、同一口径）。
每天拉一次快照、前瞻积累。输出 data/etf_scale_szse_live.parquet：
每次追加当日快照（带 snapshot_date），按（基金代码，snapshot_date）
去重，幂等。列与冻结的 data/etf_scale_szse_snapshot.parquet 一致，
另加 snapshot_date（含 source、pulled_at）。单次调用，3 次重试。
日志 data/fetch_etf_scale_live.log。
上交所 fund_etf_scale_sse() 数据停滞在 2025-01-15，不可用，不接。
本脚本只做到每天拉取落盘；ETF 份额进模型特征另案处理。

用法：
    ./venv/bin/python fetch_etf_scale_live.py [YYYYMMDD]
缺省日期为今天（只用它标注 snapshot_date）。
"""
import os, sys, time
from datetime import date, datetime, timezone, timedelta
import pandas as pd
import akshare as ak

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("CAISHEN_DATA_DIR") or os.path.join(BASE, "data")
OUT = os.path.join(DATA, "etf_scale_szse_live.parquet")
LOGF = os.path.join(DATA, "fetch_etf_scale_live.log")
KEYS = ["基金代码", "snapshot_date"]
PULLED_AT = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S+08:00")


def log(msg):
    line = f"{datetime.now(timezone(timedelta(hours=8))).strftime('%H:%M:%S')} {msg}"
    with open(LOGF, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    print(line, flush=True)


def main():
    day = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1].isdigit() else date.today().strftime("%Y%m%d")
    dt = datetime.strptime(day, "%Y%m%d")  # validate
    day_iso = dt.strftime("%Y-%m-%d")
    log(f"START day={day}")
    df = None
    last_err = None
    for attempt in range(3):
        try:
            df = ak.fund_etf_scale_szse()
            break
        except Exception as e:  # noqa: BLE001
            last_err = repr(e)[:300]
            log(f"try{attempt+1} FAIL {last_err}")
            time.sleep(5 * (attempt + 1))
    if df is None:
        log(f"DONE day={day} status=fail error={last_err}")
        print(f"DONE day={day} status=fail", flush=True)
        return 1
    df = df.copy()
    df["snapshot_date"] = day_iso
    df["source"] = "akshare:fund_etf_scale_szse"
    df["pulled_at"] = PULLED_AT
    n_new = len(df)
    total = None
    if n_new:
        if os.path.exists(OUT):
            old = pd.read_parquet(OUT)
            merged = pd.concat([old, df], ignore_index=True)
        else:
            merged = df
        merged = merged.drop_duplicates(subset=KEYS, keep="last")
        merged = merged.sort_values(["snapshot_date", "基金代码"]).reset_index(drop=True)
        merged.to_parquet(OUT, index=False)
        total = len(merged)
    else:
        total = len(pd.read_parquet(OUT)) if os.path.exists(OUT) else 0
    log(f"DONE day={day} status=ok new_rows={n_new} total_rows={total}")
    print(f"DONE day={day} status=ok new_rows={n_new} total_rows={total}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
