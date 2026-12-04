# 数据流（DATAFLOW）

## 全图

```
东财 / AKShare（日线、资金流、龙虎榜、两融、开盘量、解禁、大宗、股东、公告、ETF）
        │  每日 17:51 管线 run_daily_live_v5.py（本地）
        ▼
data/space_update_YYYYMMDD.json      data/board_data_YYYYMMDD.json
data/hold_tracking_YYYYMMDD.json     data/live_accuracy.csv
        │                                   │
        ├───────── 空间更新（artifact.edit） ─┤
        │                                   │
        └─ tools/build_app_data.py ──────────┘
                        │
                        ▼
              github-app/data/{app-data.js, latest.json, YYYYMMDD.json}
                        │  推送到 GitHub（DEPLOY.md 第 2 步）
                        ▼
              index.html（GitHub Pages）—— APP 网页版
```

## 模型流（与数据流并行）

```
ssbox（Nodaroo）每天 03:00（服务器时间）自动重训
        │  scheduler_app_ssbox.py（状态文件防重复，重启不重训）
        │  训练数据：冻结 memmap（5.9GB，常驻）+ 增量 parquet（每天 22:00 本地上传到 Drive）
        ▼
data/live_model/ 三件套（model_alpha158.txt / calibrator_alpha158.pkl / meta_alpha158.json）
        │  deliver_model_github.py（PAT 在 /home/container/.github_token）
        ▼
本仓库 models/live/（+ manifest.json，含 sha256 / trained_at / cutoff）
        │
        ▼
本地 check_new_model.py（每天 22:00 增量上传后顺带检查；也跑在每日管线前）
  校验 sha256、375 特征、400 棵树、校准器可用 → 备份旧三件套 → 原子换入
        │
        ▼
本地 data/live_model/ → 每日打分 → 上面的数据流
```

## 关键规则（APP_RULES.md 里的硬规矩，APP 端同样遵守）

- 每天 21:00 前数据要拉完、跑完、更新空间与 APP 数据。
- 开盘量只在 10:00–20:55 拉，事后补不回来；缺失部分每 30 分钟重试，
  拉完立即跑模型、更新空间。
- 前 30 / 前 5 排除当日涨停的（只留能买得进去的）；模型 live_picks 不过滤。
- 持仓跟踪：5 个席位，跟到卖出信号为止，无天数上限；卖出当晚从候选池补进。
- 价格标签只用 买入价 / 实时价 / 收盘价，不用“现价”；
  信号标签写明日期+时间（没记下时间就只写日期，不编）。
- 准确率只报实盘结算（原口径在前），回测数只作参照，不许虚报。
- 训练数据永久保留：ssbox 上的 memmap 与增量、Drive 里的 31 个分片（5.9GB）
  都是备份，万一 ssbox 被回收可直接下回来，不用从本地重传。
