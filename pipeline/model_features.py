#!/usr/bin/env python3
"""模型版本、特征清单与 holders 列的统一校验/合并工具。

已知且只允许成对出现：
  - v5_alpha158 = 375 列（v3 清单）
  - v6_holders  = 379 列（v3 375 列 + holders 4 列，顺序固定）

任何版本/列数不一致、清单顺序不一致、booster 列数不一致、379 模型缺
holders 当日填充，都会抛错。调用方不得把这些错误静默降级成全 NaN 打分。
"""
import json
import os

import numpy as np
import pandas as pd

KNOWN_VERSIONS = {"v5_alpha158": 375, "v6_holders": 379}
HOLDERS_COLS = ["nf_hold_chg", "nf_hold_down", "nf_avghold_chg", "nf_hold_down2"]
FEATURE_LIST_FILES = {
    375: "model_feature_list_v3.json",
    379: "model_feature_list_v3_holders.json",
}


class ModelFeatureError(RuntimeError):
    pass


def validate_version_pair(meta, source="meta"):
    version = meta.get("version")
    n_features = meta.get("n_features")
    expected = KNOWN_VERSIONS.get(version)
    if expected is None:
        raise ModelFeatureError(
            f"{source} version={version!r} 不在已知版本 {sorted(KNOWN_VERSIONS)} 中")
    if n_features != expected:
        raise ModelFeatureError(
            f"{source} version/n_features 不成对: {version} 应为 {expected} 列，"
            f"实际 n_features={n_features!r}")
    return version, expected


def _load_json_list(path):
    with open(path, encoding="utf-8") as f:
        value = json.load(f)
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise ModelFeatureError(f"特征清单不是字符串列表: {path}")
    if len(value) != len(set(value)):
        raise ModelFeatureError(f"特征清单有重名: {path}")
    return value


def feature_list_for_n(data_dir, n_features):
    """按列数读取并严格校验特征清单。"""
    if n_features not in FEATURE_LIST_FILES:
        raise ModelFeatureError(f"不支持的 n_features={n_features!r}，只允许 375/379")
    base = _load_json_list(os.path.join(data_dir, FEATURE_LIST_FILES[375]))
    if len(base) != 375:
        raise ModelFeatureError(f"v3 清单应为 375 列，实际 {len(base)} 列")
    if n_features == 375:
        return base
    feats = _load_json_list(os.path.join(data_dir, FEATURE_LIST_FILES[379]))
    if len(feats) != 379:
        raise ModelFeatureError(f"v3+holders 清单应为 379 列，实际 {len(feats)} 列")
    if feats[:375] != base:
        raise ModelFeatureError("379 清单前 375 列与 v3 清单不一致，拒绝打分")
    if feats[375:] != HOLDERS_COLS:
        raise ModelFeatureError(
            f"379 清单 holders 尾列应为 {HOLDERS_COLS}，实际 {feats[375:]}")
    return feats


def feature_list_for_meta(data_dir, meta, booster=None):
    """校验 meta 成对关系，并可选校验 booster 实际列数。"""
    _, n_features = validate_version_pair(meta)
    if booster is not None:
        booster_n = int(booster.num_feature())
        if booster_n != n_features:
            raise ModelFeatureError(
                f"booster num_feature={booster_n} 与 meta n_features={n_features} 不一致")
    return feature_list_for_n(data_dir, n_features)


