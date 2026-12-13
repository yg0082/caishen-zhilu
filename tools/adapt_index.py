#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把导出的财神指路空间 HTML 改造成 GitHub APP 的 index.html。

输入：~/workspace/your_files/agu-jue-ce-da-mo-xing-ke-shi-hua/agu-jue-ce-da-mo-xing-ke-shi-hua.html
     （artifact.export 的原样导出，不改动原文件）
输出：github-app/index.html

改造内容（只做这几处，不改页面样式与逻辑）：
  1. 加 <meta name="app-embedded-date"> 记录内嵌快照日期（2026-12-08）。
  2. 在主脚本前插入 <script src="data/app-data.js"> + 每日数据加载器（国内 8080 优先、
     CF 备用，拉到新日期存 localStorage 刷新一次），每日生成的新数据由此进入页面。
  3. 六个数据变量改成 window.X || <内嵌> 守卫：app-data.js 存在时用新数据，
     不存在（或加载失败）时回退到内嵌的 2026-12-04 快照。
  4. 给静态内容加 data-* 钩子（准确率、数量、日期、持仓汇总、页脚），供更新器用。
  5. 在 </body> 前追加更新器脚本：当 app-data.js 的日期新于内嵌日期时，
     刷新静态部分（准确率、数量、日期、持仓卡片、页脚），再调 quoteRefresh() 重拉实时价。
     JS 渲染的部分（候选表、优选、图形）不需要更新器——守卫已让主脚本直接用新数据渲染。
  6. 设置页白色版本行只显示「版本 X」：空间导出若仍是「最新版本」标签，固定改回「版本」，
     并断言最终只有一处正确标签（绿色「已是最新版本。」提示不受影响）。
  7. 字体大小小/大档必须全页 zoom 缩放：只改 body font-size 时写死 px 的元素几乎不变，
     用户实测点小/标准/大没反应；空间导出若是旧 CSS，固定补上 zoom 并断言。
  8. 账号系统 4.0（2026-12-13）：调用 account_patch.apply_account_patch 注入
     登录/注册/同步码、自选云同步、未登录遮罩并断言，防每日刷新冲掉。

用法：venv/bin/python tools/adapt_index.py [--export PATH] [--out PATH]
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
APP_ROOT = os.path.dirname(HERE)
DEFAULT_EXPORT = os.path.expanduser(
    "~/workspace/your_files/agu-jue-ce-da-mo-xing-ke-shi-hua/"
    "agu-jue-ce-da-mo-xing-ke-shi-hua.html"
)
DEFAULT_OUT = os.path.join(APP_ROOT, "index.html")
EMBEDDED_DATE = "2026-12-11"

