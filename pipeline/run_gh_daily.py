#!/usr/bin/env python3
"""财神指路每日管线 · GitHub Actions 版总驱动 (run_gh_daily.py)。

与本地 run_daily_live_v5.py 的区别（只改执行环境，不改业务规则）：
- 数据目录由环境变量 CAISHEN_DATA_DIR 指定（默认 ../pipeline-data）；
- 用 sys.executable 调子脚本，不依赖本地 venv；
- 不做训练（train_live_daily_v5.py 在 ssbox/Altare 托管模式下本就是空操作，
  训练在 Altare 23:00/03:00 跑，模型由 workflow 从仓库 models/live/ 取）；
- 不做训练表扩展（extend_training_table.py 需要 5.9GB memmap，留在本地/Altare）；
- 不调用 check_new_model.py（模型直接从 checkout 的 models/live/ 取）；
- 跑完 run_daily_live 部分后，继续跑榜单→撤退信号→分析→持仓跟踪→图表→
  空间 JSON→APP 数据（本地这段在 cron 任务体里，本驱动把它写成代码）；
- 空间刷新不在这里做：空间是 Muse 里的 artifact，GitHub 上改不了；
  本驱动只产出 data/space_update_<日期>.json 并 commit，空间由助手侧刷。

用法：python pipeline/run_gh_daily.py [YYYYMMDD]
环境变量：CAISHEN_DATA_DIR（数据目录），CAISHEN_HOME（仓库根），
  GH_SKIP_MARGIN_WAIT=1（跳过等两融，验证用；生产不要设），
  GH_APP_DIR（APP 数据目录，默认仓库根；仓库是扁平布局，没有 github-app 子目录）。
时区：workflow 里统一设 TZ=Asia/Shanghai，日期按北京时间。
只做模拟，绝不投真钱、不接券商。
"""
import os
import subprocess
import sys
import time
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))          # pipeline/
ROOT = os.path.dirname(HERE)                                # 仓库根
PIPE = HERE
DATA = os.environ.get("CAISHEN_DATA_DIR") or os.path.join(ROOT, "pipeline-data")
APP_DIR = os.environ.get("GH_APP_DIR") or ROOT  # 仓库根即 APP 目录（扁平布局，无 github-app 子目录）
PY = sys.executable
T0 = time.time()
LOGF = os.path.join(DATA, "run_gh_daily.log")


def log(msg):
    line = f"[{time.time() - T0:7.1f}s] {msg}"
    print(line, flush=True)
    try:
        with open(LOGF, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")
    except Exception:
        pass


def run_step(name, script, args, abort_on_fail=False):
    """跑一步，返回 True/False。失败不抛异常，由调用方决定是否继续。"""
    cmd = [PY, os.path.join(PIPE, script)] + args
    log(f"STEP {name}: {' '.join(cmd)}")
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=10800,
                           env={**os.environ, "CAISHEN_DATA_DIR": DATA,
                                "CAISHEN_HOME": ROOT})
        tail = (r.stdout or "")[-1500:]
        if tail:
            log(f"  --- {name} output (tail) ---\n{tail}")
        if (r.stderr or "")[-500:]:
            log(f"  --- {name} stderr (tail) ---\n{(r.stderr or '')[-500:]}")
        log(f"STEP {name}: exit={r.returncode}")
        ok = r.returncode == 0
    except Exception as e:
        log(f"STEP {name}: EXCEPTION {e!r}")
        ok = False
    if not ok and abort_on_fail:
        log(f"ABORT: {name} failed")
    return ok


def wait_for_margin(day, interval=300, timeout=3600):
    """等当日两融汇总发布（最多 1 小时；超时未发布则先跑并记下缺两融数据）。"""
    if os.environ.get("GH_SKIP_MARGIN_WAIT") == "1":
        log("margin wait skipped (GH_SKIP_MARGIN_WAIT=1)")
        return False
    deadline = time.time() + timeout
    while True:
        try:
            r = subprocess.run(
                [PY, os.path.join(PIPE, "fetch_margin_summary_live.py"), day],
                capture_output=True, text=True, timeout=300,
                env={**os.environ, "CAISHEN_DATA_DIR": DATA, "CAISHEN_HOME": ROOT})
            out = (r.stdout or "") + (r.stderr or "")
        except Exception as e:
            out = ""
            log(f"  wait_for_margin check error: {e!r}")
        if "OK day=" in out:
            log(f"margin published for {day}; starting now")
            return True
        if time.time() + interval > deadline:
            log(f"margin NOT published after {timeout // 60} min; "
                "proceeding WITHOUT today's margin")
            return False
        log(f"margin not published yet for {day}; waiting {interval // 60} min")
        time.sleep(interval)


def today_bars_count(day):
    """当日 daily_bars_live.parquet 的行数（0=缺失/读不到）。"""
    import pandas as pd
    p = os.path.join(DATA, "daily_bars_live.parquet")
    try:
        df = pd.read_parquet(p, columns=["date"])
        return int((df["date"].astype(str) == f"{day[:4]}-{day[4:6]}-{day[6:]}").sum())
    except Exception as e:
        log(f"  today_bars_count read failed: {e!r}")
        return 0


