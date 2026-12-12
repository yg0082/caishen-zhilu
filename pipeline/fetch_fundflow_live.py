"""个股资金流每日积累（每日补齐管线专用）。

接口：东财 fflow/daykline（与 fetch_fundflow.py 同一接口），只返回最近约
121 个交易日（实测 2026-06-05~2026-11-30），beg/end 参数无效；
因此每日积累 = 每天全量重拉窗口、按 (code,date) 去重合并进 live 文件。
窗口每天向前滑动一天，旧日期不会丢失（已进 live 文件的行保留）。

2026-12-09：加后备。主源 push2his.eastmoney.com 当晚全量失败
（ProxyError，8 线程全量重拉白白烧 2 小时以上）；后备 push2.eastmoney.com
同接口同参数，2026-12-09 20:0x 实测 5/5 通，返回当日一行（lmt=0 在
push2 上只给最新一根；live 文件已有历史，只需当日行，合并逻辑不变）。
顺序：主源 2 次 → 后备 2 次；缺了标缺失、不编数。source 列写明实际来源。

注意：不要删 checkpoint、不要动 data/fundflow.parquet（冻结文件）。
日期参数仅用于日志/回补判断，拉取本身不受日期限制。

用法：
    ./venv/bin/python fetch_fundflow_live.py [YYYYMMDD] [CODE ...]
缺省日期为今天；附加 6 位代码只拉这些代码（小样本测试用）。
输出 data/fundflow_live.parquet：按 (code,date) 去重合并，幂等。
列与 data/fundflow.parquet 一致：code,date,main_net,small_net,mid_net,
big_net,huge_net,main_pct,small_pct,mid_pct,big_pct,huge_pct,close,
pct_chg,f64,f65,source,pulled_at（date 为 YYYY-MM-DD）。
并发 8 线程，每只 3 次重试。日志 data/fetch_fundflow_live.log。
"""
import os, sys, time, threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timezone, timedelta
import pandas as pd
import requests

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("CAISHEN_DATA_DIR") or os.path.join(BASE, "data")
OUT = os.path.join(DATA, "fundflow_live.parquet")
LOGF = os.path.join(DATA, "fetch_fundflow_live.log")
STOCK_LIST = os.path.join(DATA, "stock_list.parquet")

COLS = ["date", "main_net", "small_net", "mid_net", "big_net", "huge_net",
        "main_pct", "small_pct", "mid_pct", "big_pct", "huge_pct",
        "close", "pct_chg", "f64", "f65"]
WORKERS = 8
TIMEOUT = 30
PULLED_AT = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S+08:00")

# 主源 + 后备（同接口同参数，只换主机）。push2 只返回当日一行，够用：
# live 文件已有历史，合并按 (code,date) 去重，只需当日行。
URL_HIS = "https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get"
URL_RT = "https://push2.eastmoney.com/api/qt/stock/fflow/daykline/get"
HOSTS = [("push2his", URL_HIS, "em_fflow_daykline"),
         ("push2", URL_RT, "em_fflow_daykline_push2")]

# Shared push2 circuit breaker (2026-12-12): Eastmoney extends the ban
# if we keep calling. Marker fresh (<6h) -> skip entirely; mass failure
# at run start -> write marker and abort instead of bombarding 3000 codes.
PUSH2_MARKER = os.path.join(DATA, ".push2_ratelimited")
PUSH2_BACKOFF_S = 6 * 3600


def _push2_backoff_active():
    for marker in (PUSH2_MARKER,
                   os.path.join(DATA, ".exit_signals_ratelimited")):
        try:
            if time.time() - os.path.getmtime(marker) < PUSH2_BACKOFF_S:
                return True
        except OSError:
            continue
    return False


def _mark_push2_limited():
    try:
        with open(PUSH2_MARKER, "w", encoding="utf-8") as f:
            f.write(datetime.now().isoformat())
    except OSError:
        pass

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


