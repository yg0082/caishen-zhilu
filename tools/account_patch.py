#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""账号系统 4.0 前端补丁（2026-12-13 用户定案：用户名+密码 + 同步码）。

把账号登录/注册/同步码找回、自选云同步、未登录遮罩注入页面。
index.html 直接跑本文件打补丁；adapt_index.py 在空间导出改造后调用
apply_account_patch()，防止每日刷新把账号功能冲掉。幂等：已有标记则跳过
注入、只做断言。
"""
import re
import sys

MARKER = "cs-acct-v40"

CSS = r"""
    <style id="cs-acct-style">
      /* 账号系统 4.0 */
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
      html.cs-locked .cs-gate { position: relative; overflow: hidden; cursor: pointer; }
      html.cs-locked .cs-gate > * { filter: blur(9px); pointer-events: none; user-select: none; }
      html.cs-locked .cs-gate::after { content: "登录后查看"; position: absolute; inset: 0;
        display: flex; align-items: center; justify-content: center; font-size: 16px;
        font-weight: 800; color: var(--ink); background: rgba(13,17,23,.25); z-index: 3; }
      html.cs-locked .cs-gate-cell, html.cs-locked .wl-meta, html.cs-locked .r-meta,
      html.cs-locked [data-max-prob] { filter: blur(6px); user-select: none; }
      html.cs-locked #wl-add-top5 { display: none; }
    </style>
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
        }
        function markGates() {
          function gate(el) { if (el && !el.classList.contains("cs-gate")) el.classList.add("cs-gate"); }
          document.querySelectorAll("#picks .pick, .board-change-line, #board2 .alert, .b1-news, .b1-temp")
            .forEach(gate);
          document.querySelectorAll("#board4 > *, #board3 > *").forEach(function (el) {
            if (el.tagName !== "H2") gate(el);
          });
          ["rec-groups", "rec-days", "rec-stocks", "rec-hold"].forEach(function (id) {
            var el = $(id); if (el) gate(el.closest(".card") || el);
          });
          gate($("wd-unique"));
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


def apply_account_patch(html, version="4.0"):
    if MARKER in html:
        # 已打过补丁：只断言关键件都在，不重复注入
        for needle in ('id="acct-box"', 'id="cs-acct-style"', "cs-locked",
                       "/api/register", "/api/regen_sync"):
            if needle not in html:
                raise SystemExit("account_patch failed: 已有标记但缺 %s" % needle)
        return html
    # 1. 版本号
    html, n = re.subn(r'var APP_VERSION = "[^"]+";',
                      'var APP_VERSION = "%s";' % version, html, count=1)
    if n != 1:
        raise SystemExit("account_patch failed: APP_VERSION 出现 %d 次" % n)
    # 2. CSS
    html = _once(html, "</style>", CSS + "    </style>", "</style>")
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
    for needle in ('id="acct-box"', 'id="cs-acct-style"', "cs-locked",
                   "/api/register", "/api/regen_sync", MARKER):
        if needle not in html:
            raise SystemExit("account_patch failed: 注入后缺 %s" % needle)
    return html


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else "index.html"
    version = sys.argv[2] if len(sys.argv) > 2 else "4.0"
    with open(path, encoding="utf-8") as f:
        html = f.read()
    out = apply_account_patch(html, version)
    with open(path, "w", encoding="utf-8") as f:
        f.write(out)
    print("account_patch ok: %s %d -> %d bytes" % (path, len(html.encode()), len(out.encode())))
