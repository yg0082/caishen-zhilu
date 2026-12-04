# tools/ — 本地工具

## build_app_data.py — 生成 APP 每日数据

```bash
cd ~/workspace/a-share-model
venv/bin/python github-app/tools/build_app_data.py [--date YYYYMMDD] [--out DIR]
```

读管线产物（`data/space_update_*.json`、`board_data_*.json`、
`hold_tracking_*.json`、`live_accuracy.csv`），生成 `data/app-data.js`、
`data/latest.json`、`data/YYYYMMDD.json`。

关键逻辑（都已对照 2026-12-04 空间快照验证过）：

- 候选榜：取 board_data 前 30，`flow` 为主力资金净流向 %（保留 1 位，
  整数时不带 `.0`）；`ret` 只留前 5 只的当日涨跌幅，其余 null。
- K 线：管线柱状 charts → 行式 `{d,o,h,l,c,sw,kp,en,ex,nf,zl}`，
  `d` 为 MM-DD，`kp` 保留 2 位，`nf` = mnet×100 保留 1 位（None 透传），
  `zl` = 1 当且仅当 `kp > 0`（2026-12-04 全 24 天核对无误）。
- 优选推荐 `why`：按空间模板逐字生成（含六剑亮红数、主力资金流向、
  龙虎榜、14 日涨停数、三多头、控盘度、24 日涨幅、模型概率与 0.55 线）。
- 持仓卡片：按空间 HTML 逐字生成（含信号变化徽标、补进标记、
  卖出原因、累计涨幅；负数用 U+2212，见 `data/README.md` 的差异说明）。
- 准确率：实盘结算取 `live_accuracy.csv` 最新已结算行；
  回测数是 v3 常量（37.89 / 31.99，322 笔），模型重新验证后手动改。

## adapt_index.py — 空间导出 → index.html（一次性改造）

```bash
cd ~/workspace/a-share-model
venv/bin/python github-app/tools/adapt_index.py [--export PATH] [--out PATH]
```

默认输入为空间导出的
`~/workspace/your_files/agu-jue-ce-da-mo-xing-ke-shi-hua/agu-jue-ce-da-mo-xing-ke-shi-hua.html`，
输出 `github-app/index.html`。改造内容见脚本头注释。
空间重新导出后，重新跑一次即可（会覆盖 `index.html`，不碰 `data/`）。

注意：脚本里的 `EMBEDDED_DATE`（当前 `2026-12-04`）要与导出那天的
空间快照日期一致；空间改版导出后，改这个值再跑。
