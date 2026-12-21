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
def _embedded_date():
    """内嵌日期跟 app-data 走，不写死（2026-12-15 快照事故）。"""
    try:
        t = open(os.path.join(APP_ROOT, "data", "app-data.js"), encoding="utf-8").read()
        m = re.search(r'"date"\s*:\s*"(\d{4})(\d{2})(\d{2})"', t)
        if m:
            return "%s-%s-%s" % m.groups()
    except OSError:
        pass
    return "2026-12-11"


EMBEDDED_DATE = _embedded_date()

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
  if (!d.date || !embNorm || d.date < embNorm) return;  /* 更旧不刷新；同日刷静态钩子（内嵌快照跟着数据走） */
  var $ = function (s) { return document.querySelector(s); };
  var pct = function (v) { return (v * 100).toFixed(2) + '%'; };
  var fmtDate = function (yyyymmdd) {
    return yyyymmdd.slice(0, 4) + '-' + yyyymmdd.slice(4, 6) + '-' + yyyymmdd.slice(6);
  };
  /* 准确率：widget/统计格「决策准确率」是样本外主口径（model_accuracy
     唯一数据源），绝不能用实盘单期 oc 改写（2026-12-15 曾被改成 0.00%）；
     实盘结算只进口径说明。 */
  var acc = $('[data-acc="oc"]');
  if (acc && d.accuracy_backtest) acc.textContent = d.accuracy_backtest.oc.toFixed(2) + '%';
  var accNum = $('[data-model-acc="mainNum"]');
  if (accNum && d.accuracy_backtest) accNum.textContent = d.accuracy_backtest.oc.toFixed(2);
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
    sub.innerHTML = '模型概率排序 · ' + d.date_md + '一期 · 候选股 <b class="num">' +
      d.candidates.length + '</b> 只';
  }
  var st = $('[data-model-status]');
  if (st && d.model_status) st.textContent = d.model_status;
  /* 新进/掉出前5（2026-12-15）：只认 app-data 的 board_change（生成器
     按当期与上一期 top5 自动对比），查不到上一期整段隐藏，绝不沿用
     内嵌快照里的旧文案（12-11 文案曾挂在 12-14 名单上）。 */
  var bcLine = $('.board-change-line');
  if (bcLine) {
    var bc = d.board_change;
    if (!bc) {
      bcLine.style.display = 'none';
    } else {
      var names = function (rows) {
        return (rows && rows.length)
          ? rows.map(function (r) { return r.name; }).join('、') : '无';
      };
      bcLine.style.display = '';
      bcLine.textContent = '';
      var b1 = document.createElement('b'); b1.textContent = '新进前5：';
      var b2 = document.createElement('b'); b2.textContent = '掉出前5：';
      bcLine.appendChild(b1);
      bcLine.appendChild(document.createTextNode(names(bc.new_top5) + '；'));
      bcLine.appendChild(b2);
      bcLine.appendChild(document.createTextNode(names(bc.dropped_top5) + '。'));
    }
  }
  /* 优选速览 widget（2026-12-15 综合分废除）：第 1 名名字 + 模型概率，
     原静态写死综合分最高分、更新器从不刷新，曾挂旧名旧分。 */
  var wt = $('.widget .w-title'), wb = $('.widget .w-big');
  if (wt && wb && d.picks && d.picks.length && d.candidates) {
    var top1 = d.candidates[d.picks[0].cand || 0];
    if (top1) {
      wt.textContent = '优选第 1 名 · ' + top1.name;
      wb.innerHTML = (top1.prob * 100).toFixed(1) + '<small>% 模型概率</small>';
    }
  }

  /* 静态写死块当日现算（2026-12-15）：资讯/温度/先说清/导语/候选说明/
     一句话/撤退导语/日期钩子/漏斗，全部认 app-data.static_blocks，
     查不到就隐藏，绝不留旧本期文案。 */
  var sb = d.static_blocks || {};
  var setHtml = function (sel, html) { var el = $(sel); if (el && html) el.innerHTML = html; };
  setHtml('.b1-news .news', sb.news);
  setHtml('.b1-temp .temp-grid', sb.temp);
  setHtml('.alert', sb.alert);
  setHtml('.list-note', sb.cand_note);
  setHtml('.exit-intro', sb.exit_intro);
  var leadEl = document.querySelector('#board1 .lead');
  if (leadEl && sb.lead) leadEl.innerHTML = sb.lead;
  Array.prototype.forEach.call(document.querySelectorAll('[data-date-md]'), function (el) { el.textContent = d.date_md; });
  Array.prototype.forEach.call(document.querySelectorAll('[data-date-zh]'), function (el) { el.textContent = d.date_zh; });
  if (sb.funnel) Object.keys(sb.funnel).forEach(function (k) {
    Array.prototype.forEach.call(document.querySelectorAll('[data-funnel="' + k + '"]'), function (el) {
      if (sb.funnel[k] != null) el.textContent = Number(sb.funnel[k]).toLocaleString('en-US');
    });
  });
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
        if (code && d.hold_exit_html && d.hold_exit_html[code]) {
          var exTmp = document.createElement('div');
          exTmp.innerHTML = d.hold_exit_html[code];
          while (exTmp.firstChild) pair.appendChild(exTmp.firstChild);
        } else if (code && exitByCode[code]) pair.appendChild(exitByCode[code]);
        h3.parentNode.insertBefore(pair, h3);
      });
    }
    if (d.hold_exited_html) {
      tmp.innerHTML = d.hold_exited_html;
      var ref = h3.nextSibling;
      while (tmp.firstChild) h3.parentNode.insertBefore(tmp.firstChild, ref);
    }
  }
  /* 全板块当日更新（2026-12-15）：今日强势/打新/大盘/走势/掉出前30/
     表头/统计格/信号结算，全部认 app-data 现算块，查不到不留旧期。 */
  if (d.hot && d.hot.html) { var b5 = document.getElementById('board5'); if (b5) b5.innerHTML = d.hot.html; }
  if (d.ipo && d.ipo.html) { var b6 = document.getElementById('board6'); if (b6) b6.innerHTML = d.ipo.html; }
  if (d.market && d.market.html) { var mg = document.getElementById('mkt-grid'); if (mg) mg.innerHTML = d.market.html; }
  var ms = document.getElementById('mkt-status');
  if (ms && d.date_md) ms.textContent = '大盘 · ' + d.date_md + '收盘';
  if (sb.market_line) {
    var ml = $('.b1-market-line');
    if (ml) { ml.hidden = false; ml.textContent = sb.market_line; }
  }
  if (sb.acc_trend) setHtml('.b1-acc', sb.acc_trend);
  if (sb.dropped30 != null) {
    Array.prototype.forEach.call(document.querySelectorAll('.list-note'), function (el) {
      if (el.textContent.indexOf('掉出前30') === 0) el.textContent = sb.dropped30;
    });
  }
  if (sb.cand_ret_header) {
    Array.prototype.forEach.call(document.querySelectorAll('th'), function (el) {
      if (/^\d\d-\d\d 涨幅$/.test(el.textContent.trim())) el.textContent = sb.cand_ret_header;
    });
  }
  if (d.excluded_limit_up != null) {
    Array.prototype.forEach.call(document.querySelectorAll('.stat-grid .n, .b1-stats .n'), function (el) {
      var lab = el.parentNode && el.parentNode.querySelector('.l');
      if (lab && lab.textContent.indexOf('已去掉当日涨停') >= 0) el.textContent = d.excluded_limit_up;
    });
  }
  if (d.record && d.record.hold) {
    Array.prototype.forEach.call(document.querySelectorAll('#board4 .lead'), function (el) {
      if (el.textContent.indexOf('信号结算') === 0) {
        el.innerHTML = '信号结算：持有 <b class="num">' + d.record.hold.holdRight + '/' + d.record.hold.holdN +
          '</b>；卖出 <b class="num">' + d.record.hold.sellRight + '/' + d.record.hold.sellN + '</b>。';
      }
    });
  }
  Array.prototype.forEach.call(document.querySelectorAll('.list-note'), function (el) {
    el.innerHTML = el.innerHTML.replace(/（\d+ 月 \d+ 日资金流）/g, '（' + d.date_md + '资金流）')
      .replace('主力净流入、概念、公告三项待接入，暂按0分', '概念、公告两项待接入，暂按0分');
  });
  /* 页脚：用户锁定原文，只换日期，其余一字不改（2026-12-15 巡检）。 */
  var ft = $('[data-updated]');
  if (ft && d.date) {
    ft.textContent = '数据为' + fmtDate(d.date) + '最新一期；图形为近24个交易日真实日线与模型指标选取；每个交易日收盘后自动补数据、重训、出新名单。每个指数、每只个股下面各有一张自己的K线(分时/日K/周K/月K/60分等，手动选周期)，默认收起，点展开/收起按钮打开或收起；打开时拉取行情绘制；模型推演，不构成实际投资建议，请谨慎！';
  }
  /* 新卡片里的实时价重新拉一遍 */
  if (typeof quoteRefresh === 'function') quoteRefresh();
})();
</script>
"""


LOADER = r"""    <script>
    /* 每日数据三线路并行竞速自动拉取（2026-12-17 用户批准 4.11）：
       联通云 8080、CF、GitHub Pages 同时拉 data/app-data.js（8 秒超时），
       哪条先返回且日期/指纹更新就用哪条，不再国内线优先傻等；先到的
       是同日同指纹只算确认、继续等其余线路有没有更新的。拉到的日期更新、
       或同日但指纹不同（同日修订版，如两融补齐后重跑），都算新数据：
       存 localStorage 并刷新一次，刷新时在主脚本前 eval 缓存。全部线路
       拉不到且无同日确认时顶部红条提示，禁止静默旧数据。https 页面
       不能拉 http 国内线，按 CF/GitHub 两线路竞速；APP file:// 三线竞速。
       cs-race-v411 */
    (function () {
      var KEY = 'cs_app_data_cache_v1';
      function dateOf(t) {
        var m = /window\.APP_DATA\s*=\s*\{\s*"date"\s*:\s*"(\d{8})"/.exec(t || '');
        return m ? m[1] : '';
      }
      function fpOf(t) {
        var m = /window\.APP_DATA\s*=\s*\{[^}]{0,80}?"fp"\s*:\s*"([0-9a-f]{16})"/.exec(t || '');
        return m ? m[1] : '';
      }
      function embDate() {
        var emb = document.querySelector('meta[name="app-embedded-date"]');
        return emb ? emb.getAttribute('content').replace(/-/g, '') : '';
      }
      function embFp() {
        var emb = document.querySelector('meta[name="app-embedded-fp"]');
        return emb ? emb.getAttribute('content') : '';
      }
      function isNewer(d, fp, bd, bfp) {
        return !!d && (d > bd || (d === bd && !!fp && fp !== bfp));
      }
      try {
        var cached = localStorage.getItem(KEY);
        if (cached) {
          var cd = dateOf(cached), cfp = fpOf(cached);
          if (isNewer(cd, cfp, embDate(), embFp())) { (0, eval)(cached); }
          else if (cd && cd < embDate()) { localStorage.removeItem(KEY); }
          else if (cd && cd === embDate() && cfp && cfp === embFp()) { localStorage.removeItem(KEY); }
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
        var curFp = (window.APP_DATA && window.APP_DATA.fp) || '';
        var base = cur >= embDate() ? cur : embDate();
        var baseFp = cur >= embDate() ? (curFp || embFp()) : embFp();
        var urls = [];
        if (location.protocol !== 'https:') urls.push('http://59.80.20.126:8080/data/app-data.js?t=' + Date.now());
        urls.push('https://caishen.yanggang.eu.org/data/app-data.js?t=' + Date.now());
        urls.push('https://yg0082.github.io/caishen-zhilu/data/app-data.js?t=' + Date.now());
        var confirmed = false, settled = 0, applied = false;
        /* 红条按交易日判断（2026-12-21 用户定，4.12）：应有日期=最近一个
           已过 21:00 更新点的交易日。盘中/21:00 前显示上一交易日数据是
           正常状态，三线路没确认成功也不红条误报；只有当前数据比应有
           日期旧（真旧，或交易日 21:00 后仍无当日数据）才红条。
           节假日表每年更新一次；表外临时休市最多误报一天，真旧必报。 */
        function expectedDataDate(nowMs) {
          var HOLIDAYS = {
            '20260101':1,'20260102':1,'20260216':1,'20260217':1,'20260218':1,'20260219':1,'20260220':1,'20260223':1,
            '20260406':1,'20260501':1,'20260504':1,'20260505':1,'20260619':1,'20260925':1,
            '20261001':1,'20261002':1,'20261005':1,'20261006':1,'20261007':1,
            '20270101':1,'20270205':1,'20270208':1,'20270209':1,'20270210':1,'20270211':1,'20270212':1,
            '20270405':1,'20270503':1,'20270504':1,'20270505':1,'20270609':1,'20270915':1,
            '20271001':1,'20271004':1,'20271005':1,'20271006':1,'20271007':1
          };
          var bj = new Date((nowMs || Date.now()) + 8 * 3600000);
          var d = new Date(Date.UTC(bj.getUTCFullYear(), bj.getUTCMonth(), bj.getUTCDate()));
          if (bj.getUTCHours() < 21) d.setUTCDate(d.getUTCDate() - 1);
          function fmt(x) {
            function p(n) { return (n < 10 ? '0' : '') + n; }
            return '' + x.getUTCFullYear() + p(x.getUTCMonth() + 1) + p(x.getUTCDate());
          }
          for (var i = 0; i < 15; i++) {
            var wd = d.getUTCDay();
            if (wd >= 1 && wd <= 5 && !HOLIDAYS[fmt(d)]) return fmt(d);
            d.setUTCDate(d.getUTCDate() - 1);
          }
          return fmt(d);
        }
        function staleWarn() {
          if (confirmed || applied) return;
          if (base && base >= expectedDataDate()) return; /* 已是应有日期，不误报 */
          try {
            if (document.getElementById('cs-stale-warn')) return;
            var b = document.createElement('div');
            b.id = 'cs-stale-warn';
            b.textContent = '数据未更新到最新，当前显示 ' + (base || '未知日期') + ' 数据，请检查网络后重开';
            /* z-index 57：主页照常警告，低于详情弹窗（58/60），不盖返回/关闭 */
            b.style.cssText = 'position:fixed;top:0;left:0;right:0;z-index:57;background:#b91c1c;color:#fff;font-size:14px;padding:10px 14px;text-align:center';
            document.body.appendChild(b);
          } catch (e) {}
        }
        function applyNew(t, d, fp) {
          if (applied) return;
          applied = true; confirmed = true;
          var saved = false;
          try { localStorage.setItem(KEY, t); saved = dateOf(localStorage.getItem(KEY)) === d && fpOf(localStorage.getItem(KEY)) === fp; } catch (e) {}
          var already = false, mark = d + '_' + fp;
          try { already = sessionStorage.getItem('cs_reloaded_for') === mark; sessionStorage.setItem('cs_reloaded_for', mark); } catch (e) {}
          if (saved && !already) location.reload();
        }
        /* cs-race-v411 三线路并行竞速：首个更新数据即用；同日确认不挡
           其余线路的更新数据；全部结束仍无更新且无确认才红条。 */
        urls.forEach(function (u) {
          fetchText(u, 8000).then(function (t) {
            var d = dateOf(t), fp = fpOf(t);
            if (isNewer(d, fp, base, baseFp) && t.length < 2000000 && t.indexOf('window.APP_DATA') >= 0) {
              applyNew(t, d, fp);
            } else if (d && d === base && fp && fp === baseFp) {
              confirmed = true; /* 线上与当前同日同指纹，已是最新 */
            }
          }).catch(function () {}).then(function () {
            settled++;
            if (settled >= urls.length && !applied && !confirmed) staleWarn();
          });
        });
      }
      if (document.readyState === 'complete') setTimeout(tryLoad, 300);
      else window.addEventListener('load', function () { setTimeout(tryLoad, 300); });
      document.addEventListener('visibilitychange', function () { if (!document.hidden) setTimeout(tryLoad, 300); });
      setInterval(tryLoad, 10 * 60 * 1000);
    })();
    </script>
"""


def replace_once(html, old, new, label):
    if html.count(old) != 1:
        raise SystemExit("adapt failed: %s 出现 %d 次（应为 1 次）: %r" % (label, html.count(old), old[:80]))
    return html.replace(old, new, 1)


def strip_composite(html):
    """2026-12-15 用户拍板：综合分废除，整个 APP 按模型概率。
    空间导出若仍带综合分展示/字段，这里逐处改成概率或去掉，
    成品断言无「综合分」、无 .comp 引用，防每日刷新带回来。
    回测依据：概率排前五主口径 46.43%，综合分排 38.37%。"""
    reps = [
        # 候选表：去掉综合分列（表头+单元格），概率列保留
        ('<th scope="col" class="num">综合分</th>', ''),
        ("""          '<td class="num c-meta" data-label="综合分">' + c.comp.toFixed(1) + "</td>" +\n""", ''),
        # 优选卡片右上角：综合分 -> 模型概率%
        ("""'<span class="pick-score"><span class="s num">' + c.comp.toFixed(1) + '<small> 分</small></span><br><span class="l">综合分 / 10</span></span>'""",
         """'<span class="pick-score"><span class="s num">' + (c.prob * 100).toFixed(1) + '<small>%</small></span><br><span class="l">模型概率</span></span>'"""),
        # 漏斗行 / 模拟搜索行：分数 -> 概率%
        ("""'<span class="fs-side"><span class="fs-comp num">' + stock.comp.toFixed(1) + "<small> 分</small></span>" """,
         """'<span class="fs-side"><span class="fs-comp num">' + (stock.prob * 100).toFixed(1) + "<small>%</small></span>" """),
        ("""'<span class="r-comp num">' + st.comp.toFixed(1) + " 分<small>可买排名第 " + st.rank + "</small></span></button>";""",
         """'<span class="r-comp num">' + (st.prob * 100).toFixed(1) + "%<small>可买排名第 " + st.rank + "</small></span></button>";"""),
        # 人工模拟漂移与文案
        ("var drift = (stock.comp / 10 - 0.52)", "var drift = (stock.prob - 0.52)"),
        ('"；综合分 " + stock.comp.toFixed(1) + "，模型概率 " + fmtProb(stock.prob) +',
         '"；模型概率 " + fmtProb(stock.prob) +'),
        ('"对照优选：它本身就是优选第 " + stock.rank + " 名（综合分 " + stock.comp.toFixed(1) + "）。"',
         '"对照优选：它本身就是优选第 " + stock.rank + " 名（模型概率 " + fmtProb(stock.prob) + "）。"'),
        ('"对照优选：它在候选池第 " + stock.rank + " 名（综合分 " + stock.comp.toFixed(1) +',
         '"对照优选：它在候选池第 " + stock.rank + " 名（模型概率 " + fmtProb(stock.prob) +'),
        ('"对照优选：它不在候选池前 " + FUNNEL.candidateTop30 + "\\u00A0里（综合分 " + stock.comp.toFixed(1) +',
         '"对照优选：它不在候选池前 " + FUNNEL.candidateTop30 + "\\u00A0里（模型概率 " + fmtProb(stock.prob) +'),
        ('"），优选第 " + FUNNEL.top5 + " 名是 " + SIM_STOCKS[FUNNEL.top5 - 1].comp.toFixed(1) + " 分。";',
         '"），优选第 " + FUNNEL.top5 + " 名模型概率 " + fmtProb(SIM_STOCKS[FUNNEL.top5 - 1].prob) + "。";'),
        ('"），优选第 " + FUNNEL.top5 + " 名是 " + SIM_STOCKS[FUNNEL.top5 - 1].comp.toFixed(1) + " 分。";',
         '"），优选第 " + FUNNEL.top5 + " 名模型概率 " + fmtProb(SIM_STOCKS[FUNNEL.top5 - 1].prob) + "。";'),
        ('"，模型概率 " + fmtProb(stock.prob) + "，综合分 " + stock.comp.toFixed(1) + "分";',
         '"，模型概率 " + fmtProb(stock.prob);'),
        # 个股详情 chips / 逐条评分 / 自选
        ("""          if (a.comp != null) chips += '<span class="an-chip">综合分 <b class="num">' + a.comp.toFixed(1) + " / 10</b></span>";\n""", ''),
        ('(a.comp != null ? "；综合分 " + a.comp.toFixed(1) + " / 10" : "") +', '"" +'),
        ("            a.comp = sim.comp;\n", ""),
        ("chipsHtml(sim ? { comp: sim.comp, prob: sim.prob } : {}, meta.ctx)",
         "chipsHtml(sim ? { prob: sim.prob } : {}, meta.ctx)"),
        ("                return st ? st.comp : -1;", "                return st ? st.prob : -1;"),
        ('                (st ? "<span>综合分 " + st.comp.toFixed(1) + "</span>" : "") + "</span>" +',
         '                "</span>" +'),
        ('\'<span class="r-meta">模型概率 \' + fmtProb(st.prob) + " · 综合分 " + st.comp.toFixed(1) + "</span></span>" +',
         '\'<span class="r-meta">模型概率 \' + fmtProb(st.prob) + "</span></span>" +'),
        ("""            '<div class="an-fund"><div class="l">综合分</div><div class="v num">' + (st ? st.comp.toFixed(1) + " 分" : "—") + '</div><div class="s">' + (st ? "可买排名第 " + st.rank : "—") + "</div></div>" +""",
         """            '<div class="an-fund"><div class="l">可买排名</div><div class="v num">' + (st ? "第 " + st.rank + " 名" : "—") + '</div><div class="s">按模型概率</div></div>' +"""),
        ('        <button type="button" class="ind-tab" data-wl-sort="comp" aria-pressed="false">综合分</button>\n', ''),
        # 内嵌快照字段
        ("          code: r[0], name: r[1], comp: r[2],", "          code: r[0], name: r[1],"),
    ]
    for old, new in reps:
        html = html.replace(old, new)
    html = re.sub(r'\bcomp: [0-9.]+, ', '', html)          # 内嵌 CANDIDATES/PICKS
    html = re.sub(r'"comp":(?:[0-9.]+|null),', '', html)             # 内嵌 ANALYSIS
    # 优选速览 widget 静态兜底：大字原是综合分最高分，改内嵌第一名模型概率
    _m = re.search(r'var CANDIDATES = (?:window\.CANDIDATES \|\| )+\[\s*\{ name: "([^"]+)", code: "[0-9]+", (?:comp: [0-9.]+, )?prob: ([0-9.]+)', html)
    if _m:
        html = re.sub(r'(<p class="w-title">)优选第 1 名 · [^<]+(</p>)',
                      r'\g<1>优选第 1 名 · ' + _m.group(1) + r'\g<2>', html, count=1)
        html = re.sub(r'(<div class="w-big num">)[0-9.]+<small> 分</small>(</div>)',
                      r'\g<1>' + ('%.1f' % (float(_m.group(2)) * 100)) +
                      r'<small>% 模型概率</small>\g<2>', html, count=1)
    html = re.sub(r'本期综合分 [0-9.]+ 分 · 模型概率', '本期模型概率', html)
    html = re.sub(r'综合分[0-9.]+，模型概率', '模型概率', html)
    # 静态说明文案：排序口径改概率（快照文字，今晚刷新同步）
    prose = [
        ("综合分（满分 10）·", "模型概率排序 ·"),
        ("再按七项指标打综合分排序，综合分最高的前 30", "再按模型概率排序，概率最高的前 30"),
        ("指标综合分前 30", "模型概率前 30"),
        ("候选股按七项指标综合分排（同分按模型概率", "候选股按模型概率排（概率相同按代码"),
        ("再按七项指标综合分排；", "再按模型概率排；"),
        ("候选股按综合分从高到低取前 30，综合分相同按模型概率高低", "候选股按模型概率从高到低取前 30"),
        ("综合分是当日相对排名分（1–10 分，当天最好的 10 分），绝对强弱要看优选推荐候选表里的原始指标——比如主力资金到底是流入还是流出。",
         "绝对强弱要看优选推荐候选表里的原始指标——比如主力资金到底是流入还是流出。"),
        ("本名单按指标综合分排，非模型选股；综合分相同按模型概率", "本名单按模型概率排"),
        ("本名单按指标综合分排，非模型选股；", "本名单按模型概率排；"),
        ("模型概率已坍缩（当日最高分", "当日最高模型概率"),
        ("综合分最高 <b>9.3 分</b>（电子城、厦门港务），爱柯迪 <b>9.0 分</b>，光洋股份、新坐标均为 <b>8.6 分</b>；",
         "模型概率最高的是荣联科技；"),
        ("综合分最高 9.3 分（电子城、厦门港务），", ""),
        ("名单按指标综合分排。", "名单按模型概率排。"),
        ("12 月 11 日指标综合分前 30", "12 月 11 日模型概率前 30"),
        ("综合分相同按模型概率", "按模型概率"),
        ("综合分是当日相对排名分，绝对强弱看原始指标；", "绝对强弱看原始指标；"),
        ("这一期综合分最高 <b>9.3 分</b>（电子城、厦门港务），爱柯迪 <b>9.0 分</b>、光洋股份与新坐标 <b>8.6 分</b>，",
         "这一期模型概率最高的是荣联科技，"),
        ("这 5&nbsp;只是按指标综合分排的「相对最好」", "这 5&nbsp;只是按模型概率排的「相对最好」"),
        ("再按七项指标综合分排序（同分按模型概率", "再按模型概率排序（概率相同按代码"),
        ("综合分是当日相对排名分（1–10 分，当天最好的 10 分），排名按综合分从高到低、同分按模型概率",
         "排名按模型概率从高到低"),
        ("按<b>综合分最高</b>补进", "按<b>模型概率最高</b>补进"),
        ("按综合分（当日相对排名）从高到低", "按模型概率从高到低"),
        ("名单按指标综合分排，综合分相同按模型概率决胜", "名单按模型概率排"),
        ("已按综合分从高到低排", "已按模型概率从高到低排"),
        ("每行：[代码, 名字, 综合分,", "每行：[代码, 名字, 占位,"),
        ("排序：综合分从高到低，综合分相同按模型概率从高到低决胜。", "排序：模型概率从高到低。"),
        ("按指标综合分排。", "按模型概率排。"),
        ("综合分9.3，", ""), ("综合分8.6，", ""),
    ]
    for old, new in prose:
        html = html.replace(old, new)
    prose += [
        ("按指标综合分排", "按模型概率排"),
        ("七项指标打综合分排序", "模型概率排序"),
        ("七项指标综合分", "模型概率"),
        ("指标综合分", "模型概率"),
        ("综合分最高", "模型概率最高"),
        ("综合分从高到低", "模型概率从高到低"),
        ("综合分、模型概率", "模型概率"),
        ("综合分是当日相对排名分（1–10 分，当天最好的 10 分），", ""),
        ("综合分是当日相对排名分，", ""),
        ("按综合分", "按模型概率"),
        ("综合分", "模型概率"),
    ]
    for old, new in prose:
        html = html.replace(old, new)
    html = re.sub(r'SIM_STOCKS\[FUNNEL\.top5 - 1\]\.comp\.toFixed\(1\) \+ " 分',
                  'fmtProb(SIM_STOCKS[FUNNEL.top5 - 1].prob) + "', html)
    html = html.replace('" 名是 " + fmtProb', '" 名模型概率 " + fmtProb')
    _bad = re.findall(r'综合分|\.comp(?![A-Za-z])|"comp":', html)
    if _bad:
        left = [m.start() for m in re.finditer(r'综合分|\.comp(?![A-Za-z])|"comp":', html)][:5]
        raise SystemExit("adapt failed: 综合分残留 %d 处，首处上下文 %r"
                         % (len(_bad),
                            html[max(0, left[0]-60):left[0]+60]))
    return html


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
    for name in ["CANDIDATES", "PRICES0", "INST0", "CHARTS", "PICKS", "TRACK",
                 "SIM_UNIVERSE_RAW", "FUNNEL", "ANALYSIS", "WD_DATA",
                 "SIX_GRADE", "INTERP", "PAN_SIGNAL", "HOLDING_CODES",
                 "STAYED_CODES"]:
        html = replace_once(html, "var %s = " % name, "var %s = window.%s || " % (name, name), "var %s" % name)

    # 4. 静态内容钩子
    # universe 数字跟当日数据走（3,002/3,025…），锚点只认结构不认数字
    html, _n = re.subn(r'<div class="n num">([\d,]+&nbsp;只)</div>',
                       r'<div class="n num" data-count="universe">\1</div>', html, count=1)
    if _n != 1:
        raise SystemExit("adapt failed: universe count 出现 %d 次" % _n)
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

    # 7.5 综合分废除（2026-12-15）：展示与字段全改模型概率并断言
    html = strip_composite(html)

    # 8. 账号系统 4.0 防冲掉（空间导出没有就注入，有就断言齐全）
    sys.path.insert(0, HERE)
    from account_patch import apply_account_patch
    html = apply_account_patch(html)

    # 9. JS 安全断言（2026-12-15）：空间 PRICES0 缺失值曾被写成 Python
    #    None 字面量，浏览器报错、页签全点不动。成品里不许有裸
    #    None/NaN/Infinity 出现在数据位置，缺失一律 null。
    bad = re.findall(r"[\[,:]\s*(None|NaN|Infinity)\s*[\],}]", html)
    if bad:
        raise SystemExit(
            "adapt failed: 成品含裸 %s（%d 处），缺失值必须写 null"
            % (bad[0], len(bad)))

    # 个股结合版防回退（2026-12-17 用户定：但凡有股票的地方都要行情头+分时+五档+周期K，
    # 指数除外）：空间导出若退回纯K线，adapt 直接失败，不许静默同步旧版式。
    for _mark in ["klq-head", "klq-book", "loadQuote", "isIndex: true"]:
        if _mark not in html:
            raise SystemExit("adapt failed: 个股结合版标记缺失 %s，空间导出已退回纯K线" % _mark)

    # 买卖记录简洁记录卡防回退（2026-12-21 用户定 4.13）：每个数字只出现
    # 一次，空间导出若退回上下重复的旧记录，adapt 直接失败。
    if "trade-hist-row" in html:
        if "cs-hist-v413" not in html or "trade-hist-card" not in html:
            raise SystemExit("adapt failed: 买卖记录缺 4.13 简洁记录卡标记")
        for _dup in ("剩余含费成本", "histDetail", "盈亏见卖出记录"):
            if _dup in html:
                raise SystemExit("adapt failed: 买卖记录重复字段残留 %s" % _dup)

    with open(out, "w", encoding="utf-8") as f:
        f.write(html)
    print("wrote %s (%d bytes) from %s" % (out, len(html.encode("utf-8")), export))


if __name__ == "__main__":
    main()
