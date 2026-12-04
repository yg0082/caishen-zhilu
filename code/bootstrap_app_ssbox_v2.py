#!/usr/bin/env python3
"""Alpha158 训练 bootstrap v2 (ssbox 用, 由调度器调用)。
v1 的增量版: 训练集 = 冻结 memmap + data/incremental/*.parquet。
不含任何密钥 / UUID / 订阅链接。只由调度器在满 10 天且有新增已标注日时
调用; 本身不判断时间, 只负责一次训练的完整流程, 退出码说明一切。
退出码: 0 = 训完且三件套校验通过; 2 = 暖重训但无增量数据 (不训, 等数据);
        1 = 其他失败 (训练崩了 / 文件缺失 / 校验不过)。
成功时写 train_result.json (调度器据此更新 train_state.json);
失败时不写 train_result.json (调度器据此判定"未完成", 下次启动可重试)。
交付 (GitHub) 不归 bootstrap 管, 是调度器的下一步。

冷启动 / 灾备 (Drive 31 个分片永久保留、永不删除):
  memmap 不在服务器上 (或大小不对) 时, 走全量路径: 下清单、31 个分片、
  重组 5.9GB memmap。分片只从 Drive 下, 本地不用再传。
暖重训:
  memmap 已在 (大小正确) 则跳过全量下载, 只下增量 manifest 里列的新文件。
  chunks_dl 是下载中转缓存 (分片副本), 重组完即删 —— 它不是训练数据;
  真正的训练数据 (memmap、增量 parquet、三件套) 永不删除。

依赖装在 /home/container 卷上的 venv 里 (v1 的教训: 系统 site-packages
在镜像小可写层上, pip 往那装会磁盘满)。
"""
import hashlib
import http.cookiejar
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
import urllib.parse

T0 = time.time()
BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
MODEL_DIR = os.path.join(DATA, "live_model")
INC_DIR = os.path.join(DATA, "incremental")
LOG_PATH = os.path.join(BASE, "train.log")
CONFIG_PATH = os.path.join(BASE, "ssbox_config.json")
RESULT_PATH = os.path.join(BASE, "train_result.json")
_LOG_FH = None


def _open_log():
    global _LOG_FH
    if _LOG_FH is None:
        _LOG_FH = open(LOG_PATH, "a", encoding="utf-8", buffering=1)
    return _LOG_FH


# Drive 文件 ID (公开链接文件, 无密钥)
# memmap 以 31 个 200MB 分片上传, 清单在 chunks_manifest.json 里
# (分片是永久灾备, 永不删除; 见 ssbox_10day_retrain.md)。
FILES = {
    "model_feature_list_v3.json": ("1TZN2vACu1srnsrwVkISkr06Q3EpAR_c8", "data"),
    "features.parquet": ("1rWhK3By0hM7hPrgDIoa-ywIGvHZ_Cdl2", "data"),  # 精简版 33MB (meta 列)
    "X_v5_alpha158_build.json": ("1SUgoUWfxiS9EwxwSU5txcqpnEFDo0jUd", "data"),
    "oos_predictions_v5_rank_xendcg_alpha158.parquet": ("1ErHPcCyWFbgIrIZOy8CAyL5sJoffUffB", "data"),
    "fold_info_v5_rank_xendcg_alpha158.json": ("1iobO5O0COnrgUKn6FZj8PTZResulMu92", "data"),
    "alpha158_live.parquet": ("1sfBf0JR_OC7Yx-4uFbsbiLrshuZR-iq8", "data"),
    "train_live_alpha158_v2.py": ("1w3vM7RMrXOSUysWwwtAspWpzgqzBToxm", ""),  # Drive 上存为 .txt 避病毒警告
    "deliver_model_github.py": ("13pYJZDccatwr9usBX0EzcYIeiVvsjJTY", ""),  # 同上
    "validate_alpha158_live.py": ("1UR6Rw6_x3x5JZvnjZSlFlT_tQqyvw5eR", ""),
    "platt_cal.py": ("1WbT-Aj-dIA1-xyyFEaqv-IqiqMWqplla", ""),
}
# 分片清单文件 ID (上传完成后填入)
CHUNKS_MANIFEST_ID = "1UivBPx_EiQzUoLktKbY5SUNF4P1DSW-Q"
MEMMAP_SIZE = 6299839500


