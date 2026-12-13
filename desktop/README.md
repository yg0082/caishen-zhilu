# 财神指路 Windows 电脑版（桌面壳）

Electron 壳，打开加载线上网页版 `https://caishen.yanggang.eu.org/?desktop=1`
（`desktop=1` 标记供页面隐藏下载入口）。断网/加载失败/30 秒超时显示本地兜底页，可重试。
单实例、记住窗口大小、外链走系统浏览器、标题固定「财神指路」。

## 构建（Linux 上交叉打包 Windows NSIS）

```bash
python3 build/make_icon.py     # 按安卓 adaptive-icon 矢量原图重绘 build/icon.ico
npm install
npm run dist:win               # = node build/patch-nsis.js && electron-builder --win nsis --x64
# 产物: dist/caishen-zhilu-v4.1.exe
```

- 版本 4.1（package.json 4.1.0），appId `com.yg0082.caishenzhilu`（与安卓版一致）
- NSIS 辅助安装（可选安装目录）、桌面 + 开始菜单快捷方式、带卸载程序
- 未做代码签名：Windows SmartScreen 可能提示「未知发布者」，点「仍要运行」即可
- `signAndEditExecutable: false`（Linux 无 wine/rcedit）；exe 图标与版本信息由
  `build/afterPack.js` 用纯 JS 的 resedit 写入
- electron-builder 在 Linux 上默认用 wine 提取 NSIS 卸载器（仅为签名）；
  本机无 wine 且其 wine toolset 跑不起来，`build/patch-nsis.js` 改走 builder
  自带的纯 JS UninstallerReader（幂等补丁，npm install 后由 dist:win 自动执行）
- `node_modules/`、`dist/` 不进任何仓库（见 .gitignore）
