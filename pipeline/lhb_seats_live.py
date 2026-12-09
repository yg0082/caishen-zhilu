"""龙虎榜席位单日合并（每日补齐管线专用）。

复用现有的 fetch_lhb_seats.py：import 导入它的 fetch_day() 取当日席位分片
（buy/sell 各一次东财 datacenter 调用），再把当日两个分片合并进
data/lhb_seats_live.parquet。
不要跑 concat_lhb_seats.py（它会覆盖冻结的 lhb_seats.parquet）。
import fetch_lhb_seats 本身没有写副作用（只加载 checkpoint、建分片目录）；
fetch_day() 只写当日分片到 data/shards_lhb_seats/，不碰 checkpoint 文件
（checkpoint 只有 fetch_lhb_seats.main() 里的 save_ckpt() 才写）。

去重键更正（实测依据，见下）：任务原定的 (code,trade_date,side) 不能用——
2026-11-30 全天 1000 行里 830 行在该键上重复（同一只股同一天同一方向有
5 个席位）。进一步，(code,trade_date,side,OPERATEDEPT_CODE) 仍有 194 行
重复，(TRADE_ID,OPERATEDEPT_CODE,side) 仍有 81 行重复：因为多个“机构专用”
席位共用 OPERATEDEPT_CODE=0，仅靠 BUY/SELL/NET 金额区分，源端没有稳定的
行级唯一键。因此幂等去重用整行去重（除 pulled_at 外的全部列），
keep="last"：同一天重拉返回完全相同的行即去重；东财若修正了某金额，
新行会与旧行并存（源端无行键，无法更精确地识别同一席位）。

用法：
    ./venv/bin/python lhb_seats_live.py [YYYYMMDD]
缺省日期为今天。先确保当日已在交易日表（在 AKShare 交易日历里且表里
没有就追加；日历取不到则不追加、只记日志）。
输出 data/lhb_seats_live.parquet，列与冻结的 lhb_seats.parquet 一致。
当日无上榜股（分片 0 行）时记日志退出 0。日志 data/lhb_seats_live.log。
"""
import os, sys
from datetime import date, datetime, timezone, timedelta
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fetch_lhb_seats as fl  # noqa: E402 - 复用其 fetch_day()

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("CAISHEN_DATA_DIR") or os.path.join(BASE, "data")
OUT = os.path.join(DATA, "lhb_seats_live.parquet")
LOGF = os.path.join(DATA, "lhb_seats_live.log")
TD_CSV = os.path.join(DATA, "trading_days_2021_2026.csv")
SHARD_DIR = os.path.join(DATA, "shards_lhb_seats")

# 与 concat_lhb_seats.py 一致的类型处理
NUM = ["CHANGE_RATE", "CLOSE_PRICE", "ACCUM_AMOUNT", "ACCUM_VOLUME", "BUY", "SELL", "NET",
       "RISE_PROBABILITY_3DAY", "TOTAL_BUYER_SALESTIMES_3DAY", "TOTAL_BUYRIO", "TOTAL_SELLRIO"]
STR = ["SECURITY_CODE", "SECUCODE", "TRADE_DATE", "OPERATEDEPT_CODE", "OPERATEDEPT_NAME",
       "EXPLANATION", "CHANGE_TYPE", "OPERATEDEPT_CODE_OLD", "TRADE_ID",
       "code", "trade_date", "side", "source", "pulled_at"]


def log(msg):
    line = f"{datetime.now(timezone(timedelta(hours=8))).strftime('%H:%M:%S')} {msg}"
    with open(LOGF, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    print(line, flush=True)


def ensure_trading_day(day_iso):
    """当日已在交易日表则不动；否则查 AKShare 交易日历，在历里就追加一行。"""
    try:
        td = pd.read_csv(TD_CSV, dtype=str)["trade_date"].astype(str).tolist()
    except Exception as e:  # noqa: BLE001
        log(f"WARN cannot read trading-days csv: {repr(e)[:150]}")
        return
    if day_iso in td:
        return
    try:
        import akshare as ak
        cal_fn = getattr(ak, "calendar_trade_date_hist_sina", None) or getattr(
            ak, "tool_trade_date_hist_sina")
        cal = {str(d).replace("-", "") for d in cal_fn()["trade_date"]}
    except Exception as e:  # noqa: BLE001
        log(f"WARN calendar fetch failed, not appending {day_iso}: {repr(e)[:150]}")
        return
    if day_iso.replace("-", "") not in cal:
        log(f"NOTE {day_iso} not in trading calendar; not appended")
        return
    td.append(day_iso)
    pd.DataFrame({"trade_date": sorted(set(td))}).to_csv(TD_CSV, index=False)
    log(f"APPENDED trading day {day_iso} to {TD_CSV}")


def main():
    day = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1].isdigit() else date.today().strftime("%Y%m%d")
    dt = datetime.strptime(day, "%Y%m%d")  # validate
    day_iso = dt.strftime("%Y-%m-%d")
    log(f"START day={day}")
    ensure_trading_day(day_iso)
    results = {}
    for side in ("buy", "sell"):
        try:
            res = fl.fetch_day(day_iso, side)
        except Exception as e:  # noqa: BLE001
            res = {"status": "fail", "error": repr(e)[:300]}
        results[side] = res
        log(f"fetch {day_iso} {side}: {res}")
    if all(r.get("status") != "ok" for r in results.values()):
        log(f"FAIL day={day} both sides failed")
        print(f"FAIL day={day}", flush=True)
        return 1
    frames = []
    for side in ("buy", "sell"):
        p = os.path.join(SHARD_DIR, f"{day_iso}_{side}.parquet")
        if os.path.exists(p):
            df = pd.read_parquet(p)
            if len(df):
                frames.append(df)
    if not frames:
        log(f"EMPTY day={day} (no LHB seats published yet or no listed stocks); exit 0")
        print(f"EMPTY day={day}", flush=True)
        return 0
    new_df = pd.concat(frames, ignore_index=True)
    for c in NUM:
        if c in new_df.columns:
            new_df[c] = pd.to_numeric(new_df[c], errors="coerce").astype(float)
    for c in STR:
        if c in new_df.columns:
            new_df[c] = new_df[c].astype(str).replace("nan", None).replace("None", None)
    # 幂等去重：整行去重（除 pulled_at 外全部列）。见模块 docstring：源端无行级唯一键。
    dedup_cols = [c for c in new_df.columns if c != "pulled_at"]
    if os.path.exists(OUT):
        old = pd.read_parquet(OUT)
        merged = pd.concat([old, new_df], ignore_index=True)
    else:
        merged = new_df
    before = len(merged)
    merged = merged.drop_duplicates(subset=dedup_cols, keep="last")
    merged = merged.sort_values(["trade_date", "code", "side"]).reset_index(drop=True)
    merged.to_parquet(OUT, index=False)
    failed = [s for s, r in results.items() if r.get("status") != "ok"]
    log(f"MERGED day={day} new_rows={len(new_df)} total_rows={len(merged)} "
        f"(dedup dropped {before - len(merged)}) failed_sides={failed} -> {OUT}")
    print(f"OK day={day} new_rows={len(new_df)} total_rows={len(merged)} "
          f"failed_sides={failed}", flush=True)
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
