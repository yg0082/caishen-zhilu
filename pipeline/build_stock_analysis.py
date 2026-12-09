#!/usr/bin/env python3
"""Build per-stock analysis payload for the 财神指路 Space (2026-12-08 upgrade).

Usage: ./venv/bin/python build_stock_analysis.py [YYYYMMDD] (default: today)

Computes, for every stock in top30 + active holdings:
- 压力线 (max high, last 20 trading days) / 成本线 (MA5) / 支撑线 (min low,
  last 20 trading days), each with % distance from close and a one-line reading.
- 持股成本线: entry_close from hold_tracking (holdings only).
- 六剑强弱分级: binary red/green taken as-is from features_live (model truth);
  tier 强红/弱红/强绿/弱绿 from the underlying continuous metric. Display only,
  never changes model or signal logic.
- 资金: 主力净流入 today / prev day / 3-day mean (fundflow_live amounts).
- 逐条评分条件: board_data scores/raw (top30 only).
- 资金撤退预警 8 信号 (red/orange/yellow) + 3-level discipline.
  Computable: 1 主力由正转负, 2 超大单卖出激增, 3 龙虎榜机构席位净卖出,
  4 高位放量滞涨, 8 量价背离. Since 2026-12-09 also computable FOR
  HOLDINGS (data fetched daily by fetch_exit_signals.py, run before this
  script): 5 封单/炸板 (涨停池+炸板池), 6 分时破均价线 (当日 1 分钟线),
  7 板块龙头走弱 (所属行业板块行情+成交额前三龙头). Top30 non-holdings
  still show 5/6/7 as 待接入 (only holdings are fetched - fetching all
  top30 would be ~100 Eastmoney calls/day and trip the rate limit).
  Missing fetch data -> that signal stays 待接入, never faked.
- 筛选漏斗 counts from board_data (universe -> after limit-up -> top30 -> top5).

Reads (memory-safe, pyarrow filters only):
- data/board_data_<date>.json, data/hold_tracking_<date>.json
- data/features_live.parquet (fallback data/features.parquet)
- data/daily_bars_live.parquet + data/daily_bars.parquet (frozen)
- data/fundflow_live.parquet (fallback data/fundflow.parquet)
- data/lhb_seats_live.parquet (fallback data/lhb_seats.parquet)
Writes data/stock_analysis_<date>.json.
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

SIX = [
    ("sw1_main_inflow", "主力资金"),
    ("sw2_inst_buy", "机构席位"),
    ("sw3_ctrl", "控盘度"),
    ("sw4_volprice", "量价配合"),
    ("sw5_ma_bull", "均线多头"),
    ("sw6_mom_macd", "动量MACD"),
]

EXIT_DEFS = [
    (1, "主力净流入由正转负", "红", "当日主力从净流入翻成净流出，或持续净流出、越流越大。最早的信号，比股价下跌早。"),
    (2, "超大单卖出激增", "红", "超大单净卖出突然放大到近5日均量的2倍以上。买一到买五托单数据待接入。"),
    (3, "龙虎榜机构席位净卖出", "红", "机构专用席位当日合计净卖出。带你进场的人先走了，不能还在里面等。"),
    (4, "高位放量滞涨", "橙", "成交量放到近20日最大，股价却涨不动（当日涨跌幅在±0.5%内）。量是资金跑出来的量，不是追涨的量。"),
    (5, "封单变小、炸板、反复开板", "橙", "待接入：需要盘中封单数据。"),
    (6, "分时冲高回落破均价线", "橙", "待接入：需要分钟线数据。"),
    (7, "板块龙头先走弱", "黄", "待接入：需要板块数据。"),
    (8, "量价背离", "黄", "股价创近5日新高，但主力净流入、成交量都不如前高那天。拉高的人没跟上，是诱多。"),
]


def _read_filtered(path, columns, filters=None):
    return pq.read_table(path, columns=columns, filters=filters).to_pandas()


def _trading_days_before(dates_sorted, day, n):
    """Last n trading days <= day (as YYYY-MM-DD strings), ascending."""
    past = [d for d in dates_sorted if d <= day]
    return past[-n:] if len(past) >= n else past


def build(arg):
    ds = f"{arg[:4]}-{arg[4:6]}-{arg[6:]}"
    board = json.load(open(os.path.join(DATA, f"board_data_{arg}.json"),
                           encoding="utf-8"))
    # 持仓名单：当日 hold_tracking 若还没生成（管线里先于 track_holdings
    # 跑本脚本时），用最近一份更早的 hold_tracking_*.json；只用于定分析
    # 范围与持股成本线，撤退评级本身不依赖它。
    hold = None
    hold_path = os.path.join(DATA, f"hold_tracking_{arg}.json")
    if os.path.exists(hold_path):
        hold = json.load(open(hold_path, encoding="utf-8"))
    else:
        earlier = sorted(
            (f for f in os.listdir(DATA)
             if f.startswith("hold_tracking_") and f.endswith(".json")
             and f[14:22] < arg),
            reverse=True)
        if earlier:
            hold_path = os.path.join(DATA, earlier[0])
            hold = json.load(open(hold_path, encoding="utf-8"))
            print(f"hold_tracking {arg} not yet written, "
                  f"using {earlier[0]} for holdings list")
        else:
            hold = {"active": []}
            print("no hold_tracking file found, holdings list empty")
    top30 = board["top30_by_composite"]
    top5_codes = [r["code"] for r in board["top5"]]
    codes = []
    for r in top30:
        codes.append(r["code"])
    for a in hold["active"]:
        if a["code"] not in codes:
            codes.append(a["code"])
    code_set = set(codes)
    board_by_code = {r["code"]: r for r in top30}
    hold_by_code = {a["code"]: a for a in hold["active"]}

    # ---- features_live (model truth for six-sword binaries + continuous) ----
    feat_cols = ["code", "date", "close", "close_ma5", "main_net_ratio",
                 "huge_net_ratio", "main_net_3d", "inst_net_ratio", "on_lhb",
                 "kongpan", "conc_pctile", "holders_chg", "vol_ratio",
                 "macd_dif", "macd_dea", "ret1", "ret10", "sixswords_cnt6",
                 "sw1_main_inflow", "sw2_inst_buy", "sw3_ctrl",
                 "sw4_volprice", "sw5_ma_bull", "sw6_mom_macd"]
    feat = None
    for p in [os.path.join(DATA, "features_live.parquet"),
              os.path.join(DATA, "features.parquet")]:
        try:
            fdates = _read_filtered(p, ["date"])["date"].astype(str).tolist()
            fdates = sorted(set(fdates))
            days = _trading_days_before(fdates, ds, 2)
            if not days or days[-1] != ds:
                print(f"WARN {p} latest {fdates[-1] if fdates else None} != {ds}")
                continue
            prev_day = days[-2] if len(days) >= 2 else None
            f = _read_filtered(p, feat_cols,
                               filters=[("date", "in", [d for d in days])])
            f["code"] = f["code"].astype(str).str.zfill(6)
            f["date"] = f["date"].astype(str)
            feat = f
            print(f"features from {p}: dates {days}")
            break
        except Exception as e:
            print(f"WARN features {p}: {e}")
            continue
    feat_today = {}
    feat_prev = {}
    if feat is not None:
        for _, r in feat.iterrows():
            (feat_today if r["date"] == ds else feat_prev)[r["code"]] = r

    # ---- daily bars (frozen + live), needed codes only, from 2026-10-01 ----
    bar_cols = ["code", "date", "open", "high", "low", "close", "volume"]
    bars = []
    for p in [os.path.join(DATA, "daily_bars.parquet"),
              os.path.join(DATA, "daily_bars_live.parquet")]:
        try:
            b = _read_filtered(
                p, bar_cols,
                filters=[("code", "in", sorted(code_set)),
                         ("date", ">=", "2026-10-01")])
            bars.append(b)
        except Exception as e:
            print(f"WARN bars {p}: {e}")
    bars = pd.concat(bars, ignore_index=True) if bars else pd.DataFrame()
    bars["code"] = bars["code"].astype(str).str.zfill(6)
    bars["date"] = bars["date"].astype(str)
    bars = bars.sort_values(["code", "date"]).drop_duplicates(
        ["code", "date"], keep="last")
    bars_by_code = {c: g.reset_index(drop=True)
                    for c, g in bars.groupby("code")}

    # ---- fundflow (last 10 trading days) ----
    ff = None
    for p in [os.path.join(DATA, "fundflow_live.parquet"),
              os.path.join(DATA, "fundflow.parquet")]:
        try:
            f = _read_filtered(
                p, ["code", "date", "main_net", "huge_net", "main_pct"],
                filters=[("code", "in", sorted(code_set)),
                         ("date", ">=", "2026-11-20")])
            f["code"] = f["code"].astype(str).str.zfill(6)
            f["date"] = f["date"].astype(str)
            ff = f.sort_values(["code", "date"])
            break
        except Exception as e:
            print(f"WARN fundflow {p}: {e}")
    ff_by_code = {}
    if ff is not None:
        ff_by_code = {c: g.reset_index(drop=True)
                      for c, g in ff.groupby("code")}

    # ---- lhb 机构专用 seats today (dedupe: same seat listed under several
    # reasons appears multiple times; side buy/sell rows duplicate too) ----
    inst_net = {}
    try:
        for p in [os.path.join(DATA, "lhb_seats_live.parquet"),
                  os.path.join(DATA, "lhb_seats.parquet")]:
            try:
                s = _read_filtered(
                    p, ["code", "trade_date", "OPERATEDEPT_NAME", "BUY",
                        "SELL", "NET"],
                    filters=[("trade_date", "==", ds),
                             ("code", "in", sorted(code_set))])
                break
            except Exception:
                s = None
        if s is not None and len(s):
            s["code"] = s["code"].astype(str).str.zfill(6)
            s = s[s["OPERATEDEPT_NAME"].astype(str).str.strip() == "机构专用"]
            s = s.drop_duplicates(["code", "OPERATEDEPT_NAME", "BUY", "SELL"])
            inst_net = s.groupby("code")["NET"].sum().to_dict()
    except Exception as e:
        print(f"WARN lhb seats: {e}")

    def _f(x, default=None):
        try:
            v = float(x)
            return v if np.isfinite(v) else default
        except (TypeError, ValueError):
            return default

    # ---- exit-signals raw data (fetch_exit_signals.py, holdings only) ----
    ex = None
    ex_path = os.path.join(DATA, f"exit_signals_{arg}.json")
    if os.path.exists(ex_path):
        try:
            ex = json.load(open(ex_path, encoding="utf-8"))
        except Exception as e:
            print(f"WARN exit_signals {arg} unreadable: {e}")
    else:
        print(f"exit_signals {arg} not found; signals 5/6/7 stay pending")

    analysis = {}
    hold_pending_ids = set()
    for code in codes:
        name = board_by_code.get(code, {}).get("name") or \
            hold_by_code.get(code, {}).get("name") or ""
        g = bars_by_code.get(code)
        if g is None or len(g) == 0:
            print(f"WARN {code} no bars")
            continue
        g = g[g["date"] <= ds]
        if len(g) == 0 or g.iloc[-1]["date"] != ds:
            print(f"WARN {code} bars end {g.iloc[-1]['date'] if len(g) else None} != {ds}")
            continue
        last = g.iloc[-1]
        close = float(last["close"])
        prev_close = float(g.iloc[-2]["close"]) if len(g) >= 2 else None
        pct_chg = (close / prev_close - 1) * 100 if prev_close else None
        closes = g["close"].astype(float)
        ma5 = float(closes.tail(5).mean()) if len(g) >= 5 else None
        ma10 = float(closes.tail(10).mean()) if len(g) >= 10 else None
        ma20 = float(closes.tail(20).mean()) if len(g) >= 20 else None
        w20 = g.tail(20)
        pressure = float(w20["high"].max())
        support = float(w20["low"].min())
        vol = float(last["volume"])
        vol5 = float(g["volume"].astype(float).iloc[-6:-1].mean()) \
            if len(g) >= 6 else None
        vol_ratio_bars = (vol / vol5) if vol5 else None
        kline = [[r["date"], float(r["open"]), float(r["close"]),
                  float(r["high"]), float(r["low"]), float(r["volume"])]
                 for _, r in g.tail(24).iterrows()]
        w5 = g.tail(5)
        high5 = float(w5["high"].max())
        vol20max = float(w20["volume"].max())

        ft = feat_today.get(code, {})
        fp = feat_prev.get(code, {})

        # ---- lines + one-line readings ----
        def pct(a, b):
            return (a - b) / b * 100 if b else None

        d_pressure = pct(pressure, close)
        d_support = pct(close, support)
        d_cost = pct(close, ma5) if ma5 else None
        lines = {
            "pressure": {
                "price": round(pressure, 2),
                "pct_from_close": round(d_pressure, 2) if d_pressure is not None else None,
                "note": (f"离压力还有约 {d_pressure:.1f}%，放量冲过才算突破，冲不过先减不追。"
                         if d_pressure is not None and d_pressure > 0.05 else
                         "今天就是近20日最高价，压力即现价，站稳才算突破。"),
            },
            "cost": {
                "price": round(ma5, 2) if ma5 else None,
                "pct_from_close": round(d_cost, 2) if d_cost is not None else None,
                "note": ((f"现价在成本线（MA5）上方约 {d_cost:.1f}%，站稳成本线偏多。"
                          if d_cost is not None and d_cost >= 0 else
                          f"现价在成本线（MA5）下方约 {abs(d_cost):.1f}%，跌破成本线说明短期持仓多数被套，要转弱看。")
                         if d_cost is not None else "待接入：MA5 数据不足。"),
            },
            "support": {
                "price": round(support, 2),
                "pct_from_close": round(d_support, 2) if d_support is not None else None,
                "note": (f"离支撑还有约 {d_support:.1f}%，正常回调先看成本线和MA10，真正跌到支撑线附近才谈企稳，跌破支撑线离场。"
                         if d_support is not None and d_support > 0.05 else
                         "今天已探到近20日最低价附近，支撑即现价，跌破支撑线离场。"),
            },
        }
        entry = hold_by_code.get(code, {}).get("entry_close")
        entry = float(entry) if entry is not None else None
        if entry is not None:
            d_entry = pct(close, entry)
            lines["holding_cost"] = {
                "price": round(entry, 2),
                "pct_from_close": round(d_entry, 2) if d_entry is not None else None,
                "note": ((f"现价在你的持股成本线上方约 {d_entry:.1f}%，浮盈。"
                          if d_entry is not None and d_entry >= 0 else
                          f"现价在你的持股成本线下方约 {abs(d_entry):.1f}%，浮亏，成本线是第一道心理关。")
                         if d_entry is not None else "待接入"),
            }

        # ---- funds ----
        ffg = ff_by_code.get(code)
        main_net = main_net_prev = huge_net = None
        main_3d = None
        if ffg is not None and len(ffg):
            ffg = ffg[ffg["date"] <= ds]
            if len(ffg) and ffg.iloc[-1]["date"] == ds:
                main_net = float(ffg.iloc[-1]["main_net"])
                huge_net = float(ffg.iloc[-1]["huge_net"])
            if len(ffg) >= 2:
                main_net_prev = float(ffg.iloc[-2]["main_net"])
            if len(ffg) >= 4:
                main_3d = float(ffg.iloc[-4:-1]["main_net"].mean())

        # ---- six swords: binary from features (model truth), tier from metric ----
        six = []
        red_names, green_names = [], []
        for key, label in SIX:
            b = _f(ft.get(key)) if len(ft) else None
            if b is None:
                # fallback: compute sw1/sw4/sw5 from bars+fundflow; else pending
                if key == "sw1_main_inflow":
                    b = 1.0 if (main_net or 0) > 0 else 0.0
                elif key == "sw4_volprice":
                    vr = _f(ft.get("vol_ratio")) if len(ft) else vol_ratio_bars
                    b = 1.0 if (pct_chg or 0) > 0 and (vr or 0) > 1.2 else 0.0
                elif key == "sw5_ma_bull":
                    b = 1.0 if (ma5 and ma10 and ma20 and ma5 > ma10 > ma20) else 0.0
                elif key == "sw2_inst_buy":
                    b = 1.0 if inst_net.get(code, 0) > 0 else 0.0
                else:
                    b = None
            if b is None:
                six.append({"key": key, "label": label, "state": "待接入",
                            "value": None, "dist": None,
                            "note": "待接入：该剑的量纲数据未到。"})
                green_names.append(f"{label}（待接入）")
                continue
            red = b >= 0.5
            (red_names if red else green_names).append(label)
            state, value, dist, note = _tier_sword(
                key, red, ft, ma5, close, pct_chg, vol_ratio_bars, inst_net.get(code))
            six.append({"key": key, "label": label, "state": state,
                        "value": value, "dist": dist, "note": note})
        red_n = sum(1 for s in six if s["state"] in ("强红", "弱红"))
        green_n = sum(1 for s in six if s["state"] in ("强绿", "弱绿"))

        # ---- exit signals (8) ----
        sigs = []
        # 1 主力由正转负
        if main_net is not None and main_net_prev is not None:
            trig = main_net < 0 and main_net_prev > 0
            sigs.append(_sig(1, trig,
                              f"今日主力净流出 {abs(main_net)/1e8:.2f}亿，昨日净流入 {main_net_prev/1e8:.2f}亿。"
                              if trig else
                              f"今日主力净{'流入' if main_net >= 0 else '流出'} {abs(main_net)/1e8:.2f}亿，昨日净{'流入' if main_net_prev >= 0 else '流出'} {abs(main_net_prev)/1e8:.2f}亿，未翻转。"))
        else:
            sigs.append(_sig(1, False, "待接入：资金流数据未到。", pending=True))
        # 2 超大单卖出激增
        if ffg is not None and len(ffg) >= 6 and huge_net is not None:
            prev_huge = ffg.iloc[-6:-1]["huge_net"].astype(float).abs().mean()
            trig = huge_net < 0 and abs(huge_net) >= 2 * prev_huge and prev_huge > 0
            sigs.append(_sig(2, trig,
                              f"今日超大单净卖出 {abs(huge_net)/1e8:.2f}亿，为近5日均量 {prev_huge/1e8:.2f}亿的 {abs(huge_net)/prev_huge:.1f} 倍。"
                              if trig else
                              f"今日超大单净{'卖出' if huge_net < 0 else '买入'} {abs(huge_net)/1e8:.2f}亿，未到近5日均量 {prev_huge/1e8:.2f}亿的 2 倍。"
                              "（买一到买五托单数据待接入）"))
        else:
            sigs.append(_sig(2, False, "待接入：超大单数据不足。", pending=True))
        # 3 龙虎榜机构席位净卖出
        if code in inst_net:
            net = inst_net[code]
            sigs.append(_sig(3, net < 0,
                              f"龙虎榜机构专用席位合计净卖出 {abs(net)/1e8:.2f}亿。"
                              if net < 0 else
                              f"龙虎榜机构专用席位合计净买入 {net/1e8:.2f}亿，未见机构净卖出。"))
        else:
            on = _f(ft.get("on_lhb")) if len(ft) else None
            sigs.append(_sig(3, False,
                              "未见机构专用席位（今日未上榜或无机构席位数据）。"
                              if on != 1 else
                              "今日上榜但未见机构专用席位净卖出。"))
        # 4 高位放量滞涨
        if vol is not None:
            trig = abs(vol - vol20max) < 1e-9 and pct_chg is not None and abs(pct_chg) <= 0.5
            sigs.append(_sig(4, trig,
                              f"今日成交量 {vol/1e4:.1f}万手为近20日最大，当日涨跌 {pct_chg:+.2f}%，放量不涨。"
                              if trig else
                              f"今日成交量 {vol/1e4:.1f}万手，近20日最大 {vol20max/1e4:.1f}万手，当日涨跌 {pct_chg:+.2f}%，未同时满足放量滞涨。"))
        else:
            sigs.append(_sig(4, False, "待接入：成交量数据未到。", pending=True))
        # 5 封单变小、炸板、反复开板 (exit_signals: 涨停池/炸板池)
        if ex is not None and code in hold_by_code:
            if code in (ex.get("zbgc_pool") or {}):
                z = ex["zbgc_pool"][code]
                sigs.append(_sig(5, True,
                    f"今日曾涨停后开板（炸板），炸板 {z['break_times']} 次，"
                    f"振幅 {z['amplitude']:.2f}%，收盘未封住。"))
            elif code in (ex.get("zt_pool") or {}):
                z = ex["zt_pool"][code]
                bt = z["break_times"]
                if bt >= 2:
                    sigs.append(_sig(5, True,
                        f"今日涨停，炸板 {bt} 次（反复开板），最后封板 "
                        f"{z['last_seal']}，封板资金 {z['seal_funds_yi']:.2f}亿。"))
                elif bt == 1:
                    sigs.append(_sig(5, False,
                        f"今日涨停，炸板 1 次后回封，最后封板 {z['last_seal']}，"
                        f"封板资金 {z['seal_funds_yi']:.2f}亿。"))
                else:
                    sigs.append(_sig(5, False,
                        f"今日涨停未炸板，封板资金 {z['seal_funds_yi']:.2f}亿，"
                        f"最后封板 {z['last_seal']}。"))
            else:
                sigs.append(_sig(5, False, "今日未触及涨停，无封单/炸板信号。"))
        else:
            sigs.append(_sig(5, False, EXIT_DEFS[4][3], pending=True))
        # 6 分时冲高回落破均价线 (exit_signals: 当日 1 分钟线)
        if ex is not None and code in hold_by_code and code in (ex.get("minute") or {}):
            mn = ex["minute"][code]
            vwap = mn.get("vwap")
            day_high = mn.get("day_high")
            if vwap and day_high and prev_close:
                peak_pct = (day_high / prev_close - 1) * 100
                below = close < vwap
                trig = peak_pct >= 3.0 and below
                if trig:
                    detail = (f"日内最高涨 {peak_pct:+.2f}%，收盘 {close:.2f} 元跌破"
                              f"当日均价线 {vwap:.2f} 元（较日内高点回落 "
                              f"{(day_high - close) / day_high * 100:.2f}%）。")
                else:
                    leg = ("冲高不到 3%" if peak_pct < 3.0 else
                           "收盘站上均价线" if not below else "")
                    detail = (f"日内最高涨 {peak_pct:+.2f}%，收盘 {close:.2f} 元"
                              f"{'跌破' if below else '站上'}当日均价线 {vwap:.2f} 元，"
                              f"未同时满足冲高回落破均价（{leg}）。")
                sigs.append(_sig(6, trig, detail))
            else:
                sigs.append(_sig(6, False, "待接入：分钟线数据不足。", pending=True))
        else:
            sigs.append(_sig(6, False, EXIT_DEFS[5][3], pending=True))
        # 7 板块龙头先走弱 (exit_signals: 板块行情 + 成交额前三龙头)
        if ex is not None and code in hold_by_code and code in (ex.get("board") or {}):
            bd = ex["board"][code]
            leaders = bd["leaders"]
            lavg = sum(l["chg"] for l in leaders) / len(leaders)
            bchg = bd["board_chg"]
            trig = lavg < 0 and lavg < bchg - 1.0
            lstr = "、".join(f"{l['name']}{l['chg']:+.2f}%" for l in leaders)
            if trig:
                detail = (f"所属板块【{bd['board']}】当日 {bchg:+.2f}%，板块内成交额前三"
                          f"龙头平均 {lavg:+.2f}%（{lstr}），龙头先走弱。")
            else:
                detail = (f"所属板块【{bd['board']}】当日 {bchg:+.2f}%，板块内成交额前三"
                          f"龙头平均 {lavg:+.2f}%（{lstr}），未见龙头先走弱。")
            sigs.append(_sig(7, trig, detail))
        else:
            sigs.append(_sig(7, False, EXIT_DEFS[6][3], pending=True))
        # 8 量价背离
        if ffg is not None and len(ffg) >= 5:
            ff5 = ffg.tail(5)
            trig = (abs(close - high5) < 1e-9 and main_net is not None
                    and main_net < float(ff5["main_net"].max())
                    and vol < vol20max and vol < float(w5["volume"].max()))
            sigs.append(_sig(8, trig,
                              "股价创近5日新高，但主力净流入、成交量都不如前高那天。"
                              if trig else
                              "未创近5日新高，或资金/量能同步新高，未见量价背离。"))
        else:
            sigs.append(_sig(8, False, "待接入：资金流数据不足。", pending=True))
        red_c = sum(1 for s in sigs if s["triggered"] and s["level"] == "红")
        org_c = sum(1 for s in sigs if s["triggered"] and s["level"] == "橙")
        yel_c = sum(1 for s in sigs if s["triggered"] and s["level"] == "黄")
        if red_c >= 1:
            level = "提前离场"
        elif org_c >= 1 or yel_c >= 2:
            level = "减仓"
        elif yel_c == 1:
            level = "警惕"
        else:
            level = "安全"
        pending_ids = [s["id"] for s in sigs if s["pending"]]
        if code in hold_by_code:
            hold_pending_ids.update(pending_ids)
        exit_block = {"signals": sigs, "red": red_c, "orange": org_c,
                      "yellow": yel_c, "level": level,
                      "computable": 8 - len(pending_ids), "pending_ids": pending_ids}

        # ---- 逐条评分条件 (top30 only) ----
        brow = board_by_code.get(code, {})
        scores = brow.get("scores")
        raw = brow.get("raw")

        analysis[code] = {
            "name": name, "close": round(close, 2),
            "pct_chg": round(pct_chg, 2) if pct_chg is not None else None,
            "ma5": round(ma5, 2) if ma5 else None,
            "ma10": round(ma10, 2) if ma10 else None,
            "ma20": round(ma20, 2) if ma20 else None,
            "lines": lines,
            "funds": {
                "main_net_yi": round(main_net / 1e8, 2) if main_net is not None else None,
                "main_net_prev_yi": round(main_net_prev / 1e8, 2) if main_net_prev is not None else None,
                "main_3d_yi": round(main_3d / 1e8, 2) if main_3d is not None else None,
                "main_ratio": _f(ft.get("main_net_ratio")) if len(ft) else None,
                "huge_net_yi": round(huge_net / 1e8, 2) if huge_net is not None else None,
                "inst_net_yi": round(inst_net[code] / 1e8, 2) if code in inst_net else None,
                "on_lhb": int(_f(ft.get("on_lhb"), 0)) if len(ft) else None,
                "vol_ratio": round(_f(ft.get("vol_ratio")) or vol_ratio_bars, 2)
                             if (_f(ft.get("vol_ratio")) or vol_ratio_bars) else None,
            },
            "six": six, "six_red": red_n, "six_green": green_n,
            "six_summary": (f"六剑 {red_n} 红 {green_n} 绿：红：{'、'.join(red_names) or '无'}；"
                            f"绿：{'、'.join(green_names) or '无'}。"),
            "scores": scores, "raw": raw,
            "composite": brow.get("composite"),
            "prob": brow.get("prob"),
            "holding": hold_by_code.get(code),
            "exit": exit_block,
            "kline": kline,
        }
    # Funnel counts (2026-12-08 corrected): board["universe"] is already
    # POST-exclusion (buyable). The start must be the pre-exclusion total
    # (universe_total, else universe + excluded); using universe - excluded
    # as after_limit_up double-counts the exclusion (12-07: true funnel is
    # 3054 -> 46 -> 3008 -> 30 -> 5, not 3008 -> 46 -> 2962).
    _total = board.get("universe_total") or (
        board["universe"] + board["excluded_limit_up"])
    funnel = {
        "universe": _total,
        "excluded_limit_up": board["excluded_limit_up"],
        "after_limit_up": board["universe"],
        "candidate_top30": len(top30),
        "top5": len(board["top5"]),
    }
    _n_hold = len(hold["active"]) if hold else 0
    out = {"date": board["date"], "funnel": funnel,
           "codes": codes, "top5": top5_codes,
           "holdings": [a["code"] for a in hold["active"]],
           "analysis": analysis,
           "meta": {"features_prev_day": prev_day if feat is not None else None,
                    "signals_computable": (8 - len(hold_pending_ids)) if _n_hold else 5,
                    "signals_pending": sorted(hold_pending_ids) if _n_hold else [5, 6, 7],
                    "signals_note": "5/6/7 仅持仓股可算（top30 非持仓仍待接入）"}}
    out_path = os.path.join(DATA, f"stock_analysis_{arg}.json")
    json.dump(out, open(out_path, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print(f"saved {out_path}; codes={len(codes)} funnel={funnel}")
    return out


def _sig(i, triggered, detail, pending=False):
    _id, name, level, desc = EXIT_DEFS[i - 1]
    return {"id": i, "name": name, "level": level, "triggered": bool(triggered),
            "pending": pending, "detail": detail, "desc": desc}


def _tier_sword(key, red, ft, ma5, close, pct_chg, vol_ratio_bars, inst_net_amt):
    """Return (state, value, dist, note). Binary `red` is model truth."""
    def f(x, default=None):
        try:
            v = float(x)
            return v if np.isfinite(v) else default
        except (TypeError, ValueError):
            return default
    if key == "sw1_main_inflow":
        r = f(ft.get("main_net_ratio"))
        if r is None:
            return ("弱红" if red else "弱绿", None, None, "主力净流入占比数据未到，按二值弱档显示。")
        pp = r * 100
        if r == 0:
            return ("弱红" if red else "弱绿", 0.0, 0.0,
                    "今日主力净流入为零，未见主力进出，按弱档显示。")
        if red:
            st = "强红" if r >= 0.05 else "弱红"
            note = (f"主力净流入占成交额 {pp:+.1f}%，{'流入扎实' if r >= 0.05 else '刚过零线，流入不强'}。"
                    f"回落 {pp:.1f} 个百分点翻绿。")
        else:
            st = "强绿" if r <= -0.05 else "弱绿"
            note = (f"主力净流出占成交额 {abs(pp):.1f}%，{'流出明显' if r <= -0.05 else '刚翻负，流出不重'}。"
                    f"回升 {abs(pp):.1f} 个百分点翻红。")
        return st, round(r, 4), round(-pp, 2), note
    if key == "sw2_inst_buy":
        r = f(ft.get("inst_net_ratio"))
        if r is None:
            return ("弱红" if red else "弱绿", None, None, "机构净流入占比数据未到，按二值弱档显示。")
        pp = r * 100
        if r == 0:
            return ("弱红" if red else "弱绿", 0.0, 0.0,
                    "今日无机构席位净流入/流出（未上榜），按弱档显示。")
        if red:
            st = "强红" if r >= 0.02 else "弱红"
            note = (f"机构净流入占成交额 {pp:+.1f}%，{'机构在买且量不小' if r >= 0.02 else '机构刚净买入，量不大'}。"
                    f"回落 {pp:.1f} 个百分点翻绿。")
        else:
            st = "强绿" if r <= -0.02 else "弱绿"
            note = (f"机构净流出占成交额 {abs(pp):.1f}%，{'机构在卖' if r <= -0.02 else '机构刚净卖出，量不大'}。"
                    f"回升 {abs(pp):.1f} 个百分点翻红。")
        return st, round(r, 4), round(-pp, 2), note
    if key == "sw3_ctrl":
        c = f(ft.get("conc_pctile"))
        h = f(ft.get("holders_chg"))
        if c is None:
            return ("弱红" if red else "弱绿", None, None, "筹码集中度数据未到，按二值弱档显示。")
        h = h if h is not None else 0.0
        if red:
            st = "强红" if c <= 0.3 else "弱红"
            note = (f"筹码集中度分位 {c:.2f}（越低越集中），股东户数减少 {abs(h):.1f}%。"
                    f"分位回升 {(0.5 - c) * 100:.0f} 个百分点或户数转增翻绿。")
            return st, round(c, 3), round((0.5 - c) * 100, 1), note
        if c >= 0.5:
            st = "强绿" if c >= 0.7 or h > 0 else "弱绿"
            note = (f"筹码集中度分位 {c:.2f}，股东户数{'增加' if h > 0 else '减少'} {abs(h):.1f}%。"
                    f"分位回落 {(c - 0.5) * 100:.0f} 个百分点（且户数转减）才翻红。")
            return st, round(c, 3), round((c - 0.5) * 100, 1), note
        st = "强绿" if h > 0 else "弱绿"
        note = (f"筹码集中度分位 {c:.2f}（已够集中），但股东户数增加 {h:.1f}%，户数转减少才翻红。")
        return st, round(c, 3), 0.0, note
    if key == "sw4_volprice":
        vr = f(ft.get("vol_ratio")) or vol_ratio_bars
        if vr is None:
            return ("弱红" if red else "弱绿", None, None, "量比数据未到，按二值弱档显示。")
        r1 = pct_chg if pct_chg is not None else f(ft.get("ret1"), 0) * 100
        if red:
            st = "强红" if vr >= 2.0 else "弱红"
            note = (f"上涨 {r1:+.2f}%，量比 {vr:.2f}，{'放量上涨' if vr >= 2.0 else '温和放量上涨'}。"
                    f"量比回落 {vr - 1.2:.2f} 翻绿。")
        else:
            st = "强绿" if vr >= 2.0 and r1 < 0 else "弱绿"
            note = (f"当日涨跌 {r1:+.2f}%，量比 {vr:.2f}。"
                    f"{'放量下跌，量价转弱。' if vr >= 2.0 and r1 < 0 else '量价未共振。'}"
                    f"量比升到 1.2 且收涨翻红。")
        return st, round(vr, 2), round(vr - 1.2, 2), note
    if key == "sw5_ma_bull":
        ratio = (close / ma5) if (ma5 and close) else None
        if ratio is None:
            return ("弱红" if red else "弱绿", None, None, "MA5 数据未到，按二值弱档显示。")
        d = (ratio - 1) * 100
        if red:
            st = "强红" if ratio >= 1.0 else "弱红"
            note = (f"均线多头排列（MA5>MA10>MA20），收盘在 MA5 {'上方' if d >= 0 else '下方'} {abs(d):.1f}%。"
                    f"{'站稳均线偏多。' if d >= 0 else '收盘刚跌破 MA5，弱红。'}")
        else:
            st = "强绿" if ratio < 0.98 else "弱绿"
            note = (f"均线未多头排列，收盘在 MA5 {'上方' if d >= 0 else '下方'} {abs(d):.1f}%。"
                    f"收盘站回 MA5 且均线走多翻红。")
        return st, round(ratio, 4), round(d, 2), note
    if key == "sw6_mom_macd":
        dif = f(ft.get("macd_dif"))
        dea = f(ft.get("macd_dea"))
        if dif is None or dea is None or not close:
            return ("弱红" if red else "弱绿", None, None, "MACD 数据未到，按二值弱档显示。")
        gap = (dif - dea) / close * 1000  # 千分比
        if red:
            st = "强红" if gap >= 3 else "弱红"
            note = (f"DIF {dif:.3f} 在 DEA {dea:.3f} 上方，差值 {dif - dea:+.3f}，{'动量强' if gap >= 3 else '刚金叉，动量不强'}。"
                    f"DIF 回落 {dif - dea:.3f} 翻绿。")
        else:
            st = "强绿" if gap <= -3 else "弱绿"
            note = (f"DIF {dif:.3f} 在 DEA {dea:.3f} 下方，差值 {dif - dea:+.3f}，{'死叉后动量偏空' if gap <= -3 else '刚死叉，动量未走坏太多'}。"
                    f"DIF 回升 {dea - dif:.3f} 翻红。")
        return st, round(dif - dea, 4), round(dif - dea, 4), note
    return ("弱红" if red else "弱绿", None, None, "")


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1].isdigit() \
        else date.today().strftime("%Y%m%d")
    sys.exit(0 if build(arg) else 1)
