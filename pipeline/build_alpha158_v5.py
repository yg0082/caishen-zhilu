#!/usr/bin/env python3
"""A股决策大模型 v5 (第2轮第2件): Alpha158 全量因子 + 补齐家族 + 每日截面 Rank 标准化.
================================================================
因子定义来源 (已核对原文, 不是凭记忆):
  微软 Qlib be725493 commit, qlib/contrib/data/loader.py Alpha158DL.get_feature_config
  + qlib/data/ops.py (Rolling 全部 min_periods=1; Slope/Rsquare/Resi 为窗口内
    收盘价对时间下标的 OLS; Rank 为窗口内百分位; IdxMax/IdxMin 为窗口内
    argmax/argmin 位置+1).
  K线 9 个: KMID=($close-$open)/$open, KLEN=($high-$low)/$open,
    KMID2=($close-$open)/($high-$low+1e-12), KUP=($high-max($open,$close))/$open,
    KUP2=($high-max($open,$close))/($high-$low+1e-12),
    KLOW=(min($open,$close)-$low)/$open, KLOW2=(min($open,$close)-$low)/($high-$low+1e-12),
    KSFT=(2*$close-$high-$low)/$open, KSFT2=(2*$close-$high-$low)/($high-$low+1e-12).
  当日价比 4 个: OPEN=$open/$close, HIGH=$high/$close, LOW=$low/$close, VWAP=$vwap/$close
    (VWAP=$amount/$volume).
  滚动算子 29 个 x 窗口 [5,10,20,30,60] = 145 个:
    ROC=Ref($close,w)/$close; MA=Mean($close,w)/$close; STD=Std($close,w)/$close;
    BETA=Slope($close,w)/$close; RSQR=Rsquare($close,w); RESI=Resi($close,w)/$close;
    MAX=Max($high,w)/$close; MIN=Min($low,w)/$close;
    QTLU=Quantile($close,w,0.8)/$close; QTLD=Quantile($close,w,0.2)/$close;
    RANK=Rank($close,w); RSV=($close-Min($low,w))/(Max($high,w)-Min($low,w)+1e-12);
    IMAX=IdxMax($high,w)/w; IMIN=IdxMin($low,w)/w; IMXD=(IdxMax($high,w)-IdxMin($low,w))/w;
    CORR=Corr($close,Log($volume+1),w);
    CORD=Corr($close/Ref($close,1),Log($volume/Ref($volume,1)+1),w);
    CNTP=Mean($close>Ref($close,1),w); CNTN=Mean($close<Ref($close,1),w);
    CNTD=CNTP-CNTN;
    SUMP=Sum(max($close-Ref($close,1),0),w)/(Sum(Abs($close-Ref($close,1)),w)+1e-12);
    SUMN=Sum(max(Ref($close,1)-$close,0),w)/(同分母); SUMD=(正和-负和)/(同分母);
    VMA=Mean($volume,w)/($volume+1e-12); VSTD=Std($volume,w)/($volume+1e-12);
    WVMA=Std(Abs($close/Ref($close,1)-1)*$volume,w)/(Mean(Abs($close/Ref($close,1)-1)*$volume,w)+1e-12);
    VSUMP/VSUMN/VSUMD: 同 SUMP 结构, 对象换成 $volume 的增减.
  合计 9+4+145 = 158 个, 脚本内 assert 校验.
补齐家族 (计划书方向 1, Alpha158 覆盖不全的部分), 10 个:
  vol_ratio5=$volume/Mean($volume,5), vol_ratio20, turnover_ratio20=$turnover/Mean($turnover,20),
  amt_ratio20=$amount/Mean($amount,20), gap=$open/$prev_close-1, gap_vol=gap*vol_ratio5,
  upper_shadow=($high-max($open,$close))/($high-$low+1e-12),
  lower_shadow=(min($open,$close)-$low)/($high-$low+1e-12),
  ampl_ratio20=$amplitude/Mean($amplitude,20), lu_vol5=vol_ratio5*is_limit_up.
  原始因子合计 168 个.
截面 Rank 标准化: 对 168 个原始因子逐个、逐交易日, 在全主板截面内算百分位 Rank (0~1,
平均并列), 列名 <因子>_csr, 与原始因子并存. 最终 336 个因子列.
只用当日及以前数据: 全部算子均为 trailing rolling / 向后 shift, 无未来信息.
  (两处与 Qlib 的微小偏差, 已注明: ① IdxMax/IdxMin 窗口含停牌 NaN 时 Qlib 的
   x.argmax() 会把 NaN 当最大值, 本脚本按非 NaN 值算 argmax, 更合理;
   ② Slope 家族窗口含 NaN 时本脚本用日历时间下标做 OLS, 与 Qlib Cython 实现
   在停牌日的处理上可能有微小差异, 停牌行占比极小.)
口径: 样本 = features.parquet 的主板股票集合 (code), 日期 = daily_bars 的交易日历.
  行 = 该集合在 daily_bars 里的全部 (code,date) 行, 与 features.parquet 逐行对齐自查.
内存: 全矩阵 (3054 只 x 1431 日) float64 约 35MB/个; 逐因子算完即写 parts 落盘,
  不全量常驻; Stage B 按日期分块组装 + 算 Rank.
用法:
  venv/bin/python build_alpha158_v5.py --stage all        # 全量: raw -> rank -> 落盘
  venv/bin/python build_alpha158_v5.py --stage raw        # 只算原始因子 parts
  venv/bin/python build_alpha158_v5.py --stage rank       # 只由 parts 组装最终文件
  venv/bin/python build_alpha158_v5.py --smoke            # 30 只小样本, 与 pandas 直接算子逐项核对
产物:
  data/alpha158_v5_parts/<因子>.parquet (code, date, value)
  data/alpha158_v5.parquet (code, date, 168 原始 + 168 _csr)
  data/alpha158_v5_manifest.json
本文件只算因子 + 落盘 + 自查, 不做 16 折验证 (验证是下一步).
"""
import argparse, gc, json, os, sys, time, warnings
import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")
T0 = time.time()
BASE = os.environ.get("CAISHEN_HOME", "/home/hatch/workspace/a-share-model")
DATA = os.environ.get("CAISHEN_DATA_DIR") or BASE + "/data"
PARTS = DATA + "/alpha158_v5_parts"
WINDOWS = [5, 10, 20, 30, 60]
EPS = 1e-12

