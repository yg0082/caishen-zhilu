#!/usr/bin/env python3
"""本地增量打包 (package_incremental.py)。

每日管线跑完 (打分之后) 调一次, 把新标注的 live 日打包成增量文件,
供 ssbox 下次重训用。纯本地 I/O, 不碰网络、不弹批准卡。
输出: data/incremental/inc_<YYYYMMDD>.parquet, 列 =
  code, date, next_open, next_close, next_ret + 379 列特征
  (v3 375 列顺序 + holders 4 列)。
记录: data/incremental/local_manifest.json (已打包日期、行数、sha256)。

只打包同时满足的日子:
  - 日期晚于冻结集截止日 2026-11-30 (固定值, 不是 features.parquet 的
    最大日期: extend_training_table.py 自 2026-12-08 起会把未标注日也
    追加进训练表, 它的最大日每天往前走; 2026-12-09 查实旧判断 (最大日
    已走到 12-09) 把已标注的 12-08 静默挡在门外, 致使增量断供、Altare
    12-09 23:00 增量与 12-10 03:00 全量都被跳过);
  - features_live.parquet 里该日已标注比例 >= 99%
    (next_open/next_close 非空; 最近日总有一天还没标注, 因为次日行情未到);
  - alpha158_live.parquet 里有该日, 行数 >= features 该日行数的 99%;
  - 当日尚未打包过 (幂等, 重跑跳过)。
缺数据的日子只记日志 (如 12-04 次日行情未到、标不了)，不报错、不中断管线。
及时性改进（2026-12-06）：已标注但缺 Alpha158 的日子，打包前先自动回填
（调 build_alpha158_daily.py --dates），回填完立即打包，不再等人工来补。
退出 0 = 正常 (即使当天无新可打包的日子)。
"""
import hashlib
import json
import os
import sys
import time

import pandas as pd
import pyarrow.parquet as pq

from model_features import HOLDERS_COLS, attach_holders, feature_list_for_n

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("CAISHEN_DATA_DIR") or os.path.join(BASE, "data")
INC_DIR = os.path.join(DATA, "incremental")
MANIFEST_PATH = os.path.join(INC_DIR, "local_manifest.json")
T0 = time.time()


