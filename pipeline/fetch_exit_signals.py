#!/usr/bin/env python3
"""Fetch data for exit-warning signals 5/6/7 (fetch_exit_signals.py).

Usage: ./venv/bin/python fetch_exit_signals.py [YYYYMMDD] (default: today)

Signal 5 (封单/炸板) needs the limit-up pools; signal 6 (分时破均价线)
needs today's 1-minute bars; signal 7 (板块龙头先走弱) needs the stock's
industry board + its leaders. All three were "待接入" until 2026-12-09,
when the sources below were found and verified live (see research notes
in research/test_exit_sources.py):

- 5: AKShare stock_zt_pool_em / stock_zt_pool_zbgc_em (Eastmoney push2,
  free). Gives 封板资金 / 炸板次数 / 首次&最后封板时间 per limit-up stock.
  Only covers stocks that touched limit-up; a holding in neither pool
  simply never sealed -> signal 5 is "未触发", not pending.
- 6: AKShare stock_zh_a_hist_min_em(symbol, period='1') (Eastmoney
  push2his, free). Returns ~5 trading days of 1-min bars with a 均价
  column; we keep only today's bars. VWAP is recomputed here from
  cumulative 成交额/成交量 (the per-bar 均价 column is not trusted).
  Note the 09:30 bar's 开盘 is 0.0 (Eastmoney quirk) - we never use 开盘.
  1-min bars only exist for recent days, so this MUST run the same day
  (17:51 after close); a missed day cannot be backfilled from this API.
- 7: industry board name from Eastmoney F10 emweb CompanySurveyAjax
  (field sshy, e.g. "计算机设备" - matches Eastmoney's industry board
  names exactly), then AKShare stock_board_industry_spot_em (board's
  daily 涨跌幅) + stock_board_industry_cons_em (constituents; leaders =
  top 3 by 成交额). emweb/datacenter-web are different hosts from push2
  and are not covered by the push2 rate limit.

Eastmoney push2 rate-limits bursts (Push2RateLimitError, first offence
~5 min). This script paces push2/push2his calls (2s apart), retries once
with backoff, and NEVER fails the pipeline: a missing part is recorded in
"missing" and build_stock_analysis.py keeps that signal 待接入. Only the
5 active holdings are fetched (exit warnings are only shown for holdings;
fetching all top30 would be ~100 push2 calls/day and would trip the limit).

Tencent fallback for signal 7 (2026-12-09, user instruction "限流就用
腾讯去抓，用抓开盘量的方法", written into the code permanently):
- Board change % and leaders need the board's constituent list, which
  only Eastmoney cons provides. So every successful cons fetch saves the
  full constituent list to data/board_cons_cache.json (per board, dated).
- When push2 is banned, the board part falls back to Tencent:
  cached constituents + live quotes from qt.gtimg.cn (the same Tencent
  quote host family as the opening-volume mkline method; the quote gives
  涨跌幅 field 32 and 成交额 field 37 in 万元）. Leaders = top 3 by
  turnover; board_chg = turnover-weighted average change of the
  constituents (an approximation of the Eastmoney board index, good
  enough for the signal; the entry is tagged source=tencent_cached so
  the origin is visible). No push2 call is made while banned: once one
  call hits Push2RateLimitError the run stops calling push2 entirely
  (keeps the ban from getting longer) and lets Tencent take over.
- The fallback needs the cache seeded by ONE successful Eastmoney fetch
  (the 17:51 run does this every evening). Until the cache exists, a
  banned run leaves board pending - it never invents constituents.
  (Probed 2026-12-09, research/test_tencent_board*.py: Tencent has NO
  board-constituent API of its own - bk/ff_ codes, ifzq bk/query and
  Sina industry nodes all came back empty - so the cache is the only
  way; the CSI industry indices on qt.gtimg.cn do exist but are a
  different, much broader granularity than an Eastmoney board and are
  not used.)

Reads: latest data/hold_tracking_*.json (holdings list).
Writes: data/exit_signals_<date>.json (atomic: tmp + rename).
Exit 0 always unless nothing could be fetched at all (then 1, but the
caller must not block the chain on it).
"""
import json
import os
import sys
import time
import urllib.request
from datetime import date, datetime

