#!/usr/bin/env python3
"""A股决策大模型 · 持仓跟踪 (track_holdings_daily.py).

用户 2026-12-02 晚定 (APP 的核心想法): 重点持续观察推演头一天所推荐的
前 5 名股票。第一天推荐对了、涨上去了, 第二天呢? 继续涨还是跌?
各项指标推演下一旦出现下跌信号, 立即在 APP 上显示, 使用者好及时出货;
推演出第二天还会继续涨或涨停, 也及时显示, 好让使用者继续持有。

两条用户原话, 写死:
  1. 持续跟踪不论跟踪几个交易日, 一直跟踪到出现卖出信号为止
     (没有天数上限; 卖出信号出现即退出跟踪)。
  2. 从 2026-12-01 推荐的 5 支开始 (项目从 12-01 正式开始, 12 月 1 号
     是第一天; 用户 2026-12-02 23:27 纠正: 他说的“今天的 5 只”指昨天
     晚上推荐的那 5 只, 即 12-01 晚上出的名单、12-02 白天交易的那 5 只)。
  3. 5 个席位, 保持 5 只在跟 (用户 2026-12-02 23:29): 卖出信号出现即
     退出, 空出来的席位当晚就从当日候选池 (board 前 30) 按综合分最高
     补进; 补进的当晚也算信号, 若当晚信号就是卖出则不买、顺延下一只;
     已卖出过的以后不再补进。
  4. 观望的票, 信号一变当晚立即体现 (用户 2026-12-02 23:40): 每晚算
     信号时与前一晚对比, 观望→持有 (信号转好, 可继续持有)、观望→卖出
     (信号转坏, 立即抛)、持有→观望 (信号转弱) 都记为信号变化, 板块里
     当晚醒目标出, 该买进就买进、该抛就抛。

信号规则 v2 (2026-12-08 联动版, v1 + E 族与兜底; 用户 2026-12-08 19:40
  定“第一件事把联动修好”): 每晚收盘后, 用当日收盘数据 + 模型明日概率算:
  坏信号 (每项独立, 均线类两项算一项):
    A. 模型明日概率低: prob_raw < 0.40 (原始概率, 未校准)
    B. 六剑变绿: sixswords_cnt6 今日 <= 昨日 - 2
    C. 均线走坏: ma_bull 1->0, 或收盘跌破 5 日线 (close_ma5 < 1.0;
       close_ma5 是收盘价/MA5 的比值, 2026-12-02 用日线复算核实)
    D. 主力资金转流出: netflow_ratio 昨日 > 0 且今日 < 0
    E. 撤退预警红色信号: 撤退信号 2 (超大单卖出激增) 或 3 (龙虎榜机构
       净卖出) 触发。信号 1 不计入 E, 它就是 D 族主力资金转流出的
       同一事实, 不重复计。
  信号: 坏信号 >= 2 项 -> 卖出; 1 项 -> 观望; 0 项 -> 持有。
  兜底: 撤退总评级为「减仓」或「提前离场」时, 信号不得为持有, 至少改
  观望并写明撤退触发项; 信号已是观望/卖出时, 把撤退触发详情追加到
  原因里。补位时撤退总评级为「提前离场」的不补进。
  两套评级的原始计算、触发明细、阈值与 A-D 族一律不动。
  持有·强: 坏信号 0 项且 prob_raw >= 0.60 (模型明日概率进前十档位)。
  数据缺失时 fail-open: 缺失的项不计坏信号, 原因里注明。
  已排除 main_exit_flag: 2026-12-02 核查全市场 97.2% 的股票该值为 1
  (定义只是流量变量较昨日下降), 无区分度, 不能当卖出信号; 若用它,
  4/5 只会无故变观望。以后加信号前必须先查全市场分布。

信号也要结算 (与选股准确率分开):
  每晚先结算上一批信号: 用今天收盘价算信号日次日涨跌。
  卖出信号算对: 次日收盘 < 信号日收盘 (真跌了);
  持有信号算对: 次日收盘/信号日收盘 - 1 >= 1% (真涨了, 同选股口径);
  观望不记对错。结果追加到 data/hold_signal_accuracy.csv。
  退出价按信号日收盘价计 (实际以次日开盘价为准, 会有开盘价差)。

状态文件 data/hold_tracking.json (active / exited / pending_settle);
每晚另写 data/hold_tracking_<YYYYMMDD>.json 供空间“持仓跟踪”板块用。
幂等 (2026-12-08): 每晚会被跑两次 (主 17:51 管线 + 半小时重试
run_chain), 结算与写 history 都有防重跑保护, 同日重跑不重复写、
不重复结算 (当日信号次日才能结算; 已结算过的直接丢弃)。

用法: ./venv/bin/python track_holdings_daily.py [YYYYMMDD] (缺省今天)
非交易日 (当日无特征行) 静默退出。
只做模拟, 绝不投真钱。
"""
import json
import os
import sys
from datetime import date

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("CAISHEN_DATA_DIR") or os.path.join(BASE, "data")
STATE_PATH = os.path.join(DATA, "hold_tracking.json")
ACC_PATH = os.path.join(DATA, "hold_signal_accuracy.csv")
MAX_EXITED = 10  # 已卖出只留最近 10 支；第 11 支卖出时，剔除卖出日期最早的一支

