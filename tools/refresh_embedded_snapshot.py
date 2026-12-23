#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""内嵌快照跟着数据走（2026-12-15 用户定）。

每日管线生成 data/app-data.js 后跑本脚本：把当日 app-data 全量内嵌进
index.html（标记块 EMBEDDED_SNAPSHOT，位于 data/app-data.js 外链之前），
更新 app-embedded-date meta、优选速览与新进/掉出静态兜底，并剥综合分。
这样加载器拉不到远程数据时，页面显示的也是当日名单，不再停在旧快照
（2026-12-15 事故：内嵌停 12-11、app-data 已 12-15，用户看到旧名单）。

外链 app-data.js 仍在内嵌块之后加载：远程有更新一期时覆盖内嵌，
同日则同值覆盖，无副作用。静态区由更新器在 d.date >= 内嵌日期时刷新
（adapt_index UPDATER 同步改 >=，同日也刷静态钩子）。

用法：venv/bin/python tools/refresh_embedded_snapshot.py [--date YYYYMMDD]
断言：app-data 日期=目标日、无综合分、内嵌 meta=目标日、第1名在内嵌块。
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
APP_ROOT = os.path.dirname(HERE)
INDEX = os.path.join(APP_ROOT, "index.html")
APP_DATA = os.path.join(APP_ROOT, "data", "app-data.js")
START = "<!-- EMBEDDED_SNAPSHOT_START -->"
END = "<!-- EMBEDDED_SNAPSHOT_END -->"