def log(*a):
    msg = f"[{time.time() - T0:8.1f}s] " + " ".join(str(x) for x in a)
    print(msg, flush=True)
    try:
        fh = _open_log()
        fh.write(msg + "\n")
    except Exception:
        pass


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while True:
            b = f.read(1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def _drive_confirmed_url(html, file_id):
    """从 Drive 病毒扫描警告页提取确认下载 URL。
    警告页是一个 form, 含 hidden 输入 id/export/confirm/uuid,
    须按 form 的 action + 全部 hidden 字段构造 URL (uuid 必不可少,
    只带 confirm=t 不够, 会再次返回警告页)。
    返回确认后的 URL; 若不是警告页或解析失败返回 None。"""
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
    if "uuid" not in fields or "confirm" not in fields:
        fields2 = dict(re.findall(
            r'<input[^>]*name="([^"]+)"[^>]*type="hidden"[^>]*value="([^"]*)"',
            text, re.I))
        fields.update(fields2)
    if "confirm" not in fields:
        return None
    fields.setdefault("id", file_id)
    fields.setdefault("export", "download")
    if action.startswith("/"):
        action = "https://drive.usercontent.google.com" + action
    elif action.startswith("https://drive.google.com/uc"):
        action = "https://drive.usercontent.google.com/download"
    q = urllib.parse.urlencode(fields)
    return action.split("?")[0] + "?" + q


def drive_download(file_id, dest_path):
    """下载 Drive 文件, 处理大文件确认 token。"""
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    base_url = f"https://drive.google.com/uc?export=download&id={file_id}"
    log(f"downloading {os.path.basename(dest_path)} ...")
    req = urllib.request.Request(base_url, headers={"User-Agent": "Mozilla/5.0"})
    resp = opener.open(req, timeout=120)
    data = resp.read()
    # 只看是不是 HTML 页面 (警告页/登录页都以 <!doctype html 或 <html 开头)。
    # 不要用 b"confirm=" in data 判断: .py/.txt 文件本身的源码里就可能含 "confirm=",
    # 会误判为确认页 (bootstrap 自身源码就是一例)。
    if data[:200].lstrip().lower().startswith((b"<!doctype html", b"<html")):
        url2 = _drive_confirmed_url(data[:200000], file_id)
        if url2:
            log(f"  confirm page, retrying with uuid ...")
            req2 = urllib.request.Request(url2, headers={"User-Agent": "Mozilla/5.0"})
            resp2 = opener.open(req2, timeout=600)
            data = resp2.read()
        else:
            m = re.search(rb"confirm=([0-9A-Za-z_\-]+)", data)
            if m:
                token = m.group(1).decode()
                log(f"  confirm token found, retrying with token ...")
                url2 = base_url + f"&confirm={token}"
                req2 = urllib.request.Request(url2, headers={"User-Agent": "Mozilla/5.0"})
                resp2 = opener.open(req2, timeout=600)
                data = resp2.read()
            else:
                raise RuntimeError(f"Drive download returned HTML without confirm token for {file_id} (file may not be shared)")
    with open(dest_path, "wb") as f:
        f.write(data)
    log(f"  done {os.path.basename(dest_path)} {len(data)/1e6:.1f} MB")


def drive_download_stream(file_id, dest_path):
    """流式下载 Drive 大文件 (边读边写, 不占满内存)。"""
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    base_url = f"https://drive.google.com/uc?export=download&id={file_id}"
    log(f"downloading {os.path.basename(dest_path)} (stream) ...")
    req = urllib.request.Request(base_url, headers={"User-Agent": "Mozilla/5.0"})
    resp = opener.open(req, timeout=120)
    head = resp.read(200000)
    if head[:200].lstrip().lower().startswith((b"<!doctype html", b"<html")):
        url2 = _drive_confirmed_url(head, file_id)
        if url2:
            log(f"  confirm page, retrying with uuid ...")
            req2 = urllib.request.Request(url2, headers={"User-Agent": "Mozilla/5.0"})
            resp = opener.open(req2, timeout=600)
            head = b""
        else:
            m = re.search(rb"confirm=([0-9A-Za-z_\-]+)", head)
            if m:
                token = m.group(1).decode()
                log(f"  confirm token found, retrying with token ...")
                url2 = base_url + f"&confirm={token}"
                req2 = urllib.request.Request(url2, headers={"User-Agent": "Mozilla/5.0"})
                resp = opener.open(req2, timeout=600)
                head = b""
            else:
                raise RuntimeError(f"Drive download returned HTML without confirm token for {file_id}")
    total = 0
    with open(dest_path, "wb") as f:
        if head:
            f.write(head)
            total += len(head)
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            f.write(chunk)
            total += len(chunk)
            if total % (512 * 1024 * 1024) < 1024 * 1024:
                log(f"  ... {total/1e6:.0f} MB")
    log(f"  done {os.path.basename(dest_path)} {total/1e6:.1f} MB")


def run(cmd, **kw):
    log("$", " ".join(cmd))
    kw.pop("capture_output", None)
    kw.pop("text", None)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True,
                            bufsize=1, **kw)
    fh = _open_log()
    try:
        for line in proc.stdout:
            line = line.rstrip("\n")
            print(line, flush=True)
            try:
                fh.write(line + "\n")
            except Exception:
                pass
    finally:
        proc.stdout.close()
    rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"command failed rc={rc}: {' '.join(cmd)}")
    return rc