PROB_LOW = 0.40    # A: 模型明日原始概率低于此算坏信号
PROB_STRONG = 0.60  # 持有·强: 原始概率达到模型前十档位
SIX_DROP = 2        # B: 六剑红数一日掉这么多算变绿

FEAT_COLS = ["code", "date", "close", "close_ma5", "sixswords_cnt6",
             "ma_bull", "netflow_ratio"]


def parse_date(arg):
    if arg is None:
        return date.today()
    s = arg.replace("-", "")
    return date(int(s[:4]), int(s[4:6]), int(s[6:8]))


def load_day_features(day):
    """当日特征行 (features_live 优先)。返回 DataFrame 或 None。"""
    ds = pd.Timestamp(day)
    for path in [f"{DATA}/features_live.parquet", f"{DATA}/features.parquet"]:
        try:
            t = pq.read_table(path, columns=FEAT_COLS)
            df = t.to_pandas()
            if not len(df):
                continue
            df["code"] = df["code"].astype(str).str.zfill(6)
            df["date"] = pd.to_datetime(df["date"])
            d = df[df["date"] == ds]
            if len(d):
                return d.drop_duplicates(subset=["code"], keep="last")
        except Exception:
            continue
    return None


def trading_days():
    days = set()
    for p in [f"{DATA}/features.parquet", f"{DATA}/features_live.parquet"]:
        if os.path.exists(p):
            try:
                t = pq.read_table(p, columns=["date"])
                days |= set(pd.to_datetime(t.column("date").to_pandas()).tolist())
            except Exception:
                continue
    return np.array(sorted(days))


def load_prob_raw(day, codes):
    """用实盘模型给当日指定代码打原始概率 prob_raw。
    基础 375 特征 = v3 清单（39 v2 + 336 Alpha158）；v6_holders 为
    379 列，再合并当日 holders 4 列。version/n_features/booster/清单必须成对，
    与 score_daily_v5.py 同款。返回 sigmoid 后的 ranker 分数。模型或 holders
    校验失败直接抛错阻止本次持仓信号计算，不再静默跳过信号 A。"""
    try:
        import lightgbm as lgb
        from model_features import ModelFeatureError, feature_list_for_meta, feature_matrix
        meta = json.load(open(os.path.join(DATA, "live_model", "meta.json"),
                              encoding="utf-8"))
        v2_list = json.load(open(os.path.join(DATA, "model_feature_list_v2.json"),
                                 encoding="utf-8"))
        booster = lgb.Booster(model_file=os.path.join(DATA, "live_model", "model.txt"))
        feats_list = feature_list_for_meta(DATA, meta, booster)
        if feats_list[:39] != v2_list:
            raise ModelFeatureError("持仓清单前 39 列与 v2 清单不一致")
        a158_list = feats_list[39:375]
        ds = pd.Timestamp(day)
        t = pq.read_table(f"{DATA}/features_live.parquet",
                          columns=["code", "date"] + v2_list)
        df = t.to_pandas()
        df["code"] = df["code"].astype(str).str.zfill(6)
        df["date"] = pd.to_datetime(df["date"])
        df = df[(df["date"] == ds) & (df["code"].isin(set(codes)))]
        if not len(df):
            return {}
        t2 = pq.read_table(f"{DATA}/alpha158_live.parquet",
                           columns=["code", "date"] + a158_list)
        d2 = t2.to_pandas()
        d2["code"] = d2["code"].astype(str).str.zfill(6)
        d2["date"] = pd.to_datetime(d2["date"])
        d2 = d2[(d2["date"] == ds) & (d2["code"].isin(set(codes)))]
        df = df.merge(d2, on=["code", "date"], how="left")
        df = df.drop_duplicates(subset=["code", "date"], keep="last")
        X, df = feature_matrix(df, DATA, day, feats_list)
        raw = booster.predict(X)
        prob_raw = 1.0 / (1.0 + np.exp(-np.asarray(raw, dtype=np.float64)))
        if len(prob_raw) != len(df) or not np.isfinite(prob_raw).any():
            raise ModelFeatureError("持仓模型概率为空或全非有限值")
        return dict(zip(df["code"], np.asarray(prob_raw, dtype=float)))
    except Exception as e:
        print(f"FAILED: prob_raw unavailable: {e}", file=sys.stderr)
        raise


