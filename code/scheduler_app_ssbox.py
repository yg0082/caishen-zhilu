#!/usr/bin/env python3
"""ssbox 训练调度器 (scheduler_app_ssbox.py) —— 常驻进程, 永远不退出。

由 /home/container/app.py 启动。职责: 每天重训一次 (用户 2026-12-04 21:50
定, 由 10 天一次改为每天一次: 原计划就是每天重训, 有了专用服务器，
每天一训模型更新、准确率更好), 训完把模型三件套送到 GitHub,
其余时间只睡不训。

每天一次的节奏 (用户 2026-12-04 21:54 定: 每天凌晨 3 点训, 与本地
定时任务 alpha158-deploy-0300 同一时刻, 只是训练这一步改到 ssbox 上跑):
  - 每天 03:00 (服务器本地时间) 后训一次, 一天最多一训。
  - 03:00 选在凌晨空闲时段; 增量数据是前一天晚上 (22:00 北京时间)
    由本地传上 Drive 的, 03:00 时数据已就绪。
  - 时区: 服务器约 UTC+1 (德国 CET), 比北京时间晚 7 小时
    (首轮 trained_at 13:00:48 对应当晚约 19:52 北京时间推算)。
    所以 ssbox 03:00 = 北京时间 10:00, 前一天晚上 22:00 北京的上传
    已是 12 小时前, 数据肯定就绪; 当晚 17:51 的本地管线换入新模型。
    若容器时区变了, 改 ssbox_config.json 的 retrain_target_hour。
  - "1 天"的算法: 上次训完的日期不是今天, 且当前已过 03:00, 且距上次
    训完至少 12 小时 (防深夜训完后凌晨又训的极端情况)。
    注意: 不能写成"距上次训完满 24 小时"——训练要 35 分钟, 加每小时
    检查的粒度, 满 24 小时规则会让每天开训时间逐日推迟约 1 小时,
    两周后就撞上晚上的管线; 日历日规则才能把训练钉在 03:00。
  - 当天已训过就不再训; 某天服务器停了一整天没训上, 次日 03:00 后补训
    (只补一次, 不追训)。

重启安全 (用户 2026-12-04 21:37 定, 最高优先级):
  服务器随时可能无预警重启 (12-04 晚已亲眼见到一次, 用户没按重启它自己
  又跑起来了)。重启绝不能触发重训, 除非到了每天的训练窗口。
  - 唯一依据是 /home/container/train_state.json 里的上次成功训完时间。
  - 状态文件只在训练成功完成后才更新; 训一半崩了不算完成, 下次启动可重试。
  - 训完也不退出, 继续睡 —— 面板看到进程还在, 不会反复拉起。
  - 即使进程被杀/容器被回收, 状态文件在卷上, 下次启动读它, 当天已训
    过就不训, 没训过也等到 03:00 窗口才训。
  - 单实例锁 (flock): 绝不两个调度器同时训。
  - 状态文件只由本调度器写 (bootstrap 写 train_result.json、交付脚本写
    delivery_result.json, 调度器读它们再合并进状态, 避免多写者竞态)。

流程 (每小时一轮):
  1. 读状态 + 配置; 状态缺失时从 data/live_model/meta_alpha158.json 引导
     (上次训完时间 = 那个 meta 的 trained_at, 交付状态 = pending)。
  2. 若三件套存在且交付未完成 (status != github) → 跑交付 (可独立重试, 不训)。
  3. 若到了每天的窗口 (上次训完不是今天, 且当前已过 03:00): 检查 Drive
     增量 manifest 有无晚于上次 cutoff 的新已标注日; 有则训, 无则等
     (确定性种子 42, 没新数据训了也是同样模型)。
     冷启动 (无 memmap、无 meta) 则立即训 (全量路径, Drive 31 分片是灾备)。
  4. 训: 先备份三件套到 data/live_model_prev/, 再跑 bootstrap v2;
     成功则更新状态 (训完时间/截止日/模型 sha), 失败则从备份恢复三件套、
     记一次失败尝试 (6 小时内不再重试, 避免失败循环烧算力)。
  5. 睡 check_interval_seconds, 循环。任何异常只记日志, 进程永不死。
磁盘守护: 训前要求剩余空间 > 3GB, 否则跳过并记日志。
训练数据 (memmap、增量 parquet、三件套) 永不删除。
只用标准库 (系统 python 即可)。
"""
import fcntl
import hashlib
import http.cookiejar
import json
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
import urllib.request
import urllib.parse
from datetime import datetime, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
MODEL_DIR = os.path.join(DATA, "live_model")
PREV_DIR = os.path.join(DATA, "live_model_prev")
INC_DIR = os.path.join(DATA, "incremental")
LOG_PATH = os.path.join(BASE, "train.log")
STATE_PATH = os.path.join(BASE, "train_state.json")
CONFIG_PATH = os.path.join(BASE, "ssbox_config.json")
LOCK_PATH = os.path.join(BASE, "train_scheduler.lock")
BOOTSTRAP_PATH = os.path.join(BASE, "bootstrap_app_ssbox_v2.py")
DELIVER_PATH = os.path.join(BASE, "deliver_model_github.py")
TRAIN_RESULT = os.path.join(BASE, "train_result.json")
DELIVERY_RESULT = os.path.join(BASE, "delivery_result.json")
TRIO = ["model_alpha158.txt", "calibrator_alpha158.pkl", "meta_alpha158.json"]
MEMMAP_PATH = os.path.join(DATA, "X_v5_alpha158.f32")
MEMMAP_SIZE = 6299839500

