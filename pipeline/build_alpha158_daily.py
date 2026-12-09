#!/usr/bin/env python3
"""A股决策大模型 · 每日 Alpha158 因子增量计算 (build_alpha158_daily.py).

给 live 模型每天算新一日的 336 列 Alpha158 因子/Rank, 不全量重算 4.35GB。
只用当日及以前数据 (全部算子均为 trailing rolling / 向后 shift, 无未来信息),
因子定义与 build_alpha158_v5.py 完全一致 (复用其矩阵工具函数)。

做法:
- 取目标日 D 之前约 80 个交易日的日线 (daily_bars.parquet 冻结 + daily_bars_live.parquet),
  建 (codes x dates) 矩阵, 用与 build_alpha158_v5.py 相同的算子算 168 个原始因子,
  只取最后一列 (目标日 D) 的值。
- 截面 Rank: 对 168 个原始因子逐个, 在目标日全主板截面内算百分位 Rank (0~1, 平均并列),
  列名 <因子>_csr, 与 build_final 的 groupby("date").rank(pct=True) 一致。
- 落盘: 追加进 data/alpha158_live.parquet (code, date, 336 列), 按 (code,date) 去重,
  幂等 (同一日重跑会覆盖, 不重复)。

用法:
  ./venv/bin/python build_alpha158_daily.py [YYYYMMDD] [--dates 20261201,20261202]
  缺省目标日 = daily_bars 里最新交易日。
  只算因子 + 落盘, 不动 features_live.parquet (合并是 score/train 的事)。
"""
import gc
import json
import os
import sys
import time
import warnings

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

warnings.filterwarnings("ignore")
T0 = time.time()
BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("CAISHEN_DATA_DIR") or os.path.join(BASE, "data")
LIVE_PATH = os.path.join(DATA, "alpha158_live.parquet")
WINDOW_DAYS = 80  # 目标日前 80 个交易日 (最大窗口 60 + 余量)
EPS = 1e-12

sys.path.insert(0, BASE)
import build_alpha158_v5 as a158

WINDOWS = a158.WINDOWS


def log(*a):
    print(f"[{time.time() - T0:7.1f}s]", *a, flush=True)


def load_universe():
    feats = pd.read_parquet(os.path.join(DATA, "features.parquet"),
                            columns=["code"])
    codes = sorted(feats["code"].unique().tolist())
    del feats
    return codes


def trading_days():
    """全部交易日 (冻结 + live 日线), 排序后返回 Timestamp 列表。"""
    days = set()
    for p in [os.path.join(DATA, "daily_bars.parquet"),
              os.path.join(DATA, "daily_bars_live.parquet")]:
        if os.path.exists(p):
            t = pq.read_table(p, columns=["date"])
            days |= set(pd.to_datetime(t.column("date").to_pandas()).tolist())
    return sorted(days)


def derive_bars_columns(bars):
    """补算 live 行缺失的涨跌停衍生列, 与 build_features_daily.py / concat_daily.py 同规则。
    prev_close = 上一日收盘; 涨跌停价 = prev_close*(1±涨跌幅, 主板 10%/ST 5%/创业板科创板 20%/北交所 30%);
    is_limit_up/down = 收盘价 == 涨跌停价 且 上市天数 >= 免涨跌幅天数 (创业板/科创板/北交所 5 天, 其余 1 天)。"""
    bars = bars.sort_values(["code", "date"]).reset_index(drop=True)
    for c in ["prev_close", "limit_up_price", "limit_down_price"]:
        if c not in bars.columns:
            bars[c] = np.nan
    for c in ["is_limit_up", "is_limit_down"]:
        if c not in bars.columns:
            bars[c] = None  # object dtype, 否则布尔赋值会报 float64 类型错
    if bars["prev_close"].isna().any():
        bars["prev_close"] = bars["prev_close"].fillna(
            bars.groupby("code")["close"].shift(1))
    _meta = pd.read_parquet(os.path.join(DATA, "stock_list.parquet"),
                            columns=["code", "board", "is_st"])
    _m = _meta.set_index("code")
    _board = bars["code"].map(_m["board"]).fillna("")
    _st = bars["code"].map(_m["is_st"]).fillna(False).astype(bool)
    _dates = pd.to_datetime(bars["date"])
    _t = pd.Series(0.10, index=bars.index)
    _t[_board == "科创板"] = 0.20
    _t[_board == "北交所"] = 0.30
    _t[(_board == "创业板") & (_dates >= pd.Timestamp("2020-08-24"))] = 0.20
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
    del _meta, _m
    gc.collect()
    return bars


