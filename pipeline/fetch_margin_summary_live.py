"""上交所融资融券汇总单日更新（每日补齐管线专用）。

margin_summary_sse.parquet（上交所汇总，mkt_margin_chg5 的唯一来源）
之前只有一次性探针（fetch_margin.py 的 __main__ 探针段），没有每日更新路径；
本脚本补上这一环。

数据来源（两路，按顺序）：
1. 上交所官网（经 AKShare）：ak.stock_margin_sse(start_date=当日, end_date=当日)，返回 1 行。
2. 东方财富 datacenter-web（第二路，2026-12-09 接入）：
   https://datacenter-web.eastmoney.com/api/data/v1/get
   ?reportName=RPTA_WEB_RZRQ_LSSH&columns=ALL&source=WEB&client=WEB
   &sortColumns=DIM_DATE&sortTypes=-1&pageNumber=1&pageSize=5&filter=(SCDM=007)
   沪市 SCDM=007（东财自家融资融券首页同款接口）。取 DIM_DATE 倒序最近 5 行，
   找到日期等于当日的那一行即拿到；没有则未发布。
   注意：该接口会忽略 DIM_DATE 的 filter 写法，故不用日期 filter，改为取回后比对日期。
   字段映射（单位均为元，与上交所口径一致）：
   DIM_DATE→信用交易日期，RZYE→融资余额，RZMRE→融资买入额，
   RQYL→融券余量，RQYE→融券余量金额，RQMCL→融券卖出量，RZRQYE→融资融券余额。
   验证：2026-12-08 六个数字与上交所版逐元一致
   （融资余额 1148406664559、融资买入额 87454976466、融券余量 3390599848、
   融券余量金额 19386532820、融券卖出量 75173462、融资融券余额 1167793197379）。

注意：当日汇总在收盘后才发布；当日未发布时 AKShare 抛
ValueError("Length mismatch: Expected axis has 0 elements, ...")，
这是“未发布”的信号，不是程序错误：记日志并退出 0，不写空行、不 crash。
（2026-12-01 当日实测即此报错；2026-11-30 次日查询返回 1 行。）
东财路同理：最近 5 行里没有当日即未发布。
两路都没有当日行时返回 not_published，绝不编数。

用法：
    ./venv/bin/python fetch_margin_summary_live.py [YYYYMMDD]
缺省日期为今天。
输出 data/margin_summary_sse_live.parquet：按 信用交易日期 去重追加，幂等。
列与冻结的 data/margin_summary_sse.parquet 一致：
信用交易日期,融资余额,融资买入额,融券余量,融券余量金额,融券卖出量,
融资融券余额,source,pulled_at（日期格式 YYYYMMDD，与冻结文件一致）。
source 列写明实际来源：akshare:stock_margin_sse 或 eastmoney:RPTA_WEB_RZRQ_LSSH。
日志 data/fetch_margin_summary_live.log。
"""
import json
import os, sys, time
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone, timedelta
import pandas as pd
import akshare as ak

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("CAISHEN_DATA_DIR") or os.path.join(BASE, "data")
OUT = os.path.join(DATA, "margin_summary_sse_live.parquet")
LOGF = os.path.join(DATA, "fetch_margin_summary_live.log")
DATE_COL = "信用交易日期"
PULLED_AT = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S+08:00")

EM_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
EM_PARAMS = {
    "reportName": "RPTA_WEB_RZRQ_LSSH",
    "columns": "ALL",
    "source": "WEB",
    "client": "WEB",
    "sortColumns": "DIM_DATE",
    "sortTypes": "-1",
    "pageNumber": "1",
    "pageSize": "5",
    "filter": "(SCDM=007)",
}
EM_COLS = {
    "RZYE": "融资余额",
    "RZMRE": "融资买入额",
    "RQYL": "融券余量",
    "RQYE": "融券余量金额",
    "RQMCL": "融券卖出量",
    "RZRQYE": "融资融券余额",
}
COLS = ["信用交易日期", "融资余额", "融资买入额", "融券余量",
        "融券余量金额", "融券卖出量", "融资融券余额"]