def load_board_top5(day):
    """当日 board_data 的前 5 (code, name)。"""
    ymd = day.strftime("%Y%m%d")
    try:
        b = json.load(open(os.path.join(DATA, f"board_data_{ymd}.json"),
                           encoding="utf-8"))
        return [(str(r["code"]).zfill(6), r.get("name", ""))
                for r in b["top5"]]
    except Exception as e:
        print(f"board_data {ymd} top5 unavailable: {e}")
        return []


def load_board_top30(day):
    """当日 board_data 的前 30 (code, name, composite, close), 按综合分降序。
    候选池: 补位时从这里按综合分最高取。"""
    ymd = day.strftime("%Y%m%d")
    try:
        b = json.load(open(os.path.join(DATA, f"board_data_{ymd}.json"),
                           encoding="utf-8"))
        rows = b.get("top30_by_composite") or b.get("top30") or []
        out = [{"code": str(r["code"]).zfill(6),
                "name": r.get("name", ""),
                "composite": float(r.get("composite", 0)),
                "close": r.get("close")} for r in rows]
        out.sort(key=lambda r: -r["composite"])
        return out
    except Exception as e:
        print(f"board_data {ymd} top30 unavailable: {e}")
        return []


def load_exit_ratings(day):
    """当日撤退评级 {code: exit_block} (data/stock_analysis_<ymd>.json)。
    文件缺失时用同一 venv python 现算 build_stock_analysis.py 再读;
    仍缺失返回 {} (无联动, fail-open, 只打警告)。"""
    ymd = day.strftime("%Y%m%d")
    path = os.path.join(DATA, f"stock_analysis_{ymd}.json")
    if not os.path.exists(path):
        print(f"stock_analysis {ymd} missing, building it now for linkage")
        try:
            import subprocess
            r = subprocess.run(
                [sys.executable,
                 os.path.join(BASE, "build_stock_analysis.py"), ymd],
                cwd=BASE, capture_output=True, text=True, timeout=900)
            if r.stdout:
                print(r.stdout[-2000:])
            if r.returncode != 0:
                print(f"build_stock_analysis failed rc={r.returncode}: "
                      f"{r.stderr[-500:] if r.stderr else ''}")
        except Exception as e:
            print(f"build_stock_analysis for linkage failed: {e}")
    try:
        sa = json.load(open(path, encoding="utf-8"))
        return {c: v.get("exit") for c, v in sa.get("analysis", {}).items()
                if v.get("exit")}
    except Exception as e:
        print(f"WARNING: exit ratings unavailable, linkage off: {e}")
        return {}


