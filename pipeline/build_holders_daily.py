#!/usr/bin/env python3
"""每日 holders 4 列填充（build_holders_daily.py）。

输出 data/holders_feat_live.parquet，列为 code, date,
nf_hold_chg, nf_hold_down, nf_avghold_chg, nf_hold_down2。

口径与 newfeat_build.py 的 holders 组一致：
  - 原料 holders.parquet + holders_live.parquet（合并方式与
    build_features_daily.py 相同：冻结行保留，live 只补新 key）；
  - usable_from = 变动日期（季末）+ 45 天，按 code 取 usable_from <= 当日
    的最新一条（asof，不用未来披露）；
  - nf_hold_chg / nf_avghold_chg 分别为股东人数增幅 / 人均持股数量增幅，
    clip 到 [-100, 1000]；
  - nf_hold_down = 当期股东人数增幅 < 0；
  - nf_hold_down2 = 当期与上一期股东人数增幅都 < 0；
  - 无可用披露时 chg/avg 为 NaN，down/down2 为 0（与训练文件一致）。

默认给 features_live.parquet 中全部日期生成（这样打分用当日、增量打包用
前几日都齐全），并与已有输出合并保留更早日期。传 YYYYMMDD 时只重算该日，
但该日必须已在 features_live.parquet 中。

失败必须大声报警：原料缺失/缺列、目标日无股票池、覆盖率不足、数值域异常
都以退出码 1 结束且不覆盖旧输出。379 列模型打分/打包依赖本文件，绝不允许
静默全 NaN。

用法:
  ./venv/bin/python build_holders_daily.py [YYYYMMDD]
环境变量 CAISHEN_DATA_DIR 可指定数据目录（GitHub Actions staging 用）。
"""
import os
import sys
import time

import numpy as np
import pandas as pd

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("CAISHEN_DATA_DIR") or os.path.join(BASE, "data")
OUT = os.path.join(DATA, "holders_feat_live.parquet")
HOLDERS_COLS = ["nf_hold_chg", "nf_hold_down", "nf_avghold_chg", "nf_hold_down2"]
RAW_COLS = ["证券代码", "变动日期", "股东人数增幅", "人均持股数量增幅"]
T0 = time.time()


def log(*a):
    print(f"[{time.time() - T0:7.1f}s] [holders_feat]", *a, flush=True)


def fail(msg):
    print(f"FAILED: {msg}", file=sys.stderr, flush=True)
    log(f"FAILED: {msg}")
    return 1


def load_raw():
    frozen_path = os.path.join(DATA, "holders.parquet")
    if not os.path.exists(frozen_path):
        raise RuntimeError(f"缺原料 {frozen_path}")
    frozen = pd.read_parquet(frozen_path)
    missing = [c for c in RAW_COLS if c not in frozen.columns]
    if missing:
        raise RuntimeError(f"holders.parquet 缺列 {missing}")
    frozen = frozen[RAW_COLS].copy()

    live_path = os.path.join(DATA, "holders_live.parquet")
    if os.path.exists(live_path):
        live = pd.read_parquet(live_path)
        missing = [c for c in RAW_COLS if c not in live.columns]
        if missing:
            raise RuntimeError(f"holders_live.parquet 缺列 {missing}")
        live = live[RAW_COLS].copy()
        # 与 build_features_daily.load_aux_merged 同口径：冻结行原样保留，
        # live 只补冻结里没有的 (code, 变动日期)。
        frozen_keys = set(
            frozen["证券代码"].astype(str) + "|" +
            pd.to_datetime(frozen["变动日期"]).dt.strftime("%Y-%m-%d"))
        live_keys = (
            live["证券代码"].astype(str) + "|" +
            pd.to_datetime(live["变动日期"]).dt.strftime("%Y-%m-%d"))
        live_new = live[~live_keys.isin(frozen_keys)]
        raw = pd.concat([frozen, live_new], ignore_index=True)
        log(f"raw holders: frozen={len(frozen)} live={len(live)} "
            f"live_new={len(live_new)} merged={len(raw)}")
    else:
        raw = frozen
        log(f"raw holders: frozen={len(frozen)} live missing; merged={len(raw)}")

    raw = raw.rename(columns={
        "证券代码": "code", "变动日期": "qdate",
        "股东人数增幅": "chg", "人均持股数量增幅": "avg_chg"})
    raw["code"] = raw["code"].astype(str).str.zfill(6)
    raw["qdate"] = pd.to_datetime(raw["qdate"]).dt.normalize()
    raw["chg"] = pd.to_numeric(raw["chg"], errors="coerce")
    raw["avg_chg"] = pd.to_numeric(raw["avg_chg"], errors="coerce")
    if raw["qdate"].isna().any():
        raise RuntimeError("holders 原料有无法解析的变动日期")
    if raw.duplicated(["code", "qdate"]).any():
        raise RuntimeError("holders 原料合并后有重复 (code, 变动日期)")
    raw = raw.sort_values(["code", "qdate"]).reset_index(drop=True)
    raw["usable_from"] = raw["qdate"] + pd.Timedelta(days=45)
    raw["prev_chg"] = raw.groupby("code")["chg"].shift(1)
    raw["nf_hold_chg"] = raw["chg"].clip(-100, 1000).astype(np.float32)
    raw["nf_avghold_chg"] = raw["avg_chg"].clip(-100, 1000).astype(np.float32)
    raw["nf_hold_down"] = (raw["chg"] < 0).astype(np.float32)
    raw["nf_hold_down2"] = (
        (raw["chg"] < 0) & (raw["prev_chg"] < 0)).astype(np.float32)
    return raw


