"""Daily board data for the 财神指路 Space: top 30 by indicator composite.

Usage: build_board_data_daily.py [YYYYMMDD|YYYY-MM-DD]  (default: today)
- Reads features for the date from data/features_live.parquet, falling back
  to data/features.parquet.
- Prob: live model (data/live_model/) if present, else v3 OOS predictions
  (data/oos_predictions_v3.parquet) for dates <= 2026-11-30, else None.
  The model prob is collapsed most days (max ~0.35), so the ranking comes
  from the indicator composite, not prob -- same rank-based rubric as
  build_board_data2.py (deciles for continuous, binary flags 9/10 vs 4).
- Writes data/board_data_<yyyymmdd>.json (top30_by_composite + top5 +
  sim_universe: every buyable stock with the same row shape, for the
  人工模拟 search box; universe_total is the pre-limit-up count).
- Next-day outcomes are NOT in this file (they settle the following day);
  ret_oc_pct / ret_cc_pct are left null and filled by the settle step.
"""
import json
import os
import re
import sys
import urllib.request
from datetime import date

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from model_features import ModelFeatureError, feature_list_for_meta, feature_matrix

DATA = os.environ.get("CAISHEN_DATA_DIR", "data")
IND_COLS = ["code", "date", "sixswords_cnt6", "on_lhb", "lu_cnt14",
            "netflow_ratio", "ma_bull", "macd_bull", "bbi_bull"]


def clean_name(n):
    """stock_list names carry spaces/full-width chars (e.g. '万  科Ａ');
    normalize to display form ('万科A'), matching sina names."""
    if not n:
        return ""
    s = str(n).replace(" ", "").replace("\u3000", "")
    out = []
    for ch in s:
        o = ord(ch)
        if 0xFF01 <= o <= 0xFF5E:
            out.append(chr(o - 0xFEE0))
        else:
            out.append(ch)
    return "".join(out)


def load_name_map(codes):
    """{code: cleaned display name} from stock_list.parquet (offline)."""
    m = {}
    try:
        sl = pd.read_parquet(f"{DATA}/stock_list.parquet",
                             columns=["code", "name"])
        sl["code"] = sl["code"].astype(str).str.zfill(6)
        for r in sl.itertuples():
            if r.code in codes:
                m[r.code] = clean_name(r.name)
    except Exception as e:
        print("stock_list name map failed:", e)
    return m


def parse_date(arg):
    if arg is None:
        return date.today()
    s = arg.replace("-", "")
    return date(int(s[:4]), int(s[4:6]), int(s[6:8]))


def load_features(day):
    ds = day.strftime("%Y-%m-%d")
    for path in [f"{DATA}/features_live.parquet", f"{DATA}/features.parquet"]:
        try:
            t = pq.read_table(path, columns=IND_COLS,
                              filters=[("date", "=", ds)])
            f = t.to_pandas()
            if len(f):
                f["code"] = f["code"].astype(str).str.zfill(6)
                return f, path
        except Exception:
            continue
    return None, None


def load_prob(day):
    """Return {code: prob} or {} -- live model first, then v3 OOS.
    基础 375 特征 = v3 清单（39 v2 + 336 Alpha158）；v6_holders 为
    379 列，再合并当日 holders 4 列。version/n_features/booster/清单必须成对，
    与 score_daily_v5.py 同款；prob 为 Platt 校准值。live 模型存在但校验或
    holders 填充失败时直接返回空并由 prob 检查大声报警，不回退旧 OOS 概率。"""
    ds = day.strftime("%Y-%m-%d")
    # 1) live model: score the day's rows
    live_meta_path = os.path.join(DATA, "live_model", "meta.json")
    if os.path.exists(live_meta_path):
        try:
            import json as _j
            meta = _j.load(open(live_meta_path))
            v2_list = _j.load(open(os.path.join(DATA, "model_feature_list_v2.json")))
            import lightgbm as lgb
            booster = lgb.Booster(model_file=os.path.join(DATA, "live_model", "model.txt"))
            feats_list = feature_list_for_meta(DATA, meta, booster)
            if feats_list[:39] != v2_list:
                raise ModelFeatureError("榜单清单前 39 列与 v2 清单不一致")
            a158_list = feats_list[39:375]
            # Platt calibrator saved as pickle by train_live_daily
            # (第二期第 1 轮起; 之前是 Isotonic, 已换掉)
            cal = None
            cal_path = os.path.join(DATA, "live_model", "calibrator.pkl")
            if os.path.exists(cal_path):
                import pickle
                with open(cal_path, "rb") as fh:
                    cal = pickle.load(fh)
            # features for the day (基础 375 列；379 时随后合并 holders)
            t = pq.read_table(f"{DATA}/features_live.parquet",
                              columns=["code", "date"] + v2_list)
            df = t.to_pandas()
            df["code"] = df["code"].astype(str).str.zfill(6)
            df["date"] = pd.to_datetime(df["date"])
            df = df[df["date"] == pd.Timestamp(day)]
            if not len(df):
                raise ValueError(f"no feature rows for {ds}")
            t2 = pq.read_table(f"{DATA}/alpha158_live.parquet",
                               columns=["code", "date"] + a158_list)
            d2 = t2.to_pandas()
            d2["code"] = d2["code"].astype(str).str.zfill(6)
            d2["date"] = pd.to_datetime(d2["date"])
            d2 = d2[d2["date"] == pd.Timestamp(day)]
            df = df.merge(d2, on=["code", "date"], how="left")
            df = df.drop_duplicates(subset=["code", "date"], keep="last")
            X, df = feature_matrix(df, DATA, day, feats_list)
            raw = booster.predict(X)
            sig = 1.0 / (1.0 + np.exp(-np.asarray(raw, dtype=np.float64)))
            prob = cal.predict(sig) if cal is not None else sig
            if len(prob) != len(df) or not np.isfinite(prob).any():
                raise ModelFeatureError("榜单模型概率为空或全非有限值")
            return dict(zip(df["code"], np.asarray(prob, dtype=float)))
        except Exception as e:
            print(f"FAILED: live model prob unavailable ({meta.get('version') if 'meta' in locals() else 'unknown'}): {e}",
                  file=sys.stderr)
            return {}
    # 2) v3 OOS predictions (covers through 2026-11-30)
    try:
        p = pd.read_parquet(f"{DATA}/oos_predictions_v3.parquet",
                            columns=["code", "date", "prob"])
        p["date"] = pd.to_datetime(p["date"])
        p = p[p["date"] == pd.Timestamp(day)].copy()
        p["code"] = p["code"].astype(str).str.zfill(6)
        return dict(zip(p["code"], p["prob"].astype(float)))
    except Exception as e:
        print("v3 prob unavailable:", e)
    return {}