def fetch_one(code, market):
    """拉取一只代码最近约 121 个交易日的资金流窗口。返回 (status, df, err)。
    顺序：主源 push2his（全窗口）2 次 → 后备 push2（当日一行）2 次。
    空 klines 是合法空结果（该票无资金流），不走后备、不算失败。"""
    params = {"lmt": "0", "klt": "101", "secid": f"{market}.{code}",
              "fields1": "f1,f2,f3,f7",
              "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65",
              "ut": "b2884a393a59ad64002292a3e90d46a5",
              "_": int(time.time() * 1000)}
    last_err = None
    for host_label, url, source in HOSTS:
        for attempt in range(2):
            try:
                r = requests.get(url, params=params, timeout=TIMEOUT,
                                 headers={"User-Agent": "Mozilla/5.0"})
                j = r.json()
                kl = (j.get("data") or {}).get("klines") or []
                rows = [line.split(",") for line in kl if len(line.split(",")) == 15]
                df = pd.DataFrame(rows, columns=COLS)
                if len(df):
                    for c in COLS[1:]:
                        df[c] = pd.to_numeric(df[c], errors="coerce")
                    df.insert(0, "code", code)
                    df["source"] = source
                    df["pulled_at"] = PULLED_AT
                return "ok", df, None
            except Exception as e:  # noqa: BLE001 - 空响应限流走后备/重试
                last_err = f"{host_label}:{repr(e)[:200]}"
                time.sleep(2 * (attempt + 1))
    return "fail", None, last_err


# Batch whole-market fundflow (2026-12-12, user-approved deployment):
# one clist call instead of 3000+ per-stock calls. Field mapping to the
# per-stock caliber: f62主力净 f66超大单净 f72大单净 f78中单净
# f84小单净 f184主力占比 f69超大占比 f75大单占比 f81中单占比
# f87小单占比 f2最新价 f3涨跌幅. Downstream uses only the five *_net
# columns. Batch path stays OFF until verified against per-stock
# numbers (research/verify_fundflow_batch.py); verification drops
# data/.fundflow_batch_verified and only then does main() use it.
BATCH_VERIFIED_MARKER = os.path.join(DATA, ".fundflow_batch_verified")
BATCH_URL = "https://push2.eastmoney.com/api/qt/clist/get"
BATCH_FIELDS = {"f62": "main_net", "f84": "small_net", "f78": "mid_net",
                "f72": "big_net", "f66": "huge_net", "f184": "main_pct",
                "f87": "small_pct", "f81": "mid_pct", "f75": "big_pct",
                "f69": "huge_pct", "f2": "close", "f3": "pct_chg"}


def fetch_batch(day, codes_wanted):
    """One-call whole-market fundflow for `day` (YYYYMMDD).

    Returns DataFrame with COLS+code+source+pulled_at for wanted codes,
    or None on any failure (caller falls back to per-stock)."""
    params = {"pn": "1", "pz": "6000", "po": "1", "np": "1",
              "fltt": "2", "invt": "2",
              "fs": "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23",
              "fields": "f12," + ",".join(BATCH_FIELDS),
              "ut": "b2884a393a59ad64002292a3e90d46a5",
              "_": int(time.time() * 1000)}
    try:
        r = requests.get(BATCH_URL, params=params, timeout=TIMEOUT,
                         headers={"User-Agent": "Mozilla/5.0"})
        diff = ((r.json().get("data") or {}).get("diff")) or []
    except Exception as e:  # noqa: BLE001
        log(f"batch fundflow failed: {repr(e)[:200]}")
        return None
    if not diff:
        log("batch fundflow: empty diff (rate limit?)")
        _mark_push2_limited()
        return None
    rows = []
    for it in diff:
        code = str(it.get("f12") or "")
        if code not in codes_wanted:
            continue
        row = {"code": code,
               "date": f"{day[:4]}-{day[4:6]}-{day[6:]}",
               "f64": None, "f65": None,
               "source": "em_fflow_batch", "pulled_at": PULLED_AT}
        for f, col in BATCH_FIELDS.items():
            v = it.get(f)
            row[col] = None if v in (None, "-") else float(v)
        rows.append(row)
    if len(rows) < 2500:
        log(f"batch fundflow: only {len(rows)} wanted rows; not using")
        return None
    df = pd.DataFrame(rows)
    log(f"batch fundflow: {len(df)} rows for {day} in one call")
    return df


