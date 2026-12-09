"""单日日线拉取（每日补齐管线专用）。

与 fetch_daily.py 的区别：fetch_daily.py 是全历史 + checkpoint 跳过已完成，
BEG/END 写死 20210101/20261130，重跑是空操作；本脚本只拉指定某一天的日线，
供每日补齐（collect_daily_live.py）调用。

接口：东财 push2his kline/get（与 fetch_daily.py 同一接口），klt=101 前复权 fqt=1。
先试 beg=end=当日；若返回有效空 klines（疑似接口不支持单日窗口），
改取最近 7 日历日窗口再截取当日。东财空响应限流表现为连接被重置
（ProxyError/Empty reply），属异常走重试，不是空 klines。
无当日 K 线（停牌等）且窗口也取不到时记 NOBAR，不算失败、不编造数据。

用法：
    ./venv/bin/python fetch_daily_live.py [YYYYMMDD] [CODE ...]
缺省日期为今天；附加 6 位代码只拉这些代码（小样本测试用）。
输出 data/daily_bars_live.parquet：按 (code,date) 去重追加，幂等
（重跑同一天不重复；收盘后重跑会用完整日线覆盖盘中拉到的不完整行，
因去重 keep="last"）。
列与 data/daily_bars.parquet 的拉取部分一致（不含 concat_daily.py 后加的
涨跌停衍生列）：code,date,open,close,high,low,volume,amount,amplitude,
pct_chg,change,turnover,f62,f63,f64,source,pulled_at。
其中 f62/f63/f64 按原始字符串保存（与 concat_daily.py 一致，含哨兵大整数）。
并发 4 线程，每只 3 次重试。日志 data/fetch_daily_live.log。
当日日线收盘前可能不完整，脚本只负责拉取并记录行数，不判断完整性。
"""
import os, sys, time, threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
import pandas as pd
import requests

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("CAISHEN_DATA_DIR") or os.path.join(BASE, "data")
OUT = os.path.join(DATA, "daily_bars_live.parquet")
LOGF = os.path.join(DATA, "fetch_daily_live.log")
STOCK_LIST = os.path.join(DATA, "stock_list.parquet")

COLS = ["date", "open", "close", "high", "low", "volume", "amount",
        "amplitude", "pct_chg", "change", "turnover", "f62", "f63", "f64"]
NUM = ["open", "close", "high", "low", "volume", "amount",
       "amplitude", "pct_chg", "change", "turnover"]
WORKERS = 4
TIMEOUT = 30
PULLED_AT = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S+08:00")

lock = threading.Lock()


