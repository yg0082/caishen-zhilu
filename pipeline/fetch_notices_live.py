"""单日公告拉取（每日补齐管线专用；回购预案 bb_plan_5d 的原料）。

接口：ak.stock_notice_report(symbol="全部", date=YYYYMMDD)
（与 fetch_etf_notices.py 同一接口、同一口径；默认日期是 20261113，
必须显式传 date）。公告日期即发布时间戳，满足“只用当时能看到的数据”。

2026-12-09：加后备。主源是东财 np-anotice-stock；后备是巨潮资讯
（CNINFO，公告的官方披露源）hisAnnouncement/query，2026-12-09 实测
深市 929 条 + 沪市 666 条。字段映射：代码=secCode、名称=secName、
公告标题=announcementTitle、公告日期=announcementTime 当日、
网址=static.cninfo.com.cn 公告 PDF；公告类型 CNINFO 没给对应字段，
记 None（缺失、不编数）。主源 3 次失败才走后备；后备也失败记 fail，
重试循环再补。

输出：
  - data/shards_notices/<YYYY-MM-DD>.parquet（与历史分片同一命名，供
    concat_notices.py 合并）；
  - data/notices_live.parquet：按（代码，公告日期，公告标题）去重追加，
    幂等。列与冻结的 data/notices.parquet 一致（含 source、pulled_at）。
单次调用，3 次重试。日志 data/fetch_notices_live.log。
本脚本只做到每天拉取落盘；公告进模型特征（回购预案 bb_plan_5d）
要走 Round 2 回测验证，另案处理，不在这里改特征。

用法：
    ./venv/bin/python fetch_notices_live.py [YYYYMMDD]
缺省日期为今天。
"""
import os, sys, time
import json
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone, timedelta
import pandas as pd
import akshare as ak

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("CAISHEN_DATA_DIR") or os.path.join(BASE, "data")
SHARD_DIR = os.path.join(DATA, "shards_notices")
OUT = os.path.join(DATA, "notices_live.parquet")
LOGF = os.path.join(DATA, "fetch_notices_live.log")
KEYS = ["代码", "公告日期", "公告标题"]
PULLED_AT = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S+08:00")

CNINFO_URL = "http://www.cninfo.com.cn/new/hisAnnouncement/query"
# 巨潮资讯分市场查：深市 + 沪市（主板都在这两市；北交所不在模型范围）
CNINFO_MARKETS = [("szse", "sz"), ("sse", "sh")]


def log(msg):
    line = f"{datetime.now(timezone(timedelta(hours=8))).strftime('%H:%M:%S')} {msg}"
    with open(LOGF, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    print(line, flush=True)


def _fetch_cninfo(day):
    """巨潮资讯后备：分市场查当日全部公告。返回 DataFrame（与主源同列）
    或 None（失败）。公告类型无对应字段，记 None。"""
    day_iso = f"{day[:4]}-{day[4:6]}-{day[6:]}"
    rows = []
    for column, plate in CNINFO_MARKETS:
        page = 1
        while True:
            form = {"pageNum": page, "pageSize": 30, "column": column,
                    "tabName": "fulltext", "plate": plate, "stock": "",
                    "searchkey": "", "secid": "", "category": "", "trade": "",
                    "seDate": f"{day_iso}~{day_iso}",
                    "sortName": "", "sortType": "", "isHLtitle": "true"}
            data = urllib.parse.urlencode(form).encode()
            req = urllib.request.Request(
                CNINFO_URL, data=data,
                headers={"User-Agent": "Mozilla/5.0",
                         "Content-Type": "application/x-www-form-urlencoded",
                         "Accept": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
            except Exception as e:  # noqa: BLE001
                log(f"cninfo {column} page{page} FAIL {repr(e)[:200]}")
                return None
            ann = payload.get("announcements") or []
            for a in ann:
                try:
                    ts = int(a.get("announcementTime") or 0) // 1000
                    d = datetime.fromtimestamp(ts, tz=timezone(timedelta(hours=8)))
                except (TypeError, ValueError, OSError):
                    continue
                if d.strftime("%Y-%m-%d") != day_iso:
                    continue
                url = a.get("adjunctUrl") or ""
                rows.append({
                    "代码": str(a.get("secCode") or "").zfill(6),
                    "名称": a.get("secName") or "",
                    "公告标题": a.get("announcementTitle") or "",
                    "公告类型": None,
                    "公告日期": day_iso,
                    "网址": ("https://static.cninfo.com.cn/" + url) if url else "",
                })
            total = payload.get("totalAnnouncement") or 0
            if not ann or page * 30 >= total:
                break
            page += 1
    if not rows:
        return None
    df = pd.DataFrame(rows, columns=["代码", "名称", "公告标题", "公告类型",
                                     "公告日期", "网址"])
    return df


def main():
    day = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1].isdigit() else date.today().strftime("%Y%m%d")
    dt = datetime.strptime(day, "%Y%m%d")  # validate
    day_iso = dt.strftime("%Y-%m-%d")
    os.makedirs(SHARD_DIR, exist_ok=True)
    log(f"START day={day}")
    df = None
    last_err = None
    source = "akshare:stock_notice_report"
    for attempt in range(3):
        try:
            df = ak.stock_notice_report(symbol="全部", date=day)
            break
        except Exception as e:  # noqa: BLE001
            last_err = repr(e)[:300]
            log(f"try{attempt+1} FAIL {last_err}")
            time.sleep(10 * (attempt + 1))
    if df is None:
        log(f"primary EM failed ({last_err}); trying CNINFO fallback")
        df = _fetch_cninfo(day)
        if df is not None:
            source = "cninfo:hisAnnouncement/query"
            log(f"CNINFO fallback ok: {len(df)} rows")
    if df is None:
        log(f"DONE day={day} status=fail error={last_err}")
        print(f"DONE day={day} status=fail", flush=True)
        return 1
    df = df.copy()
    df["source"] = source
    df["pulled_at"] = PULLED_AT
    n_new = len(df)
    df.to_parquet(os.path.join(SHARD_DIR, f"{day_iso}.parquet"), index=False)
    total = None
    if n_new:
        if os.path.exists(OUT):
            old = pd.read_parquet(OUT)
            merged = pd.concat([old, df], ignore_index=True)
        else:
            merged = df
        merged = merged.drop_duplicates(subset=KEYS, keep="last")
        merged = merged.sort_values(["公告日期", "代码"]).reset_index(drop=True)
        merged.to_parquet(OUT, index=False)
        total = len(merged)
    else:
        total = len(pd.read_parquet(OUT)) if os.path.exists(OUT) else 0
    log(f"DONE day={day} status=ok new_rows={n_new} total_rows={total}")
    print(f"DONE day={day} status=ok new_rows={n_new} total_rows={total}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