def log(*a):
    print(f"[{time.time()-T0:7.1f}s]", *a, flush=True)

# ---------------- 矩阵工具 (行为代码, 列=日期; rolling 一律 min_periods=1, 与 Qlib 一致) ----------------
def _T(M):
    return M.T

def rmean(M, w):
    return M.T.rolling(w, min_periods=1).mean().T

def rstd(M, w):
    return M.T.rolling(w, min_periods=1).std().T

def rsum(M, w):
    return M.T.rolling(w, min_periods=1).sum().T

def rmax(M, w):
    return M.T.rolling(w, min_periods=1).max().T

def rmin(M, w):
    return M.T.rolling(w, min_periods=1).min().T

def rquantile(M, w, q):
    return M.T.rolling(w, min_periods=1).quantile(q).T

def rcount(M, w):
    return M.notna().T.rolling(w, min_periods=1).sum().T

def shift1(M):
    return M.T.shift(1).T

def corr_roll(X, Y, w):
    """pairwise Pearson, min_periods=1, 与 Qlib Corr 等价."""
    valid = X.notna() & Y.notna()
    X0 = X.where(valid, 0.0)
    Y0 = Y.where(valid, 0.0)
    n = rsum(valid.astype(np.float64), w)
    Sx = rsum(X0, w); Sy = rsum(Y0, w)
    Sxx = rsum(X0 * X0, w); Syy = rsum(Y0 * Y0, w); Sxy = rsum(X0 * Y0, w)
    num = n * Sxy - Sx * Sy
    den = np.sqrt(np.maximum((n * Sxx - Sx * Sx) * (n * Syy - Sy * Sy), 0.0))
    out = num / den
    out = out.where((den > 1e-12) & (n >= 2))
    return out