def log(msg):
    line = f"{datetime.now(timezone(timedelta(hours=8))).strftime('%H:%M:%S')} {msg}"
    with open(LOGF, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    print(line, flush=True)


def _fetch_sse(day):
    """上交所官网（经 AKShare）。返回 (status, df_or_errstr)。
    status: ok / not_published / fail。"""
    last_err = None
    for attempt in range(3):
        try:
            df = ak.stock_margin_sse(start_date=day, end_date=day)
            if df is None or len(df) == 0:
                return "not_published", None
            return "ok", df
        except ValueError as e:
            # AKShare 空结果时抛 Length mismatch：当日尚未发布，直接定性，不重试
            if "Length mismatch" in str(e):
                return "not_published", None
            last_err = repr(e)[:300]
        except Exception as e:  # noqa: BLE001
            last_err = repr(e)[:300]
        time.sleep(5 * (attempt + 1))
    return "fail", last_err


def _fetch_eastmoney(day):
    """东财第二路（datacenter-web RPTA_WEB_RZRQ_LSSH，沪市）。
    返回 (status, df_or_errstr)。status: ok / not_published / fail。"""
    last_err = None
    for attempt in range(3):
        try:
            qs = urllib.parse.urlencode(EM_PARAMS)
            req = urllib.request.Request(
                EM_URL + "?" + qs,
                headers={"User-Agent": "Mozilla/5.0",
                         "Accept": "application/json, text/javascript, */*; q=0.01"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"HTTP {resp.status}")
                payload = json.loads(resp.read().decode("utf-8"))
            if not payload.get("success"):
                raise RuntimeError(f"api success=false: {str(payload.get('message'))[:200]}")
            rows = (payload.get("result") or {}).get("data") or []
            if not rows:
                raise RuntimeError("api returned no rows")
            parsed = 0
            for row in rows:
                dim = str(row.get("DIM_DATE") or "")[:10].replace("-", "")
                if len(dim) != 8 or not dim.isdigit():
                    continue
                parsed += 1
                if dim != day:
                    continue
                out = {DATE_COL: day}
                for em_col, cn_col in EM_COLS.items():
                    v = row.get(em_col)
                    if v is None:
                        raise RuntimeError(f"missing field {em_col}")
                    out[cn_col] = int(v)
                return "ok", pd.DataFrame([out], columns=COLS)
            if parsed == 0:
                raise RuntimeError("no parseable DIM_DATE in rows")
            return "not_published", None
        except Exception as e:  # noqa: BLE001
            last_err = repr(e)[:300]
        time.sleep(5 * (attempt + 1))
    return "fail", last_err


def fetch(day):
    """两路取当日汇总行。返回 (status, df_or_None, source_or_None)。
    status: ok / not_published / fail。
    顺序先上交所，失败或未发布再试东财；任一路明确说未发布、另一路没拿到行，
    即按未发布处理；两路都技术失败才报 fail。绝不编数。"""
    s_status, s_res = _fetch_sse(day)
    if s_status == "ok":
        return "ok", s_res, "akshare:stock_margin_sse"
    e_status, e_res = _fetch_eastmoney(day)
    if e_status == "ok":
        return "ok", e_res, "eastmoney:RPTA_WEB_RZRQ_LSSH"
    if s_status == "not_published" or e_status == "not_published":
        return "not_published", None, None
    return "fail", f"sse:{s_status}:{s_res}; eastmoney:{e_status}:{e_res}", None


def main():
    day = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1].isdigit() else date.today().strftime("%Y%m%d")
    datetime.strptime(day, "%Y%m%d")  # validate
    log(f"START day={day}")
    status, res, source = fetch(day)
    if status == "not_published":
        log(f"NOT_PUBLISHED day={day} (SSE summary not released yet); exit 0, nothing written")
        print(f"NOT_PUBLISHED day={day}", flush=True)
        return 0
    if status == "fail":
        log(f"FAIL day={day} {res}")
        print(f"FAIL day={day} {res}", flush=True)
        return 1
    df = res.copy()
    df[DATE_COL] = df[DATE_COL].astype(str)
    df["source"] = source
    df["pulled_at"] = PULLED_AT
    if os.path.exists(OUT):
        old = pd.read_parquet(OUT)
        merged = pd.concat([old, df], ignore_index=True)
    else:
        merged = df
    merged = merged.drop_duplicates(subset=[DATE_COL], keep="last")
    merged = merged.sort_values(DATE_COL).reset_index(drop=True)
    merged.to_parquet(OUT, index=False)
    row = df.iloc[0].to_dict()
    log(f"OK day={day} rows=1 total_rows={len(merged)} source={source} "
        f"融资余额={row.get('融资余额')} 融资融券余额={row.get('融资融券余额')}")
    print(f"OK day={day} total_rows={len(merged)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
