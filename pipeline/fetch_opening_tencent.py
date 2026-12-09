"""用腾讯分时接口补抓开盘量（东财限流时的后补接口）。

背景（2026-12-08 实测）：东财 push2 trends2 当天全天限流/回空，
1184 只开盘量抓不到；push2his 同样不通。腾讯
ifzq.gtimg.cn/appstock/app/kline/mkline?param=<mkt><code>,m1,,320
的 1 分钟线第一根（09:30）就是集合竞价那根：四价合一等于开盘价，
成交量（手）与东财开盘量逐只完全一致，4 只抽查全对：
  002197 腾讯 42878 手 = 东财 42878 手，open 10.50
  000001 腾讯 11066 手 = 东财 11066 手，open 12.16
  600519 腾讯  585 手 = 东财   585 手，open 1535.00
  000711 腾讯 71387 手 = 东财 71387 手，open 4.70
金额 = 成交量(手) x 开盘价 x 100，与东财基本一致（000001 差 145 元，
0.001%）。09:15 价取昨收、09:25 价取开盘价，与东财口径一致
（东财 09:15 bar 收盘 = 昨收，09:25 bar 收盘 = 开盘价）。

注意：新浪 5 分钟线首根是集合竞价量的约 10 倍，绝不能冒充开盘量；
腾讯这路是 1 分钟线 09:30 那根，定义相同，才可用。

用法：./venv/bin/python fetch_opening_tencent.py [YYYYMMDD]
读 data/opening_<today>.failed.txt，找回的行按 collect_opening.py
的列格式并进 data/opening_<today>.csv（原子写盘），剩下的写回
failed.txt。找回的行打上 source=tencent（单独记在
data/opening_<today>.tencent.txt，不改主 CSV 列结构）。
"""
import json
import os
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date

import pandas as pd

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("CAISHEN_DATA_DIR") or os.path.join(BASE_DIR, "data")
WORKERS = 10
URL = ("https://ifzq.gtimg.cn/appstock/app/kline/mkline"
       "?param={mkt}{code},m1,,320")


def _mkt(code: str) -> str:
    # 北交所 92xxxx / 43xxxx 必须用 bj 前缀（2026-12-08 实测：误判成 sh 会
    # 返回空，21 只北交所全失败）；9 开头其他是上交所。
    if code.startswith(("92", "43")):
        return "bj"
    if code.startswith(("6", "9")):
        return "sh"
    if code.startswith(("4", "8")):
        return "bj"
    return "sz"


def fetch_one(code: str, today_str: str):
    """取腾讯 1 分钟线 09:30 那根（集合竞价），返回 collect_opening 同格式 row。"""
    mkt = _mkt(code)
    req = urllib.request.Request(
        URL.format(mkt=mkt, code=code),
        headers={"User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                "AppleWebKit/537.36 (KHTML, like Gecko) "
                                "Chrome/120.0 Safari/537.36")})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as e:  # noqa: BLE001
        return None, f"tencent {type(e).__name__}: {str(e)[:100]}"
    try:
        node = data["data"][f"{mkt}{code}"]
        bars = [b for b in node["m1"] if b[0].startswith(today_str)]
        bar30 = next((b for b in bars if b[0].endswith("0930")), None)
        if bar30 is None:
            return None, "tencent no 0930 bar today"
        # bar: [时间, 开, 收, 高, 低, 成交量(手), {}, ...]，09:30 四价合一
        open_price = float(bar30[1])
        vol_hands = int(float(bar30[5]))
        qt = node["qt"][f"{mkt}{code}"]
        prev_close = float(qt[4])
        if open_price <= 0 or vol_hands < 0:
            return None, f"tencent bad bar0930 open={open_price} vol={vol_hands}"
        return {
            "code": code,
            "date": today_str,
            "open_price": open_price,
            "prev_close": prev_close,
            "open_pct": round((open_price / prev_close - 1) * 100, 2),
            "auction_volume_hands": vol_hands,
            "auction_amount_yuan": float(vol_hands * open_price * 100),
            "auction_0915_price": prev_close,
            "auction_0925_price": open_price,
        }, ""
    except Exception as e:  # noqa: BLE001
        return None, f"tencent parse {type(e).__name__}: {str(e)[:100]}"


SINA_KLINE_URL = ("http://money.finance.sina.com.cn/quotes_service/api/"
                    "json_v2.php/CN_MarketData.getKLineData"
                    "?symbol={mkt}{code}&scale=5&ma=5&datalen=120")