def load_universe(target_day=None):
    path = os.path.join(DATA, "features_live.parquet")
    if not os.path.exists(path):
        raise RuntimeError(f"缺股票池 {path}")
    uni = pd.read_parquet(path, columns=["code", "date"])
    uni["code"] = uni["code"].astype(str).str.zfill(6)
    uni["date"] = pd.to_datetime(uni["date"]).dt.normalize()
    uni = uni.drop_duplicates(["code", "date"]).sort_values(["date", "code"])
    if target_day is not None:
        day = pd.Timestamp(target_day).normalize()
        uni = uni[uni["date"] == day]
        if len(uni) == 0:
            raise RuntimeError(
                f"features_live.parquet 没有 {day.date()} 的股票池，"
                "不能生成 holders 填充")
    if len(uni) == 0:
        raise RuntimeError("features_live.parquet 股票池为空")
    return uni.reset_index(drop=True)


def compute(universe, raw):
    out = universe.copy()
    for col in HOLDERS_COLS:
        out[col] = np.nan
    # down/down2 无可用披露时按训练口径为 0；chg/avg 保持 NaN。
    out["nf_hold_down"] = 0.0
    out["nf_hold_down2"] = 0.0

    raw_by_code = {code: g for code, g in raw.groupby("code", sort=False)}
    dates_np = out["date"].to_numpy(dtype="datetime64[D]")
    for code, idx in out.groupby("code", sort=False).groups.items():
        hist = raw_by_code.get(code)
        if hist is None or len(hist) == 0:
            continue
        pos = np.asarray(sorted(idx), dtype=int)
        usable = hist["usable_from"].to_numpy(dtype="datetime64[D]")
        chosen = np.searchsorted(usable, dates_np[pos], side="right") - 1
        ok = chosen >= 0
        if not ok.any():
            continue
        rows = pos[ok]
        src = chosen[ok]
        for col in HOLDERS_COLS:
            out.loc[rows, col] = hist[col].to_numpy(dtype=np.float32)[src]
    for col in HOLDERS_COLS:
        out[col] = out[col].astype(np.float32)
    return out[["code", "date"] + HOLDERS_COLS]


def validate(df):
    if len(df) == 0:
        raise RuntimeError("holders 填充结果为空")
    if df.duplicated(["code", "date"]).any():
        raise RuntimeError("holders 填充结果有重复 (code, date)")
    for day, g in df.groupby("date"):
        present = g[HOLDERS_COLS].notna().any(axis=1)
        row_cov = float(present.mean())
        if row_cov < 0.99:
            raise RuntimeError(
                f"{pd.Timestamp(day).date()} holders 行覆盖 {row_cov:.2%} < 99%")
        for col in ("nf_hold_chg", "nf_avghold_chg"):
            cov = float(g[col].notna().mean())
            if cov < 0.90:
                raise RuntimeError(
                    f"{pd.Timestamp(day).date()} {col} 非空覆盖 {cov:.2%} < 90%，"
                    "疑似原料或填充失败")
            vals = g[col].dropna().to_numpy(dtype=float)
            if len(vals) and (vals.min() < -100.0001 or vals.max() > 1000.0001):
                raise RuntimeError(f"{col} 超出 clip 范围 [-100,1000]")
        for col in ("nf_hold_down", "nf_hold_down2"):
            if g[col].isna().any():
                raise RuntimeError(f"{pd.Timestamp(day).date()} {col} 有 NaN")
            vals = set(g[col].astype(float).unique().tolist())
            if not vals.issubset({0.0, 1.0}):
                raise RuntimeError(f"{col} 只能是 0/1，实际 {sorted(vals)}")


def merge_existing(new):
    if not os.path.exists(OUT):
        return new
    try:
        old = pd.read_parquet(OUT, columns=["code", "date"] + HOLDERS_COLS)
    except Exception as e:
        raise RuntimeError(f"已有 holders_feat_live.parquet 读取失败: {e}") from e
    old["code"] = old["code"].astype(str).str.zfill(6)
    old["date"] = pd.to_datetime(old["date"]).dt.normalize()
    merged = pd.concat([old, new], ignore_index=True)
    merged = merged.drop_duplicates(["code", "date"], keep="last")
    return merged.sort_values(["date", "code"]).reset_index(drop=True)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) > 1:
        return fail(f"只接受一个日期参数，收到 {argv}")
    target = None
    if argv:
        try:
            target = pd.to_datetime(argv[0], format="%Y%m%d")
        except Exception:
            return fail(f"日期参数格式错误，应为 YYYYMMDD，收到 {argv[0]!r}")
    try:
        universe = load_universe(target)
        raw = load_raw()
        computed = compute(universe, raw)
        validate(computed)
        merged = merge_existing(computed)
        validate(merged)
        tmp = OUT + ".tmp"
        merged.to_parquet(tmp, index=False, compression="zstd")
        os.replace(tmp, OUT)
    except Exception as e:
        return fail(str(e))

    for day, g in computed.groupby("date"):
        log(
            f"{pd.Timestamp(day).date()}: rows={len(g)} "
            f"chg_nonnull={g['nf_hold_chg'].notna().mean():.2%} "
            f"avg_nonnull={g['nf_avghold_chg'].notna().mean():.2%} "
            f"down={g['nf_hold_down'].mean():.2%} "
            f"down2={g['nf_hold_down2'].mean():.2%} "
            f"chg_range=[{g['nf_hold_chg'].min():.2f},{g['nf_hold_chg'].max():.2f}]")
    log(f"DONE wrote {OUT}: computed={len(computed)} total={len(merged)} "
        f"dates={merged['date'].min().date()}~{merged['date'].max().date()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
