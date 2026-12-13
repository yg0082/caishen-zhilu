'use strict';

const { app, BrowserWindow, Menu, shell } = require('electron');
const fs = require('fs');
const path = require('path');

const HOME_URL = 'https://caishen.yanggang.eu.org/?desktop=1';
const HOME_ORIGIN = 'https://caishen.yanggang.eu.org';
const LOAD_TIMEOUT_MS = 30000;

let mainWindow = null;
let loadTimer = null;

// 单实例：第二次启动只把已有窗口带到前面
if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (mainWindow) {
      if (mainWindow.isMinimized()) mainWindow.restore();
      mainWindow.show();
      mainWindow.focus();
    }
  });
  app.whenReady().then(createWindow);
}

app.on('window-all-closed', () => {
  app.quit();
});

// ---- 窗口大小/位置记忆 ----
function stateFile() {
  return path.join(app.getPath('userData'), 'window-state.json');
}

function loadWindowState() {
  try {
    const s = JSON.parse(fs.readFileSync(stateFile(), 'utf8'));
    if (Number.isFinite(s.width) && Number.isFinite(s.height)) return s;
  } catch (_) { /* 首次启动或文件损坏，用默认尺寸 */ }
  return { width: 1280, height: 860 };
}

function saveWindowState() {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  try {
    const b = mainWindow.getBounds();
    fs.writeFileSync(stateFile(), JSON.stringify({
      width: b.width, height: b.height, x: b.x, y: b.y,
      maximized: mainWindow.isMaximized(),
    }));
  } catch (_) { /* 记不住也不影响使用 */ }
}

// ---- 加载线上页面，失败/超时切本地兜底页 ----
function clearLoadTimer() {
  if (loadTimer) { clearTimeout(loadTimer); loadTimer = null; }
}

function showOffline(reason) {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  clearLoadTimer();
  const url = mainWindow.webContents.getURL();
  if (url.startsWith('file://')) return; // 已在兜底页，避免循环
  mainWindow.loadFile(path.join(__dirname, 'offline.html'), {
    query: { reason: String(reason || '') },
  }).catch(() => {});
}

function loadHome() {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  clearLoadTimer();
  // 服务器无响应时不白屏干等：超时切兜底页，可重试
  loadTimer = setTimeout(() => showOffline('连接超时'), LOAD_TIMEOUT_MS);
  mainWindow.loadURL(HOME_URL).catch(() => { /* did-fail-load 里处理 */ });
}

function isHomeOrigin(url) {
  try { return new URL(url).origin === HOME_ORIGIN; } catch (_) { return false; }
}

function createWindow() {
  const state = loadWindowState();
  mainWindow = new BrowserWindow({
    width: state.width,
    height: state.height,
    x: state.x,
    y: state.y,
    minWidth: 900,
    minHeight: 600,
    title: '财神指路',
    backgroundColor: '#121212',
    autoHideMenuBar: false,
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });
  if (state.maximized) mainWindow.maximize();

  // 标题固定为「财神指路」，不被页面标题覆盖
  mainWindow.on('page-title-updated', (e) => e.preventDefault());

  let saveTimer = null;
  const scheduleSave = () => {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(saveWindowState, 500);
  };
  mainWindow.on('resize', scheduleSave);
  mainWindow.on('move', scheduleSave);
  mainWindow.on('close', saveWindowState);
  mainWindow.on('closed', () => { mainWindow = null; });

  const wc = mainWindow.webContents;

  wc.on('did-finish-load', () => {
    if (isHomeOrigin(wc.getURL())) clearLoadTimer();
  });

  wc.on('did-fail-load', (_e, errorCode, errorDescription, validatedURL, isMainFrame) => {
    if (!isMainFrame) return;
    if (errorCode === -3) return; // ERR_ABORTED，用户主动中断/跳转
    if (validatedURL && validatedURL.startsWith('file://')) return;
    showOffline(errorDescription || ('错误代码 ' + errorCode));
  });

  // 站内导航放行；外链交给系统浏览器，不在壳里打开
  wc.on('will-navigate', (e, url) => {
    if (url.startsWith('file://') || isHomeOrigin(url)) return;
    e.preventDefault();
    if (/^https?:\/\//i.test(url)) shell.openExternal(url);
  });

  // window.open：站内在当前窗口打开，外链走系统浏览器
  wc.setWindowOpenHandler(({ url }) => {
    if (isHomeOrigin(url)) {
      mainWindow.loadURL(url).catch(() => {});
    } else if (/^https?:\/\//i.test(url)) {
      shell.openExternal(url);
    }
    return { action: 'deny' };
  });

  buildMenu();
  loadHome();
}

function buildMenu() {
  const template = [
    {
      label: '文件',
      submenu: [
        { label: '重新加载', accelerator: 'CmdOrCtrl+R', click: () => loadHome() },
        { type: 'separator' },
        { label: '退出', accelerator: 'Alt+F4', click: () => app.quit() },
      ],
    },
    {
      label: '视图',
      submenu: [
        { label: '放大', accelerator: 'CmdOrCtrl+=', role: 'zoomIn' },
        { label: '缩小', accelerator: 'CmdOrCtrl+-', role: 'zoomOut' },
        { label: '恢复默认大小', accelerator: 'CmdOrCtrl+0', role: 'resetZoom' },
        { type: 'separator' },
        { label: '全屏', accelerator: 'F11', role: 'togglefullscreen' },
      ],
    },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}