def slope_family(M, w):
    """窗口内收盘价对日历时间下标的 OLS: 返回 (slope/close, R^2, residual/close).
    时间下标 t 为窗口内日历位置 (窗口起点=0); 含 NaN 时只用非 NaN 点, t 仍按日历位置算."""
    n_col = M.shape[1]
    j = np.arange(n_col, dtype=np.float64)
    valid = M.notna()
    validv = valid.values
    M0 = M.where(valid, 0.0)
    M0v = M0.values
    cnt = rsum(valid.astype(np.float64), w)
    S1 = rsum(M0, w)
    S2 = rsum(M0 * M0, w)
    # t 的滚动和: t = j - K, K = 窗口起点列号
    K = np.maximum(np.arange(n_col) - w + 1, 0).astype(np.float64)
    Sjv = rsum(pd.DataFrame(M0v * j, index=M.index, columns=M.columns), w)
    Sj_valid = rsum(pd.DataFrame(np.where(validv, j, 0.0), index=M.index, columns=M.columns), w)
    Sj2_valid = rsum(pd.DataFrame(np.where(validv, j * j, 0.0), index=M.index, columns=M.columns), w)
    Sty = Sjv - K * S1                                          # sum(t*y)
    St = Sj_valid - K * cnt                                     # sum(t)
    St2 = Sj2_valid - 2 * K * Sj_valid + (K * K) * cnt          # sum(t^2)
    mean_t = St / cnt
    mean_y = S1 / cnt
    Stt = St2 - cnt * mean_t * mean_t                           # sum((t-mean_t)^2)
    b = (Sty - mean_t * S1) / Stt
    b = b.where((cnt >= 2) & (Stt > 0))
    t_last = np.minimum(np.arange(n_col), w - 1).astype(np.float64)
    fitted_last = mean_y + b * (t_last - mean_t)
    resi = (M - fitted_last) / M
    SS_tot = S2 - S1 * S1 / cnt
    SS_reg = b * b * Stt
    rsqr = SS_reg / SS_tot
    # Qlib: 收盘价滚动 std ~0 (atol 2e-05) 的窗口 R^2 置 NaN
    std_w = np.sqrt(np.maximum(SS_tot / (cnt - 1), 0.0))
    rsqr = rsqr.where((cnt >= 2) & (std_w >= 2e-05))
    beta = b / M
    return beta, rsqr, resi

def _sliding_stats(M, w, kind):
    """numpy 滑窗: RANK (百分位, 平均并列) / IMAX / IMIN, NaN-aware, 行分块防内存爆炸.
    返回 (n_codes, n_dates) float32; 前 w-1 列按实际短窗口算 (与 Qlib min_periods=1 一致)."""
    vals = M.values.astype(np.float32)
    n, T = vals.shape
    out = np.full((n, T), np.nan, dtype=np.float32)
    CH = 800
    for s in range(0, n, CH):
        e = min(n, s + CH)
        blk = vals[s:e]
        # 完整窗口列 j >= w-1
        if T >= w:
            win = np.lib.stride_tricks.sliding_window_view(blk, w, axis=1)  # (m, T-w+1, w)
            last = blk[:, w - 1:]
            if kind == "rank":
                # 平均并列百分位 (与 pandas Rolling.rank(pct=True) 一致):
                # rank_avg = #{<last} + (#{==last}+1)/2, 再除以窗口内非 NaN 数
                valid = ~np.isnan(win)
                cnt = valid.sum(axis=2)
                less = (win < last[:, :, None]).sum(axis=2)
                eq = (win == last[:, :, None]).sum(axis=2)
                with np.errstate(invalid="ignore"):
                    r = (less + (eq + 1) / 2) / cnt
                r = np.where(np.isnan(last) | (cnt == 0), np.nan, r)
                out[s:e, w - 1:] = r.astype(np.float32)
            elif kind in ("imax", "imin"):
                # NaN 填 +-inf 再 argmax/argmin (避免全 NaN 窗口抛错); 全 NaN 窗口事后按 cnt==0 置 NaN
                fill = -np.inf if kind == "imax" else np.inf
                win_f = np.where(np.isnan(win), fill, win)
                idx = np.argmax(win_f, axis=2) if kind == "imax" else np.argmin(win_f, axis=2)
                cnt = (~np.isnan(win)).sum(axis=2)
                r = (idx + 1).astype(np.float32) / w
                r = np.where(np.isnan(last) | (cnt == 0), np.nan, r)
                out[s:e, w - 1:] = r.astype(np.float32)
        # 短窗口列 j < w-1: 窗口为 blk[:, :j+1]
        for j in range(min(w - 1, T)):
            sub = blk[:, : j + 1]
            last = blk[:, j]
            valid = ~np.isnan(sub)
            cnt = valid.sum(axis=1)
            if kind == "rank":
                less = (sub < last[:, None]).sum(axis=1)
                eq = (sub == last[:, None]).sum(axis=1)
                with np.errstate(invalid="ignore"):
                    r = (less + (eq + 1) / 2) / cnt
            else:
                fill = -np.inf if kind == "imax" else np.inf
                sub_f = np.where(np.isnan(sub), fill, sub)
                idx = np.argmax(sub_f, axis=1) if kind == "imax" else np.argmin(sub_f, axis=1)
                r = (idx + 1).astype(np.float32) / w
            r = np.where(np.isnan(last) | (cnt == 0), np.nan, r)
            out[s:e, j] = r.astype(np.float32)
    return pd.DataFrame(out, index=M.index, columns=M.columns)