def load_bars_window(codes, target, n_days=WINDOW_DAYS):
    """读目标日及之前 n_days 个交易日的日线 (冻结 + live 合并去重)。
    返回 (df, dates): df 为 bars 行, dates 为窗口内交易日列表 (升序, 末位=目标日)。"""
    days = trading_days()
    tgt = pd.Timestamp(target)
    idx = [i for i, d in enumerate(days) if d <= tgt]
    if not idx:
        raise SystemExit(f"no trading day <= {tgt.date()} in daily_bars")
    end_i = idx[-1]
    start_i = max(0, end_i - n_days + 1)
    win_dates = days[start_i:end_i + 1]
    assert win_dates[-1] == tgt, f"target {tgt.date()} not a trading day"
    win_str = [d.strftime("%Y-%m-%d") for d in win_dates]
    # live 日线缺 prev_close/is_limit_up 等衍生列, 只读两边都有的基础列, 再补算。
    cols = ["code", "date", "open", "high", "low", "close", "volume",
            "amount", "amplitude", "turnover"]
    frames = []
    for p in [os.path.join(DATA, "daily_bars.parquet"),
              os.path.join(DATA, "daily_bars_live.parquet")]:
        if not os.path.exists(p):
            continue
        t = pq.read_table(p, columns=cols,
                          filters=[("date", "in", win_str)]).to_pandas()
        frames.append(t)
    df = pd.concat(frames, ignore_index=True)
    df["date"] = pd.to_datetime(df["date"])
    df = df[df["code"].isin(set(codes))]
    df = df.drop_duplicates(subset=["code", "date"], keep="last")
    df = derive_bars_columns(df)
    df = df.sort_values(["code", "date"]).reset_index(drop=True)
    log(f"bars window: {len(win_dates)} trading days "
        f"{win_dates[0].date()}~{win_dates[-1].date()}, rows={len(df)}")
    return df, win_dates


