#!/usr/bin/env python3
"""A股决策大模型 · live Alpha158 ranker 训练 v2 (train_live_alpha158_v2.py).

v1 (train_live_alpha158.py) 的增量版, 供 ssbox 10 天自动重训用。
训练集 = 冻结 memmap X_v5_alpha158.f32 (至 2026-11-30, 实际标注截止 11-27)
        + data/incremental/*.parquet 里的 live 行 (12-01 起, 每次重训前由
          bootstrap 从 Drive 下回来, 只含新增的已标注日)。
冻结 memmap 本身不动 (Drive 上的 31 个分片就是它的灾备, 永久保留);
增量行另外存 parquet, 不动分片。超参数/做法与 v1 和验证完全一致
(rank_xendcg, lr 0.05 / 400 棵 / 63 叶 / label_gain [0,1,3,7], 3 块建 Dataset
+ helper 进程 fadvise 降内存)。确定性种子 42: 同样的数据训出同样的模型,
所以调度器只在有新增已标注日时才触发重训, 否则重训毫无意义。

增量 parquet 格式 (本地 package_incremental.py 生成):
  code, date, next_open, next_close, next_ret + 375 列特征 (v3 顺序)。
行按 (date, code) 排序; 冻结集最大日期 2026-11-30 < 增量最小日期,
拼接后仍按日期分组, LightGBM ranker 的 group 顺序正确。

校准: 与 v1 相同, Platt, 拟合在验证 fold 15 样本外 ranker 分数上
(冻结验证集, 不随重训更新; 全量重验证是每月 1 日的另一件事)。

产物 (与 v1 同名, 覆盖):
  data/live_model/model_alpha158.txt / calibrator_alpha158.pkl / meta_alpha158.json
meta 里新增 managed_by=ssbox / frozen_cutoff / incremental_dates,
供本地 train_live_daily_v5.py 判断"ssbox 托管的模型不用本地重训"。
内存: 与 v1 相同 (~2.7GB 峰值, 增量行每 10 天约 45MB 可忽略);
不要与 build_features 同跑。只在 ssbox 跑, 本地内存跑不动。
"""
import gc
import glob
import json
import mmap
import os
import pickle
import subprocess
import sys
import time
import warnings

import numpy as np
import pandas as pd
import lightgbm as lgb
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score

from platt_cal import PlattCalibrator

warnings.filterwarnings("ignore")
T0 = time.time()
BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
MODEL_DIR = os.path.join(DATA, "live_model")
INC_DIR = os.path.join(DATA, "incremental")
N_FEAT = 375
MM_PATH = os.path.join(DATA, "X_v5_alpha158.f32")
FROZEN_MAX_DATE = "2026-11-30"

PARAMS = dict(objective="rank_xendcg", learning_rate=0.05, num_leaves=63,
              min_child_samples=100, feature_fraction=0.8,
              bagging_fraction=0.8, bagging_freq=1, lambda_l2=1.0,
              label_gain=[0, 1, 3, 7], num_threads=2, verbose=-1, seed=42)
N_BOOST = 400
THRESH = 0.01


def log(*a):
    print(f"[{time.time() - T0:7.1f}s]", *a, flush=True)


def load_incremental(feats_list):
    """读 data/incremental/*.parquet, 返回 (live_meta_df, live_X float32)。
    无增量文件时返回 (None, None) —— 行为与 v1 完全一致 (只训冻结集)。"""
    paths = sorted(glob.glob(os.path.join(INC_DIR, "*.parquet")))
    if not paths:
        log("no incremental files, training on frozen set only (v1 behavior)")
        return None, None
    meta_cols = ["code", "date", "next_open", "next_close", "next_ret"]
    metas, xs = [], []
    for p in paths:
        df = pd.read_parquet(p)
        need = meta_cols + feats_list
        missing = [c for c in need if c not in df.columns]
        if missing:
            raise RuntimeError(f"incremental file {p} missing columns: {missing[:5]}")
        df = df.sort_values(["date", "code"]).reset_index(drop=True)
        metas.append(df[meta_cols])
        xs.append(df[feats_list].to_numpy(dtype=np.float32))
        log(f"incremental {os.path.basename(p)}: {len(df)} rows "
            f"{df['date'].min()}~{df['date'].max()}")
    meta = pd.concat(metas, ignore_index=True)
    X = np.concatenate(xs, axis=0)
    assert len(meta) == len(X)
    # 增量日期必须全部晚于冻结集, 否则 (date,code) 拼接顺序会被打乱。
    assert str(pd.to_datetime(meta["date"]).min().date()) > FROZEN_MAX_DATE, \
        "incremental dates must be after frozen max date"
    log(f"incremental total: {len(meta)} rows, "
        f"{pd.to_datetime(meta['date']).min().date()}~"
        f"{pd.to_datetime(meta['date']).max().date()}")
    return meta, X


