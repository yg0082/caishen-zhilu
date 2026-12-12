#!/usr/bin/env python3
"""Assemble the daily Space update payload (财神指路).

Usage: ./venv/bin/python assemble_space_update.py [YYYYMMDD] (default: today)
- Reads data/board_data_<YYYYMMDD>.json (top30/top5) and
  data/top5_charts_<YYYYMMDD>.json (top5, last 24 trading days).
- Adds today's close (from data/daily_bars_live.parquet, fallback to
  data/daily_bars.parquet) to each top30 row.
- Compacts the charts into parallel arrays (o/c/h/l/entry/exit/mnet/sw/
  kongpan/inst) aligned with charts.dates, same shape as
  data/space_update_20261201.json.
- Writes data/space_update_<YYYYMMDD>.json.
- Also emits top-level "max_prob": the max calibrated prob over the
  buyable universe (sim_universe). The space renders its
  "全市场最高校准概率" line from this field, never from a hardcoded
  number -- 2026-12-08's 0.508 went stale after the margin refill moved
  the real max to 0.494, because the sentence was a template literal.
"""
import json
import os
import sys
from datetime import date

import pandas as pd

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("CAISHEN_DATA_DIR") or os.path.join(BASE, "data")


def _model_acc():
    acc = json.load(open(os.path.join(DATA, "model_accuracy.json"),
                         encoding="utf-8"))
    try:
        meta = json.load(open(os.path.join(DATA, "live_model", "meta.json"),
                              encoding="utf-8"))
        if meta.get("version") != acc.get("version"):
            print(f"WARNING model_accuracy version {acc.get('version')} "
                  f"!= live meta {meta.get('version')}; update "
                  f"data/model_accuracy.json")
    except Exception as e:
        print(f"WARNING cannot check live meta version: {e}")
    return {"version": acc["version"], "main": acc["main"],
            "main2026": acc["main2026"], "orig": acc["orig"]}


def main():
    arg = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1].isdigit() \
        else date.today().strftime("%Y%m%d")
    ds = f"{arg[:4]}-{arg[4:6]}-{arg[6:]}"
    board = json.load(open(os.path.join(DATA, f"board_data_{arg}.json"),
                           encoding="utf-8"))
    charts_raw = json.load(open(os.path.join(DATA, f"top5_charts_{arg}.json"),
                                encoding="utf-8"))
    # today's close prices (live first, then frozen)
    close_map = {}
    for path in [os.path.join(DATA, "daily_bars_live.parquet"),
                 os.path.join(DATA, "daily_bars.parquet")]:
        try:
            df = pd.read_parquet(path, columns=["code", "date", "close"])
            df = df[df["date"].astype(str) == ds]
            for r in df.itertuples():
                close_map[str(r.code).zfill(6)] = float(r.close)
            if close_map:
                break
        except Exception:
            continue
    top30 = []
    for r in board["top30_by_composite"]:
        row = dict(r)
        row["close"] = close_map.get(r["code"])
        top30.append(row)
    missing_close = [r["code"] for r in top30 if r["close"] is None]
    if missing_close:
        print(f"WARN no close for {len(missing_close)} codes: {missing_close}")

    sw_keys = ["sw1_main_inflow", "sw2_inst_buy", "sw3_ctrl",
               "sw4_volprice", "sw5_ma_bull", "sw6_mom_macd"]
    codes = {}
    for code, v in charts_raw["codes"].items():
        days = sorted(v["days"], key=lambda d: d["date"])
        codes[code] = {
            "name": v["name"],
            "o": [d["open"] for d in days],
            "c": [d["close"] for d in days],
            "h": [d["high"] for d in days],
            "l": [d["low"] for d in days],
            "entry": [0 if d["main_entry_flag"] is None else d["main_entry_flag"]
                      for d in days],
            "exit": [0 if d["main_exit_flag"] is None else d["main_exit_flag"]
                     for d in days],
            "mnet": [d["main_net_ratio"] for d in days],
            "sw": [[0 if d[k] is None else d[k] for k in sw_keys] for d in days],
            "kongpan": [d["kongpan"] for d in days],
            "inst": [d["inst_net_ratio"] for d in days],
        }
    out = {
        "date": board["date"],
        "universe": board["universe"],
        "universe_total": board.get("universe_total"),
        "model_note": board.get("model_note", ""),
        # 2026-12-09: max calibrated prob, computed from the fresh board
        # every run. sim_universe carries prob per buyable stock; the max
        # stock is buyable in practice (2026-12-08: 002242, 0.49376106),
        # matching the board's own prob check and live_picks max. None
        # when no probs are present -- never block the update.
        "max_prob": (max(r["prob"] for r in board.get("sim_universe") or []
                         if r.get("prob") is not None)
                     if board.get("sim_universe") else None),
        "top30": top30,
        "top5": board["top5"],
        # 2026-12-08: full buyable list for the 人工模拟 search box
        # (code/name/composite/prob/scores/raw per stock). Missing on old
        # board files -> omit, never block the update.
        "sim_universe": board.get("sim_universe"),
        "charts": {"dates": charts_raw["dates"], "codes": codes},
        # 2026-12-12: model version + out-of-sample accuracy for the
        # space MODEL_ACC block. Single source data/model_accuracy.json,
        # cross-checked against live meta version; refresh must render
        # MODEL_ACC from this, never hardcode version/accuracy in prose
        # (stale v3 37.89% sat in the intro until 2026-12-12).
        "model_acc": _model_acc(),
    }
    # 2026-12-08: per-stock analysis (detail page), funnel, exit signals.
    # build_stock_analysis is called inline so every run_chain refresh
    # regenerates them; a failure here must never block the space update.
    try:
        import build_stock_analysis
        ana = build_stock_analysis.build(arg)
        out["analysis"] = ana["analysis"]
        out["funnel"] = ana["funnel"]
        out["analysis_codes"] = ana["codes"]
        out["analysis_meta"] = ana["meta"]
        print(f"analysis merged: {len(ana['analysis'])} codes")
    except Exception as e:
        print(f"WARN stock analysis skipped: {type(e).__name__}: {e}")
    out_path = os.path.join(DATA, f"space_update_{arg}.json")
    json.dump(out, open(out_path, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print(f"saved {out_path}; top30={len(top30)} top5={len(board['top5'])} "
          f"charts_dates={len(charts_raw['dates'])} "
          f"missing_close={len(missing_close)}")
    return 0 if not missing_close else 0


if __name__ == "__main__":
    sys.exit(main())