def load_config():
    if not os.path.exists(CONFIG_PATH):
        log(f"no {os.path.basename(CONFIG_PATH)} (incremental manifest id unknown)")
        return {}
    try:
        return json.load(open(CONFIG_PATH, encoding="utf-8"))
    except Exception as e:
        log(f"config parse error: {e}")
        return {}


def download_incremental(manifest_drive_id):
    """按增量 manifest 从 Drive 下新文件到 data/incremental/。
    已在且 sha256 对得上的跳过。返回 (下载/已有的文件数, 最晚日期)。"""
    os.makedirs(INC_DIR, exist_ok=True)
    tmp = os.path.join(BASE, ".inc_manifest_tmp.json")
    drive_download(manifest_drive_id, tmp)
    manifest = json.load(open(tmp, encoding="utf-8"))
    files = manifest.get("files", [])
    log(f"incremental manifest: {len(files)} batch file(s)")
    latest = ""
    for entry in files:
        name = entry["name"]
        fid = entry.get("drive_id", "")
        want_sha = entry.get("sha256", "")
        dest = os.path.join(INC_DIR, name)
        if os.path.exists(dest) and want_sha and sha256_file(dest) == want_sha:
            log(f"incremental {name} already on server (sha ok), skip")
        else:
            if not fid:
                raise RuntimeError(f"incremental entry {name} has no drive_id")
            drive_download_stream(fid, dest)
            if want_sha and sha256_file(dest) != want_sha:
                raise RuntimeError(f"incremental {name} sha256 mismatch after download")
        for d in entry.get("dates", []):
            latest = max(latest, d)
    try:
        os.remove(tmp)
    except Exception:
        pass
    n = len([f for f in os.listdir(INC_DIR) if f.endswith(".parquet")])
    return n, latest


