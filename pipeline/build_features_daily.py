#!/usr/bin/env python3
"""A股决策大模型 每日自动补齐：单日增量特征构建.

用法:
    ./venv/bin/python build_features_daily.py [YYYYMMDD] [--refresh-prev-day]

- 不带日期: 目标日 = 合并后日线里最新一个有完整日线的交易日.
- 带日期 YYYYMMDD: 只补齐 <= 该日的缺失日期 (该日必须在合并日线里, 否则报错退出).
- 全量重算所有日期的特征 (20/60/120 日窗口需要连续历史), 但只把"新日期"
  (不在 data/features.parquet 里, 且尚未写入 data/features_live.parquet 的日期)
  的行追加进 data/features_live.parquet. 列顺序/列名与 features.parquet 完全一致.
- 最新一天的 next_* 列为 NaN 是正常的 (次日行情还没来), 不许用 0 填充、不许编造.
- 幂等: 按 (code, date) 去重追加; 重跑同一天不重复、不丢行.
- 绝对不写 data/features.parquet / data/features_stage1.parquet / data/feature_build_log.json
  或任何冻结文件. 中间 stage1 结果只写 data/features_stage1_live.parquet (临时, 可删).

实现方式: 复制, 不是 import 复用. 原因 (已核实):
- build_features.py 是平铺脚本, 第 258 行 `import sys; sys.exit(0)` 在 stage1 存盘后直接退出,
  且第 260 行之后的 §5-§10 是死代码 (真正跑的是 build_features2.py); import 它会执行全量
  stage1 然后退出, 无法复用.
- build_features2.py 同样是平铺脚本, import 即执行全量重建并覆盖 features.parquet.
所以下面两段逻辑是原样复制, 每段注明来源文件与行号, 只改 I/O (输入改为冻结+_live 合并,
输出改为追加 features_live.parquet):
- Stage 1 (§1-§4 技术特征/涨停记忆/公开公式): build_features.py 第 35-257 行.
- Stage 2 (§5-§10 筹码/CYW/市场/龙虎榜/大宗/两融/户数/解禁/资金流/六剑/标签):
  build_features2.py 第 28-366 行 (以 build_features2 为准, build_features.py §5-§10 死代码
  与之有差异, 例如 chip 用 volume 列、ctrl_ratio_ema3 的算法不同, 一律不用死代码版本).
- 标签定义保持原样: label = (next_ret > 0.003). 1% 命中门槛由训练/打分脚本从 next_* 重算,
  特征构建不负责标签阈值.

输入:
- 合并 (冻结 + _live, _live 缺失按空处理, live 行优先去重):
  日线 daily_bars(.parquet + _live.parquet);
  龙虎榜席位 lhb_seats(.parquet + _live.parquet);
  上交所融资融券汇总 margin_summary_sse(.parquet + _live.parquet);
  个股资金流 fundflow(.parquet + _live.parquet, 2026-12-03 起合并, sw1 恢复);
  大宗交易 block_trade(.parquet + _live.parquet, 中文列, load_aux_merged);
  股东户数 holders(.parquet + _live.parquet, 中文列, load_aux_merged);
  限售解禁 restricted(.parquet + _live.parquet, 中文列, load_aux_merged).
- 只读冻结文件 (文件必须存在, 不存在报错退出并写明缺哪个; 内容陈旧可接受):
  stock_list.parquet, margin.parquet.
  注意: margin 个股明细无 _live 采集, 新日 margin_chg 等全为 NaN (v2 未用).

输出: data/features_live.parquet (不存在则新建, 列与 features.parquet 一致).
日志: data/build_features_daily.log (追加) + stdout.

已知局限 (单日增量下算不准 / 需注意的特征, 详见回报):
- margin_chg1/5/20、margin_to_amt、margin_up_streak: margin.parquet 冻结, 新日无个股融资
  余额, 全为 NaN. (v2 未用, 只影响旧特征列.)
- sw1_main_inflow、sixswords_cnt6、sixswords_all6、main_net_*、main_pos、main_streak5:
  2026-12-03 起 fundflow 改为冻结 + _live 合并, 新日 main_net 已恢复;
  此前 2026-12-01/12-02 两日仍为 NaN (sw1 为 NaN, cnt6 按 5 计).
  (v2 只用 sixswords_cnt5/all5/new5, 不受影响; 榜单与持仓跟踪用 cnt6, 已恢复.)
- unlock5_*: 2026-12-03 起 restricted 改为冻结 + _live 合并 (每日拉 [当月1日, +90天]
  窗口), 新披露的解禁日程已进库; 此前冻结只到 2026-11-30.
- bt_inst_*: 2026-12-03 起 block_trade 改为冻结 + _live 合并, 每日拉取当日大宗交易;
  此前冻结只到 2026-11-30, 故 2026-12-01/12-02 两日 bt_inst_cnt 全为 0.
- holders_*: 2026-12-03 起 holders 改为冻结 + _live 合并, 每季度末披露后自动补新季度;
  当前最新为 2026-09-30 (Q3), 下一季度 2026-12-31 尚未结束.
- 新股: stock_list.parquet 冻结, 2026-11-30 之后上市的股票不在 in_backtest_scope 内,
  不会进入 features_live; 需刷新 stock_list.parquet.
- 上一日 next_*: 上次写入 live 的最新一日, 其 next_* 在当时是 NaN; 按默认行为不会被
  回填 (本次只写新日期). 如需回填, 加 --refresh-prev-day (用本次重算值替换 live 里
  上一日的行, 按 (code,date) 覆盖, 仍幂等).
内存: 只读必需列; 阶段之间 del + gc.collect(); 全量表约 4,199,893 行 x 162 列,
请在重训 (train_backtest_v3_1pct.py) 跑完后再跑本脚本, 不要并行跑重型计算.
"""
import gc
import json
import os
import sys
import time
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

warnings.filterwarnings("ignore")
T0 = time.time()
BASE = Path(os.environ.get("CAISHEN_HOME", "/home/hatch/workspace/a-share-model"))
DATA = Path(os.environ["CAISHEN_DATA_DIR"]) if os.environ.get("CAISHEN_DATA_DIR") else BASE / "data"
LOG_PATH = DATA / "build_features_daily.log"
STAGE1_LIVE = DATA / "features_stage1_live.parquet"
FROZEN_FEATURES = DATA / "features.parquet"
LIVE_FEATURES = DATA / "features_live.parquet"

BARS_COLS = ["code", "date", "open", "close", "high", "low", "volume", "amount",
             "turnover", "pct_chg", "prev_close", "limit_up_price", "limit_down_price",
             "is_limit_up", "is_limit_down"]
SEATS_COLS = ["code", "trade_date", "side", "OPERATEDEPT_NAME", "BUY", "SELL"]
MS_COLS = ["信用交易日期", "融资余额"]
# 只读冻结 (缺失即报错退出, 不静默跳过)
REQUIRED_FROZEN = ["stock_list.parquet", "daily_bars.parquet", "margin.parquet",
                   "block_trade.parquet", "holders.parquet", "restricted.parquet",
                   "fundflow.parquet", "features.parquet"]

_log_f = open(LOG_PATH, "a", encoding="utf-8")


def log(*a):
    msg = f"[{time.time()-T0:7.1f}s] " + " ".join(str(x) for x in a)
    print(msg, flush=True)
    _log_f.write(msg + "\n")
    _log_f.flush()


def fail(msg, code=2):
    log("ERROR:", msg)
    _log_f.close()
    sys.exit(code)