import akshare as ak

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("CAISHEN_DATA_DIR") or os.path.join(BASE, "data")

PACE_S = 2.0  # seconds between Eastmoney push2/push2his calls
# Rate-limit backoff: after a Push2RateLimitError, Eastmoney extends the
# ban if we keep calling ("等待期间不要重复调用"). So a limited run writes
# a marker and later runs within this window exit without calling anything.
RATELIMIT_BACKOFF_S = 6 * 3600
RATELIMIT_MARKER = os.path.join(DATA, ".exit_signals_ratelimited")
# Shared push2 circuit breaker (2026-12-12): fundflow/exit-signals/retry
# all respect this marker. Retrying every 30 min kept renewing the ban
# overnight; 6h of silence lets it expire.
PUSH2_MARKER = os.path.join(DATA, ".push2_ratelimited")
# Constituent cache for the Tencent fallback (see module docstring).
CONS_CACHE = os.path.join(DATA, "board_cons_cache.json")
CONS_CACHE_MAX_AGE_DAYS = 7
# Tencent live quotes (same quote host family as the opening-volume
# mkline method). Slow/flaky from this VM: 30s timeout, one retry.
TENCENT_QT_URL = "https://qt.gtimg.cn/q={codes}"
TENCENT_BATCH = 50

# Once one push2 call is rate-limited in this run, stop calling push2
# entirely (more calls only extend the ban) and let Tencent take over.
_PUSH2_BANNED = False


def _rate_limited_recently():
    for marker in (RATELIMIT_MARKER, PUSH2_MARKER):
        try:
            age = time.time() - os.path.getmtime(marker)
            if age < RATELIMIT_BACKOFF_S:
                return True
        except OSError:
            continue
    return False


def _mark_rate_limited():
    for marker in (RATELIMIT_MARKER, PUSH2_MARKER):
        try:
            with open(marker, "w", encoding="utf-8") as f:
                f.write(datetime.now().isoformat())
        except OSError:
            pass


def log(msg):
    print(f"[fetch_exit_signals] {msg}", flush=True)


def _sleep_pace():
    time.sleep(PACE_S)


def _call(fn, what, *args, **kwargs):
    """One Eastmoney call with a single retry; returns None on failure.

    Push2RateLimitError is NOT retried in-process: retrying while the
    server is rate-limiting extends the ban (its own message says so).
    The 30-min retry loop re-runs this script later instead. After the
    first rate-limit in a run, all further push2 calls are skipped
    outright (no network call) so the ban is not extended.
    """
    global _PUSH2_BANNED
    if _PUSH2_BANNED:
        return None
    for attempt in (1, 2):
        try:
            return fn(*args, **kwargs)
        except Exception as e:  # noqa: BLE001 - log and degrade, never crash
            log(f"{what} failed (try {attempt}): {type(e).__name__}: {e}")
            if "RateLimit" in type(e).__name__:
                log(f"{what}: rate-limited, NOT retrying in-process")
                _mark_rate_limited()
                _PUSH2_BANNED = True
                return None
            if attempt == 1:
                time.sleep(10)
    return None


def _tencent_quotes(codes):
    """Live quotes from Tencent qt.gtimg.cn for a list of 6-digit codes.

    Returns {code: {"name": str, "chg": float (%), "amount_yi": float}}.
    Quote fields: [1]=name, [2]=code, [32]=涨跌幅, [37]=成交额 (万元）.
    Codes that return none_match / unparseable are skipped silently.
    """
    out = {}
    for i in range(0, len(codes), TENCENT_BATCH):
        batch = codes[i:i + TENCENT_BATCH]
        qs = ",".join(("sh" if c.startswith("6") else "sz") + c for c in batch)
        for attempt in (1, 2):
            try:
                req = urllib.request.Request(
                    TENCENT_QT_URL.format(codes=qs),
                    headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=30) as r:
                    txt = r.read().decode("gbk", errors="replace")
                break
            except Exception as e:  # noqa: BLE001
                log(f"tencent quotes batch {i // TENCENT_BATCH + 1} failed "
                    f"(try {attempt}): {type(e).__name__}: {e}")
                txt = ""
                if attempt == 1:
                    time.sleep(5)
        if not txt:
            continue
        for line in txt.splitlines():
            line = line.strip()
            if not line or "none_match" in line or '="' not in line:
                continue
            try:
                payload = line.split('="', 1)[1].rstrip('";')
                f = payload.split("~")
                code = f[2]
                out[code] = {"name": f[1], "chg": float(f[32]),
                             "amount_yi": float(f[37]) / 1e4}
            except (IndexError, ValueError):
                continue
    return out