# ---------------- 数据加载 ----------------
def load_universe():
    feats = pd.read_parquet(f"{DATA}/features.parquet", columns=["code"])
    codes = sorted(feats["code"].unique().tolist())
    del feats
    return codes

def load_bars(codes=None):
    df = pd.read_parquet(f"{DATA}/daily_bars.parquet",
                         columns=["code", "date", "open", "high", "low", "close",
                                  "volume", "amount", "amplitude", "pct_chg",
                                  "turnover", "prev_close", "is_limit_up"])
    df["date"] = pd.to_datetime(df["date"])
    if codes is not None:
        df = df[df["code"].isin(set(codes))]
    return df

def build_matrices(df, codes, dates):
    """字段 -> (codes x dates) float64 矩阵; 缺失为 NaN."""
    df = df.set_index(["code", "date"]).sort_index()
    mats = {}
    for col in ["open", "high", "low", "close", "volume", "amount",
                "amplitude", "turnover", "prev_close"]:
        s = df[col].astype(np.float64)
        m = s.unstack(level="date").reindex(index=codes, columns=dates)
        mats[col] = m
    lu = df["is_limit_up"].astype(np.float64)
    mats["is_limit_up"] = lu.unstack(level="date").reindex(index=codes, columns=dates)
    return mats

def write_part(name, mat, row_code_idx, row_date_idx, row_codes, row_dates):
    """按 daily_bars 行顺序取因子值, 写 part 文件 (含 NaN 行, 与 bars 行集完全一致)."""
    vals = mat.values[row_code_idx, row_date_idx].astype(np.float32)
    out = pd.DataFrame({"code": row_codes, "date": row_dates, "value": vals})
    out["date"] = out["date"].dt.strftime("%Y-%m-%d")
    fp = os.path.join(PARTS, f"{name}.parquet")
    out.to_parquet(fp, index=False, compression="zstd")
    return fp, int(np.isnan(vals).sum()), len(vals)