def main():
    feats_list = json.load(open(os.path.join(DATA, "model_feature_list_v3.json"),
                                encoding="utf-8"))
    assert len(feats_list) == N_FEAT
    # --- 冻结集 labels / meta / dates (与 v1 同口径) ---
    META_COLS = ["code", "date", "next_ret", "next_open", "next_close"]
    feats = pd.read_parquet(os.path.join(DATA, "features.parquet"),
                            columns=META_COLS)
    feats["date"] = pd.to_datetime(feats["date"])
    feats = feats.sort_values(["date", "code"]).reset_index(drop=True)
    dates_f = feats["date"].to_numpy()
    n_frozen = len(feats)
    log(f"frozen meta: {feats.shape} {feats['date'].min().date()}~"
        f"{feats['date'].max().date()}")

    # --- 增量集 ---
    live_meta, live_X = load_incremental(feats_list)
    if live_meta is not None:
        live_meta = live_meta.copy()
        live_meta["date"] = pd.to_datetime(live_meta["date"])
        dates_l = live_meta["date"].to_numpy()
        oc_l = (live_meta["next_close"].to_numpy(dtype=np.float64)
                / live_meta["next_open"].to_numpy(dtype=np.float64) - 1.0)
        nr_l = live_meta["next_ret"].to_numpy(dtype=np.float64)
        dates = np.concatenate([dates_f, dates_l])
        inc_dates = sorted(pd.to_datetime(live_meta["date"]).dt.strftime("%Y-%m-%d").unique().tolist())
    else:
        oc_l = np.array([], dtype=np.float64)
        nr_l = np.array([], dtype=np.float64)
        dates = dates_f
        inc_dates = []
    oc_f = (feats["next_close"].to_numpy(dtype=np.float64)
            / feats["next_open"].to_numpy(dtype=np.float64) - 1.0)
    nr_f = feats["next_ret"].to_numpy(dtype=np.float64)
    oc_ret = np.concatenate([oc_f, oc_l])
    nr = np.concatenate([nr_f, nr_l])
    label_oc = np.where(np.isnan(oc_ret), np.nan,
                        (oc_ret >= THRESH).astype(np.float64))
    label_old = np.where(np.isnan(nr), np.nan,
                         (nr >= THRESH).astype(np.float64))
    grade = np.where(np.isnan(oc_ret), -1,
                     np.where(oc_ret <= 0, 0,
                              np.where(oc_ret <= THRESH, 1,
                                       np.where(oc_ret <= 0.02, 2, 3)))).astype(np.int32)
    ok = ~np.isnan(label_oc)
    cutoff = pd.Timestamp(dates[ok].max())
    log(f"meta: total {len(dates)} rows (frozen {n_frozen} + live {len(dates) - n_frozen}), "
        f"cutoff(latest labeled)={cutoff.date()} "
        f"base_rate_oc={float(np.nanmean(label_oc)):.4f} "
        f"grade dist={ {int(g): int((grade == g).sum()) for g in range(-1, 4)} }")
    del feats
    gc.collect()

    # --- 冻结 memmap (只读, (date,code) 顺序) ---
    build = json.load(open(os.path.join(DATA, "X_v5_alpha158_build.json")))
    assert build["n_rows"] == n_frozen and build["n_cols"] == N_FEAT
    X_all = np.memmap(MM_PATH, dtype=np.float32, mode="r",
                      shape=(n_frozen, N_FEAT))
    try:
        X_all._mmap.madvise(mmap.MADV_RANDOM)
    except Exception:
        pass
    assert abs(float(X_all[0, 39]) - build["row0_kmid"]) < 1e-9, "memmap alignment"
    log("memmap ok:", X_all.shape)

    n_tr = len(dates)
    ytr = np.where(grade[:n_tr] >= 0, grade[:n_tr], 0).astype(np.int32)
    wtr = (grade[:n_tr] >= 0).astype(np.float32)
    _, group = np.unique(dates[:n_tr], return_counts=True)
    group = group.astype(np.int32)
    log(f"train rows: {int(wtr.sum())} labeled / {n_tr} total, "
        f"groups(dates)={len(group)}")

    # --- helper 进程: 构建+训练期间每秒 fadvise 丢 memmap 页缓存 (防 6GB 墙) ---
    _fd = os.open(MM_PATH, os.O_RDONLY)
    _helper_code = (
        "import os, time\n"
        f"fd = os.open({MM_PATH!r}, os.O_RDONLY)\n"
        "while True:\n"
        "    try: os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)\n"
        "    except OSError: pass\n"
        "    time.sleep(1)\n"
    )
    _helper = subprocess.Popen(
        [sys.executable, "-c", _helper_code],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    log(f"helper pid={_helper.pid} (fadvise every 1s)")
    try:
        _blocks = [(0, 39), (39, 207), (207, 375)]
        _sets = []
        for _bi, (_s, _e) in enumerate(_blocks):
            blk_f = np.asarray(X_all[:n_frozen, _s:_e])
            if live_X is not None:
                blk = np.concatenate([blk_f, live_X[:, _s:_e]], axis=0)
            else:
                blk = blk_f
            _ds = lgb.Dataset(blk, label=ytr, group=group,
                              weight=wtr, feature_name=feats_list[_s:_e],
                              params={"verbose": -1})
            _ds.construct()
            _sets.append(_ds)
            log(f"block {_bi} cols {_s}:{_e} constructed")
        train_set = _sets[0]
        train_set.add_features_from(_sets[1])
        train_set.add_features_from(_sets[2])
        log(f"merged 3 blocks -> {train_set.num_feature()} features")

        def _cb(env):
            if env.iteration % 50 == 0 or env.iteration == N_BOOST - 1:
                log(f"tree {env.iteration + 1}/{N_BOOST}")
        _cb.order = 10
        booster = lgb.train(PARAMS, train_set, num_boost_round=N_BOOST,
                            callbacks=[_cb])
        log("train done")
        # 训练集内 AUC 仅作参考; 只在冻结集上算 (与 v1 同口径, 增量行不计入,
        # 避免为这一个参考数多拷一份 6GB)。
        w_f = wtr[:n_frozen]
        p_tr = booster.predict(np.asarray(X_all[:n_frozen])[w_f > 0])
        train_auc = float(roc_auc_score(label_oc[:n_frozen][ok[:n_frozen]], p_tr))
        log(f"train_auc(in-sample frozen, ref only)={train_auc:.4f}")
    finally:
        _helper.terminate()
        _helper.wait()
        try:
            os.posix_fadvise(_fd, 0, 0, os.POSIX_FADV_DONTNEED)
        finally:
            os.close(_fd)
        log("helper stopped, cache dropped")
    del _sets, train_set
    gc.collect()

    # --- 校准: fold 15 样本外 ranker 分数 -> label_oc (拟合在原始分数上, 与 v1 相同) ---
    oos = pd.read_parquet(
        os.path.join(DATA, "oos_predictions_v5_rank_xendcg_alpha158.parquet"),
        columns=["fold", "prob_raw", "next_open", "next_close"])
    f15 = oos[oos["fold"] == 15]
    oc15 = (f15["next_close"].to_numpy(dtype=np.float64)
            / f15["next_open"].to_numpy(dtype=np.float64) - 1.0)
    m15 = ~np.isnan(oc15)
    x15 = f15["prob_raw"].to_numpy(dtype=np.float64)[m15]
    y15 = (oc15[m15] >= THRESH).astype(np.float64)
    lr = LogisticRegression(C=1e6, solver="lbfgs", max_iter=1000)
    lr.fit(x15.reshape(-1, 1), y15)
    a = float(lr.coef_[0][0])
    b = float(lr.intercept_[0])
    cal = PlattCalibrator(coef=a, intercept=b)
    cal_auc = float(roc_auc_score(y15, x15))
    log(f"calibration (Platt on raw ranker score) fold15: n={len(y15)} "
        f"auc_oc={cal_auc:.4f} a={a:.4f} b={b:.4f}")
    del oos, f15
    gc.collect()

    # --- 落盘 (与 v1 同名, 覆盖) ---
    model_path = os.path.join(MODEL_DIR, "model_alpha158.txt")
    cal_path = os.path.join(MODEL_DIR, "calibrator_alpha158.pkl")
    meta_path = os.path.join(MODEL_DIR, "meta_alpha158.json")
    booster.save_model(model_path)
    with open(cal_path, "wb") as f:
        pickle.dump(cal, f)
    meta = {
        "version": "v5_alpha158",
        "managed_by": "ssbox",
        "cutoff": str(cutoff.date()),
        "frozen_cutoff": FROZEN_MAX_DATE,
        "incremental_dates": inc_dates,
        "incremental_rows": int(len(dates) - n_frozen),
        "label": f"label_oc (next open->close >= {THRESH:.0%})",
        "label_old": f"label_old (close->close >= {THRESH:.0%}, reference only)",
        "threshold": THRESH,
        "report_thresholds": [0.01, 0.02, 0.03, 0.05],
        "features": feats_list,
        "n_features": N_FEAT,
        "n_train": int(wtr.sum()),
        "n_train_rows_total": int(n_tr),
        "n_groups": int(len(group)),
        "base_rate_oc": float(np.nanmean(label_oc)),
        "base_rate_old": float(np.nanmean(label_old)),
        "train_auc_insample_ref_only": train_auc,
        "calibration": {"method": "platt_on_raw_score",
                        "source": "oos_predictions_v5_rank_xendcg_alpha158 fold15",
                        "n": int(len(y15)), "auc_oc": cal_auc,
                        "a": a, "b": b, "threshold": THRESH,
                        "note": "fit on raw ranker score; score_daily applies "
                                "sigmoid(score) before calibrator "
                                "(logit(sigmoid(score))==score)"},
        "params": {k: v for k, v in PARAMS.items()},
        "num_boost_round": N_BOOST,
        "trained_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "note": "live rows from data/incremental/*.parquet are included; "
                "frozen memmap unchanged (Drive 31 chunks are its DR backup).",
    }
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2, ensure_ascii=False)
    log(f"DONE total {time.time() - T0:.0f}s; wrote {model_path}, {cal_path}, {meta_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
