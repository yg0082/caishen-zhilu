# models/

- `live/` — 当前实盘模型三件套 + `manifest.json`（本地自动换新的唯一依据）。
  - `model_alpha158.txt` — LightGBM ranker（400 棵，375 特征），约 10MB
  - `calibrator_alpha158.pkl` — Platt 校准器
  - `meta_alpha158.json` — 训练元数据（cutoff、trained_at、n_features 等）
  - `manifest.json` — trained_at、cutoff、三件套的 sha256
- 只有最新一份进 git。旧模型不进仓库：
  本地换新时备份在 `data/live_model/backup_<时间戳>/`（最近 3 份），
  ssbox 上一份在 `data/live_model_prev/`。
  每天一份、每份 10MB+，全留会把仓库撑大。

## 交付流（ssbox → 这里）

1. ssbox 调度器每天 03:00（服务器时间）重训一次，训完三件套在
   `/home/container/data/live_model/`。
2. `deliver_model_github.py` 用 PAT（`/home/container/.github_token`，
   细粒度、只给本仓库 Contents 读写）调 GitHub Contents API，
   把三件套 + 新 `manifest.json` 推到 `models/live/`。
   没 PAT 时退到 catbox 匿名上传，须人工取回——PAT 没放好之前就是这个状态。
3. 本地 `check_new_model.py`（每天 22:00 增量上传后顺带检查，
   每日管线跑之前也检查）：校验 sha256、375 特征、400 棵树、
   校准器可用 → 备份旧三件套 → 原子换入 `data/live_model/`。
   仓库里还没东西（`manifest.json` 的 status 是 pending）时保持现状，正常退出。

## 当前状态

`manifest.json` 还是占位（status: pending，trained_at 为空）：
ssbox 上 2026-12-04 晚已训出一份三件套，但面板下载不可靠、
PAT 还没放，第一次自动交付还没跑通。PAT 放好后，
下一次 03:00 训练完成即自动交付，这里会出现第一份正式模型。
