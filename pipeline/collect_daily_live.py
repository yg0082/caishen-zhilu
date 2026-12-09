"""每日补齐总驱动（A 股决策大模型“每日自动补齐”管线）。

用法：
    ./venv/bin/python collect_daily_live.py [YYYYMMDD]
缺省日期为今天。按顺序做：
  (a) 判断交易日，非交易日静默退出 0（复用 collect_opening.is_trading_day）；
  (b) 如当日不在交易日表，查 AKShare 交易日历确认后追加一行
      （只追加、不改已有行）；
  (c) 修 SZSE 空分片陷阱：删 data/shards_margin/2026-11-30_szse.parquet
      （0 行却被 checkpoint 记 ok）+ checkpoint 里该条目，
      放在回补之前做，让以后的 fetch_margin.py 重跑能重新拉该分片；
  (d) 当日开盘量缺口重试以后台脱离方式启动（retry_opening.py，5 线程），
      不挡主流程（用户 2026-12-02 定：每天 20:00 前必须跑完并更新空间、GitHub APP 与网页版）；
  (e) 跑 fetch_daily_live.py、fetch_margin_summary_live.py、
      fetch_fundflow_live.py、lhb_seats_live.py、fetch_block_trade_live.py、
      fetch_restricted_live.py、fetch_holders_live.py、fetch_notices_live.py、
      fetch_etf_scale_live.py（新增 5 路：大宗交易、限售解禁、股东户数、
      公告、深市 ETF 份额；用户 2026-12-03 定：所有数据 20:00 前拉完，
      故新路必须在管线内跑完，不只靠重试循环；单路均约数秒~30 秒，
      不拖 20:00）；
  (f) 回补近 3 个交易日的缺口：对每个输入（日线、两融汇总、资金流、
      龙虎榜席位、大宗交易、公告），读 _live 文件的日期列查最近 3 个
      交易日哪些日期缺失，再对缺失的日期逐个补拉（只补能拿到历史的；
      开盘量过期无法补，只能当天；限售解禁/股东户数/深市 ETF 份额是
      窗口型或快照型，无按日缺口概念，(e) 当日已拉过，(f) 不再逐日补拉，
      失败由重试循环补跑）。回补失败记日志、不阻断当天主流程；
  (g) 汇总打印每步的行数/成功/失败，写 data/collect_daily_live.log。

任何一步失败不阻断后续步骤（记日志继续跑），最后返回码反映是否有失败
（0=全部成功，1=有失败）。不要碰 10:00 的 opening-collector cron。
单实例锁：data/.collect_daily_live.lock（flock 非阻塞；已在跑则退出 2）。

耗时提示：开盘量重试后台跑（全市场约 40-90 分钟，不计入主流程耗时）；日线 4 线程约 20-30 分钟/天，
资金流 8 线程约 10-20 分钟；首次跑回补 3 天的日线，整驱动约 2-3 小时，
适合收盘后夜间跑。
"""
import fcntl
import os, subprocess, sys
from datetime import date, datetime, timezone, timedelta
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import collect_opening as co  # noqa: E402 - 复用 is_trading_day()

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("CAISHEN_DATA_DIR") or os.path.join(BASE, "data")
LOGF = os.path.join(DATA, "collect_daily_live.log")
TD_CSV = os.path.join(DATA, "trading_days_2021_2026.csv")
LOCKF = os.path.join(DATA, ".collect_daily_live.lock")
PY = sys.executable
BACKFILL_DAYS = 3
# 覆盖阈值（与 retry_missing_daily.py 的 DAILY_MIN/FUNDFLOW_MIN 一致，
# 不要各改各的）：当日行数够了就跳过重拉，不再全量重拉。
DAILY_MIN = 5000
FUNDFLOW_MIN = 3000
# 单步超时（秒；与 retry_missing_daily.py 的 TIMEOUTS 一致）：源头全死时
# 别让某一步无限烧掉整个晚上，超时记 FAIL 继续跑，重试循环再补。
STEP_TIMEOUTS = {"fetch_daily_live": 3600, "fetch_fundflow_live": 1800}
# SZSE 空分片陷阱（2026-11-30 深市两融分片 0 行却被 checkpoint 记 ok）
TRAP_SHARD = os.path.join(DATA, "shards_margin", "2026-11-30_szse.parquet")
TRAP_CKPT = os.path.join(DATA, "shards_margin", "_checkpoint.json")
TRAP_KEY = "2026-11-30_szse"