def daily_bars_fallback(day):
    """当日日线不足时依次试新浪/东财现货后补（东财 push2his 全天限流时的救命路）。
    当日已有 >=5000 行时直接跳过。两个后补脚本都是幂等合并、只写真实行情、不编数。"""
    n = today_bars_count(day)
    log(f"today daily bars rows={n}")
    if n >= 5000:
        return True
    log("daily bars short; trying Sina fallback")
    ok = run_step("bars_sina_fallback", "build_daily_bars_sina_fallback.py", [day])
    n = today_bars_count(day)
    log(f"after Sina fallback rows={n}")
    if n >= 5000:
        return True
    log("still short; trying spot fallback")
    ok = run_step("bars_spot_fallback", "build_daily_bars_spot_fallback.py", [day])
    n = today_bars_count(day)
    log(f"after spot fallback rows={n}")
    return n >= 5000


def main():
    day = sys.argv[1] if len(sys.argv) > 1 else date.today().strftime("%Y%m%d")
    log(f"===== gh daily live run {day} =====")
    log(f"DATA={DATA} APP_DIR={APP_DIR}")
    margin_ok = wait_for_margin(day)
    if not margin_ok:
        log("WARNING: today's margin summary not published; pipeline runs without it")
    results = {}
    if os.environ.get("GH_SKIP_COLLECT") == "1":
        log("collect skipped (GH_SKIP_COLLECT=1; verification only)")
        results["collect"] = True
    else:
        results["collect"] = run_step("collect", "collect_daily_live.py", [day])
    results["bars_fallback"] = daily_bars_fallback(day)
    results["features"] = run_step("features", "build_features_daily.py",
                                   [day, "--refresh-prev-day"], abort_on_fail=True)
    if not results["features"]:
        log(f"RESULTS {results}")
        return 1
    results["alpha158"] = run_step("alpha158", "build_alpha158_daily.py",
                                   [day], abort_on_fail=True)
    if not results["alpha158"]:
        log(f"RESULTS {results}")
        return 1
    # holders 填充必须在打分与增量打包之前；失败中止，禁止 379 全 NaN 打分。
    results["holders_feat"] = run_step(
        "holders_feat", "build_holders_daily.py", [day], abort_on_fail=True)
    if not results["holders_feat"]:
        log(f"RESULTS {results} total {time.time() - T0:.0f}s")
        return 1
    run_step("freshness", "verify_model_freshness.py", [])
    results["score"] = run_step("score", "score_daily_v5.py", [day])
    pkg_ok = run_step("package_inc", "package_incremental.py", [])
    if not pkg_ok:
        log("WARNING: incremental packaging failed; will retry tomorrow")
    # 榜单
    results["board"] = run_step("board", "build_board_data_daily.py", [day])
    board_json = os.path.join(DATA, f"board_data_{day}.json")
    if not results["board"] or not os.path.exists(board_json):
        log("ABORT post-chain: board_data not produced; skip analysis/tracking/app-data")
        log(f"RESULTS {results} total {time.time() - T0:.0f}s")
        return 1
    # 撤退预警 5/6/7（失败不挡后面）
    run_step("exit_signals", "fetch_exit_signals.py", [day])
    results["analysis"] = run_step("analysis", "build_stock_analysis.py", [day])
    results["tracking"] = run_step("tracking", "track_holdings_daily.py", [day])
    results["charts"] = run_step("charts", "build_top5_charts_daily.py", [day])
    results["space_update"] = run_step("space_update", "assemble_space_update.py", [day])
    space_json = os.path.join(DATA, f"space_update_{day}.json")
    if not results["space_update"] or not os.path.exists(space_json):
        log("ABORT app-data: space_update not produced")
        log(f"RESULTS {results} total {time.time() - T0:.0f}s")
        return 1
    # APP 数据（网页版/APP 用；只写 data/ 三个文件）
    app_data_script = os.path.join(APP_DIR, "tools", "build_app_data.py")
    cmd = [PY, app_data_script, "--date", day, "--out", APP_DIR]
    log(f"STEP app_data: {' '.join(cmd)}")
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600,
                           env={**os.environ, "CAISHEN_DATA_DIR": DATA,
                                "CAISHEN_HOME": ROOT})
        log(f"  --- app_data output ---\n{(r.stdout or '')[-1500:]}")
        if (r.stderr or "")[-500:]:
            log(f"  --- app_data stderr ---\n{(r.stderr or '')[-500:]}")
        log(f"STEP app_data: exit={r.returncode}")
        results["app_data"] = r.returncode == 0
    except Exception as e:
        log(f"STEP app_data: EXCEPTION {e!r}")
        results["app_data"] = False
    log(f"RESULTS {results} total {time.time() - T0:.0f}s")
    core = ["collect", "features", "alpha158", "holders_feat", "score", "board",
            "analysis", "tracking", "space_update", "app_data"]
    return 0 if all(results.get(k) for k in core) else 1


if __name__ == "__main__":
    sys.exit(main())
