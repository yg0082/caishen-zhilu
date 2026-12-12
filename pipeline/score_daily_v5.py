#!/usr/bin/env python3
"""A股决策大模型 · 每日实战 · 打分与准确率结算 (score_daily.py).

本意 (用户 2026-12-01 定): 模型能准确决策、选出真正会涨的股票。
评价标准只有一个: 决策准确率 (涨幅 >= 1% 的命中率)。
汇报先给准确率一个数、说人话。

每日两件事 (收盘后跑, 日期 D = 今天):
1. 结算: 上一个交易日 (S) 的名单, 用 D 的开盘/收盘算命中。
   两个口径都报, 原口径放前面:
     原口径 (收盘到收盘): 次日收盘 / 当日收盘 - 1 >= 阈值
     新口径 (开盘到收盘): 次日收盘 / 次日开盘 - 1 >= 阈值
   多档阈值 (1%/2%/3%/5%) 都算, 1% 是汇报底线档, 不写死任何一档。
   同时算两组: 原始名单 (模型直接选的, 不加任何过滤) 与可交易子集
   (高开 >2% 剔除 + 0.6 上限, 严格执行规则)。高开剔除与 0.6 上限是
   执行规则, 不是准确率本身; 它们实际会拉低命中率 (已核实), 所以
   主数是原始名单的准确率, 可交易子集作对照。
   另算当天随机基线 (全主板同口径命中率) 作对照。
   结果追加到 data/live_accuracy.csv (按 signal_date 幂等, 已结算跳过)。
2. 打分: 用实盘模型给今天的特征打分, 出明日名单。
   名单 = 按原始概率 prob_raw 降序的前 10 只, 不设阈值 (第二期第 1 轮,
   2026-12-01 切; 没有阈值就没有零候选)。报告概率 prob 是 Platt 校准值,
   只用于展示, 选股不依赖它。不加高开过滤 (高开要到明日开盘才知道)。写入
   data/live_picks_<YYYYMMDD>.csv (signal_date, code, rank, prob, prob_raw)。
   模拟, 绝不投真钱、不接券商、不下实单。

只用截至当天的数据 (结算用 D 的行情算 S 的命中, 是 S 的次日, 无未来泄露)。
只含沪深主板 (特征表本身已过滤; 基线用 stock_list 的 in_backtest_scope)。

用法: ./venv/bin/python score_daily.py [YYYYMMDD] (缺省今天)
"""
import json
import os
import pickle
import sys
import time
from datetime import date

import lightgbm as lgb
import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from model_features import ModelFeatureError, feature_list_for_meta, feature_matrix

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("CAISHEN_DATA_DIR") or os.path.join(BASE, "data")
MODEL_DIR = os.path.join(DATA, "live_model")
T0 = time.time()
THRESHOLDS = [0.01, 0.02, 0.03, 0.05]  # 多档, 1% 是汇报底线, 不写死
TOPN = 10
GAP_MAX = 0.02   # 高开剔除阈值 (执行规则, 结算对照用)
PROB_CAP = 0.60  # 0.6 上限 (执行规则, 结算对照用)


def log(*a):
    print(f"[{time.time() - T0:7.1f}s]", *a, flush=True)


def pct(x):
    return f"{int(round(x * 100))}%"


def load_model():
    meta = json.load(open(os.path.join(MODEL_DIR, "meta.json"),
                          encoding="utf-8"))
    booster = lgb.Booster(model_file=os.path.join(MODEL_DIR, "model.txt"))
    cal_path = os.path.join(MODEL_DIR, "calibrator.pkl")
    cal = None
    if os.path.exists(cal_path):
        with open(cal_path, "rb") as f:
            cal = pickle.load(f)
    # v5=375 列（v3 清单），v6_holders=379 列（v3+holders 清单）。
    # version/n_features/booster 列数/清单顺序任一不一致都直接报错。
    feats_list = feature_list_for_meta(DATA, meta, booster)
    log(f"live model {meta.get('version')} n_features={meta.get('n_features')} "
        f"cutoff={meta.get('cutoff')}")
    return meta, booster, cal, feats_list


