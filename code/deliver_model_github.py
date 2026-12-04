#!/usr/bin/env python3
"""ssbox 模型交付脚本 (deliver_model_github.py).

训练成功后, 把 data/live_model/ 三件套推送到 GitHub 公开仓库,
供本地管线自动下载换新 (check_new_model.py)。
主通道: GitHub Contents API (curl + PAT)。
  - PAT 放在 /home/container/.github_token (0600, 用户在面板 Files 里建,
    细粒度 token, 只给 yg0082/caishen-zhilu 这一个仓库的 contents:write)。
  - token 绝不进代码、不进日志、不进聊天。
兜底通道: catbox.moe 匿名上传 (无须凭证, 单文件 200MB 上限),
  只把返回的 URL 写进日志和 delivery_result.json, 供人工取回。
本脚本只写 delivery_result.json, 不碰 train_state.json
(状态文件只由调度器写, 避免两个写者竞态)。
返回值: 0 = GitHub 成功; 2 = 只有 catbox 成功; 1 = 全部失败 / 无 token。
失败不致命: 模型三件套安然在服务器上, 调度器每小时重试交付。
"""
import hashlib
import json
import os
import subprocess
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
MODEL_DIR = os.path.join(DATA, "live_model")
RESULT_PATH = os.path.join(BASE, "delivery_result.json")
TOKEN_PATH = os.path.join(BASE, ".github_token")
T0 = time.time()

OWNER = "yg0082"
REPO = "caishen-zhilu"
BRANCH = "main"
API = "https://api.github.com"

TRIO = {
    "model_alpha158.txt": "model_alpha158.txt",
    "calibrator_alpha158.pkl": "calibrator_alpha158.pkl",
    "meta_alpha158.json": "meta_alpha158.json",
}


def log(*a):
    print(f"[{time.time() - T0:7.1f}s] [deliver]", *a, flush=True)


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while True:
            b = f.read(1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def b64_file(p):
    import base64
    with open(p, "rb") as f:
        return base64.b64encode(f.read()).decode("ascii")


def gh_api(method, path, token, data=None, timeout=120):
    """调 GitHub REST API, 返回 (status_code, parsed_json_or_None)。"""
    cmd = ["curl", "-s", "-w", "\n%{http_code}", "--max-time", str(timeout),
           "-H", "Authorization: Bearer " + token,
           "-H", "Accept: application/vnd.github+json",
           "-H", "X-GitHub-Api-Version: 2022-11-28",
           "-X", method, API + path]
    if data is not None:
        tmp = os.path.join(BASE, ".gh_put_tmp.json")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        cmd += ["--data-binary", "@" + tmp]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 30)
    body, _, code = r.stdout.rpartition("\n")
    try:
        return int(code.strip()), json.loads(body) if body.strip() else None
    except Exception:
        return int(code.strip() or 0), None


def github_push(token, meta):
    """推送三件套 + manifest 到 models/live/。返回 (ok, commit_sha, error)。"""
    commit_sha = ""
    for fname in TRIO:
        p = os.path.join(MODEL_DIR, fname)
        sha256 = sha256_file(p)
        # 先取现有 SHA (不存在则 404, 新建时不带 sha)
        code, cur = gh_api("GET", f"/repos/{OWNER}/{REPO}/contents/models/live/{fname}", token)
        cur_sha = cur.get("sha") if isinstance(cur, dict) else None
        if code not in (200, 404):
            return False, commit_sha, f"GET {fname} -> HTTP {code}"
        payload = {
            "message": f"model {meta.get('trained_at')} cutoff {meta.get('cutoff')} ({fname})",
            "content": b64_file(p),
            "branch": BRANCH,
        }
        if cur_sha:
            payload["sha"] = cur_sha
        ok = False
        for attempt in (1, 2, 3):
            code, resp = gh_api("PUT", f"/repos/{OWNER}/{REPO}/contents/models/live/{fname}",
                                token, payload, timeout=300)
            if code in (200, 201) and isinstance(resp, dict) and resp.get("commit"):
                commit_sha = resp["commit"].get("sha", "")
                log(f"github {fname} ok ({os.path.getsize(p)} bytes, sha256 {sha256[:12]}...)")
                ok = True
                break
            log(f"github {fname} attempt {attempt} -> HTTP {code}; retrying...")
            time.sleep(5 * attempt)
        if not ok:
            return False, commit_sha, f"PUT {fname} failed after 3 attempts"
    # manifest (本地 auto-swap 的唯一依据)
    manifest = {
        "version": "v5_alpha158",
        "trained_at": meta.get("trained_at"),
        "cutoff": meta.get("cutoff"),
        "n_features": meta.get("n_features"),
        "incremental_dates": meta.get("incremental_dates", []),
        "github_commit": commit_sha,
        "files": {},
    }
    for fname in TRIO:
        p = os.path.join(MODEL_DIR, fname)
        manifest["files"][fname] = {
            "size": os.path.getsize(p),
            "sha256": sha256_file(p),
        }
    code, cur = gh_api("GET", f"/repos/{OWNER}/{REPO}/contents/models/live/manifest.json", token)
    cur_sha = cur.get("sha") if isinstance(cur, dict) else None
    payload = {
        "message": f"model manifest {meta.get('trained_at')} cutoff {meta.get('cutoff')}",
        "content": __import__("base64").b64encode(
            json.dumps(manifest, indent=2, ensure_ascii=False).encode("utf-8")).decode("ascii"),
        "branch": BRANCH,
    }
    if cur_sha:
        payload["sha"] = cur_sha
    for attempt in (1, 2, 3):
        code, resp = gh_api("PUT", f"/repos/{OWNER}/{REPO}/contents/models/live/manifest.json",
                            token, payload, timeout=120)
        if code in (200, 201) and isinstance(resp, dict) and resp.get("commit"):
            commit_sha = resp["commit"].get("sha", commit_sha)
            manifest["github_commit"] = commit_sha
            log(f"github manifest ok (commit {commit_sha[:12]})")
            return True, commit_sha, ""
        log(f"github manifest attempt {attempt} -> HTTP {code}; retrying...")
        time.sleep(5 * attempt)
    return False, commit_sha, "PUT manifest.json failed after 3 attempts"