def main():
    os.makedirs(DATA, exist_ok=True)
    os.makedirs(MODEL_DIR, exist_ok=True)
    os.makedirs(INC_DIR, exist_ok=True)
    log("BOOTSTRAP v2 START")
    log(f"BASE={BASE}")
    cfg = load_config()
    memmap_path = os.path.join(DATA, "X_v5_alpha158.f32")
    memmap_ok = (os.path.exists(memmap_path)
                 and os.path.getsize(memmap_path) == MEMMAP_SIZE)

    # 1. memmap: 有则跳过全量下载 (暖重训); 无则冷启动全量路径 (灾备)。
    if memmap_ok:
        log("memmap already on server (size ok), skipping full chunk download")
    else:
        log("COLD START: memmap missing/wrong size, full download from Drive backup ...")
        manifest_path = os.path.join(BASE, "chunks_manifest.json")
        drive_download(CHUNKS_MANIFEST_ID, manifest_path)
        manifest = json.load(open(manifest_path, encoding="utf-8"))
        chunk_names = sorted(manifest.keys())
        log(f"manifest: {len(chunk_names)} chunks")
        chunk_dir = os.path.join(BASE, "chunks_dl")
        os.makedirs(chunk_dir, exist_ok=True)
        for i, name in enumerate(chunk_names):
            dest = os.path.join(chunk_dir, name)
            if os.path.exists(dest) and os.path.getsize(dest) > 0:
                log(f"skip chunk {i+1}/{len(chunk_names)} {name} (exists)")
                continue
            drive_download_stream(manifest[name], dest)
            log(f"chunk {i+1}/{len(chunk_names)} {name} done")
        log("reassembling memmap (cat chunks) ...")
        with open(memmap_path, "wb") as out:
            for name in chunk_names:
                with open(os.path.join(chunk_dir, name), "rb") as f:
                    while True:
                        b = f.read(1024 * 1024)
                        if not b:
                            break
                        out.write(b)
        sz = os.path.getsize(memmap_path)
        log(f"memmap reassembled: {sz} bytes (expect {MEMMAP_SIZE})")
        if sz != MEMMAP_SIZE:
            raise RuntimeError(f"memmap size mismatch: {sz} != {MEMMAP_SIZE}")
        memmap_ok = True

    # 2. 下载其他小文件 (训练脚本 v2、交付脚本、校准等; 已有的跳过)
    for name, (fid, subdir) in FILES.items():
        dest = os.path.join(BASE, subdir, name) if subdir else os.path.join(BASE, name)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if os.path.exists(dest) and os.path.getsize(dest) > 0:
            log(f"skip {name} (already exists {os.path.getsize(dest)} bytes)")
            continue
        drive_download(fid, dest)

    # 2.5. 腾空间: memmap 已就绪, chunks_dl 里的分片副本不再需要。
    # 注意: 删的只是下载中转缓存; 真正的训练数据 (memmap、增量、三件套)
    # 永不删除, Drive 上的 31 个分片是灾备、也永不删除。
    chunk_dir = os.path.join(BASE, "chunks_dl")
    freed = 0
    if memmap_ok:
        if os.path.isdir(chunk_dir):
            for fn in os.listdir(chunk_dir):
                fp = os.path.join(chunk_dir, fn)
                try:
                    if os.path.isfile(fp):
                        freed += os.path.getsize(fp)
                        os.remove(fp)
                except Exception as e:
                    log(f"  warn: cannot remove chunk {fn}: {e}")
            try:
                os.rmdir(chunk_dir)
            except Exception:
                pass
            log(f"freed chunks_dl: {freed/1e9:.2f} GB")
    try:
        st = os.statvfs(BASE)
        log(f"disk free before pip: {st.f_bavail * st.f_frsize / 1e9:.2f} GB")
    except Exception:
        pass

    # 3. 增量数据: 按 manifest 下新文件。暖重训且一个增量文件都没有
    #    = 没有新数据, 训了也是同样的模型 (确定性种子), 直接退出等数据。
    n_inc = len([f for f in os.listdir(INC_DIR) if f.endswith(".parquet")])
    manifest_id = (cfg.get("incremental_manifest_drive_id") or "").strip()
    if manifest_id:
        try:
            n_inc, latest = download_incremental(manifest_id)
            log(f"incremental files on server: {n_inc}, latest date {latest}")
        except Exception as e:
            log(f"incremental download failed: {e}")
            if not memmap_ok:
                raise
            # 暖重训: manifest 下不动, 但本地已有缓存的增量文件仍可用。
            log("continuing with cached incremental files (if any)")
            n_inc = len([f for f in os.listdir(INC_DIR) if f.endswith(".parquet")])
    else:
        log("no incremental_manifest_drive_id in config; using cached incremental files only")
    if memmap_ok and n_inc == 0:
        log("WARM RETRAIN GUARD: memmap exists but no incremental data; "
            "training would reproduce the same model. Aborting (exit 2), "
            "scheduler will retry when new data arrives.")
        return 2

    # 4. 装依赖: 系统 site-packages 在镜像自带的小可写层上, pip 往那装会磁盘满
    #    (v1 已三次 No space left)。改在 /home/container 卷上建 venv。
    venv_dir = os.path.join(BASE, "venv")
    venv_python = os.path.join(venv_dir, "bin", "python")
    venv_pip = os.path.join(venv_dir, "bin", "pip")
    tmp_dir = os.path.join(BASE, "tmp")
    os.makedirs(tmp_dir, exist_ok=True)
    pip_env = dict(os.environ)
    pip_env["TMPDIR"] = tmp_dir
    train_python = sys.executable
    train_env = dict(pip_env)
    use_venv = False
    if os.path.isfile(venv_python) and os.path.isfile(venv_pip):
        log("venv already exists, reusing it")
        use_venv = True
    else:
        log("creating venv on volume ...")
        try:
            run([sys.executable, "-m", "venv", venv_dir], env=pip_env)
            use_venv = True
            log("venv created")
        except Exception as e:
            log(f"venv creation failed, falling back to --target: {e}")
            use_venv = False
    if use_venv:
        log("pip install deps into venv ...")
        run([venv_pip, "install", "--quiet", "--no-cache-dir",
             "lightgbm", "pandas", "numpy", "scikit-learn", "pyarrow"], env=pip_env)
        train_python = venv_python
    else:
        site_pkgs = os.path.join(BASE, "site-packages")
        os.makedirs(site_pkgs, exist_ok=True)
        log("pip install deps with --target on volume ...")
        run([sys.executable, "-m", "pip", "install", "--quiet", "--no-cache-dir",
             "--target", site_pkgs,
             "lightgbm", "pandas", "numpy", "scikit-learn", "pyarrow"], env=pip_env)
        old_pp = train_env.get("PYTHONPATH", "")
        train_env["PYTHONPATH"] = site_pkgs + (os.pathsep + old_pp if old_pp else "")
        log(f"using --target site-packages: {site_pkgs}")

    # 5. 跑训练 v2 (venv python)
    log("running train_live_alpha158_v2.py ...")
    run([train_python, os.path.join(BASE, "train_live_alpha158_v2.py")], env=train_env)
    log("TRAIN DONE")

    # 6. 核对三件套
    staging = {
        "model.txt": os.path.join(MODEL_DIR, "model_alpha158.txt"),
        "calibrator.pkl": os.path.join(MODEL_DIR, "calibrator_alpha158.pkl"),
        "meta.json": os.path.join(MODEL_DIR, "meta_alpha158.json"),
    }
    for key, p in staging.items():
        if not os.path.exists(p) or os.path.getsize(p) == 0:
            raise RuntimeError(f"staging file missing/empty: {p}")
        log(f"staging ok {key} {os.path.getsize(p)} bytes")
    meta = json.load(open(staging["meta.json"], encoding="utf-8"))
    log(f"meta n_features={meta.get('n_features')} (expect 375), "
        f"cutoff={meta.get('cutoff')}, trained_at={meta.get('trained_at')}")
    if meta.get("n_features") != 375:
        raise RuntimeError(f"n_features != 375: {meta.get('n_features')}")

    # 7. 写 train_result.json (调度器据此更新状态、跑交付; 交付不归这里管)
    result = {
        "success": True,
        "trained_at": meta.get("trained_at"),
        "cutoff": meta.get("cutoff"),
        "incremental_dates": meta.get("incremental_dates", []),
        "model_sha256": sha256_file(staging["model.txt"]),
        "error": "",
    }
    with open(RESULT_PATH, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
    log("=== RESULT ===")
    for key, p in staging.items():
        log(f"{key}: {p} ({os.path.getsize(p)} bytes)")
    log(f"model sha256: {result['model_sha256']}")
    log("=== BOOTSTRAP v2 DONE === (scheduler will deliver the trio to GitHub)")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        log(f"FATAL: {e}")
        sys.exit(1)