def _sigmoid(x):
    """ranker 分数 -> (0,1) 伪概率; logit(sigmoid(x)) == x, 与 Platt 校准器配对
    (校准器拟合在原始 ranker 分数上, 预测时先 sigmoid 再进 calibrator)。"""
    return 1.0 / (1.0 + np.exp(-np.asarray(x, dtype=np.float64)))


def trading_days():
    """交易日历: 取 features.parquet 的日期并集 + 每日新增特征日期。
    返回排序后的 Timestamp 数组 (只含已有特征数据的交易日)。"""
    days = set()
    for p in [os.path.join(DATA, "features.parquet"),
              os.path.join(DATA, "features_live.parquet")]:
        if os.path.exists(p):
            t = pq.read_table(p, columns=["date"])
            days |= set(pd.to_datetime(t.column("date").to_pandas()).tolist())
    return np.array(sorted(days))


def read_bars(codes_main, dates):
    """读日线 (冻结 + 每日新增), 只要指定日期、主板代码、开/收盘。
    返回 DataFrame: code, date, open, close。"""
    dates = [pd.Timestamp(d) for d in dates]
    out = []
    for p in [os.path.join(DATA, "daily_bars.parquet"),
              os.path.join(DATA, "daily_bars_live.parquet")]:
        if not os.path.exists(p):
            continue
        t = pq.read_table(p, columns=["code", "date", "open", "close"])
        df = t.to_pandas()
        df["date"] = pd.to_datetime(df["date"])
        df = df[df["date"].isin(dates)]
        out.append(df)
    if not out:
        return pd.DataFrame(columns=["code", "date", "open", "close"])
    bars = pd.concat(out, ignore_index=True)
    bars = bars.drop_duplicates(subset=["code", "date"], keep="last")
    bars = bars[bars["code"].isin(set(codes_main))]
    return bars


def main_board_codes():
    sl = pd.read_parquet(os.path.join(DATA, "stock_list.parquet"),
                         columns=["code", "in_backtest_scope"])
    return sl.loc[sl["in_backtest_scope"] == True, "code"].astype(str).tolist()


