# data/ — APP 每日数据

## 文件

- `app-data.js` — 页面直接引用的数据（`index.html` 里
  `<script src="data/app-data.js">`）。内容是
  `window.APP_DATA = {...}` + 六个数据变量
  （`window.CANDIDATES` / `PRICES0` / `INST0` / `CHARTS` / `PICKS` / `TRACK`），
  与 `index.html` 里内嵌的 2026-12-04 快照同格式。
- `latest.json` — 与 `app-data.js` 相同内容的 JSON（给脚本、调试用）。
- `YYYYMMDD.json` — 当日快照存档（与 `latest.json` 同内容，文件名带日期）。

## 生成

```bash
cd ~/workspace/a-share-model
venv/bin/python github-app/tools/build_app_data.py [--date YYYYMMDD] [--out DIR]
```

默认取最新一日（`space_update_*.json` 里日期最大的），输出到 `github-app/data/`。
每日管线跑完、空间更新后，由人工或管线调用一次即可（后续可并进每日管线自动跑）。

输入（本地管线产物，`~/workspace/a-share-model/data/`）：

- `space_update_YYYYMMDD.json` — 前 30、前 5、近 24 日 K 线与指标、模型备注
- `board_data_YYYYMMDD.json` — 候选榜（含综合分、原始指标）
- `hold_tracking_YYYYMMDD.json` — 在跟/已卖出持仓、信号、信号变化
- `live_accuracy.csv` — 实盘结算准确率（最新已结算一行）

## 字段

- `date` / `date_md` / `date_zh` — 数据日期（`20261204` / `12 月 4 日` / `2026 年 12 月 4 日`）
- `universe` — 扫描范围（只数）
- `candidates` — 前 30（name/code/comp/six/flow/ret）
- `prices0` — `{code: [收盘价, 当日涨跌幅%]}`（前 5 只才有涨跌幅，其余为 null）
- `inst0` — `{code: 0/1}`（是否上龙虎榜）
- `charts` — 行式 K 线 `{code: [{d,o,h,l,c,sw,kp,en,ex,nf,zl}]}`，近 24 个交易日
- `picks` — 前 5（cand/why/scores/ma/macd/bbi/lhb/lu）
- `track` — `{code: {entry, base}}`（在跟持仓的买入价/当前价）
- `hold_active_html` / `hold_exited_html` — 持仓卡片 HTML（更新器直接插入页面）
- `hold_summary` — `{active, hold, watch, sell}`（汇总 pills 用）
- `accuracy_live` — 实盘结算 `{signal_date, settle_date, n, old, oc, base_old, base_oc}`
- `accuracy_backtest` — v3 回测常量 `{oc: 37.89, old: 31.99, n: 322}`
- `max_prob` — 候选池最高模型概率；`model_status` — 模型状态短语；
  `model_note` — 模型备注全文

## 已验证的保真度（2026-12-04）

生成器输出与空间内嵌的 2026-12-04 快照逐项比对过：

- `CANDIDATES` / `PRICES0` / `INST0` / `CHARTS` / `TRACK`：**完全一致**
- `PICKS`：全部字段一致，`why` 文本 5/5 一字不差
- 持仓卡片（在跟 5 张）：**完全一致**
- 持仓卡片（已卖出 7 张）：除下面两处已知的装饰性差异外完全一致

## 已知的装饰性差异（数值全部一致，只影响字形）

1. **已卖出卡片的减号**：空间里 12-02/12-03 退出的 4 张卡用 ASCII `-`
   （旧版格式），12-04 退出的 3 张与在跟卡片用 U+2212 `−`（当前格式）。
   生成器统一用当前格式 U+2212。数值相同。
2. **已卖出卡片的信号时间**：空间里 12-03 退出的 3 张卡写着
   `12 月 3 日 20:17 信号`，这个时间不在管线 JSON 里（只有日期），
   生成器按用户规矩只写日期、不编时间，显示为 `12 月 3 日信号`。
   管线以后若把信号时间写进 JSON，生成器会直接用上。
