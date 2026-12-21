# 财神指路

网页版：https://caishen.yanggang.eu.org/

下载（4.13）：
- 手机APP（安卓）：https://github.com/yg0082/caishen-zhilu/releases/download/v4.13/caishen-zhilu-v4.13.apk
- 电脑版（Windows）：https://github.com/yg0082/caishen-zhilu/releases/download/v4.13/caishen-zhilu-v4.13.exe

下载（4.5）：
- 手机APP（安卓）：https://github.com/yg0082/caishen-zhilu/releases/download/v4.5/caishen-zhilu-v4.5.apk
- 电脑版（Windows）：https://github.com/yg0082/caishen-zhilu/releases/download/v4.5/caishen-zhilu-v4.5.exe

下载（4.4）：
- 手机APP（安卓）：https://github.com/yg0082/caishen-zhilu/releases/download/v4.4/caishen-zhilu-v4.4.apk
- 电脑版（Windows）：https://github.com/yg0082/caishen-zhilu/releases/download/v4.4/caishen-zhilu-v4.4.exe

下载（4.3）：
- 手机APP（安卓）：https://github.com/yg0082/caishen-zhilu/releases/download/v4.3/caishen-zhilu-v4.3.apk
- 电脑版（Windows）：https://github.com/yg0082/caishen-zhilu/releases/download/v4.3/caishen-zhilu-v4.3.exe

财神指路由
Alpha158 ranker（379 特征，LightGBM rank_xendcg）实盘模型 + 网页版 电脑版 APP组成

全量训练 在 Altare 上训跑，**每天凌晨 3 点自动重训**；增量训练在联通云每天 23:00 自动重训；
模型三件套发布到 `models/live/`，本地每日管线自动下载、校验、换新，
打分与各平台 更新全程自动，不需要人工操作。

## 闭环

```
Altare 全量训练（每天 03:00）
联通云  增量训练（每天 23:00）
  → 推送三件套到 models/live/（+ manifest.json）
  → 本地管线 check_new_model.py 自动下载、校验、换入 live_model/
  → 每日打分出明日名单 → tools/build_app_data.py 生成 data/
  → index.html（GitHub Pages）+ 财神指路各平台 同步更新
```

## 目录

- `index.html` — APP 网页（GitHub Pages 直接发布）：
  内嵌最新一期快照作回退，`data/app-data.js` 每天更新后自动接管显示。
- `data/` — 每日生成的 APP 数据（`app-data.js`、`latest.json`、`YYYYMMDD.json`）。
  生成器：`tools/build_app_data.py`。详见 `data/README.md`。
- `models/live/` — 当前实盘模型三件套 + `manifest.json`
  （`model_alpha158.txt`、`calibrator_alpha158.pkl`、`meta_alpha158.json`）。
  只有最新一份进 git；旧模型存在本地备份，
  不进仓库（每份 10MB+，全留会把仓库撑大）。
- `pipeline/` — GitHub Actions 每日管线脚本；`pipeline-data/` — 管线数据。
- `tools/` — 本地工具：`build_app_data.py`（生成 APP 数据）、
  `adapt_index.py`（空间导出 → index.html 的一次性改造脚本）。
- `docs/` — `DATAFLOW.md`（数据流全图）。
- `.gitignore` — 凭证、状态、日志绝不进仓库。

## 模型卡片

- 特征：379 列（39 个基础特征 + 336 列 Alpha158 因子/Rank + 4 列股东户数）
- 目标：次日开盘 → 收盘涨幅 ≥ 1%（label_oc）
- 超参数：rank_xendcg，lr 0.05，400 棵，63 叶，label_gain [0,1,3,7]，seed 42
- 校准：Platt（拟合在验证 fold 15 样本外分数上）
- 验证（v6_holders 样本外）：原口径 41.26%、主口径 45.71%、
  2026 年主口径 47.53%
- 实盘结算（最新 2026-12-11，10 笔）：原口径 40%、主口径 30%
  （样本还小，只看趋势，不看单日）

## 准确率口径

- **主口径**：开盘买、收盘看，次日涨 ≥1% 算命中。
- **原口径**：收盘到收盘，次日涨 ≥1% 算命中。
- 汇报永远原口径在前。1% 是底线，2% 是数据支持的上限。

## 部署与发布

见 `DEPLOY.md`：建仓库、推送、PAT、GitHub Pages 开通、以后发 各平台安装版的路线。
 
免责声明： 本模型只做数据推演，不构成实际投资指导，如使用本项目遇经济损失，概与本项目无关，请慎重，特此声明。
