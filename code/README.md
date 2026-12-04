# code/ — ssbox 端脚本镜像

这里是 ssbox 上跑的训练/调度/交付脚本的**镜像**（与本地工程
`~/workspace/a-share-model/` 里的同名文件一致），供查阅与灾备。
**不要直接改这里的文件**——改本地工程里的原版，确认无误后再同步过来。

## 文件

- `scheduler_app_ssbox.py` — 常驻调度器：每小时检查一次，每天 03:00
  （服务器时间）训一次；状态文件记上次训练完成时间，重启不重训；
  单实例锁；训练失败自动备份恢复；交付失败每小时重试。
- `bootstrap_app_ssbox_v2.py` — 完整训练流程：memmap 已在就跳过全量下载，
  只下增量；冷启动才从 Drive 下 31 个分片；无增量数据时不训练直接退出。
- `train_live_alpha158_v2.py` — 冻结 memmap + 增量 parquet 训练，
  与 v1 相同超参数；meta 里加 `managed_by=ssbox`。
- `deliver_model_github.py` — 把三件套推到本仓库 `models/live/`：
  先读 PAT（`/home/container/.github_token`），调 GitHub Contents API；
  无 PAT 时退到 catbox 匿名上传（须人工取回，不推荐）。
- `app_ssbox.py` — 面板上的启动入口（`/home/container/app.py`）：
  从 Drive 下调度器并启动。部署时把这个文件改名成 `app.py` 传上去。
- `ssbox_config.example.json` — 配置模板。真实值只在 ssbox 的
  `/home/container/ssbox_config.json` 里，**不要把真实值贴进仓库**。

## 部署方式（loader 模式）

面板上只放 `app.py`（即 `app_ssbox.py`）+ `ssbox_config.json`；
调度器、bootstrap、训练脚本、交付脚本都在 Google Drive 上，
`app.py` 启动时下载。改脚本不用重新传面板文件，
改 Drive 上的文件、重启服务器即可。

完整设计见本地工程 `ssbox_10day_retrain.md`
（文件名沿用 10 天时代，内容已是每日重训版）与 `APP_RULES.md` §13–18。