UPDATER = r"""
<script>
/* APP 数据更新器：data/app-data.js 的日期新于内嵌快照时，刷新写死在 HTML 里的静态部分。
   JS 渲染的部分（候选表、优选推荐、六剑图形）已由 window.X || 内嵌 守卫直接用新数据渲染，
   这里只处理静态内容：准确率、数量、日期、持仓汇总、持仓卡片、页脚。最后调 quoteRefresh()
   重新拉取实时价，填进新换上的持仓卡片。 */
(function () {
  if (!window.APP_DATA) return;
  var emb = document.querySelector('meta[name="app-embedded-date"]');
  var embDate = emb ? emb.getAttribute('content') : '';
  var d = window.APP_DATA;
  /* 日期格式要先归一：d.date 是 20261208（无横线），meta 是 2026-12-08（有横线），
     直接字符串比会把同日误判成更新、每次加载都重排持仓卡片（2026-12-09 网页版
     持仓卡片被挪到撤退预警下面、用户说顶部持有/观望不见了，就是这个 bug）。 */
  var embNorm = embDate.replace(/-/g, '');
  if (!d.date || !embNorm || d.date <= embNorm) return;  /* 同日或更旧不刷新 */
  var $ = function (s) { return document.querySelector(s); };
  var pct = function (v) { return (v * 100).toFixed(2) + '%'; };
  var fmtDate = function (yyyymmdd) {
    return yyyymmdd.slice(0, 4) + '-' + yyyymmdd.slice(4, 6) + '-' + yyyymmdd.slice(6);
  };
  /* 准确率：标题数字 + 口径说明（实盘结算放前面，v3 回测放后面） */
  var acc = $('[data-acc="oc"]');
  if (acc && d.accuracy_live) acc.textContent = pct(d.accuracy_live.oc);
  var note = $('[data-note="accuracy"]');
  if (note && d.accuracy_live && d.accuracy_backtest) {
    note.innerHTML = '<b>准确率口径：</b>实盘结算（' + fmtDate(d.accuracy_live.settle_date) +
      ' 结算，' + d.accuracy_live.n + ' 笔）：主口径（开盘买、收盘看）' + pct(d.accuracy_live.oc) +
      '，原口径（收盘到收盘）' + pct(d.accuracy_live.old) + '；' +
      d.accuracy_backtest.note + '：主口径 ' + d.accuracy_backtest.oc +
      '%（2026 年 ' + d.accuracy_backtest.main2026 + '%），原口径 ' +
      d.accuracy_backtest.old + '%——按规则选，选出来多少就是多少，目前还谈不上有把握。';
  }
  /* 数量 */
  var uni = $('[data-count="universe"]');
  if (uni && d.universe != null) uni.textContent = Number(d.universe).toLocaleString('en-US') + ' 只';
  var cand = $('[data-count="candidates"]');
  if (cand && d.candidates) cand.textContent = d.candidates.length + ' 只';
  /* 日期与状态 */
  var sub = $('[data-issue-date]');
  if (sub && d.date_md && d.candidates) {
    sub.innerHTML = '综合分（满分 10）· ' + d.date_md + '一期 · 候选股 <b class="num">' +
      d.candidates.length + '</b> 只';
  }
  var st = $('[data-model-status]');
  if (st && d.model_status) st.textContent = d.model_status;
  var hd = $('[data-hold-date]');
  if (hd && d.date_zh) hd.textContent = '信号更新于 ' + d.date_zh + '收盘后';
  var ts = document.getElementById('track-status');
  if (ts && d.date_md) ts.textContent = '收盘价 · ' + d.date_md;
  /* 持仓汇总 pills */
  var sum = $('[data-track-summary]');
  if (sum && d.hold_summary) {
    var hs = d.hold_summary;
    sum.setAttribute('aria-label', d.date_md + '信号汇总');
    sum.innerHTML =
      '<span class="track-pill">在跟 <b class="num">' + hs.active + '</b> 只 · 5 个席位已满</span>' +
      '<span class="track-pill hold">持有 <b class="num">' + hs.hold + '</b> 只</span>' +
      '<span class="track-pill watch">观望 <b class="num">' + hs.watch + '</b> 只</span>' +
      '<span class="track-pill sell">卖出 <b class="num">' + hs.sell + '</b> 只 · 已退出</span>';
  }
  /* 持仓卡片（2026-12-09 配对版式）：空间改成每只在跟股票一个 .track-pair，里面
     是它的持仓跟踪卡 + 它自己的撤退预警（.exit-stock）。更新器换卡时也要保持配对：
     先把现有撤退预警按代码（data-analysis-code）收起来，再按新卡片的顺序，把每只
     的预警挪回它卡片下面、包进同一个 .track-pair；新进的票没有旧预警，就只有卡片
     （等下次网页同步才有预警块）。撤退预警内容本身是快照里的——app-data.js 没有
     撤退信号数据，所以预警文案仍是旧一期的，只保证配对和顺序不错（旧版式下预警整
     块也是快照的，同样滞后一天）。已卖出的放“已卖出”标题后。 */
  var b4 = document.getElementById('board4');
  if (b4 && (d.hold_active_html || d.hold_exited_html)) {
    var h3 = null;
    Array.prototype.forEach.call(b4.querySelectorAll('h3'), function (h) {
      if (h.textContent.trim() === '已卖出') h3 = h;
    });
    if (!h3) {
      h3 = document.createElement('h3');
      h3.setAttribute('style', 'font-size:16px;margin:24px 0 10px;');
      h3.textContent = '已卖出';
      b4.appendChild(h3);
    }
    var exitByCode = {};
    Array.prototype.forEach.call(b4.querySelectorAll('.exit-stock'), function (el) {
      var head = el.querySelector('[data-analysis-code]');
      if (head) exitByCode[head.getAttribute('data-analysis-code')] = el;
    });
    /* 拆掉旧配对和所有持仓卡片。撤退预警节点已收进 exitByCode，拆下来只是脱离
       文档，节点本身还在，稍后按新卡片重新配对插回；已卖出的票不再是在跟，不配。 */
    Array.prototype.forEach.call(b4.querySelectorAll('.track-pair'), function (p) { p.remove(); });
    Array.prototype.forEach.call(b4.querySelectorAll('.track-card'), function (c) { c.remove(); });
    var tmp = document.createElement('div');
    if (d.hold_active_html) {
      tmp.innerHTML = d.hold_active_html;
      var cards = [];
      while (tmp.firstChild) {
        var n = tmp.removeChild(tmp.firstChild);
        if (n.nodeType === 1) cards.push(n);
      }
      cards.forEach(function (card) {
        var badge = card.querySelector ? card.querySelector('[data-track-badge]') : null;
        var code = badge ? badge.getAttribute('data-track-badge') : null;
        var pair = document.createElement('div');
        pair.className = 'track-pair';
        pair.appendChild(card);
        if (code && exitByCode[code]) pair.appendChild(exitByCode[code]);
        h3.parentNode.insertBefore(pair, h3);
      });
    }
    if (d.hold_exited_html) {
      tmp.innerHTML = d.hold_exited_html;
      var ref = h3.nextSibling;
      while (tmp.firstChild) h3.parentNode.insertBefore(tmp.firstChild, ref);
    }
  }
  /* 页脚 */
  var ft = $('[data-updated]');
  if (ft && d.date) {
    var fd = fmtDate(d.date);
    ft.textContent = '数据为 ' + fd + ' 核实的快照（最新一期 ' + fd +
      ' 选股，图形为近 24 个交易日真实日线与模型指标；本期次日结果待下一交易日收盘后结算）；' +
      '每个交易日收盘后自动补数据、重训、出新名单。本页只做模拟跟踪，不构成投资建议。';
  }
  /* 新卡片里的实时价重新拉一遍 */
  if (typeof quoteRefresh === 'function') quoteRefresh();
})();
</script>
"""


