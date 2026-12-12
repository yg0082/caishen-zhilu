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
  CANDIDATES <- space_update.top30: {name, code, comp=composite,
                 six=raw.six_cnt6, flow=round(raw.netflow_ratio*100,1), ret=ret_oc_pct}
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
import os
import sys
from datetime import datetime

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
    if v is None:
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
        '      <div class="track-meta">入场日 %s · 已跟 %d 天 · 模型明日概率 <span class="num">%s</span>%s</div>\n'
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


def why_text(pick, charts):
    """优选推荐的 why 文案（与空间同一套模板；条件分支为合理推断，见 README）。"""
    code = pick["code"]
    raw = pick["raw"]
    ch = charts["codes"][code]
    lit = [SWORD_ROWS[i] for i, v in enumerate(ch["sw"][-1]) if v]
    flow = fmt_signed_pct(raw["netflow_ratio"] * 100, 1)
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
        "六剑亮红 <b>%d 个</b>（%s），主力资金净流向 <b>%s</b>%s、近 14 日涨停 %d 次，%s；"
        "机构控盘度 %.2f，股价近 24 日从 %s 元涨到 %s 元。模型概率 %s，%s。"
        % (
            raw["six_cnt6"], "、".join(lit), flow, lhb, raw["lu_cnt14"], bull_str,
            ch["kongpan"][-1], ch["c"][0], ch["c"][-1], prob_str, reach,
        )
    )


def pick_note(pick, candidates):
    """卡头文案与空间一致: 本期综合分 X 分 · 模型概率 Y% (2026-12-12
    修正: 旧版只写名次, 网页版/APP 卡头缺综合分与模型概率)。"""
    comp = pick["composite"]
    prob = pick.get("prob")
    prob_str = "%.1f%%" % (prob * 100) if prob is not None else "未出"
    return "本期综合分 %s 分 · 模型概率 %s" % (comp, prob_str)


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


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


def build(date):
    su = load_json(os.path.join(DATA_DIR, "space_update_%s.json" % date))
    ht = load_json(os.path.join(DATA_DIR, "hold_tracking_%s.json" % date))
    charts = su["charts"]
    charts_row_path = os.path.join(DATA_DIR, "top5_charts_%s.json" % date)
    charts_row = load_json(charts_row_path) if os.path.exists(charts_row_path) else None
    top30 = su["top30"]
    top5 = su["top5"]

    candidates = [
        {
            "name": t["name"], "code": t["code"], "comp": t["composite"],
            # prob 必须带：网页版板块一渲染调 c.prob.toFixed(3)，缺了会抛错、
            # 整个主脚本停在候选表、后面的优选卡片/漏斗/持仓全都不渲染
            # （空间内嵌 CANDIDATES 的字段就是 name/code/comp/prob/six/flow/ret，
            #  这里要跟它保持一致；2026-12-09 网页版空白就是缺 prob 闹的）。
            "prob": num(t.get("prob"), 3),
            "six": t["raw"]["six_cnt6"],
            "flow": num(t["raw"]["netflow_ratio"] * 100, 1),
            "ret": t.get("ret_oc_pct"),
        }
        for t in top30
    ]
    prices0 = {}
    for t in top30:
        code = t["code"]
        chg = None
        if code in charts["codes"]:
            c = charts["codes"][code]["c"]
            if len(c) >= 2 and c[-2]:
                chg = num((c[-1] / c[-2] - 1) * 100, 2)
        prices0[code] = [t.get("close"), chg]
    inst0 = {t["code"]: t["raw"]["on_lhb"] for t in top30}
    cand_index = {c["code"]: i for i, c in enumerate(candidates)}
    picks = []
    for p in top5:
        picks.append({
            "cand": cand_index[p["code"]],
            "note": pick_note(p, top30),
            "scores": {
                "six": p["scores"]["s_six"], "flow": p["scores"]["s_flow"],
                "ma": p["scores"]["s_ma"], "macd": p["scores"]["s_macd"],
                "bbi": p["scores"]["s_bbi"], "lhb": p["scores"]["s_lhb"],
                "lu": p["scores"]["s_lu"],
            },
            "ma": p["raw"]["ma_bull"], "macd": p["raw"]["macd_bull"],
            "bbi": p["raw"]["bbi_bull"], "lhb": p["raw"]["on_lhb"],
            "lu": p["raw"]["lu_cnt14"],
            "why": why_text(p, charts),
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
        "buyable_n": su.get("buyable_n"),
        "excluded_limit_up": su.get("excluded_limit_up"),
        "candidates": candidates,
        "prices0": prices0,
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
    }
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
    payload = build(date)

    out_data = os.path.join(args.out, "data")
    os.makedirs(out_data, exist_ok=True)
    # latest.json（JSON 版）
    with open(os.path.join(out_data, "latest.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    with open(os.path.join(out_data, "%s.json" % payload["date"]), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    # app-data.js（页面 <script src> 加载；先设 APP_DATA，再设各渲染变量）
    js_vars = ["candidates", "prices0", "inst0", "charts", "picks", "track"]
    lines = [
        "// 财神指路 APP 数据（%s 生成；勿手工改，由 tools/build_app_data.py 从管线产物生成）" % payload["date"],
        "window.APP_DATA = %s;" % json.dumps(payload, ensure_ascii=False),
    ]
    for v in js_vars:
        key = {"candidates": "CANDIDATES", "prices0": "PRICES0", "inst0": "INST0",
               "charts": "CHARTS", "picks": "PICKS", "track": "TRACK"}[v]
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