def main():
    day, codes = parse_args(sys.argv)
    if not codes and _push2_backoff_active():
        print("push2 circuit breaker active (<6h since rate limit); "
              "skip fundflow fetch", flush=True)
        return 0
    if codes:
        uni = [(c, 1 if c.startswith("6") else 0) for c in codes]
        print(f"test mode: {len(uni)} codes, day={day} (date only for logging)", flush=True)
    else:
        sl = pd.read_parquet(STOCK_LIST)
        uni = sl[sl["in_backtest_scope"] == True]  # noqa: E712 - 仅沪深主板
        uni = [(r["code"], 1 if str(r["code"]).startswith("6") else 0)
               for _, r in uni.iterrows()]
        print(f"universe={len(uni)} main-board codes, day={day}", flush=True)
    log(f"START day={day} universe={len(uni)}")
    # Verified batch path: one call for the whole market. Any failure
    # falls through to the per-stock path below.
    if not codes and os.path.exists(BATCH_VERIFIED_MARKER):
        bdf = fetch_batch(day, {c for c, _ in uni})
        if bdf is not None and len(bdf):
            if os.path.exists(OUT):
                merged = pd.concat([pd.read_parquet(OUT), bdf],
                                   ignore_index=True)
            else:
                merged = bdf
            merged = merged.drop_duplicates(subset=["code", "date"],
                                            keep="last")
            merged = merged.sort_values(["code", "date"]).reset_index(drop=True)
            merged.to_parquet(OUT, index=False)
            log(f"DONE day={day} batch rows={len(bdf)} "
                f"total_rows={len(merged)}")
            print(f"DONE day={day} ok={len(bdf)} fail=0 "
                  f"total_rows={len(merged)}", flush=True)
            return 0
        log("batch path failed; falling back to per-stock")
    frames, ok = [], 0
    fail = 0
    first_last = []
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = {ex.submit(fetch_one, code, mkt): code for code, mkt in uni}
        done = 0
        for fut in as_completed(futs):
            code = futs[fut]
            try:
                status, df, err = fut.result()
            except Exception as e:  # noqa: BLE001
                status, df, err = "fail", None, repr(e)[:200]
            done += 1
            if status == "ok":
                ok += 1
                if len(df):
                    frames.append(df)
                    first_last.append((str(df["date"].iloc[0]), str(df["date"].iloc[-1])))
            else:
                fail += 1
                log(f"FAIL {code} {err}")
            if done % 500 == 0:
                log(f"progress {done}/{len(uni)} ok={ok} fail={fail} "
                    f"elapsed={time.time()-t0:.0f}s")
            if ok == 0 and fail >= 50:
                # Mass failure at start = rate limit. Stop bombarding,
                # trip the shared circuit breaker for 6h.
                _mark_push2_limited()
                log(f"CIRCUIT BREAKER: {fail} fails, 0 ok; aborting "
                    f"fundflow fetch, push2 backoff 6h")
                ex.shutdown(wait=False, cancel_futures=True)
                break
    total = None
    if frames:
        new_df = pd.concat(frames, ignore_index=True)
        if os.path.exists(OUT):
            old = pd.read_parquet(OUT)
            merged = pd.concat([old, new_df], ignore_index=True)
        else:
            merged = new_df
        merged = merged.drop_duplicates(subset=["code", "date"], keep="last")
        merged = merged.sort_values(["code", "date"]).reset_index(drop=True)
        merged.to_parquet(OUT, index=False)
        total = len(merged)
        w_first = min(f for f, _ in first_last) if first_last else None
        w_last = max(l for _, l in first_last) if first_last else None
        log(f"MERGED new_rows={len(new_df)} total_rows={total} window={w_first}~{w_last} -> {OUT}")
    else:
        total = len(pd.read_parquet(OUT)) if os.path.exists(OUT) else 0
        log(f"MERGED new_rows=0 total_rows={total} (no new rows)")
    log(f"DONE day={day} ok={ok} fail={fail} elapsed={time.time()-t0:.0f}s")
    print(f"DONE day={day} ok={ok} fail={fail} total_rows={total}", flush=True)
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
