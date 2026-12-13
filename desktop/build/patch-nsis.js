'use strict';

// electron-builder 26 在 Linux 上默认用 wine 运行 NSIS 桩程序来提取卸载器
// （仅为给卸载器签名；我们不签名）。本机无 wine 且其 wine toolset 无法运行，
// 改走 builder 自带的纯 JS UninstallerReader 路径（原本只在 macOS Catalina 启用）。
// 幂等：重复运行无副作用。npm install 后、electron-builder 前执行。
const fs = require('fs');
const path = require('path');

const target = path.join(__dirname, '..', 'node_modules', 'app-builder-lib',
  'out', 'targets', 'nsis', 'NsisTarget.js');
const needle = 'if ((0, macosVersion_1.isMacOsCatalina)()) {';
const patched = 'if (true) { // patched by build/patch-nsis.js: UninstallerReader, no wine';

let src = fs.readFileSync(target, 'utf8');
if (src.includes(patched)) {
  console.log('[patch-nsis] already patched');
} else if (src.includes(needle)) {
  fs.writeFileSync(target, src.replace(needle, patched));
  console.log('[patch-nsis] NsisTarget.js patched (wine -> UninstallerReader)');
} else {
  console.error('[patch-nsis] pattern not found, electron-builder internals changed; aborting');
  process.exit(1);
}
