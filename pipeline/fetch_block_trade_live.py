"""单日大宗交易拉取（每日补齐管线专用）。

接口：ak.stock_dzjy_mrmx(symbol="A股", start_date=当日, end_date=当日)
（注意默认 symbol="基金"，必须显式传 A股；与 fetch_funds.py 同一接口、
同一口径）。当日无大宗交易返回空表，不算失败，记 0 行。
输出 data/block_trade_live.parquet：按（证券代码，交易日期，买方营业部，
卖方营业部，成交额，成交价）去重追加，幂等。列与冻结的
data/block_trade.parquet 一致（含 source、pulled_at）。
单次调用，3 次重试。日志 data/fetch_block_trade_live.log。

用法：
    ./venv/bin/python fetch_block_trade_live.py [YYYYMMDD]
缺省日期为今天。
"""
import os, sys, time
from datetime import date, datetime, timezone, timedelta
import pandas as pd
import akshare as ak

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("CAISHEN_DATA_DIR") or os.path.join(BASE, "data")
OUT = os.path.join(DATA, "block_trade_live.parquet")
LOGF = os.path.join(DATA, "fetch_block_trade_live.log")
KEYS = ["证券代码", "交易日期", "买方营业部", "卖方营业部", "成交额", "成交价"]
PULLED_AT = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S+08:00")


def log(msg):
    line = f"{datetime.now(timezone(timedelta(hours=8))).strftime('%H:%M:%S')} {msg}"
    with open(LOGF, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    print(line, flush=True)


def main():
    day = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1].isdigit() else date.today().strftime("%Y%m%d")
    datetime.strptime(day, "%Y%m%d")  # validate
    log(f"START day={day}")
    df = None
    last_err = None
    for attempt in range(3):
        try:
            df = ak.stock_dzjy_mrmx(symbol="A股", start_date=day, end_date=day)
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
    df["source"] = "akshare:stock_dzjy_mrmx"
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
        merged = merged.sort_values(["交易日期", "证券代码"]).reset_index(drop=True)
        merged.to_parquet(OUT, index=False)
        total = len(merged)
    else:
        total = len(pd.read_parquet(OUT)) if os.path.exists(OUT) else 0
    log(f"DONE day={day} status=ok new_rows={n_new} total_rows={total}")
    print(f"DONE day={day} status=ok new_rows={n_new} total_rows={total}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