T0 = time.time()
_LOG_FH = None


def _open_log():
    global _LOG_FH
    if _LOG_FH is None:
        _LOG_FH = open(LOG_PATH, "a", encoding="utf-8", buffering=1)
    return _LOG_FH


def log(*a):
    msg = f"[{time.time() - T0:8.1f}s] [sched] " + " ".join(str(x) for x in a)
    print(msg, flush=True)
    try:
        fh = _open_log()
        fh.write(msg + "\n")
    except Exception:
        pass


def atomic_write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def parse_ts(s):
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except Exception:
            continue
    return None


def load_state():
    if os.path.exists(STATE_PATH):
        try:
            st = json.load(open(STATE_PATH, encoding="utf-8"))
            log(f"state loaded: last_train={st.get('last_train_completed_at')} "
                f"cutoff={st.get('last_train_cutoff')} "
                f"delivery={st.get('delivery', {}).get('status')}")
            return st
        except Exception as e:
            log(f"state parse error ({e}), rebuilding from meta")
    # 引导: 从现有模型 meta 取上次训完时间 (第一轮 2026-12-04 的 trio 就是这么来的)。
    meta_path = os.path.join(MODEL_DIR, "meta_alpha158.json")
    st = {
        "version": 1,
        "last_train_completed_at": None,
        "last_train_cutoff": None,
        "last_train_incremental_dates": [],
        "last_train_model_sha256": "",
        "last_train_attempt_at": None,
        "last_train_attempt_ok": None,
        "delivery": {"status": "pending", "github_commit": "",
                     "delivered_at": None, "catbox_urls": {}},
        "retrain_mode": "daily",
        "retrain_target_hour": 3,
        "retrain_min_spacing_hours": 12,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    if os.path.exists(meta_path):
        try:
            meta = json.load(open(meta_path, encoding="utf-8"))
            if meta.get("n_features") == 375 and meta.get("trained_at"):
                st["last_train_completed_at"] = meta["trained_at"]
                st["last_train_cutoff"] = meta.get("cutoff")
                st["last_train_incremental_dates"] = meta.get("incremental_dates", [])
                st["last_train_attempt_at"] = meta["trained_at"]
                st["last_train_attempt_ok"] = True
                st["delivery"] = {"status": "pending", "github_commit": "",
                                  "delivered_at": None, "catbox_urls": {},
                                  "note": "trio from earlier run, never delivered"}
                log(f"state bootstrapped from meta_alpha158.json: "
                    f"last_train={meta['trained_at']} cutoff={meta.get('cutoff')}")
        except Exception as e:
            log(f"meta bootstrap failed: {e}")
    if not st["last_train_completed_at"]:
        log("no state and no valid meta: COLD START, will train on next cycle")
    atomic_write_json(STATE_PATH, st)
    return st


def load_config():
    cfg = {
        "bootstrap_drive_id": "",
        "deliver_drive_id": "",
        "incremental_manifest_drive_id": "",
        "github_repo": "yg0082/caishen-zhilu",
        "retrain_mode": "daily",
        "retrain_target_hour": 3,
        "retrain_min_spacing_hours": 12,
        "check_interval_seconds": 3600,
        "min_free_gb": 3.0,
        "retry_failed_after_hours": 6,
    }
    if os.path.exists(CONFIG_PATH):
        try:
            cfg.update(json.load(open(CONFIG_PATH, encoding="utf-8")))
        except Exception as e:
            log(f"config parse error: {e}, using defaults")
    else:
        log("no ssbox_config.json, using defaults (no Drive ids -> cannot fetch bootstrap/incremental)")
    return cfg


def _drive_confirmed_url(html, file_id):
    try:
        text = html.decode("utf-8", "replace")
    except Exception:
        return None
    m_form = re.search(r'<form[^>]*action="([^"]+)"[^>]*>', text, re.I)
    if not m_form:
        return None
    action = m_form.group(1)
    fields = dict(re.findall(
        r'<input[^>]*type="hidden"[^>]*name="([^"]+)"[^>]*value="([^"]*)"',
        text, re.I))
    if "confirm" not in fields:
        return None
    fields.setdefault("id", file_id)
    fields.setdefault("export", "download")
    if action.startswith("/"):
        action = "https://drive.usercontent.google.com" + action
    elif action.startswith("https://drive.google.com/uc"):
        action = "https://drive.usercontent.google.com/download"
    return action.split("?")[0] + "?" + urllib.parse.urlencode(fields)


def drive_download(file_id, dest_path, timeout=300):
    """从 Drive 下一个公开文件 (处理确认页)。返回 True/False。"""
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    base_url = f"https://drive.google.com/uc?export=download&id={file_id}"
    try:
        req = urllib.request.Request(base_url, headers={"User-Agent": "Mozilla/5.0"})
        resp = opener.open(req, timeout=120)
        data = resp.read()
        if data[:200].lstrip().lower().startswith((b"<!doctype html", b"<html")):
            url2 = _drive_confirmed_url(data[:200000], file_id)
            if not url2:
                log(f"  drive download {file_id}: HTML without confirm token")
                return False
            req2 = urllib.request.Request(url2, headers={"User-Agent": "Mozilla/5.0"})
            resp2 = opener.open(req2, timeout=timeout)
            data = resp2.read()
        if data[:200].lstrip().lower().startswith((b"<!doctype html", b"<html")):
            log(f"  drive download {file_id}: still HTML after confirm")
            return False
        with open(dest_path, "wb") as f:
            f.write(data)
        return True
    except Exception as e:
        log(f"  drive download {file_id} error: {e}")
        return False


def disk_free_gb():
    try:
        st = os.statvfs(BASE)
        return st.f_bavail * st.f_frsize / 1e9
    except Exception:
        return -1


def trio_valid():
    meta_path = os.path.join(MODEL_DIR, "meta_alpha158.json")
    for fname in TRIO:
        p = os.path.join(MODEL_DIR, fname)
        if not os.path.exists(p) or os.path.getsize(p) == 0:
            return False, f"{fname} missing/empty"
    try:
        meta = json.load(open(meta_path, encoding="utf-8"))
    except Exception as e:
        return False, f"meta parse error: {e}"
    if meta.get("n_features") != 375:
        return False, f"n_features != 375: {meta.get('n_features')}"
    return True, meta


def backup_trio():
    os.makedirs(PREV_DIR, exist_ok=True)
    for fname in TRIO:
        p = os.path.join(MODEL_DIR, fname)
        if os.path.exists(p) and os.path.getsize(p) > 0:
            shutil.copy2(p, os.path.join(PREV_DIR, fname))
    log("trio backed up to data/live_model_prev/")


def restore_trio():
    ok, _ = trio_valid()
    if ok:
        return
    restored = []
    for fname in TRIO:
        src = os.path.join(PREV_DIR, fname)
        dst = os.path.join(MODEL_DIR, fname)
        if os.path.exists(src) and os.path.getsize(src) > 0:
            shutil.copy2(src, dst)
            restored.append(fname)
    if restored:
        log(f"restored trio from backup: {restored}")
    else:
        log("no valid backup trio to restore")


def run_delivery(cfg):
    """跑交付脚本, 把 delivery_result.json 合并进状态。返回 True=已送 GitHub。"""
    did = (cfg.get("deliver_drive_id") or "").strip()
    if did:
        if drive_download(did, DELIVER_PATH):
            log("deliver script refreshed from Drive")
        elif not os.path.exists(DELIVER_PATH):
            log("deliver script download failed and no local copy; cannot deliver")
            return False
    elif not os.path.exists(DELIVER_PATH):
        log("no deliver_drive_id in config and no local deliver script; cannot deliver")
        return False
    if os.path.exists(DELIVERY_RESULT):
        try:
            os.remove(DELIVERY_RESULT)
        except Exception:
            pass
    r = subprocess.run([sys.executable, DELIVER_PATH])
    log(f"deliver script exit={r.returncode}")
    if not os.path.exists(DELIVERY_RESULT):
        log("deliver script wrote no result file")
        return False
    try:
        res = json.load(open(DELIVERY_RESULT, encoding="utf-8"))
    except Exception as e:
        log(f"delivery result parse error: {e}")
        return False
    st = load_state()
    st["delivery"] = {
        "status": res.get("status", "failed"),
        "github_commit": res.get("github_commit", ""),
        "delivered_at": res.get("attempted_at"),
        "catbox_urls": res.get("catbox_urls", {}),
        "error": res.get("error", ""),
    }
    st["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    atomic_write_json(STATE_PATH, st)
    try:
        os.remove(DELIVERY_RESULT)
    except Exception:
        pass
    if res.get("status") == "github":
        log(f"DELIVERY OK via GitHub (commit {res.get('github_commit', '')[:12]})")
        return True
    log(f"delivery status={res.get('status')}: {res.get('error', '')}")
    return False


def fetch_incremental_latest(cfg):
    """下增量 manifest, 返回最晚日期 (无 manifest/失败返回 None)。"""
    mid = (cfg.get("incremental_manifest_drive_id") or "").strip()
    if not mid:
        return None
    tmp = os.path.join(BASE, ".inc_manifest_sched.json")
    if not drive_download(mid, tmp):
        return None
    try:
        m = json.load(open(tmp, encoding="utf-8"))
    except Exception:
        return None
    finally:
        try:
            os.remove(tmp)
        except Exception:
            pass
    latest = ""
    for entry in m.get("files", []):
        for d in entry.get("dates", []):
            latest = max(latest, d)
    return latest or None


def do_train(cfg):
    """跑一次 bootstrap v2。返回 True=训完且三件套校验通过。"""
    bid = (cfg.get("bootstrap_drive_id") or "").strip()
    if not bid:
        log("no bootstrap_drive_id in config; cannot train")
        return False
    if drive_download(bid, BOOTSTRAP_PATH):
        log("bootstrap v2 refreshed from Drive")
    elif not os.path.exists(BOOTSTRAP_PATH):
        log("bootstrap download failed and no local copy; cannot train")
        return False
    else:
        log("bootstrap download failed, using local copy")
    backup_trio()
    if os.path.exists(TRAIN_RESULT):
        try:
            os.remove(TRAIN_RESULT)
        except Exception:
            pass
    r = subprocess.run([sys.executable, BOOTSTRAP_PATH])
    log(f"bootstrap exit={r.returncode}")
    st = load_state()
    st["last_train_attempt_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if r.returncode == 2:
        # 暖重训守卫: 无增量数据, 不算失败, 下次有数据再说。
        st["last_train_attempt_ok"] = None
        st["updated_at"] = st["last_train_attempt_at"]
        atomic_write_json(STATE_PATH, st)
        log("bootstrap exit 2: no incremental data, waiting (not a failure)")
        return False
    if r.returncode != 0 or not os.path.exists(TRAIN_RESULT):
        st["last_train_attempt_ok"] = False
        st["updated_at"] = st["last_train_attempt_at"]
        atomic_write_json(STATE_PATH, st)
        log("bootstrap failed; restoring trio from backup")
        restore_trio()
        return False
    try:
        res = json.load(open(TRAIN_RESULT, encoding="utf-8"))
    except Exception as e:
        st["last_train_attempt_ok"] = False
        st["updated_at"] = st["last_train_attempt_at"]
        atomic_write_json(STATE_PATH, st)
        log(f"train result parse error: {e}; restoring trio")
        restore_trio()
        return False
    if not res.get("success"):
        st["last_train_attempt_ok"] = False
        st["updated_at"] = st["last_train_attempt_at"]
        atomic_write_json(STATE_PATH, st)
        log(f"train reported failure: {res.get('error')}; restoring trio")
        restore_trio()
        return False
    ok, meta = trio_valid()
    if not ok:
        st["last_train_attempt_ok"] = False
        st["updated_at"] = st["last_train_attempt_at"]
        atomic_write_json(STATE_PATH, st)
        log(f"trio invalid after train: {meta}; restoring trio")
        restore_trio()
        return False
    st["last_train_completed_at"] = res.get("trained_at")
    st["last_train_cutoff"] = res.get("cutoff")
    st["last_train_incremental_dates"] = res.get("incremental_dates", [])
    st["last_train_model_sha256"] = res.get("model_sha256", "")
    st["last_train_attempt_ok"] = True
    st["delivery"] = {"status": "pending", "github_commit": "",
                      "delivered_at": None, "catbox_urls": {}}
    st["updated_at"] = st["last_train_attempt_at"]
    atomic_write_json(STATE_PATH, st)
    try:
        os.remove(TRAIN_RESULT)
    except Exception:
        pass
    log(f"TRAIN OK: trained_at={res.get('trained_at')} cutoff={res.get('cutoff')}")
    return True


def main():
    log("SCHEDULER START (restart-safe 10-day retrain)")
    log(f"BASE={BASE}")
    # 单实例锁: 拿不到锁说明已有调度器在跑, 直接退出 (不训不睡, 让活着的那个干)。
    lock_fh = open(LOCK_PATH, "w")
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("another scheduler holds the lock; exiting")
        return 0
    log("lock acquired")
    interval = 3600
    last_no_manifest_warn = 0.0
    while True:
        try:
            cfg = load_config()
            interval = int(cfg.get("check_interval_seconds", 3600))
            st = load_state()
            now = datetime.now()
            free_gb = disk_free_gb()
            log(f"tick: disk free {free_gb:.1f} GB; "
                f"last_train={st.get('last_train_completed_at')} "
                f"cutoff={st.get('last_train_cutoff')} "
                f"delivery={st.get('delivery', {}).get('status')}")

            # 1) 交付重试: 三件套在、还没送上 GitHub → 送 (不训)。
            ok, meta = trio_valid()
            if ok and st.get("delivery", {}).get("status") != "github":
                log("trio present but not delivered to GitHub; attempting delivery")
                run_delivery(cfg)

            # 2) 是否到训的时候 (每天一次: 上次训完不是今天, 且已过 03:00 窗口,
            #    且距上次训完至少 retrain_min_spacing_hours 小时)。
            #    "1 天"按日历日算 (不是距上次训完满 24 小时——满 24 小时规则
            #    会让开训时间逐日推迟约 1 小时, 两周后撞上晚上的管线)。
            last_train = parse_ts(st.get("last_train_completed_at"))
            target_hour = int(cfg.get("retrain_target_hour", 3))
            min_spacing = int(cfg.get("retrain_min_spacing_hours", 12))
            memmap_ok = (os.path.exists(MEMMAP_PATH)
                         and os.path.getsize(MEMMAP_PATH) == MEMMAP_SIZE)
            cold = (last_train is None and not ok)
            if cold:
                due = True
                log("COLD START (no state, no valid trio): training now (full download path)")
            elif last_train is None:
                due = False
                log("no last_train but trio exists; waiting for state bootstrap (should not happen)")
            elif last_train.date() == now.date():
                due = False
                log(f"already trained today ({last_train.date()}); next window "
                    f"tomorrow {target_hour:02d}:00 (server time)")
            elif now.hour < target_hour:
                due = False
                log(f"not due yet today: window opens {target_hour:02d}:00 "
                    f"(server time), now {now.strftime('%H:%M')}")
            elif (now - last_train) < timedelta(hours=min_spacing):
                due = False
                log(f"not due: last train {last_train} was "
                    f"{(now - last_train).total_seconds() / 3600:.1f}h ago "
                    f"(< {min_spacing}h spacing guard; late finish last night)")
            else:
                due = True
                log(f"DUE: last train {last_train.date()} "
                    f"{(now - last_train).total_seconds() / 3600:.1f}h ago, "
                    f"today {now.date()} window {target_hour:02d}:00 reached")
            if due and not cold:
                # 失败节流: 上次失败尝试 6 小时内不再试。
                last_attempt = parse_ts(st.get("last_train_attempt_at"))
                if (st.get("last_train_attempt_ok") is False and last_attempt
                        and (now - last_attempt) < timedelta(
                            hours=int(cfg.get("retry_failed_after_hours", 6)))):
                    log("last train attempt failed recently; waiting before retry")
                    due = False
                elif not memmap_ok:
                    log("memmap missing: cold-start path (full download) will run")
                else:
                    latest = fetch_incremental_latest(cfg)
                    if latest is None:
                        if time.time() - last_no_manifest_warn > 86400:
                            log("WARN: no incremental manifest available "
                                "(check ssbox_config.json incremental_manifest_drive_id); "
                                "waiting for data")
                            last_no_manifest_warn = time.time()
                        due = False
                    elif (st.get("last_train_cutoff") or "") >= latest:
                        log(f"no new labeled data (manifest latest {latest} <= "
                            f"cutoff {st.get('last_train_cutoff')}); waiting")
                        due = False
                    else:
                        log(f"new labeled data available (manifest latest {latest} > "
                            f"cutoff {st.get('last_train_cutoff')}); training")
            if due:
                if free_gb >= 0 and free_gb < float(cfg.get("min_free_gb", 3.0)):
                    log(f"SKIP train: disk free {free_gb:.1f} GB < "
                        f"{cfg.get('min_free_gb', 3.0)} GB; will retry next tick")
                else:
                    trained = do_train(cfg)
                    if trained:
                        # 训完立刻送 (送失败也没关系, 下一轮会重试交付)。
                        run_delivery(cfg)
        except Exception:
            log("tick exception (scheduler survives):\n" + traceback.format_exc())
        log(f"sleeping {interval}s (process stays alive; restart is safe, state is on disk)")
        time.sleep(interval)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