def settle(prev_date, today, codes_main):
    """结算 signal_date=prev_date 的名单。today 是其下一个交易日。
    返回 accuracy 行 (dict) 或 None (无名单/已结算)。"""
    acc_path = os.path.join(DATA, "live_accuracy.csv")
    sig = pd.Timestamp(prev_date).strftime("%Y%m%d")
    if os.path.exists(acc_path):
        acc = pd.read_csv(acc_path, dtype={"signal_date": str})
        if sig in set(acc["signal_date"].astype(str)):
            log(f"signal {sig} already settled; skip")
            return None
    pick_path = os.path.join(DATA, f"live_picks_{sig}.csv")
    if not os.path.exists(pick_path):
        log(f"no pick file for signal {sig}; skip settle")
        return None
    picks = pd.read_csv(pick_path, dtype={"code": str})
    picks["code"] = picks["code"].astype(str).str.zfill(6)
    if len(picks) == 0:
        log(f"signal {sig}: 0 picks; nothing to settle")
        return None

    bars = read_bars(codes_main, [prev_date, today])
    piv = bars.pivot(index="code", columns="date", values=["open", "close"])
    # 当日收盘 (S)、次日开盘/收盘 (D)
    c_s = piv[("close", pd.Timestamp(prev_date))]
    o_d = piv[("open", pd.Timestamp(today))]
    c_d = piv[("close", pd.Timestamp(today))]
    px = pd.DataFrame({"close_s": c_s, "open_d": o_d, "close_d": c_d})
    px = px.dropna()
    ret_old = px["close_d"] / px["close_s"] - 1.0
    ret_oc = px["close_d"] / px["open_d"] - 1.0
    gap = px["open_d"] / px["close_s"] - 1.0
    base = {"ret_old": ret_old, "ret_oc": ret_oc}

    picks = picks.set_index("code")
    picks = picks.join(px, how="left")
    picks = picks.dropna(subset=["close_s", "open_d", "close_d"])
    if len(picks) == 0:
        log(f"signal {sig}: picks have no prices; skip")
        return None
    picks["ret_old"] = picks["close_d"] / picks["close_s"] - 1.0
    picks["ret_oc"] = picks["close_d"] / picks["open_d"] - 1.0
    picks["gap"] = picks["open_d"] / picks["close_s"] - 1.0
    tradable = picks[(picks["gap"] <= GAP_MAX) & (picks["prob"] <= PROB_CAP)]

    row = {"signal_date": sig,
           "settle_date": pd.Timestamp(today).strftime("%Y%m%d"),
           "n_picks": int(len(picks)),
           "n_tradable": int(len(tradable))}
    for t in THRESHOLDS:
        k = int(round(t * 100))
        row[f"hit_old_{k}pct"] = float((picks["ret_old"] >= t).mean())
        row[f"hit_oc_{k}pct"] = float((picks["ret_oc"] >= t).mean())
        row[f"hit_old_{k}pct_tradable"] = (
            float((tradable["ret_old"] >= t).mean()) if len(tradable) else np.nan)
        row[f"hit_oc_{k}pct_tradable"] = (
            float((tradable["ret_oc"] >= t).mean()) if len(tradable) else np.nan)
        row[f"base_old_{k}pct"] = float((base["ret_old"] >= t).mean())
        row[f"base_oc_{k}pct"] = float((base["ret_oc"] >= t).mean())
        row[f"n_hit_old_{k}pct"] = int((picks["ret_old"] >= t).sum())
        row[f"n_hit_oc_{k}pct"] = int((picks["ret_oc"] >= t).sum())
    # 追加 (幂等: 开头已查 signal_date)
    hdr = not os.path.exists(acc_path)
    pd.DataFrame([row]).to_csv(acc_path, mode="a", header=hdr, index=False)
    # 监控 (第二期第 1 轮): 20 个交易日滚动新口径命中率 <35% 即告警重诊
    try:
        _acc = pd.read_csv(acc_path, dtype={"signal_date": str})
        _roll = _acc["hit_oc_1pct"].tail(20).mean()
        if len(_acc) >= 5 and _roll < 0.35:
            log(f"ALERT: 近 {min(20, len(_acc))} 日滚动新口径命中率 "
                f"{_roll:.1%} < 35%, 需重诊")
    except Exception as e:
        log(f"rolling alert check skipped ({e})")
    # 人话一行: 原口径放前面, 1% 底线档
    log(f"结算 {sig}: 选了 {row['n_picks']} 只; "
        f"涨>=1% 原口径(收盘到收盘) {row['n_hit_old_1pct']}/{row['n_picks']} "
        f"({pct(row['hit_old_1pct'])}), 当天随机 {pct(row['base_old_1pct'])}; "
        f"新口径(开盘到收盘) {row['n_hit_oc_1pct']}/{row['n_picks']} "
        f"({pct(row['hit_oc_1pct'])}), 当天随机 {pct(row['base_oc_1pct'])}; "
        f"可交易 {row['n_tradable']} 只")
    return row


