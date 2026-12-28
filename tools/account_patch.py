#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""账号系统 4.0 前端补丁（2026-12-13 用户定案：用户名+密码 + 同步码）。

把账号登录/注册/同步码找回、自选云同步、未登录遮罩注入页面。
index.html 直接跑本文件打补丁；adapt_index.py 在空间导出改造后调用
apply_account_patch()，防止每日刷新把账号功能冲掉。幂等：已有标记则跳过
注入、只做断言；遮罩修复（cs-gate-v2）例外，逐项幂等升级存量页面。
"""
import re
import sys

MARKER = "cs-acct-v40"

CSS = r"""
      /* cs-acct-style 账号系统 4.0 */
      .acct-form { margin-top: 12px; display: grid; gap: 10px; }
      .acct-form label { font-size: 13.5px; font-weight: 700; display: grid; gap: 5px; }
      .acct-form input { width: 100%; font: inherit; font-size: 16px; color: var(--ink);
        background: var(--bg); border: 1px solid var(--line); border-radius: 8px; padding: 11px 12px; }
      .acct-actions { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
      .acct-link { background: none; border: none; color: var(--accent, #58a6ff);
        font: inherit; font-size: 13.5px; padding: 6px 2px; cursor: pointer; }
      .acct-err { color: #f85149; font-size: 13.5px; margin: 0; }
      .acct-sync-code { font-size: 22px; font-weight: 800; letter-spacing: 2px; text-align: center;
        padding: 14px 8px; border: 1px dashed var(--line); border-radius: 10px; margin: 10px 0; }
      .acct-note { font-size: 13.5px; color: var(--ink-2); margin: 6px 0 0; line-height: 1.6; }
      /* 未登录遮罩：重要信息模糊 + 「登录后查看」，点任意处去登录 */
      html.cs-locked .cs-gate { position: relative; overflow: hidden; cursor: pointer; color: transparent; }
      html.cs-locked .cs-gate > * { filter: blur(9px); pointer-events: none; user-select: none; }
      html.cs-locked .cs-gate::after { content: "登录后查看"; position: absolute; inset: 0;
        display: flex; align-items: center; justify-content: center; font-size: 16px;
        font-weight: 800; color: var(--ink); background: rgba(13,17,23,.25); z-index: 3; }
      html.cs-locked .cs-gate-cell, html.cs-locked .wl-meta, html.cs-locked .r-meta,
      html.cs-locked [data-max-prob] { filter: blur(6px); user-select: none; }
      html.cs-locked #wl-add-top5 { display: none; }
"""

JS = r"""
        /* ================= 账号系统 4.0（2026-12-13：用户名+密码 + 同步码） =================
           未登录：重要信息遮罩（前5/持仓/独有指标/人工模拟/战绩详情），自选本机用。
           已登录：全部解锁，自选与设置云同步。接口走 https（CF Worker + D1）。 */
        var ACCT_API = "https://caishen.yanggang.eu.org";
        var ACCT = storeGet("cs_acct_v1", null);
        if (!ACCT || !ACCT.token || !ACCT.username) ACCT = null;
        var acctMode = "login";        // login | register | recover | change | regen | syncshow
        var acctSyncCode = "";
        var acctErr = "";
        var syncTimer = null, syncPending = false, syncStatus = "";

        function acctApi(path, data) {
          var ctrl = new AbortController();
          var timer = setTimeout(function () { ctrl.abort(); }, 15000);
          var headers = { "Content-Type": "application/json" };
          if (ACCT && ACCT.token) headers["Authorization"] = "Bearer " + ACCT.token;
          return fetch(ACCT_API + path, { method: "POST", headers: headers,
            body: JSON.stringify(data || {}), signal: ctrl.signal })
            .then(function (r) {
              clearTimeout(timer);
              return r.json().catch(function () { return {}; }).then(function (j) {
                if (!r.ok || !j.ok) throw new Error(j.error || "网络不好，请稍后再试");
                return j;
              });
            })
            .catch(function (e) {
              clearTimeout(timer);
              if (e && e.name === "AbortError") throw new Error("网络超时，请稍后再试");
              throw e;
            });
        }
        function saveAcct() {
          if (ACCT) storeSet("cs_acct_v1", ACCT);
          else { try { localStorage.removeItem("cs_acct_v1"); } catch (e) {} }
        }
        function applyGate() {
          document.documentElement.classList.toggle("cs-locked", !ACCT);
          markGates();
          /* cs-gate-v2 登录状态变了，通知 K线重画（未登录不画压力/支撑/持股成本线） */
          try { window.dispatchEvent(new Event("resize")); } catch (e) {}
        }
        function markGates() {
          function gate(el) { if (el && !el.classList.contains("cs-gate")) el.classList.add("cs-gate"); }
          document.querySelectorAll("#picks .pick, .board-change-line, #board2 .alert, .b1-news, .b1-temp, .widget")
            .forEach(gate);
          document.querySelectorAll("#board4 > *, #board3 > *").forEach(function (el) {
            if (el.tagName !== "H2") gate(el);
          });
          ["rec-groups", "rec-days", "rec-stocks", "rec-hold"].forEach(function (id) {
            var el = $(id); if (el) gate(el.closest(".card") || el);
          });
          gate($("wd-unique"));
          /* cs-gate-v2 深度分析顶部 chips（模型概率/撤退总评级/持仓信号+原始概率）在 .an-sec 之外，一并遮 */
          document.querySelectorAll("#an-body .an-chips").forEach(gate);
          document.querySelectorAll("#an-body .an-sec").forEach(function (sec) {
            var h = sec.querySelector("h3");
            if (!h || h.textContent.indexOf("K线") !== 0) gate(sec);
          });
          document.querySelectorAll("#cand-body tr").forEach(function (tr) {
            [3, 4, 5, 6].forEach(function (i) {
              if (tr.cells[i]) tr.cells[i].classList.add("cs-gate-cell");
            });
          });
        }
        if (window.MutationObserver) {
          var gateObs = new MutationObserver(function () { markGates(); });
          gateObs.observe(document.body, { childList: true, subtree: true });
        }
        document.addEventListener("click", function (e) {
          if (ACCT || !e.target.closest) return;
          if (e.target.closest(".cs-gate")) {
            e.preventDefault(); e.stopPropagation();
            if (window.__csNav) window.__csNav.goPage("settings");
            setTimeout(function () {
              var u = $("acct-username"); if (u) u.focus();
            }, 60);
          }
        }, true);

        function mergeCloud(cloudWatch, cloudSettings) {
          var seen = {}, merged = [];
          watchList.forEach(function (e) { if (!seen[e.c]) { seen[e.c] = 1; merged.push(e); } });
          (cloudWatch || []).forEach(function (e) {
            if (e && e.c && !seen[e.c]) { seen[e.c] = 1; merged.push({ c: e.c, n: e.n || e.c }); }
          });
          watchList = merged;
          storeSet("cs_watch_v1", watchList);
          if (cloudSettings && Object.keys(cloudSettings).length) {
            Object.assign(SET, cloudSettings);
            storeSet("cs_settings_v1", SET);
            applySettings(); syncSettingsUI();
          }
          renderWatch(); syncFavButtons();
        }
        function pushSync() {
          if (!ACCT) return;
          syncStatus = "同步中…"; renderAcctStatus();
          acctApi("/api/sync_put", { watch: watchList, settings: SET }).then(function () {
            syncPending = false; syncStatus = "已同步到云端"; renderAcctStatus();
          }).catch(function (e) {
            if (/登录已过期/.test(e.message)) { acctLogout(true); return; }
            syncPending = true; syncStatus = "同步失败，稍后自动重试"; renderAcctStatus();
            clearTimeout(syncTimer);
            syncTimer = setTimeout(pushSync, 30000);
          });
        }
        function scheduleSync() {
          if (!ACCT) return;
          clearTimeout(syncTimer);
          syncTimer = setTimeout(pushSync, 800);
        }
        window.__csScheduleSync = scheduleSync;

        function acctLoginDone(j, syncCodeToShow) {
          ACCT = { username: j.username, token: j.token };
          saveAcct();
          mergeCloud(j.watch, j.settings);
          applyGate();
          if (syncCodeToShow) { acctSyncCode = syncCodeToShow; acctMode = "syncshow"; }
          else acctMode = "login";
          acctErr = ""; renderAcct();
          pushSync();
        }
        function acctLogout(expired) {
          var old = ACCT;
          ACCT = null; saveAcct(); applyGate();
          acctMode = "login"; acctErr = expired ? "登录已过期，请重新登录" : "";
          syncStatus = ""; renderAcct();
          if (old && !expired) {
            fetch(ACCT_API + "/api/logout", { method: "POST",
              headers: { "Content-Type": "application/json",
                         "Authorization": "Bearer " + old.token }, body: "{}" })
              .catch(function () {});
          }
        }
        function renderAcctStatus() {
          var el = $("acct-sync-status");
          if (el) el.textContent = syncStatus;
        }
        function acctField(id, label, type, ph, autocomplete) {
          return '<label>' + label + '<input id="' + id + '" type="' + type +
            '" placeholder="' + ph + '" autocomplete="' + autocomplete + '"></label>';
        }
        function renderAcct() {
          var box = $("acct-box");
          if (!box) return;
          var avatar = '<div class="set-avatar" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><circle cx="12" cy="8" r="4"/><path d="M4 21c1.2-3.6 4.2-5.4 8-5.4s6.8 1.8 8 5.4"/></svg></div>';
          var html = "";
          if (ACCT && acctMode === "syncshow") {
            html = '<div class="set-acct">' + avatar + '<div class="set-acct-main">' +
              '<div class="set-acct-name">' + esc(ACCT.username) + '</div>' +
              '<div class="set-acct-sub">注册成功，这是你的同步码</div></div></div>' +
              '<div class="acct-sync-code num">' + esc(acctSyncCode) + '</div>' +
              '<p class="acct-note">把同步码记下来保存好（截图或抄下来）。忘密码、换手机时靠它找回；它只显示这一次，丢了就找不回来。</p>' +
              '<div class="acct-actions" style="margin-top:10px;">' +
              '<button type="button" class="set-btn primary" id="acct-sync-ok">我已保存</button></div>';
          } else if (ACCT) {
            html = '<div class="set-acct">' + avatar + '<div class="set-acct-main">' +
              '<div class="set-acct-name">' + esc(ACCT.username) + '</div>' +
              '<div class="set-acct-sub">已登录 · 自选同步到云端，换手机不丢 <span id="acct-sync-status">' +
              esc(syncStatus) + '</span></div></div>' +
              '<button type="button" class="set-btn" id="acct-logout">退出登录</button></div>';
            if (acctMode === "change") {
              html += '<div class="acct-form">' +
                acctField("acct-old-pw", "原密码", "password", "输入原密码", "current-password") +
                acctField("acct-new-pw", "新密码（至少 6 位）", "password", "输入新密码", "new-password") +
                (acctErr ? '<p class="acct-err">' + esc(acctErr) + '</p>' : "") +
                '<div class="acct-actions"><button type="button" class="set-btn primary" id="acct-change-go">确认改密码</button>' +
                '<button type="button" class="acct-link" data-acct-mode="login">取消</button></div></div>';
            } else if (acctMode === "regen") {
              html += '<div class="acct-form">' +
                acctField("acct-regen-pw", "输入密码确认", "password", "重新生成后旧同步码作废", "current-password") +
                (acctErr ? '<p class="acct-err">' + esc(acctErr) + '</p>' : "") +
                '<div class="acct-actions"><button type="button" class="set-btn primary" id="acct-regen-go">重新生成同步码</button>' +
                '<button type="button" class="acct-link" data-acct-mode="login">取消</button></div></div>';
            } else {
              html += '<div class="acct-actions" style="margin-top:10px;">' +
                '<button type="button" class="acct-link" data-acct-mode="change">改密码</button>' +
                '<button type="button" class="acct-link" data-acct-mode="regen">重新生成同步码</button></div>';
            }
          } else {
            html = '<div class="set-acct">' + avatar + '<div class="set-acct-main">' +
              '<div class="set-acct-name">未登录</div>' +
              '<div class="set-acct-sub">登录后看优选前五、持仓跟踪和全部指标，自选同步云端。</div></div></div>';
            if (acctMode === "register") {
              html += '<div class="acct-form">' +
                acctField("acct-username", "用户名（3-20 位，汉字字母数字）", "text", "自己起一个用户名", "username") +
                acctField("acct-password", "密码（至少 6 位）", "password", "设一个密码", "new-password") +
                (acctErr ? '<p class="acct-err">' + esc(acctErr) + '</p>' : "") +
                '<div class="acct-actions"><button type="button" class="set-btn primary" id="acct-register-go">注册</button>' +
                '<button type="button" class="acct-link" data-acct-mode="login">已有账号，去登录</button></div>' +
                '<p class="acct-note">不用手机号、不用邮箱。注册后会发一串同步码，保存好，忘密码靠它找回。</p></div>';
            } else if (acctMode === "recover") {
              html += '<div class="acct-form">' +
                acctField("acct-username", "用户名", "text", "输入用户名", "username") +
                acctField("acct-sync-input", "同步码", "text", "输入注册时保存的同步码", "off") +
                acctField("acct-new-pw", "新密码（至少 6 位）", "password", "设一个新密码", "new-password") +
                (acctErr ? '<p class="acct-err">' + esc(acctErr) + '</p>' : "") +
                '<div class="acct-actions"><button type="button" class="set-btn primary" id="acct-recover-go">找回并登录</button>' +
                '<button type="button" class="acct-link" data-acct-mode="login">返回登录</button></div></div>';
            } else {
              html += '<div class="acct-form">' +
                acctField("acct-username", "用户名", "text", "输入用户名", "username") +
                acctField("acct-password", "密码", "password", "输入密码", "current-password") +
                (acctErr ? '<p class="acct-err">' + esc(acctErr) + '</p>' : "") +
                '<div class="acct-actions"><button type="button" class="set-btn primary" id="acct-login-go">登录</button>' +
                '<button type="button" class="acct-link" data-acct-mode="register">没有账号，去注册</button>' +
                '<button type="button" class="acct-link" data-acct-mode="recover">忘密码用同步码找回</button></div></div>';
            }
          }
          box.innerHTML = html;
          box.querySelectorAll("[data-acct-mode]").forEach(function (b) {
            b.addEventListener("click", function () {
              acctMode = b.getAttribute("data-acct-mode"); acctErr = ""; renderAcct();
            });
          });
          function on(id, fn) { var el = $(id); if (el) el.addEventListener("click", fn); }
          function val(id) { var el = $(id); return el ? el.value.trim() : ""; }
          function busy(btn, fn) {
            btn.disabled = true; var old = btn.textContent; btn.textContent = "请稍等…";
            fn().catch(function (e) {
              acctErr = e.message || "网络不好，请稍后再试"; renderAcct();
            }).then(function () { btn.disabled = false; btn.textContent = old; });
          }
          on("acct-login-go", function () {
            busy(this, function () {
              return acctApi("/api/login", { username: val("acct-username"),
                password: val("acct-password") }).then(function (j) {
                acctLoginDone(j); toast("已登录，自选已同步");
              });
            });
          });
          on("acct-register-go", function () {
            busy(this, function () {
              return acctApi("/api/register", { username: val("acct-username"),
                password: val("acct-password") }).then(function (j) {
                acctLoginDone(j, j.sync_code);
              });
            });
          });
          on("acct-recover-go", function () {
            busy(this, function () {
              return acctApi("/api/recover", { username: val("acct-username"),
                sync_code: val("acct-sync-input"), new_password: val("acct-new-pw") })
                .then(function (j) { acctLoginDone(j); toast("密码已重置，已登录"); });
            });
          });
          on("acct-logout", function () { acctLogout(false); toast("已退出登录"); });
          on("acct-sync-ok", function () { acctMode = "login"; acctSyncCode = ""; renderAcct(); });
          on("acct-change-go", function () {
            busy(this, function () {
              return acctApi("/api/change_password", { old_password: val("acct-old-pw"),
                new_password: val("acct-new-pw") }).then(function () {
                acctMode = "login"; acctErr = ""; renderAcct(); toast("密码已改好");
              });
            });
          });
          on("acct-regen-go", function () {
            busy(this, function () {
              return acctApi("/api/regen_sync", { password: val("acct-regen-pw") })
                .then(function (j) {
                  acctSyncCode = j.sync_code; acctMode = "syncshow"; acctErr = ""; renderAcct();
                });
            });
          });
        }

"""

MARKER41 = "cs-acct-v41"

MARKER42 = "cs-acct-v42"

MARKER43 = "cs-disclaimer-v43"

# 用户亲写免责声明（2026-12-13），一字不改；设置页底部显示，未登录/已登录都可见。
DISCLAIMER = "免责声明：本模型只做数据推演，不构成实际投资指导，如使用本项目遇经济损失，概与本项目无关，请慎重，特此声明。"

CSS43 = r"""
      /* cs-disclaimer-v43 设置页免责声明 */
      .cs-disclaimer-text { font-size: 14px; line-height: 1.75; color: var(--ink-2); margin: 0; }
"""

CSS42 = r"""
      /* cs-acct-v42 图形预设头像 + 上传按钮（不用字款） */
      .acct-avatar-svg { width: 100%; height: 100%; display: block; }
      .acct-avatar-opt { overflow: hidden; background: none; }
      .acct-avatar-opt[aria-pressed="true"] {
        border-color: var(--accent, #58a6ff);
        box-shadow: 0 0 0 3px rgba(88,166,255,.35);
      }
      .acct-avatar-file { position: absolute; width: 1px; height: 1px;
        opacity: 0; overflow: hidden; pointer-events: none; }
"""

# 8 个图形预设头像：纯 SVG（渐变 + 图形），无汉字/字母/emoji。
# preset:0-7 旧值直接映射到同序号新图形，已选字款的用户自动换成图形。
AVATAR_JS = r"""
        /* cs-acct-v42 图形预设头像（日出/海浪/星空/松林/月湖/锦鲤/帆船/彩虹） */
        function avatarSvg(i, uid) {
          var g = "csav" + uid + "-" + i;
          function grad(stops) {
            return '<defs><linearGradient id="' + g + '" x1="0" y1="0" x2="0" y2="1">' +
              stops + "</linearGradient></defs>";
          }
          function stop(off, color) { return '<stop offset="' + off + '" stop-color="' + color + '"/>'; }
          var body = "";
          if (i === 0) { /* 日出山峦 */
            body = grad(stop(0, "#355c9a") + stop(.55, "#e76f8a") + stop(1, "#ffb36b")) +
              '<rect width="64" height="64" fill="url(#' + g + ')"/>' +
              '<circle cx="32" cy="34" r="16" fill="#fff3b0" opacity=".35"/>' +
              '<circle cx="32" cy="34" r="10.5" fill="#fff7cc"/>' +
              '<path d="M0 48 L16 30 L28 43 L38 33 L64 52 L64 64 L0 64Z" fill="#4c3a69"/>' +
              '<path d="M0 56 L20 40 L34 52 L46 43 L64 57 L64 64 L0 64Z" fill="#241b3a"/>' +
              '<path d="M16 30 l4 5 -4 -1.6 -3.4 1.8Z" fill="#fff" opacity=".9"/>' +
              '<path d="M46 43 l3.4 4 -3.4 -1.2 -2.8 1.4Z" fill="#fff" opacity=".85"/>';
          } else if (i === 1) { /* 海浪 */
            body = grad(stop(0, "#062a4a") + stop(1, "#0e7490")) +
              '<rect width="64" height="64" fill="url(#' + g + ')"/>' +
              '<path d="M49 8a9 9 0 1 0 7 14A11 11 0 0 1 49 8Z" fill="#fef9c3"/>' +
              '<circle cx="14" cy="13" r="1.6" fill="#fff"/><circle cx="24" cy="8" r="1.2" fill="#fff" opacity=".8"/>' +
              '<path d="M0 34c8-7 16-7 24 0s16 7 24 0 12-5 16-2v32H0Z" fill="#0891b2" opacity=".75"/>' +
              '<path d="M0 43c8-7 16-7 24 0s16 7 24 0 12-5 16-2v23H0Z" fill="#22d3ee" opacity=".8"/>' +
              '<path d="M0 52c8-6 16-6 24 0s16 6 24 0 12-4 16-2v14H0Z" fill="#a5f3fc"/>' +
              '<circle cx="13" cy="45" r="2" fill="#fff"/><circle cx="39" cy="50" r="1.7" fill="#fff"/><circle cx="54" cy="43" r="1.4" fill="#fff"/>';
          } else if (i === 2) { /* 星空 */
            body = grad(stop(0, "#111827") + stop(1, "#4338ca")) +
              '<rect width="64" height="64" fill="url(#' + g + ')"/>' +
              '<circle cx="10" cy="12" r="1.7" fill="#fff"/><circle cx="22" cy="7" r="1.2" fill="#fde68a"/>' +
              '<circle cx="34" cy="15" r="1.5" fill="#fff"/><circle cx="54" cy="10" r="1.3" fill="#fff"/>' +
              '<circle cx="16" cy="25" r="1.1" fill="#bfdbfe"/><circle cx="58" cy="27" r="1.5" fill="#fde68a"/>' +
              '<path d="M43 12a13 13 0 1 0 9 20A15 15 0 0 1 43 12Z" fill="#fde68a"/>' +
              '<path d="M0 50c12-9 24-10 36-4s20 4 28-2v20H0Z" fill="#1e1b4b"/>' +
              '<path d="M0 58c14-7 30-7 44-2 8 3 14 3 20 0v8H0Z" fill="#0f172a"/>';
          } else if (i === 3) { /* 松林 */
            body = grad(stop(0, "#a7f3d0") + stop(1, "#fef9c3")) +
              '<rect width="64" height="64" fill="url(#' + g + ')"/>' +
              '<circle cx="48" cy="14" r="7" fill="#facc15"/>' +
              '<path d="M0 42c14-10 28-11 42-5 9 4 16 4 22 0v27H0Z" fill="#86efac"/>' +
              '<g fill="#166534"><path d="M14 22 L22 38 H17 L24 50 H4 L11 38 H6Z"/>' +
              '<path d="M32 16 L41 34 H36 L44 48 H20 L28 34 H23Z"/>' +
              '<path d="M49 25 L56 39 H52 L58 50 H40 L46 39 H42Z"/></g>' +
              '<g fill="#78350f"><rect x="12.6" y="49" width="2.8" height="7"/><rect x="30.6" y="47" width="2.8" height="8"/><rect x="47.8" y="49" width="2.6" height="7"/></g>' +
              '<path d="M0 57c16-5 34-5 64 0v7H0Z" fill="#15803d"/>';
          } else if (i === 4) { /* 月湖 */
            body = grad(stop(0, "#172554") + stop(1, "#155e75")) +
              '<rect width="64" height="64" fill="url(#' + g + ')"/>' +
              '<circle cx="32" cy="22" r="15" fill="#fef9c3" opacity=".25"/>' +
              '<circle cx="32" cy="22" r="10" fill="#fefce8"/>' +
              '<circle cx="28" cy="19" r="2" fill="#fde68a" opacity=".7"/><circle cx="36" cy="26" r="1.5" fill="#fde68a" opacity=".6"/>' +
              '<path d="M0 40 L18 27 L30 38 L44 28 L64 42 L64 48 L0 48Z" fill="#1e293b"/>' +
              '<rect y="46" width="64" height="18" fill="#0e7490"/>' +
              '<g stroke="#fef9c3" stroke-width="2" stroke-linecap="round" opacity=".85">' +
              '<path d="M25 51h14"/><path d="M20 56h24" opacity=".6"/><path d="M27 61h10" opacity=".45"/></g>';
          } else if (i === 5) { /* 锦鲤 */
            body = grad(stop(0, "#083344") + stop(1, "#155e75")) +
              '<rect width="64" height="64" fill="url(#' + g + ')"/>' +
              '<ellipse cx="13" cy="14" rx="10" ry="5" fill="#22c55e" opacity=".8" transform="rotate(-18 13 14)"/>' +
              '<ellipse cx="54" cy="52" rx="11" ry="5.5" fill="#16a34a" opacity=".75" transform="rotate(14 54 52)"/>' +
              '<path d="M18 45c10-14 24-20 34-16-3 11-14 20-27 21-5 0-9-2-7-5Z" fill="#fb923c"/>' +
              '<path d="M18 45c-6 1-10 5-12 11 6 1 12-2 15-7Z" fill="#f97316"/>' +
              '<path d="M31 34c5-4 12-6 18-5-3 5-9 8-15 8Z" fill="#fff7ed" opacity=".9"/>' +
              '<path d="M35 45c-2 5-6 8-11 9 1-5 5-9 11-9Z" fill="#fdba74"/>' +
              '<circle cx="47" cy="34" r="2" fill="#111827"/>' +
              '<circle cx="12" cy="34" r="2" fill="none" stroke="#a5f3fc"/><circle cx="55" cy="18" r="2.6" fill="none" stroke="#a5f3fc"/><circle cx="48" cy="10" r="1.5" fill="none" stroke="#a5f3fc"/>';
          } else if (i === 6) { /* 帆船 */
            body = grad(stop(0, "#38bdf8") + stop(1, "#e0f2fe")) +
              '<rect width="64" height="64" fill="url(#' + g + ')"/>' +
              '<circle cx="12" cy="12" r="6" fill="#fde047"/>' +
              '<ellipse cx="47" cy="13" rx="10" ry="4.5" fill="#fff" opacity=".9"/>' +
              '<path d="M33 10 L33 40 L50 40Z" fill="#fff"/>' +
              '<path d="M30 15 L30 40 L17 40Z" fill="#fb923c"/>' +
              '<rect x="31.4" y="8" width="2.2" height="35" rx="1" fill="#78350f"/>' +
              '<path d="M13 43h38l-6 9H20Z" fill="#92400e"/>' +
              '<path d="M0 54c8-5 16-5 24 0s16 5 24 0 12-4 16-1v11H0Z" fill="#0284c7"/>' +
              '<path d="M0 59c8-4 16-4 24 0s16 4 24 0 12-3 16-1v6H0Z" fill="#38bdf8"/>';
          } else { /* 彩虹 */
            body = grad(stop(0, "#60a5fa") + stop(1, "#dbeafe")) +
              '<rect width="64" height="64" fill="url(#' + g + ')"/>' +
              '<g fill="none" stroke-width="4.5"><path d="M10 46a22 22 0 0 1 44 0" stroke="#ef4444"/>' +
              '<path d="M15 46a17 17 0 0 1 34 0" stroke="#f59e0b"/>' +
              '<path d="M20 46a12 12 0 0 1 24 0" stroke="#22c55e"/>' +
              '<path d="M25 46a7 7 0 0 1 14 0" stroke="#3b82f6"/></g>' +
              '<ellipse cx="11" cy="47" rx="10" ry="5" fill="#fff"/><ellipse cx="53" cy="47" rx="10" ry="5" fill="#fff"/>' +
              '<path d="M0 54c14-8 30-9 44-3 8 3 14 3 20 0v13H0Z" fill="#4ade80"/>' +
              '<path d="M0 60c18-5 40-5 64 0v4H0Z" fill="#16a34a"/>' +
              '<circle cx="16" cy="58" r="1.8" fill="#fda4af"/><circle cx="34" cy="61" r="1.6" fill="#fde047"/><circle cx="50" cy="58" r="1.8" fill="#fff"/>';
          }
          return '<svg class="acct-avatar-svg" viewBox="0 0 64 64" preserveAspectRatio="xMidYMid slice" aria-hidden="true">' + body + "</svg>";
        }
        function avatarInner() {
          var a = (typeof SET !== "undefined" && SET.avatar) || "";
          if (a.indexOf("data:image/") === 0) return '<img src="' + a + '" alt="头像">';
          var m = /^preset:(\d)$/.exec(a);
          if (m && +m[1] < 8) return avatarSvg(+m[1], "main");
          return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><circle cx="12" cy="8" r="4"/><path d="M4 21c1.2-3.6 4.2-5.4 8-5.4s6.8 1.8 8 5.4"/></svg>';
        }
        function avatarPickerHtml() {
          var cur = SET.avatar || "";
          var html = '<div class="acct-form"><label>选一个头像</label><div class="acct-avatar-grid">';
          for (var i = 0; i < 8; i++) {
            html += '<button type="button" class="acct-avatar-opt" data-avatar-preset="' + i +
              '" aria-label="预设头像 ' + (i + 1) + '" aria-pressed="' + (cur === "preset:" + i) +
              '">' + avatarSvg(i, "p" + i) + "</button>";
          }
          html += '</div><div class="acct-actions">' +
            '<button type="button" class="set-btn" id="acct-avatar-upload">上传自己的图片</button>' +
            '<input type="file" id="acct-avatar-file" class="acct-avatar-file" accept="image/*">' +
            '<button type="button" class="acct-link" id="acct-avatar-default">恢复默认</button>' +
            '<button type="button" class="acct-link" data-acct-mode="login">取消</button></div>' +
            '<p class="acct-note">点头像也能换。上传的图片会自动裁成方形小图，跟账号一起同步，换手机、电脑版登录都是同一个头像。</p></div>';
          return html;
        }
        document.addEventListener("click", function (e) {
          if (!e.target.closest || !e.target.closest("#acct-avatar-upload")) return;
          var input = $("acct-avatar-file");
          if (!input) return;
          input.value = "";
          input.click();
        });
"""


CSS41 = CSS42 + r"""
      /* cs-acct-v41 头像自选/上传 + 网页版下载入口 4.1 */
      .set-avatar { overflow: hidden; padding: 0; }
      .set-avatar img { width: 100%; height: 100%; object-fit: cover; display: block; }
      button.set-avatar { cursor: pointer; font: inherit; }
      .acct-avatar-grid { display: flex; flex-wrap: wrap; gap: 10px; margin: 10px 0; }
      .acct-avatar-opt { width: 52px; height: 52px; border-radius: 50%; border: 2px solid transparent;
        cursor: pointer; display: flex; align-items: center; justify-content: center; padding: 0; }
      .cs-dl-card .cs-dl-btns { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 10px; }
      .cs-dl-btn { flex: 1 1 200px; text-align: center; text-decoration: none; font-weight: 800;
        font-size: 16px; padding: 13px 10px; border-radius: 10px; color: #fff;
        background: var(--accent, #1f6feb); }
      .cs-dl-btn.alt { background: var(--surface-2); color: var(--ink); border: 1px solid var(--line); }
      .cs-dl-note { font-size: 13px; color: var(--ink-2); margin: 10px 0 0; line-height: 1.6; }
      .cs-dl-note a { color: var(--accent, #58a6ff); }
"""

JS41 = r"""
        /* ================= 4.1：头像自选/上传 + 网页版下载入口 ================= */
""" + AVATAR_JS + r"""
        function setAvatar(val) {
          SET.avatar = val;
          saveSettings();
          acctMode = "login"; acctErr = "";
          renderAcct();
          toast(val ? "头像已换好，正在同步" : "已恢复默认头像");
        }
        document.addEventListener("click", function (e) {
          if (!e.target.closest) return;
          var p = e.target.closest("[data-avatar-preset]");
          if (p && ACCT) { setAvatar("preset:" + p.getAttribute("data-avatar-preset")); return; }
          if (e.target.closest("#acct-avatar-default") && ACCT) setAvatar("");
        });
        document.addEventListener("change", function (e) {
          if (!e.target || e.target.id !== "acct-avatar-file" || !ACCT) return;
          var file = e.target.files && e.target.files[0];
          if (!file) return;
          var reader = new FileReader();
          reader.onload = function () {
            var img = new Image();
            img.onload = function () {
              var side = Math.min(img.width, img.height);
              var sx = (img.width - side) / 2, sy = (img.height - side) / 2;
              var sizes = [128, 96, 72], done = "";
              for (var i = 0; i < sizes.length && !done; i++) {
                var c = document.createElement("canvas");
                c.width = c.height = sizes[i];
                c.getContext("2d").drawImage(img, sx, sy, side, side, 0, 0, sizes[i], sizes[i]);
                var url = c.toDataURL("image/jpeg", 0.82);
                if (url.length <= 60000) done = url;
              }
              if (done) setAvatar(done);
              else toast("这张图片太大了，换一张试试");
            };
            img.onerror = function () { toast("这张图片读不了，换一张试试"); };
            img.src = reader.result;
          };
          reader.readAsDataURL(file);
        });

        /* 网页版下载入口：手机 APP + 电脑版；APP/电脑版壳内隐藏 */
        function isAppShell() {
          try {
            if (window.Android && typeof window.Android.downloadApk === "function") return true;
            if (location.protocol === "file:") return true;
            var q = new URLSearchParams(location.search);
            if (q.get("app") || q.get("desktop")) return true;
            if (/Electron/i.test(navigator.userAgent)) return true;
          } catch (e) {}
          return false;
        }
        function renderDownloadCard() {
          if (isAppShell() || $("cs-dl-card")) return;
          var anchor = $("set-check-update");
          var card = anchor && anchor.closest(".card");
          if (!card) return;
          var ver = (typeof APP_VERSION !== "undefined" && APP_VERSION) ? String(APP_VERSION) : "4.2";
          function links(v) {
            /* cs-race-v411 下载默认 CF/GitHub，联通云作备用（单机出口慢） */
            return {
              apk: "https://caishen.yanggang.eu.org/releases/caishen-zhilu-v" + v + ".apk",
              apkAlt: "https://github.com/yg0082/caishen-zhilu/releases/download/v" + v + "/caishen-zhilu-v" + v + ".apk",
              apkCu: "http://59.80.20.126:8080/releases/caishen-zhilu-v" + v + ".apk",
              exe: "https://caishen.yanggang.eu.org/releases/caishen-zhilu-v" + v + ".exe",
              exeAlt: "https://github.com/yg0082/caishen-zhilu/releases/download/v" + v + "/caishen-zhilu-v" + v + ".exe",
              exeCu: "http://59.80.20.126:8080/releases/caishen-zhilu-v" + v + ".exe"
            };
          }
          var u = links(ver);
          var div = document.createElement("div");
          div.className = "card cs-dl-card";
          div.id = "cs-dl-card";
          div.innerHTML = "<h3>下载 APP</h3>" +
            '<div class="cs-dl-btns">' +
            '<a class="cs-dl-btn" id="cs-dl-apk" href="' + u.apk + '">下载手机APP（安卓 <span class="num">' + ver + "</span>）</a>" +
            '<a class="cs-dl-btn alt" id="cs-dl-exe" href="' + u.exe + '">下载电脑版（Windows <span class="num">' + ver + "</span>）</a></div>" +
            '<p class="cs-dl-note">上面走 CF 线路，下载慢或打不开就用备用线路：' +
            '<a id="cs-dl-apk-alt" href="' + u.apkAlt + '">手机APP备用（GitHub）</a> · ' +
            '<a id="cs-dl-exe-alt" href="' + u.exeAlt + '">电脑版备用（GitHub）</a> · ' +
            '<a id="cs-dl-apk-cu" href="' + u.apkCu + '">手机APP国内备用</a> · ' +
            '<a id="cs-dl-exe-cu" href="' + u.exeCu + '">电脑版国内备用</a>。' +
            "电脑版没做代码签名，Windows 第一次安装可能弹提示，点「更多信息 → 仍要运行」即可。</p>";
          card.insertAdjacentElement("afterend", div);
          fetch("https://caishen.yanggang.eu.org/version.json?t=" + Date.now())
            .then(function (r) { return r.json(); })
            .then(function (j) {
              var newer = j && /^\d+(\.\d+)*$/.test(String(j.version)) &&
                String(j.version).split(".").map(Number).join(".") !== ver &&
                (function (a, b) {
                  for (var i = 0; i < Math.max(a.length, b.length); i++) {
                    if ((a[i] || 0) !== (b[i] || 0)) return (a[i] || 0) > (b[i] || 0);
                  }
                  return false;
                })(String(j.version).split(".").map(Number), ver.split(".").map(Number));
              if (newer) {
                var n = links(String(j.version));
                $("cs-dl-apk").href = n.apk; $("cs-dl-exe").href = n.exe;
                $("cs-dl-apk-alt").href = n.apkAlt; $("cs-dl-exe-alt").href = n.exeAlt;
                if ($("cs-dl-apk-cu")) $("cs-dl-apk-cu").href = n.apkCu;
                if ($("cs-dl-exe-cu")) $("cs-dl-exe-cu").href = n.exeCu;
                div.querySelectorAll(".num").forEach(function (s) { s.textContent = String(j.version); });
              }
            }).catch(function () {});
        }
        renderDownloadCard();
"""

OLD_CARD = """        <div class="set-acct">
          <div class="set-avatar" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><circle cx="12" cy="8" r="4"/><path d="M4 21c1.2-3.6 4.2-5.4 8-5.4s6.8 1.8 8 5.4"/></svg></div>
          <div class="set-acct-main">
            <div class="set-acct-name">未登录</div>
            <div class="set-acct-sub">账号系统第二步上线：登录后自选同步到云端，换手机不丢。</div>
          </div>
          <button type="button" class="set-btn primary" data-acct>登录 / 注册</button>
        </div>"""

NEW_CARD = """        <div id="acct-box"><!-- cs-acct-v40 账号区由脚本渲染 --></div>"""

OLD_TOAST = """          document.querySelectorAll("[data-acct]").forEach(function (b) {
            b.addEventListener("click", function () {
              toast("账号系统即将推出——第二步上线，届时登录即可把自选同步到云端。");
            });
          });"""


def _once(html, old, new, what):
    n = html.count(old)
    if n != 1:
        raise SystemExit("account_patch failed: %s 出现 %d 次（应为 1）" % (what, n))
    return html.replace(old, new, 1)


AVATAR_VAR_OLD = """          var avatar = '<div class="set-avatar" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><circle cx="12" cy="8" r="4"/><path d="M4 21c1.2-3.6 4.2-5.4 8-5.4s6.8 1.8 8 5.4"/></svg></div>';"""
AVATAR_VAR_NEW = """          var avatar = ACCT
            ? '<button type="button" class="set-avatar" data-acct-mode="avatar" title="换头像" aria-label="换头像">' + avatarInner() + '</button>'
            : '<div class="set-avatar" aria-hidden="true">' + avatarInner() + '</div>';"""

ACTIONS_OLD = """            } else {
              html += '<div class="acct-actions" style="margin-top:10px;">' +
                '<button type="button" class="acct-link" data-acct-mode="change">改密码</button>' +"""
ACTIONS_NEW = """            } else if (acctMode === "avatar") {
              html += avatarPickerHtml();
            } else {
              html += '<div class="acct-actions" style="margin-top:10px;">' +
                '<button type="button" class="acct-link" data-acct-mode="avatar">换头像</button>' +
                '<button type="button" class="acct-link" data-acct-mode="change">改密码</button>' +"""


def _apply_v41(html, version):
    """4.1 增量：头像自选/上传 + 网页版下载入口（幂等）。"""
    html, n = re.subn(r'var APP_VERSION = "[^"]+";',
                      'var APP_VERSION = "%s";' % version, html, count=1)
    if n != 1:
        raise SystemExit("account_patch failed: APP_VERSION 出现 %d 次" % n)
    if MARKER41 in html:
        for needle in (MARKER41, "avatarPickerHtml", "cs-dl-card", "acct-avatar-file"):
            if needle not in html:
                raise SystemExit("account_patch failed: 已有 4.1 标记但缺 %s" % needle)
        # 下载链接只许往新版走：旧版 JS41 无条件跟 version.json，换成只升不降
        old_dl = '              if (j && /^\\d+(\\.\\d+)*$/.test(String(j.version)) && String(j.version) !== ver) {'
        if old_dl in html:
            new_dl = JS41.split("fetch(\"https://caishen.yanggang.eu.org/version.json")[1]
            new_dl = "              var newer =" + new_dl.split("var newer =")[1].split("if (newer) {")[0] + "if (newer) {"
            html = html.replace(old_dl, new_dl, 1)
        return html
    html = html.replace("</style>", CSS41 + "    </style>", 1)  # 空间导出可能有多个 style，只插第一个
    html = _once(html, AVATAR_VAR_OLD, AVATAR_VAR_NEW, "头像渲染")
    html = _once(html, ACTIONS_OLD, ACTIONS_NEW, "账号操作行")
    # 云端设置没有头像时清掉本机旧头像，避免串账号
    html = _once(html, "            Object.assign(SET, cloudSettings);",
                 "            if (!(\"avatar\" in cloudSettings)) SET.avatar = \"\";\n"
                 "            Object.assign(SET, cloudSettings);",
                 "mergeCloud 头像")
    html = _once(html, "        /* ---------- 初始化 ---------- */",
                 JS41 + "        /* ---------- 初始化 ---------- */", "初始化锚点(4.1)")
    for needle in (MARKER41, "avatarPickerHtml", "cs-dl-card", "acct-avatar-file"):
        if needle not in html:
            raise SystemExit("account_patch failed: 4.1 注入后缺 %s" % needle)
    return html



def _apply_v42(html):
    """4.2 增量：图形预设头像（替字款）+ 上传按钮显式触发（幂等）。"""
    html = html.replace(
        ".acct-avatar-file { position: absolute; width: 1px; height: 1px;\n"
        "        opacity: 0; overflow: hidden; }",
        ".acct-avatar-file { position: absolute; width: 1px; height: 1px;\n"
        "        opacity: 0; overflow: hidden; pointer-events: none; }")
    # 旧字款 CSS 残留清掉（4.1 页面迁移/重复跑都幂等）
    for _line in (
        "      .set-avatar .acct-avatar-char { font-size: 24px; font-weight: 800; color: #fff; line-height: 1; }\n",
        "      .acct-avatar-opt .acct-avatar-char { font-size: 24px; font-weight: 800; color: #fff; line-height: 1; }\n",
    ):
        html = html.replace(_line, "")
    if MARKER42 in html:
        for needle in (MARKER42, "avatarSvg", "acct-avatar-upload", "acct-avatar-file"):
            if needle not in html:
                raise SystemExit("account_patch failed: 已有 4.2 标记但缺 %s" % needle)
        if '["福"' in html or "acct-avatar-char" in html:
            raise SystemExit("account_patch failed: 4.2 后仍残留字款头像")
        return html
    if MARKER41 not in html:
        raise SystemExit("account_patch failed: 缺 4.1 标记，无法叠 4.2")
    html = html.replace("</style>", CSS42 + "    </style>", 1)
    html, n = re.subn(
        r"        var AVATAR_PRESETS = \[.*?        (?=function setAvatar)",
        lambda m: AVATAR_JS.strip("\n") + "\n", html, count=1, flags=re.S)
    if n != 1:
        raise SystemExit("account_patch failed: 旧字款头像块替换 %d 次" % n)
    for needle in (MARKER42, "avatarSvg", "acct-avatar-upload", "acct-avatar-file"):
        if needle not in html:
            raise SystemExit("account_patch failed: 4.2 注入后缺 %s" % needle)
    if '["福"' in html:
        raise SystemExit("account_patch failed: 4.2 后仍残留字款头像")
    return html

def _apply_v43(html):
    """4.3 增量：设置页底部免责声明（用户原文，幂等）。"""
    if MARKER43 in html:
        if DISCLAIMER not in html:
            raise SystemExit("account_patch failed: 已有 4.3 标记但免责声明原文缺失/被改")
        return html
    if MARKER42 not in html:
        raise SystemExit("account_patch failed: 缺 4.2 标记，无法叠 4.3")
    html = html.replace("</style>", CSS43 + "    </style>", 1)
    anchor = "    </div>\n\n    <!-- 底部四栏目导航 -->"
    card = ('      <div class="card cs-disclaimer-card" id="cs-disclaimer">'
            "<!-- " + MARKER43 + " -->\n"
            '        <p class="cs-disclaimer-text">' + DISCLAIMER + "</p>\n"
            "      </div>\n")
    html = _once(html, anchor, card + anchor, "设置页底部锚点(4.3)")
    if MARKER43 not in html or DISCLAIMER not in html:
        raise SystemExit("account_patch failed: 4.3 注入后免责声明缺失")
    return html


# 遮罩修复 cs-gate-v2（2026-12-15 巡检）：深度分析顶部 chips 在 .an-sec 之外
# 未遮（模型概率/撤退总评级/持仓信号+原始概率），K线 canvas 的压力/支撑/
# 持股成本虚线带价格也露。逐项幂等升级：新注入页（模板已含 A/E）、存量页
# （全旧）、已手动同步同款改动的页面（全新）都能跑；锚点缺失大声失败。
# 画图代码与账号模块不在同一脚本段，读不到 ACCT，登录状态以 html.cs-locked 为准。
_GATE_FIXES = [
    # A. chips 纳入遮罩（markGates）
    ('          gate($("wd-unique"));',
     '          gate($("wd-unique"));\n'
     '          /* cs-gate-v2 深度分析顶部 chips（模型概率/撤退总评级/持仓信号+原始概率）在 .an-sec 之外，一并遮 */\n'
     '          document.querySelectorAll("#an-body .an-chips").forEach(gate);',
     "chips 遮罩(markGates)"),
    # B. K线三条虚线未登录不画（drawChart）
    ('          dashLine(a.lines.pressure.price, "#f0883e", "压力", false, true);\n'
     '          dashLine(a.lines.support.price, "#58a6ff", "支撑", true);\n'
     '          if (a.lines.holding_cost) dashLine(a.lines.holding_cost.price, "#e3c341", "持股成本", true);',
     '          /* cs-gate-v2 未登录不画压力/支撑/持股成本虚线（带价格，属敏感指标） */\n'
     '          if (!document.documentElement.classList.contains("cs-locked")) {\n'
     '            dashLine(a.lines.pressure.price, "#f0883e", "压力", false, true);\n'
     '            dashLine(a.lines.support.price, "#58a6ff", "支撑", true);\n'
     '            if (a.lines.holding_cost) dashLine(a.lines.holding_cost.price, "#e3c341", "持股成本", true);\n'
     '          }',
     "K线三线未登录不画(drawChart)"),
    # C. 未登录持股成本不参与纵轴范围，免得从刻度反推（drawChart）
    ('          if (a.lines.holding_cost) {\n'
     '            hi = Math.max(hi, a.lines.holding_cost.price);\n'
     '            lo = Math.min(lo, a.lines.holding_cost.price);\n'
     '          }',
     '          /* cs-gate-v2 未登录持股成本不参与纵轴范围，免得从刻度反推 */\n'
     '          if (a.lines.holding_cost && !document.documentElement.classList.contains("cs-locked")) {\n'
     '            hi = Math.max(hi, a.lines.holding_cost.price);\n'
     '            lo = Math.min(lo, a.lines.holding_cost.price);\n'
     '          }',
     "持股成本纵轴范围(drawChart)"),
    # D. 未登录不提金色虚线说明（线没画，说明会误导）（render）
    ('            (a.lines && a.lines.holding_cost ? "；金色虚线为持股成本线" : "") +',
     '            (a.lines && a.lines.holding_cost && !document.documentElement.classList.contains("cs-locked") ? "；金色虚线为持股成本线" : "") +',
     "金色虚线说明(render)"),
    # E. 登录状态变化通知 K线重画（applyGate；画图段监听 resize 重画）
    ('        function applyGate() {\n'
     '          document.documentElement.classList.toggle("cs-locked", !ACCT);\n'
     '          markGates();\n'
     '        }',
     '        function applyGate() {\n'
     '          document.documentElement.classList.toggle("cs-locked", !ACCT);\n'
     '          markGates();\n'
     '          /* cs-gate-v2 登录状态变了，通知 K线重画（未登录不画压力/支撑/持股成本线） */\n'
     '          try { window.dispatchEvent(new Event("resize")); } catch (e) {}\n'
     '        }',
     "登录状态变化重画K线(applyGate)"),
]

# 模板 JS 必须与 A/E 的新文本逐字一致，否则新注入页会被误判为未升级而重复改
assert _GATE_FIXES[0][1] in JS and _GATE_FIXES[4][1] in JS, \
    "account_patch: JS 模板与 cs-gate-v2 A/E 新文本不一致"


def _apply_gate_fix(html):
    """遮罩修复 cs-gate-v2：逐项幂等升级存量页面（见 _GATE_FIXES 注释）。"""
    for old, new, what in _GATE_FIXES:
        if new in html:
            if html.count(new) != 1:
                raise SystemExit("account_patch failed: %s 新文本出现 %d 次（应为 1）"
                                 % (what, html.count(new)))
            continue
        html = _once(html, old, new, what)
    if "cs-gate-v2" not in html or "#an-body .an-chips" not in html:
        raise SystemExit("account_patch failed: cs-gate-v2 升级后标记/chips 遮罩缺失")
    return html


def _apply_v48(html):
    """4.8 增量：检查更新三条线路全问、取最高版本（幂等）。

    旧逻辑依次问联通云/GitHub/CF，问到第一家成功就停；发版三处同步有
    先后，国内那份没跟上时用户只看到中间版本（2026-12-16 已发 4.7、
    4.3 的 APP 只提示 4.6，像不能越级更新）。改成三家并行全问取最高，
    任一家失败不影响其余两家；三家全失败才报检查失败。"""
    if "var verUrls = [" in html:
        if html.count("var verUrls = [") != 1 or \
                html.count("all version sources failed") != 1:
            raise SystemExit("account_patch failed: 4.8 检查更新标记出现次数不对")
        return html
    old = (
        '            fetchVersion("http://59.80.20.126:8080/version.json?t=" + Date.now())\n'
        '              .catch(function () {\n'
        '                return fetchVersion("https://raw.githubusercontent.com/yg0082/caishen-zhilu/main/version.json?t=" + Date.now());\n'
        '              })\n'
        '              .catch(function () {\n'
        '                return fetchVersion("https://caishen.yanggang.eu.org/version.json?t=" + Date.now());\n'
        '              })\n'
        '              .then(function (latest) {\n')
    new = (
        '            // 4.8：三条线路都问、取最高版本。旧逻辑问到第一家成功就停，\n'
        '            // 发版时三处同步有先后，国内那份还没跟上时只会看到中间版本\n'
        '            // （如已发 4.7 却只提示 4.6，看起来像不能越级更新）。\n'
        '            var verUrls = [\n'
        '              "http://59.80.20.126:8080/version.json?t=",\n'
        '              "https://raw.githubusercontent.com/yg0082/caishen-zhilu/main/version.json?t=",\n'
        '              "https://caishen.yanggang.eu.org/version.json?t="\n'
        '            ];\n'
        '            Promise.all(verUrls.map(function (u) {\n'
        '              return fetchVersion(u + Date.now()).catch(function () { return ""; });\n'
        '            })).then(function (vers) {\n'
        '                var latest = "";\n'
        '                vers.forEach(function (v) {\n'
        '                  if (v && (!latest || cmpVersion(v, latest) > 0)) latest = v;\n'
        '                });\n'
        '                if (!latest) throw new Error("all version sources failed");\n')
    html = _once(html, old, new, "检查更新三线路取最高(4.8)")
    if html.count("var verUrls = [") != 1:
        raise SystemExit("account_patch failed: 4.8 升级后 verUrls 缺失")
    return html



def _apply_v411(html):
    """4.11 增量：下载竞速顺序（幂等）。存量页把 dlUrls/下载卡从
    联通云优先改成 CF/GitHub 默认、联通云备用，APK 壳内三线竞速；
    数据加载器竞速在 adapt_index LOADER（refresh_embedded 每日同步）。"""
    if "cs-race-v411" in html:
        for needle in ("downloadApk3", "apkCu", "exeCu"):
            if needle not in html:
                raise SystemExit("account_patch failed: 已有 4.11 标记但缺 %s" % needle)
        return html
    reps = [
        ('              primary: "http://59.80.20.126:8080/releases/" + name,\n'
         '              fallback: "https://caishen.yanggang.eu.org/releases/" + name',
         '              primary: "https://caishen.yanggang.eu.org/releases/" + name,\n'
         '              fallback: "https://github.com/yg0082/caishen-zhilu/releases/download/v" + latest + "/" + name,\n'
         '              third: "http://59.80.20.126:8080/releases/" + name'),
        ('              window.Android.downloadApk(u.primary, u.fallback, u.name);',
         '              if (typeof window.Android.downloadApk3 === "function") {\n'
         '                window.Android.downloadApk3(u.primary, u.fallback, u.third, u.name);\n'
         '              } else {\n'
         '                window.Android.downloadApk(u.primary, u.fallback, u.name);\n'
         '              }'),
    ]
    reps.append(('msg.innerHTML = \'<a href="http://59.80.20.126:8080/releases/caishen-zhilu-v\' +',
                 'msg.innerHTML = \'<a href="https://caishen.yanggang.eu.org/releases/caishen-zhilu-v\' +'))
    # 下载卡存量页：联通云优先 -> CF/GitHub 默认、联通云备用
    card_reps = [
        ('apk: "http://59.80.20.126:8080/releases/caishen-zhilu-v" + v + ".apk",\n'
         '              apkAlt: "https://caishen.yanggang.eu.org/releases/caishen-zhilu-v" + v + ".apk",\n'
         '              exe: "http://59.80.20.126:8080/releases/caishen-zhilu-v" + v + ".exe",\n'
         '              exeAlt: "https://caishen.yanggang.eu.org/releases/caishen-zhilu-v" + v + ".exe"',
         'apk: "https://caishen.yanggang.eu.org/releases/caishen-zhilu-v" + v + ".apk",\n'
         '              apkAlt: "https://github.com/yg0082/caishen-zhilu/releases/download/v" + v + "/caishen-zhilu-v" + v + ".apk",\n'
         '              apkCu: "http://59.80.20.126:8080/releases/caishen-zhilu-v" + v + ".apk",\n'
         '              exe: "https://caishen.yanggang.eu.org/releases/caishen-zhilu-v" + v + ".exe",\n'
         '              exeAlt: "https://github.com/yg0082/caishen-zhilu/releases/download/v" + v + "/caishen-zhilu-v" + v + ".exe",\n'
         '              exeCu: "http://59.80.20.126:8080/releases/caishen-zhilu-v" + v + ".exe"'),
        ("上面是国内线路，下载慢或打不开就用备用线路：",
         "上面走 CF 线路，下载慢或打不开就用备用线路："),
        ('$("cs-dl-apk-alt").href = n.apkAlt; $("cs-dl-exe-alt").href = n.exeAlt;',
         '$("cs-dl-apk-alt").href = n.apkAlt; $("cs-dl-exe-alt").href = n.exeAlt;\n'
         '                if ($("cs-dl-apk-cu")) $("cs-dl-apk-cu").href = n.apkCu;\n'
         '                if ($("cs-dl-exe-cu")) $("cs-dl-exe-cu").href = n.exeCu;'),
    ]
    for old_c, new_c in card_reps:
        if new_c in html:
            continue
        html = _once(html, old_c, new_c, "4.11 下载卡顺序")
    for old, new in reps:
        html = _once(html, old, new, "4.11 下载竞速")
    html = html.replace("function dlUrls(latest) {",
                        "function dlUrls(latest) { /* cs-race-v411 */", 1)
    for needle in ("cs-race-v411", "downloadApk3"):
        if needle not in html:
            raise SystemExit("account_patch failed: 4.11 升级后缺 %s" % needle)
    return html



def _apply_v413(html):
    """4.13 防回退：战绩买卖记录一份简洁记录卡（2026-12-21 用户定
    「上面有了的下面就不要显示」），每个数字只出现一次。页面带模拟交易
    记录时必须有 cs-hist-v413 新标记，且不得带回重复字段。"""
    if "trade-hist-row" in html:
        if "cs-hist-v413" not in html or "trade-hist-card" not in html:
            raise SystemExit("account_patch failed: 买卖记录缺 4.13 简洁记录卡标记")
        for dup in ("剩余含费成本", "histDetail", "盈亏见卖出记录"):
            if dup in html:
                raise SystemExit("account_patch failed: 买卖记录重复字段残留 %s" % dup)
    return html


def _apply_v414(html):
    """4.14 增量：模拟交易云同步修复（2026-12-22 用户截图：空间与 APP
    不同步，卖旧买新后 APP 还显示旧持仓）。根因：tradeSnapshot 每 30 秒
    经 tradeSave 刷新 updatedAt 并推云，开着旧持仓的一端永远覆盖另一端
    的真实买卖；sync_get 只在初始化拉一次。修复：①snapshot 只存本机
    equity，不改 updatedAt、不推云；②合并按真实交易判定（resetAt 优先
    于对方末笔、笔数多者胜、等长比末笔时间、再比 updatedAt），救回
    笔数多的一端；③已登录每 60 秒 + 切回前台拉取合并，本机胜且与云端
    不同才推回。幂等。"""
    if "mergeTradeCloud" not in html:
        return html
    if "cs-tradesync-v414" in html:
        for needle in ("tradeWins", "pullSync", "resetAt",
                       "setInterval(pullSync, 60000)"):
            if needle not in html:
                raise SystemExit("account_patch failed: 已有 4.14 标记但缺 %s" % needle)
        m = re.search(r"function tradeSnapshot\(\) \{.*?\n        \}", html, re.S)
        if not m or "tradeSave()" in m.group(0):
            raise SystemExit("account_patch failed: tradeSnapshot 仍走 tradeSave 推云")
        return html
    reps = [
        ('        var syncTimer = null, syncPending = false, syncStatus = "";',
         '        var syncTimer = null, syncPending = false, syncStatus = "";\n'
         '        var syncDirty = false, syncPulling = false, syncGen = 0;'),
        ('''        function mergeCloud(cloudWatch, cloudSettings, cloudTrade) {
          var seen = {}, merged = [];
          watchList.forEach(function (e) { if (!seen[e.c]) { seen[e.c] = 1; merged.push(e); } });
          (cloudWatch || []).forEach(function (e) {
            if (e && e.c && !seen[e.c]) { seen[e.c] = 1; merged.push({ c: e.c, n: e.n || e.c }); }
          });
          watchList = merged;
          storeSet("cs_watch_v1", watchList);
          if (cloudSettings && Object.keys(cloudSettings).length) {
            if (!("avatar" in cloudSettings)) SET.avatar = "";
            Object.assign(SET, cloudSettings);
            storeSet("cs_settings_v1", SET);
            applySettings(); syncSettingsUI();
          }
          renderWatch(); syncFavButtons();
          if (typeof mergeTradeCloud === "function") mergeTradeCloud(cloudTrade);
        }''',
         '''        function mergeCloud(cloudWatch, cloudSettings, cloudTrade, authoritative) {
          /* cs-tradesync-v414：登录/初始化并集保本机自选；定期拉取以云端
             为准，否则另一端删掉的自选会被本机并集复活再推回去。 */
          if (authoritative) {
            if (Array.isArray(cloudWatch)) {
              var seenA = {};
              watchList = cloudWatch.filter(function (e) {
                if (!e || !e.c || seenA[e.c]) return false;
                seenA[e.c] = 1; return true;
              }).map(function (e) { return { c: e.c, n: e.n || e.c }; });
              storeSet("cs_watch_v1", watchList);
            }
          } else {
            var seen = {}, merged = [];
            watchList.forEach(function (e) { if (!seen[e.c]) { seen[e.c] = 1; merged.push(e); } });
            (cloudWatch || []).forEach(function (e) {
              if (e && e.c && !seen[e.c]) { seen[e.c] = 1; merged.push({ c: e.c, n: e.n || e.c }); }
            });
            watchList = merged;
            storeSet("cs_watch_v1", watchList);
          }
          if (cloudSettings && Object.keys(cloudSettings).length) {
            if (!("avatar" in cloudSettings)) SET.avatar = "";
            Object.assign(SET, cloudSettings);
            storeSet("cs_settings_v1", SET);
            applySettings(); syncSettingsUI();
          }
          renderWatch(); syncFavButtons();
          if (typeof mergeTradeCloud === "function") return mergeTradeCloud(cloudTrade);
          return "";
        }'''),
        ('''        function pushSync() {
          if (!ACCT) return;
          syncStatus = "同步中…"; renderAcctStatus();
          if (typeof tradeLoad === "function") tradeLoad();
          acctApi("/api/sync_put", { watch: watchList, settings: SET, trade: TRADE }).then(function () {
            syncPending = false; syncStatus = "已同步到云端"; renderAcctStatus();
          }).catch(function (e) {
            if (/登录已过期/.test(e.message)) { acctLogout(true); return; }
            syncPending = true; syncStatus = "同步失败，稍后自动重试"; renderAcctStatus();
            clearTimeout(syncTimer);
            syncTimer = setTimeout(pushSync, 30000);
          });
        }
        function scheduleSync() {
          if (!ACCT) return;
          clearTimeout(syncTimer);
          syncTimer = setTimeout(pushSync, 800);
        }''',
         '''        function pushSync() {
          if (!ACCT) return;
          var gen = syncGen;
          syncStatus = "同步中…"; renderAcctStatus();
          if (typeof tradeLoad === "function") tradeLoad();
          acctApi("/api/sync_put", { watch: watchList, settings: SET, trade: TRADE }).then(function () {
            syncPending = false;
            if (gen === syncGen) syncDirty = false;
            syncStatus = "已同步到云端"; renderAcctStatus();
          }).catch(function (e) {
            if (/登录已过期/.test(e.message)) { acctLogout(true); return; }
            syncPending = true; syncStatus = "同步失败，稍后自动重试"; renderAcctStatus();
            clearTimeout(syncTimer);
            syncTimer = setTimeout(pushSync, 30000);
          });
        }
        function scheduleSync() {
          if (!ACCT) return;
          syncDirty = true; syncGen++;
          clearTimeout(syncTimer);
          syncTimer = setTimeout(pushSync, 800);
        }
        /* 4.14：开着页面也要跟上另一端的买卖——每 60 秒拉一次、切回
           前台立即拉；本机有未推的变更先推不拉，免得被云端旧数据盖掉；
           合并后只有本机模拟账户胜出且与云端不同才推回，两端不打架。 */
        function pullSync() {
          if (!ACCT || document.hidden || syncPulling) return;
          if (syncDirty || syncPending) { pushSync(); return; }
          syncPulling = true;
          acctApi("/api/sync_get", {}).then(function (j) {
            syncPulling = false;
            var r = mergeCloud(j.watch, j.settings, j.trade, true);
            if (r === "local") pushSync();
            else { syncStatus = "已同步到云端"; renderAcctStatus(); }
          }).catch(function (e) {
            syncPulling = false;
            if (/登录已过期/.test(e.message)) acctLogout(true);
          });
        }
        setInterval(pullSync, 60000);
        document.addEventListener("visibilitychange", function () {
          if (!document.hidden) pullSync();
        });
        window.addEventListener("focus", pullSync);'''),
        ('          return { cash: TRADE_INIT_CASH, created: bjDateStr(), positions: {}, trades: [], equity: [] };',
         '          return { cash: TRADE_INIT_CASH, created: bjDateStr(), positions: {}, trades: [], equity: [], resetAt: 0 };'),
        ('''        function mergeTradeCloud(cloud) {
          if (!ACCT) return;
          tradeLoad();
          if (!cloud || typeof cloud.cash !== "number" || !cloud.positions || !Array.isArray(cloud.trades)) return;
          if (!Array.isArray(cloud.equity)) cloud.equity = [];
          var localHas = tradeHasData(TRADE), cloudHas = tradeHasData(cloud);
          var useCloud = false;
          if (cloudHas && !localHas) useCloud = true;
          else if (cloudHas && localHas && (cloud.updatedAt || 0) > (TRADE.updatedAt || 0)) useCloud = true;
          if (useCloud) {
            TRADE = cloud;
            storeSet(tradeKey(), TRADE);
            renderTrade(); renderTradeRecord();
          }
        }''',
         '''        /* 4.14 合并判定按真实交易，不按 updatedAt（旧版 snapshot 每
           30 秒刷 updatedAt 推云，旧持仓一端永远赢、真买卖被覆盖）：
           先看重置（resetAt 晚于对方末笔交易则重置胜，重置后又交易的
           同理），再比交易笔数多者胜，等长比末笔交易时间，最后才比
           updatedAt。返回 "cloud"/"local"/"same"，local 表示本机胜且
           与云端不同、调用方应推回云端救回数据。 */
        function tradeLastTs(t) {
          var tr = (t && t.trades) || [];
          if (!tr.length) return 0;
          var x = tr[tr.length - 1] || {};
          if (x.ts) return +x.ts || 0;
          var d = String(x.date || "").split("-"), hm = String(x.time || "00:00").split(":");
          if (d.length !== 3) return 0;
          return Date.UTC(+d[0], +d[1] - 1, +d[2], (+hm[0] || 0) - 8, +hm[1] || 0);
        }
        function tradeSig(t) {
          return JSON.stringify([t.cash, t.positions, t.trades, t.resetAt || 0]);
        }
        function tradeWins(a, b) {
          var ar = +a.resetAt || 0, br = +b.resetAt || 0;
          var al = tradeLastTs(a), bl = tradeLastTs(b);
          if (ar && ar > bl && ar >= br) return true;
          if (br && br > al && br > ar) return false;
          var ac = (a.trades || []).length, bc = (b.trades || []).length;
          if (ac !== bc) return ac > bc;
          if (al !== bl) return al > bl;
          return (+a.updatedAt || 0) > (+b.updatedAt || 0);
        }
        function mergeTradeCloud(cloud) {
          if (!ACCT) return "";
          tradeLoad();
          if (!cloud || typeof cloud.cash !== "number" || !cloud.positions || !Array.isArray(cloud.trades)) {
            return (tradeHasData(TRADE) || TRADE.resetAt) ? "local" : "";
          }
          if (!Array.isArray(cloud.equity)) cloud.equity = [];
          if (tradeWins(cloud, TRADE)) {
            var eq = {}, mergedEq = [];
            (TRADE.equity || []).forEach(function (e) { if (e && e.date) eq[e.date] = e; });
            cloud.equity.forEach(function (e) { if (e && e.date) eq[e.date] = e; });
            Object.keys(eq).sort().forEach(function (d) { mergedEq.push(eq[d]); });
            cloud.equity = mergedEq;
            TRADE = cloud;
            storeSet(tradeKey(), TRADE);
            renderTrade(); renderTradeRecord();
            return "cloud";
          }
          return tradeSig(TRADE) !== tradeSig(cloud) ? "local" : "same";
        }'''),
        ('''          else TRADE.equity.push({ date: today, total: tot.total, idx: idx });
          tradeSave();
        }''',
         '''          else TRADE.equity.push({ date: today, total: tot.total, idx: idx });
          /* 4.14：snapshot 只记本机净值曲线，绝不走 tradeSave——那会刷
             updatedAt 并推云，开着旧持仓的一端每 30 秒覆盖另一端的真
             买卖。equity 随下一次真实交易/同步顺带上云。 */
          storeSet(tradeKey(), TRADE);
        }'''),
        ('TRADE.trades.push({ date: today, time: time, side: "buy",',
         'TRADE.trades.push({ date: today, time: time, ts: Date.now(), side: "buy",'),
        ('TRADE.trades.push({ date: today, time: time, side: "sell",',
         'TRADE.trades.push({ date: today, time: time, ts: Date.now(), side: "sell",'),
        ('            TRADE = tradeFresh(); tradeSave(); tradeSnapshot();',
         '            TRADE = tradeFresh(); TRADE.resetAt = Date.now(); tradeSave(); tradeSnapshot();'),
    ]
    for old, new in reps:
        if new in html:
            continue
        html = _once(html, old, new, "4.14 模拟交易云同步")
    for needle in ("cs-tradesync-v414", "tradeWins", "pullSync", "resetAt",
                   "setInterval(pullSync, 60000)"):
        if needle not in html:
            raise SystemExit("account_patch failed: 4.14 升级后缺 %s" % needle)
    m = re.search(r"function tradeSnapshot\(\) \{.*?\n        \}", html, re.S)
    if not m or "tradeSave()" in m.group(0):
        raise SystemExit("account_patch failed: tradeSnapshot 仍走 tradeSave 推云")
    return html


def _apply_v415(html):
    """4.15 增量（2026-12-23 用户截图：持仓荣联科技可卖 4000 股，点卖出
    却弹「不在当日可买名单，不能模拟买入」）：卖出不受当日可买名单
    限制——有持仓就能打开卖出票据并成交，股票名从持仓 pos.name 回退；
    买入/加仓仍受可买名单限制（openTicket 拦截措辞不变，票据内切到
    买入由 ticketValidate 校验层拦）。renderTicket/updateTicket/
    executeTicket 的 stockByCode 为 null 时不得崩。另带用户 2026-12-22
    定的下次改版 4 处：战绩明细一行一项不叠字、持仓卡盈亏金额/百分比
    分两行且今日盈亏标签不折行对齐、自选/模拟买入并排、概率百分比
    移到优选卡右上角。幂等。"""
    if "openTicket" not in html:
        return html
    if "cs-sellfix-v415" in html:
        for needle in ("cs-sellfix-v415", "cs-ui-v415", "pick-actions",
                       "不能模拟买入。卖出不受影响"):
            if needle not in html:
                raise SystemExit("account_patch failed: 已有 4.15 标记但缺 %s" % needle)
        if "esc(stockByCode(ticket.code).name)" in html:
            raise SystemExit("account_patch failed: renderTicket 仍对 stockByCode 裸取 name")
        return html
    reps = [
        ("""          if (side === "buy") {
            if (qty % 100 !== 0) {""",
         """          if (side === "buy") {
            /* cs-sellfix-v415：买入/加仓仍受当日可买名单限制，卖出不受 */
            if (!(typeof stockByCode === "function" && stockByCode(code))) {
              out.block = "这只不在当日可买名单里（沪深主板、非 ST、非当日涨停），不能模拟买入。卖出不受影响，可切到卖出。";
              return out;
            }
            if (qty % 100 !== 0) {"""),
        ('          $("ticket-title").innerHTML = esc(st ? st.name : code) +',
         '          $("ticket-title").innerHTML = esc(st ? st.name : ((TRADE.positions[code] || {}).name || code)) +'),
        ('esc(stockByCode(ticket.code).name)',
         'esc((stockByCode(ticket.code) || TRADE.positions[ticket.code] || {}).name || ticket.code)'),
        ('          var code = ticket.code, st = stockByCode(code), q = v.q;',
         '          var code = ticket.code, st = stockByCode(code), q = v.q;\n'
         '          var tname = (st && st.name) || (TRADE.positions[code] && TRADE.positions[code].name) || code;'),
        ('            var pos = TRADE.positions[code] || (TRADE.positions[code] = { name: st.name, lots: [] });\n'
         '            pos.name = st.name;',
         '            var pos = TRADE.positions[code] || (TRADE.positions[code] = { name: tname, lots: [] });\n'
         '            pos.name = tname;'),
        ('TRADE.trades.push({ date: today, time: time, ts: Date.now(), side: "buy", code: code, name: st.name,',
         'TRADE.trades.push({ date: today, time: time, ts: Date.now(), side: "buy", code: code, name: tname,'),
        ('            toast("模拟买入成功：" + st.name +',
         '            toast("模拟买入成功：" + tname +'),
        ('TRADE.trades.push({ date: today, time: time, ts: Date.now(), side: "sell", code: code, name: st.name,',
         'TRADE.trades.push({ date: today, time: time, ts: Date.now(), side: "sell", code: code, name: tname,'),
        ('            toast("模拟卖出成功：" + st.name +',
         '            toast("模拟卖出成功：" + tname +'),
        ("""          var st = (typeof stockByCode === "function") ? stockByCode(code) : null;
          if (!st) { toast("这只不在当日可买名单里（沪深主板、非 ST、非当日涨停），不能模拟买入"); return; }
          if (!TRADE) tradeLoad();
          var pos = TRADE.positions[code];""",
         """          var st = (typeof stockByCode === "function") ? stockByCode(code) : null;
          if (!TRADE) tradeLoad();
          var pos = TRADE.positions[code];
          /* cs-sellfix-v415：卖出不受当日可买名单限制（持仓股当日涨停
             被剔出可买名单也必须能卖）；买入/加仓仍按原规矩拦截。 */
          if (!st && !(side === "sell" && pos && posQty(pos) > 0)) {
            toast(side === "sell" ? "没有这只的持仓，不能卖出"
              : "这只不在当日可买名单里（沪深主板、非 ST、非当日涨停），不能模拟买入");
            return;
          }"""),
        ("'<span><button type=\"button\" class=\"pick-name stock-open\"",
         "'<span class=\"pick-main\"><button type=\"button\" class=\"pick-name stock-open\""),
        ("""            var fav = card.querySelector(".fav-add");
            if (fav) fav.parentNode.insertBefore(b, fav.nextSibling);
            else nameBtn.parentNode.insertBefore(b, nameBtn.nextSibling);""",
         """            var fav = card.querySelector(".fav-add");
            /* cs-ui-v415：自选+模拟买入包成一组并排，不再上下两行 */
            var acts = document.createElement("span");
            acts.className = "pick-actions";
            nameBtn.parentNode.insertBefore(acts, nameBtn.nextSibling);
            if (fav) acts.appendChild(fav);
            acts.appendChild(b);"""),
        ('fmtSignedMoney(pnl) + " · " + fmtPct(pnlPct) + "</div></div>"',
         'fmtSignedMoney(pnl) + \'</div><div class="v-sub \' + dirOf(pnl) + \'">\' + fmtPct(pnlPct) + "</div></div>"'),
    ]
    for _i, (old, new) in enumerate(reps):
        if new in html:
            continue
        html = _once(html, old, new, "4.15 卖出修复/UI #%d" % _i)
    css_reps = [
        (".pick-head {\n        display: flex; align-items: center; gap: 14px;",
         ".pick-head {\n        display: flex; align-items: flex-start; gap: 14px;"),
        (".pick-score { margin-left: auto; text-align: right; flex: none; }",
         ".pick-main { flex: 1; min-width: 0; }\n"
         "      .pick-actions { display: inline-flex; gap: 8px; flex-wrap: nowrap; margin-left: 8px; vertical-align: 2px; }\n"
         "      .pick-actions .fav-add, .pick-actions .trade-add { margin-left: 0; }\n"
         "      .pick-score { margin-left: auto; text-align: right; flex: none; align-self: flex-start; padding-top: 1px; }"),
        (".pick-arrow { flex: none; color: var(--ink-3); font-size: 13px; }",
         ".pick-arrow { flex: none; color: var(--ink-3); font-size: 13px; align-self: flex-start; margin-top: 7px; }"),
        (".trade-pos-grid .l { font-size: 12px; color: var(--ink-3); }",
         ".trade-pos-grid .l { font-size: 12px; color: var(--ink-3); white-space: nowrap; }\n"
         "      .trade-pos-grid .v-sub { font-size: 13px; font-weight: 700; line-height: 1.4; white-space: nowrap; }\n"
         "      .trade-pos-grid .v-sub.up { color: var(--up); } .trade-pos-grid .v-sub.down { color: var(--down); }"),
        ("""      .trade-hist-detail {
        grid-column: 1 / -1; display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
        gap: 3px 14px; font-size: 12.5px; color: var(--ink-2); padding: 2px 0 4px;
      }
      .trade-hist-detail > span { min-width: 0; white-space: nowrap; }""",
         """      .trade-hist-detail {
        grid-column: 1 / -1; display: grid; grid-template-columns: minmax(0, 1fr);
        gap: 2px; font-size: 12.5px; color: var(--ink-2); padding: 2px 0 4px;
      }
      .trade-hist-detail > span { min-width: 0; display: flex; justify-content: space-between; gap: 12px; }
      .trade-hist-detail b { text-align: right; }
      .trade-hist-main .sub { white-space: nowrap; }"""),
    ]
    for old, new in css_reps:
        if new in html:
            continue
        if old not in html:
            raise SystemExit("account_patch failed: 4.15 CSS 锚点缺失 %s" % old[:60])
        html = html.replace(old, new)
    html = html.replace("function openTicket(code, side) {",
                        "function openTicket(code, side) { /* cs-ui-v415 */", 1)
    for needle in ("cs-sellfix-v415", "cs-ui-v415", "pick-actions", "pick-main",
                   "v-sub", "卖出不受影响"):
        if needle not in html:
            raise SystemExit("account_patch failed: 4.15 升级后缺 %s" % needle)
    if "esc(stockByCode(ticket.code).name)" in html:
        raise SystemExit("account_patch failed: renderTicket 仍裸取 name")
    return html



SP_CSS = """
      /* cs-sellpoint-v416 盘中卖点提醒 */
      /* cs-sptag-v417 自选提醒整行圆角矩形（禁胶囊椭圆） */
      .sp-line { display:block; margin:8px 0; padding:8px 10px; border-left:3px solid var(--ink-3);
        background:rgba(127,127,127,.08); border-radius:6px; font-size:13px; line-height:1.55;
        white-space:normal; overflow-wrap:anywhere; }
      .sp-line.sp-red { border-left-color:#f85149; color:#f85149; font-weight:700; }
      .sp-line.sp-yellow { border-left-color:var(--warn,#f0b24c); color:var(--warn,#f0b24c); font-weight:700; }
      .sp-line.sp-none { color:var(--ink-3); }
      .sp-tag { display:inline-block; margin:3px 0 0 6px; padding:6px 9px; border-radius:8px;
        font-size:12.5px; line-height:1.55; white-space:normal; overflow-wrap:anywhere; font-weight:700;
        box-sizing:border-box; max-width:100%; }
      .sp-tag.sp-red { color:#fff; background:#c93a34; }
      .sp-tag.sp-yellow { color:#3a2a00; background:#f0b24c; }
      .wl-row > .sp-tag { display:block; grid-column:1 / -1; margin:0; }
      .c-stock .sp-tag { display:block; margin:4px 0 0; }
"""

SP_JS = r"""
<script>
/* cs-sellpoint-v416 盘中卖点提醒（2026-12-23 用户批准：短线今天买明天卖，
   卖点自己选，系统只提醒不自动卖；模拟持仓/持仓跟踪/自选/个股详情/
   优选前五/候选6-30小标统一同一函数。阈值：炸板、冲高回落(最高涨>=3%
   且较最高回落>=1.5%)、破均价、跌幅<=-3%、浮盈回吐>=2pp(仅模拟持仓)；
   >=2项红、1项黄、0项暂无。仅实时行情且日期为今天、交易时段/午休显示。 */
(function () {
  var SPQ = {}, lastFetch = 0, fetching = false;
  function bj() { return new Date(Date.now() + (8 * 60 + new Date().getTimezoneOffset()) * 60000); }
  function p2(n) { return (n < 10 ? "0" : "") + n; }
  function todayStr() { var d = bj(); return d.getFullYear() + "-" + p2(d.getMonth() + 1) + "-" + p2(d.getDate()); }
  function todayCompact() { return todayStr().replace(/-/g, ""); }
  function inSession() {
    var d = bj(), day = d.getDay(), mins = d.getHours() * 60 + d.getMinutes();
    return day >= 1 && day <= 5 && mins >= 570 && mins < 900;
  }
  function symOf(c) { return /^(920|83|43|87|88)/.test(c) ? "bj" + c : (c.charAt(0) === "6" ? "sh" : "sz") + c; }
  function f2(v) { return (+v).toFixed(2); }
  function fp(v) { return (v > 0 ? "+" : "") + v.toFixed(2) + "%"; }
  function sellPoint(q, opts) {
    opts = opts || {};
    if (!q || q.src !== "live" || String(q.time || "").slice(0, 8) !== todayCompact() || !inSession()) return null;
    var price = +q.price, pre = +q.pre, high = +q.high, avg = +q.avg, lu = +q.limitUp;
    if (!(price > 0) || !(pre > 0)) return null;
    var pct = q.pct != null ? +q.pct : (price / pre - 1) * 100;
    var reasons = [];
    if (lu > 0 && high >= lu - 0.01 && price < lu - 0.01)
      reasons.push("炸板（最高 " + f2(high) + " 触及涨停 " + f2(lu) + "，现价 " + f2(price) + " 已打开）");
    if (high > 0) {
      var highPct = (high / pre - 1) * 100, drop = (1 - price / high) * 100;
      if (highPct >= 3 && drop >= 1.5)
        reasons.push("冲高回落（最高 " + f2(high) + " " + fp(highPct) + "，现价 " + f2(price) + " 较最高回落 " + drop.toFixed(2) + "%）");
    }
    if (avg > 0 && price < avg)
      reasons.push("跌破均价线（现价 " + f2(price) + " < 均价 " + f2(avg) + "）");
    if (pct <= -3)
      reasons.push("跌幅扩大（现价 " + f2(price) + "，" + fp(pct) + "）");
    if (opts.cost > 0 && high > 0) {
      var hiPnl = (high / opts.cost - 1) * 100, nowPnl = (price / opts.cost - 1) * 100;
      if (hiPnl > 0 && hiPnl - nowPnl >= 2)
        reasons.push("浮盈回吐（最高浮盈 " + fp(hiPnl) + "，现浮盈 " + fp(nowPnl) + "，回吐 " + (hiPnl - nowPnl).toFixed(2) + " 个百分点）");
    }
    return { level: reasons.length >= 2 ? 2 : reasons.length, reasons: reasons };
  }
  window.__csSellPoint = sellPoint;
  /* cs-spflash-v418：提醒缓存。renderWatch/renderTrade 整表 innerHTML
     重建时同步拼回已有提醒，高度不先塌后涨（4.16/4.17 自选每刷新闪一下：
     重建 markup 无 sp-tag，300ms 防抖后 scan 才补回）。 */
  var SPCACHE = {};
  function spEsc(t) { return String(t).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;"); }
  window.__csSpTagHtml = function (code) {
    var c = SPCACHE["wl:" + code];
    return c ? '<span class="' + c.cls + '">' + spEsc(c.text) + "</span>" : "";
  };
  window.__csSpTradeHtml = function (code) {
    var c = SPCACHE["trade:" + code];
    return c ? '<div class="' + c.cls + '">' + spEsc(c.text) + "</div>" : "";
  };
  function tradeInfo() {
    var out = {}, today = todayStr();
    try {
      for (var i = 0; i < localStorage.length; i++) {
        var k = localStorage.key(i);
        if (!k || k.indexOf("cs_trade_v1_") !== 0) continue;
        var t = JSON.parse(localStorage.getItem(k) || "null");
        if (!t || !t.positions) continue;
        Object.keys(t.positions).forEach(function (code) {
          var pos = t.positions[code], qty = 0, cost = 0, avail = 0;
          (pos.lots || []).forEach(function (l) {
            qty += +l.qty || 0; cost += +l.cost || 0;
            if (l.date < today) avail += +l.qty || 0;
          });
          if (qty > 0) out[code] = { cost: cost / qty, avail: avail, qty: qty };
        });
      }
    } catch (e) {}
    return out;
  }
  function collectCodes() {
    var set = {};
    function add(c) { if (/^\d{6}$/.test(String(c || ""))) set[c] = 1; }
    (window.CANDIDATES || []).forEach(function (c) { add(c.code); });
    Object.keys(window.TRACK || {}).forEach(add);
    try { (JSON.parse(localStorage.getItem("cs_watch_v1") || "[]") || []).forEach(function (e) { add(e.c); }); } catch (e) {}
    Object.keys(tradeInfo()).forEach(add);
    document.querySelectorAll("[data-analysis-code],[data-wd-open],[data-track-badge]").forEach(function (el) {
      add(el.getAttribute("data-analysis-code")); add(el.getAttribute("data-wd-open")); add(el.getAttribute("data-track-badge"));
    });
    ["an-title", "wd-title"].forEach(function (id) {
      var el = document.getElementById(id), m = el && el.textContent.match(/\d{6}/);
      if (m) add(m[0]);
    });
    return Object.keys(set).sort();
  }
  window.__csSellPointCodes = collectCodes;
  function fetchQuotes() {
    if (fetching || Date.now() - lastFetch < 20000) return;
    var codes = collectCodes();
    if (!codes.length) return;
    fetching = true; lastFetch = Date.now();
    fetch("https://qt.gtimg.cn/q=" + codes.map(symOf).join(",") + "&_=" + Date.now())
      .then(function (r) { return r.text(); }).then(function (txt) {
        codes.forEach(function (code) {
          var hit = txt.match(new RegExp("v_" + symOf(code) + "=\"([^\"]*)\""));
          if (!hit) return;
          var f = hit[1].split("~");
          if (f.length < 52 || !(+f[3] > 0)) return;
          SPQ[code] = { price: +f[3], pre: +f[4], open: +f[5], time: f[30] || "",
            pct: +f[32], high: +f[33], low: +f[34],
            limitUp: +f[47] || Math.round(+f[4] * 1.1 * 100) / 100,
            limitDown: +f[48] || Math.round(+f[4] * 0.9 * 100) / 100,
            avg: +f[51], src: "live" };
        });
        scan();
      }).catch(function () {}).then(function () { fetching = false; });
  }
  function titleFor(r, mode, info) {
    if (!r.level) return "盘中暂无卖点信号" + (info && info.avail === 0 ? " · 今日不可卖（T+1）" : "");
    if (info && info.avail === 0) return "盘中信号 · 今日不可卖（T+1），仅供参考";
    if (mode === "pick-unheld") return r.level >= 2 ? "盘中走弱 · 谨慎追高" : "盘中注意 · 谨慎追高";
    return r.level >= 2 ? "盘中卖点提醒 · 考虑卖出" : "盘中注意";
  }
  function upsert(parent, anchor, cls, r, mode, info, cacheKey) {
    if (!parent) return;
    var el = parent.querySelector(":scope > .sp-line, :scope > .sp-tag") ||
             (anchor && anchor.parentNode === parent ? null : parent.querySelector(".sp-line, .sp-tag"));
    var show = r && (mode === "full" || r.level > 0);
    if (!show) { if (cacheKey) delete SPCACHE[cacheKey]; if (el) el.remove(); return; }
    var wantCls = cls + (r.level >= 2 ? " sp-red" : r.level === 1 ? " sp-yellow" : " sp-none");
    var text = titleFor(r, mode, info) + (r.reasons.length ? "：" + r.reasons.join("；") : "");
    if (cacheKey) SPCACHE[cacheKey] = { cls: wantCls, text: text };
    if (!el) {
      el = document.createElement(cls === "sp-tag" ? "span" : "div");
      if (anchor && anchor.parentNode === parent) parent.insertBefore(el, anchor.nextSibling);
      else if (anchor && anchor.parentNode) anchor.parentNode.insertBefore(el, anchor.nextSibling);
      else parent.appendChild(el);
    }
    if (el.className !== wantCls) el.className = wantCls;
    if (el.textContent !== text) el.textContent = text;
  }
  function scan() {
    var ti = tradeInfo();
    document.querySelectorAll(".trade-pos").forEach(function (card) {
      var b = card.querySelector("[data-analysis-code]"), code = b && b.getAttribute("data-analysis-code");
      if (!code) return;
      var info = ti[code] || null;
      upsert(card, card.querySelector(".trade-alert") || card.querySelector(".trade-pos-meta"),
        "sp-line", sellPoint(SPQ[code], info || {}), "full", info, "trade:" + code);
    });
    document.querySelectorAll(".track-card").forEach(function (card) {
      var badge = card.querySelector("[data-track-badge]"), code = badge && badge.getAttribute("data-track-badge");
      if (!code) return;
      upsert(card, card.querySelector(".track-change") || card.querySelector(".track-grid"),
        "sp-line", sellPoint(SPQ[code], {}), "full", null);
    });
    document.querySelectorAll(".wl-row").forEach(function (row) {
      var b = row.querySelector("[data-wd-open]"), code = b && b.getAttribute("data-wd-open");
      if (!code) return;
      /* cs-sptag-v417：清旧版塞在 .wl-meta 窄列里的残留，提醒独占整行 */
      row.querySelectorAll(".wl-meta .sp-tag, .wl-meta .sp-line").forEach(function (x) { x.remove(); });
      upsert(row, null, "sp-tag", sellPoint(SPQ[code], {}), "tag", null, "wl:" + code);
    });
    document.querySelectorAll("#picks .pick").forEach(function (card) {
      var b = card.querySelector(".pick-name"), code = b && b.getAttribute("data-analysis-code");
      if (!code) return;
      var info = ti[code] || null, held = !!info || !!card.querySelector(".tag-hold");
      upsert(card, card.querySelector(".pick-head"), "sp-line",
        sellPoint(SPQ[code], info || {}), held ? "tag" : "pick-unheld", info);
    });
    document.querySelectorAll("#cand-body tr.cand-row").forEach(function (tr) {
      var code = tr.getAttribute("data-analysis-code"), cell = tr.querySelector(".c-stock");
      if (!code || !cell) return;
      upsert(cell, null, "sp-tag", sellPoint(SPQ[code], {}), "tag", null);
    });
    [["analysis-overlay", "an-title", "an-body"], ["wd-overlay", "wd-title", null]].forEach(function (cfg) {
      var ov = document.getElementById(cfg[0]);
      if (!ov || ov.hidden) return;
      var t = document.getElementById(cfg[1]), m = t && t.textContent.match(/\d{6}/);
      if (!m) return;
      var code = m[0], info = ti[code] || null, r = sellPoint(SPQ[code], info || {});
      if (cfg[2]) {
        var body = document.getElementById(cfg[2]);
        if (body) upsert(body, body.querySelector(".an-chips"), "sp-line cs-gate", r, "full", info);
      } else {
        var avg = document.getElementById("wd-avg");
        if (avg && avg.parentNode) upsert(avg.parentNode, avg, "sp-line cs-gate", r, "full", info);
      }
    });
  }
  var scanning = false;
  function scanGuarded() {
    if (scanning) return;
    scanning = true;
    try { scan(); } finally { scanning = false; }
  }
  window.__csSellPointScan = scanGuarded;
  /* cs-spflash-v418：scan 走微任务尽快补齐（绘制前），不再 300ms 防抖
     拖延造成先塌后涨；fetchQuotes 自带 20 秒节流不高频拉行情。
     scan 自身 mutation 再触发时 upsert 同文案不改 DOM，不死循环。 */
  var scanQueued = false;
  if (window.MutationObserver) {
    new MutationObserver(function () {
      if (scanQueued) return;
      scanQueued = true;
      Promise.resolve().then(function () {
        scanQueued = false; scanGuarded(); fetchQuotes();
      });
    }).observe(document.body, { childList: true, subtree: true });
  }
  setInterval(function () { if (!document.hidden) { fetchQuotes(); scanGuarded(); } }, 30000);
  setTimeout(function () { fetchQuotes(); scan(); }, 800);
})();
</script>
"""

def _apply_sellpoint(html):
    """4.16 盘中卖点提醒注入（cs-sellpoint-v416），幂等。"""
    # fetchTradeQuotes 扩展字段 f[5]/f[33]/f[34]/f[51]
    old = ("tradeQuotes[code] = { price: +f[3], pre: +f[4], pct: +f[32],")
    if old in html:
        html = html.replace(old,
            "tradeQuotes[code] = { price: +f[3], pre: +f[4], open: +f[5], pct: +f[32],\n"
            "                high: +f[33], low: +f[34], avg: +f[51],", 1)
    # CSS 与 JS 分开判：2026-12-23 实测 CSS 标记在、SP_JS 整段被
    # 刷新链路冲掉，只看标记会误判已注入、补不回来。
    if "cs-sellpoint-v416" not in html:
        if "</style>" not in html:
            raise SystemExit("account_patch failed: 卖点注入锚点缺失")
        html = html.replace("</style>", SP_CSS + "    </style>", 1)
    if "__csSellPoint" not in html:
        if "</body>" not in html:
            raise SystemExit("account_patch failed: 卖点注入锚点缺失")
        html = html.replace("</body>", SP_JS + "</body>", 1)
    for needle in ("cs-sellpoint-v416", "__csSellPoint", "盘中卖点提醒",
                   "high: +f[33]", "avg: +f[51]"):
        if needle not in html:
            raise SystemExit("account_patch failed: 卖点注入后缺 %s" % needle)
    return html



def _apply_v416(html):
    """4.16 增量（2026-12-23 用户截图：战绩卖出记录代码掉第二行、
    状态行被截断、模型前五说明挤成三行）：根因 4.15 给
    .trade-hist-main .sub 加了 nowrap，长状态行在窄列里溢出。修复：
    标题行徽标+股名+代码同行不换行（过长省略）、右侧盈亏不变；
    时间状态行从 main 列移出独占整行（grid-column 1/-1）可换行；
    明细一行一项标签左数值右不变；.trade-vs-row 窄屏说明独占一行、
    两指标下一行左右分布，桌面三列不变。幂等，不动卖出修复。"""
    if "trade-hist-row" not in html:
        return html
    if "cs-hist-v416" in html:
        for needle in ("cs-hist-v416", "trade-hist-status",
                       "cs-sellfix-v415"):
            if needle not in html:
                raise SystemExit("account_patch failed: 已有 4.16 标记但缺 %s" % needle)
        if ".trade-hist-main .sub { white-space: nowrap; }" in html:
            raise SystemExit("account_patch failed: 4.16 后仍残留 sub nowrap")
        return _apply_sellpoint(html)
    old_markup = (
        "'<span class=\"trade-hist-main\"><span class=\"nm\">' + esc(t.name) +\n"
        "                '</span> <span class=\"dim\">' + t.code + \"</span>\" +\n"
        "                '<span class=\"sub\">' + when + \" · \" + status + \"</span></span>\" +\n"
        "                pnlHtml +")
    new_markup = (
        "'<span class=\"trade-hist-main\"><span class=\"nm\">' + esc(t.name) +\n"
        "                '</span> <span class=\"dim\">' + t.code + \"</span></span>\" +\n"
        "                pnlHtml +\n"
        "                '<span class=\"trade-hist-status\">' + when + \" · \" + status + \"</span>\" +")
    html = _once(html, old_markup, new_markup, "4.16 战绩状态行独占整行")
    old_css = "      .trade-hist-main .sub { white-space: nowrap; }"
    new_css = """      /* cs-hist-v416：标题股名+代码同行不换行，状态行独占整行可换行 */
      .trade-hist-main { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
      .trade-hist-status {
        grid-column: 1 / -1; display: block; font-size: 12.5px;
        color: var(--ink-3); white-space: normal; overflow-wrap: anywhere;
        line-height: 1.5;
      }
      @media (max-width: 620px) {
        .trade-vs-row { grid-template-columns: minmax(0, 1fr) auto; }
        .trade-vs-row .who { grid-column: 1 / -1; }
        .trade-vs-row .rt { text-align: left; }
        .trade-vs-row .rt:last-child { text-align: right; }
      }"""
    if old_css not in html:
        raise SystemExit("account_patch failed: 4.16 CSS 锚点缺失")
    html = html.replace(old_css, new_css, 1)
    for needle in ("cs-hist-v416", "trade-hist-status", "cs-sellfix-v415"):
        if needle not in html:
            raise SystemExit("account_patch failed: 4.16 升级后缺 %s" % needle)
    if ".trade-hist-main .sub { white-space: nowrap; }" in html:
        raise SystemExit("account_patch failed: 4.16 后仍残留 sub nowrap")
    return _apply_sellpoint(html)


def _apply_v417(html):
    """4.17 增量（2026-12-23 用户截图：自选页盘中卖点提醒成大椭圆色块、
    文字溢出四角白字看不见）：根因 .sp-tag 胶囊 border-radius:999px
    塞进自选卡 .wl-meta 窄列，长文案多行成椭圆。修复：.sp-tag 改
    圆角矩形（8px、padding 6px 9px、line-height 1.55，候选小标同）；
    自选提醒移到 .wl-row 层级 grid-column:1/-1 独占整行，scan 先清
    .wl-meta 内旧残留再 upsert(row) 防重复；提醒不在 wl-main 按钮内，
    点击不误触发打开/删除。顺带清 w-sub「只</b> 只</b>…」重复坏标记
    （refresh_embedded_snapshot 正则只吃到第一个 </b> 逐轮累积，已修源）。
    幂等，不动卖点阈值/文案。"""
    # w-sub 重复坏标记清理（无论新旧版式都执行，幂等）
    html = re.sub(r'(候选股 <b class="num">\d+</b> 只)(?:</b>(?: 只|&nbsp;只))+',
                  r'\1', html)
    if "cs-sptag-v417" not in html:
        old_css = ("      .sp-tag { display:inline-block; margin:3px 0 0 6px; padding:1px 7px; border-radius:999px;\n"
                   "        font-size:12px; line-height:1.5; white-space:normal; overflow-wrap:anywhere; font-weight:700; }\n"
                   "      .sp-tag.sp-red { color:#fff; background:#c93a34; }\n"
                   "      .sp-tag.sp-yellow { color:#3a2a00; background:#f0b24c; }\n"
                   "      .wl-meta .sp-tag, .c-stock .sp-tag { display:block; margin-left:0; }")
        new_css = ("      /* cs-sptag-v417 自选提醒整行圆角矩形（禁胶囊椭圆） */\n"
                   "      .sp-tag { display:inline-block; margin:3px 0 0 6px; padding:6px 9px; border-radius:8px;\n"
                   "        font-size:12.5px; line-height:1.55; white-space:normal; overflow-wrap:anywhere; font-weight:700;\n"
                   "        box-sizing:border-box; max-width:100%; }\n"
                   "      .sp-tag.sp-red { color:#fff; background:#c93a34; }\n"
                   "      .sp-tag.sp-yellow { color:#3a2a00; background:#f0b24c; }\n"
                   "      .wl-row > .sp-tag { display:block; grid-column:1 / -1; margin:0; }\n"
                   "      .c-stock .sp-tag { display:block; margin:4px 0 0; }")
        if old_css not in html:
            raise SystemExit("account_patch failed: 4.17 sp-tag CSS 锚点缺失")
        html = html.replace(old_css, new_css, 1)
    # scan 替换与 CSS 分开判：CSS 标记在但 SP_JS 被冲掉重注入时，
    # scan 还是旧版 upsert(meta)，必须照样换（2026-12-23 实测）。
    if 'upsert(row, null, "sp-tag"' not in html:
        old_scan = ('    document.querySelectorAll(".wl-row").forEach(function (row) {\n'
                    '      var b = row.querySelector("[data-wd-open]"), code = b && b.getAttribute("data-wd-open");\n'
                    '      var meta = row.querySelector(".wl-meta");\n'
                    '      if (!code || !meta) return;\n'
                    '      upsert(meta, null, "sp-tag", sellPoint(SPQ[code], {}), "tag", null);\n'
                    '    });')
        new_scan = ('    document.querySelectorAll(".wl-row").forEach(function (row) {\n'
                    '      var b = row.querySelector("[data-wd-open]"), code = b && b.getAttribute("data-wd-open");\n'
                    '      if (!code) return;\n'
                    '      /* cs-sptag-v417：清旧版塞在 .wl-meta 窄列里的残留，提醒独占整行 */\n'
                    '      row.querySelectorAll(".wl-meta .sp-tag, .wl-meta .sp-line").forEach(function (x) { x.remove(); });\n'
                    '      upsert(row, null, "sp-tag", sellPoint(SPQ[code], {}), "tag", null);\n'
                    '    });')
        if old_scan not in html:
            raise SystemExit("account_patch failed: 4.17 自选 scan 锚点缺失")
        html = html.replace(old_scan, new_scan, 1)
    for needle in ("cs-sptag-v417", ".wl-row > .sp-tag", "grid-column:1 / -1",
                   'upsert(row, null, "sp-tag"', ".wl-meta .sp-tag, .wl-meta .sp-line",
                   "border-radius:8px"):
        if needle not in html:
            raise SystemExit("account_patch failed: 4.17 升级后缺 %s" % needle)
    m = re.search(r"\.sp-tag \{[^}]*\}", html)
    if not m or "999px" in m.group(0):
        raise SystemExit("account_patch failed: 4.17 后 .sp-tag 仍是胶囊椭圆")
    if "只</b> 只</b>" in html:
        raise SystemExit("account_patch failed: 4.17 后 w-sub 重复坏标记仍在")
    return html


def _apply_v418(html):
    """4.18 增量（2026-12-23 用户：自选刷新率 10 秒、每刷新整页闪一下，
    其他地方没有、以前也没有）：根因 renderWatch 整表 innerHTML 重建
    markup 无 sp-tag，卖点脚本 MutationObserver 防抖 300ms 后 scan 才
    补回，卡片先变矮再变高。修复治本：卖点脚本维护 code->提醒缓存
    （__csSpTagHtml/__csSpTradeHtml），renderWatch/renderTrade 重建时
    同步拼回已有提醒（模拟持仓 renderTrade 每 30 秒同样整表重建、
    同隐患一并修）；scan 改微任务尽快执行不再 300ms 防抖，fetchQuotes
    仍 20 秒节流，scan 重入保护+同文案不改 DOM 防死循环。提醒消失
    清缓存。持仓跟踪/优选/候选为静态卡不整表重建、详情 overlay 打开
    时重建靠微任务 scan 绘制前补齐，已查无同类周期闪烁。幂等。"""
    # renderWatch / renderTrade 重建同步拼回缓存提醒（新旧注入都执行）
    if "__csSpTagHtml(e.c)" not in html:
        old = ("              '<button type=\"button\" class=\"wl-del\" data-wl-del=\"' + e.c + '\" aria-label=\"把' + esc(e.n) + '移出自选\">×</button>' +\n"
               "              \"</div>\";")
        new = ("              '<button type=\"button\" class=\"wl-del\" data-wl-del=\"' + e.c + '\" aria-label=\"把' + esc(e.n) + '移出自选\">×</button>' +\n"
               "              (window.__csSpTagHtml ? window.__csSpTagHtml(e.c) : \"\") +\n"
               "              \"</div>\";")
        if old not in html:
            raise SystemExit("account_patch failed: 4.18 renderWatch 锚点缺失")
        html = html.replace(old, new, 1)
    if "__csSpTradeHtml(code)" not in html:
        old = ("                alert +\n"
               "                '<div class=\"trade-pos-grid num\">' +")
        new = ("                alert + (window.__csSpTradeHtml ? window.__csSpTradeHtml(code) : \"\") +\n"
               "                '<div class=\"trade-pos-grid num\">' +")
        if old not in html:
            raise SystemExit("account_patch failed: 4.18 renderTrade 锚点缺失")
        html = html.replace(old, new, 1)
    if "cs-spflash-v418" not in html:
        pairs = [
            ("  window.__csSellPoint = sellPoint;\n",
             "  window.__csSellPoint = sellPoint;\n"
             "  /* cs-spflash-v418：提醒缓存。renderWatch/renderTrade 整表 innerHTML\n"
             "     重建时同步拼回已有提醒，高度不先塌后涨（4.16/4.17 自选每刷新闪一下：\n"
             "     重建 markup 无 sp-tag，300ms 防抖后 scan 才补回）。 */\n"
             "  var SPCACHE = {};\n"
             "  function spEsc(t) { return String(t).replace(/&/g, \"&amp;\").replace(/</g, \"&lt;\").replace(/>/g, \"&gt;\"); }\n"
             "  window.__csSpTagHtml = function (code) {\n"
             "    var c = SPCACHE[\"wl:\" + code];\n"
             "    return c ? '<span class=\"' + c.cls + '\">' + spEsc(c.text) + \"</span>\" : \"\";\n"
             "  };\n"
             "  window.__csSpTradeHtml = function (code) {\n"
             "    var c = SPCACHE[\"trade:\" + code];\n"
             "    return c ? '<div class=\"' + c.cls + '\">' + spEsc(c.text) + \"</div>\" : \"\";\n"
             "  };\n"),
            ("  function upsert(parent, anchor, cls, r, mode, info) {",
             "  function upsert(parent, anchor, cls, r, mode, info, cacheKey) {"),
            ("    var show = r && (mode === \"full\" || r.level > 0);\n"
             "    if (!show) { if (el) el.remove(); return; }\n"
             "    var wantCls = cls + (r.level >= 2 ? \" sp-red\" : r.level === 1 ? \" sp-yellow\" : \" sp-none\");\n"
             "    var text = titleFor(r, mode, info) + (r.reasons.length ? \"：\" + r.reasons.join(\"；\") : \"\");",
             "    var show = r && (mode === \"full\" || r.level > 0);\n"
             "    if (!show) { if (cacheKey) delete SPCACHE[cacheKey]; if (el) el.remove(); return; }\n"
             "    var wantCls = cls + (r.level >= 2 ? \" sp-red\" : r.level === 1 ? \" sp-yellow\" : \" sp-none\");\n"
             "    var text = titleFor(r, mode, info) + (r.reasons.length ? \"：\" + r.reasons.join(\"；\") : \"\");\n"
             "    if (cacheKey) SPCACHE[cacheKey] = { cls: wantCls, text: text };"),
            ("        \"sp-line\", sellPoint(SPQ[code], info || {}), \"full\", info);",
             "        \"sp-line\", sellPoint(SPQ[code], info || {}), \"full\", info, \"trade:\" + code);"),
            ('      upsert(row, null, "sp-tag", sellPoint(SPQ[code], {}), "tag", null);',
             '      upsert(row, null, "sp-tag", sellPoint(SPQ[code], {}), "tag", null, "wl:" + code);'),
            ("  window.__csSellPointScan = scan;\n"
             "  var timer = null;\n"
             "  if (window.MutationObserver) {\n"
             "    new MutationObserver(function () {\n"
             "      clearTimeout(timer); timer = setTimeout(function () { scan(); fetchQuotes(); }, 300);\n"
             "    }).observe(document.body, { childList: true, subtree: true });\n"
             "  }",
             "  var scanning = false;\n"
             "  function scanGuarded() {\n"
             "    if (scanning) return;\n"
             "    scanning = true;\n"
             "    try { scan(); } finally { scanning = false; }\n"
             "  }\n"
             "  window.__csSellPointScan = scanGuarded;\n"
             "  /* cs-spflash-v418：scan 走微任务尽快补齐（绘制前），不再 300ms 防抖\n"
             "     拖延造成先塌后涨；fetchQuotes 自带 20 秒节流不高频拉行情。\n"
             "     scan 自身 mutation 再触发时 upsert 同文案不改 DOM，不死循环。 */\n"
             "  var scanQueued = false;\n"
             "  if (window.MutationObserver) {\n"
             "    new MutationObserver(function () {\n"
             "      if (scanQueued) return;\n"
             "      scanQueued = true;\n"
             "      Promise.resolve().then(function () {\n"
             "        scanQueued = false; scanGuarded(); fetchQuotes();\n"
             "      });\n"
             "    }).observe(document.body, { childList: true, subtree: true });\n"
             "  }"),
            ("  setInterval(function () { if (!document.hidden) { fetchQuotes(); scan(); } }, 30000);",
             "  setInterval(function () { if (!document.hidden) { fetchQuotes(); scanGuarded(); } }, 30000);"),
        ]
        for old, new in pairs:
            if old not in html:
                raise SystemExit("account_patch failed: 4.18 锚点缺失 %s" % old[:60])
            html = html.replace(old, new, 1)
    for needle in ("cs-spflash-v418", "__csSpTagHtml", "__csSpTradeHtml",
                   "__csSpTagHtml(e.c)", "__csSpTradeHtml(code)",
                   "SPCACHE", "scanGuarded"):
        if needle not in html:
            raise SystemExit("account_patch failed: 4.18 升级后缺 %s" % needle)
    if "setTimeout(function () { scan(); fetchQuotes(); }, 300)" in html:
        raise SystemExit("account_patch failed: 4.18 后 300ms 防抖仍在")
    return html


def _apply_label_fix(html):
    """口径标签修复（2026-12-28 巡检）：sim flow 是收盘强弱估算
    (netflow_ratio)，不是主力净流入，stockMeta/弱项文案不得标主力；
    持仓卡 prob_raw 是未校准原始概率，与候选校准概率/55%达标线
    不是同一口径，标签须明示。幂等，缺锚点大声失败。"""
    pairs = [
        ('红 · 主力 " + (stock.flow == null',
         '红 · 收盘强弱估算 " + (stock.flow == null'),
        ('weak.push("主力资金净流出（占比 " + fmtPct(stock.flow, 1) + "）")',
         'weak.push("收盘强弱估算为负（" + fmtPct(stock.flow, 1) + "，非主力净流入）")'),
    ]
    for old, new in pairs:
        if new in html:
            continue
        if old not in html:
            raise SystemExit("account_patch failed: 口径标签锚点缺失 %s" % old[:50])
        html = html.replace(old, new, 1)
    return html


def apply_account_patch(html, version="4.18"):
    if MARKER in html:
        # 已打过 4.0 补丁：断言关键件都在，再叠 4.1 增量
        for needle in ('id="acct-box"', 'cs-acct-style', "cs-locked",
                       "/api/register", "/api/regen_sync"):
            if needle not in html:
                raise SystemExit("account_patch failed: 已有标记但缺 %s" % needle)
        return _apply_label_fix(_apply_v418(_apply_v417(_apply_v416(_apply_v415(_apply_v414(_apply_v413(_apply_v411(_apply_v48(_apply_gate_fix(_apply_v43(_apply_v42(_apply_v41(html, version)))))))))))))
    # 1. 版本号
    html, n = re.subn(r'var APP_VERSION = "[^"]+";',
                      'var APP_VERSION = "%s";' % version, html, count=1)
    if n != 1:
        raise SystemExit("account_patch failed: APP_VERSION 出现 %d 次" % n)
    # 2. CSS
    html = html.replace("</style>", CSS + "    </style>", 1)
    # 3. 设置页账号卡
    html = _once(html, OLD_CARD, NEW_CARD, "账号占位卡")
    # 4. 自选说明文案
    html = html.replace(
        "自选存在这台设备上；账号系统（第二步）上线后可同步到云端，换手机不丢。",
        "未登录时自选存在这台设备上；登录后同步到云端，换手机不丢。")
    # 5. 自选/设置变更触发云同步
    html = _once(html, 'function saveWatch() { storeSet("cs_watch_v1", watchList); }',
                 'function saveWatch() { storeSet("cs_watch_v1", watchList); '
                 'if (window.__csScheduleSync) window.__csScheduleSync(); }',
                 "saveWatch")
    html = _once(html, 'function saveSettings() { storeSet("cs_settings_v1", SET); }',
                 'function saveSettings() { storeSet("cs_settings_v1", SET); '
                 'if (window.__csScheduleSync) window.__csScheduleSync(); }',
                 "saveSettings")
    # 6. 去掉占位 toast 接线
    if OLD_TOAST in html:
        html = _once(html, OLD_TOAST, "", "账号占位 toast")
    # 7. 账号模块 JS + 初始化调用
    html = _once(html, "        /* ---------- 初始化 ---------- */",
                 JS + "        /* ---------- 初始化 ---------- */", "初始化锚点")
    html = _once(html, "        injectFavButtons();\n        initSettings();",
                 "        injectFavButtons();\n        initSettings();\n"
                 "        renderAcct();\n        applyGate();\n"
                 "        if (ACCT) { acctApi(\"/api/sync_get\", {}).then(function (j) {\n"
                 "          mergeCloud(j.watch, j.settings); pushSync();\n"
                 "        }).catch(function (e) {\n"
                 "          if (/登录已过期/.test(e.message)) acctLogout(true);\n"
                 "          else { syncStatus = \"同步失败，稍后自动重试\"; renderAcctStatus(); }\n"
                 "        }); }",
                 "初始化调用")
    for needle in ('id="acct-box"', 'cs-acct-style', "cs-locked",
                   "/api/register", "/api/regen_sync", MARKER):
        if needle not in html:
            raise SystemExit("account_patch failed: 注入后缺 %s" % needle)
    return _apply_label_fix(_apply_v418(_apply_v417(_apply_v416(_apply_v415(_apply_v414(_apply_v413(_apply_v411(_apply_v48(_apply_gate_fix(_apply_v43(_apply_v42(_apply_v41(html, version)))))))))))))


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else "index.html"
    version = sys.argv[2] if len(sys.argv) > 2 else "4.18"
    with open(path, encoding="utf-8") as f:
        html = f.read()
    out = apply_account_patch(html, version)
    with open(path, "w", encoding="utf-8") as f:
        f.write(out)
    print("account_patch ok: %s %d -> %d bytes" % (path, len(html.encode()), len(out.encode())))
