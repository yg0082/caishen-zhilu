#!/usr/bin/env python3
"""财神指路增量上传 · GitHub Actions 版 (upload_incremental_gh.py)。

本地版 upload_incremental.py（每天 22:00 定时任务）的 Actions 移植，
链路与本地版一致：
  打包 -> 传增量批次 -> 每日原始备份 -> 矩阵尾巴上传 -> 维护清单。
与本地版的区别（只改执行环境与认证，不改业务规则）：
- 认证：service account。密钥从环境变量 GOOGLE_DRIVE_SA_KEY（JSON 字符串）
  或 GOOGLE_DRIVE_SA_KEY_FILE（密钥文件路径）读，用 google-api-python-client
  直接调 Drive API v3。不用 gws、不调本地 Drive 连接器、不弹批准卡。
  Service account 须事先被分享 caishen-incremental 文件夹（Editor）与
  incremental_manifest.json（Editor），见 docs/DESIGN.md §11。
- 路径：数据目录由 CAISHEN_DATA_DIR 指定（默认 ../pipeline-data），
  仓库根由 CAISHEN_HOME 指定；与 staging 其他脚本一致。
- 模型检查（check_new_model.py）不在这里做：Actions 每次都从仓库
  models/live/ 取模型，没有本地模型可换。
- 矩阵尾巴：runner 上没有 5.9GB 训练矩阵，本地矩阵文件不存在时本步
  静默跳过（exit 0）；尾巴同步仍跟矩阵扩展走（现仍在本地/Altare，见 §11）。
- 清单与文件夹 ID 全部沿用本地版（已随 staging 快照进仓库）：
  caishen-incremental 文件夹、incremental_manifest.json、
  caishen-raw-daily 文件夹、matrix_tails.json；幂等规则与本地版相同
  （已传过就跳过，不重复传）。

用法：python pipeline/upload_incremental_gh.py
环境变量：CAISHEN_DATA_DIR、CAISHEN_HOME、
  GOOGLE_DRIVE_SA_KEY 或 GOOGLE_DRIVE_SA_KEY_FILE（必填）。
退出：0 = 正常（含“无新数据可传”）；1 = 增量批次上传失败（下次重试）；
  2 = 认证/密钥问题（缺密钥、密钥非法）。
只做模拟，绝不投真钱、不接券商。
"""
import hashlib
import json
import os
import subprocess
import sys
import time
import zipfile
from datetime import date, datetime, timedelta

import pandas as pd
import pyarrow.parquet as pq
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

HERE = os.path.dirname(os.path.abspath(__file__))          # pipeline/
ROOT = os.path.dirname(HERE)                                # 仓库根
PIPE = HERE
DATA = os.environ.get("CAISHEN_DATA_DIR") or os.path.join(ROOT, "pipeline-data")
SCOPES = ["https://www.googleapis.com/auth/drive"]
T0 = time.time()

# 增量批次（与本地版同名同位）
INC_DIR = os.path.join(DATA, "incremental")
LOCAL_MANIFEST = os.path.join(INC_DIR, "local_manifest.json")
DRIVE_MANIFEST = os.path.join(DATA, "incremental_manifest.json")
DRIVE_MANIFEST_ID_FILE = os.path.join(DATA, "incremental_manifest_drive_id.txt")
FOLDER_ID_FILE = os.path.join(DATA, "incremental_folder_id.txt")
# 每日原始备份（与本地版同名同位）
RAW_DIR = os.path.join(DATA, "raw_daily")
RAW_STAGE_DIR = os.path.join(RAW_DIR, "stage")
RAW_LOCAL_MANIFEST = os.path.join(RAW_DIR, "local_manifest.json")
RAW_DRIVE_MANIFEST = os.path.join(RAW_DIR, "raw_daily_manifest.json")
RAW_DRIVE_MANIFEST_ID_FILE = os.path.join(RAW_DIR, "raw_daily_manifest_drive_id.txt")
RAW_FOLDER_ID_FILE = os.path.join(RAW_DIR, "raw_daily_folder_id.txt")
# 矩阵尾巴（与本地版同名同位）
TAILS_DIR = os.path.join(DATA, "matrix_tails")
TAILS_LOCAL_MANIFEST = os.path.join(TAILS_DIR, "local_manifest.json")
TAILS_DRIVE_MANIFEST = os.path.join(TAILS_DIR, "matrix_tails.json")
TAILS_DRIVE_MANIFEST_ID_FILE = os.path.join(TAILS_DIR, "matrix_tails_drive_id.txt")
MMAP = os.path.join(DATA, "X_v5_alpha158.f32")
TRADING_DAYS_CSV = os.path.join(DATA, "trading_days_2021_2026.csv")