def load_merged(frozen_name, live_name, cols, date_col="date", date_fmt=None):
    """冻结 + _live 合并. _live 缺失按空处理; live 行优先 (去重 keep=last).

    返回 (merged_df, frozen_max_date_str, live_max_date_str_or_None, live_rows).
    date_col 会被统一转成 datetime64 (冻结与 live 的日期格式可能不同).
    """
    frozen_path = DATA / frozen_name
    part_f = pd.read_parquet(frozen_path, columns=cols)
    if date_fmt:
        part_f[date_col] = pd.to_datetime(part_f[date_col], format=date_fmt)
    else:
        part_f[date_col] = pd.to_datetime(part_f[date_col])
    fmax = part_f[date_col].max()
    live_path = DATA / live_name
    live_rows = 0
    live_max = None
    if live_path.exists():
        import pyarrow.parquet as _pq
        _have = _pq.ParquetFile(live_path).schema.names
        _cols = [c for c in cols if c in _have]
        part_l = pd.read_parquet(live_path, columns=_cols)
        missing = [c for c in cols if c not in part_l.columns]
        if missing:
            # 单日取数器不写涨跌停衍生列 (prev_close/limit 价/涨跌停):
            # 先按 NaN 补齐, 调用方在合并后按 concat_daily.py 同规则补算,
            # 而不是直接报错 (否则任何一次 _live 拉取都会让特征构建失败)。
            log(f"live 文件 {live_name} 缺少列 {missing}, 按 NaN 补齐后补算")
            for c in missing:
                part_l[c] = np.nan
            part_l = part_l[cols]
        if date_fmt:
            part_l[date_col] = pd.to_datetime(part_l[date_col], format=date_fmt)
        else:
            part_l[date_col] = pd.to_datetime(part_l[date_col])
        live_rows = len(part_l)
        live_max = part_l[date_col].max() if live_rows else None
        merged = pd.concat([part_f, part_l], ignore_index=True)
        del part_f, part_l
    else:
        log(f"live 文件缺失, 按空处理: {live_name}")
        merged = part_f
    merged = merged.sort_values(["code", date_col]).reset_index(drop=True) \
        if date_col != "信用交易日期" else merged.sort_values(date_col).reset_index(drop=True)
    return merged, (fmax.strftime("%Y-%m-%d") if pd.notna(fmax) else None), \
        (live_max.strftime("%Y-%m-%d") if live_max is not None and pd.notna(live_max) else None), \
        live_rows


def load_aux_merged(frozen_name, live_name, key_cols):
    """冻结 + _live 合并（中文列名文件用：大宗交易 / 股东户数 / 限售解禁）。
    只去 live 与冻结之间的重叠（live 行优先）；冻结文件内部原样保留，
    不动回测口径——冻结大宗文件里同一 key 可对应多笔真实交易
    （11,239 行 key 相同但整行不同），全表去重会误删，禁止。
    live 缺失按空处理。返回合并后的 df。"""
    part_f = pd.read_parquet(DATA / frozen_name)
    live_path = DATA / live_name
    if live_path.exists():
        part_l = pd.read_parquet(live_path)
        common = [c for c in part_f.columns if c in part_l.columns]
        part_l = part_l[common]
        key_f = set(part_f[key_cols].astype(str).agg("|".join, axis=1))
        key_l = part_l[key_cols].astype(str).agg("|".join, axis=1)
        new_l = part_l[~key_l.isin(key_f)]
        merged = pd.concat([part_f[common], new_l], ignore_index=True)
        log(f"aux merged {frozen_name}+{live_name}: frozen={len(part_f)} "
            f"live={len(part_l)} new={len(new_l)} merged={len(merged)}")
        return merged
    log(f"aux live 缺失, 按空处理: {live_name}")
    return part_f


def downcast(frame):
    """把 float64 列压成 float32, 省内存. (源自 build_features.py / build_features2.py)"""
    for c in frame.columns:
        if frame[c].dtype == "float64":
            frame[c] = frame[c].astype("float32")
    return frame