LOADER = r"""    <script>
    /* 每日数据国内优先自动拉取（2026-12-12）：页面打开后先拉联通云 8080 的
       data/app-data.js（3 秒超时），失败换 CF 国外线路；拉到的日期新于当前
       数据就存 localStorage 并刷新一次，刷新时在主脚本前 eval 缓存，
       靠 window.X || 内嵌 守卫用新数据渲染。拉不到就用内嵌快照，不报错。
       https 页面不能拉 http（混合内容拦截），直接走 CF；APP 的 file:// 页面走国内优先。 */
    (function () {
      var KEY = 'cs_app_data_cache_v1';
      function dateOf(t) {
        var m = /window\.APP_DATA\s*=\s*\{\s*"date"\s*:\s*"(\d{8})"/.exec(t || '');
        return m ? m[1] : '';
      }
      function embDate() {
        var emb = document.querySelector('meta[name="app-embedded-date"]');
        return emb ? emb.getAttribute('content').replace(/-/g, '') : '';
      }
      try {
        var cached = localStorage.getItem(KEY);
        if (cached) {
          var cd = dateOf(cached);
          var cur = (window.APP_DATA && window.APP_DATA.date) || '';
          if (cd && cd > cur && cd > embDate()) { (0, eval)(cached); }
          else if (cd && cd <= embDate()) { localStorage.removeItem(KEY); }
        }
      } catch (e) {}
      function fetchText(url, ms) {
        return new Promise(function (res, rej) {
          var ctrl = ('AbortController' in window) ? new AbortController() : null;
          var to = setTimeout(function () { if (ctrl) ctrl.abort(); rej(new Error('timeout')); }, ms);
          fetch(url, { signal: ctrl ? ctrl.signal : undefined, cache: 'no-store' }).then(function (r) {
            clearTimeout(to);
            if (!r.ok) throw new Error('http ' + r.status);
            return r.text();
          }).then(res, rej);
        });
      }
      function tryLoad() {
        var cur = (window.APP_DATA && window.APP_DATA.date) || '';
        var base = cur > embDate() ? cur : embDate();
        var urls = [];
        if (location.protocol !== 'https:') urls.push('http://59.80.20.126:8080/data/app-data.js?t=' + Date.now());
        urls.push('https://caishen.yanggang.eu.org/data/app-data.js?t=' + Date.now());
        var i = 0;
        (function next() {
          if (i >= urls.length) return;
          fetchText(urls[i++], 3000).then(function (t) {
            var d = dateOf(t);
            if (d && d > base && t.length < 2000000 && t.indexOf('window.APP_DATA') >= 0) {
              var saved = false;
              try { localStorage.setItem(KEY, t); saved = dateOf(localStorage.getItem(KEY)) === d; } catch (e) {}
              var already = false;
              try { already = sessionStorage.getItem('cs_reloaded_for') === d; sessionStorage.setItem('cs_reloaded_for', d); } catch (e) {}
              if (saved && !already) location.reload();
            } else if (!d) { next(); }
          }).catch(next);
        })();
      }
      if (document.readyState === 'complete') setTimeout(tryLoad, 300);
      else window.addEventListener('load', function () { setTimeout(tryLoad, 300); });
    })();
    </script>
"""


