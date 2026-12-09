"""Retry the failed 09:25 opening codes for today, low concurrency, then merge.

Reads data/opening_<today>.failed.txt, retries those codes with 5 workers
(the first full-market pass at 20 workers hit Eastmoney empty-response
rate limiting: 1377/5581 ok, 4204 failed with JSONDecodeError), and merges
the recovered rows into data/opening_<today>.csv without touching the rows
already collected. The main collector overwrites the CSV when run directly,
so this driver backs it up first and merges afterwards.

用户 2026-12-08 定的重试规矩（千方百计要在开盘时间尽量全部抓完）：
  1. 限流了（整轮一支都没回来）就停 5 分钟再试，一直试到抓完为止。
  2. 整整 1 小时一支都没回来，就换后补接口抓：腾讯分时
     ifzq.gtimg.cn/appstock/app/kline/mkline?param=<mkt><code>,m1,,320
     的 1 分钟线第一根（09:30）就是集合竞价那根（四价合一，成交量
     与东财开盘量逐只完全一致，2026-12-08 实测 4 只全对，当天用它
     补回 1156 只），见 fetch_opening_tencent.py；再降到 1 个线程
     单只单只磨东财主路。后补接口只用定义相同的：新浪 5 分钟线
     首根实测是集合竞价量的约 10 倍，绝不能冒充开盘量；同花顺当
     天实测 502，不采。东财另一条线 push2his klt=1 当天实测不通，
     已不用。另：无 09:30 bar 的 7 只经新浪首根 5 分钟量减腾讯
     09:31-09:35 量验证，集合竞价量就是 0（无撮合），可按 0 补；
     北交所 21 只腾讯无分钟线、只能等东财，且模型不含北交所。
  3. 截止改为 17:00（用户 2026-12-08 20:43 定：每个交易日 17 点前
     必须完成；完成不了的，剩下的忽略当天的，不再试）。到 17:00
     还没抓完就停下写回 failed.txt，不卡门。
  4. 每轮结束立刻合并写盘（原子 tmp+os.replace），进程被杀也不丢
     已找回的行——之前整轮跑完才合并，18:01 被杀丢过进度。
  5. 后补触发（用户 2026-12-08 20:43 定）：开盘后 1 小时（10:30）
     东财还没补全，就用腾讯补抓；腾讯还没抓回来的，再用新浪
     算术法（首根 5 分钟量减腾讯 09:31-09:35 量）+ 1 线程磨东财。

Run detached (never background=true exec):
  (setsid python3 retry_opening.py > /tmp/retry_opening_20261130.log 2>&1 < /dev/null &)
Run with the project venv: ~/workspace/a-share-model/venv/bin/python
"""
import os
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import collect_opening as co
import fetch_opening_tencent as fot  # 后补接口：腾讯 1 分钟线 09:30 那根

BASE_DIR = co.BASE_DIR
DATA_DIR = co.DATA_DIR
WORKERS = 5
RATE_LIMIT_PAUSE_S = 300   # 限流整轮无回收：停 5 分钟再试
FALLBACK_AFTER_S = 3600    # 整整 1 小时一支都没回来：换后补接口
FALLBACK_HHMM = (10, 30)   # 开盘后 1 小时（10:30）东财没补全：换腾讯补抓
CUTOFF_HHMM = (17, 00)     # 每个交易日 17:00 前必须完成；完不成的忽略当天


def _past_cutoff() -> bool:
    now = datetime.now()
    return (now.hour, now.minute) >= CUTOFF_HHMM


def _past_fallback_time() -> bool:
    now = datetime.now()
    return (now.hour, now.minute) >= FALLBACK_HHMM


def _merge(csv_path, rows):
    """把本轮找回的行并进 CSV（原子写盘），返回合并后总行数。"""
    old = (pd.read_csv(csv_path, dtype={"code": str})
           if os.path.exists(csv_path) else pd.DataFrame())
    new = pd.DataFrame(rows)
    merged = pd.concat([old, new], ignore_index=True)
    merged["code"] = merged["code"].astype(str).str.zfill(6)
    merged = merged.drop_duplicates(subset=["code"], keep="last")
    merged = merged.sort_values("code")
    tmp_path = csv_path + ".tmp"
    merged.to_csv(tmp_path, index=False, encoding="utf-8-sig")
    os.replace(tmp_path, csv_path)
    return len(merged)


def _write_failed(failed_path, failures):
    with open(failed_path, "w", encoding="utf-8") as fh:
        for code in sorted(failures):
            fh.write(f"{code}\t{failures[code]}\n")