def log(*a):
    print(f"[{time.time() - T0:7.1f}s] [package_inc]", *a, flush=True)


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while True:
            b = f.read(1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def main():
    os.makedirs(INC_DIR, exist_ok=True)
    # 新批次统一 379 列，供 v6_holders 增量训练；旧 375 批次不回写。
    feats_list = feature_list_for_n(DATA, 379)
    base_list = feats_list[:375]
    v2_list = json.load(open(os.path.join(DATA, "model_feature_list_v2.json"),
                             encoding="utf-8"))
    if base_list[:39] != v2_list or feats_list[375:] != HOLDERS_COLS:
        raise RuntimeError("379 增量清单顺序校验失败")
    a158_list = base_list[39:375]
    assert len(feats_list) == 379 and len(v2_list) == 39 and len(a158_list) == 336
    # 打包前先刷新 holders 填充，覆盖 features_live 全部日期；失败直接退出，
    # 绝不打出 holders 全 NaN 的 379 批次。下午打包/上传补打/晚间管线都走这里。
    import build_holders_daily
    build_holders_daily.DATA = DATA
    build_holders_daily.OUT = os.path.join(DATA, "holders_feat_live.parquet")
    if build_holders_daily.main([]) != 0:
        raise RuntimeError("holders 每日填充失败，拒绝打包 379 列增量批次")
    meta_cols = ["code", "date", "next_open", "next_close", "next_ret"]

    manifest = {"version": 1, "packaged": {}}
    if os.path.exists(MANIFEST_PATH):
        try:
            manifest = json.load(open(MANIFEST_PATH, encoding="utf-8"))
        except Exception as e:
            log(f"manifest parse error ({e}); rebuilding (already-packaged files stay)")
            manifest = {"version": 1, "packaged": {}}

    # 冻结集截止日: 固定 2026-11-30 (原始冻结快照的最后一天)。
    # 不能再用 features.parquet 的最大日期当门槛:
    # extend_training_table.py 自 2026-12-08 起会把未标注日也追加进训练
    # 表, 最大日每天往前走; 用它当门槛会把已标注、未打包的日子 (如 12-08)
    # 永久挡在门外 (2026-12-09 查实: frozen max 已走到 12-09, 12-08
    # 被静默跳过, 增量断供)。是否打包只由三件事定: live 里已标注、
    # Alpha158 齐全、清单里未打包。
    FROZEN_CUTOFF = "2026-11-30"
    log(f"frozen cutoff: {FROZEN_CUTOFF} (fixed; see docstring)")

    live_path = os.path.join(DATA, "features_live.parquet")
    a158_path = os.path.join(DATA, "alpha158_live.parquet")
    if not os.path.exists(live_path) or not os.path.exists(a158_path):
        log("features_live.parquet or alpha158_live.parquet missing; nothing to package")
        return 0
    live = pq.read_table(live_path, columns=meta_cols + v2_list).to_pandas()
    live["date"] = pd.to_datetime(live["date"])
    a158 = pq.read_table(a158_path, columns=["code", "date"] + a158_list).to_pandas()
    a158["date"] = pd.to_datetime(a158["date"])
    log(f"features_live: {len(live)} rows {live['date'].min().date()}~{live['date'].max().date()}; "
        f"alpha158_live: {len(a158)} rows {a158['date'].min().date()}~{a158['date'].max().date()}")

    # 及时性改进（2026-12-06）：已标注但缺 Alpha158 的日子，先自动回填再打包，
    # 不再等人工来补。回填失败只记日志、不中断打包。
    import subprocess
    manifest_pre = manifest
    for day in sorted(live["date"].unique()):
        day_s = pd.Timestamp(day).strftime("%Y-%m-%d")
        if day_s <= FROZEN_CUTOFF:
            continue
        if day_s in manifest_pre["packaged"]:
            continue
        d_live = live[live["date"] == day]
        labeled = d_live["next_open"].notna() & d_live["next_close"].notna()
        lab_frac = float(labeled.mean()) if len(d_live) else 0.0
        if lab_frac < 0.99:
            continue
        d_a = a158[a158["date"] == day]
        if len(d_a) >= 0.99 * len(d_live):
            continue
        ymd = pd.Timestamp(day).strftime("%Y%m%d")
        log(f"backfill Alpha158 for {day_s} (missing {len(d_a)}/{len(d_live)} rows)")
        r = subprocess.run(
            [sys.executable, os.path.join(BASE, "build_alpha158_daily.py"),
             "--dates", ymd],
            capture_output=True, text=True, timeout=900)
        if r.returncode == 0:
            log(f"backfilled Alpha158 {day_s}")
        else:
            log(f"backfill Alpha158 {day_s} FAILED: {(r.stderr or r.stdout or '')[-300:]}")
    # 回填后重读 alpha158_live（可能多了新日子）。
    a158 = pq.read_table(a158_path, columns=["code", "date"] + a158_list).to_pandas()
    a158["date"] = pd.to_datetime(a158["date"])
    log(f"alpha158_live after backfill: {len(a158)} rows "
        f"{a158['date'].min().date()}~{a158['date'].max().date()}")

    packaged = 0
    for day in sorted(live["date"].unique()):
        day_s = pd.Timestamp(day).strftime("%Y-%m-%d")
        if day_s <= FROZEN_CUTOFF:
            continue
        if day_s in manifest["packaged"]:
            continue
        d_live = live[live["date"] == day]
        labeled = d_live["next_open"].notna() & d_live["next_close"].notna()
        lab_frac = float(labeled.mean()) if len(d_live) else 0.0
        if lab_frac < 0.99:
            log(f"skip {day_s}: labeled {lab_frac:.1%} < 99% "
                f"({int(labeled.sum())}/{len(d_live)}; next-day prices not in yet)")
            continue
        d_a = a158[a158["date"] == day]
        if len(d_a) == 0:
            log(f"skip {day_s}: no Alpha158 rows (gap; backfill with "
                f"build_alpha158_daily.py --dates {pd.Timestamp(day).strftime('%Y%m%d')})")
            continue
        if len(d_a) < 0.99 * len(d_live):
            log(f"skip {day_s}: Alpha158 rows {len(d_a)} < 99% of features rows {len(d_live)}")
            continue
        merged = d_live.merge(d_a, on=["code", "date"], how="inner")
        if len(merged) < 0.99 * len(d_live):
            log(f"skip {day_s}: merged rows {len(merged)} < 99% of {len(d_live)}")
            continue
        merged = attach_holders(merged, DATA, day)
        out = merged[meta_cols + feats_list].sort_values(["date", "code"]).reset_index(drop=True)
        if list(out.columns) != meta_cols + feats_list or len(out.columns) != 384:
            raise RuntimeError(f"增量批次列校验失败: {out.shape} {list(out.columns)[-6:]}")
        fname = f"inc_{pd.Timestamp(day).strftime('%Y%m%d')}.parquet"
        fpath = os.path.join(INC_DIR, fname)
        out.to_parquet(fpath, index=False, compression="zstd")
        manifest["packaged"][day_s] = {
            "file": fname,
            "rows": int(len(out)),
            "sha256": sha256_file(fpath),
            "packaged_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "n_features": 379,
            "feature_list": "model_feature_list_v3_holders.json",
            "uploaded_drive_id": None,
            "uploaded_at": None,
        }
        log(f"packaged {day_s}: {len(out)} rows -> {fname} "
            f"({os.path.getsize(fpath) / 1e6:.1f} MB)")
        packaged += 1
    with open(MANIFEST_PATH, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)
    log(f"DONE packaged {packaged} new day(s); total packaged: {len(manifest['packaged'])}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        log(f"ERROR: {e}")
        sys.exit(1)
