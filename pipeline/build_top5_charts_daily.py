#!/usr/bin/env python3
"""A股决策大模型 · 每日实战 · 前 5 只近 24 交易日图表数据 (build_top5_charts_daily.py).

给空间“财神指路”前 5 只重画 4 张图用:
  K线带主力进场/撤退色块、六剑 6 行红绿标记、机构启动控盘度柱状、主力追踪柱状。
输入: data/board_data_<YYYYMMDD>.json (top5 代码)。
输出: data/top5_charts_<YYYYMMDD>.json:
  {date, codes: {code: {name, days: [{date, open, close, high, low,
    main_entry_flag, main_exit_flag, main_net_ratio,
    sw1_main_inflow, sw2_inst_buy, sw3_ctrl, sw4_volprice, sw5_ma_bull, sw6_mom_macd,
    six_cnt6, kongpan, ctrl_ratio, inst_net_ratio}]}}}
K线 OHLC 取日线 (冻结 + 每日新增); 指标取特征表 (冻结 + 每日新增)。
只用截至当日的数据, 无未来泄露。

用法: ./venv/bin/python build_top5_charts_daily.py [YYYYMMDD] (缺省今天)
"""
import json
import os
import sys
from datetime import date

import pandas as pd
import pyarrow.parquet as pq

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("CAISHEN_DATA_DIR") or os.path.join(BASE, "data")
N_DAYS = 24
FEAT_COLS = ["main_entry_flag", "main_exit_flag", "main_net_ratio",
             "sw1_main_inflow", "sw2_inst_buy", "sw3_ctrl", "sw4_volprice",
             "sw5_ma_bull", "sw6_mom_macd",
             "kongpan", "ctrl_ratio", "inst_net_ratio"]


def read_filtered(path, columns, codes, date_max):
    """按代码过滤读 parquet (pyarrow pushdown), 只要 <= date_max 的行。"""
    if not os.path.exists(path):
        return pd.DataFrame()
    t = pq.read_table(path, columns=columns,
                      filters=[("code", "in", codes)])
    df = t.to_pandas()
    df["date"] = pd.to_datetime(df["date"])
    return df[df["date"] <= date_max]


def main():
    arg = sys.argv[1] if len(sys.argv) > 1 else date.today().strftime("%Y%m%d")
    target = pd.Timestamp(arg)
    board_path = os.path.join(DATA, f"board_data_{arg}.json")
    if not os.path.exists(board_path):
        print(f"board_data 缺失: {board_path}, 先跑 build_board_data_daily.py")
        return 1
    board = json.load(open(board_path, encoding="utf-8"))
    top5 = board["top5"]
    codes = [r["code"] for r in top5]
    names = {r["code"]: r["name"] for r in top5}

    # 日线 OHLC (冻结 + 每日新增)
    bars = pd.concat([
        read_filtered(os.path.join(DATA, "daily_bars.parquet"),
                      ["code", "date", "open", "close", "high", "low"],
                      codes, target),
        read_filtered(os.path.join(DATA, "daily_bars_live.parquet"),
                      ["code", "date", "open", "close", "high", "low"],
                      codes, target),
    ], ignore_index=True)
    bars = bars.drop_duplicates(subset=["code", "date"], keep="last")

    # 特征指标 (冻结 + 每日新增)
    feats = pd.concat([
        read_filtered(os.path.join(DATA, "features.parquet"),
                      ["code", "date"] + FEAT_COLS, codes, target),
        read_filtered(os.path.join(DATA, "features_live.parquet"),
                      ["code", "date"] + FEAT_COLS, codes, target),
    ], ignore_index=True)
    feats = feats.drop_duplicates(subset=["code", "date"], keep="last")

    # 交易日历: 取特征表日期并集 (只含已有特征数据的交易日), 目标日之前最近 24 个
    days = sorted(set(feats["date"].dropna().unique()) |
                  set(bars["date"].dropna().unique()))
    days = [d for d in days if d <= target]
    use_days = days[-N_DAYS:]
    if len(use_days) < N_DAYS:
        print(f"警告: 可用交易日只有 {len(use_days)} 个 (< {N_DAYS})")

    merged = bars.merge(feats, on=["code", "date"], how="left")
    merged = merged[merged["date"].isin(use_days)].sort_values(["code", "date"])

    out = {"date": arg, "n_days": len(use_days),
           "dates": [pd.Timestamp(d).strftime("%Y-%m-%d") for d in use_days],
           "codes": {}}
    for code in codes:
        sub = merged[merged["code"] == code].copy()
        sub = sub.sort_values("date")
        sw = ["sw1_main_inflow", "sw2_inst_buy", "sw3_ctrl", "sw4_volprice",
              "sw5_ma_bull", "sw6_mom_macd"]
        sub["six_cnt6"] = sub[sw].fillna(0).sum(axis=1).astype(int)
        days_list = []
        for _, r in sub.iterrows():
            days_list.append({
                "date": pd.Timestamp(r["date"]).strftime("%Y-%m-%d"),
                "open": None if pd.isna(r["open"]) else float(r["open"]),
                "close": None if pd.isna(r["close"]) else float(r["close"]),
                "high": None if pd.isna(r["high"]) else float(r["high"]),
                "low": None if pd.isna(r["low"]) else float(r["low"]),
                "main_entry_flag": None if pd.isna(r["main_entry_flag"]) else int(r["main_entry_flag"]),
                "main_exit_flag": None if pd.isna(r["main_exit_flag"]) else int(r["main_exit_flag"]),
                "main_net_ratio": None if pd.isna(r["main_net_ratio"]) else float(r["main_net_ratio"]),
                "sw1_main_inflow": None if pd.isna(r["sw1_main_inflow"]) else int(r["sw1_main_inflow"]),
                "sw2_inst_buy": None if pd.isna(r["sw2_inst_buy"]) else int(r["sw2_inst_buy"]),
                "sw3_ctrl": None if pd.isna(r["sw3_ctrl"]) else int(r["sw3_ctrl"]),
                "sw4_volprice": None if pd.isna(r["sw4_volprice"]) else int(r["sw4_volprice"]),
                "sw5_ma_bull": None if pd.isna(r["sw5_ma_bull"]) else int(r["sw5_ma_bull"]),
                "sw6_mom_macd": None if pd.isna(r["sw6_mom_macd"]) else int(r["sw6_mom_macd"]),
                "six_cnt6": int(r["six_cnt6"]),
                "kongpan": None if pd.isna(r["kongpan"]) else float(r["kongpan"]),
                "ctrl_ratio": None if pd.isna(r["ctrl_ratio"]) else float(r["ctrl_ratio"]),
                "inst_net_ratio": None if pd.isna(r["inst_net_ratio"]) else float(r["inst_net_ratio"]),
            })
        out["codes"][code] = {"name": names[code], "n": len(days_list),
                              "days": days_list}
        print(f"  {code} {names[code]}: {len(days_list)} 天 "
              f"({days_list[0]['date']} ~ {days_list[-1]['date']})")
    out_path = os.path.join(DATA, f"top5_charts_{arg}.json")
    json.dump(out, open(out_path, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print(f"saved {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