def _load_cons_cache():
    try:
        d = json.load(open(CONS_CACHE, encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_cons_cache(cache):
    try:
        tmp = CONS_CACHE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False)
        os.replace(tmp, CONS_CACHE)
    except OSError:
        pass


def _tencent_board(board_name):
    """Signal-7 board data via Tencent, using cached constituents.

    Returns {"board", "board_chg", "leaders", "source": "tencent_cached"}
    or None when there is no usable cache (never invents constituents).
    board_chg is the turnover-weighted average change of the cached
    constituents - an approximation of the Eastmoney board index.
    """
    cache = _load_cons_cache()
    entry = cache.get(board_name)
    if not entry:
        log(f"tencent board {board_name}: no cached constituents yet")
        return None
    age_days = (date.today() - date.fromisoformat(entry["date"])).days \
        if entry.get("date") else 999
    if age_days > CONS_CACHE_MAX_AGE_DAYS:
        log(f"tencent board {board_name}: cache stale ({age_days}d)")
        return None
    codes = entry.get("codes") or []
    if not codes:
        return None
    quotes = _tencent_quotes(codes)
    if not quotes:
        log(f"tencent board {board_name}: no live quotes")
        return None
    tot_amt = sum(q["amount_yi"] for q in quotes.values())
    if tot_amt <= 0:
        return None
    board_chg = sum(q["chg"] * q["amount_yi"]
                    for q in quotes.values()) / tot_amt
    top = sorted(quotes.items(), key=lambda kv: kv[1]["amount_yi"],
                 reverse=True)[:3]
    leaders = [{"code": c, "name": q["name"], "chg": round(q["chg"], 2),
                "amount_yi": round(q["amount_yi"], 2)} for c, q in top]
    log(f"tencent board {board_name}: chg={board_chg:+.2f}% "
        f"leaders={leaders} (from {len(quotes)}/{len(codes)} cached cons)")
    return {"board": board_name, "board_chg": round(board_chg, 2),
            "leaders": leaders, "source": "tencent_cached"}


def _latest_holdings():
    files = sorted(
        (f for f in os.listdir(DATA)
         if f.startswith("hold_tracking_") and f.endswith(".json")),
        reverse=True)
    if not files:
        return []
    hold = json.load(open(os.path.join(DATA, files[0]), encoding="utf-8"))
    return [a["code"] for a in hold.get("active", [])]


def _board_names():
    """Eastmoney industry board names (cached to disk for 7 days).

    Board names are needed to resolve a stock's industry to a board.
    The emweb sshy label and the zt-pool industry label can disagree
    (2026-12-09: 003029 is 软件服务 in emweb but 软件开发 in the zt pool),
    so resolve against the real board list instead of trusting either.
    """
    cache = os.path.join(DATA, "board_names.json")
    try:
        d = json.load(open(cache, encoding="utf-8"))
        age = time.time() - os.path.getmtime(cache)
        if age < 7 * 86400 and d.get("names"):
            return d["names"]
    except Exception:
        pass
    _sleep_pace()
    df = _call(ak.stock_board_industry_name_em, "board_names")
    if df is None or not len(df):
        return None
    names = [str(x) for x in df["板块名称"].tolist()]
    try:
        with open(cache, "w", encoding="utf-8") as f:
            json.dump({"names": names}, f, ensure_ascii=False)
    except OSError:
        pass
    return names


def _resolve_board(code, sshy, zt_industry, board_names):
    """Pick the industry board name for a holding.

    Order: (1) emweb sshy exact match; (2) zt/zbgc-pool industry exact
    match; (3) substring match of sshy against board names. Returns the
    board name or None.
    """
    if not board_names:
        return sshy  # no list to check against; let the board call decide
    if sshy and sshy in board_names:
        return sshy
    if zt_industry and zt_industry in board_names:
        log(f"board {code}: sshy={sshy} not a board, using pool industry={zt_industry}")
        return zt_industry
    if sshy:
        for n in board_names:
            if sshy in n or n in sshy:
                log(f"board {code}: sshy={sshy} fuzzy-matched to board={n}")
                return n
    return None


def _emweb_industry(code):
    """Eastmoney F10 industry (sshy) via emweb; returns board name or None."""
    import gzip
    import urllib.request
    market = "SH" if code.startswith("6") else "SZ"
    url = ("https://emweb.securities.eastmoney.com/PC_HSF10/CompanySurvey/"
           f"CompanySurveyAjax?code={market}{code}")
    # Ask for identity encoding: emweb sometimes answers gzip (0x8b) and
    # plain json.load on the raw bytes then dies with UnicodeDecodeError.
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0",
                      "Accept-Encoding": "identity"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            d = json.loads(raw.decode("utf-8"))
        return (d.get("jbzl") or {}).get("sshy") or None
    except Exception as e:  # noqa: BLE001
        log(f"emweb industry {code} failed: {type(e).__name__}: {e}")
        return None


def _vwap(bars):
    amt = sum(float(b["amount"]) for b in bars)
    vol = sum(float(b["volume"]) for b in bars) * 100.0  # 手 -> 股
    return amt / vol if vol > 0 else None


def _tencent_minute(code, arg):
    """Signal-6 minute bars via Tencent (backup when push2 is banned).

    web.ifzq.gtimg.cn minute query returns the latest trading day's
    per-minute cumulative volume (手) and amount (元); verified
    2026-12-12 against Eastmoney for 000158 on 20261211: VWAP
    25.113 vs 25.115. Only used when the returned date == arg, so a
    stale day is never passed off as the target day. Bars are diffs of
    the cumulative series; high/low are the minute price (Tencent has
    no per-minute high/low here). Returns bars list or []."""
    q = ("sh" if code.startswith("6") else "sz") + code
    url = f"https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={q}"
    for attempt in (1, 2):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=30) as r:
                d = json.loads(r.read().decode("utf-8"))
            node = (d.get("data") or {}).get(q) or {}
            inner = node.get("data") or {}
            if str(inner.get("date")) != arg:
                log(f"tencent minute {code}: date {inner.get('date')} "
                    f"!= {arg}; not using")
                return []
            bars, prev_vol, prev_amt = [], 0.0, 0.0
            for line in inner.get("data") or []:
                p = line.split()
                if len(p) < 4 or p[0] > "1500":
                    continue
                price, cum_vol, cum_amt = float(p[1]), float(p[2]), float(p[3])
                bars.append({"t": f"{p[0][:2]}:{p[0][2:]}",
                             "close": price, "high": price, "low": price,
                             "volume": cum_vol - prev_vol,
                             "amount": cum_amt - prev_amt})
                prev_vol, prev_amt = cum_vol, cum_amt
            return bars
        except Exception as e:  # noqa: BLE001
            log(f"tencent minute {code} failed (try {attempt}): "
                f"{type(e).__name__}: {e}")
            if attempt == 1:
                time.sleep(5)
    return []