class AuthError(Exception):
    """密钥缺失或非法（退出 2）。"""


class DriveError(Exception):
    """Drive API 调用失败（退出 1）。"""


def log(*a):
    print(f"[{time.time() - T0:7.1f}s] [upload_gh]", *a, flush=True)


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while True:
            b = f.read(1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


# ---------------------------------------------------------------- 认证
def build_drive_service():
    """从环境变量读 service account 密钥，建 Drive API v3 客户端。

    优先 GOOGLE_DRIVE_SA_KEY_FILE（密钥文件路径），其次 GOOGLE_DRIVE_SA_KEY
    （密钥 JSON 字符串）。两者都没有或内容非法时抛 AuthError（退出 2），
    绝不编造一个假客户端往下走。
    """
    key_file = os.environ.get("GOOGLE_DRIVE_SA_KEY_FILE", "").strip()
    key_json = os.environ.get("GOOGLE_DRIVE_SA_KEY", "").strip()
    info = None
    if key_file:
        try:
            with open(key_file, encoding="utf-8") as f:
                info = json.load(f)
        except Exception as e:
            raise AuthError(f"GOOGLE_DRIVE_SA_KEY_FILE 读不到/不是合法 JSON: "
                            f"{key_file}: {e}")
    elif key_json:
        try:
            info = json.loads(key_json)
        except Exception as e:
            raise AuthError(f"GOOGLE_DRIVE_SA_KEY 不是合法 JSON: {e}")
    else:
        raise AuthError("缺 service account 密钥：请配 GitHub Secret "
                        "GOOGLE_DRIVE_SA_KEY（密钥 JSON 内容），见 docs/DESIGN.md §11")
    if not isinstance(info, dict) or info.get("type") != "service_account":
        raise AuthError("密钥内容不是 service account JSON（缺 type=service_account）")
    try:
        creds = service_account.Credentials.from_service_account_info(
            info, scopes=SCOPES)
    except Exception as e:
        raise AuthError(f"service account 密钥无效（解析失败）: {e}")
    try:
        return build("drive", "v3", credentials=creds, cache_discovery=False)
    except Exception as e:
        raise AuthError(f"Drive API 客户端建立失败: {e}")


# ---------------------------------------------------------------- Drive API
def _call_with_retry(what, fn):
    """调一次 Drive API，失败重试 3 次（每次退避 5/10/15 秒）。"""
    last = None
    for attempt in (1, 2, 3):
        try:
            return fn()
        except HttpError as e:
            last = e
            log(f"{what} attempt {attempt} failed: HTTP {e.resp.status} "
                f"{str(e)[:200]!r}")
        except Exception as e:  # noqa: BLE001 - 网络/解析等一并重试
            last = e
            log(f"{what} attempt {attempt} failed: {e!r}"[:200])
        time.sleep(5 * attempt)
    raise DriveError(f"{what} 3 次都失败: {last}")


def drive_upload(svc, path, name, parents=None):
    """上传文件到 Drive，返回 file id。parents 给了就放进该文件夹（继承分享）。"""
    body = {"name": name, "mimeType": "application/octet-stream"}
    if parents:
        body["parents"] = parents
    media = MediaFileUpload(path, mimetype="application/octet-stream",
                            resumable=False)

    def _do():
        return svc.files().create(body=body, media_body=media,
                                  fields="id").execute().get("id", "")

    fid = _call_with_retry(f"upload {name}", _do)
    if fid:
        log(f"uploaded {name} -> {fid}")
        return fid
    raise DriveError(f"upload {name}: 未返回 file id")


def drive_update(svc, fid, path):
    """原地更新一个已在 Drive 上的文件（id 不变），返回 True/False。"""
    media = MediaFileUpload(path, mimetype="application/octet-stream",
                            resumable=False)

    def _do():
        return svc.files().update(fileId=fid, media_body=media,
                                  fields="id").execute().get("id", "")

    try:
        got = _call_with_retry(f"update {fid}", _do)
    except DriveError:
        return False
    if got == fid:
        log(f"manifest updated in place (id unchanged): {fid}")
        return True
    log(f"update {fid}: 返回 id 不符 ({got!r})")
    return False


def drive_create_folder(svc, name, parent_id):
    """在 parent_id 下建文件夹，返回 folder id。"""
    body = {"name": name, "mimeType": "application/vnd.google-apps.folder",
            "parents": [parent_id]}

    def _do():
        return svc.files().create(body=body, fields="id").execute().get("id", "")

    fid = _call_with_retry(f"create folder {name}", _do)
    if fid:
        log(f"created folder {name} -> {fid}")
        return fid
    raise DriveError(f"create folder {name}: 未返回 folder id")


def read_folder_id(path):
    if os.path.exists(path):
        return open(path, encoding="utf-8").read().strip()
    return ""


# ---------------------------------------------------------------- 交易日
_TRADING_DAYS = None


def is_trading_day(ymd):
    """查 trading_days_2021_2026.csv；读不到时按周一至周五判断。"""
    global _TRADING_DAYS
    if _TRADING_DAYS is None:
        try:
            df = pd.read_csv(TRADING_DAYS_CSV, dtype=str)
            _TRADING_DAYS = set(df["trade_date"].astype(str).str[:10])
        except Exception as e:
            log(f"trading days csv unreadable ({e}); fallback to weekday")
            _TRADING_DAYS = set()
    if _TRADING_DAYS:
        d = f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:]}"
        return d in _TRADING_DAYS
    return datetime.strptime(ymd, "%Y%m%d").weekday() < 5


