#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build_app_data.py — 把每日管线产物转成财神指路 APP 的数据文件。

输入（~/workspace/a-share-model/data/，默认取最新有 space_update 的日期）：
  space_update_YYYYMMDD.json  top30/top5/charts/universe/model_note
  board_data_YYYYMMDD.json    （备用：top30/top5；校验用）
  hold_tracking_YYYYMMDD.json active/exited/rule/signal_settlement
  live_accuracy.csv           最近已结算一行的实盘准确率

输出（仓库 github-app/，即未来 caishen-zhilu 仓库根目录）：
  data/app-data.js   APP 页面 <script src> 加载的数据（含全部渲染变量 + 持仓卡片 HTML）
  data/latest.json   同一份 payload 的 JSON 版（供管线/其他消费方读）
  data/YYYYMMDD.json 当日快照（JSON）

字段映射（与财神指路空间内嵌变量一一对应，已用 2026-12-04 快照逐项核对过）：
  CANDIDATES <- space_update.top30: {name, code, prob,
                 six=raw.six_cnt6, flow=round(raw.netflow_ratio*100,1) 收盘强弱估算%,
                 mnet=真主力净流入(亿元, fundflow main_net), ret=ret_oc_pct}
                 （2026-12-15 综合分废除，排序与展示只按模型概率）
  PRICES0    <- {code: [close, 当日涨跌幅%]}；涨跌幅取自 charts 收盘价 c[-1]/c[-2]-1，
                 不在 charts 里（非前 5）的为 null
  INST0      <- {code: raw.on_lhb}（机构席位 0/1）
  CHARTS     <- top5_charts 行式 days 转行（每只自带真实日期；某只缺某日时不崩不串位）
  PICKS      <- space_update.top5 + why 模板（见 why_text()）
  TRACK      <- hold_tracking.active: {code: {entry: entry_close, base: close}}
  持仓卡片 HTML <- hold_tracking.active/exited（与空间卡片同一套 markup）
  accuracy_live <- live_accuracy.csv 最近已结算行（原口径/主口径，均为 1% 档）
  accuracy_backtest <- 常量（v3 样本外实测；模型重新验证后手动改这里）

用法：
  venv/bin/python tools/build_app_data.py [--date YYYYMMDD] [--out DIR]
  默认 --out 为 ../github-app（即本工程下的 github-app/）。
  只写 data/ 三个文件，不动 index.html、models/、code/。