# ---------------- 原始因子计算 ----------------
def compute_raw(mats, row_code_idx, row_date_idx, row_codes, row_dates):
    os.makedirs(PARTS, exist_ok=True)
    O, H, L, C = mats["open"], mats["high"], mats["low"], mats["close"]
    V, AMT = mats["volume"], mats["amount"]
    AMPL, TURN, PC = mats["amplitude"], mats["turnover"], mats["prev_close"]
    LU = mats["is_limit_up"]
    VWAP = AMT / V
    names = []
    stats = {}

    def put(name, mat):
        fp = os.path.join(PARTS, f"{name}.parquet")
        if os.path.exists(fp):
            names.append(name)
            stats[name] = {"rows": -1, "nan": -1, "resumed": True}
            log(f"  part {name}: 已存在, 跳过")
            del mat
            gc.collect()
            return
        fp, n_nan, n = write_part(name, mat, row_code_idx, row_date_idx, row_codes, row_dates)
        names.append(name)
        stats[name] = {"rows": n, "nan": n_nan}
        log(f"  part {name}: rows={n} nan={n_nan} ({n_nan / n * 100:.1f}%)")
        del mat
        gc.collect()

    # K线 9 个
    hi_oc = pd.DataFrame(np.maximum(O.values, C.values), index=O.index, columns=O.columns)
    lo_oc = pd.DataFrame(np.minimum(O.values, C.values), index=O.index, columns=O.columns)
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
    # 当日价比 4 个
    put("OPEN0", O / C)
    put("HIGH0", H / C)
    put("LOW0", L / C)
    put("VWAP0", VWAP / C)
    # 预计算差分量
    C1 = shift1(C)
    V1 = shift1(V)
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
    # 滚动算子 29 x 5 窗口
    ROLL_OPS = ["ROC", "MA", "STD", "BETA", "RSQR", "RESI", "MAX", "MIN", "QTLU",
                "QTLD", "RANK", "RSV", "IMAX", "IMIN", "IMXD", "CORR", "CORD",
                "CNTP", "CNTN", "CNTD", "SUMP", "SUMN", "SUMD", "VMA", "VSTD",
                "WVMA", "VSUMP", "VSUMN", "VSUMD"]
    for w in WINDOWS:
        if all(os.path.exists(os.path.join(PARTS, f"{op}{w}.parquet")) for op in ROLL_OPS):
            log(f" window {w}: 29 个 part 已存在, 跳过")
            names.extend([f"{op}{w}" for op in ROLL_OPS])
            for op in ROLL_OPS:
                stats[f"{op}{w}"] = {"rows": -1, "nan": -1, "resumed": True}
            continue
        log(f" window {w} ...")
        Cma = rmean(C, w); Cstd = rstd(C, w)
        Hmax = rmax(H, w); Lmin = rmin(L, w)
        put(f"ROC{w}", C.T.shift(w).T / C)
        put(f"MA{w}", Cma / C)
        put(f"STD{w}", Cstd / C)
        beta, rsqr, resi = slope_family(C, w)
        put(f"BETA{w}", beta)
        put(f"RSQR{w}", rsqr)
        put(f"RESI{w}", resi)
        put(f"MAX{w}", Hmax / C)
        put(f"MIN{w}", Lmin / C)
        put(f"QTLU{w}", rquantile(C, w, 0.8) / C)
        put(f"QTLD{w}", rquantile(C, w, 0.2) / C)
        put(f"RANK{w}", _sliding_stats(C, w, "rank"))
        put(f"RSV{w}", (C - Lmin) / (Hmax - Lmin + EPS))
        imax = _sliding_stats(H, w, "imax")
        imin = _sliding_stats(L, w, "imin")
        put(f"IMAX{w}", imax)
        put(f"IMIN{w}", imin)
        put(f"IMXD{w}", imax - imin)
        put(f"CORR{w}", corr_roll(C, logV, w))
        put(f"CORD{w}", corr_roll(X2, Y2, w))
        put(f"CNTP{w}", rmean(UP, w))
        put(f"CNTN{w}", rmean(DN, w))
        put(f"CNTD{w}", rmean(UP, w) - rmean(DN, w))
        den_p = rsum(ABSD, w) + EPS
        put(f"SUMP{w}", rsum(POS, w) / den_p)
        put(f"SUMN{w}", rsum(NEG, w) / den_p)
        put(f"SUMD{w}", (rsum(POS, w) - rsum(NEG, w)) / den_p)
        put(f"VMA{w}", rmean(V, w) / (V + EPS))
        put(f"VSTD{w}", rstd(V, w) / (V + EPS))
        put(f"WVMA{w}", rstd(Z, w) / (rmean(Z, w) + EPS))
        den_v = rsum(VABS, w) + EPS
        put(f"VSUMP{w}", rsum(VPOS, w) / den_v)
        put(f"VSUMN{w}", rsum(VNEG, w) / den_v)
        put(f"VSUMD{w}", (rsum(VPOS, w) - rsum(VNEG, w)) / den_v)
        del Cma, Cstd, Hmax, Lmin, beta, rsqr, resi, imax, imin
        gc.collect()
    # 补齐家族 10 个
    log(" complements ...")
    vol_r5 = V / rmean(V, 5)
    vol_r20 = V / rmean(V, 20)
    put("vol_ratio5", vol_r5)
    put("vol_ratio20", vol_r20)
    put("turnover_ratio20", TURN / rmean(TURN, 20))
    put("amt_ratio20", AMT / rmean(AMT, 20))
    gap = O / PC - 1
    put("gap", gap)
    put("gap_vol", gap * vol_r5)
    hl2 = H - L
    hi_oc2 = pd.DataFrame(np.maximum(O.values, C.values), index=O.index, columns=O.columns)
    lo_oc2 = pd.DataFrame(np.minimum(O.values, C.values), index=O.index, columns=O.columns)
    put("upper_shadow", (H - hi_oc2) / (hl2 + EPS))
    put("lower_shadow", (lo_oc2 - L) / (hl2 + EPS))
    put("ampl_ratio20", AMPL / rmean(AMPL, 20))
    put("lu_vol5", vol_r5 * LU)
    return names, stats