def main():
    log("=" * 70)
    log("build_features_daily start", "argv:", sys.argv[1:])
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    refresh_prev = "--refresh-prev-day" in sys.argv[1:]
    target_arg = args[0] if args else None
    if args and len(args) > 1:
        fail(f"只接受一个日期参数, 收到: {args}")
    target_str = None
    if target_arg:
        try:
            target_str = pd.to_datetime(target_arg, format="%Y%m%d").strftime("%Y-%m-%d")
        except ValueError:
            fail(f"日期参数格式错误, 应为 YYYYMMDD, 收到: {target_arg}")

    # ---- 输入文件检查: 冻结文件缺失直接报错退出, 写明缺哪个 ----
    for name in REQUIRED_FROZEN:
        if not (DATA / name).exists():
            fail(f"缺少必需的冻结文件: data/{name}")
    log("required frozen files: all present")

    # ---- 已有特征日期 (只读 date 一列, 不载全表) 与输出列顺序 ----
    import pyarrow.parquet as pq
    frozen_cols = pq.ParquetFile(FROZEN_FEATURES).schema.names
    log("frozen features.parquet columns:", len(frozen_cols))
    frozen_dates = set(pd.read_parquet(FROZEN_FEATURES, columns=["date"])["date"]
                       .astype(str).unique().tolist())
    log("frozen features.parquet dates:", len(frozen_dates),
        "min:", min(frozen_dates), "max:", max(frozen_dates))
    live_dates = set()
    if LIVE_FEATURES.exists():
        live_dates = set(pd.read_parquet(LIVE_FEATURES, columns=["date"])["date"]
                         .astype(str).unique().tolist())
        log("existing features_live.parquet dates:", len(live_dates),
            "max:", max(live_dates) if live_dates else None)
    else:
        log("features_live.parquet not exists yet, will create")
    with open(DATA / "model_feature_list_v2.json", encoding="utf-8") as f:
        feats_v2 = json.load(f)
    log("v2 features:", len(feats_v2))
    del pq
    gc.collect()

    # ---- 合并输入 (只读必需列) ----
    bars, bars_fmax, bars_lmax, bars_lrows = load_merged(
        "daily_bars.parquet", "daily_bars_live.parquet", BARS_COLS)
    log("daily_bars merged:", bars.shape, "frozen_max:", bars_fmax,
        "live_max:", bars_lmax, "live_rows:", bars_lrows)
    n_dup = int(bars.duplicated(["code", "date"]).sum())
    if n_dup:
        log(f"daily_bars (code,date) duplicates: {n_dup}, live wins (keep=last)")
        bars = bars.drop_duplicates(["code", "date"], keep="last")
        bars = bars.sort_values(["code", "date"]).reset_index(drop=True)
    all_bar_dates = sorted(bars["date"].dt.strftime("%Y-%m-%d").unique().tolist())
    log("merged daily_bars dates:", len(all_bar_dates),
        "min:", all_bar_dates[0], "max:", all_bar_dates[-1])

    # live 行缺少涨跌停衍生列时按 concat_daily.py 同规则补算 (单日取数器不写这些列)。
    # 2026-12-01 实测: 不补算则 load_merged 直接报错, 特征构建从未在有 _live 行时跑通过。
    _derived = ["prev_close", "limit_up_price", "limit_down_price",
                "is_limit_up", "is_limit_down"]
    if any(c not in bars.columns or bars[c].isna().any() for c in _derived):
        log("deriving missing bars columns (prev_close/limit prices/limit flags) "
            "for live rows, same rules as concat_daily.py")
        bars = bars.sort_values(["code", "date"]).reset_index(drop=True)
        if bars["prev_close"].isna().any():
            bars["prev_close"] = bars["prev_close"].fillna(
                bars.groupby("code")["close"].shift(1))
        _meta = pd.read_parquet(DATA / "stock_list.parquet",
                                columns=["code", "board", "is_st"])
        _m = _meta.set_index("code")
        _board = bars["code"].map(_m["board"]).fillna("")
        _st = bars["code"].map(_m["is_st"]).fillna(False).astype(bool)
        _dates = pd.to_datetime(bars["date"])
        _t = pd.Series(0.10, index=bars.index)
        _t[_board == "科创板"] = 0.20
        _t[_board == "北交所"] = 0.30
        _t[(_board == "创业板")
           & (_dates >= pd.Timestamp("2020-08-24"))] = 0.20
        _t[(_board != "创业板") & (_board != "科创板")
           & (_board != "北交所") & _st] = 0.05
        _pos = bars.groupby("code").cumcount()
        _free = pd.Series(1, index=bars.index)
        _free[_board.isin(["创业板", "科创板", "北交所"])] = 5
        for _col, _f in (("limit_up_price", 1), ("limit_down_price", -1)):
            _mask = bars[_col].isna()
            bars.loc[_mask, _col] = (
                bars.loc[_mask, "prev_close"] * (1 + _f * _t[_mask])).round(2)
        for _col, _lp in (("is_limit_up", "limit_up_price"),
                          ("is_limit_down", "limit_down_price")):
            _mask = bars[_col].isna()
            bars.loc[_mask, _col] = (
                (bars.loc[_mask, "close"] == bars.loc[_mask, _lp])
                & (_pos[_mask] >= _free[_mask]))
        bars["is_limit_up"] = bars["is_limit_up"].fillna(False).astype(bool)
        bars["is_limit_down"] = bars["is_limit_down"].fillna(False).astype(bool)
        del _meta, _m, _board, _st, _dates, _t, _pos, _free
        gc.collect()

    if target_str is None:
        target_str = all_bar_dates[-1]
        log("target date (default = latest bar date):", target_str)
    else:
        log("target date (arg):", target_str)
        if target_str not in all_bar_dates:
            fail(f"目标日 {target_str} 在合并日线里没有行情 (非交易日或采集未入库)")
    # 新日期 = <= 目标日, 且既不在冻结 features 也不在 live 里的日期
    new_dates = [d for d in all_bar_dates
                 if d <= target_str and d not in frozen_dates and d not in live_dates]
    log("new dates to append:", new_dates)
    out_dates = list(new_dates)
    prev_refresh_date = None
    if refresh_prev and new_dates and live_dates:
        earlier = [d for d in live_dates if d < min(new_dates)]
        if earlier:
            prev_refresh_date = max(earlier)
            out_dates = [prev_refresh_date] + new_dates
            log("refresh-prev-day: also refresh", prev_refresh_date)
    if refresh_prev and not new_dates and live_dates:
        # 迟到数据（如两融汇总）到达后重跑：没有新日期可追加时，也重算
        # 最新的 live 日，否则迟到的数据永远进不了特征
        # （2026-12-03 07:34 两融迟到，12-02 的 mkt_margin_chg5 全是 NaN）。
        prev_refresh_date = max(live_dates)
        out_dates = [prev_refresh_date]
        log("refresh-prev-day: no new dates; refresh latest live date",
            prev_refresh_date)
    if not out_dates:
        log("nothing new to append; target already in frozen/live. DONE, wrote 0 rows")
        _log_f.close()
        return 0

    seats, seats_fmax, seats_lmax, seats_lrows = load_merged(
        "lhb_seats.parquet", "lhb_seats_live.parquet", SEATS_COLS, date_col="trade_date")
    log("lhb_seats merged:", seats.shape, "frozen_max:", seats_fmax,
        "live_max:", seats_lmax, "live_rows:", seats_lrows)
    seats = seats.drop_duplicates(["code", "trade_date", "side", "OPERATEDEPT_NAME",
                                   "BUY", "SELL"], keep="last")
    ms, ms_fmax, ms_lmax, ms_lrows = load_merged(
        "margin_summary_sse.parquet", "margin_summary_sse_live.parquet",
        MS_COLS, date_col="信用交易日期", date_fmt="%Y%m%d")
    log("margin_summary_sse merged:", ms.shape, "frozen_max:", ms_fmax,
        "live_max:", ms_lmax, "live_rows:", ms_lrows)
    ms = ms.drop_duplicates(["信用交易日期"], keep="last").sort_values("信用交易日期")
    gc.collect()

    # ================= Stage 1 (复制自 build_features.py 第 35-257 行, 只改输入/输出) =================
    # ---------- 1. 股票清单与日线 (build_features.py:35-75) ----------
    sl = pd.read_parquet(f"{DATA}/stock_list.parquet", columns=["code", "in_backtest_scope", "is_st"])
    scope = set(sl.loc[sl["in_backtest_scope"], "code"])
    log("in-scope stocks:", len(scope))
    del sl
    df = bars[bars["code"].isin(scope)].copy()
    del bars
    gc.collect()
    df = df.sort_values(["code", "date"]).reset_index(drop=True)
    log("daily bars in scope:", df.shape)
    for c in ["open", "close", "high", "low", "volume", "amount", "turnover", "pct_chg",
              "prev_close", "limit_up_price", "limit_down_price"]:
        df[c] = df[c].astype("float64")
    df["date"] = pd.to_datetime(df["date"])
    df["t_idx"] = df.groupby("code").cumcount()
    g = df.groupby("code")

    def roll(s, w, how="mean", minp=1):
        """groupby rolling, 返回与 df 行对齐的 Series. (build_features.py:64-69)"""
        r = s.groupby(df["code"]).rolling(w, min_periods=minp)
        out = getattr(r, how)()
        out.index = out.index.get_level_values(1)
        return out.sort_index()

    def ewm(s, **kw):
        out = s.groupby(df["code"]).ewm(**kw).mean()
        out.index = out.index.get_level_values(1)
        return out.sort_index()

    def sma(s, n):
        """通达信 SMA(X,N,1) = alpha=1/N 的 EMA. (build_features.py:74-75)"""
        return ewm(s, alpha=1.0 / n, adjust=False)

    C, O, H, L = df["close"], df["open"], df["high"], df["low"]
    V, AMT, TO = df["volume"], df["amount"], df["turnover"]
    ret1 = C / df["prev_close"] - 1
    df["ret1"] = ret1
    log("base ready")

    # ---------- 2. 技术特征 (build_features.py:76-125) ----------
    for n in (5, 10, 20, 60):
        df[f"ret{n}"] = C / g["close"].shift(n) - 1
        df[f"ma{n}"] = roll(C, n)
    df["vol20"] = roll(ret1, 20, "std")
    df["vol60"] = roll(ret1, 60, "std")
    df["vol_ratio"] = V / roll(V, 20)
    df["amt_ratio"] = AMT / roll(AMT, 20)
    df["turnover_ma20"] = roll(TO, 20)
    df["turnover_z"] = (TO - df["turnover_ma20"]) / roll(TO, 20, "std")
    df["amount_log"] = np.log1p(AMT)
    for n in (5, 10, 20, 60):
        df[f"close_ma{n}"] = C / df[f"ma{n}"]
    df["ma_bull"] = ((df["ma5"] > df["ma10"]) & (df["ma10"] > df["ma20"])).astype("float32")
    df["ma5_slope"] = df["ma5"] / g["ma5"].shift(5) - 1
    df["ma10_slope"] = df["ma10"] / g["ma10"].shift(5) - 1
    df["ma20_slope"] = df["ma20"] / g["ma20"].shift(5) - 1
    for n in (5, 10, 20):
        ema = ewm(C, span=n, adjust=False)
        df[f"ma_angle{n}"] = np.degrees(np.arctan((ema / g[ema.name].shift(1) - 1) * 100)) if False else np.degrees(np.arctan((ema / ema.groupby(df["code"]).shift(1) - 1) * 100))
    # MACD
    ema12, ema26 = ewm(C, span=12, adjust=False), ewm(C, span=26, adjust=False)
    dif = ema12 - ema26
    dea = ewm(dif, span=9, adjust=False)
    df["macd_dif"] = dif / C
    df["macd_dea"] = dea / C
    df["macd_hist"] = (dif - dea) / C
    df["macd_bull"] = (dif > dea).astype("float32")
    # RSI14 (Wilder)
    d = C - g["close"].shift(1)
    up = d.clip(lower=0); dn = (-d).clip(lower=0)
    rs = ewm(up, alpha=1 / 14, adjust=False) / ewm(dn, alpha=1 / 14, adjust=False).replace(0, np.nan)
    df["rsi14"] = 100 - 100 / (1 + rs)
    # KDJ
    ll9, hh9 = roll(L, 9, "min"), roll(H, 9, "max")
    rsv = (C - ll9) / (hh9 - ll9).replace(0, np.nan) * 100
    k = sma(rsv, 3); dd = sma(k, 3)
    df["kdj_k"] = k; df["kdj_d"] = dd; df["kdj_j"] = 3 * k - 2 * dd
    # Bollinger
    ma20, sd20 = df["ma20"], roll(C, 20, "std")
    df["boll_pctb"] = (C - ma20) / (2 * sd20).replace(0, np.nan)
    df["boll_width"] = (4 * sd20) / ma20
    # 价格位置
    hh60, ll60 = roll(H, 60, "max"), roll(L, 60, "min")
    df["pos60"] = (C - ll60) / (hh60 - ll60).replace(0, np.nan)
    df["dist_high60"] = C / hh60 - 1
    df["dist_low60"] = C / ll60 - 1
    df["amplitude_ma20"] = roll((H - L) / C, 20)
    df = downcast(df)
    log("technical done")
    # §2 中间量只在 §2 内用（dif/dea 留到 §4.8 用完再删），删掉省约 0.6GB
    del ema12, ema26, d, up, dn, rs, ll9, hh9, rsv, k, dd, sd20, hh60, ll60
    gc.collect()

    # ---------- 3. 涨停记忆 / 连板 (build_features.py:127-145) ----------
    lu = df["is_limit_up"].astype("float32")
    df["lu_cnt14"] = roll(lu, 14, "sum")
    df["lu_cnt5"] = roll(lu, 5, "sum")
    # 连续涨停数
    not_up = (~df["is_limit_up"]).groupby(df["code"]).cumsum()
    df["lu_streak"] = df.groupby(["code", not_up]).cumcount().where(df["is_limit_up"], 0).astype("float32")
    df["lu_streak"] = df["lu_streak"].astype("float32")
    last_up_idx = df["t_idx"].where(df["is_limit_up"]).groupby(df["code"]).ffill()
    df["days_since_lu"] = (df["t_idx"] - last_up_idx).astype("float32")
    df["first_board"] = ((df["is_limit_up"]) & (roll(lu, 5, "sum").shift(0) <= 1) & (g["is_limit_up"].shift(1).fillna(False) == False)).astype("float32")
    # 首板: 今日涨停且前5日(含今日)涨停总数==1; 二板/三板按连续数
    df["board1"] = ((df["lu_streak"] == 1)).astype("float32")
    df["board2"] = ((df["lu_streak"] == 2)).astype("float32")
    df["board3p"] = ((df["lu_streak"] >= 3)).astype("float32")
    df["lu_mem14_amp"] = ((df["lu_cnt14"] > 0) & (((H - L) / C) * 100 <= 4)).astype("float32")
    df = downcast(df)
    log("limit-up done")
    del lu, not_up, last_up_idx
    gc.collect()

    # ---------- 4. 公开指标公式 (build_features.py:146-255) ----------
    # 4.1 主力进出 ZLJC
    typ = (C + L + H) / 3
    prev_low = g["low"].shift(1)
    term = ((typ - prev_low) - (H - typ)) * V / 100000 / (H - L).replace(0, np.nan)
    term = term.fillna(0)
    var2 = term.groupby(df["code"]).cumsum()
    jcm, jcl = roll(var2, 12), roll(var2, 26)
    spread = var2 - jcm
    df["zljc_spread_z"] = spread / roll(spread, 60, "std")
    df["zljc_bull"] = ((var2 > jcm) & (jcm > jcl)).astype("float32")
    del typ, prev_low, term, var2, jcm, jcl, spread
    # 4.2 主力进场/出场
    var1 = g.apply(lambda x: x, include_groups=False) if False else ((L + O + C + H) / 4).groupby(df["code"]).shift(1)
    v2 = sma((L - var1).abs(), 13) / sma((L - var1).clip(lower=0), 10).replace(0, np.nan)
    v3 = ewm(v2, span=10, adjust=False)
    var4 = roll(L, 33, "min")
    var5 = ewm((v3).where(L <= var4, 0), span=3, adjust=False)
    df["main_entry"] = var5.where(var5 > var5.groupby(df["code"]).shift(1), 0)
    df["main_entry_flag"] = (df["main_entry"] > 0).astype("float32")
    w12 = sma((var1 - H).abs(), 13) / sma((var1 - H).clip(lower=0), 10).replace(0, np.nan)
    w13 = ewm(w12, span=10, adjust=False)
    var14 = roll(H, 33, "max")
    var15 = ewm(w13.where(H >= var14, 0), span=3, adjust=False)
    df["main_exit"] = var15.where(var15 < var15.groupby(df["code"]).shift(1), 0)
    df["main_exit_flag"] = (df["main_exit"] > 0).astype("float32")
    a1 = g["close"].shift(2)
    a2 = sma((C - a1).clip(lower=0), 7) / sma((C - a1).abs(), 7).replace(0, np.nan) * 100
    df["band_entry"] = (a2 < 19).astype("float32")
    del var1, v2, v3, var4, var5, w12, w13, var14, var15, a1, a2
    # 4.3 精打细算 V4 (=主力痕迹 V4 同构)
    v1 = (C * 2 + H + L) / 4 * 10
    vv2 = ewm(v1, span=13, adjust=False) - ewm(v1, span=34, adjust=False)
    vv3 = ewm(vv2, span=5, adjust=False)
    v4 = 2 * (vv2 - vv3) * 5.5
    df["v4_norm"] = v4 / C
    df["v4_pos"] = (v4 > 0).astype("float32")
    del v1, vv2, vv3, v4
    # 4.4 主力买卖 ZLMM
    lc = g["close"].shift(1)
    rsi2 = sma((C - lc).clip(lower=0), 12) / sma((C - lc).abs(), 12).replace(0, np.nan) * 100
    rsi3 = sma((C - lc).clip(lower=0), 18) / sma((C - lc).abs(), 18).replace(0, np.nan) * 100
    rsi16 = sma((C - lc).clip(lower=0), 16) / sma((C - lc).abs(), 16).replace(0, np.nan) * 100
    mms = (3 * rsi2 - 2 * rsi16).groupby(df["code"]).apply(lambda s: s.rolling(3, min_periods=1).mean()) if False else roll(3 * rsi2 - 2 * rsi16, 3)
    df["zlmm_mms"] = mms
    df["zlmm_mmm"] = ewm(mms, span=8, adjust=False)
    df["zlmm_bull"] = (mms > df["zlmm_mmm"]).astype("float32")
    del rsi2, rsi3, rsi16, mms  # lc 留到 §4.8 用完再删
    # 4.5 资金流向估算 (个股决策版)
    den = ((H - L) * 2 - (O - C).abs()).replace(0, np.nan)
    buy_pct = np.where((O == C) & (ret1 > 0.098), 1.0, (AMT / den * (C - L) / AMT.replace(0, np.nan)))
    buy_pct = pd.Series(np.where(np.isnan(buy_pct), 0.5, buy_pct), index=df.index).clip(0, 1)
    df["buy_pct"] = buy_pct
    net_ratio = 2 * buy_pct - 1
    df["netflow_ratio"] = net_ratio
    for n in (3, 5, 10, 20):
        df[f"netflow{n}"] = roll(net_ratio * AMT, n, "sum") / roll(AMT, n, "sum")
    del den, buy_pct, net_ratio
    # 4.6 DDX近似 (QJ拆分, 无流通股本: 以成交量归一化, 非官方DDX)
    jj = (H + L + C) / 3
    qj0 = V / (H - L).replace(0, 4)
    qj1 = qj0 * (jj - np.minimum(C, O))
    qj2 = qj0 * (np.minimum(O, C) - L)
    qj3 = qj0 * (H - np.maximum(O, C))
    qj4 = qj0 * (np.maximum(C, O) - jj)
    df["ddx_proxy"] = ((qj1 + qj2) - (qj3 + qj4)) / V.replace(0, np.nan) * 100
    df["ddx_proxy_ma5"] = roll(df["ddx_proxy"], 5)
    del jj, qj0, qj1, qj2, qj3, qj4
    # 4.7 BBI
    bbi = (roll(C, 3) + roll(C, 6) + roll(C, 12) + roll(C, 24)) / 4
    df["bbi_dist"] = C / bbi - 1
    df["bbi_bull"] = (C > bbi).astype("float32")
    # 4.8 六脉神剑
    A1 = dif > dea
    rsv1 = (C - roll(L, 8, "min")) / (roll(H, 8, "max") - roll(L, 8, "min")).replace(0, np.nan) * 100
    kk = sma(rsv1, 3); ddk = sma(kk, 3); A2 = kk > ddk
    rsi1 = sma((C - lc).clip(lower=0), 5) / sma((C - lc).abs(), 5).replace(0, np.nan) * 100
    rsi2b = sma((C - lc).clip(lower=0), 13) / sma((C - lc).abs(), 13).replace(0, np.nan) * 100
    A3 = rsi1 > rsi2b
    rsvw = -(roll(H, 13, "max") - C) / (roll(H, 13, "max") - roll(L, 13, "min")).replace(0, np.nan) * 100
    lwr1 = sma(rsvw, 3); lwr2 = sma(lwr1, 3); A4 = lwr1 > lwr2
    A5 = C > bbi
    mtm = C - g["close"].shift(1)
    mms2 = 100 * ewm(ewm(mtm, span=5, adjust=False), span=3, adjust=False) / ewm(ewm(mtm.abs(), span=5, adjust=False), span=3, adjust=False).replace(0, np.nan)
    mmm2 = 100 * ewm(ewm(mtm, span=13, adjust=False), span=8, adjust=False) / ewm(ewm(mtm.abs(), span=13, adjust=False), span=8, adjust=False).replace(0, np.nan)
    A6 = mms2 > mmm2
    sixm = pd.DataFrame({"a1": A1, "a2": A2, "a3": A3, "a4": A4, "a5": A5, "a6": A6})
    df["sixvein_cnt"] = sixm.sum(axis=1).astype("float32")
    df["sixvein_all"] = (sixm.all(axis=1)).astype("float32")
    df["sixvein_new"] = ((df["sixvein_all"] == 1) & (df.groupby("code")["sixvein_all"].shift(1).fillna(0) == 0)).astype("float32")
    # §4.8 是 dif/dea、lc、bbi 最后一次使用，用完一起删
    del A1, A2, A3, A4, A5, A6, rsv1, kk, ddk, rsi1, rsi2b, rsvw, lwr1, lwr2, mtm, mms2, mmm2
    del lc, bbi, dif, dea
    # 4.9 追涨点 (收盘版, 只用量比不用虚拟量比)
    df["chase_point"] = ((TO > 5) & (df["vol_ratio"] > 1.5) & (ret1 > 0.03)).astype("float32")  # 获利盘条件在筹码步后补
    # 4.10 决策买卖控盘度
    var1b = ewm(ewm(C, span=9, adjust=False), span=9, adjust=False)
    df["kongpan"] = (var1b - var1b.groupby(df["code"]).shift(1)) / var1b.groupby(df["code"]).shift(1).replace(0, np.nan) * 1000
    del var1b
    # 4.11 多空阵线: 主流资金 + 分水岭
    var1c = (H + L + O + C) / 4
    df["mainstream_fund"] = ewm(100 * (C - roll(L, 34, "min")) / (roll(H, 34, "max") - roll(L, 34, "min")).replace(0, np.nan), span=3, adjust=False)
    fenshui = roll(3 * var1c - 2 * sma(var1c, 2), 12)
    df["above_fenshui"] = (var1c > fenshui).astype("float32")
    del var1c, fenshui
    # 4.12 主力痕迹识别
    zb36 = (C - roll(L, 9, "min")) / (roll(H, 9, "max") - roll(L, 9, "min")).replace(0, np.nan) * 100
    zb37 = sma(zb36, 3); zb38 = sma(zb37, 3); zb39 = 3 * zb37 - 2 * zb38
    df["zb39"] = zb39
    hh10_lag2 = roll(H, 10, "max").groupby(df["code"]).shift(2)
    df["trace_break"] = ((C > hh10_lag2) & (df["vol_ratio"] > 1.95)).astype("float32")
    del zb36, zb37, zb38, zb39, hh10_lag2
    # 4.13 价托 / 死叉 (日内择时规则的日线可算部分)
    ma5, ma10, ma20 = df["ma5"], df["ma10"], df["ma20"]
    df["golden_cross"] = ((ma5 > ma10) & (ma5.groupby(df["code"]).shift(1) <= ma10.groupby(df["code"]).shift(1))).astype("float32")
    df["price_bracket_buy"] = ((df["golden_cross"] == 1) & (ma10 > ma20)).astype("float32")
    df["death_cross"] = ((ma5 < ma10) & (ma5.groupby(df["code"]).shift(1) >= ma10.groupby(df["code"]).shift(1))).astype("float32")
    df["avg_benchmark"] = (O + g["close"].shift(1)) / 2
    df["open_vs_bench"] = O / df["avg_benchmark"] - 1
    df = downcast(df)
    df = df.drop(columns=["ma5", "ma10", "ma20", "ma60", "turnover_ma20"])
    log("public formulas done")
    # §4 中间量已在各小节末逐段删掉（防 420 万行 float64 累积顶破 6GB，见各小节末 del），此处只收尾 gc
    gc.collect()
    # stage1 临时存盘 (只写 features_stage1_live.parquet, 绝不覆盖冻结 stage1;
    # 原 build_features.py:256-258 是写冻结 stage1 后 sys.exit(0), 此处不执行那两行)
    df.to_parquet(STAGE1_LIVE, index=False)
    log("stage1 checkpoint saved (live temp)", df.shape)
    del sixm
    gc.collect()

    # ================= Stage 2 (复制自 build_features2.py, 以它为准) =================
    # ---- 键表 (build_features2.py:28-45; df 已在内存, 不再从冻结 stage1 读) ----
    # stage1 来自已排序的日线，正常已按 (code,date) 排好；先判一次，排好了就跳过
    # sort_values 的整表复制（省约 1.6GB 峰值内存；2026-12-03 连续三次 OOM）。
    _sidx = pd.MultiIndex.from_frame(df[["code", "date"]])
    if _sidx.is_monotonic_increasing:
        df = df.reset_index(drop=True)
        log("stage1 already sorted by (code,date); skip sort_values")
    else:
        df = df.sort_values(["code", "date"]).reset_index(drop=True)
        log("stage1 not sorted; sort_values applied")
    del _sidx
    gc.collect()
    df["date"] = pd.to_datetime(df["date"])
    log("stage1 loaded (in-memory):", df.shape)
    tdays = np.array(sorted(df["date"].unique()))
    codes_sorted = df["code"].unique().tolist()
    code_to_id = {c: i for i, c in enumerate(codes_sorted)}
    code_id = df["code"].map(code_to_id).to_numpy(dtype=np.int64)
    date_pos = np.searchsorted(tdays, df["date"].to_numpy()).astype(np.int64)
    df_keys = code_id * 10000 + date_pos
    C, O, H, L = df["close"], df["open"], df["high"], df["low"]
    V, AMT, TO = df["volume"], df["amount"], df["turnover"]
    ret1 = df["ret1"]
    g = df.groupby("code")

    def map_aux(aux_code, aux_date, aux_val, default=np.nan):
        """把辅助表的值按 (code,date) 映射到 df 各行; 无匹配填 default. (build_features2.py:52-66)"""
        ak = np.array([code_to_id.get(c, -1) for c in aux_code], dtype=np.int64)
        ap = np.searchsorted(tdays, pd.to_datetime(aux_date).to_numpy()).astype(np.int64)
        keys = ak * 10000 + ap
        ok = ak >= 0
        keys, vals = keys[ok], np.asarray(aux_val, dtype=np.float32)[ok]
        order = np.argsort(keys, kind="stable")
        sk, sv = keys[order], vals[order]
        pos = np.searchsorted(sk, df_keys)
        pos_c = np.clip(pos, 0, len(sk) - 1)
        hit = (pos < len(sk)) & (sk[pos_c] == df_keys)
        out = np.full(len(df_keys), default, dtype=np.float32)
        out[hit] = sv[pos_c[hit]]
        return out

    # ---------- 5. 筹码近似 + CYW (build_features2.py:63-155) ----------
    # 注意: 以 build_features2 为准, 不用 build_features.py 第 260 行后死代码的 §5
    # (死代码版用 volume 列且 ctrl_ratio_ema3 算法不同).
    WIN = 120

    def chip_cyw_for_codes(codes):
        out = {}
        sub = df[df["code"].isin(codes)][["code", "close", "high", "low", "turnover"]]
        for code, s in sub.groupby("code", sort=False):
            c = s["close"].to_numpy(dtype=np.float64)
            h = s["high"].to_numpy(dtype=np.float64)
            lo = s["low"].to_numpy(dtype=np.float64)
            to = s["turnover"].to_numpy(dtype=np.float64) / 100.0
            n = len(c)
            winner = np.full(n, np.nan); winner90 = np.full(n, np.nan); winner110 = np.full(n, np.nan)
            winner60 = np.full(n, np.nan)
            cost90w = np.full(n, np.nan); cost70w = np.full(n, np.nan)
            cost10 = np.full(n, np.nan); cost50 = np.full(n, np.nan)
            cyw = np.full(n, np.nan)
            if n >= 60:
                cw = sliding_window_view(c, 60); tw = sliding_window_view(to, 60)
                wsum = tw.sum(axis=1)
                winner60[59:] = (tw * (cw <= c[59:, None])).sum(axis=1) / np.where(wsum == 0, np.nan, wsum)
            if n >= WIN:
                cw = sliding_window_view(c, WIN); tw = sliding_window_view(to, WIN)
                wsum = tw.sum(axis=1)
                cur = c[WIN - 1:]
                winner[WIN - 1:] = (tw * (cw <= cur[:, None])).sum(axis=1) / np.where(wsum == 0, np.nan, wsum)
                winner90[WIN - 1:] = (tw * (cw <= 0.9 * cur[:, None])).sum(axis=1) / np.where(wsum == 0, np.nan, wsum)
                winner110[WIN - 1:] = (tw * (cw <= 1.1 * cur[:, None])).sum(axis=1) / np.where(wsum == 0, np.nan, wsum)
                p5 = np.percentile(cw, 5, axis=1); p95 = np.percentile(cw, 95, axis=1)
                cost90w[WIN - 1:] = (p95 - p5) / cur * 100
                p15 = np.percentile(cw, 15, axis=1); p85 = np.percentile(cw, 85, axis=1)
                cost70w[WIN - 1:] = (p85 - p15) / ((p85 + p15) / 2) * 100
                cost10[WIN - 1:] = np.percentile(cw, 10, axis=1)
                cost50[WIN - 1:] = np.percentile(cw, 50, axis=1)
                hsl = to
                a = 20 / 21 * (1 - hsl)
                cb = np.where(h > lo, hsl * (c - lo) / np.where(h - lo == 0, np.nan, h - lo), hsl)
                cd = np.where(h > lo, hsl * (h - c) / np.where(h - lo == 0, np.nan, h - lo), 0.0)
                cb = np.nan_to_num(cb, nan=0.0); cd = np.nan_to_num(cd, nan=0.0)
                loga = np.log(np.clip(a, 1e-12, 1.0))
                logP = np.cumsum(loga)
                logPw = sliding_window_view(logP, WIN)
                cbw = sliding_window_view(cb, WIN)
                cdw = sliding_window_view(cd, WIN)
                wgt = np.exp(logP[WIN - 1:][:, None] - logPw)
                b = (cbw * wgt).sum(axis=1)
                darr = (cdw * wgt).sum(axis=1)

                def ema_np(x, alpha):
                    y = np.empty_like(x); acc = 0.0
                    for i, v in enumerate(x):
                        acc = alpha * v + (1 - alpha) * acc if i else v
                        y[i] = acc
                    return y

                b_full = np.concatenate([np.zeros(WIN - 1), b])
                d_full = np.concatenate([np.zeros(WIN - 1), darr])
                e = ema_np(np.concatenate([[0.0], b_full[:-1]]), 1 / 58)
                f = ema_np(np.concatenate([[0.0], d_full[:-1]]), 1 / 58)
                gval = np.where(f > e, 1.0, np.where(e == 0, 1.0, f / np.where(e == 0, 1, e)))
                cyw = (b_full * gval - d_full) * 100
                cyw[:WIN - 1] = np.nan
            out[code] = pd.DataFrame({"winner": winner, "winner90": winner90, "winner110": winner110,
                                      "winner60": winner60, "cost90w": cost90w, "cost70w": cost70w,
                                      "cost10": cost10, "cost50": cost50, "cyw": cyw}, index=s.index)
        return out

    all_codes = df["code"].unique().tolist()
    res = {}
    t_chip = time.time()
    for i in range(0, len(all_codes), 500):
        chunk = all_codes[i:i + 500]
        res.update(chip_cyw_for_codes(chunk))
        log(f"chip/cyw {min(i+500, len(all_codes))}/{len(all_codes)} ({time.time()-t_chip:.0f}s)")
    chip = pd.concat(res.values()).sort_index()
    del res; gc.collect()
    for col in chip.columns:
        df[col] = chip[col].to_numpy(dtype=np.float32)
    del chip; gc.collect()
    df["winner_mom5"] = df["winner"] - df.groupby("code")["winner"].shift(5)
    df["profit_ratio"] = df["winner"] * 100
    df["locked_ratio"] = (1 - df["winner"]) * 100
    df["single_peak"] = (df["cost70w"] < 10).astype("float32")
    df["dealer_cost"] = (5 * df["cost10"] + df["cost50"]) / 6
    df["above_dealer_cost"] = (C > df["dealer_cost"]).astype("float32")
    main_chip = df["winner"] * 70
    retail_chip = (df["winner110"] - df["winner90"]) * 80
    df["ctrl_ratio"] = main_chip / (main_chip + retail_chip).replace(0, np.nan) * 100
    df["ctrl_ratio_ema3"] = df.groupby("code")["ctrl_ratio"].transform(
        lambda s: s.fillna(50).ewm(span=3, adjust=False).mean())
    df["chase_point"] = ((df["chase_point"] == 1) & (df["profit_ratio"] > 70)).astype("float32")
    df = downcast(df)
    df.drop(columns=["winner90", "winner110", "cost10", "cost50", "dealer_cost"], inplace=True)
    gc.collect()
    log("chip/cyw done")

    # ---------- 6. 市场截面特征 (build_features2.py:156-173) ----------
    mkt = df.groupby("date").agg(mkt_ret=("ret1", "mean"),
                                 mkt_up_frac=("ret1", lambda s: (s > 0).mean()),
                                 mkt_lu=("is_limit_up", "sum"), mkt_ld=("is_limit_down", "sum"),
                                 mkt_turn=("turnover", "mean")).reset_index().sort_values("date")
    mkt["mkt_ret5"] = (1 + mkt["mkt_ret"]).rolling(5, min_periods=1).apply(lambda x: np.prod(x) - 1, raw=True)
    mkt["mkt_ret20"] = (1 + mkt["mkt_ret"]).rolling(20, min_periods=1).apply(lambda x: np.prod(x) - 1, raw=True)
    mkt_pos = {d: i for i, d in enumerate(mkt["date"])}
    mp = df["date"].map(mkt_pos).to_numpy()
    for c in ["mkt_ret", "mkt_up_frac", "mkt_lu", "mkt_ld", "mkt_turn", "mkt_ret5", "mkt_ret20"]:
        df[c] = mkt[c].to_numpy()[mp]
    df["rel_str5"] = df["ret5"] - df["mkt_ret5"]
    df["rel_str20"] = df["ret20"] - df["mkt_ret20"]
    df["mkt_strong"] = (df["mkt_up_frac"] > 0.55).astype("float32")
    df["mkt_weak"] = (df["mkt_up_frac"] < 0.40).astype("float32")
    df = downcast(df); del mkt, mp, mkt_pos; gc.collect()
    log("market done")

    # ---------- 7.1 龙虎榜席位 (build_features2.py:174-197; 输入改为合并后的 seats) ----------
    seats = seats[seats["code"].isin(code_to_id)]
    inst = seats[seats["OPERATEDEPT_NAME"] == "机构专用"]
    agg = inst.groupby(["code", "trade_date", "side"]).agg(amt=("BUY", "sum"), amt_s=("SELL", "sum")).reset_index()
    piv = agg.pivot_table(index=["code", "trade_date"], columns="side", values=["amt", "amt_s"], aggfunc="sum").fillna(0)
    piv.columns = ["_".join(c) for c in piv.columns]
    piv = piv.reset_index()
    inst_buy = piv.get("amt_buy", pd.Series(0, index=piv.index)).fillna(0) + piv.get("amt_s_buy", pd.Series(0, index=piv.index)).fillna(0)
    inst_sell = piv.get("amt_sell", pd.Series(0, index=piv.index)).fillna(0) + piv.get("amt_s_sell", pd.Series(0, index=piv.index)).fillna(0)
    df["inst_buy"] = map_aux(piv["code"], piv["trade_date"], inst_buy.to_numpy(), default=0.0)
    df["inst_sell"] = map_aux(piv["code"], piv["trade_date"], inst_sell.to_numpy(), default=0.0)
    df["inst_net"] = df["inst_buy"] - df["inst_sell"]
    onb = seats[["code", "trade_date"]].drop_duplicates()
    df["on_lhb"] = map_aux(onb["code"], onb["trade_date"], np.ones(len(onb)), default=0.0)
    del seats, inst, agg, piv, onb; gc.collect()
    df["inst_net_ratio"] = df["inst_net"] / AMT.replace(0, np.nan)
    df["inst_buy_flag"] = (df["inst_net"] > 0).astype("float32")
    df["inst_net_5d"] = roll(df["inst_net"], 5, "sum")
    df["inst_buy_streak5"] = roll(df["inst_buy_flag"], 5, "sum")
    df = downcast(df)
    log("lhb done")

    # ---------- 7.2 大宗交易 (build_features2.py:198-215; 冻结 + _live 合并) ----------
    bt = load_aux_merged("block_trade.parquet", "block_trade_live.parquet",
                         ["证券代码", "交易日期", "买方营业部", "卖方营业部", "成交额", "成交价"])
    bt = bt[bt["证券代码"].isin(code_to_id)]
    bt["d"] = pd.to_datetime(bt["交易日期"])
    bt["is_inst_buy"] = bt["买方营业部"] == "机构专用"
    g2 = bt[bt["is_inst_buy"]].groupby(["证券代码", "d"]).agg(
        bt_inst_amt=("成交额", "sum"), bt_inst_prem=("折溢率", "mean"),
        bt_inst_cnt=("成交额", "size"), bt_inst_prem_max=("折溢率", "max")).reset_index()
    df["bt_inst_amt"] = map_aux(g2["证券代码"], g2["d"], g2["bt_inst_amt"].to_numpy(), default=0.0)
    df["bt_inst_prem"] = map_aux(g2["证券代码"], g2["d"], g2["bt_inst_prem"].to_numpy(), default=0.0)
    df["bt_inst_cnt"] = map_aux(g2["证券代码"], g2["d"], g2["bt_inst_cnt"].to_numpy(), default=0.0)
    df["bt_inst_prem_max"] = map_aux(g2["证券代码"], g2["d"], g2["bt_inst_prem_max"].to_numpy(), default=0.0)
    del bt, g2; gc.collect()
    df["bt_inst_prem_flag"] = ((df["bt_inst_cnt"] > 0) & (df["bt_inst_prem_max"] > 0)).astype("float32")
    df["bt_inst_cnt5"] = roll(df["bt_inst_cnt"], 5, "sum")
    df = downcast(df)
    log("block trade done")

    # ---------- 7.3 融资融券 (build_features2.py:216-237) ----------
    # 个股 margin 读冻结文件; 市场汇总 ms 用合并后的变量 (其 "信用交易日期" 在 load_merged
    # 里已转成 datetime, 故此处不带 format="%Y%m%d", 其余原样).
    mg = pd.read_parquet(f"{DATA}/margin.parquet", columns=["code", "trade_date", "margin_balance"])
    mg = mg[mg["code"].isin(code_to_id)].drop_duplicates(["code", "trade_date"])
    df["margin_bal"] = map_aux(mg["code"], mg["trade_date"], mg["margin_balance"].to_numpy(), default=np.nan)
    del mg; gc.collect()
    df["margin_chg1"] = df.groupby("code")["margin_bal"].pct_change(1)
    df["margin_chg5"] = df.groupby("code")["margin_bal"].pct_change(5)
    df["margin_chg20"] = df.groupby("code")["margin_bal"].pct_change(20)
    df["margin_to_amt"] = df["margin_bal"] / AMT.replace(0, np.nan)
    not_up_m = (df["margin_chg1"].fillna(0) <= 0).groupby(df["code"]).cumsum()
    df["margin_up_streak"] = df.groupby(["code", not_up_m]).cumcount().where(df["margin_chg1"] > 0, 0).astype("float32")
    ms["date"] = pd.to_datetime(ms["信用交易日期"])
    ms = ms.sort_values("date")
    ms["mkt_margin_chg5"] = ms["融资余额"].pct_change(5)
    ms_pos = {d: i for i, d in enumerate(ms["date"])}
    df["mkt_margin_chg5"] = ms["mkt_margin_chg5"].to_numpy()[df["date"].map(ms_pos).fillna(-1).to_numpy().astype(int).clip(0)]
    df.loc[df["date"].map(ms_pos).isna(), "mkt_margin_chg5"] = np.nan
    del ms; gc.collect()
    df = downcast(df)
    log("margin done")

    # ---------- 7.4 股东户数 (build_features2.py:238-264; 冻结 + _live 合并, 季末+45天可用) ----------
    hd = load_aux_merged("holders.parquet", "holders_live.parquet",
                         ["证券代码", "变动日期"])
    hd = hd[hd["证券代码"].isin(code_to_id)]
    hd["qdate"] = pd.to_datetime(hd["变动日期"])
    hd = hd.sort_values(["证券代码", "qdate"])
    hd["usable_from"] = hd["qdate"] + pd.Timedelta(days=45)
    hd = hd.rename(columns={"证券代码": "code", "本期股东人数": "holders", "股东人数增幅": "holders_chg",
                            "本期人均持股数量": "avg_holding"})
    holders = np.full(len(df), np.nan); holders_chg = np.full(len(df), np.nan); avg_hold = np.full(len(df), np.nan)
    df_dates_np = df["date"].to_numpy()
    for code, h in hd.groupby("code"):
        rows = np.where(code_id == code_to_id[code])[0]
        if len(rows) == 0:
            continue
        uf = h["usable_from"].to_numpy()
        idx = np.searchsorted(uf, df_dates_np[rows], side="right") - 1
        ok = idx >= 0
        r = rows[ok]; ii = idx[ok]
        holders[r] = h["holders"].to_numpy()[ii]
        holders_chg[r] = h["holders_chg"].to_numpy()[ii]
        avg_hold[r] = h["avg_holding"].to_numpy()[ii]
    df["holders"] = holders; df["holders_chg"] = holders_chg; df["avg_holding"] = avg_hold
    del hd, df_dates_np; gc.collect()
    df["holders_down"] = (df["holders_chg"] < 0).astype("float32")
    df = downcast(df)
    log("holders done")

    # ---------- 7.5 解禁 (build_features2.py:265-293; 冻结 + _live 合并) ----------
    rs = load_aux_merged("restricted.parquet", "restricted_live.parquet",
                         ["股票代码", "解禁时间", "限售股类型"])
    rs = rs[rs["股票代码"].isin(code_to_id)]
    rs["d"] = pd.to_datetime(rs["解禁时间"])
    rs = rs.rename(columns={"股票代码": "code", "实际解禁市值": "unlock_value", "占解禁前流通市值比例": "unlock_pct"})
    date_to_pos = {d: i for i, d in enumerate(tdays)}
    rs["pos"] = rs["d"].map(lambda x: date_to_pos.get(np.datetime64(x), None))
    rs = rs.dropna(subset=["pos"])
    rs["pos"] = rs["pos"].astype(int)
    unlock_val = np.zeros(len(df), dtype=np.float32); unlock_cnt = np.zeros(len(df), dtype=np.float32); unlock_pct = np.zeros(len(df), dtype=np.float32); unlock_td = np.zeros(len(df), dtype=np.float32)
    code_arr = df["code"].to_numpy()
    for code, ev in rs.groupby("code"):
        idxs = np.where(code_arr == code)[0]
        rp = date_pos[idxs]
        for _, e in ev.iterrows():
            p = int(e["pos"])
            hit = (rp >= p - 5) & (rp <= p)
            unlock_val[idxs[hit]] += float(e["unlock_value"] or 0)
            unlock_cnt[idxs[hit]] += 1
            unlock_pct[idxs[hit]] += float(e["unlock_pct"] or 0)
            unlock_td[idxs[rp == p]] += 1
    df["unlock5_value"] = unlock_val; df["unlock5_cnt"] = unlock_cnt
    df["unlock5_pct"] = unlock_pct; df["unlock_today"] = unlock_td
    df["unlock5_flag"] = (df["unlock5_cnt"] > 0).astype("float32")
    df["unlock5_value_ratio"] = df["unlock5_value"] / AMT.replace(0, np.nan)
    del rs; gc.collect()
    df = downcast(df)
    log("restricted done")

    # ---------- 7.6 个股资金流 (build_features2.py:294-309; 冻结 + _live 合并) ----------
    ff, _ff_fmax, _ff_lmax, _ff_lrows = load_merged(
        "fundflow.parquet", "fundflow_live.parquet",
        ["code", "date", "main_net", "huge_net", "big_net", "mid_net", "small_net"])
    ff = ff.drop_duplicates(subset=["code", "date"], keep="last")
    log("fundflow merged:", ff.shape, "frozen_max:", _ff_fmax,
        "live_max:", _ff_lmax, "live_rows:", _ff_lrows)
    ff = ff[ff["code"].isin(code_to_id)]
    ff["date"] = pd.to_datetime(ff["date"])
    for c in ["main_net", "huge_net", "big_net", "mid_net", "small_net"]:
        df[c] = map_aux(ff["code"], ff["date"], ff[c].to_numpy(), default=np.nan)
    del ff; gc.collect()
    for c in ["main_net", "huge_net", "big_net"]:
        df[c + "_ratio"] = df[c] / AMT.replace(0, np.nan)
    df["main_net_3d"] = roll(df["main_net"], 3, "sum") / roll(AMT, 3, "sum")
    df["main_net_5d"] = roll(df["main_net"], 5, "sum") / roll(AMT, 5, "sum")
    df["main_pos"] = (df["main_net"] > 0).astype("float32")
    df["main_streak5"] = roll(df["main_pos"].fillna(0), 5, "sum")
    df = downcast(df)
    log("fundflow done")

    # ---------- 8. 六剑齐红 (build_features2.py:310-328) ----------
    df["sw1_main_inflow"] = (df["main_net"] > 0).astype("float32")
    df.loc[df["main_net"].isna(), "sw1_main_inflow"] = np.nan
    df["sw2_inst_buy"] = (df["inst_net"] > 0).astype("float32")
    df["conc_pctile"] = df.groupby("date")["cost90w"].rank(pct=True)
    df["sw3_ctrl"] = ((df["conc_pctile"] < 0.5) & (df["holders_chg"] < 0)).astype("float32")
    df["sw4_volprice"] = ((ret1 > 0) & (df["vol_ratio"] > 1.2)).astype("float32")
    df["sw5_ma_bull"] = df["ma_bull"]
    df["sw6_mom_macd"] = ((df["macd_dif"] > df["macd_dea"]) & (df["ret10"] > 0)).astype("float32")
    sw = df[["sw2_inst_buy", "sw3_ctrl", "sw4_volprice", "sw5_ma_bull", "sw6_mom_macd"]]
    df["sixswords_cnt5"] = sw.sum(axis=1).astype("float32")
    df["sixswords_all5"] = (sw.sum(axis=1) == 5).astype("float32")
    df["sixswords_cnt6"] = df["sixswords_cnt5"] + df["sw1_main_inflow"].fillna(0)
    df["sixswords_all6"] = ((df["sixswords_cnt5"] == 5) & (df["sw1_main_inflow"] == 1)).astype("float32")
    df.loc[df["main_net"].isna(), "sixswords_all6"] = np.nan
    df["sixswords_new5"] = ((df["sixswords_all5"] == 1) & (df.groupby("code")["sixswords_all5"].shift(1).fillna(0) == 0)).astype("float32")
    df = downcast(df)
    del sw
    gc.collect()
    log("six swords done")

    # ---------- 9. 标签与交易字段 (build_features2.py:329-344) ----------
    # 标签定义保持原样 label = (next_ret > 0.003); 1% 门槛由训练/打分脚本从 next_* 重算.
    # 最新一天的 next_* 为 NaN 是正常的, 不填充、不编造.
    gg = df.groupby("code")
    df["next_open"] = gg["open"].shift(-1)
    df["next_close"] = gg["close"].shift(-1)
    df["next2_close"] = gg["close"].shift(-2)
    df["next_limit_up"] = gg["limit_up_price"].shift(-1)
    df["next_limit_down"] = gg["limit_down_price"].shift(-1)
    df["next_is_lu"] = gg["is_limit_up"].shift(-1)
    df["next_is_ld"] = gg["is_limit_down"].shift(-1)
    df["next_date"] = gg["date"].shift(-1)
    df["next_ret"] = df["next_close"] / df["close"] - 1
    df["next_open_ret"] = df["next_open"] / df["close"] - 1
    df["label"] = (df["next_ret"] > 0.003).astype("float32")
    df.loc[df["next_ret"].isna(), "label"] = np.nan
    df = downcast(df)
    log("labels done")

    # ---------- 10. 清理与输出 (build_features2.py:345-366 的 drop 清单; 不写冻结文件) ----------
    drop = ["high", "low", "volume", "amount", "turnover", "pct_chg", "prev_close",
            "limit_up_price", "limit_down_price", "is_limit_up", "is_limit_down",
            "avg_benchmark", "holders", "avg_holding", "unlock5_value", "margin_bal",
            "bt_inst_amt", "main_net", "huge_net", "big_net", "mid_net", "small_net",
            "inst_buy", "inst_sell"]
    df.drop(columns=[c for c in drop if c in df.columns], inplace=True)
    df["date"] = df["date"].dt.strftime("%Y-%m-%d")
    df["next_date"] = pd.to_datetime(df["next_date"]).dt.strftime("%Y-%m-%d")
    # 列顺序/列名与冻结 features.parquet 完全一致; 多余列丢掉, 缺失列补 NaN 并报错提醒
    missing_cols = [c for c in frozen_cols if c not in df.columns]
    extra_cols = [c for c in df.columns if c not in frozen_cols]
    if extra_cols:
        log("WARNING: computed extra columns not in frozen features.parquet, dropping:", extra_cols)
        df = df.drop(columns=extra_cols)
    if missing_cols:
        log("WARNING: missing columns vs frozen features.parquet, filling NaN:", missing_cols)
        for c in missing_cols:
            df[c] = np.nan
    df = df[frozen_cols]
    missing_v2 = [c for c in feats_v2 if c not in df.columns]
    if missing_v2:
        fail(f"v2 特征缺失: {missing_v2}")
    log("full recompute done:", df.shape, "columns:", len(df.columns))

    # ---- 只取新日期行, 幂等追加进 features_live.parquet ----
    new_df = df[df["date"].isin(out_dates)].copy()
    del df
    gc.collect()
    new_df = new_df.drop_duplicates(["code", "date"], keep="last")
    new_df = new_df.sort_values(["code", "date"]).reset_index(drop=True)
    if prev_refresh_date is not None:
        log("refresh-prev-day rows in this write:",
            int((new_df["date"] == prev_refresh_date).sum()))
    per_date = new_df.groupby("date").size().to_dict()
    log("rows to write per date:", per_date)
    if len(new_df) == 0:
        fail("新日期行数为 0 (目标日可能无在 scope 内的股票行), 拒绝空写")
    if LIVE_FEATURES.exists():
        old = pd.read_parquet(LIVE_FEATURES)
        if list(old.columns) != frozen_cols:
            fail(f"现有 features_live.parquet 列与 features.parquet 不一致, "
                 f"请人工检查 (old {len(old.columns)} cols vs frozen {len(frozen_cols)})")
        old_keys = old.set_index(["code", "date"]).index
        new_keys = new_df.set_index(["code", "date"]).index
        n_overlap = int(old_keys.isin(new_keys).sum())
        if n_overlap:
            log(f"dedup: dropping {n_overlap} existing live rows with same (code,date), "
                f"replaced by fresh values")
            old = old[~old_keys.isin(new_keys)]
        out = pd.concat([old, new_df], ignore_index=True)
        del old
    else:
        out = new_df
    del new_df
    out = out.sort_values(["code", "date"]).reset_index(drop=True)
    if int(out.duplicated(["code", "date"]).sum()) != 0:
        fail("追加后 (code,date) 仍有重复, 拒绝写入 (幂等性被破坏)")
    out.to_parquet(LIVE_FEATURES, index=False)
    log("appended to features_live.parquet:", out.shape,
        "new dates:", new_dates,
        "rows written this run:", int(sum(per_date.values())),
        "total live rows now:", len(out))
    log("DONE total", time.time() - T0)
    _log_f.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
