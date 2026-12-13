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

CSS41 = r"""
      /* cs-acct-v41 头像自选/上传 + 网页版下载入口 4.1 */
      .set-avatar { overflow: hidden; padding: 0; }
      .set-avatar img { width: 100%; height: 100%; object-fit: cover; display: block; }
      .set-avatar .acct-avatar-char { font-size: 24px; font-weight: 800; color: #fff; line-height: 1; }
      button.set-avatar { cursor: pointer; font: inherit; }
      .acct-avatar-grid { display: flex; flex-wrap: wrap; gap: 10px; margin: 10px 0; }
      .acct-avatar-opt { width: 52px; height: 52px; border-radius: 50%; border: 2px solid transparent;
        cursor: pointer; display: flex; align-items: center; justify-content: center; padding: 0; }
      .acct-avatar-opt[aria-pressed="true"] { border-color: var(--accent, #58a6ff); }
      .acct-avatar-opt .acct-avatar-char { font-size: 24px; font-weight: 800; color: #fff; line-height: 1; }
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
        var AVATAR_PRESETS = [
          ["福", "linear-gradient(135deg,#d73a31,#f0883e)"],
          ["禄", "linear-gradient(135deg,#1a7f37,#3fb950)"],
          ["寿", "linear-gradient(135deg,#8250df,#bc8cff)"],
          ["喜", "linear-gradient(135deg,#bf3989,#ff7bce)"],
          ["财", "linear-gradient(135deg,#9e6a03,#e3b341)"],
          ["吉", "linear-gradient(135deg,#0969da,#58a6ff)"],
          ["祥", "linear-gradient(135deg,#0a7ea4,#39c5cf)"],
          ["安", "linear-gradient(135deg,#57606a,#8b949e)"]
        ];
        function avatarInner() {
          var a = (typeof SET !== "undefined" && SET.avatar) || "";
          if (a.indexOf("data:image/") === 0) return '<img src="' + a + '" alt="头像">';
          var m = /^preset:(\d)$/.exec(a);
          if (m && AVATAR_PRESETS[+m[1]]) {
            return '<span class="acct-avatar-char" style="display:flex;width:100%;height:100%;' +
              'align-items:center;justify-content:center;background:' + AVATAR_PRESETS[+m[1]][1] +
              ';">' + AVATAR_PRESETS[+m[1]][0] + "</span>";
          }
          return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><circle cx="12" cy="8" r="4"/><path d="M4 21c1.2-3.6 4.2-5.4 8-5.4s6.8 1.8 8 5.4"/></svg>';
        }
        function avatarPickerHtml() {
          var cur = SET.avatar || "";
          var html = '<div class="acct-form"><label>选一个头像</label><div class="acct-avatar-grid">';
          AVATAR_PRESETS.forEach(function (p, i) {
            html += '<button type="button" class="acct-avatar-opt" data-avatar-preset="' + i +
              '" aria-pressed="' + (cur === "preset:" + i) + '" style="background:' + p[1] +
              ';"><span class="acct-avatar-char">' + p[0] + "</span></button>";
          });
          html += '</div><div class="acct-actions">' +
            '<label class="set-btn" style="cursor:pointer;">上传自己的图片' +
            '<input type="file" id="acct-avatar-file" accept="image/*" hidden></label>' +
            '<button type="button" class="acct-link" id="acct-avatar-default">恢复默认</button>' +
            '<button type="button" class="acct-link" data-acct-mode="login">取消</button></div>' +
            '<p class="acct-note">点头像也能换。上传的图片会自动裁成方形小图，跟账号一起同步，换手机、电脑版登录都是同一个头像。</p></div>';
          return html;
        }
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
          var ver = (typeof APP_VERSION !== "undefined" && APP_VERSION) ? String(APP_VERSION) : "4.1";
          function links(v) {
            return {
              apk: "http://59.80.20.126:8080/releases/caishen-zhilu-v" + v + ".apk",
              apkAlt: "https://caishen.yanggang.eu.org/releases/caishen-zhilu-v" + v + ".apk",
              exe: "http://59.80.20.126:8080/releases/caishen-zhilu-v" + v + ".exe",
              exeAlt: "https://caishen.yanggang.eu.org/releases/caishen-zhilu-v" + v + ".exe"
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
            '<p class="cs-dl-note">上面是国内线路，下载慢或打不开就用备用线路：' +
            '<a id="cs-dl-apk-alt" href="' + u.apkAlt + '">手机APP备用</a> · ' +
            '<a id="cs-dl-exe-alt" href="' + u.exeAlt + '">电脑版备用</a>。' +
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
    html = _once(html, "</style>", CSS41 + "    </style>", "</style>(4.1)")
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


def apply_account_patch(html, version="4.1"):
    if MARKER in html:
        # 已打过 4.0 补丁：断言关键件都在，再叠 4.1 增量
        for needle in ('id="acct-box"', 'cs-acct-style', "cs-locked",
                       "/api/register", "/api/regen_sync"):
            if needle not in html:
                raise SystemExit("account_patch failed: 已有标记但缺 %s" % needle)
        return _apply_v41(html, version)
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
    for needle in ('id="acct-box"', 'cs-acct-style', "cs-locked",
                   "/api/register", "/api/regen_sync", MARKER):
        if needle not in html:
            raise SystemExit("account_patch failed: 注入后缺 %s" % needle)
    return _apply_v41(html, version)


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else "index.html"
    version = sys.argv[2] if len(sys.argv) > 2 else "4.1"
    with open(path, encoding="utf-8") as f:
        html = f.read()
    out = apply_account_patch(html, version)
    with open(path, "w", encoding="utf-8") as f:
        f.write(out)
    print("account_patch ok: %s %d -> %d bytes" % (path, len(html.encode()), len(out.encode())))