# ---------------- Stage B: 组装 + 截面 Rank ----------------
def build_final(names):
    import pyarrow.parquet as pq
    dates_all = None
    # 读任一 part 取日期集合
    probe = pd.read_parquet(os.path.join(PARTS, f"{names[0]}.parquet"), columns=["date"])
    dates_all = sorted(probe["date"].unique().tolist())
    log(f"final: {len(dates_all)} dates, {len(names)} raw factors")
    out_fp = f"{DATA}/alpha158_v5.parquet"
    if os.path.exists(out_fp):
        os.remove(out_fp)
    writer = None
    CHUNK_DATES = 60
    for s in range(0, len(dates_all), CHUNK_DATES):
        chunk_dates = dates_all[s:s + CHUNK_DATES]
        log(f" final chunk dates {chunk_dates[0]}..{chunk_dates[-1]} ({s + 1}-{min(s + CHUNK_DATES, len(dates_all))}/{len(dates_all)})")
        base = None
        cols = {}
        for name in names:
            fp = os.path.join(PARTS, f"{name}.parquet")
            t = pq.read_table(fp, columns=["code", "date", "value"],
                              filters=[("date", "in", chunk_dates)]).to_pandas()
            if base is None:
                base = t[["code", "date"]].copy()
            else:
                assert len(t) == len(base), f"{name} rows {len(t)} != base {len(base)}"
                assert (t["code"].values == base["code"].values).all() and \
                       (t["date"].values == base["date"].values).all(), f"{name} row order mismatch"
            cols[name] = t["value"].to_numpy(dtype=np.float32)
            del t
        wide = pd.DataFrame(cols, index=pd.MultiIndex.from_frame(base))
        wide = wide.reset_index()
        ranked = wide.groupby("date")[names].rank(pct=True).astype(np.float32)
        ranked.columns = [f"{c}_csr" for c in ranked.columns]
        chunk = pd.concat([wide, ranked], axis=1)
        chunk = chunk[["code", "date"] + names + [f"{c}_csr" for c in names]]
        import pyarrow as pa
        table = pa.Table.from_pandas(chunk, preserve_index=False)
        if writer is None:
            writer = pq.ParquetWriter(out_fp, table.schema, compression="zstd")
        writer.write_table(table)
        del wide, ranked, chunk, table
        gc.collect()
    writer.close()
    log(f"final written: {out_fp}")
    return out_fp