def compute_signal(code, today, prev, prob_raw, exit_info=None):
    """返回 (signal, strong, reasons)。today/prev 为特征行 (Series 或 None)。
    exit_info: 该股当日撤退评级块 {"level": str, "signals": [...]}
    (stock_analysis), 用于 v2 联动 E 族与兜底; 为 None 则无联动。"""
    bad = []
    reasons = []
    strong = False
    exit_triggers = []
    exit_level = None
    if exit_info:
        exit_level = exit_info.get("level")
        for s in exit_info.get("signals", []):
            if s.get("triggered") and not s.get("pending"):
                exit_triggers.append(s)
    if today is None:
        rs = ["今日数据缺失"]
        for s in exit_triggers:
            rs.append(f"撤退预警：{s.get('detail', '')}")
        return "观望", False, rs
    pr = prob_raw.get(code) if prob_raw else None
    # A. 模型明日概率低
    if pr is not None and pr < PROB_LOW:
        bad.append("A")
        reasons.append(f"模型明日概率低({pr:.2f})")
    # B. 六剑变绿
    if prev is not None and pd.notna(today.get("sixswords_cnt6")) \
            and pd.notna(prev.get("sixswords_cnt6")):
        drop = float(prev["sixswords_cnt6"]) - float(today["sixswords_cnt6"])
        if drop >= SIX_DROP:
            bad.append("B")
            reasons.append(f"六剑掉{int(drop)}红({int(prev['sixswords_cnt6'])}→{int(today['sixswords_cnt6'])})")
    # C. 均线走坏 (两项算一项; close_ma5 是收盘/MA5 比值, <1.0 即跌破)
    ma_bad = False
    if prev is not None and pd.notna(today.get("ma_bull")) \
            and pd.notna(prev.get("ma_bull")) \
            and float(prev["ma_bull"]) > 0 and float(today["ma_bull"]) == 0:
        ma_bad = True
        reasons.append("均线多头转空")
    if pd.notna(today.get("close_ma5")) and float(today["close_ma5"]) < 1.0:
        if not ma_bad:
            reasons.append("收盘跌破5日线")
        ma_bad = True
    if ma_bad:
        bad.append("C")
    # D. 主力资金转流出
    if prev is not None and pd.notna(today.get("netflow_ratio")) \
            and pd.notna(prev.get("netflow_ratio")) \
            and float(prev["netflow_ratio"]) > 0 \
            and float(today["netflow_ratio"]) < 0:
        bad.append("D")
        reasons.append("主力资金转流出")
    # E. (v2 联动) 撤退预警红色信号 2/3; 信号 1 是 D 族同一事实, 不重复计
    for s in exit_triggers:
        if s.get("id") in (2, 3):
            bad.append("E")
            reasons.append(f"撤退预警：{s.get('detail', '')}")
    if len(bad) >= 2:
        signal = "卖出"
    elif len(bad) == 1:
        signal = "观望"
    else:
        signal = "持有"
        if pr is not None and pr >= PROB_STRONG:
            strong = True
    # 兜底 (v2 联动): 撤退评级「减仓」/「提前离场」时不得为持有
    if exit_level in ("减仓", "提前离场"):
        if signal == "持有":
            signal = "观望"
            strong = False
            if "E" not in bad:
                names = "、".join(s.get("name", "") for s in exit_triggers)
                reasons.append(f"撤退预警：{exit_level}（{names}）")
        else:
            # 信号已是观望/卖出: 追加未在原因里的撤退触发详情 (非 E 族)
            for s in exit_triggers:
                if s.get("id") in (2, 3):
                    continue  # E 族已写过
                reasons.append(f"撤退预警：{s.get('detail', '')}")
    if not reasons:
        reasons = ["模型与指标都未变坏"] if signal == "持有" else reasons
    return signal, strong, reasons