def apply_static_blocks(html, data):
    """静态写死块当日现算替换（2026-12-15）：资讯/温度/先说清/导语/候选说明/
    撤退导语/日期钩子/漏斗计数，全部按当日 app-data，不留旧本期文案。"""
    sb = data.get("static_blocks") or {}
    date_md, date_zh = data.get("date_md",""), data.get("date_zh","")
    iso = f"{data['date'][:4]}-{data['date'][4:6]}-{data['date'][6:]}"
    def sub1(pat, repl, label):
        nonlocal html
        html2, n = re.subn(pat, lambda _: repl, html, count=1, flags=re.S)
        if n != 1: raise SystemExit(f"refresh_embedded: 静态块 {label} 未找到")
        html = html2
    if sb.get("news"):
        sub1(r'(<div class="card b1-news">.*?<ul class="news">).*?(</ul>)',
             r"\1" if False else '<div class="card b1-news">\n          <h3>候选股资讯 · 本期动态</h3>\n          <ul class="news">' + sb["news"] + '</ul>', "news")
    if sb.get("temp"):
        html2, n = re.subn(r'(<div class="temp-grid">).*?(</div>\s*</div>\s*<div class="card b1-)',
                           lambda m: m.group(1) + sb["temp"] + m.group(2), html, count=1, flags=re.S)
        if n == 1: html = html2
    # 日期钩子全量刷新
    html = re.sub(r'(<[^>]*data-date-md[^>]*>)[^<]*(</)', lambda m: m.group(1)+date_md+m.group(2), html)
    html = re.sub(r'(<[^>]*data-date-zh[^>]*>)[^<]*(</)', lambda m: m.group(1)+date_zh+m.group(2), html)
    html = re.sub(r'(<[^>]*data-date-iso[^>]*>)[^<]*(</)', lambda m: m.group(1)+iso+m.group(2), html)
    # 最高概率静态兜底跟当日走（2026-12-16 巡检：span 停在上期 47.8%，
    # JS 加载后才覆盖，静态/无 JS 时是旧数）
    if data.get("max_prob") is not None:
        mp_txt = "%.1f%%" % (float(data["max_prob"]) * 100)
        html = re.sub(r'(<span data-max-prob>)[^<]*(</span>)',
                      lambda m: m.group(1) + mp_txt + m.group(2), html)
    # 2026-12-23 修：旧正则 .*?(</) 只吃到文案内第一个 </b>，尾巴「只</b>…」
    # 逐轮累积成几十次重复；必须整段吃到 </p>。先清存量重复再替换。
    html = re.sub(r'(候选股 <b class="num">\d+</b> 只)(?:</b>(?: 只|&nbsp;只))+', r'\1', html)
    html = re.sub(r'(<[^>]*data-issue-date[^>]*>).*?(</p>)', lambda m: m.group(1)+f"模型概率排序 · {date_md}一期 · 候选股 <b class=\"num\">{len(data.get('candidates') or [])}</b> 只"+m.group(2), html, count=1, flags=re.S)
    fn = sb.get("funnel") or {}
    for k, v in fn.items():
        if v is not None:
            html = re.sub(r'(data-funnel="%s">)[^<]*(</)' % k,
                          lambda m, v=v: m.group(1)+f"{int(v):,}"+m.group(2), html)
    if sb.get("exit_intro"):
        html = re.sub(r'<p class="exit-lead exit-intro">.*?</p>',
                      lambda _: '<p class="exit-lead exit-intro">'+sb["exit_intro"]+'</p>', html, count=1, flags=re.S)

    if sb.get("temp"):
        i = html.find('<div class="temp-grid">')
        if i >= 0:
            j = i + len('<div class="temp-grid">'); depth = 1; k = j
            while depth and k < len(html):
                nxt_open = html.find('<div', k); nxt_close = html.find('</div>', k)
                if nxt_close < 0: break
                if 0 <= nxt_open < nxt_close: depth += 1; k = nxt_open + 4
                else: depth -= 1; k = nxt_close + 6
            html = html[:j] + sb["temp"] + html[k-6:]
    if sb.get("alert"):
        html = re.sub(r'<div class="alert"><b>先说清：</b>.*?</div>',
                      lambda _: '<div class="alert">'+sb["alert"]+'</div>', html, count=1, flags=re.S)
    if sb.get("cand_note"):
        html = re.sub(r'<p class="list-note">上面是优选前五.*?</p>',
                      lambda _: '<p class="list-note">'+sb["cand_note"]+'</p>', html, count=1, flags=re.S)
    if sb.get("lead"):
        html = re.sub(r'<p class="lead">最新一期是.*?</p>',
                      lambda _: '<p class="lead">'+sb["lead"]+'</p>', html, count=1, flags=re.S)
    html = re.sub(r'(<span id="mkt-status">)大盘 · [^<]*(</span>)',
                  lambda m: m.group(1)+f"大盘 · {date_md}收盘"+m.group(2), html, count=1)
    html = re.sub(r'(data-hold-date>)信号更新于 [^<]*(</)',
                  lambda m: m.group(1)+f"信号更新于 {date_zh}收盘后"+m.group(2), html, count=1)
    html = re.sub(r'<p class="acc-note">\d\d-\d\d 名单待 [^<]*</p>',
                  lambda _: f'<p class="acc-note">{data["date"][4:6]}-{data["date"][6:]} 名单待下一交易日收盘后结算。</p>', html, count=1)
    # 大盘涨跌家数无当日数据源时隐藏旧行，不留旧数字
    if not sb.get("market"):
        html = re.sub(r'<p class="b1-market-line">.*?</p>', '<p class="b1-market-line" hidden></p>', html, count=1, flags=re.S)

    if sb.get("summary_line"):
        html = re.sub(r'一句话：这一期.*?</p>', lambda _: sb["summary_line"]+'</p>', html, count=1, flags=re.S)
    buyable = (sb.get("funnel") or {}).get("after")
    if buyable is not None:
        html = re.sub(r'(<div class="n num">)[\d,]+(</div>\s*<div class="l">可买)',
                      lambda m: m.group(1)+f"{int(buyable):,}"+m.group(2), html, count=1)
        html = html.replace("只能模拟可买的", "只能模拟可买的")  # placeholder
        html = re.sub(r'只能\s*模拟\s*可买的 [\d,]+&nbsp;只',
                      f'只能模拟可买的 {int(buyable):,}&nbsp;只', html, count=1)
    html = re.sub(r'（\d+ 月 \d+ 日资金流数据未到）', f'（{date_md}资金流）', html)
    html = html.replace('主力净流入、概念、公告三项待接入，暂按0分',
                        '概念、公告两项待接入，暂按0分')
    html = re.sub(r'（\d+ 月 \d+ 日资金流）', f'（{date_md}资金流）', html)
    # 页脚日期
    html = re.sub(r'(<footer data-updated>数据为)(?:<span data-date-iso>)?[\d-]+(?:</span>)?',
                  lambda m: m.group(1)+iso, html, count=1)
    return html