def compute_raw_lastcol(mats):
    """与 build_alpha158_v5.compute_raw 相同的 168 个原始因子,
    只取最后一列 (目标日) 的值。返回 {因子名: Series(以 code 为 index)}。"""
    O, H, L, C = mats["open"], mats["high"], mats["low"], mats["close"]
    V, AMT = mats["volume"], mats["amount"]
    AMPL, TURN, PC = mats["amplitude"], mats["turnover"], mats["prev_close"]
    LU = mats["is_limit_up"]
    VWAP = AMT / V
    out = {}

    def put(name, mat):
        out[name] = mat.iloc[:, -1].copy()
        del mat
        gc.collect()

    hi_oc = pd.DataFrame(np.maximum(O.values, C.values), index=O.index,
                         columns=O.columns)
    lo_oc = pd.DataFrame(np.minimum(O.values, C.values), index=O.index,
                         columns=O.columns)
    hl = H - L
    put("KMID", (C - O) / O)
    put("KLEN", hl / O)
    put("KMID2", (C - O) / (hl + EPS))
    put("KUP", (H - hi_oc) / O)
    put("KUP2", (H - hi_oc) / (hl + EPS))
    put("KLOW", (lo_oc - L) / O)
    put("KLOW2", (lo_oc - L) / (hl + EPS))
    put("KSFT", (2 * C - H - L) / O)
    put("KSFT2", (2 * C - H - L) / (hl + EPS))
    del hi_oc, lo_oc, hl
    put("OPEN0", O / C)
    put("HIGH0", H / C)
    put("LOW0", L / C)
    put("VWAP0", VWAP / C)
    C1 = a158.shift1(C)
    V1 = a158.shift1(V)
    dC = C - C1
    UP = (C > C1).astype(np.float64)
    DN = (C < C1).astype(np.float64)
    POS = dC.clip(lower=0)
    NEG = (-dC).clip(lower=0)
    ABSD = dC.abs()
    dV = V - V1
    VPOS = dV.clip(lower=0)
    VNEG = (-dV).clip(lower=0)
    VABS = dV.abs()
    RET = C / C1 - 1
    Z = RET.abs() * V
    logV = np.log(V + 1)
    X2 = C / C1
    Y2 = np.log(V / V1 + 1)
    ROLL_OPS = ["ROC", "MA", "STD", "BETA", "RSQR", "RESI", "MAX", "MIN",
                "QTLU", "QTLD", "RANK", "RSV", "IMAX", "IMIN", "IMXD",
                "CORR", "CORD", "CNTP", "CNTN", "CNTD", "SUMP", "SUMN",
                "SUMD", "VMA", "VSTD", "WVMA", "VSUMP", "VSUMN", "VSUMD"]
    for w in WINDOWS:
        log(f"  window {w} ...")
        Cma = a158.rmean(C, w)
        Cstd = a158.rstd(C, w)
        Hmax = a158.rmax(H, w)
        Lmin = a158.rmin(L, w)
        put(f"ROC{w}", C.T.shift(w).T / C)
        put(f"MA{w}", Cma / C)
        put(f"STD{w}", Cstd / C)
        beta, rsqr, resi = a158.slope_family(C, w)
        put(f"BETA{w}", beta)
        put(f"RSQR{w}", rsqr)
        put(f"RESI{w}", resi)
        put(f"MAX{w}", Hmax / C)
        put(f"MIN{w}", Lmin / C)
        put(f"QTLU{w}", a158.rquantile(C, w, 0.8) / C)
        put(f"QTLD{w}", a158.rquantile(C, w, 0.2) / C)
        put(f"RANK{w}", a158._sliding_stats(C, w, "rank"))
        put(f"RSV{w}", (C - Lmin) / (Hmax - Lmin + EPS))
        imax = a158._sliding_stats(H, w, "imax")
        imin = a158._sliding_stats(L, w, "imin")
        put(f"IMAX{w}", imax)
        put(f"IMIN{w}", imin)
        put(f"IMXD{w}", imax - imin)
        put(f"CORR{w}", a158.corr_roll(C, logV, w))
        put(f"CORD{w}", a158.corr_roll(X2, Y2, w))
        put(f"CNTP{w}", a158.rmean(UP, w))
        put(f"CNTN{w}", a158.rmean(DN, w))
        put(f"CNTD{w}", a158.rmean(UP, w) - a158.rmean(DN, w))
        den_p = a158.rsum(ABSD, w) + EPS
        put(f"SUMP{w}", a158.rsum(POS, w) / den_p)
        put(f"SUMN{w}", a158.rsum(NEG, w) / den_p)
        put(f"SUMD{w}", (a158.rsum(POS, w) - a158.rsum(NEG, w)) / den_p)
        put(f"VMA{w}", a158.rmean(V, w) / (V + EPS))
        put(f"VSTD{w}", a158.rstd(V, w) / (V + EPS))
        put(f"WVMA{w}", a158.rstd(Z, w) / (a158.rmean(Z, w) + EPS))
        den_v = a158.rsum(VABS, w) + EPS
        put(f"VSUMP{w}", a158.rsum(VPOS, w) / den_v)
        put(f"VSUMN{w}", a158.rsum(VNEG, w) / den_v)
        put(f"VSUMD{w}", (a158.rsum(VPOS, w) - a158.rsum(VNEG, w)) / den_v)
        del Cma, Cstd, Hmax, Lmin, beta, rsqr, resi, imax, imin
        gc.collect()
    log("  complements ...")
    vol_r5 = V / a158.rmean(V, 5)
    vol_r20 = V / a158.rmean(V, 20)
    put("vol_ratio5", vol_r5)
    put("vol_ratio20", vol_r20)
    put("turnover_ratio20", TURN / a158.rmean(TURN, 20))
    put("amt_ratio20", AMT / a158.rmean(AMT, 20))
    gap = O / PC - 1
    put("gap", gap)
    put("gap_vol", gap * vol_r5)
    hl2 = H - L
    hi_oc2 = pd.DataFrame(np.maximum(O.values, C.values), index=O.index,
                          columns=O.columns)
    lo_oc2 = pd.DataFrame(np.minimum(O.values, C.values), index=O.index,
                          columns=O.columns)
    put("upper_shadow", (H - hi_oc2) / (hl2 + EPS))
    put("lower_shadow", (lo_oc2 - L) / (hl2 + EPS))
    put("ampl_ratio20", AMPL / a158.rmean(AMPL, 20))
    put("lu_vol5", vol_r5 * LU)
    assert len(out) == 168, f"raw factors {len(out)} != 168"
    return out


