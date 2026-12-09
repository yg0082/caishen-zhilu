#!/usr/bin/env python3
"""模型新鲜度检查 (verify_model_freshness.py) —— D-1 目标的守门员。

用户 2026-12-08 21:25 定: 每天晚上打分用的模型, 训练数据要含到昨天 (D-1)。
标签至少滞后 1 个交易日 (次日收盘价才能算标签), D-1 是最快能做到的。

本脚本只检查、不改任何东西、永不让管线失败 (退出 0):
  - D-1 目标 = 今天之前的最近一个交易日 (collect_opening.is_trading_day)。
  - live 模型 cutoff = data/live_model/meta.json 的 cutoff (+ trained_at)。
  - 训练表已标注 cutoff = features.parquet 里 next_open/next_close
    非空的最大日期 (与 train_live_daily_v5.py 同口径)。
  - FRESH = live cutoff >= D-1; STALE = live cutoff < D-1 (报差几天、
    差哪几天、训练表里已备好但模型还没吃到的天)。
  - STALE 时的正常原因: 03:00 ssbox 重训还没跑 / 新模型还在 GitHub 交付
    路上 / 当天还没到 17:51 管线的 model_sync; 不是数据缺失。

用法: ./venv/bin/python verify_model_freshness.py
(每日管线 model_sync 之后调一次, 只记日志。)
"""
import json
import os
import sys
from datetime import date, timedelta

import pandas as pd
import pyarrow.parquet as pq

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("CAISHEN_DATA_DIR") or os.path.join(BASE, "data")
sys.path.insert(0, BASE)
import collect_opening as co  # noqa: E402 - 复用 is_trading_day()


def prev_trading_day(today):
    d = today - timedelta(days=1)
    for _ in range(10):
        if co.is_trading_day(d.strftime("%Y%m%d")):
            return d
        d -= timedelta(days=1)
    return today - timedelta(days=1)


def main():
    today = date.today()
    target = prev_trading_day(today)
    target_s = target.strftime("%Y-%m-%d")
    meta_path = os.path.join(DATA, "live_model", "meta.json")
    live_cutoff, trained_at, managed_by = "?", "?", "?"
    if os.path.exists(meta_path):
        try:
            m = json.load(open(meta_path, encoding="utf-8"))
            live_cutoff = str(m.get("cutoff", "?"))
            trained_at = str(m.get("trained_at", "?"))
            managed_by = str(m.get("managed_by", "?"))
        except Exception as e:
            print(f"[freshness] live meta unreadable ({e})")
    lab = pq.read_table(os.path.join(DATA, "features.parquet"),
                        columns=["date", "next_open", "next_close"]).to_pandas()
    lab["date"] = pd.to_datetime(lab["date"])
    ok = lab["next_open"].notna() & lab["next_close"].notna()
    frozen_cutoff = lab.loc[ok, "date"].max().strftime("%Y-%m-%d")
    lab_days = sorted(set(lab.loc[ok, "date"].dt.strftime("%Y-%m-%d")))
    pending = [d for d in lab_days if d > live_cutoff]
    status = "FRESH" if live_cutoff >= target_s else "STALE"
    print(f"[freshness] {status}: target D-1={target_s}, "
          f"live model cutoff={live_cutoff} (trained_at {trained_at}, "
          f"managed_by {managed_by}), frozen labeled cutoff={frozen_cutoff}")
    if pending:
        print(f"[freshness] labeled days the live model has not absorbed yet: "
              f"{pending}")
    if status == "STALE":
        print("[freshness] STALE is expected before the 03:00 ssbox retrain "
              "delivers a new model via GitHub (model_sync in the 17:51 "
              "pipeline swaps it in); scoring proceeds with the current model")
    return 0


if __name__ == "__main__":
    sys.exit(main())
