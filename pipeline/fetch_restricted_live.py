"""限售解禁拉取（每日补齐管线专用）。

接口：ak.stock_restricted_release_detail_em(start_date, end_date)
（与 fetch_restricted.py 同一接口、同一口径，按月分批建冻结文件）。
解禁是“日程”型数据：每天拉取 [当月1日, 当月1日+90天] 窗口，
覆盖当月新披露与未来一季度的解禁日程（特征只用未来 5 日窗口内的
事件，日程必须提前进库）。注意返回的“解禁后20日涨跌幅”用了未来价格，
含未来信息，建模禁用，仅原样保存备查。
输出 data/restricted_live.parquet：按（股票代码，解禁时间，限售股类型）
去重追加，幂等。列与冻结的 data/restricted.parquet 一致
（含 source、pulled_at）。单次调用，3 次重试。
日志 data/fetch_restricted_live.log。

用法：
    ./venv/bin/python fetch_restricted_live.py [YYYYMMDD]
缺省日期为今天（只用它定窗口的月份）。
"""
import calendar, os, sys, time
from datetime import date, datetime, timedelta, timezone
import pandas as pd
import akshare as ak

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("CAISHEN_DATA_DIR") or os.path.join(BASE, "data")
OUT = os.path.join(DATA, "restricted_live.parquet")
LOGF = os.path.join(DATA, "fetch_restricted_live.log")
KEYS = ["股票代码", "解禁时间", "限售股类型"]
PULLED_AT = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S+08:00")


def log(msg):
    line = f"{datetime.now(timezone(timedelta(hours=8))).strftime('%H:%M:%S')} {msg}"
    with open(LOGF, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    print(line, flush=True)


def main():
    day = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1].isdigit() else date.today().strftime("%Y%m%d")
    dt = datetime.strptime(day, "%Y%m%d")  # validate
    start = dt.replace(day=1).strftime("%Y%m%d")
    end = (dt.replace(day=1) + timedelta(days=90)).strftime("%Y%m%d")
    log(f"START day={day} window={start}..{end}")
    df = None
    last_err = None
    for attempt in range(3):
        try:
            df = ak.stock_restricted_release_detail_em(start_date=start, end_date=end)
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
    df["source"] = "akshare:stock_restricted_release_detail_em"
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
        merged = merged.sort_values(["解禁时间", "股票代码"]).reset_index(drop=True)
        merged.to_parquet(OUT, index=False)
        total = len(merged)
    else:
        total = len(pd.read_parquet(OUT)) if os.path.exists(OUT) else 0
    log(f"DONE day={day} status=ok new_rows={n_new} total_rows={total}")
    print(f"DONE day={day} status=ok new_rows={n_new} total_rows={total}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