# ---------------- 自查 ----------------
def self_check(names):
    import pyarrow.parquet as pq
    fp = f"{DATA}/alpha158_v5.parquet"
    pf = pq.ParquetFile(fp)
    log(f"self-check: rows={pf.metadata.num_rows} cols={len(pf.schema_arrow.names)}")
    assert len(pf.schema_arrow.names) == 2 + 2 * len(names), "列数不对"
    assert pf.metadata.num_rows > 0
    # 行集与 features.parquet 对齐
    fe = pd.read_parquet(f"{DATA}/features.parquet", columns=["code", "date"])
    fe["date"] = pd.to_datetime(fe["date"]).dt.strftime("%Y-%m-%d")
    a = pd.read_parquet(fp, columns=["code", "date"])
    key_f = set(zip(fe["code"], fe["date"]))
    key_a = set(zip(a["code"], a["date"]))
    log(f"features rows={len(fe)} alpha158 rows={len(a)} "
        f"交集={len(key_f & key_a)} 仅features有={len(key_f - key_a)} 仅alpha158有={len(key_a - key_f)}")
    # 每列缺失率 (抽查全部列, 逐列读)
    nan_stats = {}
    for c in pf.schema_arrow.names[2:]:
        col = pq.read_table(fp, columns=[c]).to_pandas()[c]
        nan_stats[c] = float(col.isna().mean())
    worst = sorted(nan_stats.items(), key=lambda kv: -kv[1])[:5]
    log("nan 最高 5 列:", [(k, round(v, 3)) for k, v in worst])
    log("nan 均值:", round(float(np.mean(list(nan_stats.values()))), 4))
    # Rank 列范围
    csr = [c for c in nan_stats if c.endswith("_csr")]
    bad = 0
    for c in csr[::25]:
        col = pq.read_table(fp, columns=[c]).to_pandas()[c].dropna()
        if len(col) and (col.min() < -1e-6 or col.max() > 1 + 1e-6):
            bad += 1
    log(f"csr 范围抽查: {len(csr)} 列中抽查 {len(csr[::25])} 列, 越界 {bad} 列")
    # 逐日 Rank 均值应 ~0.5 (抽查一列)
    col = pq.read_table(fp, columns=["MA5_csr", "date"]).to_pandas()
    g = col.groupby("date")["MA5_csr"].mean()
    log(f"MA5_csr 逐日均值: min={g.min():.3f} max={g.max():.3f} mean={g.mean():.3f} (应~0.5)")
    return {"rows": int(pf.metadata.num_rows), "cols": len(pf.schema_arrow.names),
            "features_rows": int(len(fe)), "intersect": len(key_f & key_a),
            "only_features": len(key_f - key_a), "only_alpha158": len(key_a - key_f),
            "nan_mean": float(np.mean(list(nan_stats.values()))),
            "nan_worst5": [(k, round(v, 4)) for k, v in worst]}

# ---------------- smoke: 与 pandas 直接算子逐项核对 ----------------
def smoke():
    log("smoke: 30 只小样本, 与 pandas 直接算子核对 BETA/RSQR/RESI/RANK/IMAX/IMIN/CORR/CORD")
    codes = load_universe()[:30]
    df = load_bars(codes)
    dates = sorted(df["date"].unique().tolist())
    mats = build_matrices(df, codes, dates)
    C = mats["close"]
    V = mats["volume"]
    code = "000001"
    s = C.loc[code].dropna()
    sv = V.loc[code].dropna()
    s = s.loc[sv.index.intersection(s.index)]
    sv = sv.loc[s.index]
    maxdiff = {}
    for w in (5, 20):
        beta, rsqr, resi = slope_family(C, w)
        # 参考: 对每个窗口用 polyfit 直接算
        b_ref, r_ref, e_ref = [], [], []
        arr = s.values
        for i in range(len(arr)):
            win = arr[max(0, i - w + 1): i + 1]
            t = np.arange(1, len(win) + 1)
            A = np.polyfit(t, win, 1)
            fit = np.polyval(A, t)
            ss_tot = ((win - win.mean()) ** 2).sum()
            ss_res = ((win - fit) ** 2).sum()
            b_ref.append(A[0])
            r_ref.append(1 - ss_res / ss_tot if ss_tot > 1e-12 else np.nan)
            e_ref.append(win[-1] - fit[-1])
        idx = s.index
        for nm, got, ref in (("BETA", beta.loc[code, idx].values, np.array(b_ref) / s.values),
                             ("RSQR", rsqr.loc[code, idx].values, np.array(r_ref)),
                             ("RESI", resi.loc[code, idx].values * s.values, np.array(e_ref))):
            m = ~np.isnan(got) & ~np.isnan(ref)
            d = float(np.nanmax(np.abs(got[m] - ref[m]))) if m.sum() else float("nan")
            maxdiff[f"{nm}{w}"] = d
        # RANK / IMAX / IMIN
        rk = _sliding_stats(C, w, "rank")
        im = _sliding_stats(C, w, "imax")
        for nm, gotmat in (("RANK", rk), ("IMAX", im)):
            ref = []
            for i in range(len(arr)):
                win = arr[max(0, i - w + 1): i + 1]
                if nm == "RANK":
                    from scipy.stats import percentileofscore
                    ref.append(percentileofscore(win, win[-1]) / 100)
                else:
                    ref.append((np.argmax(win) + 1) / w)
            got = gotmat.loc[code, idx].values
            ref = np.array(ref)
            m = ~np.isnan(got) & ~np.isnan(ref)
            maxdiff[f"{nm}{w}"] = float(np.nanmax(np.abs(got[m] - ref[m])))
        # CORR
        lv = np.log(sv.values + 1)
        cr = corr_roll(C, np.log(V + 1), w)
        ref = []
        for i in range(len(arr)):
            lo = max(0, i - w + 1)
            ref.append(np.corrcoef(arr[lo:i + 1], lv[lo:i + 1])[0, 1])
        got = cr.loc[code, idx].values
        ref = np.array(ref)
        m = ~np.isnan(got) & ~np.isnan(ref)
        maxdiff[f"CORR{w}"] = float(np.nanmax(np.abs(got[m] - ref[m])))
    for k, v in maxdiff.items():
        log(f"  smoke {k}: max|diff| = {v:.3e} {'OK' if v < 1e-4 else 'MISMATCH'}")
    bad = {k: v for k, v in maxdiff.items() if not (v < 1e-4)}
    print("SMOKE:", "PASS" if not bad else f"FAIL {bad}")