def catbox_upload():
    """兜底: 匿名传到 catbox.moe, 返回 {fname: url} (失败的为空)。"""
    urls = {}
    for fname in TRIO:
        p = os.path.join(MODEL_DIR, fname)
        try:
            r = subprocess.run(
                ["curl", "-s", "--max-time", "180",
                 "-F", f"fileToUpload=@{p}",
                 "https://catbox.moe/user/api.php"],
                capture_output=True, text=True, timeout=210)
            url = (r.stdout or "").strip()
            if url.startswith("https://"):
                urls[fname] = url
                log(f"catbox {fname} -> {url}")
            else:
                log(f"catbox {fname} failed: {(r.stdout or '')[:120]!r}")
        except Exception as e:
            log(f"catbox {fname} error: {e}")
    return urls


def main():
    result = {"status": "failed", "attempted_at": time.strftime("%Y-%m-%d %H:%M:%S"),
              "github_commit": "", "catbox_urls": {}, "error": ""}
    meta_path = os.path.join(MODEL_DIR, "meta_alpha158.json")
    if not os.path.exists(meta_path):
        result["error"] = "meta_alpha158.json missing"
        json.dump(result, open(RESULT_PATH, "w", encoding="utf-8"), indent=2)
        log("FATAL:", result["error"])
        return 1
    meta = json.load(open(meta_path, encoding="utf-8"))
    if meta.get("n_features") != 375:
        result["error"] = f"n_features != 375: {meta.get('n_features')}"
        json.dump(result, open(RESULT_PATH, "w", encoding="utf-8"), indent=2)
        log("FATAL:", result["error"])
        return 1
    for fname in TRIO:
        p = os.path.join(MODEL_DIR, fname)
        if not os.path.exists(p) or os.path.getsize(p) == 0:
            result["error"] = f"trio file missing/empty: {fname}"
            json.dump(result, open(RESULT_PATH, "w", encoding="utf-8"), indent=2)
            log("FATAL:", result["error"])
            return 1
    log(f"delivering model trained_at={meta.get('trained_at')} cutoff={meta.get('cutoff')}")

    token = ""
    if os.path.exists(TOKEN_PATH):
        try:
            token = open(TOKEN_PATH, encoding="utf-8").read().strip()
        except Exception as e:
            log(f"cannot read token file: {e}")
    if token:
        ok, commit, err = github_push(token, meta)
        if ok:
            result.update({"status": "github", "github_commit": commit})
            json.dump(result, open(RESULT_PATH, "w", encoding="utf-8"), indent=2)
            log("DELIVERY OK via GitHub")
            return 0
        result["error"] = f"github push failed: {err}"
        log("github push failed:", err, "-> trying catbox fallback")
    else:
        result["error"] = "no .github_token on server (create a fine-grained PAT and place it at /home/container/.github_token)"
        log("no GitHub token; trying catbox fallback")

    urls = catbox_upload()
    if urls:
        result.update({"status": "catbox", "catbox_urls": urls})
        json.dump(result, open(RESULT_PATH, "w", encoding="utf-8"), indent=2)
        log("DELIVERY PARTIAL via catbox (URLs above; GitHub still pending)")
        return 2
    json.dump(result, open(RESULT_PATH, "w", encoding="utf-8"), indent=2)
    log("DELIVERY FAILED (no GitHub, no catbox); model stays on server, scheduler will retry")
    return 1


if __name__ == "__main__":
    sys.exit(main())