def _balanced_end(html, start):
    """从 start 处的 [/{/"/数字字面量起，返回其结束下标（不含）。"""
    ch = html[start]
    if ch == '"':
        i = start + 1
        while i < len(html):
            if html[i] == "\\":
                i += 2
                continue
            if html[i] == '"':
                return i + 1
            i += 1
        raise SystemExit("refresh_embedded: 字符串字面量未闭合")
    if ch in "[{":
        depth, instr, i = 0, False, start
        while i < len(html):
            c = html[i]
            if instr:
                if c == "\\":
                    i += 2
                    continue
                if c == '"':
                    instr = False
            else:
                if c == '"':
                    instr = True
                elif c in "[{":
                    depth += 1
                elif c in "]}":
                    depth -= 1
                    if depth == 0:
                        return i + 1
            i += 1
        raise SystemExit("refresh_embedded: 字面量未闭合")
    m = re.match(r"-?[\d.]+|null|true|false", html[start:])
    if not m:
        raise SystemExit("refresh_embedded: 无法识别字面量 %r"
                         % html[start:start + 30])
    return start + m.end()


def replace_var(html, name, expr):
    """var NAME = <旧字面量>; -> var NAME = <expr>;（只换主脚本那一处，
    内嵌快照块在它之前且用 window.NAME 赋值，不会误伤）。"""
    m = re.search(r"var %s = (?:window\.%s \|\| |\(window\.[^;]*?\) \|\| )?"
                  % (name, name), html)
    if not m:
        raise SystemExit("refresh_embedded: var %s 未找到" % name)
    start = m.end()
    while start < len(html) and html[start] in " \t":
        start += 1
    end = _balanced_end(html, start)
    if html[end:end + 1] != ";":
        raise SystemExit("refresh_embedded: var %s 字面量后不是 ;" % name)
    return html[:m.start()] + "var %s = %s;" % (name, expr) + html[end + 1:]


def _js(v):
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))