# ---------------- 主流程 ----------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", default="all", choices=["all", "raw", "rank"])
    ap.add_argument("--smoke", action="store_true")
    args = ap.parse_args()
    if args.smoke:
        smoke()
        return
    codes = load_universe()
    log(f"universe: {len(codes)} codes (features.parquet 主板集合)")
    df = load_bars(codes)
    dates = sorted(df["date"].unique().tolist())
    log(f"bars: {df.shape} dates={len(dates)} {dates[0].date()}~{dates[-1].date()}")
    # 行索引 (bars 行顺序, code/date 已排序)
    df = df.sort_values(["code", "date"]).reset_index(drop=True)
    code_to_i = {c: i for i, c in enumerate(codes)}
    date_to_i = {d: i for i, d in enumerate(dates)}
    row_code_idx = df["code"].map(code_to_i).to_numpy()
    row_date_idx = df["date"].map(date_to_i).to_numpy()
    row_codes = df["code"].to_numpy()
    row_dates = df["date"].to_numpy()
    mats = build_matrices(df, codes, dates)
    log("matrices built:", {k: v.shape for k, v in list(mats.items())[:3]}, "...")
    names = None
    if args.stage in ("all", "raw"):
        names, stats = compute_raw(mats, row_code_idx, row_date_idx, row_codes, row_dates)
        assert len(names) == 168, f"原始因子 {len(names)} != 168"
        alpha158 = [n for n in names if n not in
                    ("vol_ratio5", "vol_ratio20", "turnover_ratio20", "amt_ratio20", "gap",
                     "gap_vol", "upper_shadow", "lower_shadow", "ampl_ratio20", "lu_vol5")]
        assert len(alpha158) == 158, f"Alpha158 {len(alpha158)} != 158"
        log(f"raw done: {len(names)} factors (Alpha158 {len(alpha158)} + complements 10)")
        with open(f"{DATA}/alpha158_v5_manifest.json", "w") as f:
            json.dump({"factors": names, "n_raw": len(names), "n_alpha158": len(alpha158),
                       "universe_codes": len(codes), "dates": [str(d.date()) for d in dates],
                       "rows": int(len(df)), "nan_stats": stats}, f, ensure_ascii=False, indent=2)
    else:
        manifest = json.load(open(f"{DATA}/alpha158_v5_manifest.json"))
        names = manifest["factors"]
    if args.stage in ("all", "rank"):
        build_final(names)
        chk = self_check(names)
        manifest = json.load(open(f"{DATA}/alpha158_v5_manifest.json"))
        manifest["final"] = chk
        manifest["n_final_cols"] = 2 + 2 * len(names)
        with open(f"{DATA}/alpha158_v5_manifest.json", "w") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)
        log("ALL DONE", json.dumps(chk, ensure_ascii=False))
    log("DONE total", time.time() - T0)

if __name__ == "__main__":
    main()