def compute_day(target):
    """算目标日一日的 336 列, 返回 DataFrame (code, date, 168 原始 + 168 _csr)。"""
    codes = load_universe()
    df, win_dates = load_bars_window(codes, target)
    mats = a158.build_matrices(df, codes, win_dates)
    log(f"matrices built: {mats['close'].shape}")
    raw = compute_raw_lastcol(mats)
    manifest = json.load(open(os.path.join(DATA, "alpha158_v5_manifest.json")))
    names = manifest["factors"]
    assert list(raw.keys()) == names or set(raw.keys()) == set(names), \
        "factor name/order mismatch vs manifest"
    wide = pd.DataFrame({n: raw[n] for n in names}).astype(np.float32)
    # 关键: 必须先转 float32 再算 Rank。build_final 是对 float32 值算 Rank;
    # 若对 float64 算, CNTD 这类离散因子在 float64 下的微小尾差会把本应并列的
    # 值拆成不同名次 (实测 CNTD5_csr 最大差 0.196)。
    wide.index.name = "code"
    ranked = wide.rank(pct=True).astype(np.float32)
    ranked.columns = [f"{c}_csr" for c in ranked.columns]
    out = pd.concat([wide.astype(np.float32), ranked], axis=1)
    out = out.reset_index()
    out["date"] = pd.Timestamp(target).strftime("%Y-%m-%d")
    out = out[["code", "date"] + names + [f"{c}_csr" for c in names]]
    log(f"day {pd.Timestamp(target).date()}: {out.shape}, "
        f"nan frac {float(out[names].isna().mean().mean()):.4f}")
    return out


def save_live(new):
    """追加进 alpha158_live.parquet, 按 (code,date) 去重 (新值覆盖旧值)。"""
    if os.path.exists(LIVE_PATH):
        old = pd.read_parquet(LIVE_PATH)
        merged = pd.concat([old, new], ignore_index=True)
        merged = merged.drop_duplicates(subset=["code", "date"], keep="last")
        merged = merged.sort_values(["date", "code"]).reset_index(drop=True)
        log(f"alpha158_live: {len(old)} + {len(new)} -> {len(merged)} rows")
    else:
        merged = new.sort_values(["date", "code"]).reset_index(drop=True)
        log(f"alpha158_live: created {len(merged)} rows")
    merged.to_parquet(LIVE_PATH, index=False, compression="zstd")
    return len(merged)


def parse_args(argv):
    dates = []
    for a in argv:
        if a.startswith("--dates="):
            dates = [d.strip() for d in a.split("=", 1)[1].split(",") if d.strip()]
        elif len(a) == 8 and a.isdigit():
            dates = [a]
    return dates


def main():
    arg_dates = parse_args(sys.argv[1:])
    if not arg_dates:
        days = trading_days()
        arg_dates = [days[-1].strftime("%Y%m%d")]
    for d in arg_dates:
        out = compute_day(pd.Timestamp(d))
        save_live(out)
        log(f"DONE {d} total {time.time() - T0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