def apply_sections(html, data):
    """全板块当日替换（2026-12-15）：今日强势/打新整块、持仓配对卡、
    大盘指数、JS 数据字面量（守卫+当日兜底），不留旧期静态快照。"""
    date_md = data.get("date_md", "")
    iso = "%s-%s-%s" % (data["date"][:4], data["date"][4:6], data["date"][6:])
    # 今日强势 / 打新日历整块
    for sid, key in (("board5", "hot"), ("board6", "ipo")):
        block = (data.get(key) or {}).get("html")
        if not block:
            raise SystemExit("refresh_embedded: app-data 缺 %s.html" % key)
        pat = re.compile(r'(<section[^>]*id="%s"[^>]*>).*?(</section>)' % sid,
                         re.S)
        html, n = pat.subn(lambda m: m.group(1) + "\n        " + block
                           + "\n      " + m.group(2), html, count=1)
        if n != 1:
            raise SystemExit("refresh_embedded: %s 板块未找到" % sid)
    # 大盘指数格 + 涨跌家数行
    market = data.get("market") or {}
    if market.get("html"):
        html, n = re.subn(r'(<div class="mkt-grid" id="mkt-grid">).*?(</div>\s*</section>)',
                          lambda m: m.group(1) + market["html"] + m.group(2),
                          html, count=1, flags=re.S)
        if n != 1:
            raise SystemExit("refresh_embedded: mkt-grid 未找到")
    if market.get("line"):
        html = re.sub(r'<p class="b1-market-line"[^>]*>.*?</p>',
                      '<p class="b1-market-line">%s</p>' % market["line"],
                      html, count=1, flags=re.S)
    # 持仓跟踪：配对卡（卡+撤退预警）+ 已卖出，整段当日替换
    exit_html = data.get("hold_exit_html") or {}
    cards = re.findall(r'<div class="track-card">.*?(?=<div class="track-card">|\Z)',
                       data.get("hold_active_html") or "", re.S)
    # active 卡按 data-track-badge 取代码配预警
    pairs = []
    for card in cards:
        m = re.search(r'data-track-badge="(\d{6})"', card)
        code = m.group(1) if m else ""
        pairs.append('<div class="track-pair">%s%s</div>'
                     % (card.strip(), exit_html.get(code, "")))
    if pairs:
        seg = ("\n        ".join(pairs)
               + '\n        <h3 class="track-sold-h">已卖出</h3>\n        '
               + (data.get("hold_exited_html") or ""))
        pat = re.compile(r'<div class="track-pair">.*?(?=</section>)', re.S)
        html, n = pat.subn(lambda _: seg + "\n      ", html, count=1)
        if n != 1:
            raise SystemExit("refresh_embedded: 持仓配对区未找到")
    hs = data.get("hold_summary") or {}
    if hs:
        summary = (
            '<span class="track-pill">在跟 <b class="num">%s</b>&nbsp;只 · '
            '5 个席位已满</span>'
            '<span class="track-pill hold">持有 <b class="num">%s</b>&nbsp;只</span>'
            '<span class="track-pill watch">观望 <b class="num">%s</b>&nbsp;只</span>'
            '<span class="track-pill sell">卖出 <b class="num">%s</b>&nbsp;只 · '
            '已退出</span>' % (hs.get("active"), hs.get("hold"),
                               hs.get("watch"), hs.get("sell")))
        html = re.sub(r'(<div class="track-summary" data-track-summary '
                      r'aria-label=")[^"]*(">).*?(</div>)',
                      lambda m: m.group(1) + date_md + "信号汇总" + m.group(2)
                      + summary + m.group(3), html, count=1, flags=re.S)
    html = re.sub(r'(<span id="track-status">)收盘价 · [^<]*(</span>)',
                  lambda m: m.group(1) + "收盘价 · " + date_md + m.group(2),
                  html, count=1)
    # 准确率走势 / 掉出前30 / 次日涨幅表头
    sb = data.get("static_blocks") or {}
    if sb.get("acc_trend"):
        html, n = re.subn(r'(<div class="card b1-acc">).*?(</div>\s*<div class="card)',
                          lambda m: m.group(1) + sb["acc_trend"] + m.group(2),
                          html, count=1, flags=re.S)
        if n != 1:
            # 走势卡后可能不是 card，退回按 acc-note 锚
            html, n = re.subn(r'(<div class="card b1-acc">).*?(<p class="acc-note">)',
                              lambda m: m.group(1) + sb["acc_trend"]
                              + m.group(2), html, count=1, flags=re.S)
        if n != 1:
            raise SystemExit("refresh_embedded: 准确率走势卡未找到")
    if sb.get("dropped30") is not None:
        html = re.sub(r'<p class="list-note">掉出前30.*?</p>',
                      '<p class="list-note">%s</p>' % sb["dropped30"],
                      html, count=1, flags=re.S)
    if sb.get("cand_ret_header"):
        html = re.sub(r'(<th scope="col" class="num">)\d\d-\d\d 涨幅(</th>)',
                      lambda m: m.group(1) + sb["cand_ret_header"]
                      + m.group(2), html, count=1)
    # 统计格：已去掉当日涨停数 / 可买数（widget 与模拟错误提示）
    excluded = data.get("excluded_limit_up")
    if excluded is not None:
        html = re.sub(r'(<div class="n num">)\d+(</div>\s*<div class="l">已去掉当日涨停)',
                      lambda m: m.group(1) + str(excluded) + m.group(2),
                      html, count=1)
    buyable = data.get("buyable_n")
    if buyable is not None:
        html = re.sub(r'(data-count="universe">)[\d,]+(&nbsp;只</div>)',
                      lambda m: m.group(1) + f"{int(buyable):,}" + m.group(2),
                      html, count=1)
        html = re.sub(r'只能\s*<span class="nb">模拟</span>\s*可买的 [\d,]+&nbsp;只',
                      '只能<span class="nb">模拟</span>可买的 %s&nbsp;只'
                      % f"{int(buyable):,}", html, count=1)
        html = re.sub(r'搜索股票（全部可买 [\d,]+&nbsp;只',
                      '搜索股票（全部可买 %s&nbsp;只' % f"{int(buyable):,}",
                      html, count=1)
    # JS 数据字面量：window 守卫（远程新数据优先）+ 当日兜底
    guarded = {
        "CANDIDATES": data.get("candidates"), "PRICES0": data.get("prices0"),
        "INST0": data.get("inst0"), "CHARTS": data.get("charts"),
        "PICKS": data.get("picks"), "TRACK": data.get("track"),
        "SIM_UNIVERSE_RAW": data.get("sim_universe_raw"),
        "FUNNEL": data.get("funnel"), "ANALYSIS": data.get("analysis"),
        "WD_DATA": data.get("wd_data"), "SIX_GRADE": data.get("six_grade"),
        "INTERP": data.get("interp"), "PAN_SIGNAL": data.get("pan_signal"),
        "HOLDING_CODES": data.get("holding_codes"),
        "STAYED_CODES": data.get("stayed_codes"),
    }
    for name, val in guarded.items():
        if val is None:
            raise SystemExit("refresh_embedded: app-data 缺 %s" % name)
        html = replace_var(html, name,
                           "window.%s || %s" % (name, _js(val)))
    html = replace_var(
        html, "ANALYSIS_DATE",
        '(window.APP_DATA && window.APP_DATA.analysis_date) || %s'
        % _js(data.get("analysis_date") or iso))
    rec = data.get("record") or {}
    html = replace_var(html, "REC_DAYS",
                       "(window.RECORD && window.RECORD.days) || %s"
                       % _js(rec.get("days") or []))
    html = replace_var(html, "REC_PENDING",
                       "(window.RECORD && window.RECORD.pending) || %s"
                       % _js(rec.get("pending") or {}))
    html = replace_var(html, "REC_HOLD",
                       "(window.RECORD && window.RECORD.hold) || %s"
                       % _js(rec.get("hold") or {}))
    html = replace_var(html, "REC_IDX_BASE",
                       "(window.RECORD && window.RECORD.idx_base) || %s"
                       % _js(rec.get("idx_base")))
    if data.get("max_prob") is not None:
        html = replace_var(html, "MAX_PROB",
                           "(window.APP_DATA && window.APP_DATA.max_prob) "
                           "|| %s" % _js(round(float(data["max_prob"]), 4)))
    bt = data.get("accuracy_backtest") or {}
    if bt:
        html = replace_var(html, "MODEL_ACC", _js({
            "version": bt.get("version"),
            "main": round((bt.get("oc") or 0) / 100, 4),
            "main2026": round((bt.get("main2026") or 0) / 100, 4),
            "orig": round((bt.get("old") or 0) / 100, 4)}))
    # 自选详情里写死的本期日期改认 app-data（防空间导出带回旧日期）
    dyn = "' + ((window.APP_DATA && window.APP_DATA.date_md) || \"\") + '"
    html = html.replace('style="margin:0;">12 月 11 日</span>',
                        'style="margin:0;">' + dyn + '</span>')
    html = html.replace('这只不在 12 月 11 日可买名单里',
                        '这只不在 ' + dyn + '可买名单里')
    # 数据区注释日期/计数跟当日走（grep 旧日期不留本期注释）
    html = re.sub(r'数据（\d{4}-\d{2}-\d{2} 一期', '数据（%s 一期' % iso, html)
    html = re.sub(r'\[(\d{4}-\d{2}-\d{2}) 收盘价', '[%s 收盘价' % iso, html)
    html = re.sub(r'机构席位（龙虎榜上榜标记）：\d{4}-\d{2}-\d{2} ',
                  '机构席位（龙虎榜上榜标记）：%s ' % iso, html)
    html = re.sub(r'筛选漏斗总账（\d{4}-\d{2}-\d{2}）',
                  '筛选漏斗总账（%s）' % iso, html)
    html = re.sub(r'优选前 5 近 24 个交易日真实序列（截至 \d{4}-\d{2}-\d{2}）',
                  '优选前 5 近 24 个交易日真实序列（截至 %s）' % iso, html)
    html = re.sub(r'盘中信号分（\d{4}-\d{2}-\d{2}，满分10',
                  '盘中信号分（%s，满分10' % iso, html)
    if buyable is not None:
        html = re.sub(r'全部可买股 [\d,]+ 只（\d{4}-\d{2}-\d{2}，',
                      '全部可买股 %s 只（%s，' % (f"{int(buyable):,}", iso),
                      html)
    html = re.sub(r'数据为 \d{4}-\d{2}-\d{2} analysis 的 exit 字段',
                  '数据为 %s analysis 的 exit 字段' % iso, html)

    # 信号结算计数跟战绩账本走（旧静态 6/19、2/5 曾停在 12-11）
    rec_hold = (data.get("record") or {}).get("hold") or {}
    if rec_hold:
        html = re.sub(r'信号结算：持有 <b class="num">\d+/\d+</b>；卖出 '
                      r'<b class="num">\d+/\d+</b>。',
                      '信号结算：持有 <b class="num">%s/%s</b>；卖出 '
                      '<b class="num">%s/%s</b>。'
                      % (rec_hold.get("holdRight"), rec_hold.get("holdN"),
                         rec_hold.get("sellRight"), rec_hold.get("sellN")),
                      html, count=1)
    # JS 文案里写死的本期日期改认 app-data（只换首次出现的旧写法）
    dyn_dq = '" + ((window.APP_DATA && window.APP_DATA.date_md) || "") + "'
    html = html.replace('——12 月 11 日资金流数据未到',
                        '——' + dyn_dq + '资金流数据未到')
    html = html.replace('（12 月 11 日一根同样待接入）',
                        '（' + dyn_dq + '一根同样待接入）')
    # 修复上一版单引号拼接写进双引号字符串的坏语法（幂等）
    html = html.replace("——' + ((window.APP_DATA && window.APP_DATA.date_md) || \"\") + '资金流",
                        '——' + dyn_dq + '资金流')
    html = html.replace("（' + ((window.APP_DATA && window.APP_DATA.date_md) || \"\") + '一根",
                        '（' + dyn_dq + '一根')
    html = html.replace('（12 月 11 日收盘后信号', '（' + dyn_dq + '收盘后信号')
    html = html.replace("（' + ((window.APP_DATA && window.APP_DATA.date_md) || \"\") + '收盘后信号",
                        '（' + dyn_dq + '收盘后信号')
    html = re.sub(r'自选数据：\d+ 月 \d+ 日分析快照',
                  '自选数据：%s 分析快照' % date_md, html)
    html = html.replace('"行情没拉到，显示 12 月 11 日收盘价"',
                        '"行情没拉到，显示 " + '
                        '((window.APP_DATA && window.APP_DATA.date_md) || "")'
                        ' + "收盘价"')
    html = html.replace('"12 月 11 日收盘后评级"',
                        '((window.APP_DATA && window.APP_DATA.date_md) || "")'
                        ' + "收盘后评级"')
    html = html.replace(
        '"</b>；同期上证指数（12 月 1 日收盘到 12 月 11 日收盘）<b class=\'num\'>"',
        '"</b>；同期上证指数（12-01 收盘到 " + '
        'REC_DAYS[REC_DAYS.length - 1].settle.slice(5) + '
        '" 收盘）<b class=\'num\'>"')
    return html