def load_ret_cc(day):
    """Return {code: today's close / prev close - 1} for the limit-up filter.
    Fail-open: any problem -> {} (no filtering, board builds as before)."""
    try:
        ds = day.strftime("%Y-%m-%d")
        for path in [f"{DATA}/features_live.parquet", f"{DATA}/features.parquet"]:
            try:
                t = pq.read_table(path, columns=["code", "date", "close"])
            except Exception:
                continue
            df = t.to_pandas()
            if not len(df):
                continue
            df["code"] = df["code"].astype(str).str.zfill(6)
            df["date"] = pd.to_datetime(df["date"])
            df = df[df["date"] <= pd.Timestamp(day)].sort_values("date")
            ret = {}
            for code, g in df.groupby("code"):
                closes = g["close"].dropna().tolist()
                if len(closes) >= 2 and closes[-2]:
                    ret[code] = float(closes[-1] / closes[-2] - 1)
            return ret
    except Exception as e:
        print("ret_cc load failed (filter disabled):", e)
    return {}


def decile_score(s):
    r = s.rank(pct=True)
    return np.ceil(r * 10).clip(1, 10).astype(int)


def check_prob_nonempty(f):
    """2026-12-08 全仓 v5 排查新增：board 概率全空大声报警。

    12-04 换 v5 后 load_prob 读旧 v2 清单（39 列）喂 375 列模型，LightGBM
    拒绝打分，board prob 全空静默失败 4 天才被发现。文件照常写盘（下游按
    第二规则继续用综合分更新空间），但本步以 FAILED 退出 1，让管线日志与
    cron 汇报看得见。返回 True=通过（至少 1 只出概率）。
    """
    n = int(f["prob"].notna().sum())
    if n == 0:
        msg = (f"FAILED: board prob 全空 (0/{len(f)})，v5 打分未出概率——"
               "检查 load_prob / live_model / 特征文件")
        print(msg)
        print(msg, file=sys.stderr)
        return False
    print(f"prob check OK: {n}/{len(f)} 有概率，最高 {float(f['prob'].max()):.3f}")
    return True