def fetch_one_sina_arith(code: str, today_str: str):
    """后补第二级：无 09:30 bar 的股，集合竞价量 = 新浪首根 5 分钟量
    － 腾讯 09:31-09:35 量（2026-12-08 实测：002198 两边恰好相等，
    集合竞价量就是 0；300915 差 21 手）。

    只有新浪首根量 >= 腾讯 09:31-09:35 量才填（差值为负说明两源
    对不上，如 688767 新浪数据异常，直接跳过不填）。北交所腾讯
    无分钟线，也跳过。返回与 fetch_one 相同的 row 字典。
    """
    mkt = _mkt(code)
    try:
        req = urllib.request.Request(
            SINA_KLINE_URL.format(mkt=mkt, code=code),
            headers={"User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                                    "Chrome/120.0 Safari/537.36"),
                     "Referer": "https://finance.sina.com.cn"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            sina = json.loads(resp.read().decode("utf-8", errors="replace"))
        today = [b for b in sina if b["day"].startswith(today_str[:4] + "-" +
                 today_str[4:6] + "-" + today_str[6:8])]
        if not today or not today[0]["day"].endswith("09:35:00"):
            return None, "sina no first 5min bar today"
        sina_vol = int(float(today[0]["volume"]))  # 股
        req = urllib.request.Request(
            URL.format(mkt=mkt, code=code),
            headers={"User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                                    "Chrome/120.0 Safari/537.36")})
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        node = data["data"][f"{mkt}{code}"]
        m1 = [b for b in node["m1"] if b[0].startswith(today_str)]
        cont = [b for b in m1 if b[0][8:12] in
                ("0931", "0932", "0933", "0934", "0935")]
        if not cont:
            return None, "sina-arith no tencent 0931-0935 bars"
        cont_shares = int(sum(float(b[5]) for b in cont) * 100)
        diff = sina_vol - cont_shares
        if diff < 0:
            return None, f"sina-arith mismatch sina={sina_vol} tx={cont_shares}"
        qt = node["qt"][f"{mkt}{code}"]
        prev_close = float(qt[4])
        open_price = float(qt[5])
        vol_hands = round(diff / 100)
        return {
            "code": code,
            "date": today_str,
            "open_price": open_price,
            "prev_close": prev_close,
            "open_pct": round((open_price / prev_close - 1) * 100, 2),
            "auction_volume_hands": vol_hands,
            "auction_amount_yuan": float(vol_hands * open_price * 100),
            "auction_0915_price": prev_close,
            "auction_0925_price": open_price,
        }, ""
    except Exception as e:  # noqa: BLE001
        return None, f"sina-arith {type(e).__name__}: {str(e)[:100]}"


def main() -> int:
    today_str = sys.argv[1] if len(sys.argv) > 1 else date.today().strftime("%Y%m%d")
    csv_path = os.path.join(DATA_DIR, f"opening_{today_str}.csv")
    failed_path = os.path.join(DATA_DIR, f"opening_{today_str}.failed.txt")
    src_path = os.path.join(DATA_DIR, f"opening_{today_str}.tencent.txt")
    if not os.path.exists(failed_path):
        print("no failed file; nothing to fetch")
        return 0
    codes = []
    with open(failed_path, encoding="utf-8") as fh:
        for line in fh:
            code = line.split("\t")[0].strip()
            if code:
                codes.append(code)
    print(f"tencent fallback: fetching {len(codes)} codes, {WORKERS} workers")
    if not codes:
        return 0
    rows, failures = [], {}
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = {ex.submit(fetch_one, c, today_str): c for c in codes}
        done = 0
        for f in as_completed(futs):
            row, err = f.result()
            done += 1
            if row:
                rows.append(row)
            else:
                failures[futs[f]] = err
            if done % 200 == 0:
                print(f"  progress {done}/{len(codes)} ok={len(rows)} "
                      f"fail={len(failures)} ({time.time() - t0:.0f}s)")
    if rows:
        old = (pd.read_csv(csv_path, dtype={"code": str})
               if os.path.exists(csv_path) else pd.DataFrame())
        merged = pd.concat([old, pd.DataFrame(rows)], ignore_index=True)
        merged["code"] = merged["code"].astype(str).str.zfill(6)
        merged = merged.drop_duplicates(subset=["code"], keep="last")
        merged = merged.sort_values("code")
        tmp_path = csv_path + ".tmp"
        merged.to_csv(tmp_path, index=False, encoding="utf-8-sig")
        os.replace(tmp_path, csv_path)
        with open(src_path, "w", encoding="utf-8") as fh:
            for r in sorted(rows, key=lambda x: x["code"]):
                fh.write(f"{r['code']}\ttencent\n")
    with open(failed_path, "w", encoding="utf-8") as fh:
        for code in sorted(failures):
            fh.write(f"{code}\t{failures[code]}\n")
    print(f"done: tencent ok={len(rows)} still_failed={len(failures)} "
          f"in {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