"""
import csv
import json
import math
import os
import re
import sys
from datetime import datetime, timedelta, timezone
import html as _html

HERE = os.path.dirname(os.path.abspath(__file__))
APP_ROOT = os.path.dirname(HERE)            # github-app/（仓库根）
PROJECT = os.path.dirname(APP_ROOT)         # ~/workspace/a-share-model（管线工程）
DATA_DIR = os.path.join(PROJECT, "data")
DEFAULT_OUT = APP_ROOT

SWORD_ROWS = ["主力资金", "机构买入", "控盘", "量价", "趋势", "动量"]
MINUS = "−"  # U+2212，页面负数用的符号（与空间一致）；正数用 ASCII '+'

# 模型样本外准确率: 唯一数据源 data/model_accuracy.json (2026-12-12 改,
# 不再写死常量; 旧 v3 37.89/31.99 写死曾长期显示过期数字)。每日刷新
# 从该文件读, 并与 live_model/meta.json 版本核对, 不一致大声报警。
def _load_backtest():
    p = os.path.join(DATA_DIR, "model_accuracy.json")
    with open(p, encoding="utf-8") as f:
        acc = json.load(f)
    meta_p = os.path.join(DATA_DIR, "live_model", "meta.json")
    try:
        meta = json.load(open(meta_p, encoding="utf-8"))
        if meta.get("version") != acc.get("version"):
            print(f"WARNING model_accuracy version {acc.get('version')} "
                  f"!= live meta {meta.get('version')}; update "
                  f"data/model_accuracy.json", file=sys.stderr)
    except Exception as e:  # noqa: BLE001
        print(f"WARNING cannot check live meta version: {e}",
              file=sys.stderr)
    return {"oc": round(acc["main"] * 100, 2),
            "old": round(acc["orig"] * 100, 2),
            "main2026": round(acc["main2026"] * 100, 2),
            "version": acc["version"],
            "note": f"{acc['version']} 样本外实测"}


BACKTEST = _load_backtest()


def num(v, dp=None):
    """数字归一：round 到 dp 位后，若为整数则输出 int（与空间内嵌格式一致；JS 里 10 与 10.0 等价）。"""
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        return None
    if dp is not None:
        v = round(v, dp)
    return int(v) if float(v) == int(v) else v


SW_KEYS = ["sw1_main_inflow", "sw2_inst_buy", "sw3_ctrl",
           "sw4_volprice", "sw5_ma_bull", "sw6_mom_macd"]


def charts_rows(charts_row):
    """行式 CHARTS：{code: [{d,o,h,l,c,sw,kp,en,ex,nf,zl}, ...]}。
    由 top5_charts_<date>.json 的行式 days 直接转来（每只自带真实日期）：
      d  = 日期 MM-DD；o/h/l/c 保留 2 位；kp = kongpan 保留 2 位；
      nf = main_net_ratio*100 保留 1 位（None 透传）；zl = 1 当且仅当 kp > 0；
      sw 六项 None 按 0 计，en/ex 的 None 按 0 计（与柱状版输出一致）。
    不用 space_update 的柱状 charts：某只缺某交易日时（如 600381 青海春天
    2026-12-07 缺 2026-11-27，全 24 天里只有 23 天），柱状数组比 dates 短
    一位，按下标取会 IndexError（2026-12-08 07:43 实发）；行式自带日期，
    缺哪天就少哪天的行，不会错位、不会崩。"""
    out = {}
    for code, ch in charts_row["codes"].items():
        days = []
        for d in ch["days"]:
            kp = num(d.get("kongpan"), 2)
            mnet = d.get("main_net_ratio")
            days.append({
                "d": fmt_mmdd(d["date"]),
                "o": num(d.get("open"), 2), "h": num(d.get("high"), 2),
                "l": num(d.get("low"), 2), "c": num(d.get("close"), 2),
                "sw": [0 if d.get(k) is None else d.get(k) for k in SW_KEYS],
                "kp": kp,
                "en": 0 if d.get("main_entry_flag") is None else d.get("main_entry_flag"),
                "ex": 0 if d.get("main_exit_flag") is None else d.get("main_exit_flag"),
                "nf": num(mnet * 100, 1) if mnet is not None else None,
                "zl": 1 if (kp is not None and kp > 0) else 0,
            })
        out[code] = days
    return out


def charts_rows_columnar(charts):
    """兜底：top5_charts 文件缺失时，用 space_update 的柱状 charts 转行式。
    只取各数组与 dates 的公共长度，短数组的只出短的行，永不 IndexError。"""
    out = {}
    dates = charts["dates"]
    for code, ch in charts["codes"].items():
        n = min(len(dates), len(ch["kongpan"]), len(ch["o"]), len(ch["c"]))
        days = []
        for i in range(n):
            kp = num(ch["kongpan"][i], 2)
            mnet = ch["mnet"][i]
            days.append({
                "d": fmt_mmdd(dates[i]),
                "o": num(ch["o"][i], 2), "h": num(ch["h"][i], 2),
                "l": num(ch["l"][i], 2), "c": num(ch["c"][i], 2),
                "sw": ch["sw"][i],
                "kp": kp,
                "en": ch["entry"][i], "ex": ch["exit"][i],
                "nf": num(mnet * 100, 1) if mnet is not None else None,
                "zl": 1 if (kp is not None and kp > 0) else 0,
            })
        out[code] = days
    return out


def fmt_signed_pct(v, dp=2, minus=MINUS):
    """带符号的百分数：负用 U+2212，正用 '+'，零不带符号。v 已是百分数值。
    注：空间内 12-02/12-03 的 4 张已卖出卡片里负数是 ASCII '-'（旧版格式），
    生成器统一用当前格式 U+2212（数值相同，仅减号字形不同）。"""
    if v is None:
        return None
    if v > 0:
        return "+%.*f%%" % (dp, v)
    if v < 0:
        return "%s%.*f%%" % (minus, dp, abs(v))
    return "%.*f%%" % (dp, 0.0)


def fmt_date_md(ds):
    """'20261204' 或 '2026-12-04' -> '12 月 4 日'；'2026-12-04' -> '2026 年 12 月 4 日' 是 fmt_date_zh。"""
    ds = ds.replace("-", "")
    return "%d 月 %d 日" % (int(ds[4:6]), int(ds[6:8]))


def fmt_date_zh(ds):
    ds = ds.replace("-", "")
    return "%d 年 %d 月 %d 日" % (int(ds[0:4]), int(ds[4:6]), int(ds[6:8]))


def fmt_mmdd(ds):
    ds = ds.replace("-", "")
    return "%s-%s" % (ds[4:6], ds[6:8])


def sig_class(signal):
    return {"持有": "hold", "观望": "watch", "卖出": "sell"}.get(signal, "watch")


def sig_color(signal):
    return {"持有": "down", "观望": "warn", "卖出": "up"}.get(signal, "warn")


def cum_class(v):
    if v is None:
        return "flat"
    return "up" if v > 0 else ("down" if v < 0 else "flat")


def change_html(change, change_note, date_md, exited=False):
    """信号变化徽标（与空间渲染一致）。"""
    if change:
        spaced = change.replace("→", " → ")
        cls = "chg-good" if change.endswith("持有") else "chg-bad"
        # change_note 里的逗号在徽标里显示为 ·（与空间一致）
        note = (change_note or "").replace(", ", " · ")
        return '<span class="chg-badge %s">%s · %s</span>' % (cls, spaced, note)
    if change_note == "今晚从候选池补进":
        return '<span style="color:var(--ink);font-weight:700;">%s新补进</span>' % date_md
    if exited:
        # 12-02 退出那批 change 没记，空间默认显示“持有 → 卖出”
        return '<span class="chg-badge chg-bad">持有 → 卖出 · 信号转坏 · 立即抛</span>'
    return '<span class="none">—</span>'


def active_card(a, date_md):
    code = a["code"]
    added = " · %s补进" % date_md if a.get("change_note") == "今晚从候选池补进" else ""
    cum = a.get("cum_ret_pct")
    prob_raw = a.get("prob_raw")
    prob_html = "%.1f%%" % (prob_raw * 100) if prob_raw is not None else "未出"
    return (
        '<div class="track-card">\n'
        '  <div class="track-head">\n    <div>\n'
        '      <div class="track-name">%s <span class="track-code num">%s</span></div>\n'
        '      <div class="track-meta">入场日 %s · 已跟 %d 天 · 原始概率（未校准，非55%%达标口径） <span class="num">%s</span>%s</div>\n'
        '    </div>\n'
        '    <span class="sig sig-%s">%s</span>\n'
        '  </div>\n'
        '  <div class="drop-alert num" data-track-badge="%s" hidden></div>\n'
        '  <div class="track-grid">\n'
        '    <div class="track-cell"><div class="l">买入价（%s 收盘）</div><div class="v num">%.2f</div></div>\n'
        '    <div class="track-cell"><div class="l" data-track-plabel="%s">收盘价</div><div class="v num" data-track-price="%s">%.2f</div></div>\n'
        '    <div class="track-cell"><div class="l">累计涨幅（自入场日）</div><div class="v num %s" data-track-cum="%s">%s</div></div>\n'
        '    <div class="track-cell"><div class="l">%s信号</div><div class="v" style="color:var(--%s);">%s</div></div>\n'
        '  </div>\n'
        '  <div class="track-change"><span class="l">信号变化</span>%s</div>\n'
        '  <p class="track-reason"><b>信号原因：</b>%s。</p>\n'
        '</div>'
        % (
            a["name"], code,
            fmt_date_md(a["entry_date"]), a["days_held"], prob_html, added,
            sig_class(a["signal"]), a["signal"],
            code,
            fmt_mmdd(a["entry_date"]), a["entry_close"],
            code, code, a["close"],
            cum_class(cum), code, fmt_signed_pct(cum, 2),
            date_md, sig_color(a["signal"]), a["signal"],
            change_html(a.get("change"), a.get("change_note"), date_md),
            "；".join(a.get("reasons") or []),
        )
    )


def exited_card(e):
    code = e["code"]
    ret = e.get("exit_ret_pct")
    exit_md = fmt_date_md(e["exit_date"])
    return (
        '<div class="track-card">\n'
        '  <div class="track-head">\n    <div>\n'
        '      <div class="track-name">%s <span class="track-code num">%s</span></div>\n'
        '      <div class="track-meta">入场日 %s · %s卖出退出 · 已跟 %d 天</div>\n'
        '    </div>\n'
        '    <span class="sig sig-sell">卖出 · 已退出</span>\n'
        '  </div>\n'
        '  <div class="track-grid">\n'
        '    <div class="track-cell"><div class="l">买入价（%s 收盘）</div><div class="v num">%.2f</div></div>\n'
        '    <div class="track-cell"><div class="l">卖出价（%s 收盘）</div><div class="v num">%.2f</div></div>\n'
        '    <div class="track-cell"><div class="l">累计涨幅（自入场日）</div><div class="v num %s">%s</div></div>\n'
        '    <div class="track-cell"><div class="l">%s信号</div><div class="v" style="color:var(--up);">卖出</div></div>\n'
        '  </div>\n'
        '  <div class="track-change"><span class="l">信号变化</span>%s</div>\n'
        '  <p class="track-reason"><b>卖出原因：</b>%s。%s出现卖出信号已退出，累计 %s。</p>\n'
        '</div>'
        % (
            e["name"], code,
            fmt_date_md(e["entry_date"]), exit_md, e["days_held"],
            fmt_mmdd(e["entry_date"]), e["entry_close"],
            fmt_mmdd(e["exit_date"]), e["exit_close"],
            cum_class(ret), fmt_signed_pct(ret, 2),
            exit_md,
            change_html(e.get("change"), e.get("change_note"), fmt_date_md(e["exit_date"]), exited=True),
            "；".join(e.get("exit_reasons") or []),
            exit_md, fmt_signed_pct(ret, 2),
        )
    )


def main_net_map(su):
    """真主力净流入 {code: 亿元}。优先 fundflow_live 原始 main_net
    (精确符号; analysis 的 main_net_yi 已四舍五入到 0.01 亿,
    +0.0025 亿会变 0.0 丢符号, 2026-12-21 巡检 600719)。
    flow/netflow_ratio 是收盘位置估算, 不是主力净流入, 不得冒充。"""
    out = {}
    iso = su.get("date") or ""
    try:
        import pandas as pd
        f = pd.read_parquet(os.path.join(DATA_DIR, "fundflow_live.parquet"))
        ft = f[f["date"].astype(str) == iso]
        for _, r in ft.iterrows():
            v = r.get("main_net")
            if v is not None and v == v:
                out[str(r["code"]).zfill(6)] = float(v) / 1e8
    except Exception as e:  # noqa: BLE001
        print("WARNING main_net_map fundflow: %r" % e, file=sys.stderr)
    if not out:
        for code, a in (su.get("analysis") or {}).items():
            v = ((a or {}).get("funds") or {}).get("main_net_yi")
            if v is not None:
                out[str(code).zfill(6)] = float(v)
    return out


def why_text(pick, charts, mnet=None):
    """优选推荐的 why 文案（与空间同一套模板；条件分支为合理推断，见 README）。"""
    code = pick["code"]
    raw = pick["raw"]
    ch = charts["codes"][code]
    lit = [SWORD_ROWS[i] for i, v in enumerate(ch["sw"][-1]) if v]
    if mnet is not None:
        flow_str = "主力资金净流向 <b>%s亿</b>" % (
            ("%+.2f" % mnet).replace("-", MINUS))
    else:
        flow_str = "收盘强弱估算 <b>%s</b>（非主力净流入）" % (
            fmt_signed_pct(raw["netflow_ratio"] * 100, 1))
    lhb = "、上了龙虎榜" if raw.get("on_lhb") else ""
    bulls = [n for n, f in (("均线", raw.get("ma_bull")), ("MACD", raw.get("macd_bull")), ("BBI", raw.get("bbi_bull"))) if f]
    if len(bulls) == 3:
        bull_str = "均线、MACD、BBI <b>三多头</b>全齐"
    elif bulls:
        bull_str = "、".join(bulls) + "多头"
    else:
        bull_str = "均线、MACD、BBI 均未走多"
    prob = pick["prob"]
    if prob is None:
        prob_str = "未出"
        reach = "模型概率未出"
    else:
        prob_str = "%.1f%%" % (prob * 100)
        reach = "已达 55% 达标线" if prob >= 0.55 else "未达 55% 达标线"
    return (
        "六剑亮红 <b>%d 个</b>（%s），%s%s、近 14 日涨停 %d 次，%s；"
        "机构控盘度 %.2f，股价近 24 日从 %s 元涨到 %s 元。模型概率 %s，%s。"
        % (
            raw["six_cnt6"], "、".join(lit), flow_str, lhb, raw["lu_cnt14"], bull_str,
            ch["kongpan"][-1], ch["c"][0], ch["c"][-1], prob_str, reach,
        )
    )


def pick_note(pick, candidates):
    """卡头文案: 本期模型概率 Y%（2026-12-15 综合分废除，只留概率）。"""
    prob = pick.get("prob")
    prob_str = "%.1f%%" % (prob * 100) if prob is not None else "未出"
    return "本期模型概率 %s" % prob_str


def pick_point_news(su, top5, iso):
    """前5看点/公司大事件当日现算（2026-12-15 巡检：picks 缺 point/news
    整块不显示）。看点=analysis 六剑摘要+三线位置；大事件=notices_live
    公告（不晚于当日、每只最近2条、带日期）。查不到整段为空，页面隐藏，
    绝不拿旧期公告冒充本期。"""
    news_by = {}
    try:
        import pandas as pd
        df = pd.read_parquet(os.path.join(DATA_DIR, "notices_live.parquet"))
        codes = {p["code"] for p in top5}
        df = df[df["代码"].astype(str).str.zfill(6).isin(codes)]
        df = df[df["公告日期"].astype(str) <= iso]
        df = df.sort_values("公告日期", ascending=False)
        for _, r in df.iterrows():
            code = str(r["代码"]).zfill(6)
            lst = news_by.setdefault(code, [])
            if len(lst) >= 2:
                continue
            title = _html.escape(str(r["公告标题"]), quote=False)
            lst.append("<b>%s</b> %s（%s）" % (
                str(r["公告日期"])[5:], title,
                _html.escape(str(r.get("公告类型") or "公告"), quote=False)))
    except Exception as e:  # noqa: BLE001
        print("WARNING pick news: %r" % e, file=sys.stderr)
    out = {}
    for p in top5:
        a = (su.get("analysis") or {}).get(p["code"]) or {}
        parts = []
        if a.get("six_summary"):
            parts.append(_html.escape(a["six_summary"], quote=False))
        lines = a.get("lines") or {}
        lp = []
        for key, label in (("pressure", "压力"), ("cost", "成本线"),
                           ("support", "支撑")):
            v = lines.get(key) or {}
            if v.get("price") is not None:
                lp.append("%s%.2f元" % (label, v["price"]))
        if lp:
            parts.append("、".join(lp) + "。")
        funds = a.get("funds") or {}
        if funds.get("main_net_yi") is not None:
            parts.append("主力资金今日净流向%s。" % (
                ("%+.2f亿" % funds["main_net_yi"]).replace("-", MINUS)))
        out[p["code"]] = {"point": "".join(parts),
                          "news": news_by.get(p["code"], [])}
    return out


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def sanitize(obj):
    """NaN/Infinity -> None（JSON null），递归。2026-12-15：空间
    PRICES0 缺失值写成 Python None 进 JS，页签全点不动；生成内容
    必须 JS 安全，缺失一律 null。"""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: sanitize(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize(v) for v in obj]
    return obj


def assert_js_safe(text, label):
    """断言序列化文本没有裸 None/NaN/Infinity（字符串内容除外）。"""
    stripped = re.sub(r'"(?:\\.|[^"\\])*"', '""', text)
    bad = re.findall(r"(?<![A-Za-z0-9_$])(?:None|NaN|Infinity)(?![A-Za-z0-9_$])",
                     stripped)
    if bad:
        raise SystemExit("build_app_data failed: %s 含裸 %s，缺失值必须写 null"
                         % (label, bad[:5]))


def board_change(date, top5, su):
    """新进/掉出前5：优先用 space_update 产出的 board_change；
    旧数据没有时与上一期 space_update 的 top5 自动对比。
    查不到上一期返回 None，页面整段隐藏，禁止写死/沿用旧文案
    （2026-12-15：12-11 文案挂在 12-14 名单上、上下对不上）。"""
    if su.get("board_change") is not None:
        return su["board_change"]
    dates = sorted(
        f[13:21] for f in os.listdir(DATA_DIR)
        if f.startswith("space_update_") and f.endswith(".json")
        and f[13:21].isdigit() and f[13:21] < date)
    if not dates:
        return None
    try:
        prev_su = load_json(os.path.join(
            DATA_DIR, "space_update_%s.json" % dates[-1]))
        prev = [{"code": str(r["code"]).zfill(6), "name": r.get("name", "")}
                for r in prev_su.get("top5") or [] if r.get("code")]
    except Exception:
        return None
    if not prev:
        return None
    cur = [{"code": str(r["code"]).zfill(6), "name": r.get("name", "")}
           for r in top5 if r.get("code")]
    prev_codes = {r["code"] for r in prev}
    cur_codes = {r["code"] for r in cur}
    p = dates[-1]
    return {
        "prev_date": "%s-%s-%s" % (p[:4], p[4:6], p[6:]),
        "new_top5": [r for r in cur if r["code"] not in prev_codes],
        "dropped_top5": [r for r in prev if r["code"] not in cur_codes],
    }


def latest_accuracy():
    """live_accuracy.csv 最近已结算一行（按 settle_date 取最大）。"""
    path = os.path.join(DATA_DIR, "live_accuracy.csv")
    best = None
    with open(path, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            if best is None or row["settle_date"] > best["settle_date"]:
                best = row
    return {
        "signal_date": best["signal_date"],
        "settle_date": best["settle_date"],
        "n": int(best["n_picks"]),
        "old": float(best["hit_old_1pct"]),
        "oc": float(best["hit_oc_1pct"]),
        "base_old": float(best["base_old_1pct"]),
        "base_oc": float(best["base_oc_1pct"]),
    }


def live_max_prob(date):
    """live_picks_YYYYMMDD.csv 里模型概率的最大值；文件缺失返回 None。"""
    path = os.path.join(DATA_DIR, "live_picks_%s.csv" % date)
    if not os.path.exists(path):
        return None
    best = None
    with open(path, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            try:
                p = float(row.get("prob") or 0)
            except (TypeError, ValueError):
                continue
            if best is None or p > best:
                best = p
    return best


def static_blocks(su, top30, top5, ht, acc_live, date_md, date_zh, mnet_map=None):
    """静态写死块当日现算（2026-12-15 用户：本期文案必须跟最新数据走）。
    查不到的字段整段省略/隐藏，绝不留旧文字。"""
    funnel = su.get("funnel") or {}
    buyable = funnel.get("after_limit_up", su.get("universe"))
    excluded = funnel.get("excluded_limit_up")
    total = funnel.get("universe", su.get("universe_total"))
    top1 = top30[0] if top30 else {}
    lhb_n = sum(1 for t in top30 if t["raw"].get("on_lhb"))
    # 主力净流入为正只数按真主力 main_net 数, 不按收盘强弱估算
    # netflow_ratio 数 (2026-12-21 巡检: 估算口径 6 只, 真主力 10 只)。
    mnet_map = mnet_map or {}
    flow_vals = [mnet_map.get(t["code"]) for t in top30]
    flow_known = [v for v in flow_vals if v is not None]
    flow_pos = sum(1 for v in flow_known if v > 0)
    six = [t["raw"].get("six_cnt6") or 0 for t in top30]
    from collections import Counter
    six_c = Counter(six); six_max = max(six) if six else 0
    ma_n = sum(1 for t in top30 if t["raw"].get("ma_bull"))
    def nfmt(v): return f"{int(v):,}" if v is not None else "—"
    news = [f"<li><b>最新一期（{date_md}）：</b>模型概率最高的是{top1.get('name','')}；"
            f"{len(top30)}&nbsp;只里 {lhb_n}&nbsp;只上了龙虎榜"
            + (f"，主力资金净流入为正 {flow_pos}&nbsp;只" if flow_known else "，主力资金数据未到、待接入")
            + f"。可买 {nfmt(buyable)}&nbsp;只"
            + (f"（本期已去掉当日涨停的 {excluded}&nbsp;只）" if excluded is not None else "")
            + "，只留能买得进去的。</li>"]
    if acc_live:
        sd = fmt_date_md(str(acc_live.get("signal_date","")))
        news.append(f"<li><b>上期结算（{sd}名单）：</b>涨 ≥1% 原口径 "
                    f"<b>{round(acc_live['old']*acc_live['n'])}/{acc_live['n']}</b>（{acc_live['old']*100:.0f}%）、"
                    f"新口径 <b>{round(acc_live['oc']*acc_live['n'])}/{acc_live['n']}</b>（{acc_live['oc']*100:.0f}%）。"
                    f"本期这 {len(top30)}&nbsp;只按次日开盘买、收盘结算，涨幅达到 1% 以上才算命中；"
                    "结果待下一交易日收盘后出。</li>")
    temp = (
      f'<div class="temp"><div class="n num">{"%d / %d" % (flow_pos, len(top30)) if flow_known else "待接入"}</div>'
      f'<div class="l">主力资金<b>净流入为正</b>的只数——{date_md}候选股</div></div>'
      f'<div class="temp"><div class="n red num">{lhb_n} / {len(top30)}</div>'
      f'<div class="l"><b>上了龙虎榜</b>的只数——有龙虎榜记录；均线多头 {ma_n}&nbsp;只</div></div>'
      f'<div class="temp"><div class="n num">{six_c.get(6,0)} / {len(top30)}</div>'
      f'<div class="l"><b>六剑全红</b>的只数——' +
      "、".join(f"{k} 红 {six_c[k]}&nbsp;只" for k in sorted(six_c, reverse=True)) +
      f"，最高 {six_max} 红</div></div>")
    alert = (f"<b>先说清：</b>这一期模型概率最高的是{top1.get('name','')}，"
             f"六剑最多 {six_max} 红、候选股里 {lhb_n}&nbsp;只上了龙虎榜，且已去掉当日涨停的股票；"
             "这 5&nbsp;只是按模型概率排的「相对最好」。")
    lead = (f"最新一期是 <b data-date-zh>{date_zh}</b>（{date_md}收盘后算出）。从沪深主板全部股票里，"
            f"先过基础筛选，再按模型概率排序，概率最高的前 {len(top30)}&nbsp;只放在一起，称之为「候选股」。"
            f"可买 {nfmt(buyable)}&nbsp;只"
            + (f"（本期已先去掉当日涨停的 {excluded}&nbsp;只）" if excluded is not None else "")
            + "，只留能买得进去的。达标标准只有一个：<b>选出的股票次日涨幅 ≥1%</b>。")
    cand_note = (f"上面是优选前五，这里接着第 6–30 名；候选股共 {len(top30)}&nbsp;只"
                 f"（{date_md}模型概率前 {len(top30)}，可买 {nfmt(buyable)}&nbsp;只"
                 + (f"，已去掉当日涨停的 {excluded}&nbsp;只" if excluded is not None else "")
                 + f"）。「收盘价」下方小字是当日涨跌幅；兜底值是 {date_md}收盘价与当日涨跌幅，等实时行情覆盖。"
                 "「模型概率」是模型给的次日涨 ≥1% 校准概率。")
    active_n = len(ht.get("active") or [])
    exit_intro = (f"<b>资金撤退预警</b>（{date_zh} · 在跟 {active_n}&nbsp;只）：每只股票的预警就放在它自己的"
                  "持仓跟踪卡下面，不用往下找；撤退总评级与持仓信号已联动，纪律以持仓信号为准。"
                  "点预警卡的标题行，打开它的个股分析详情页。")
    return {"news": "".join(news), "temp": temp, "alert": alert, "lead": lead,
            "cand_note": cand_note, "exit_intro": exit_intro,
            "summary_line": f"一句话：这一期<b style=\"color:var(--ink);\">已剔除涨停股</b>，名单以能买得进去为准；{lhb_n}&nbsp;只上龙虎榜，六剑最高 {six_max} 红，主力资金净流入为正 {flow_pos}&nbsp;只；名单按模型概率排。名单照出、只做<span class=\"nb\">模拟</span>，等次日结算验证。",
            "funnel": {"universe": total, "excluded": excluded,
                       "after": buyable, "candidate": len(top30), "top5": len(top5)}}



# ================= 全板块当日数据（2026-12-15 用户截图立规） =================
# 今日强势/打新日历/大盘/人工模拟名单/个股分析/战绩/撤退预警此前是
# index.html 里的 12-11 静态快照，管线从不更新（今日强势停 12-11 被
# 用户截图指出）。现全部由本脚本按当日数据现算进 app-data：
#   本地采集：日线 daily_bars_live（涨幅榜/涨跌家数）、资金流
#     fundflow_live（主力流入，沪深主板口径）、龙虎榜 lhb_seats_live
#     （机构净买入）、space_update.analysis/sim_universe（分析/模拟）、
#     board_data 历史 + live_accuracy/hold_signal_accuracy（战绩）。
#   外部源（抓一次缓存 data/hot_ipo_cache_<日>.json，当日才抓）：
#     东财概念板块/涨停跌停炸板池/指数日线（akshare）、巨潮新股日历。
#   任一源失败：该块标 pending 并在页面明示「待同步」，绝不静默旧数据；
#   verify_chain 对 pending/旧日期 FAIL 报警。
CST = timezone(timedelta(hours=8))


def _esc(v):
    return _html.escape(str(v if v is not None else ""), quote=True)


def _f(v, dp=2):
    if v is None:
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return round(v, dp) if math.isfinite(v) else None


def _signed(v, dp=2, suffix="%"):
    v = _f(v, dp)
    if v is None:
        return "暂无"
    return ("%+.*f" % (dp, v)).replace("-", MINUS) + suffix


def _prev_board(date):
    dates = sorted(f[11:19] for f in os.listdir(DATA_DIR)
                   if f.startswith("board_data_") and f.endswith(".json")
                   and f[11:19].isdigit() and f[11:19] < date)
    if not dates:
        return None, None
    try:
        return dates[-1], load_json(os.path.join(
            DATA_DIR, "board_data_%s.json" % dates[-1]))
    except Exception:
        return dates[-1], None


def _board_top30(bd):
    if not bd:
        return []
    return bd.get("top30") or bd.get("top30_by_composite") or []


def _fetch_external(date, iso):
    """概念/三池/新股/指数：缓存优先，当日缺哪块抓哪块，失败记 errors。"""
    cache_p = os.path.join(DATA_DIR, "hot_ipo_cache_%s.json" % date)
    cache = {}
    if os.path.exists(cache_p):
        try:
            cache = load_json(cache_p)
        except Exception:
            cache = {}
    cache.setdefault("date", date)
    cache.setdefault("errors", {})
    today = datetime.now(CST).strftime("%Y%m%d")
    if date != today and os.environ.get("CAISHEN_FETCH_HOT") != "1":
        return cache
    need = [k for k in ("concept", "pools", "ipo", "index")
            if not cache.get(k)]
    if not need:
        return cache
    try:
        import akshare as ak
    except Exception as e:  # noqa: BLE001
        cache["errors"]["akshare"] = repr(e)[:200]
        return cache
    import signal as _signal

    def _push2_limited():
        # 东财 push2 限流标记 45 分钟内不再撞主路（重试延长封禁），直走备用源。
        for fn in (".push2_ratelimited", ".exit_signals_ratelimited"):
            p = os.path.join(DATA_DIR, fn)
            try:
                if datetime.now(CST).timestamp() - os.path.getmtime(p) < 2700:
                    return True
            except OSError:
                pass
        return False

    def _alarm(signum, frame):
        raise TimeoutError("external fetch timeout")

    def run(part, fn, timeout=150):
        if part not in need:
            return
        old = _signal.signal(_signal.SIGALRM, _alarm)
        _signal.alarm(timeout)
        try:
            cache[part] = fn()
            cache["errors"].pop(part, None)
        except Exception as e:  # noqa: BLE001
            cache["errors"][part] = repr(e)[:300]
            print("WARNING hot/ipo fetch %s failed: %r" % (part, e),
                  file=sys.stderr)
        finally:
            _signal.alarm(0)
            _signal.signal(_signal.SIGALRM, old)

    def fetch_concept():
        # 主源东财概念板块；限流/502 立即切同花顺概念资金流（同口径：
        # 概念名/涨跌幅/领涨股/领涨涨跌幅，2026-12-16 东财限流时落地）。
        try:
            if _push2_limited():
                raise RuntimeError("push2 rate-limited marker fresh")
            df = ak.stock_board_concept_name_em()
            rows = []
            for _, r in df.head(10).iterrows():
                rows.append({"name": str(r["板块名称"]),
                             "pct": _f(r["涨跌幅"]),
                             "leader": str(r["领涨股票"]),
                             "leader_pct": _f(r["领涨股票-涨跌幅"]),
                             "leader_code": str(r["领涨股票-代码"]).zfill(6)})
            if len(rows) < 10:
                raise ValueError("concept rows %d" % len(rows))
            cache["concept_source"] = "eastmoney"
            return rows
        except Exception as e:  # noqa: BLE001
            print("WARNING concept eastmoney failed, fallback ths: %r" % e,
                  file=sys.stderr)
        df = ak.stock_fund_flow_concept_ths(symbol="即时")
        df = df.sort_values("行业-涨跌幅", ascending=False)
        rows = []
        for _, r in df.head(10).iterrows():
            rows.append({"name": str(r["行业"]),
                         "pct": _f(r["行业-涨跌幅"]),
                         "leader": str(r["领涨股"]),
                         "leader_pct": _f(r["领涨股-涨跌幅"]),
                         "leader_code": ""})
        if len(rows) < 10 or any(r["pct"] is None for r in rows):
            raise ValueError("concept ths rows %d" % len(rows))
        cache["concept_source"] = "ths_fallback"
        return rows

    def fetch_pools():
        zt = ak.stock_zt_pool_em(date=date)
        dt = ak.stock_zt_pool_dtgc_em(date=date)
        zb = ak.stock_zt_pool_zbgc_em(date=date)
        return {"zt_codes": [str(c).zfill(6) for c in zt["代码"]],
                "zt_n": int(len(zt)), "dt_n": int(len(dt)),
                "zbgc_n": int(len(zb))}

    def fetch_ipo():
        df = ak.stock_new_ipo_cninfo()
        rows = []
        for _, r in df.iterrows():
            def dstr(v):
                s = str(v)[:10]
                return s if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s) else None
            rows.append({
                "code": str(r["证劵代码"]).zfill(6),
                "name": str(r["证券简称"]),
                "list_date": dstr(r["上市日期"]),
                "apply_date": dstr(r["申购日期"]),
                "price": _f(r["发行价"]),
                "pe": _f(r["发行市盈率"]),
                "lottery_date": dstr(r["摇号结果公告日"]),
                "limit_wan": _f(r["网上申购上限"]),
            })
        if not rows:
            raise ValueError("ipo empty")
        return rows

    def fetch_index():
        # 主源东财指数日线；限流立即切新浪指数日线（同口径收盘序列，
        # 2026-12-16 东财限流时落地），末根必须为当日否则判失败不冒充。
        try:
            if _push2_limited():
                raise RuntimeError("push2 rate-limited marker fresh")
            out = {}
            for sym in ("sh000001", "sz399001"):
                df = ak.index_zh_daily_em(symbol=sym)
                out[sym] = [[str(r["date"])[:10], _f(r["close"])]
                            for _, r in df.tail(80).iterrows()]
            if any(not v or v[-1][0] != iso for v in out.values()):
                raise ValueError("index eastmoney stale")
            cache["index_source"] = "eastmoney"
            return out
        except Exception as e:  # noqa: BLE001
            print("WARNING index eastmoney failed, fallback sina: %r" % e,
                  file=sys.stderr)
        out = {}
        for sym in ("sh000001", "sz399001"):
            df = ak.index_zh_daily_sina(symbol=sym)
            out[sym] = [[str(r["date"])[:10], _f(r["close"])]
                        for _, r in df.tail(80).iterrows()]
        # 新浪某指数当日根滞后（2026-12-17 深证停在昨日）时，用腾讯
        # qt.gtimg.cn 当日行情补当日收盘：须时间戳为当日、昨收与新浪
        # 末根对得上，才许补，不编数。
        supplemented = False
        for sym, v in out.items():
            if v and v[-1][0] == iso and v[-1][1] is not None:
                continue
            import requests as _rq
            price = prev = None
            stamp = ""
            try:
                txt = _rq.get("https://qt.gtimg.cn/q=" + sym,
                              timeout=10).text
                parts = txt.split('"')[1].split("~")
                price, prev = _f(parts[3]), _f(parts[4])
                stamp = next((p for p in parts
                              if len(p) == 14 and p.isdigit()), "")
            except Exception as _te:  # noqa: BLE001
                # 腾讯超时切东财 push2his 指数日线（与 push2 限流
                # 不同主机，2026-12-23 实测通）：当日根收盘+昨根
                # 与新浪末根对得上才许补。
                print("WARNING index tencent supplement failed %s: %r; "
                      "try push2his" % (sym, _te), file=sys.stderr)
                _secid = "1.000001" if sym == "sh000001" else "0.399001"
                try:
                    _j = _rq.get(
                        "https://push2his.eastmoney.com/api/qt/stock/"
                        "kline/get?secid=%s&fields1=f1&fields2=f51,f53"
                        "&klt=101&fqt=0&beg=%s&end=%s"
                        % (_secid, iso.replace("-", ""),
                           iso.replace("-", "")), timeout=10).json()
                    _kl = ((_j.get("data") or {}).get("klines") or [])
                    if _kl:
                        _d, _c = _kl[-1].split(",")[:2]
                        if _d == iso:
                            price, stamp = _f(_c), iso.replace("-", "")
                            prev = v[-1][1] if v else None
                except Exception as _pe:  # noqa: BLE001
                    # push2his 也不通（2026-12-28 代理断开）→ 新浪
                    # hq 行情补当日收盘：日期须为当日、昨收须与新浪
                    # 日线末根对得上（下方统一校验），才许补。
                    print("WARNING index push2his supplement failed "
                          "%s: %r; try sina hq" % (sym, _pe),
                          file=sys.stderr)
                    _txt = _rq.get(
                        "https://hq.sinajs.cn/list=" + sym, timeout=10,
                        headers={"Referer":
                                 "https://finance.sina.com.cn"}).text
                    _p = _txt.split('"')[1].split(",")
                    # 名称,今开,昨收,现价(收盘),最高,最低,...,日期,时间
                    prev, price = _f(_p[2]), _f(_p[3])
                    stamp = _p[-3].replace("-", "")
            if (stamp[:8] != iso.replace("-", "") or price is None
                    or not v or prev is None
                    or abs(prev - (v[-1][1] or 0)) > 0.11):
                raise ValueError("index sina stale, tencent supplement "
                                 "rejected: %s stamp=%s price=%s prev=%s "
                                 "sina_last=%s"
                                 % (sym, stamp, price, prev,
                                    v[-1] if v else None))
            v.append([iso, price])
            supplemented = True
        if any(not v or v[-1][0] != iso or v[-1][1] is None
               for v in out.values()):
            raise ValueError("index sina stale: %s"
                             % {k: (v[-1] if v else None)
                                for k, v in out.items()})
        cache["index_source"] = ("sina_tencent_fallback" if supplemented
                                 else "sina_fallback")
        return out

    run("concept", fetch_concept)
    run("pools", fetch_pools)
    run("ipo", fetch_ipo)
    run("index", fetch_index)
    cache["fetched_at"] = datetime.now(CST).isoformat(timespec="seconds")
    try:
        tmp = cache_p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False)
        os.replace(tmp, cache_p)
    except OSError as e:
        print("WARNING hot/ipo cache write failed: %r" % e, file=sys.stderr)
    return cache


def _name_map(su):
    names = {r["code"]: r["name"] for r in su.get("sim_universe") or []}
    try:
        import pandas as pd
        for fn, cc, nc in (("notices_live.parquet", "代码", "名称"),
                           ("holders_live.parquet", "证券代码", "证券简称")):
            p = os.path.join(DATA_DIR, fn)
            if not os.path.exists(p):
                continue
            df = pd.read_parquet(p, columns=[cc, nc])
            for c, n in zip(df[cc].astype(str).str.zfill(6),
                            df[nc].astype(str)):
                names.setdefault(c, n)
    except Exception as e:  # noqa: BLE001
        print("WARNING name map: %r" % e, file=sys.stderr)
    return names


def _local_market(date, iso, su, names, pools):
    """涨幅榜/主力流入/机构净买入/涨跌家数：本地当日采集，日期不对就 pending。"""
    out = {"pending": []}
    try:
        import pandas as pd
    except Exception as e:  # noqa: BLE001
        print("WARNING pandas: %r" % e, file=sys.stderr)
        out["pending"].append("本地数据读取未到")
        return out
    # 日线：全市场 5222 只
    try:
        d = pd.read_parquet(os.path.join(DATA_DIR, "daily_bars_live.parquet"))
        t = d[d["date"].astype(str) == iso].copy()
        if len(t) < 4000:
            raise ValueError("daily %s rows=%d" % (iso, len(t)))
        pct = pd.to_numeric(t["pct_chg"], errors="coerce")
        out["breadth"] = {"up": int((pct > 0).sum()),
                          "down": int((pct < 0).sum()),
                          "flat": int((pct == 0).sum()),
                          "total": int(len(t))}
        zt_codes = set((pools or {}).get("zt_codes") or [])
        if not zt_codes:
            bd = load_json(os.path.join(DATA_DIR,
                                        "board_data_%s.json" % date))
            zt_codes = set(bd.get("excluded_limit_up_codes") or [])
            out["pending"].append("涨停池源失败，涨幅榜按主板涨停剔除")
        t = t[~t["code"].astype(str).str.zfill(6).isin(zt_codes)]
        t = t.sort_values("pct_chg", ascending=False).head(20)
        out["gainers"] = [{
            "code": str(r["code"]).zfill(6),
            "name": names.get(str(r["code"]).zfill(6),
                              str(r["code"]).zfill(6)),
            "close": _f(r["close"]), "pct": _f(r["pct_chg"])}
            for _, r in t.iterrows()]
        out["zt_excluded_n"] = len(zt_codes)
        out["_daily"] = d  # 战绩结算复用，组装后删除
    except Exception as e:  # noqa: BLE001
        print("WARNING daily: %r" % e, file=sys.stderr)
        out["pending"].append("涨幅榜/涨跌家数源未到（当日日线未齐）")
    # 资金流：沪深主板口径（fundflow_live 只采主板，页面明示）
    try:
        f = pd.read_parquet(os.path.join(DATA_DIR, "fundflow_live.parquet"))
        ft = f[f["date"].astype(str) == iso].copy()
        ft = ft[pd.to_numeric(ft["main_net"], errors="coerce").notna()]
        if len(ft) < 2000:
            raise ValueError("fundflow %s rows=%d" % (iso, len(ft)))
        ft = ft.sort_values("main_net", ascending=False).head(20)
        out["inflow"] = [{
            "code": str(r["code"]).zfill(6),
            "name": names.get(str(r["code"]).zfill(6),
                              str(r["code"]).zfill(6)),
            "main_net_yi": _f(float(r["main_net"]) / 1e8)}
            for _, r in ft.iterrows()]
    except Exception as e:  # noqa: BLE001
        print("WARNING fundflow: %r" % e, file=sys.stderr)
        out["pending"].append("主力流入源未到（当日资金流未齐，补齐后自动更新）")
    # 龙虎榜机构专用席位净买入
    try:
        lh = pd.read_parquet(os.path.join(DATA_DIR,
                                          "lhb_seats_live.parquet"))
        lt = lh[lh["trade_date"].astype(str) == iso]
        lt = lt[lt["OPERATEDEPT_NAME"].astype(str).str.contains("机构专用")]
        if lt.empty:
            raise ValueError("lhb inst %s empty" % iso)
        # 同一席位按多个上榜原因各记一份、买卖两侧亦重复，先按
        # (股,席位,买,卖) 去重再按股汇总（2026-12-18 巡检：荣联
        # 科技同一机构净买入重复占机构榜第5、6名；与
        # build_stock_analysis 的去重口径一致）。
        lt = lt.assign(code=lt["code"].astype(str).str.zfill(6))
        lt = lt.drop_duplicates(["code", "OPERATEDEPT_NAME", "BUY", "SELL"])
        g = (lt.groupby("code")["NET"].sum().reset_index()
             .sort_values("NET", ascending=False))
        out["inst"] = [{
            "code": r["code"], "name": names.get(r["code"], r["code"]),
            "net_yi": _f(float(r["NET"]) / 1e8)}
            for _, r in g.head(10).iterrows() if float(r["NET"]) > 0]
    except Exception as e:  # noqa: BLE001
        print("WARNING lhb inst: %r" % e, file=sys.stderr)
        out["pending"].append("机构净买入源未到（当日龙虎榜未齐）")
    return out


def _rank_list(rows, val_fn, extra_fn=None):
    lis = []
    for i, r in enumerate(rows, 1):
        extra = ('<span class="rank-extra num">%s</span>' % extra_fn(r)
                 if extra_fn else "")
        lis.append(
            '<li><span class="rank-no num">%d</span>'
            '<span class="rank-name">%s</span>'
            '<span class="rank-val up num">%s</span>%s</li>'
            % (i, r["_name_html"], val_fn(r), extra))
    return '<ol class="rank-list">%s</ol>' % "".join(lis)


def _stock_name_html(r):
    return ('<button type="button" class="stock-open rank-stock-btn" '
            'data-analysis-code="%s" title="打开%s深度分析">%s '
            '<span class="dim num">%s</span></button>'
            % (_esc(r["code"]), _esc(r["name"]), _esc(r["name"]),
               _esc(r["code"])))


def hot_html(hot, date_md):
    """今日强势整块（与旧静态版式一致，只换当日数据）。"""
    pend = hot.get("pending") or []
    head = '<h2 id="b5-h">今日强势 <span class="sub">%s</span></h2>' % (
        date_md.replace(" ", ""))
    if pend:
        head += ('<p class="list-note">部分数据待同步（%s），'
                 '下面只显示已到的当日数据，不拿旧日期冒充。</p>'
                 % _esc("；".join(pend)))
    parts = [head]
    concept = hot.get("concept") or []
    if concept:
        rows = [dict(r, _name_html=_esc(r["name"])) for r in concept]
        parts.append('<div class="card"><h3>热门概念 · 前10</h3>%s</div>'
                     % _rank_list(rows, lambda r: _signed(r["pct"]),
                                  lambda r: "领涨 %s %s" % (
                                      _esc(r["leader"]),
                                      _signed(r["leader_pct"]))))
    gainers = hot.get("gainers") or []
    if gainers:
        rows = [dict(r, _name_html=_stock_name_html(r)) for r in gainers]
        parts.append(
            '<div class="card"><h3>涨幅榜 · 前20</h3>'
            '<p style="font-size:13px;color:var(--ink-3);margin:-4px 0 6px;">'
            '剔除东财涨停池%s只后的涨幅前20（全市场日线）</p>%s</div>'
            % (hot.get("zt_excluded_n", "—"),
               _rank_list(rows, lambda r: "%.2f元 %s" % (
                   r["close"] or 0, _signed(r["pct"])))))
    inflow = hot.get("inflow") or []
    if inflow:
        rows = [dict(r, _name_html=_stock_name_html(r)) for r in inflow]
        parts.append(
            '<div class="card"><h3>主力流入 · 前20（主力净流入）</h3>'
            '<p style="font-size:13px;color:var(--ink-3);margin:-4px 0 6px;">'
            '沪深主板资金流口径（本地采集范围）</p>%s</div>'
            % _rank_list(rows, lambda r: _signed(r["main_net_yi"],
                                                 suffix="亿")))
    pools = hot.get("pools") or {}
    if pools:
        parts.append(
            '<div class="card"><h3>风险面</h3><p style="font-size:14px;'
            'color:var(--ink-2);margin:0;">今日跌停 <b class="num">%s</b> '
            '家（封死跌停，东财跌停池），炸板 <b class="num">%s</b> '
            '家（东财炸板池），涨停 <b class="num">%s</b> 家（东财涨停池）。'
            '</p></div>' % (pools.get("dt_n", "—"), pools.get("zbgc_n", "—"),
                            pools.get("zt_n", "—")))
    inst = hot.get("inst") or []
    if inst:
        rows = [dict(r, _name_html=_stock_name_html(r)) for r in inst]
        parts.append(
            '<div class="card"><h3>机构净买入 · 前10'
            '（龙虎榜机构专用席位净买入）</h3>%s</div>'
            % _rank_list(rows, lambda r: _signed(r["net_yi"], suffix="亿")))
    if len(parts) == 1:
        parts.append('<div class="card"><p style="font-size:14px;'
                     'color:var(--ink-2);margin:0;">今日强势数据待同步，'
                     '数据源未到，不显示旧日期数据。</p></div>')
    return "\n        ".join(parts)


def _ipo_board(code):
    if code.startswith("688"):
        return "科创板"
    if code.startswith("30"):
        return "创业板注册制"
    if code.startswith(("920", "8", "4")):
        return "北交所"
    return "深交所其他" if code.startswith(("0", "3")) else "上交所主板"


def _ipo_item(r, date_key, date_label):
    apply_code = ("787" + r["code"][3:]) if r["code"].startswith("688") \
        else r["code"]
    price = ("%.2f元" % r["price"]) if r.get("price") is not None else "暂无"
    pe = ("%.2f" % r["pe"]) if r.get("pe") is not None else "暂无"
    limit = ("%.2f万股" % r["limit_wan"]) \
        if r.get("limit_wan") is not None else "暂无"
    lottery = r.get("lottery_date") or "暂无"
    return (
        '<div class="ipo-item"><div class="ipo-head">'
        '<span class="ipo-name">%s <span class="dim num" '
        'style="font-size:13px;font-weight:400;color:var(--ink-3);">%s'
        '</span></span><span class="ipo-board">%s</span></div>'
        '<div class="ipo-meta num">%s <b>%s</b> · 申购代码 <b>%s</b> · '
        '发行价 <b>%s</b> · 市盈率 <b>%s</b> · 申购上限 <b>%s</b> · '
        '中签号 <b>%s</b></div></div>'
        % (_esc(r["name"]), _esc(r["code"]), _ipo_board(r["code"]),
           date_label, _esc(r.get(date_key) or "暂无"), apply_code,
           price, pe, limit, _esc(lottery)))


def ipo_sections(rows, iso):
    today = [r for r in rows if r.get("apply_date") == iso]
    upcoming = sorted([r for r in rows
                       if (r.get("apply_date") or "") > iso],
                      key=lambda r: r["apply_date"])[:6]
    subscribed = sorted([r for r in rows
                         if (r.get("apply_date") or "") < iso
                         and not r.get("list_date")],
                        key=lambda r: r["apply_date"], reverse=True)[:6]
    listed = sorted([r for r in rows if r.get("list_date")
                     and r["list_date"] <= iso],
                    key=lambda r: r["list_date"], reverse=True)[:5]
    return {"today": today, "upcoming": upcoming,
            "subscribed": subscribed, "listed": listed}


def ipo_html(ipo, date_md):
    head = '<h2 id="b6-h">打新日历 <span class="sub">%s</span></h2>' % (
        date_md.replace(" ", ""))
    if ipo.get("pending"):
        return (head + '<div class="card"><p style="font-size:14px;'
                'color:var(--ink-2);margin:0;">打新日历待同步（%s），'
                '数据源未到，不显示旧日期数据。</p></div>'
                % _esc(ipo["pending"]))
    sec = ipo["sections"]
    parts = [head]
    if sec["today"]:
        parts.append('<div class="card"><h3>今日可申购</h3>%s</div>'
                     % "".join(_ipo_item(r, "apply_date", "申购")
                               for r in sec["today"]))
    else:
        parts.append('<div class="card"><h3>今日可申购</h3>'
                     '<p style="font-size:14px;color:var(--ink-2);'
                     'margin:0;">今日无新股申购。</p></div>')
    for title, key, dk, dl in (("即将申购", "upcoming", "apply_date", "申购"),
                               ("已申购·待上市", "subscribed",
                                "apply_date", "申购"),
                               ("近期已上市", "listed", "list_date", "上市")):
        if sec[key]:
            parts.append('<div class="card"><h3>%s</h3>%s</div>'
                         % (title, "".join(_ipo_item(r, dk, dl)
                                           for r in sec[key])))
    return "\n        ".join(parts)


def market_block(cache, iso, breadth):
    idx = cache.get("index") or {}
    indices, pending = [], []
    for sym, name in (("sh000001", "上证指数"), ("sz399001", "深证成指")):
        rows = idx.get(sym) or []
        pos = [i for i, r in enumerate(rows) if r[0] == iso]
        if not pos or pos[0] == 0:
            pending.append("%s指数日线未到" % name)
            continue
        i = pos[0]
        close, prev = rows[i][1], rows[i - 1][1]
        indices.append({"key": sym, "name": name, "close": close,
                        "chg": _f(close - prev),
                        "pct": _f((close / prev - 1) * 100) if prev else None})
    html = ""
    if indices:
        cards = []
        for r in indices:
            cls = "up" if (r["pct"] or 0) > 0 else (
                "down" if (r["pct"] or 0) < 0 else "flat")
            cards.append(
                '<div class="mkt-card"><div class="mkt-name">%s</div>'
                '<div class="mkt-val num %s" data-mkt="%s">%.2f</div>'
                '<div class="mkt-sub num %s">'
                '<span data-mkt-pct="%s">%s</span>'
                '<span data-mkt-chg="%s">%s</span></div></div>'
                % (r["name"], cls, r["key"], r["close"], cls, r["key"],
                   _signed(r["pct"]), r["key"],
                   _signed(r["chg"], suffix="")))
        html = "".join(cards)
    line = ""
    if breadth:
        line = ("大盘涨跌家数（%s 全市场 %s 只）：上涨 %s 家 · 下跌 %s 家 · "
                "平盘 %s 家。" % (iso, f"{breadth['total']:,}",
                                  f"{breadth['up']:,}",
                                  f"{breadth['down']:,}",
                                  f"{breadth['flat']:,}"))
    return {"date": iso, "indices": indices, "pending": pending,
            "breadth": breadth, "html": html, "line": line}


def analysis_blocks(su, top30, ht, prev_top30_codes):
    """个股分析/自选详情/六剑分级/解读/盘中信号：space_update.analysis 现算。"""
    analysis, wd, six_grade, interp = {}, {}, {}, {}
    for code, a in (su.get("analysis") or {}).items():
        ex = a.get("exit") or {}
        analysis[code] = {
            "name": a["name"], "close": _f(a.get("close")),
            "pct": _f(a.get("pct_chg")),
            "ma": [_f(a.get("ma5")), _f(a.get("ma10")), _f(a.get("ma20"))],
            "lines": a.get("lines") or {},
            "funds": {k: (a.get("funds") or {}).get(k) for k in
                      ("main_net_yi", "main_net_prev_yi", "main_3d_yi",
                       "inst_net_yi", "vol_ratio")},
            "six": a.get("six") or [],
            "summary": a.get("six_summary") or "",
            "scores": a.get("scores") or {}, "raw": a.get("raw") or {},
            # 2026-12-16 用户发现优选点个股打不开详情：analysis 漏带 kline，
            # 详情 render 读 a.kline[0] 崩、浮层打不开。kline 必须随 analysis 走。
            "kline": a.get("kline") or [],
            "prob": a.get("prob"), "holding": a.get("holding"),
            "exit": {"level": ex.get("level"), "red": ex.get("red", 0),
                     "orange": ex.get("orange", 0),
                     "yellow": ex.get("yellow", 0),
                     "signals": ex.get("signals") or []},
        }
        lines = a.get("lines") or {}
        def lp(k):
            v = lines.get(k) or {}
            return [_f(v.get("price")), _f(v.get("pct_from_close"))]
        hold = a.get("holding") or {}
        wd[code] = {
            "exit": ex.get("level"), "sixSum": a.get("six_summary") or "",
            "six": [[s.get("label"), s.get("state")]
                    for s in a.get("six") or []],
            "lines": {"p": lp("pressure"), "c": lp("cost"),
                      "s": lp("support")},
            "vr": _f((a.get("funds") or {}).get("vol_ratio")),
            "hold": [hold.get("signal"), _f(hold.get("cum_ret_pct"))]
            if hold else None,
        }
        p, c, s_ = lines.get("pressure") or {}, lines.get("cost") or {}, \
            lines.get("support") or {}
        if p.get("price") and c.get("price") and s_.get("price"):
            interp[code] = (
                "压力%.2f元（%s），成本线%.2f元（现价在其上方%.1f%%），"
                "支撑%.2f元。"
                % (p["price"],
                   "与现价相同" if abs(p.get("pct_from_close") or 0) < 0.05
                   else "高%.1f%%" % (p.get("pct_from_close") or 0),
                   c["price"], c.get("pct_from_close") or 0, s_["price"]))
    for t in top30[:5]:
        a = (su.get("analysis") or {}).get(t["code"])
        if a:
            six_grade[t["code"]] = {
                "summary": a.get("six_summary") or "",
                "six": [[s.get("label"), s.get("state"), s.get("note")]
                        for s in a.get("six") or []]}
    pan = {}
    for t in top30:
        a = (su.get("analysis") or {}).get(t["code"]) or {}
        funds = a.get("funds") or {}
        vr = funds.get("vol_ratio") or 0
        ratio = (funds.get("main_ratio") or 0) * 100
        lu = (t.get("raw") or {}).get("lu_cnt14") or 0
        score, labels = 0, []
        v = 2 if vr >= 3 else (1 if vr >= 2 else 0)
        if v:
            labels.append("放量")
        score += v
        v = 3 if ratio > 5 else (2 if ratio > 0 else (1 if ratio > -5 else 0))
        if v >= 2:
            labels.append("主力流入")
        score += v
        v = 2 if lu >= 5 else (1 if lu >= 3 else 0)
        if v:
            labels.append("连板强势")
        score += v
        pan[t["code"]] = [score, labels[0] if labels else "暂无强信号"]
    return {
        "analysis": analysis, "wd_data": wd, "six_grade": six_grade,
        "interp": interp, "pan_signal": pan,
        "holding_codes": {a["code"]: 1 for a in ht.get("active") or []},
        "stayed_codes": {t["code"]: 1 for t in top30
                         if t["code"] in prev_top30_codes},
    }


def exit_html(su, ht, date_md):
    """持仓撤退预警卡（配对版式 .exit-stock + 收盘后信号行）当日现算。"""
    out = {}
    advice = {"持有": "继续持有", "观望": "先盯紧", "卖出": "立即抛"}
    lv_cls = {"红": "lv-red", "橙": "lv-orange", "黄": "lv-yellow"}
    lv_name = {"红": "红色", "橙": "橙色", "黄": "黄色"}
    for a in ht.get("active") or []:
        code = a["code"]
        an = (su.get("analysis") or {}).get(code) or {}
        ex = an.get("exit") or {}
        sigs = ex.get("signals") or []
        if not sigs:
            continue
        level = ex.get("level") or "待接入"
        level_cls = {"安全": "lv-safe", "关注": "lv-warn",
                     "减仓": "lv-orange", "清仓": "lv-red"}.get(
                         level, "lv-warn")
        triggered = [s["name"] for s in sigs if s.get("triggered")]
        rows = []
        for s in sigs:
            if s.get("pending"):
                cls, status, scls = " pending", "待接入", "pend"
            elif s.get("triggered"):
                cls, status, scls = " triggered", "已触发", "on"
            else:
                cls, status, scls = "", "未触发", "off"
            rows.append(
                '<div class="an-exit-row%s"><div class="an-exit-top">'
                '<span class="an-exit-name num">%s. %s</span>'
                '<span class="an-exit-lv %s">%s</span>'
                '<span class="an-exit-status %s">%s</span></div>'
                '<p class="an-exit-detail num">%s</p></div>'
                % (cls, s.get("id"), _esc(s.get("name")),
                   lv_cls.get(s.get("level"), "lv-warn"),
                   lv_name.get(s.get("level"), s.get("level")),
                   scls, status, _esc(s.get("detail"))))
        by_id = {s.get("id"): s for s in sigs}
        funds = an.get("funds") or {}
        main_yi = funds.get("main_net_yi")
        live = ("<b>收盘后信号（%s收盘后更新）</b>5号%s；6号%s；7号%s；"
                "主力资金今日净流向%s。"
                % (date_md.replace(" ", ""),
                   _esc((by_id.get(5) or {}).get("detail") or "待接入"),
                   _esc((by_id.get(6) or {}).get("detail") or "待接入"),
                   _esc((by_id.get(7) or {}).get("detail") or "待接入"),
                   ("待接入（资金流数据未到）" if main_yi is None
                    else _signed(main_yi, suffix="亿"))))
        out[code] = (
            '<div class="exit-stock">'
            '<button type="button" class="exit-stock-head stock-open" '
            'data-analysis-code="%s" title="打开%s深度分析">'
            '<span class="exit-stock-name">%s '
            '<span class="track-code num">%s</span> · 资金撤退预警</span>'
            '<span class="an-level %s">撤退总评级：%s</span>'
            '<span class="an-level lv-warn">持仓信号：%s</span></button>'
            '<p class="exit-discipline num">纪律：<b>撤退预警：%s%s；'
            '持仓信号：%s——%s</b> · 已触发 红 %s · 橙 %s · 黄 %s</p>'
            '<div class="an-exit exit-signals">%s</div></div>'
            '<div class="live-signal num">%s</div>'
            % (code, _esc(a["name"]), _esc(a["name"]), code,
               level_cls, _esc(level), _esc(a["signal"]),
               _esc(level),
               ("（%s）" % "、".join(triggered)) if triggered else "",
               _esc(a["signal"]), advice.get(a["signal"], "先盯紧"),
               ex.get("red", 0), ex.get("orange", 0), ex.get("yellow", 0),
               "".join(rows), live))
    return out


def record_block(date, iso, su, ht, cache, daily_df):
    """战绩：board 历史前5 + 日线结算 + 指数收盘 + 持仓信号账本。"""
    days, pending = [], []
    sh = {r[0]: r[1] for r in (cache.get("index") or {}).get("sh000001")
          or []}
    bar = {}
    trade_dates = []
    if daily_df is not None:
        d = daily_df.copy()
        d["date"] = d["date"].astype(str)
        trade_dates = sorted(d["date"].unique())
        for _, r in d.iterrows():
            bar[(str(r["code"]).zfill(6), r["date"])] = r
    board_dates = sorted(f[11:19] for f in os.listdir(DATA_DIR)
                         if f.startswith("board_data_")
                         and f.endswith(".json") and f[11:19].isdigit()
                         and "20261201" <= f[11:19] <= date)
    for bd_date in board_dates:
        bd_iso = "%s-%s-%s" % (bd_date[:4], bd_date[4:6], bd_date[6:])
        settle = next((x for x in trade_dates if x > bd_iso), None)
        try:
            bd = load_json(os.path.join(DATA_DIR,
                                        "board_data_%s.json" % bd_date))
        except Exception:
            continue
        picks5 = bd.get("top5") or []
        if bd_date == date or not settle or settle > iso:
            pending = {"signal": bd_iso,
                       "picks": [[r["code"], r["name"], r.get("prob")]
                                 for r in picks5]}
            continue
        picks = []
        for r in picks5:
            row = bar.get((r["code"], settle))
            if row is None:
                picks.append([r["code"], r["name"], r.get("prob"),
                              None, None])
                continue
            oc = (float(row["close"]) / float(row["open"]) - 1) * 100 \
                if float(row["open"]) else None
            picks.append([r["code"], r["name"], r.get("prob"),
                          _f(oc), _f(row["pct_chg"])])
        days.append({"signal": bd_iso, "settle": settle,
                     "idx": sh.get(settle), "picks": picks})
    hold = {"holdN": 0, "holdRight": 0, "sellN": 0, "sellRight": 0,
            "exited": [[e["name"], e["code"],
                        fmt_mmdd(e["exit_date"]),
                        _f(e.get("exit_ret_pct"))]
                       for e in (ht.get("exited") or [])[:10]]}
    hp = os.path.join(DATA_DIR, "hold_signal_accuracy.csv")
    if os.path.exists(hp):
        with open(hp, encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f):
                if row.get("right") in ("0", "1"):
                    if row["signal"] == "持有":
                        hold["holdN"] += 1
                        hold["holdRight"] += int(row["right"])
                    elif row["signal"] == "卖出":
                        hold["sellN"] += 1
                        hold["sellRight"] += int(row["right"])
    return {"days": days, "pending": pending, "hold": hold,
            "idx_base": sh.get("2026-12-01")}


def acc_trend_html():
    """总体汇报准确率走势近7天：live_accuracy.csv 现算（SVG+表）。"""
    rows = []
    p = os.path.join(DATA_DIR, "live_accuracy.csv")
    with open(p, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            rows.append(row)
    rows = rows[-7:]
    if not rows:
        return ""
    def pts(key):
        out = []
        for i, r in enumerate(rows):
            x = 54 + (646 - 54) * i / max(1, len(rows) - 1)
            y = 180 - float(r[key]) * 160
            out.append((round(x, 1), round(y, 1)))
        return out
    def line(key, color):
        pp = pts(key)
        s = ('<polyline points="%s" fill="none" stroke="%s" '
             'stroke-width="2.5"/>'
             % (" ".join("%s,%s" % p for p in pp), color))
        s += "".join('<circle cx="%s" cy="%s" r="4" fill="%s"/>'
                     % (x, y, color) for x, y in pp)
        return s
    trs = []
    for r in rows:
        n = int(r["n_picks"])
        trs.append(
            '<tr><td class="num">%s → %s</td>'
            '<td class="num">%d/%d（%.0f%%）</td>'
            '<td class="num">%d/%d（%.0f%%）</td></tr>'
            % (fmt_mmdd(r["signal_date"]), fmt_mmdd(r["settle_date"]),
               round(float(r["hit_old_1pct"]) * n), n,
               float(r["hit_old_1pct"]) * 100,
               round(float(r["hit_oc_1pct"]) * n), n,
               float(r["hit_oc_1pct"]) * 100))
    return (
        '<h3>准确率走势 · 近 %d 天（原口径 / 主口径）</h3>'
        '<p class="acc-legend"><span><span class="dot" '
        'style="background:#58a6ff;"></span>原口径</span><span>'
        '<span class="dot" style="background:#f85149;"></span>主口径</span></p>'
        '<svg class="acc-svg" viewBox="0 0 680 212" role="img" '
        'aria-label="近%d天准确率走势折线图，原口径与主口径两条线">'
        '<line x1="54" y1="20" x2="646" y2="20" stroke="#21262d"/>'
        '<line x1="54" y1="100" x2="646" y2="100" stroke="#21262d"/>'
        '<line x1="54" y1="180" x2="646" y2="180" stroke="#30363d"/>'
        '<text x="46" y="24" font-size="11.5" fill="#8b949e" '
        'text-anchor="end">100%%</text>'
        '<text x="46" y="104" font-size="11.5" fill="#8b949e" '
        'text-anchor="end">50%%</text>'
        '<text x="46" y="184" font-size="11.5" fill="#8b949e" '
        'text-anchor="end">0%%</text>%s%s</svg>'
        '<table class="acc-table"><thead><tr>'
        '<th scope="col">信号日 → 结算日</th>'
        '<th scope="col" class="num">原口径</th>'
        '<th scope="col" class="num">主口径</th></tr></thead>'
        '<tbody>%s</tbody></table>'
        % (len(rows), len(rows), line("hit_old_1pct", "#58a6ff"),
           line("hit_oc_1pct", "#f85149"), "".join(trs)))


def build(date):
    su = load_json(os.path.join(DATA_DIR, "space_update_%s.json" % date))
    ht = load_json(os.path.join(DATA_DIR, "hold_tracking_%s.json" % date))
    charts = su["charts"]
    charts_row_path = os.path.join(DATA_DIR, "top5_charts_%s.json" % date)
    charts_row = load_json(charts_row_path) if os.path.exists(charts_row_path) else None
    top30 = su["top30"]
    top5 = su["top5"]

    mnet_map = main_net_map(su)
    candidates = [
        {
            "name": t["name"], "code": t["code"],
            # prob 必须带：网页版板块一渲染调 c.prob.toFixed(3)，缺了会抛错、
            # 整个主脚本停在候选表、后面的优选卡片/漏斗/持仓全都不渲染
            # （空间内嵌 CANDIDATES 的字段就是 name/code/prob/six/flow/ret，
            #  这里要跟它保持一致；2026-12-09 网页版空白就是缺 prob 闹的）。
            "prob": num(t.get("prob"), 3),
            "six": t["raw"]["six_cnt6"],
            "flow": num(t["raw"]["netflow_ratio"] * 100, 1),
            "mnet": num(mnet_map.get(t["code"]), 4),
            "ret": t.get("ret_oc_pct"),
        }
        for t in top30
    ]
    # prices0 优先用 assemble_space_update 产出的（close+pct_chg 都算好）；
    # 旧 space_update 没有时才退回 charts 推算，非前5 涨跌幅为 null。
    prices0 = {}
    su_prices0 = su.get("prices0") or {}
    for t in top30:
        code = t["code"]
        if code in su_prices0:
            v = su_prices0[code]
            prices0[code] = [num(v[0], 2) if len(v) > 0 else None,
                             num(v[1], 2) if len(v) > 1 else None]
            continue
        chg = num(t.get("pct_chg"), 2)
        if chg is None and code in charts["codes"]:
            c = charts["codes"][code]["c"]
            if len(c) >= 2 and c[-2]:
                chg = num((c[-1] / c[-2] - 1) * 100, 2)
        prices0[code] = [num(t.get("close"), 2), chg]
    inst0 = {t["code"]: t["raw"]["on_lhb"] for t in top30}
    cand_index = {c["code"]: i for i, c in enumerate(candidates)}
    pn = pick_point_news(su, top5, su["date"])
    picks = []
    for p in top5:
        picks.append({
            "cand": cand_index[p["code"]],
            "note": pick_note(p, top30),
            "point": pn.get(p["code"], {}).get("point", ""),
            "news": pn.get(p["code"], {}).get("news", []),
            "scores": {
                "six": p["scores"]["s_six"], "flow": p["scores"]["s_flow"],
                "ma": p["scores"]["s_ma"], "macd": p["scores"]["s_macd"],
                "bbi": p["scores"]["s_bbi"], "lhb": p["scores"]["s_lhb"],
                "lu": p["scores"]["s_lu"],
            },
            "ma": p["raw"]["ma_bull"], "macd": p["raw"]["macd_bull"],
            "bbi": p["raw"]["bbi_bull"], "lhb": p["raw"]["on_lhb"],
            "lu": p["raw"]["lu_cnt14"],
            "why": why_text(p, charts, mnet_map.get(p["code"])),
        })
    track = {a["code"]: {"entry": num(a["entry_close"], 2), "base": num(a["close"], 2)}
             for a in ht["active"]}
    date_md = fmt_date_md(su["date"])
    active = ht["active"]
    summary = {
        "active": len(active),
        "hold": sum(1 for a in active if a["signal"] == "持有"),
        "watch": sum(1 for a in active if a["signal"] == "观望"),
        "sell": len(ht["exited"]),
    }
    probs = [t["prob"] for t in top30 if t.get("prob") is not None]
    max_prob = max(probs) if probs else None
    qualified_n = sum(1 for t in top30 if (t.get("prob") or 0) >= 0.55)
    note = su.get("model_note", "").replace("最高分<0.55", "最高分<55%")
    model_max = live_max_prob(date)
    if model_max is not None:
        model_status = "模型已达标 · 按模型选股" if model_max >= 0.55 else "模型未达标 · 只做模拟"
    else:
        model_status = "模型未达标 · 只做模拟" if ("无一只达标" in note or "坍缩" in note) else "模型已达标 · 按模型选股"

    payload = {
        "date": su["date"].replace("-", ""),
        "date_md": date_md,
        "date_zh": fmt_date_zh(su["date"]),
        "universe": su["universe"],
        "model_note": note,
        "model_status": model_status,
        "max_prob": max_prob,
        "qualified_n": qualified_n,
        "buyable_n": (su.get("funnel") or {}).get("after_limit_up", su.get("universe")),
        "excluded_limit_up": (su.get("funnel") or {}).get("excluded_limit_up"),
        "candidates": candidates,
        "prices0": prices0,
        "board_change": board_change(date, top5, su),
        "inst0": inst0,
        "charts": charts_rows(charts_row) if charts_row else charts_rows_columnar(charts),
        "max_prob": model_max if model_max is not None else (max((t.get("prob_raw") or t.get("prob") or 0) for t in top30) if top30 else None),
        "picks": picks,
        "track": track,
        "hold_active_html": "\n".join(active_card(a, date_md) for a in active),
        "hold_exited_html": "\n".join(exited_card(e) for e in ht["exited"]),
        "hold_summary": summary,
        "accuracy_live": latest_accuracy(),
        "accuracy_backtest": dict(BACKTEST),
        "static_blocks": static_blocks(su, top30, top5, ht, latest_accuracy(), date_md, fmt_date_zh(su["date"]), mnet_map),
    }
    # ---- 全板块当日数据（2026-12-15）----
    iso = su["date"]
    prev_date, prev_bd = _prev_board(date)
    prev_top30 = _board_top30(prev_bd)
    prev_top30_codes = {r["code"] for r in prev_top30}
    cache = _fetch_external(date, iso)
    names = _name_map(su)
    local = _local_market(date, iso, su, names, cache.get("pools"))
    daily_df = local.pop("_daily", None)
    hot_pending = list(local.pop("pending", []))
    if not cache.get("concept"):
        hot_pending.append("热门概念源未到（东财/同花顺概念板块）")
    if not cache.get("pools"):
        hot_pending.append("涨停/跌停/炸板池源未到（东财三池）")
    hot = {"date": date, "concept": cache.get("concept") or [],
           "gainers": local.get("gainers") or [],
           "inflow": local.get("inflow") or [],
           "inst": local.get("inst") or [],
           "pools": cache.get("pools") or {},
           "zt_excluded_n": local.get("zt_excluded_n"),
           "breadth": local.get("breadth"),
           "pending": hot_pending,
           "source": "概念=%s；三池=东财(akshare)；涨幅榜=本地全市场日线；"
                     "主力流入=本地主板资金流；机构=本地龙虎榜席位"
                     % ("同花顺概念资金流(东财限流备用)"
                        if cache.get("concept_source") == "ths_fallback"
                        else "东财概念板块(akshare)")}
    hot["html"] = hot_html(hot, date_md)
    if cache.get("ipo"):
        ipo = {"date": date, "pending": None,
               "sections": ipo_sections(cache["ipo"], iso),
               "source": "巨潮新股日历(akshare stock_new_ipo_cninfo)"}
    else:
        ipo = {"date": date, "sections": {},
               "pending": "巨潮新股日历源未到: %s"
                          % (cache.get("errors") or {}).get("ipo", "无缓存"),
               "source": "巨潮新股日历(akshare stock_new_ipo_cninfo)"}
    ipo["html"] = ipo_html(ipo, date_md)
    market = market_block(cache, iso, local.get("breadth"))
    ab = analysis_blocks(su, top30, ht, prev_top30_codes)
    funnel = su.get("funnel") or {}
    sim_raw = []
    for r in su.get("sim_universe") or []:
        sc, raw = r.get("scores") or {}, r.get("raw") or {}
        sim_raw.append([r["code"], r["name"], None,
                        sc.get("s_six"), sc.get("s_lhb"), sc.get("s_lu"),
                        sc.get("s_flow"), sc.get("s_ma"), sc.get("s_macd"),
                        sc.get("s_bbi"), raw.get("six_cnt6"),
                        raw.get("on_lhb"), raw.get("lu_cnt14"),
                        _f((raw.get("netflow_ratio") or 0) * 100, 1)
                        if raw.get("netflow_ratio") is not None else None,
                        raw.get("ma_bull"), raw.get("macd_bull"),
                        raw.get("bbi_bull"), r.get("prob")])
    # 人工模拟名单只按模型概率降序（2026-12-15 综合分废除防回归：
    # 上游若按旧综合分排，这里强制重排，prob 缺失沉底）。
    # prob 已四舍五入到 3 位，并列时必须稳定排序保上游全精度真序，
    # 不许按代码重排（2026-12-16 第30名春秋电子被利仁科技顶掉事故）。
    sim_raw.sort(key=lambda r: (r[17] is None, -(r[17] or 0)))
    dropped30 = [r for r in prev_top30
                 if r["code"] not in {t["code"] for t in top30}]
    payload.update({
        "hot": hot, "ipo": ipo, "market": market,
        "analysis_date": iso, "analysis": ab["analysis"],
        "wd_data": ab["wd_data"], "six_grade": ab["six_grade"],
        "interp": ab["interp"], "pan_signal": ab["pan_signal"],
        "holding_codes": ab["holding_codes"],
        "stayed_codes": ab["stayed_codes"],
        "sim_universe_raw": sim_raw,
        "funnel": {"date": iso,
                   "universe": funnel.get("universe",
                                          su.get("universe_total")),
                   "excludedLimitUp": funnel.get("excluded_limit_up"),
                   "afterLimitUp": funnel.get("after_limit_up",
                                              su.get("universe")),
                   "candidateTop30": len(top30), "top5": len(top5)},
        "record": record_block(date, iso, su, ht, cache, daily_df),
        "hold_exit_html": exit_html(su, ht, date_md),
    })
    sb = payload["static_blocks"]
    sb["acc_trend"] = acc_trend_html()
    sb["dropped30"] = (
        "掉出前30（%d只）：%s。" % (
            len(dropped30),
            "、".join("%s%s" % (r["name"], r["code"]) for r in dropped30))
        if dropped30 else "")
    sb["market_line"] = market["line"]
    sb["market"] = market["line"]
    # 次日涨幅表头日期（下一工作日；交易日历文件只到当日）
    nxt = datetime.strptime(iso, "%Y-%m-%d") + timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    sb["cand_ret_header"] = "%02d-%02d 涨幅" % (nxt.month, nxt.day)
    return payload


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=None, help="YYYYMMDD，默认取最新有 space_update 的日期")
    ap.add_argument("--out", default=DEFAULT_OUT, help="仓库根目录（默认 ../github-app）")
    args = ap.parse_args()

    if args.date:
        date = args.date
    else:
        dates = sorted(
            f[13:21] for f in os.listdir(DATA_DIR)
            if f.startswith("space_update_") and f.endswith(".json")
        )
        date = dates[-1]
    payload = sanitize(build(date))
    # 数据指纹（2026-12-16）：同日修订版（补齐重跑）日期不变、指纹变，
    # APP 加载器靠它识别同日新数据；指纹=payload 内容哈希前16位。
    import hashlib
    _fp = hashlib.sha256(json.dumps(payload, ensure_ascii=False,
                                    sort_keys=True).encode('utf-8')).hexdigest()[:16]
    payload = dict([('date', payload.pop('date')), ('fp', _fp)] + list(payload.items()))

    out_data = os.path.join(args.out, "data")
    os.makedirs(out_data, exist_ok=True)
    payload_text = json.dumps(payload, ensure_ascii=False, indent=1,
                              allow_nan=False)
    assert_js_safe(payload_text, "app payload")
    assert "综合分" not in payload_text and '"comp"' not in payload_text \
        and '"composite"' not in payload_text, "综合分残留"
    # latest.json（JSON 版）
    with open(os.path.join(out_data, "latest.json"), "w", encoding="utf-8") as f:
        f.write(payload_text)
    with open(os.path.join(out_data, "%s.json" % payload["date"]), "w", encoding="utf-8") as f:
        f.write(payload_text)
    # app-data.js（页面 <script src> 加载；先设 APP_DATA，再设各渲染变量）
    js_vars = ["candidates", "prices0", "inst0", "charts", "picks", "track",
               "sim_universe_raw", "funnel", "analysis", "wd_data",
               "six_grade", "interp", "pan_signal", "holding_codes",
               "stayed_codes", "record"]
    lines = [
        "// 财神指路 APP 数据（%s 生成；勿手工改，由 tools/build_app_data.py 从管线产物生成）" % payload["date"],
        "window.APP_DATA = %s;" % json.dumps(payload, ensure_ascii=False,
                                             allow_nan=False),
    ]
    for v in js_vars:
        key = {"candidates": "CANDIDATES", "prices0": "PRICES0", "inst0": "INST0",
               "charts": "CHARTS", "picks": "PICKS", "track": "TRACK",
               "sim_universe_raw": "SIM_UNIVERSE_RAW", "funnel": "FUNNEL",
               "analysis": "ANALYSIS", "wd_data": "WD_DATA",
               "six_grade": "SIX_GRADE", "interp": "INTERP",
               "pan_signal": "PAN_SIGNAL", "holding_codes": "HOLDING_CODES",
               "stayed_codes": "STAYED_CODES", "record": "RECORD"}[v]
        lines.append("window.%s = window.APP_DATA.%s;" % (key, v))
    with open(os.path.join(out_data, "app-data.js"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("date=%s candidates=%d picks=%d active=%d exited=%d acc_live=%s/%s"
          % (payload["date"], len(payload["candidates"]), len(payload["picks"]),
             payload["hold_summary"]["active"], payload["hold_summary"]["sell"],
             payload["accuracy_live"]["old"], payload["accuracy_live"]["oc"]))
    print("wrote %s/{latest.json,%s.json,app-data.js}" % (out_data, payload["date"]))


if __name__ == "__main__":
    main()