def main():
    day = parse_date(sys.argv[1] if len(sys.argv) > 1 else None)
    ds = day.strftime("%Y-%m-%d")
    ymd = day.strftime("%Y%m%d")
    f, src = load_features(day)
    if f is None or len(f) == 0:
        print(f"NO feature rows for {ds}; nothing to build")
        return 1
    print(f"features: {len(f)} rows from {src}")
    prob_map = load_prob(day)
    f["prob"] = f["code"].map(prob_map)
    print(f"prob: max={f['prob'].max() if f['prob'].notna().any() else None} "
          f">=0.55: {(f['prob'] >= 0.55).sum() if f['prob'].notna().any() else 0}")
    cand = f.copy()
    cand["s_six"] = decile_score(cand["sixswords_cnt6"].fillna(0))
    cand["s_lu"] = decile_score(cand["lu_cnt14"].fillna(0))
    cand["s_flow"] = decile_score(cand["netflow_ratio"].fillna(0))
    cand["s_lhb"] = np.where(cand["on_lhb"].fillna(0) > 0, 10, 4)
    cand["s_ma"] = np.where(cand["ma_bull"].fillna(0) > 0, 9, 4)
    cand["s_macd"] = np.where(cand["macd_bull"].fillna(0) > 0, 9, 4)
    cand["s_bbi"] = np.where(cand["bbi_bull"].fillna(0) > 0, 9, 4)
    score_cols = ["s_six", "s_lhb", "s_lu", "s_flow", "s_ma", "s_macd", "s_bbi"]
    cand["composite"] = cand[score_cols].mean(axis=1).round(1)
    # 今日涨停的去掉：涨停买不进去，推荐了也没意义（用户 2026-12-02 定）。
    # 只动空间展示榜，不动模型选股（score_daily.py 的 live_picks 不受影响，
    # 回测准确率口径不变）。无前收价的保留（无法判断，不断榜）。
    ret_map = load_ret_cc(day)
    cand["ret_cc"] = cand["code"].map(ret_map)
    n_lu = int((cand["ret_cc"] >= 0.099).sum())
    lu_codes = cand.loc[cand["ret_cc"] >= 0.099, "code"].tolist()
    if n_lu:
        print(f"excluded {n_lu} limit-up stocks today: {lu_codes}")
    cand = cand[(cand["ret_cc"].isna()) | (cand["ret_cc"] < 0.099)].copy()
    cand_sorted = cand.sort_values(["composite", "prob"],
                                   ascending=[False, False])
    top = cand_sorted.head(30)
    # Names: stock_list (cleaned, offline) covers every buyable code;
    # sina overrides for the top 30 display names (existing behaviour).
    name_map = load_name_map(set(cand["code"].tolist()))
    codes = top["code"].tolist()
    syms = [("sz" if c.startswith(("0", "3")) else "sh") + c for c in codes]
    try:
        req = urllib.request.Request(
            "http://hq.sinajs.cn/list=" + ",".join(syms),
            headers={"Referer": "https://finance.sina.com.cn"})
        raw = urllib.request.urlopen(req, timeout=20).read().decode("gbk")
        for mm in re.finditer(r'hq_str_(?:sz|sh)(\d+)=\"([^\",]+)', raw):
            name_map[mm.group(1)] = mm.group(2)
    except Exception as e:
        print("name lookup failed:", e)

    def row(r):
        return {
            "code": r.code, "name": name_map.get(r.code, ""),
            "composite": float(r.composite),
            "prob": round(float(r.prob), 3) if pd.notna(r.prob) else None,
            "scores": {k: int(getattr(r, k)) for k in score_cols},
            "raw": {
                "six_cnt6": int(r.sixswords_cnt6) if pd.notna(r.sixswords_cnt6) else 0,
                "on_lhb": int(r.on_lhb) if pd.notna(r.on_lhb) else 0,
                "lu_cnt14": int(r.lu_cnt14) if pd.notna(r.lu_cnt14) else 0,
                "netflow_ratio": round(float(r.netflow_ratio), 3) if pd.notna(r.netflow_ratio) else None,
                "ma_bull": int(r.ma_bull) if pd.notna(r.ma_bull) else 0,
                "macd_bull": int(r.macd_bull) if pd.notna(r.macd_bull) else 0,
                "bbi_bull": int(r.bbi_bull) if pd.notna(r.bbi_bull) else 0,
            },
            "ret_oc_pct": None, "ret_cc_pct": None,
        }

    top30 = [row(r) for r in top.itertuples()]
    # 2026-12-08: 人工模拟可选范围扩大到全部可买股（与模型范围一致）：
    # 全市场可买股列表 with the same row shape (code/name/composite/prob/
    # scores/raw), so the Space sim box can search any buyable stock.
    sim_universe = [row(r) for r in cand_sorted.itertuples()]
    collapsed = bool(f["prob"].notna().any() and (f["prob"].max() or 0) < 0.55)
    out = {
        "date": ds, "outcome_date": None,
        "universe": int(len(cand)),
        # universe_total is the pre-limit-up count (features rows for the
        # day); universe is post-exclusion. funnel must use universe_total
        # as its start, never universe - excluded (that double-counts).
        "universe_total": int(len(f)),
        "sim_universe": sim_universe,
        "buyable_n": int((f["prob"] >= 0.55).sum()) if f["prob"].notna().any() else 0,
        "excluded_limit_up": n_lu,
        "excluded_limit_up_codes": lu_codes,
        "filter_note": (f"已去掉今日涨停的 {n_lu} 只（涨停买不进去，只留能买得进去的）" if n_lu else ""),
        "model_note": ("模型概率已坍缩（当日最高分<0.55，无一只达标），本名单按指标综合分排，非模型选股；次日结果待下一交易日收盘后结算"
                       if collapsed else ""),
        "scoring_note": "1-10分为当日相对排名（最好的10分）；绝对强弱看原始指标值与整体准确率",
        "top30_by_composite": top30, "top5": top30[:5],
    }
    with open(f"{DATA}/board_data_{ymd}.json", "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=2)
    print(f"saved data/board_data_{ymd}.json; universe={len(cand)} "
          f"universe_total={len(f)} sim_universe={len(sim_universe)} "
          f"top composite={top30[0]['composite']}")
    for x in top30[:5]:
        print("  ", x["code"], x["name"], "composite", x["composite"],
              "prob", x["prob"], "raw", x["raw"])
    if not check_prob_nonempty(f):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