def main(arg):
    global _PUSH2_BANNED
    if _rate_limited_recently():
        # Do NOT exit: Eastmoney calls are skipped (flag below) but the
        # Tencent board fallback can still fill in board data from cache.
        log("rate-limited within the last 6h; skipping push2, "
            "Tencent fallback still active")
        _PUSH2_BANNED = True
    holdings = _latest_holdings()
    if not holdings:
        log("no holdings found in hold_tracking; nothing to fetch")
        return 1
    log(f"holdings: {holdings}")

    out = {"date": arg, "fetched_at": datetime.now().isoformat(timespec="seconds"),
           "holdings": holdings, "zt_pool": {}, "zbgc_pool": {},
           "minute": {}, "board": {}, "missing": {}, "errors": []}
    missing = out["missing"]

    def mark(code, part):
        missing.setdefault(code, []).append(part)

    # ---- 1. limit-up pools (signal 5) ----
    # Merge with the previous run's file for the same date: a later run
    # that hits the rate limit must NOT clobber good data fetched earlier
    # (2026-12-09: the 2nd run lost 002197/600410 minute bars this way).
    prev = None
    prev_path = os.path.join(DATA, f"exit_signals_{arg}.json")
    if os.path.exists(prev_path):
        try:
            prev = json.load(open(prev_path, encoding="utf-8"))
        except Exception:
            prev = None
    _sleep_pace()
    zt = _call(ak.stock_zt_pool_em, "zt_pool", date=arg)
    if zt is not None and len(zt):
        for _, r in zt.iterrows():
            c = str(r["代码"]).zfill(6)
            if c in holdings:
                out["zt_pool"][c] = {
                    "seal_funds_yi": float(r["封板资金"]) / 1e8,
                    "first_seal": str(r["首次封板时间"]),
                    "last_seal": str(r["最后封板时间"]),
                    "break_times": int(r["炸板次数"]),
                    "boards": int(r["连板数"]),
                    "industry": str(r["所属行业"])}
        log(f"zt_pool rows={len(zt)} holdings_in_pool={list(out['zt_pool'])}")
    else:
        log("zt_pool empty/failed (non-trading day or rate limit)")
        out["errors"].append("zt_pool empty")
    _sleep_pace()
    zbgc = _call(ak.stock_zt_pool_zbgc_em, "zbgc_pool", date=arg)
    if zbgc is not None and len(zbgc):
        for _, r in zbgc.iterrows():
            c = str(r["代码"]).zfill(6)
            if c in holdings:
                out["zbgc_pool"][c] = {
                    "break_times": int(r["炸板次数"]),
                    "amplitude": float(r["振幅"]),
                    "first_seal": str(r["首次封板时间"]),
                    "industry": str(r["所属行业"])}
        log(f"zbgc_pool rows={len(zbgc)} holdings_in_pool={list(out['zbgc_pool'])}")
    else:
        log("zbgc_pool empty/failed")
        out["errors"].append("zbgc_pool empty")

    # ---- 2+3. per holding: minute bars + board ----
    ds = f"{arg[:4]}-{arg[4:6]}-{arg[6:]}"
    for code in holdings:
        # minute bars (signal 6)
        _sleep_pace()
        m = _call(ak.stock_zh_a_hist_min_em, f"minute {code}",
                  symbol=code, period="1", adjust="")
        bars = []
        if m is not None and len(m):
            day = m[m["时间"].astype(str).str.startswith(ds)]
            for _, r in day.iterrows():
                bars.append({"t": str(r["时间"])[11:16],
                             "close": float(r["收盘"]),
                             "high": float(r["最高"]),
                             "low": float(r["最低"]),
                             "volume": float(r["成交量"]),
                             "amount": float(r["成交额"])})
        if bars:
            out["minute"][code] = {
                "bars": bars,
                "vwap": _vwap(bars),
                "day_high": max(b["high"] for b in bars)}
            log(f"minute {code}: {len(bars)} bars vwap={out['minute'][code]['vwap']:.3f}"
                if out["minute"][code]["vwap"] else f"minute {code}: {len(bars)} bars vwap=None")
        else:
            # Eastmoney minute unavailable (banned/no bars): Tencent
            # backup, date-checked inside _tencent_minute.
            tbars = _tencent_minute(code, arg)
            if tbars:
                out["minute"][code] = {
                    "bars": tbars,
                    "vwap": _vwap(tbars),
                    "day_high": max(b["high"] for b in tbars),
                    "source": "tencent_minute"}
                log(f"minute {code}: {len(tbars)} bars via tencent "
                    f"vwap={out['minute'][code]['vwap']:.3f}")
            else:
                mark(code, "minute")
                log(f"minute {code}: NO bars today")
        # board (signal 7)
        sshy = _emweb_industry(code)
        if not sshy:
            mark(code, "board")
            continue
        board_names = _board_names()
        zt_ind = (out["zt_pool"].get(code, {}).get("industry")
                  or out["zbgc_pool"].get(code, {}).get("industry"))
        board_name = _resolve_board(code, sshy, zt_ind, board_names)
        if not board_name:
            mark(code, "board")
            log(f"board {code}: no board name resolved (sshy={sshy})")
            continue
        _sleep_pace()
        spot = _call(ak.stock_board_industry_spot_em, f"board_spot {code}",
                     symbol=board_name)
        board_chg = None
        if spot is not None and len(spot):
            row = spot[spot["item"] == "涨跌幅"]
            if len(row):
                board_chg = float(row.iloc[0]["value"])
        _sleep_pace()
        cons = _call(ak.stock_board_industry_cons_em, f"board_cons {code}",
                     symbol=board_name)
        leaders = []
        if cons is not None and len(cons):
            # Seed the Tencent fallback cache: full constituent list.
            cache = _load_cons_cache()
            cache[board_name] = {
                "date": arg,
                "codes": [str(c).zfill(6) for c in cons["代码"].tolist()],
                "names": {str(r["代码"]).zfill(6): str(r["名称"])
                          for _, r in cons.iterrows()}}
            _save_cons_cache(cache)
            log(f"board cache seeded: {board_name} "
                f"{len(cache[board_name]['codes'])} cons")
            top = cons.sort_values("成交额", ascending=False).head(3)
            for _, r in top.iterrows():
                leaders.append({"code": str(r["代码"]).zfill(6),
                                "name": str(r["名称"]),
                                "chg": float(r["涨跌幅"]),
                                "amount_yi": float(r["成交额"]) / 1e8})
        if board_chg is not None and leaders:
            out["board"][code] = {"board": board_name, "board_chg": board_chg,
                                  "leaders": leaders, "source": "eastmoney"}
            log(f"board {code}: {board_name} {board_chg:+.2f}% leaders={leaders}")
        else:
            # Eastmoney failed (usually the push2 ban): fall back to
            # Tencent with the cached constituent list.
            tb = _tencent_board(board_name)
            if tb is None and zt_ind and zt_ind != board_name:
                tb = _tencent_board(zt_ind)
            if tb is not None:
                out["board"][code] = tb
                log(f"board {code}: Tencent fallback used "
                    f"({tb['board']} {tb['board_chg']:+.2f}%)")
            else:
                mark(code, "board")
                log(f"board {code}: FAILED name={board_name} chg={board_chg} "
                    f"leaders={len(leaders)}")

    if not out["minute"] and not out["board"] and not out["zt_pool"] and not prev:
        log("nothing fetched at all; not writing file")
        return 1
    # Merge: keep the previous run's good data for any part this run missed.
    if prev:
        for sec in ("zt_pool", "zbgc_pool", "minute", "board"):
            for code, val in (prev.get(sec) or {}).items():
                if code not in out[sec]:
                    out[sec][code] = val
                    log(f"kept previous {sec} for {code}")
        # missing[] is recomputed from the merged result below.
        out["missing"] = {}
        for code in holdings:
            miss = []
            if code not in out["minute"]:
                miss.append("minute")
            if code not in out["board"]:
                miss.append("board")
            if miss:
                out["missing"][code] = miss
    tmp = os.path.join(DATA, f".exit_signals_{arg}.json.tmp")
    dst = os.path.join(DATA, f"exit_signals_{arg}.json")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    os.replace(tmp, dst)
    log(f"saved {dst}; missing={missing}")
    return 0


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1].isdigit() \
        else date.today().strftime("%Y%m%d")
    sys.exit(main(arg))