def attach_holders(df, data_dir, day, min_row_coverage=0.99,
                   min_value_coverage=0.90):
    """把当日 holders 4 列按 code 合并进 df，并做覆盖率硬校验。

    df 必须已有 code/date。holders_feat_live.parquet 必须有同一天的数据；
    缺文件、缺日期、重复 code、行覆盖不足，或 chg/avg 两列大面积为空，
    全部抛 ModelFeatureError，阻止静默全 NaN 打分。
    down/down2 按训练定义在无可用披露时为 0，因此要求非空。
    """
    if df is None or len(df) == 0:
        raise ModelFeatureError("holders 合并输入为空")
    if "code" not in df.columns:
        raise ModelFeatureError("holders 合并输入缺 code 列")
    path = os.path.join(data_dir, "holders_feat_live.parquet")
    if not os.path.exists(path):
        raise ModelFeatureError(
            f"缺 {path}；379 列模型打分前必须先跑 build_holders_daily.py")
    try:
        hold = pd.read_parquet(path, columns=["code", "date"] + HOLDERS_COLS)
    except Exception as e:
        raise ModelFeatureError(f"holders_feat_live.parquet 读取失败: {e}") from e
    day_ts = pd.Timestamp(day).normalize()
    hold["code"] = hold["code"].astype(str).str.zfill(6)
    hold["date"] = pd.to_datetime(hold["date"]).dt.normalize()
    hold = hold[hold["date"] == day_ts]
    if len(hold) == 0:
        raise ModelFeatureError(
            f"holders_feat_live.parquet 没有 {day_ts.date()} 的填充行；"
            "先跑 build_holders_daily.py，禁止全 NaN 打分")
    if hold["code"].duplicated().any():
        raise ModelFeatureError(f"holders 填充 {day_ts.date()} 有重复 code")

    out = df.copy()
    out["code"] = out["code"].astype(str).str.zfill(6)
    # 若上游意外带同名列，先删掉，避免 merge 后缀造成取错列。
    out = out.drop(columns=[c for c in HOLDERS_COLS if c in out.columns])
    out = out.merge(hold[["code"] + HOLDERS_COLS], on="code", how="left",
                    validate="many_to_one")
    if len(out) != len(df):
        raise ModelFeatureError(
            f"holders 合并行数变化: {len(df)} -> {len(out)}")

    present = out[HOLDERS_COLS].notna().any(axis=1)
    row_cov = float(present.mean())
    if row_cov < min_row_coverage:
        raise ModelFeatureError(
            f"holders 行覆盖不足 {day_ts.date()}: {row_cov:.2%} < "
            f"{min_row_coverage:.0%}（{int(present.sum())}/{len(out)}）")
    for col in ("nf_hold_chg", "nf_avghold_chg"):
        cov = float(out[col].notna().mean())
        if cov < min_value_coverage:
            raise ModelFeatureError(
                f"holders {col} 非空覆盖不足 {day_ts.date()}: {cov:.2%} < "
                f"{min_value_coverage:.0%}，疑似填充失败")
    for col in ("nf_hold_down", "nf_hold_down2"):
        cov = float(out[col].notna().mean())
        if cov < min_row_coverage:
            raise ModelFeatureError(
                f"holders {col} 非空覆盖不足 {day_ts.date()}: {cov:.2%} < "
                f"{min_row_coverage:.0%}")
    # 数值域硬校验：chg/avg 训练时 clip 到 [-100,1000]；down/down2 只能 0/1。
    for col in ("nf_hold_chg", "nf_avghold_chg"):
        vals = out[col].dropna().to_numpy(dtype=float)
        if len(vals) and (vals.min() < -100.0001 or vals.max() > 1000.0001):
            raise ModelFeatureError(
                f"holders {col} 超出 clip 范围 [-100,1000]: "
                f"min={vals.min()} max={vals.max()}")
    for col in ("nf_hold_down", "nf_hold_down2"):
        vals = set(out[col].dropna().astype(float).unique().tolist())
        if not vals.issubset({0.0, 1.0}):
            raise ModelFeatureError(f"holders {col} 只能是 0/1，实际 {sorted(vals)}")
    return out


def prepare_feature_frame(df, data_dir, day, feats_list):
    """379 列时先合并 holders，再确认全部特征列齐全。"""
    if len(feats_list) == 379:
        if feats_list[375:] != HOLDERS_COLS:
            raise ModelFeatureError("379 清单 holders 尾列顺序错误")
        df = attach_holders(df, data_dir, day)
    elif len(feats_list) != 375:
        raise ModelFeatureError(f"特征清单列数异常: {len(feats_list)}")
    missing = [c for c in feats_list if c not in df.columns]
    if missing:
        raise ModelFeatureError(f"打分输入缺特征列: {missing[:20]}")
    return df


def feature_matrix(df, data_dir, day, feats_list):
    """返回严格按清单顺序排列的 float32 矩阵。"""
    prepared = prepare_feature_frame(df, data_dir, day, feats_list)
    X = prepared[feats_list].to_numpy(dtype=np.float32)
    if X.ndim != 2 or X.shape[1] != len(feats_list):
        raise ModelFeatureError(
            f"特征矩阵形状异常: {X.shape}，清单 {len(feats_list)} 列")
    if len(X) == 0:
        raise ModelFeatureError("特征矩阵为空")
    return X, prepared