def replace_once(html, old, new, label):
    if html.count(old) != 1:
        raise SystemExit("adapt failed: %s 出现 %d 次（应为 1 次）: %r" % (label, html.count(old), old[:80]))
    return html.replace(old, new, 1)


def main():
    export = sys.argv[sys.argv.index("--export") + 1] if "--export" in sys.argv else DEFAULT_EXPORT
    out = sys.argv[sys.argv.index("--out") + 1] if "--out" in sys.argv else DEFAULT_OUT
    with open(export, encoding="utf-8") as f:
        html = f.read()

    # 1. 内嵌日期 meta（放在 viewport 之后；导出已带该 meta 时只改日期，不重复插）
    if '<meta name="app-embedded-date"' in html:
        html = re.sub(
            r'<meta name="app-embedded-date" content="[^"]*">',
            '<meta name="app-embedded-date" content="%s">' % EMBEDDED_DATE,
            html, count=1,
        )
    else:
        html = replace_once(
            html,
            '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />',
            '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />\n'
            '    <meta name="app-embedded-date" content="%s">' % EMBEDDED_DATE,
            "viewport meta",
        )

    # 2. app-data.js 在主内联脚本之前加载
    #    导出文件里只有两个 <script>：第一个是 <script src="...">（行情 JSONP 用的空脚本？不，
    #    实际是主内联脚本前的那个 <script> 标签）。用“第二个 <script>”定位主脚本。
    first = html.find("<script")
    second = html.find("<script", first + 1)
    if second < 0:
        raise SystemExit("adapt failed: 只找到一个 <script>")
    html = html[:second] + '<script src="data/app-data.js"></script>\n' + LOADER + '    ' + html[second:]

    # 3. 六个数据变量加 window.X || 守卫
    for name in ["CANDIDATES", "PRICES0", "INST0", "CHARTS", "PICKS", "TRACK"]:
        html = replace_once(html, "var %s = " % name, "var %s = window.%s || " % (name, name), "var %s" % name)

    # 4. 静态内容钩子
    html = replace_once(html, '<div class="n num">3,002&nbsp;只</div>',
                        '<div class="n num" data-count="universe">3,002&nbsp;只</div>', "universe count")
    html = replace_once(html, '<div class="n num">30&nbsp;只</div><div class="l">候选股</div>',
                        '<div class="n num" data-count="candidates">30&nbsp;只</div><div class="l">候选股</div>', "candidates count")
    # 决策准确率统计格: 数值跟模型走 (MODEL_ACC), 锚点只认结构不认数字
    html, _n = re.subn(
        r'<div class="n red num" data-model-acc="main">[^<]*</div>',
        '<div class="n red num" data-model-acc="main" data-acc="oc">45.71%</div>',
        html, count=1)
    if _n != 1:
        raise SystemExit("adapt failed: accuracy main 出现 %d 次" % _n)
    html = replace_once(html, '<li><b>准确率口径：</b>',
                        '<li data-note="accuracy"><b>准确率口径：</b>', "accuracy note")
    html = replace_once(html, '<p class="w-sub">',
                        '<p class="w-sub" data-issue-date>', "issue date")
    html = replace_once(html, '<p class="w-status">',
                        '<p class="w-status" data-model-status>', "model status")
    html = replace_once(html, '<span class="sub">信号更新于',
                        '<span class="sub" data-hold-date>信号更新于', "hold date")
    html = replace_once(html, '<div class="track-summary" aria-label=',
                        '<div class="track-summary" data-track-summary aria-label=', "track summary")
    html = replace_once(html, '<footer>',
                        '<footer data-updated>', "footer")

    # 5. 更新器脚本放在 </body> 前
    html = replace_once(html, '</body>', UPDATER.strip() + '\n</body>', "</body>")

    # 6. 白色版本行标签防回退（2026-12-12 用户定：只写「版本 X」，不写「最新版本 X」）
    old_label = '最新版本 <span class="num" id="set-ver-app">'
    new_label = '版本 <span class="num" id="set-ver-app">'
    if old_label in html:
        html = replace_once(html, old_label, new_label, "white version label")
    if html.count(new_label) != 1 or old_label in html:
        raise SystemExit(
            "adapt failed: 白色版本行标签应为「版本」且只出现 1 次，实际正确标签 %d 次、旧标签 %d 次"
            % (html.count(new_label), html.count(old_label))
        )
    html = html.replace('「最新版本」一行', '「版本」一行')
    html = html.replace('不写进「最新版本」行', '不写进「版本」行')

    # 7. 字体大小防回退（2026-12-12 用户实测：只改 body 字号时点小/标准/大没反应）
    for old_css, new_css in [
        ('html[data-font="small"] body { font-size: 14.5px; }',
         'html[data-font="small"] body { font-size: 14.5px; zoom: 0.9; }'),
        ('html[data-font="large"] body { font-size: 17.5px; }',
         'html[data-font="large"] body { font-size: 17.5px; zoom: 1.15; }'),
    ]:
        if old_css in html:
            html = replace_once(html, old_css, new_css, "font zoom css")
        if html.count(new_css) != 1:
            raise SystemExit("adapt failed: 字体缩放 CSS 应只出现 1 次: %r" % new_css)
    html = html.replace(
        '<div class="d">正文基准字号，调完即时生效。</div>',
        '<div class="d">全页字体一起放大缩小，调完即时生效并记住。</div>',
    )

    # 8. 账号系统 4.0 防冲掉（空间导出没有就注入，有就断言齐全）
    sys.path.insert(0, HERE)
    from account_patch import apply_account_patch
    html = apply_account_patch(html)

    with open(out, "w", encoding="utf-8") as f:
        f.write(html)
    print("wrote %s (%d bytes) from %s" % (out, len(html.encode("utf-8")), export))


if __name__ == "__main__":
    main()