RESULTS = []  # (step, ok_bool, detail)


def log(msg):
    line = f"{datetime.now(timezone(timedelta(hours=8))).strftime('%H:%M:%S')} {msg}"
    with open(LOGF, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    print(line, flush=True)


def run_step(name, cmd, timeout=None):
    """跑一个子脚本；返回 (ok, detail)。失败不抛异常，由调用方记录后继续。"""
    log(f"STEP {name}: {' '.join(cmd)}")
    t0 = datetime.now()
    try:
        with open(LOGF, "a", encoding="utf-8") as lf:
            lf.write(f"--- {name} output ---\n")
            lf.flush()
            p = subprocess.run(cmd, stdout=lf, stderr=subprocess.STDOUT,
                               timeout=timeout)
        el = (datetime.now() - t0).total_seconds()
        ok = p.returncode == 0
        detail = f"rc={p.returncode} {el:.0f}s"
        log(f"STEP {name}: {'OK' if ok else 'FAIL'} ({detail})")
        RESULTS.append((name, ok, detail))
        return ok, detail
    except Exception as e:  # noqa: BLE001 - 超时等也记失败继续跑
        detail = f"EXC {repr(e)[:200]}"
        log(f"STEP {name}: FAIL ({detail})")
        RESULTS.append((name, False, detail))
        return False, detail


def ensure_trading_day(day_iso):
    """(b) 当日不在交易日表时，查日历确认后追加。返回 True/False（是否在表里）。"""
    td = pd.read_csv(TD_CSV, dtype=str)["trade_date"].astype(str).tolist()
    if day_iso in td:
        return True
    try:
        import akshare as ak
        cal_fn = getattr(ak, "calendar_trade_date_hist_sina", None) or getattr(
            ak, "tool_trade_date_hist_sina")
        cal = {str(d).replace("-", "") for d in cal_fn()["trade_date"]}
    except Exception as e:  # noqa: BLE001
        log(f"WARN calendar fetch failed, cannot confirm {day_iso}: {repr(e)[:150]}")
        return False
    if day_iso.replace("-", "") not in cal:
        log(f"NOTE {day_iso} not in trading calendar; not appended")
        return False
    td.append(day_iso)
    pd.DataFrame({"trade_date": sorted(set(td))}).to_csv(TD_CSV, index=False)
    log(f"APPENDED trading day {day_iso} to {TD_CSV}")
    return True


def last_trading_days(target_iso, n=BACKFILL_DAYS):
    """交易日表里 <= target 的最近 n 个交易日（ISO 日期）。"""
    td = pd.read_csv(TD_CSV, dtype=str)["trade_date"].astype(str).tolist()
    td = sorted(set(td))
    past = [d for d in td if d <= target_iso]
    return past[-n:]


def present_dates(parquet_path, date_col, fmt):
    """读 _live 文件的日期列，返回 ISO 日期集合。文件不存在返回空集。
    fmt: 'iso'（YYYY-MM-DD）或 'compact'（YYYYMMDD）。"""
    if not os.path.exists(parquet_path):
        return set()
    try:
        df = pd.read_parquet(parquet_path, columns=[date_col])
    except Exception as e:  # noqa: BLE001
        log(f"WARN cannot read {parquet_path}: {repr(e)[:150]}")
        return set()
    vals = df[date_col].astype(str).str.strip().tolist()
    out = set()
    for v in vals:
        if fmt == "compact":
            v = f"{v[:4]}-{v[4:6]}-{v[6:]}" if len(v) >= 8 and "-" not in v else v
        out.add(v[:10])
    return out


def count_on_date(path, date_col, day_compact):
    """parquet 里某日期的行数；文件不存在返回 -1。
    口径与 retry_missing_daily._count_on_date 一致（日期列解析后比对）。"""
    if not os.path.exists(path):
        return -1
    try:
        df = pd.read_parquet(path, columns=[date_col])
        vals = pd.to_datetime(df[date_col], errors="coerce")
        return int((vals.dt.strftime("%Y%m%d") == day_compact).sum())
    except Exception as e:  # noqa: BLE001
        log(f"WARN read {path}: {repr(e)[:150]}")
        return -1


def fix_szse_trap():
    """(c) 删 2026-11-30 SZSE 空分片 + checkpoint 条目（若存在）。"""
    import json
    removed = []
    if os.path.exists(TRAP_SHARD):
        os.remove(TRAP_SHARD)
        removed.append("shard")
    if os.path.exists(TRAP_CKPT):
        try:
            ckpt = json.load(open(TRAP_CKPT, encoding="utf-8"))
        except Exception as e:  # noqa: BLE001
            log(f"WARN cannot read margin checkpoint: {repr(e)[:150]}")
            ckpt = None
        if ckpt is not None and TRAP_KEY in ckpt:
            del ckpt[TRAP_KEY]
            tmp = TRAP_CKPT + ".tmp"
            json.dump(ckpt, open(tmp, "w", encoding="utf-8"), ensure_ascii=False)
            os.replace(tmp, TRAP_CKPT)
            removed.append("checkpoint entry")
    if removed:
        log(f"FIX SZSE trap: removed {', '.join(removed)} for {TRAP_KEY}")
    else:
        log("FIX SZSE trap: nothing to remove (already fixed)")
    RESULTS.append(("fix_szse_trap", True, ",".join(removed) if removed else "already-fixed"))


def backfill(target_iso):
    """(f) 回补近 3 个交易日的缺口。每个输入读 _live 文件日期列查缺失，
    缺失的日期逐个补拉；失败记日志、不阻断。开盘量过期无法补。"""
    days = last_trading_days(target_iso, BACKFILL_DAYS)
    log(f"BACKFILL window (last {BACKFILL_DAYS} trading days <= {target_iso}): {days}")
    if not days:
        log("BACKFILL: no trading days in window; skip")
        return
    # 日线：逐日补拉
    present = present_dates(os.path.join(DATA, "daily_bars_live.parquet"), "date", "iso")
    for d in days:
        if d not in present:
            run_step(f"backfill_daily_{d}",
                     [PY, os.path.join(BASE, "fetch_daily_live.py"), d.replace("-", "")])
        else:
            log(f"BACKFILL daily {d}: present, skip")
    # 两融汇总：逐日补拉
    present = present_dates(os.path.join(DATA, "margin_summary_sse_live.parquet"),
                            "信用交易日期", "compact")
    for d in days:
        if d not in present:
            run_step(f"backfill_margin_{d}",
                     [PY, os.path.join(BASE, "fetch_margin_summary_live.py"), d.replace("-", "")])
        else:
            log(f"BACKFILL margin {d}: present, skip")
    # 资金流：接口每次返回整个 ~121 天窗口，一次重拉即可覆盖全部缺失日期
    present = present_dates(os.path.join(DATA, "fundflow_live.parquet"), "date", "iso")
    missing_ff = [d for d in days if d not in present]
    if missing_ff:
        log(f"BACKFILL fundflow missing dates: {missing_ff}; re-pull full window once")
        ok, _ = run_step("backfill_fundflow_window",
                         [PY, os.path.join(BASE, "fetch_fundflow_live.py"),
                          target_iso.replace("-", "")])
        if ok:
            present = present_dates(os.path.join(DATA, "fundflow_live.parquet"), "date", "iso")
            still = [d for d in missing_ff if d not in present]
            log(f"BACKFILL fundflow after re-pull: still missing {still}" if still
                else "BACKFILL fundflow after re-pull: all covered")
    else:
        log("BACKFILL fundflow: all covered, skip")
    # 龙虎榜席位：逐日补拉
    present = present_dates(os.path.join(DATA, "lhb_seats_live.parquet"), "trade_date", "iso")
    for d in days:
        if d not in present:
            run_step(f"backfill_lhb_{d}",
                     [PY, os.path.join(BASE, "lhb_seats_live.py"), d.replace("-", "")])
        else:
            log(f"BACKFILL lhb {d}: present, skip")
    # 大宗交易：逐日补拉（接口支持起止日期，可回补；单日窗口对未开盘日
    # 会报错，(f) 只补过去 3 个交易日，无此问题）
    present = present_dates(os.path.join(DATA, "block_trade_live.parquet"), "交易日期", "iso")
    for d in days:
        if d not in present:
            run_step(f"backfill_block_trade_{d}",
                     [PY, os.path.join(BASE, "fetch_block_trade_live.py"), d.replace("-", "")])
        else:
            log(f"BACKFILL block_trade {d}: present, skip")
    # 公告：逐日补拉（接口按日期取，可回补）
    present = present_dates(os.path.join(DATA, "notices_live.parquet"), "公告日期", "iso")
    for d in days:
        if d not in present:
            run_step(f"backfill_notices_{d}",
                     [PY, os.path.join(BASE, "fetch_notices_live.py"), d.replace("-", "")])
        else:
            log(f"BACKFILL notices {d}: present, skip")
    # 限售解禁 / 股东户数 / 深市 ETF 份额：窗口型或快照型，无按日缺口概念；
    # 步骤 (e) 当日已拉过，若 (e) 失败由重试循环补跑，此处不再逐日补拉。
    log("BACKFILL restricted/holders/etf_scale: window/snapshot type, covered by step (e) + retry; skip")
    log("BACKFILL opening: cannot backfill (auction data expires same day); skipped by design")


def main():
    day = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1].isdigit() else date.today().strftime("%Y%m%d")
    dt = datetime.strptime(day, "%Y%m%d")  # validate
    day_iso = dt.strftime("%Y-%m-%d")
    t_start = datetime.now()
    log(f"===== collect_daily_live START day={day} =====")
    lockfh = open(LOCKF, "w")
    try:
        fcntl.flock(lockfh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("another collect_daily_live is running; exit 2")
        print("another collect_daily_live is running; exit 2", flush=True)
        return 2
    # (a) 交易日判断
    if not co.is_trading_day(day):
        log(f"非交易日 {day}，静默退出")
        print(f"非交易日 {day}，跳过", flush=True)
        return 0
    log(f"trading day confirmed: {day}")
    RESULTS.append(("is_trading_day", True, day))
    # (b) 交易日表
    ensure_trading_day(day_iso)
    RESULTS.append(("ensure_trading_day", True, day_iso))
    # (c) SZSE 空分片陷阱（回补之前）
    fix_szse_trap()
    # (d) 开盘量缺口重试：后台脱离跑，不挡主流程（用户 2026-12-02 定：
    # 每天 20:00 前必须跑完并更新空间、GitHub APP 与网页版）。已在跑则不重复起；主流程直接用
    # 现有 CSV 里的开盘量（缺多少后台慢慢补）。重试写盘是原子的
    # （tmp + os.replace），特征构建不会读到写一半的文件。
    failed_path = os.path.join(DATA, f"opening_{day}.failed.txt")
    if not os.path.exists(failed_path):
        log("STEP retry_opening: no failed file; skip")
        RESULTS.append(("retry_opening", True, "no-failed-file"))
    else:
        already = subprocess.run(["pgrep", "-f", "retry_opening.py"],
                                 capture_output=True, text=True).stdout.strip()
        if already:
            log(f"STEP retry_opening: already running ({already}); skip launch")
            RESULTS.append(("retry_opening", True, "already-running"))
        else:
            retry_log = os.path.join(DATA, f"retry_opening_{day}.log")
            with open(retry_log, "ab") as lf:
                subprocess.Popen([PY, os.path.join(BASE, "retry_opening.py"), day],
                                 stdout=lf, stderr=subprocess.STDOUT,
                                 stdin=subprocess.DEVNULL, start_new_session=True,
                                 cwd=BASE)
            log(f"STEP retry_opening: launched detached in background (log {retry_log})")
            RESULTS.append(("retry_opening", True, "detached-background"))
    # (e) 当日九路补齐（新增 5 路：大宗交易、限售解禁、股东户数、公告、
    # 深市 ETF 份额；均约数秒~30 秒，20:00 前跑完）
    # 2026-12-09：日线/资金流覆盖够了就跳过，不再全量重拉（12-09 晚资金流
    # 19:29 全量重拉时当日已有 3006 行，白白烧 20 分钟以上还撞限流）。
    n_daily = count_on_date(os.path.join(DATA, "daily_bars_live.parquet"), "date", day)
    if n_daily >= DAILY_MIN:
        log(f"STEP fetch_daily_live: SKIP already {n_daily} rows for {day} >= {DAILY_MIN}")
        RESULTS.append(("fetch_daily_live", True, f"skip-covered-{n_daily}"))
    else:
        run_step("fetch_daily_live", [PY, os.path.join(BASE, "fetch_daily_live.py"), day],
                 timeout=STEP_TIMEOUTS["fetch_daily_live"])
    run_step("fetch_margin_summary_live",
             [PY, os.path.join(BASE, "fetch_margin_summary_live.py"), day])
    n_ff = count_on_date(os.path.join(DATA, "fundflow_live.parquet"), "date", day)
    if n_ff >= FUNDFLOW_MIN:
        log(f"STEP fetch_fundflow_live: SKIP already {n_ff} rows for {day} >= {FUNDFLOW_MIN}")
        RESULTS.append(("fetch_fundflow_live", True, f"skip-covered-{n_ff}"))
    else:
        run_step("fetch_fundflow_live", [PY, os.path.join(BASE, "fetch_fundflow_live.py"), day],
                 timeout=STEP_TIMEOUTS["fetch_fundflow_live"])
    run_step("lhb_seats_live", [PY, os.path.join(BASE, "lhb_seats_live.py"), day])
    run_step("fetch_block_trade_live", [PY, os.path.join(BASE, "fetch_block_trade_live.py"), day])
    run_step("fetch_restricted_live", [PY, os.path.join(BASE, "fetch_restricted_live.py"), day])
    run_step("fetch_holders_live", [PY, os.path.join(BASE, "fetch_holders_live.py"), day])
    run_step("fetch_notices_live", [PY, os.path.join(BASE, "fetch_notices_live.py"), day])
    run_step("fetch_etf_scale_live", [PY, os.path.join(BASE, "fetch_etf_scale_live.py"), day])
    # (f) 回补近 3 个交易日
    backfill(day_iso)
    # (g) 汇总
    el = (datetime.now() - t_start).total_seconds()
    nfail = sum(1 for _, ok, _ in RESULTS if not ok)
    log("===== SUMMARY =====")
    for name, ok, detail in RESULTS:
        log(f"  {'OK  ' if ok else 'FAIL'} {name}: {detail}")
    log(f"===== collect_daily_live DONE day={day} steps={len(RESULTS)} "
        f"failed={nfail} elapsed={el:.0f}s =====")
    print(f"DONE day={day} failed_steps={nfail}/{len(RESULTS)} elapsed={el:.0f}s", flush=True)
    return 0 if nfail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
