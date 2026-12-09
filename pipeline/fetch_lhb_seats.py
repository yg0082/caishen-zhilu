"""龙虎榜席位明细（预警：机构席位买入/连续买入）。
批量路径：东财 datacenter RPT_BILLBOARD_DAILYDETAILSBUY/SELL，按 TRADE_DATE 取全市场，
每交易日每方向约 360-435 行（5 席位 × 上榜股数），机构席位识别：OPERATEDEPT_NAME 含“机构”
（其中 OPERATEDEPT_NAME='机构专用' 为机构席位）。
逐只调 ak.stock_lhb_stock_detail_em 需约 22 万次调用，不可行；批量路径只需
1431 天 × 2 方向 ≈ 2862 次调用。6 线程 + 3 次重试 + 断点续跑。
"""
import json, os, time, threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
import pandas as pd
import requests

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("CAISHEN_DATA_DIR") or os.path.join(BASE, "data")
SHARD_DIR = os.path.join(DATA, "shards_lhb_seats")
CKPT = os.path.join(SHARD_DIR, "_checkpoint.json")
LOGF = os.path.join(DATA, "fetch_lhb_seats.log")
os.makedirs(SHARD_DIR, exist_ok=True)
PULLED_AT = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S+08:00")

lock = threading.Lock()
ckpt = json.load(open(CKPT, encoding="utf-8")) if os.path.exists(CKPT) else {}

def log(msg):
    line = f"{datetime.now(timezone(timedelta(hours=8))).strftime('%H:%M:%S')} {msg}"
    with lock:
        with open(LOGF, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    print(line, flush=True)

def save_ckpt():
    with lock:
        tmp = CKPT + ".tmp"
        json.dump(ckpt, open(tmp, "w", encoding="utf-8"), ensure_ascii=False)
        os.replace(tmp, CKPT)

def fetch_day(date_str, side):
    report = "RPT_BILLBOARD_DAILYDETAILSBUY" if side == "buy" else "RPT_BILLBOARD_DAILYDETAILSSELL"
    url = "https://datacenter-web.eastmoney.com/api/data/v1/get"
    params = {"reportName": report, "columns": "ALL",
              "filter": f"(TRADE_DATE='{date_str}')",
              "pageNumber": "1", "pageSize": "5000",
              "sortTypes": "-1", "sortColumns": "BUY" if side == "buy" else "SELL",
              "source": "WEB", "client": "WEB"}
    last_err = None
    for attempt in range(3):
        try:
            r = requests.get(url, params=params, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
            j = r.json()
            res = j.get("result") or {}
            data = res.get("data") or []
            if not j.get("success", True):
                raise RuntimeError(str(j)[:300])
            df = pd.DataFrame(data)
            if len(df):
                df["code"] = df["SECURITY_CODE"].astype(str).str.zfill(6)
                df["trade_date"] = date_str
                df["side"] = side
                df["source"] = f"em_dc:{report}"
                df["pulled_at"] = PULLED_AT
            df.to_parquet(os.path.join(SHARD_DIR, f"{date_str}_{side}.parquet"), index=False)
            return {"status": "ok", "rows": len(df)}
        except Exception as e:
            last_err = repr(e)[:300]
            time.sleep(5 * (attempt + 1))
    return {"status": "fail", "error": last_err}

def main():
    days = pd.read_csv(os.path.join(DATA, "trading_days_2021_2026.csv"))["trade_date"].astype(str).tolist()
    todo = []
    for dt in days:
        for side in ("buy", "sell"):
            key = f"{dt}_{side}"
            prev = ckpt.get(key)
            if prev and prev.get("status") == "ok" and os.path.exists(os.path.join(SHARD_DIR, f"{key}.parquet")):
                continue
            todo.append((dt, side))
    print(f"days={len(days)} todo={len(todo)}", flush=True)
    log(f"START days={len(days)} todo={len(todo)}")
    done = ok = fail = 0
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(fetch_day, dt, side): (dt, side) for dt, side in todo}
        for fut in as_completed(futs):
            dt, side = futs[fut]
            try:
                res = fut.result()
            except Exception as e:
                res = {"status": "fail", "error": repr(e)[:300]}
            ckpt[f"{dt}_{side}"] = res
            done += 1
            if res["status"] == "ok":
                ok += 1
            else:
                fail += 1
                log(f"FAIL {dt} {side} {res.get('error')}")
            if done % 100 == 0:
                save_ckpt()
                log(f"progress {done}/{len(todo)} ok={ok} fail={fail} elapsed={time.time()-t0:.0f}s")
    save_ckpt()
    log(f"DONE todo={len(todo)} ok={ok} fail={fail} elapsed={time.time()-t0:.0f}s")
    print(f"DONE ok={ok} fail={fail}", flush=True)

if __name__ == "__main__":
    main()