def score_today(today, meta, booster, cal, feats_list):
    """给今天的特征打分, 出明日名单。基础 375 特征 = features_live.parquet
    的 39 个 v2 特征 + alpha158_live.parquet 的 336 个 Alpha158 因子/Rank；
    v6_holders 再按 code 合并 holders_feat_live.parquet 当日 4 列。
    ranker 分数 prob_raw 直接用于排序取前 10; 展示用 prob 是 Platt 校准值
    (先对分数取 sigmoid 再进 calibrator)。"""
    today_ts = pd.Timestamp(today)
    v2_list = json.load(open(os.path.join(DATA, "model_feature_list_v2.json"),
                             encoding="utf-8"))
    if len(feats_list) not in (375, 379) or feats_list[:39] != v2_list:
        raise ModelFeatureError("打分清单前 39 列与 v2 清单不一致")
    a158_list = feats_list[39:375]
    assert len(v2_list) == 39 and len(a158_list) == 336
    tod_v2 = None
    p = os.path.join(DATA, "features_live.parquet")
    if os.path.exists(p):
        t = pq.read_table(p, columns=["code", "date"] + v2_list)
        df = t.to_pandas()
        df["date"] = pd.to_datetime(df["date"])
        tod_v2 = df[df["date"] == today_ts]
    tod_a = None
    p2 = os.path.join(DATA, "alpha158_live.parquet")
    if os.path.exists(p2):
        t = pq.read_table(p2, columns=["code", "date"] + a158_list)
        df = t.to_pandas()
        df["date"] = pd.to_datetime(df["date"])
        tod_a = df[df["date"] == today_ts]
    if tod_v2 is None or len(tod_v2) == 0:
        raise ModelFeatureError(f"no feature rows for {today_ts.date()}; cannot score")
    if tod_a is None or len(tod_a) == 0:
        raise ModelFeatureError(f"no Alpha158 rows for {today_ts.date()}; cannot score")
    tod = tod_v2.merge(tod_a, on=["code", "date"], how="left")
    tod = tod.drop_duplicates(subset=["code", "date"], keep="last")
    if len(tod) == 0:
        raise ModelFeatureError(f"no feature rows for {today_ts.date()}; cannot score")
    X, tod = feature_matrix(tod, DATA, today_ts, feats_list)
    prob_raw = booster.predict(X)
    prob = cal.predict(_sigmoid(prob_raw)) if cal is not None else _sigmoid(prob_raw)
    if len(prob_raw) != len(tod) or not np.isfinite(prob_raw).any() \
            or not np.isfinite(prob).any():
        raise ModelFeatureError("模型概率为空或全非有限值，拒绝写名单")
    tod = tod.assign(prob_raw=prob_raw.astype(np.float32),
                     prob=np.asarray(prob, dtype=np.float32))
    # 第二期第 1 轮: 按原始概率降序取前 10, 不设阈值 (没有阈值就没有零候选)。
    # prob (Platt 校准值) 只用于展示, 选股不依赖它。
    cands = tod.sort_values("prob_raw", ascending=False)
    top = cands.head(TOPN).copy()
    top["rank"] = range(1, len(top) + 1)
    out_path = os.path.join(
        DATA, f"live_picks_{today_ts.strftime('%Y%m%d')}.csv")
    top[["code", "rank", "prob", "prob_raw"]].assign(
        signal_date=today_ts.strftime("%Y%m%d")).to_csv(out_path, index=False)
    log(f"打分 {today_ts.date()}: 按 prob_raw 取前 {len(top)} 只 (无阈值), "
        f"当日 prob_raw 最高 {float(tod['prob_raw'].max()):.3f} "
        f"-> {os.path.basename(out_path)}")
    return top


def main():
    arg = sys.argv[1] if len(sys.argv) > 1 else date.today().strftime("%Y%m%d")
    today = pd.Timestamp(arg)
    days = trading_days()
    # 上一个交易日 (结算用): 日历里今天之前的最后一个
    prev = days[days < np.datetime64(today)]
    if len(prev) == 0:
        log("no previous trading day in calendar; skip settle")
        prev_date = None
    else:
        prev_date = pd.Timestamp(prev[-1])
    codes_main = main_board_codes()

    # 1. 结算上一交易日的名单 (今天是它的下一个交易日才算)
    if prev_date is not None:
        # 只有今天确实是 prev_date 的下一个交易日才结算
        nxt = days[days > np.datetime64(prev_date)]
        if len(nxt) and pd.Timestamp(nxt[0]) == today:
            settle(prev_date, today, codes_main)
        else:
            log(f"today {today.date()} is not the next trading day after "
                f"{prev_date.date()}; skip settle")

    # 2. 给今天打分
    try:
        meta, booster, cal, feats_list = load_model()
    except Exception as e:
        log(f"ERROR: live model not available ({e}); "
            "run train_live_daily.py first")
        return 1
    top = score_today(today, meta, booster, cal, feats_list)
    if top is None or len(top) == 0:
        log("ERROR: scoring produced no picks; refusing silent success")
        return 1
    log(f"DONE total {time.time() - T0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