def main():
    day = parse_date(sys.argv[1] if len(sys.argv) > 1 else None)
    ymd = day.strftime("%Y%m%d")
    ds = day.strftime("%Y-%m-%d")
    state = {"active": [], "exited": [], "pending_settle": []}
    if os.path.exists(STATE_PATH):
        try:
            state = json.load(open(STATE_PATH, encoding="utf-8"))
        except Exception as e:
            print(f"state load failed, start fresh: {e}")
    for k in ("active", "exited", "pending_settle"):
        state.setdefault(k, [])
    state.pop("sold_codes", None)  # 不永久拉黑：被剔除的卖出股数据起来了仍可再进选池

    # 幂等 (2026-12-08): 每晚会被跑两次 (主 17:51 管线 + 半小时重试
    # run_chain), 脚本本身必须防重跑。加载时先按 (signal_date, code)
    # 去重待结算, 否则同一信号会被结算两次。
    _seen_ps = set()
    _dedup_ps = []
    for p in state["pending_settle"]:
        _k = (str(p.get("signal_date")), str(p.get("code")).zfill(6))
        if _k in _seen_ps:
            print(f"丢弃重复待结算 {_k}")
            continue
        _seen_ps.add(_k)
        _dedup_ps.append(p)
    state["pending_settle"] = _dedup_ps

    tod = load_day_features(day)
    if tod is None or len(tod) == 0:
        print(f"NO feature rows for {ds}; not a trading day, exit 0")
        return 0
    tod_idx = tod.set_index("code")

    days = trading_days()
    prev_days = days[days < np.datetime64(pd.Timestamp(day))]
    prev_day = pd.Timestamp(prev_days[-1]) if len(prev_days) else None
    prev = load_day_features(prev_day.date()) if prev_day is not None else None
    prev_idx = prev.set_index("code") if prev is not None and len(prev) else None

    # v2 联动: 当日撤退评级 (缺失则现算, 仍缺则无联动继续跑)
    exit_map = load_exit_ratings(day)
    print(f"exit ratings loaded: {len(exit_map)} codes")

    # 1. 初始建仓 (只在状态为空时): 项目第一天 2026-12-01 的前 5。
    if not state["active"] and not state["exited"] and not state["pending_settle"]:
        seed_day = date(2026, 12, 1)
        seed_feat = load_day_features(seed_day)
        seed_idx = seed_feat.set_index("code") if seed_feat is not None and len(seed_feat) else None
        for code, name in load_board_top5(seed_day):
            if seed_idx is None or code not in seed_idx.index:
                continue
            entry_close = float(seed_idx.loc[code, "close"])
            state["active"].append({
                "code": code, "name": name,
                "entry_date": "20261201",
                "entry_close": entry_close, "history": [],
            })
            print(f"初始建仓: {code} {name} 入场日 2026-12-01 入场价 {entry_close}")

    # 2. 先结算上一批信号 (用今天收盘价)
    # 幂等 (2026-12-08): 两道防线, 否则重跑会写出当天错结算行
    # (settle_date == signal_date, ret 0.0) 和重复结算行。
    # (a) 当日才发的信号次日才能结算, signal_date >= 今天的留待以后;
    # (b) (signal_date, code) 已在结算表里的, 说明已结算过, 直接丢弃。
    settled_keys = set()
    if os.path.exists(ACC_PATH):
        try:
            _acc = pd.read_csv(ACC_PATH, usecols=["signal_date", "code"])
            settled_keys = {(str(r.signal_date), str(r.code).zfill(6))
                            for r in _acc.itertuples()}
        except Exception as e:
            print(f"settlement CSV read failed, no dedup guard: {e}")
    settled = []
    still_pending = []
    for p in state["pending_settle"]:
        code = p["code"]
        if str(p["signal_date"]) >= ymd:
            still_pending.append(p)  # 当日信号, 次日再结算
            continue
        if (str(p["signal_date"]), str(code).zfill(6)) in settled_keys:
            print(f"跳过重复结算 {p['signal_date']} {code} {p['signal']}: 已在结算表里")
            continue
        if code not in tod_idx.index:
            still_pending.append(p)
            continue
        ret = float(tod_idx.loc[code, "close"]) / float(p["close_signal_day"]) - 1
        right = None
        if p["signal"] == "卖出":
            right = bool(ret < 0)
        elif p["signal"] == "持有":
            right = bool(ret >= 0.01)
        settled.append({"signal_date": p["signal_date"], "settle_date": ymd,
                        "code": code, "signal": p["signal"],
                        "ret_next": round(ret, 4),
                        "right": ("" if right is None else int(right))})
        settled_keys.add((str(p["signal_date"]), str(code).zfill(6)))
        print(f"结算信号 {p['signal_date']} {code} {p['signal']}: "
              f"次日 {ret*100:+.2f}% {'对' if right else ('错' if right is False else '')}")
    if settled:
        hdr = not os.path.exists(ACC_PATH)
        pd.DataFrame(settled).to_csv(ACC_PATH, mode="a", header=hdr, index=False)
    state["pending_settle"] = still_pending

    # 3. 今晚信号: 每只在跟的算一遍; 与前一晚对比, 信号变化立即记下
    active_codes = [e["code"] for e in state["active"]]
    prob_map = load_prob_raw(day, active_codes)
    new_active = []
    for e in state["active"]:
        code = e["code"]
        # 幂等 (2026-12-08): 该股今天已算过信号 (history 里已有今天),
        # 说明是同日重跑, 跳过: 不重复写 history、不重复加待结算。
        # 该股仍留在 active 里 (首跑若为卖出, 它已不在 active 中)。
        if any(h.get("date") == ymd for h in e.get("history", [])):
            print(f"跳过 {code} {e['name']}: 今天已算过信号 "
                  f"({e['history'][-1].get('signal')}), 不重复写")
            new_active.append(e)
            continue
        prev_signal = e["history"][-1]["signal"] if e.get("history") else None
        trow = tod_idx.loc[code] if code in tod_idx.index else None
        prow = prev_idx.loc[code] if (prev_idx is not None and code in prev_idx.index) else None
        signal, strong, reasons = compute_signal(code, trow, prow, prob_map,
                                                exit_map.get(code))
        change = None
        change_note = None
        if prev_signal and prev_signal != signal:
            change = f"{prev_signal}→{signal}"
            change_note = {"观望→持有": "信号转好, 可继续持有",
                           "观望→卖出": "信号转坏, 立即抛",
                           "持有→观望": "信号转弱, 密切留意",
                           "持有→卖出": "信号转坏, 立即抛"}.get(change)
        close = float(trow["close"]) if trow is not None and pd.notna(trow.get("close")) else None
        cum = (close / float(e["entry_close"]) - 1) if close else None
        e["history"].append({"date": ymd, "signal": signal,
                             "strong": bool(strong),
                             "close": close,
                             "cum_ret": (round(cum, 4) if cum is not None else None),
                             "prob_raw": (round(float(prob_map[code]), 3)
                                          if code in prob_map else None),
                             "reasons": reasons,
                             "change": change, "change_note": change_note})
        e["last_signal"] = signal
        e["last_close"] = close
        e["last_cum_ret"] = (round(cum, 4) if cum is not None else None)
        print(f"{code} {e['name']}: {signal}{'·强' if strong else ''} "
              f"prob_raw={prob_map.get(code)} 现价={close} 累计={cum*100:+.2f}% "
              f"原因={'; '.join(reasons)}" if cum is not None else
              f"{code} {e['name']}: {signal} 原因={'; '.join(reasons)}")
        # 信号留待明晚结算
        if close is not None:
            state["pending_settle"].append({
                "code": code, "signal_date": ymd, "signal": signal,
                "close_signal_day": close})
        if signal == "卖出":
            e["exit_date"] = ymd
            e["exit_close"] = close
            e["exit_ret"] = (round(cum, 4) if cum is not None else None)
            e["exit_reasons"] = reasons
            state["exited"].append(e)
            print(f"  -> 退出跟踪 (卖出信号), 累计 {cum*100:+.2f}%" if cum is not None else "  -> 退出跟踪 (卖出信号)")
        else:
            new_active.append(e)
    state["active"] = new_active

    # 3a2. 已卖出上限 10 支：只限展示。按卖出日期从早到晚排，超出时剔除
    # 最早的一支；被剔除的股不拉黑，数据起来了仍可再进选池、进前五、再买。
    if state["exited"]:
        state["exited"].sort(key=lambda e: (e.get("exit_date") or "", e["code"]))
        while len(state["exited"]) > MAX_EXITED:
            dropped = state["exited"].pop(0)
            print(f"已卖出超 {MAX_EXITED} 支，剔除最早卖出的 {dropped['code']} "
                  f"{dropped['name']}（卖出 {dropped.get('exit_date')}）")

    # 3b. 补位: 保持 5 个席位。卖出退出的空位, 当晚从当日候选池 (前 30)
    # 按综合分最高补进; 补进的当晚也算信号, 当晚信号是卖出则不买、顺延下一只。
    need = 5 - len(state["active"])
    if need > 0:
        pool = load_board_top30(day)
        held = {e["code"] for e in state["active"]}
        gone = {e["code"] for e in state["exited"]}
        cand_codes = [r["code"] for r in pool
                      if r["code"] not in held and r["code"] not in gone]
        cand_prob = load_prob_raw(day, cand_codes) if cand_codes else {}
        for r in pool:
            if need <= 0:
                break
            code = r["code"]
            if code in held or code in gone or code not in tod_idx.index:
                continue
            if (exit_map.get(code) or {}).get("level") == "提前离场":
                print(f"补位跳过 {code} {r['name']}: 撤退总评级提前离场, 不补进")
                continue
            trow = tod_idx.loc[code]
            prow = prev_idx.loc[code] if (prev_idx is not None and code in prev_idx.index) else None
            signal, strong, reasons = compute_signal(code, trow, prow, cand_prob,
                                                    exit_map.get(code))
            if signal == "卖出":
                print(f"补位跳过 {code} {r['name']}: 当晚信号卖出 ({'; '.join(reasons)}), 顺延")
                continue
            close = float(trow["close"])
            e = {"code": code, "name": r["name"],
                 "entry_date": ymd, "entry_close": close, "history": []}
            e["history"].append({"date": ymd, "signal": signal,
                                 "strong": bool(strong), "close": close,
                                 "cum_ret": 0.0,
                                 "prob_raw": (round(float(cand_prob[code]), 3)
                                              if code in cand_prob else None),
                                 "reasons": reasons,
                                 "change": None, "change_note": "今晚从候选池补进"})
            e["last_signal"] = signal
            e["last_close"] = close
            e["last_cum_ret"] = 0.0
            state["active"].append(e)
            state["pending_settle"].append({
                "code": code, "signal_date": ymd, "signal": signal,
                "close_signal_day": close})
            print(f"补位入场: {code} {r['name']} 综合分 {r['composite']} "
                  f"入场价 {close} 今晚信号 {signal}{'·强' if strong else ''} "
                  f"prob_raw={cand_prob.get(code)} 原因={'; '.join(reasons)}")
            held.add(code)
            need -= 1
        if need > 0:
            print(f"补位不足: 候选池已无可补, 仍缺 {need} 席")

    # 4. 写盘: 状态 + 今晚的空间板块数据
    state["updated"] = ymd
    with open(STATE_PATH, "w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False, indent=2)

    def board_row(e):
        h = e["history"][-1] if e.get("history") else {}
        return {"code": e["code"], "name": e["name"],
                "entry_date": e["entry_date"], "entry_close": e["entry_close"],
                "close": e.get("last_close"),
                "cum_ret_pct": (round(e["last_cum_ret"] * 100, 2)
                                if e.get("last_cum_ret") is not None else None),
                "days_held": len(e.get("history", [])),
                "signal": h.get("signal"), "strong": bool(h.get("strong")),
                "prob_raw": h.get("prob_raw"), "reasons": h.get("reasons", []),
                "change": h.get("change"), "change_note": h.get("change_note")}
    payload = {
        "date": ds,
        "rule": "项目从 2026-12-01 正式开始, 12月1号为第一天; 5 个席位, 卖出即退出, 空位从当日候选池按综合分最高补进; 信号每晚收盘后更新; 观望的票一旦信号变好转持有或变坏转卖出, 当晚第一时间显示, 该买进就买进、该抛就抛; 已卖出只留最近 10 支, 第 11 支卖出时剔除卖出日期最早的一支, 被剔除的股数据起来了仍可再进选池、进前五、再买",
        "active": [board_row(e) for e in state["active"]],
        "exited": [{"code": e["code"], "name": e["name"],
                    "entry_date": e["entry_date"], "entry_close": e["entry_close"],
                    "exit_date": e.get("exit_date"), "exit_close": e.get("exit_close"),
                    "exit_ret_pct": (round(e["exit_ret"] * 100, 2)
                                     if e.get("exit_ret") is not None else None),
                    "days_held": len(e.get("history", [])),
                    "exit_reasons": e.get("exit_reasons", []),
                    "change": (e["history"][-1].get("change")
                               if e.get("history") else None),
                    "change_note": (e["history"][-1].get("change_note")
                                    if e.get("history") else None)}
                   for e in state["exited"]],
        "signal_settlement": None,
    }
    # 信号结算汇总 (累计)
    if os.path.exists(ACC_PATH):
        try:
            acc = pd.read_csv(ACC_PATH)
            s = acc[acc["signal"].isin(["卖出", "持有"])]
            if len(s):
                payload["signal_settlement"] = {
                    "n": int(len(s)),
                    "n_right": int((s["right"] == 1).sum()),
                    "sell_n": int((s["signal"] == "卖出").sum()),
                    "sell_right": int(((s["signal"] == "卖出") & (s["right"] == 1)).sum()),
                    "hold_n": int((s["signal"] == "持有").sum()),
                    "hold_right": int(((s["signal"] == "持有") & (s["right"] == 1)).sum()),
                }
        except Exception as e:
            print(f"settlement summary skipped: {e}")
    with open(os.path.join(DATA, f"hold_tracking_{ymd}.json"), "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    print(f"saved data/hold_tracking_{ymd}.json; "
          f"active={len(state['active'])} exited={len(state['exited'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