def _run_round(codes, today_str, workers, use_fallback):
    """一轮重试：主路 trends2；后补模式三级：腾讯 1 分钟线 09:30 那根，
    再新浪算术法（首根 5 分钟量减腾讯 09:31-09:35 量），再主路
    1 线程磨。

    返回 (rows, failures)。
    """
    rows, failures = [], {}
    if use_fallback:
        print(f"  fallback round: tencent m1 0930 first for {len(codes)} codes")
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(fot.fetch_one, c, today_str): c for c in codes}
            for f in as_completed(futs):
                row, err = f.result()
                if row:
                    rows.append(row)
                else:
                    failures[futs[f]] = err
        if failures:
            rest = sorted(failures)
            print(f"  fallback tencent ok={len(rows)} fail={len(failures)}; "
                  f"trying sina-arith for remaining {len(rest)}")
            failures = {}
            with ThreadPoolExecutor(max_workers=workers) as ex:
                futs = {ex.submit(fot.fetch_one_sina_arith, c, today_str): c
                        for c in rest}
                for f in as_completed(futs):
                    row, err = f.result()
                    if row:
                        rows.append(row)
                    else:
                        failures[futs[f]] = err
        if failures:
            rest = sorted(failures)
            print(f"  fallback sina-arith ok={len(rows)} fail={len(failures)}; "
                  f"grinding remaining {len(rest)} with 1 worker (trends2)")
            failures = {}
            with ThreadPoolExecutor(max_workers=1) as ex:
                futs = {ex.submit(co.fetch_one, c, today_str): c for c in rest}
                for f in as_completed(futs):
                    row, err = f.result()
                    if row:
                        rows.append(row)
                    else:
                        failures[futs[f]] = err
        return rows, failures
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(co.fetch_one, c, today_str): c for c in codes}
        done = 0
        for f in as_completed(futs):
            row, err = f.result()
            done += 1
            if row:
                rows.append(row)
            else:
                failures[futs[f]] = err
            if done % 500 == 0:
                print(f"  progress {done}/{len(codes)} ok={len(rows)} "
                      f"fail={len(failures)}")
    return rows, failures


def main() -> int:
    today_str = sys.argv[1] if len(sys.argv) > 1 else date.today().strftime("%Y%m%d")
    csv_path = os.path.join(DATA_DIR, f"opening_{today_str}.csv")
    failed_path = os.path.join(DATA_DIR, f"opening_{today_str}.failed.txt")
    backup_path = os.path.join(DATA_DIR, f"opening_{today_str}.first_pass.csv")

    if not os.path.exists(failed_path):
        print("no failed file; nothing to retry")
        return 0
    if os.path.exists(csv_path) and not os.path.exists(backup_path):
        shutil.copy(csv_path, backup_path)
        print(f"backed up {csv_path} -> {backup_path}")

    codes = []
    errors = {}  # 沿用 failed.txt 里原有的失败原因；到截止直接退出时
    with open(failed_path, encoding="utf-8") as fh:  # 不会把文件写空
        for line in fh:
            parts = line.rstrip("\n").split("\t", 1)
            code = parts[0].strip()
            if code:
                codes.append(code)
                errors[code] = parts[1] if len(parts) > 1 else ""
    print(f"retrying {len(codes)} codes with {WORKERS} workers; "
          f"rate-limit pause {RATE_LIMIT_PAUSE_S}s, "
          f"fallback after {FALLBACK_AFTER_S}s of zero recovery, "
          f"cutoff {CUTOFF_HHMM[0]:02d}:{CUTOFF_HHMM[1]:02d}")
    if not codes:
        return 0

    t_start = time.time()
    last_recovery = t_start  # 上一次找回一支的时间；一开始算起
    fallback_on = _past_fallback_time()  # 已过 10:30：直接上腾讯补抓
    total_recovered = 0
    round_no = 0
    remaining = codes
    failures = dict(errors)
    while remaining:
        if _past_cutoff():
            print(f"cutoff {CUTOFF_HHMM[0]:02d}:{CUTOFF_HHMM[1]:02d} reached; "
                  f"stop, {len(remaining)} still missing — ignored for today")
            break
        round_no += 1
        t_round = time.time()
        rows, failures = _run_round(remaining, today_str, WORKERS, fallback_on)
        if rows:
            total = _merge(csv_path, rows)
            total_recovered += len(rows)
            last_recovery = time.time()
            print(f"round {round_no}: ok={len(rows)} still_failed={len(failures)} "
                  f"merged_total={total} ({time.time() - t_round:.0f}s)")
        else:
            print(f"round {round_no}: ok=0 still_failed={len(failures)} "
                  f"({time.time() - t_round:.0f}s) — rate limited, no recovery")
        remaining = sorted(failures)
        if not remaining:
            break
        _write_failed(failed_path, failures)
        if not fallback_on and (_past_fallback_time() or
                                time.time() - last_recovery >= FALLBACK_AFTER_S):
            fallback_on = True
            print(f"switching to fallback (tencent m1 + sina-arith + 1 worker)")
            continue
        if _past_cutoff():
            print(f"cutoff {CUTOFF_HHMM[0]:02d}:{CUTOFF_HHMM[1]:02d} reached; "
                  f"stop, {len(remaining)} still missing — ignored for today")
            break
        print(f"rate-limit pause {RATE_LIMIT_PAUSE_S}s before round {round_no + 1} "
              f"({len(remaining)} left)")
        time.sleep(RATE_LIMIT_PAUSE_S)

    if not remaining:
        if os.path.exists(failed_path):
            os.remove(failed_path)
        print(f"done: all recovered, total_recovered={total_recovered} "
              f"in {(time.time() - t_start) / 60:.1f} min")
    else:
        _write_failed(failed_path, failures)
        print(f"done: retry ok={total_recovered} still_failed={len(remaining)} "
              f"in {(time.time() - t_start) / 60:.1f} min")
    return 0


if __name__ == "__main__":
    sys.exit(main())