def prev_trading_day(d):
    d = d - timedelta(days=1)
    for _ in range(10):
        if is_trading_day(d.strftime("%Y%m%d")):
            return d
        d -= timedelta(days=1)
    return d


# ---------------------------------------------------------------- 打包
def run_package():
    """调 staging 的 package_incremental.py 打包新标注日（幂等）。

    17:51 管线里已经打过一次，这里是兜底：当天 17:51 没打上或打失败的，
    22:00 再打一次。失败只记日志、不中断上传（已打包好的日子照常传）。
    """
    cmd = [sys.executable, os.path.join(PIPE, "package_incremental.py")]
    log(f"STEP package: {' '.join(cmd)}")
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=900,
                           env={**os.environ, "CAISHEN_DATA_DIR": DATA,
                                "CAISHEN_HOME": ROOT})
        for line in (r.stdout or "").strip().splitlines()[-3:]:
            log(f"  [package] {line}")
        if r.returncode != 0:
            log(f"STEP package: exit {r.returncode} (non-fatal, will retry "
                "tomorrow; already-packaged days still upload)")
            return False
        return True
    except Exception as e:  # noqa: BLE001
        log(f"STEP package: EXCEPTION {e!r} (non-fatal)")
        return False


# ---------------------------------------------------------------- 增量批次上传
def upload_batches(svc):
    """把待传的已打包日合并成一个批次传到 caishen-incremental 文件夹。

    与本地版 main_inner 逻辑一致：读 incremental/local_manifest.json，
    待传 = 打包了但 uploaded_drive_id 为空的日子；合并成一个 parquet
    一次上传（省流量）；更新 Drive 清单 incremental_manifest.json
    （原地更新，id 不变）；本地清单记 uploaded_drive_id。
    返回 0/1（1 = 批次上传失败，下次重试）。
    """
    if not os.path.exists(LOCAL_MANIFEST):
        log("no local manifest (nothing packaged yet); nothing to upload")
        return 0
    local = json.load(open(LOCAL_MANIFEST, encoding="utf-8"))
    packaged = local.get("packaged", {})
    pending = {d: v for d, v in packaged.items() if not v.get("uploaded_drive_id")}
    if not pending:
        log("no pending packaged days; nothing to upload")
        return 0
    days = sorted(pending.keys())
    log(f"uploading pending days: {days}")
    folder_id = read_folder_id(FOLDER_ID_FILE)
    if not folder_id:
        log("FATAL: no incremental folder id "
            f"({FOLDER_ID_FILE} 缺失；须事先把 caishen-incremental 文件夹 ID "
            "放进仓库，见 docs/DESIGN.md §11)")
        return 1
    parents = [folder_id]
    # 合并成一个批次文件（一次上传）。
    frames = []
    for d in days:
        fpath = os.path.join(INC_DIR, pending[d]["file"])
        if not os.path.exists(fpath):
            log(f"FATAL: packaged file missing: {fpath}（仓库里缺该日 inc 文件）")
            return 1
        frames.append(pd.read_parquet(fpath))
    batch = pd.concat(frames, ignore_index=True).sort_values(["date", "code"])
    batch = batch.reset_index(drop=True)
    first = days[0].replace("-", "")
    last = days[-1].replace("-", "")
    batch_name = f"inc_batch_{first}_{last}.parquet"
    batch_path = os.path.join(INC_DIR, batch_name)
    batch.to_parquet(batch_path, index=False, compression="zstd")
    batch_sha = sha256_file(batch_path)
    log(f"batch {batch_name}: {len(batch)} rows, "
        f"{os.path.getsize(batch_path) / 1e6:.1f} MB")
    try:
        fid = drive_upload(svc, batch_path, batch_name, parents=parents)
    except DriveError as e:
        log(f"FATAL: batch upload failed: {e}; will retry next run")
        return 1
    log("batch inherits public sharing from folder (no per-file share needed)")
    # 更新 Drive 清单并上传/更新它。
    manifest = {"version": 1, "files": []}
    if os.path.exists(DRIVE_MANIFEST):
        try:
            manifest = json.load(open(DRIVE_MANIFEST, encoding="utf-8"))
        except Exception:
            pass
    manifest["files"] = [f for f in manifest.get("files", [])
                         if f.get("name") != batch_name]
    manifest["files"].append({
        "name": batch_name,
        "drive_id": fid,
        "dates": days,
        "rows": int(len(batch)),
        "sha256": batch_sha,
        "uploaded_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    })
    with open(DRIVE_MANIFEST, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)
    mid = read_folder_id(DRIVE_MANIFEST_ID_FILE)
    if mid:
        if not drive_update(svc, mid, DRIVE_MANIFEST):
            log("WARN: manifest update failed; local manifest is newer than "
                "Drive copy")
    else:
        # 首次：清单放进增量文件夹（service account 不能往“自己的根目录”放，
        # 须进被分享的文件夹，Altare 才能按 ID 拉到）。
        try:
            mid = drive_upload(svc, DRIVE_MANIFEST, "incremental_manifest.json",
                               parents=parents)
        except DriveError as e:
            log(f"WARN: manifest upload failed: {e}; batch is on Drive but "
                "manifest is local only")
            mid = ""
        if mid:
            with open(DRIVE_MANIFEST_ID_FILE, "w", encoding="utf-8") as f:
                f.write(mid)
            log(f"INCREMENTAL_MANIFEST_DRIVE_ID={mid}")
    for d in days:
        packaged[d]["uploaded_drive_id"] = fid
        packaged[d]["uploaded_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(LOCAL_MANIFEST, "w", encoding="utf-8") as f:
        json.dump(local, f, indent=2, ensure_ascii=False)
    log(f"DONE uploaded batch {batch_name} ({len(batch)} rows, {len(days)} day(s))")
    if mid:
        log(f"incremental manifest Drive id: {mid}")
    return 0


# ---------------------------------------------------------------- 每日原始备份
def _norm_date_str(v):
    return str(v).replace("-", "").replace("/", "")[:8]


def _collect_day_files(ymd):
    """收某一天的原始文件。返回 (stage_files, missing, complete)。

    与本地版 backup_daily_raw.py 同口径：开盘量（当日文件，必须有）+
    日线/资金流/龙虎榜席位（当日切片）+ 两融汇总（整文件）+
    撤退预警 + 持仓快照（当日输出）。完整标准：开盘量在 + 当日日线 >= 1000 行。
    """
    ymd_dash = f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:]}"
    stage = os.path.join(RAW_STAGE_DIR, ymd)
    os.makedirs(stage, exist_ok=True)
    files = []
    missing = []

    def add_copy(src, arc):
        if not os.path.exists(src):
            missing.append(arc)
            return
        dst = os.path.join(stage, arc)
        with open(src, "rb") as f_in, open(dst, "wb") as f_out:
            while True:
                b = f_in.read(1024 * 1024)
                if not b:
                    break
                f_out.write(b)
        rows = None
        if arc.endswith(".csv"):
            try:
                with open(dst, encoding="utf-8", errors="ignore") as f:
                    rows = sum(1 for _ in f) - 1
            except Exception:
                rows = None
        files.append((arc, dst, rows))

    def add_slice(src, arc, date_col):
        if not os.path.exists(src):
            missing.append(arc)
            return
        try:
            t = pq.read_table(src).to_pandas()
        except Exception as e:
            log(f"slice {src} unreadable ({e})")
            missing.append(arc)
            return
        if date_col not in t.columns:
            missing.append(arc + " (no date col)")
            return
        day = t[t[date_col].astype(str).map(_norm_date_str) == ymd]
        dst = os.path.join(stage, arc)
        day.to_parquet(dst, index=False, compression="zstd")
        files.append((arc, dst, len(day)))

    add_copy(os.path.join(DATA, f"opening_{ymd}.csv"), f"opening_{ymd}.csv")
    add_copy(os.path.join(DATA, f"opening_{ymd}.first_pass.csv"),
             f"opening_{ymd}.first_pass.csv")
    add_slice(os.path.join(DATA, "daily_bars_live.parquet"),
              f"daily_bars_{ymd}.parquet", "date")
    add_slice(os.path.join(DATA, "fundflow_live.parquet"),
              f"fundflow_{ymd}.parquet", "date")
    add_slice(os.path.join(DATA, "lhb_seats_live.parquet"),
              f"lhb_seats_{ymd}.parquet", "TRADE_DATE")
    add_copy(os.path.join(DATA, "margin_summary_sse_live.parquet"),
             "margin_summary_sse_live.parquet")
    add_copy(os.path.join(DATA, f"exit_signals_{ymd}.json"),
             f"exit_signals_{ymd}.json")
    add_copy(os.path.join(DATA, f"hold_tracking_{ymd}.json"),
             f"hold_tracking_{ymd}.json")

    opening_ok = any(a == f"opening_{ymd}.csv" for a, _, _ in files)
    bars_rows = next((r for a, _, r in files
                      if a == f"daily_bars_{ymd}.parquet"), 0) or 0
    complete = opening_ok and bars_rows >= 1000
    return files, missing, complete


def _load_raw_local_manifest():
    if os.path.exists(RAW_LOCAL_MANIFEST):
        try:
            return json.load(open(RAW_LOCAL_MANIFEST, encoding="utf-8"))
        except Exception:
            pass
    return {"version": 1, "days": {}}


def raw_backup(svc):
    """每日原始数据备份到云盘 caishen-raw-daily（best-effort）。

    与本地版 backup_daily_raw.py 同口径：目标日 18:00 后备今天（22:00
    跑时就是今天），否则备昨天；一天数据不全就往前找最近 5 个交易日里
    还没备过且数据全的那一天；幂等（已备过且 zip sha 一致就跳过）。
    返回 0/1（失败只记日志，由调用方决定是否影响退出码）。
    """
    os.makedirs(RAW_DIR, exist_ok=True)
    now = datetime.now()
    target = date.today()
    if now.hour < 18:
        target = prev_trading_day(target)
    target = target.strftime("%Y%m%d")
    if not is_trading_day(target):
        log(f"[raw_backup] {target} not a trading day; quiet exit 0")
        return 0
    local = _load_raw_local_manifest()
    days = local.get("days", {})

    tried = []
    cur = target
    chosen = None
    chosen_files = chosen_missing = None
    for _ in range(6):
        if cur in days and days[cur].get("drive_id"):
            log(f"[raw_backup] {cur} already backed up; skip")
            if cur == target:
                return 0
            cur = prev_trading_day(datetime.strptime(cur, "%Y%m%d").date())
            cur = cur.strftime("%Y%m%d")
            continue
        files, missing, complete = _collect_day_files(cur)
        tried.append((cur, complete, len(files)))
        if complete:
            chosen, chosen_files, chosen_missing = cur, files, missing
            break
        log(f"[raw_backup] {cur} incomplete (files={len(files)}, "
            f"missing={missing}); trying earlier day")
        cur = prev_trading_day(datetime.strptime(cur, "%Y%m%d").date())
        cur = cur.strftime("%Y%m%d")
    if not chosen:
        log(f"[raw_backup] no complete un-backed-up day found (tried {tried}); "
            "quiet exit 0")
        return 0

    ymd = chosen
    zip_name = f"raw_{ymd}.zip"
    zip_path = os.path.join(RAW_DIR, zip_name)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for arc, dst, _rows in chosen_files:
            z.write(dst, arc)
    zip_sha = sha256_file(zip_path)
    zip_bytes = os.path.getsize(zip_path)
    if ymd in days and days[ymd].get("zip_sha256") == zip_sha \
            and days[ymd].get("drive_id"):
        log(f"[raw_backup] {ymd} already backed up (same sha); skip upload")
        return 0

    # 云盘文件夹（caishen-incremental 的子文件夹，继承公开分享）。
    folder_id = read_folder_id(RAW_FOLDER_ID_FILE)
    if not folder_id:
        parent = read_folder_id(FOLDER_ID_FILE)
        if not parent:
            log("[raw_backup] FATAL: no incremental folder id; "
                "cannot create raw folder")
            return 1
        try:
            folder_id = drive_create_folder(svc, "caishen-raw-daily", parent)
        except DriveError as e:
            log(f"[raw_backup] FATAL: raw folder creation failed: {e}")
            return 1
        with open(RAW_FOLDER_ID_FILE, "w", encoding="utf-8") as f:
            f.write(folder_id)

    try:
        fid = drive_upload(svc, zip_path, zip_name, parents=[folder_id])
    except DriveError as e:
        log(f"[raw_backup] FATAL: zip upload failed: {e}; will retry next run")
        return 1

    file_entries = []
    for arc, dst, rows in chosen_files:
        file_entries.append({"name": arc, "rows": rows, "sha256": sha256_file(dst)})
    manifest = {"version": 1, "files": []}
    if os.path.exists(RAW_DRIVE_MANIFEST):
        try:
            manifest = json.load(open(RAW_DRIVE_MANIFEST, encoding="utf-8"))
        except Exception:
            pass
    manifest["files"] = [f for f in manifest.get("files", [])
                         if f.get("date") != ymd]
    manifest["files"].append({
        "date": ymd,
        "drive_id": fid,
        "zip_name": zip_name,
        "zip_sha256": zip_sha,
        "bytes": zip_bytes,
        "files": file_entries,
        "missing": chosen_missing,
        "uploaded_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    })
    manifest["files"].sort(key=lambda f: f["date"])
    with open(RAW_DRIVE_MANIFEST, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)
    mid = read_folder_id(RAW_DRIVE_MANIFEST_ID_FILE)
    if mid:
        if not drive_update(svc, mid, RAW_DRIVE_MANIFEST):
            log("[raw_backup] WARN: manifest update failed; local manifest is "
                "newer than Drive copy")
    else:
        try:
            mid = drive_upload(svc, RAW_DRIVE_MANIFEST, "raw_daily_manifest.json",
                               parents=[folder_id])
        except DriveError as e:
            log(f"[raw_backup] WARN: manifest upload failed: {e}; zip is on "
                "Drive but manifest is local only")
            mid = ""
        if mid:
            with open(RAW_DRIVE_MANIFEST_ID_FILE, "w", encoding="utf-8") as f:
                f.write(mid)
            log(f"[raw_backup] RAW_DAILY_MANIFEST_DRIVE_ID={mid}")
    days[ymd] = {"drive_id": fid, "zip_sha256": zip_sha,
                 "uploaded_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    local["days"] = days
    with open(RAW_LOCAL_MANIFEST, "w", encoding="utf-8") as f:
        json.dump(local, f, indent=2, ensure_ascii=False)
    log(f"[raw_backup] DONE raw backup {ymd}: {zip_name} "
        f"({zip_bytes / 1e6:.1f} MB, {len(file_entries)} files, "
        f"missing={chosen_missing}) -> {fid}")
    return 0


# ---------------------------------------------------------------- 矩阵尾巴
def _load_tails_local_manifest():
    if os.path.exists(TAILS_LOCAL_MANIFEST):
        try:
            return json.load(open(TAILS_LOCAL_MANIFEST, encoding="utf-8"))
        except Exception:
            pass
    return {"version": 1, "last_offset": 0, "tails": []}


def matrix_tail(svc):
    """矩阵尾巴上传到云盘 caishen-incremental（best-effort）。

    与本地版 upload_matrix_tail.py 同口径：只传矩阵自上次之后新增的
    字节（按 from_offset/to_offset 记进清单）；取尾巴前后核对大小，
    变了就丢弃下次再试；只读矩阵文件，不写它。
    注意：GitHub runner 上没有 5.9GB 训练矩阵，矩阵文件不存在时本步
    静默跳过（exit 0）——尾巴同步仍跟矩阵扩展走（现仍在本地/Altare），
    不是本脚本漏了。见 docs/DESIGN.md §11。
    """
    os.makedirs(TAILS_DIR, exist_ok=True)
    if not os.path.exists(MMAP):
        log("[matrix_tail] no local memmap; nothing to do")
        return 0
    local = _load_tails_local_manifest()
    offset = int(local.get("last_offset", 0))
    size_now = os.path.getsize(MMAP)
    if size_now <= offset:
        log(f"[matrix_tail] no new bytes (size={size_now}, "
            f"last_offset={offset}); nothing to upload")
        return 0
    today = time.strftime("%Y%m%d")
    tail_name = f"X_v5_alpha158.f32.tail-{today}.bin"
    tail_path = os.path.join(TAILS_DIR, tail_name)
    # 流式取尾巴 [offset:size_now)，取完核对大小没变才算数。
    with open(MMAP, "rb") as f_in, open(tail_path, "wb") as f_out:
        f_in.seek(offset)
        remaining = size_now - offset
        while remaining > 0:
            b = f_in.read(min(1024 * 1024, remaining))
            if not b:
                break
            f_out.write(b)
            remaining -= len(b)
    if os.path.getsize(MMAP) != size_now:
        log("[matrix_tail] memmap changed during extraction; discarding tail, "
            "will retry next run")
        os.remove(tail_path)
        return 0
    tail_bytes = os.path.getsize(tail_path)
    if tail_bytes != size_now - offset:
        log(f"[matrix_tail] tail size mismatch ({tail_bytes} != "
            f"{size_now - offset}); aborting")
        os.remove(tail_path)
        return 1
    tail_sha = sha256_file(tail_path)
    log(f"[matrix_tail] tail {tail_name}: {tail_bytes} bytes "
        f"[{offset}:{size_now}], sha256={tail_sha[:16]}...")

    folder_id = read_folder_id(FOLDER_ID_FILE)
    if not folder_id:
        log("[matrix_tail] FATAL: no incremental folder id; cannot upload tail")
        return 1
    try:
        fid = drive_upload(svc, tail_path, tail_name, parents=[folder_id])
    except DriveError as e:
        log(f"[matrix_tail] FATAL: tail upload failed: {e}; will retry next run")
        return 1

    manifest = {"version": 1, "tails": []}
    if os.path.exists(TAILS_DRIVE_MANIFEST):
        try:
            manifest = json.load(open(TAILS_DRIVE_MANIFEST, encoding="utf-8"))
        except Exception:
            pass
    manifest["tails"] = [t for t in manifest.get("tails", [])
                         if t.get("name") != tail_name]
    manifest["tails"].append({
        "name": tail_name,
        "drive_id": fid,
        "from_offset": offset,
        "to_offset": size_now,
        "bytes": tail_bytes,
        "sha256": tail_sha,
        "uploaded_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    })
    manifest["tails"].sort(key=lambda t: t["from_offset"])
    with open(TAILS_DRIVE_MANIFEST, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)
    mid = read_folder_id(TAILS_DRIVE_MANIFEST_ID_FILE)
    if mid:
        if not drive_update(svc, mid, TAILS_DRIVE_MANIFEST):
            log("[matrix_tail] WARN: manifest update failed; local manifest "
                "is newer than Drive copy")
    else:
        try:
            mid = drive_upload(svc, TAILS_DRIVE_MANIFEST, "matrix_tails.json",
                               parents=[folder_id])
        except DriveError as e:
            log(f"[matrix_tail] WARN: manifest upload failed: {e}; tail is on "
                "Drive but manifest is local only")
            mid = ""
        if mid:
            with open(TAILS_DRIVE_MANIFEST_ID_FILE, "w", encoding="utf-8") as f:
                f.write(mid)
            log(f"[matrix_tail] MATRIX_TAILS_MANIFEST_DRIVE_ID={mid}")
    local["last_offset"] = size_now
    local["tails"] = manifest["tails"]
    with open(TAILS_LOCAL_MANIFEST, "w", encoding="utf-8") as f:
        json.dump(local, f, indent=2, ensure_ascii=False)
    log(f"[matrix_tail] DONE matrix tail {tail_name} ({tail_bytes} bytes) -> {fid}")
    return 0


# ---------------------------------------------------------------- 主流程
def _best_effort_backups(svc):
    """每日原始备份 + 矩阵尾巴上传（best-effort）。

    与本地版一致：任何一步失败只记日志，绝不影响增量上传的退出码。
    """
    for name, fn in (("backup_daily_raw", raw_backup),
                     ("upload_matrix_tail", matrix_tail)):
        try:
            rc = fn(svc)
            if rc != 0:
                log(f"[{name}] exit {rc} (non-fatal, will retry next run)")
        except Exception as e:  # noqa: BLE001
            log(f"[{name}] error (non-fatal): {e!r}")


def main():
    """打包 -> 传增量批次 -> 每日原始备份 -> 矩阵尾巴上传。"""
    try:
        svc = build_drive_service()
    except AuthError as e:
        log(f"FATAL: {e}")
        return 2
    log(f"DATA={DATA}")
    run_package()
    try:
        return upload_batches(svc)
    finally:
        _best_effort_backups(svc)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except DriveError as e:
        log(f"ERROR: {e}")
        sys.exit(1)
    except Exception as e:  # noqa: BLE001
        log(f"ERROR: {e}")
        sys.exit(1)