def main():
    day = sys.argv[sys.argv.index("--date") + 1] if "--date" in sys.argv else ""
    with open(APP_DATA, encoding="utf-8") as f:
        payload = f.read()
    m = re.search(r'window\.APP_DATA\s*=\s*(\{.*?\});\s*\n', payload, re.S)
    if not m:
        raise SystemExit("refresh_embedded: app-data.js 无 APP_DATA")
    data = json.loads(m.group(1))
    date = str(data.get("date") or "")
    if day and date != day:
        raise SystemExit(f"refresh_embedded: app-data 日期 {date} != 目标 {day}")
    if "综合分" in payload:
        raise SystemExit("refresh_embedded: app-data 含综合分，拒绝内嵌")
    cands = data.get("candidates") or []
    if not cands or cands[0].get("prob") is None:
        raise SystemExit("refresh_embedded: candidates 为空或 prob 缺失")
    top1 = cands[0]

    with open(INDEX, encoding="utf-8") as f:
        html = f.read()

    sys.path.insert(0, HERE)
    from adapt_index import strip_composite, UPDATER, LOADER
    html = strip_composite(html)
    # 页面更新器模板跟 adapt_index 走（2026-12-15 全板块更新器）：
    # index 末尾的更新器脚本整块换成模板，防两处更新器漂移。
    _m = re.search(r"<script>\s*/\* APP 数据更新器.*?</script>\s*(?=</body>)",
                   html, re.S)
    if not _m:
        raise SystemExit("refresh_embedded: 更新器脚本未找到")
    html = html[:_m.start()] + UPDATER.strip() + "\n" + html[_m.end():]
    html = strip_composite(html)
    # 更新器同日也刷静态钩子（内嵌数据与静态文案可能差一期）
    html = html.replace("if (!d.date || !embNorm || d.date <= embNorm) return;",
                        "if (!d.date || !embNorm || d.date < embNorm) return;")

    # 加载器模板跟 adapt_index 走（2026-12-16 指纹加载器）：整块换掉，
    # 防 index 里的旧加载器只比日期、拉不到同日修订版。
    _lm = re.search(r"    <script>\s*/\* 每日数据(?:国内优先|三线路并行竞速)自动拉取.*?</script>\n",
                    html, re.S)
    if not _lm:
        raise SystemExit("refresh_embedded: 加载器脚本未找到")
    html = html[:_lm.start()] + LOADER + html[_lm.end():]

    iso = f"{date[:4]}-{date[4:6]}-{date[6:]}"
    fp = data.get("fp") or ""
    if '<meta name="app-embedded-fp"' in html:
        html, _n = re.subn(r'<meta name="app-embedded-fp" content="[^"]*">',
                           f'<meta name="app-embedded-fp" content="{fp}">', html, count=1)
    else:
        html, _n = re.subn(r'(<meta name="app-embedded-date" content="[^"]*">)',
                           r'\g<1>' + f'\n    <meta name="app-embedded-fp" content="{fp}">',
                           html, count=1)
        if _n != 1:
            raise SystemExit("refresh_embedded: app-embedded-date meta 缺失(fp)")
    html, n = re.subn(r'<meta name="app-embedded-date" content="[^"]*">',
                      f'<meta name="app-embedded-date" content="{iso}">', html, count=1)
    if n != 1:
        raise SystemExit("refresh_embedded: app-embedded-date meta 缺失")

    body = payload.strip().replace("</script", "<\\/script")
    block = (f"{START}\n    <script>\n    /* 内嵌快照 {date}：与 data/app-data.js 同源，"
             f"每日管线自动刷新（refresh_embedded_snapshot.py） */\n{body}\n"
             f"    </script>\n    {END}\n    ")
    if START in html and END in html:
        html = re.sub(re.escape(START) + r".*?" + re.escape(END) + r"\n\s*",
                      lambda _: block, html, count=1, flags=re.S)
    else:
        anchor = '<script src="data/app-data.js"></script>'
        if html.count(anchor) != 1:
            raise SystemExit("refresh_embedded: app-data 外链锚点异常")
        html = html.replace(anchor, block + anchor, 1)

    # 静态兜底：优选速览 + 新进/掉出（JS 关/更新器未跑时也不挂旧名）
    html = re.sub(r'(<p class="w-title">)优选第 1 名 · [^<]+(</p>)',
                  r'\g<1>优选第 1 名 · ' + top1["name"] + r'\g<2>', html, count=1)
    html = re.sub(r'(<div class="w-big num">)[^<]+<small>[^<]*</small>(</div>)',
                  r'\g<1>' + ("%.1f" % (float(top1["prob"]) * 100)) +
                  r'<small>% 模型概率</small>\g<2>', html, count=1)
    bc = data.get("board_change")
    if bc:
        names = lambda rows: "、".join(r["name"] for r in rows) if rows else "无"
        line = (f'<p class="board-change-line"><b>新进前5：</b>{names(bc.get("new_top5"))}；'
                f'<b>掉出前5：</b>{names(bc.get("dropped_top5"))}。</p>')
        html = re.sub(r'<p class="board-change-line">.*?</p>', lambda _: line,
                      html, count=1, flags=re.S)

    html = apply_static_blocks(html, data)
    html = apply_sections(html, data)
    assert "综合分" not in html, "refresh_embedded: 综合分残留"
    assert f'app-embedded-date" content="{iso}"' in html
    seg = html[html.index(START):html.index(END)]
    assert top1["name"] in seg and date in seg, "refresh_embedded: 内嵌块缺第1名/日期"

    tmp = INDEX + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(html)
    os.replace(tmp, INDEX)
    # APP assets 两份同步（2026-12-15）：打包内嵌 index/app-data 跟当日走，
    # 不等发版时才拷（旧 assets 曾停在旧快照）。
    import shutil
    for assets in (os.path.join(APP_ROOT, "android", "app", "src", "main",
                                "assets"),
                   os.path.join(os.path.dirname(APP_ROOT), "android-app",
                                "android", "app", "src", "main", "assets")):
        if os.path.isdir(assets):
            shutil.copyfile(INDEX, os.path.join(assets, "index.html"))
            os.makedirs(os.path.join(assets, "data"), exist_ok=True)
            shutil.copyfile(APP_DATA,
                            os.path.join(assets, "data", "app-data.js"))
    print(f"refresh_embedded: index.html 内嵌快照={date} 第1名={top1['name']} "
          f"{float(top1['prob'])*100:.1f}% ({len(html.encode('utf-8'))} bytes)")


if __name__ == "__main__":
    main()