def log(msg):
    line = f"{datetime.now(timezone(timedelta(hours=8))).strftime('%H:%M:%S')} {msg}"
    with lock:
        with open(LOGF, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    print(line, flush=True)


def parse_args(argv):
    day = date.today().strftime("%Y%m%d")
    codes = []
    for a in argv[1:]:
        if a.isdigit() and len(a) == 8:
            day = a
        elif a.isdigit() and len(a) == 6:
            codes.append(a)
        else:
            print(f"ignoring unknown arg: {a}", flush=True)
    datetime.strptime(day, "%Y%m%d")  # validate
    return day, codes


def kline_request(secid, beg, end):
    """一次 push2his 请求；返回 (klines, error)。klines 为 None 表示响应无效/异常。"""
    url = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
    params = {"secid": secid, "klt": "101", "fqt": "1", "beg": beg, "end": end,
              "fields1": "f1,f2,f3,f4,f5",
              "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64"}
    try:
        r = requests.get(url, params=params, timeout=TIMEOUT,
                         headers={"User-Agent": "Mozilla/5.0"})
        j = r.json()
        if not isinstance(j, dict):
            return None, "non-dict json"
        d = j.get("data") or {}
        kl = d.get("klines")
        if kl is None:
            return None, f"no klines in data (rc={j.get('rc')})"
        return kl, None
    except Exception as e:  # noqa: BLE001 - 网络/空响应都走重试
        return None, repr(e)[:200]


def fetch_one(code, market, day):
    """取 code 在 day(YYYYMMDD) 的那根日线。返回 (status, row_dict_or_None, err)。
    status: ok / nobar / fail。"""
    secid = f"{market}.{code}"
    day_iso = f"{day[:4]}-{day[4:6]}-{day[6:]}"
    last_err = None
    for attempt in range(3):
        kl, err = kline_request(secid, day, day)
        if kl is None:
            last_err = err
            time.sleep(2 * (attempt + 1) + 3)
            continue
        if len(kl) == 0:
            # 单日窗口返回空：可能接口不支持 beg=end，改取 7 日窗口再截取
            beg7 = (datetime.strptime(day, "%Y%m%d") - timedelta(days=7)).strftime("%Y%m%d")
            kl2, err2 = kline_request(secid, beg7, day)
            if kl2 is None:
                last_err = err2
                time.sleep(2 * (attempt + 1) + 3)
                continue
            kl = [ln for ln in kl2 if ln.split(",", 1)[0] == day_iso]
        rows = []
        for line in kl:
            parts = line.split(",")
            if len(parts) != 14:
                continue
            if parts[0] == day_iso:
                rows.append(parts)
        if not rows:
            return "nobar", None, None
        parts = rows[0]
        row = dict(zip(COLS, parts))
        for c in NUM:
            try:
                row[c] = float(row[c])
            except (TypeError, ValueError):
                row[c] = None
        row["code"] = code
        row["source"] = "em_push2his"
        row["pulled_at"] = PULLED_AT
        return "ok", row, None
    return "fail", None, last_err


def main():
    day, codes = parse_args(sys.argv)
    if codes:
        uni = [(c, 1 if c.startswith("6") else 0) for c in codes]
        print(f"test mode: {len(uni)} codes, day={day}", flush=True)
    else:
        sl = pd.read_parquet(STOCK_LIST)
        uni = sl[sl["in_backtest_scope"] == True]  # noqa: E712 - 仅沪深主板
        uni = [(r["code"], 1 if str(r["code"]).startswith("6") else 0)
               for _, r in uni.iterrows()]
        print(f"universe={len(uni)} main-board codes, day={day}", flush=True)
    log(f"START day={day} universe={len(uni)}")
    rows, ok = [], 0
    nobar, fail = 0, 0
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = {ex.submit(fetch_one, code, mkt, day): code for code, mkt in uni}
        done = 0
        for fut in as_completed(futs):
            code = futs[fut]
            try:
                status, row, err = fut.result()
            except Exception as e:  # noqa: BLE001
                status, row, err = "fail", None, repr(e)[:200]
            done += 1
            if status == "ok":
                ok += 1
                rows.append(row)
            elif status == "nobar":
                nobar += 1
            else:
                fail += 1
                log(f"FAIL {code} {err}")
            if done % 500 == 0:
                log(f"progress {done}/{len(uni)} ok={ok} nobar={nobar} fail={fail} "
                    f"elapsed={time.time()-t0:.0f}s")
    new_df = pd.DataFrame(rows, columns=["code"] + COLS + ["source", "pulled_at"]) if rows else pd.DataFrame()
    total = None
    if len(new_df):
        for c in ("f62", "f63", "f64"):
            new_df[c] = new_df[c].astype(str).replace("nan", None).replace("<NA>", None)
        if os.path.exists(OUT):
            old = pd.read_parquet(OUT)
            merged = pd.concat([old, new_df], ignore_index=True)
        else:
            merged = new_df
        merged = merged.drop_duplicates(subset=["code", "date"], keep="last")
        merged = merged.sort_values(["code", "date"]).reset_index(drop=True)
        merged.to_parquet(OUT, index=False)
        total = len(merged)
        log(f"MERGED new_rows={len(new_df)} total_rows={total} -> {OUT}")
    else:
        total = len(pd.read_parquet(OUT)) if os.path.exists(OUT) else 0
        log(f"MERGED new_rows=0 total_rows={total} (no new bars)")
    log(f"DONE day={day} ok={ok} nobar={nobar} fail={fail} elapsed={time.time()-t0:.0f}s")
    print(f"DONE day={day} ok={ok} nobar={nobar} fail={fail} total_rows={total}", flush=True)
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
