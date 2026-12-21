// caishen-zhilu-proxy: 网页版反代 GitHub Pages + /api/* 账号接口（2026-12-13 4.0，4.1 头像同步，4.12 模拟交易云同步）
// 账号数据存 D1（绑定 DB）：密码/同步码 PBKDF2 加盐哈希，token 只存哈希。
const ITER = 100000;
const SYNC_ALPHABET = 'ABCDEFGHJKMNPQRSTUVWXYZ23456789';
const USERNAME_RE = /^[A-Za-z0-9_\u4e00-\u9fff]{3,20}$/;

function hex(buf) { return [...new Uint8Array(buf)].map(b => b.toString(16).padStart(2, '0')).join(''); }
function unhex(s) { const a = new Uint8Array(s.length / 2); for (let i = 0; i < a.length; i++) a[i] = parseInt(s.substr(i * 2, 2), 16); return a; }
async function pbkdf2(secret, salt) {
  const key = await crypto.subtle.importKey('raw', new TextEncoder().encode(secret), 'PBKDF2', false, ['deriveBits']);
  return hex(await crypto.subtle.deriveBits({ name: 'PBKDF2', hash: 'SHA-256', salt, iterations: ITER }, key, 256));
}
async function hashSecret(secret) {
  const salt = crypto.getRandomValues(new Uint8Array(16));
  return `pbkdf2$${ITER}$${hex(salt)}$${await pbkdf2(secret, salt)}`;
}
async function verifySecret(secret, stored) {
  try {
    const parts = String(stored).split('$');
    const dk = await pbkdf2(secret, unhex(parts[2]));
    let diff = dk.length ^ parts[3].length;
    for (let i = 0; i < Math.min(dk.length, parts[3].length); i++) diff |= dk.charCodeAt(i) ^ parts[3].charCodeAt(i);
    return diff === 0;
  } catch (e) { return false; }
}
async function sha256hex(s) { return hex(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(s))); }
function makeSyncCode() {
  const a = crypto.getRandomValues(new Uint8Array(16));
  const raw = [...a].map(b => SYNC_ALPHABET[b % SYNC_ALPHABET.length]).join('');
  return raw.replace(/(.{4})(?=.)/g, '$1-');
}
function normSync(c) { return String(c || '').replace(/[^A-Za-z0-9]/g, '').toUpperCase(); }
function makeToken() {
  const a = crypto.getRandomValues(new Uint8Array(32));
  return btoa(String.fromCharCode(...a)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}
function jsonResp(code, obj) {
  return new Response(JSON.stringify(obj), { status: code, headers: {
    'Content-Type': 'application/json; charset=utf-8',
    'Access-Control-Allow-Origin': '*', 'Cache-Control': 'no-store' } });
}
function err(code, msg) { return jsonResp(code, { ok: false, error: msg }); }
function cleanWatch(w) {
  if (!Array.isArray(w)) return null;
  const out = [], seen = new Set();
  for (const e of w.slice(0, 500)) {
    if (!e || typeof e !== 'object') continue;
    const c = String(e.c || '');
    if (!/^\d{6}$/.test(c) || seen.has(c)) continue;
    seen.add(c); out.push({ c, n: String(e.n || c).slice(0, 20) });
  }
  return out;
}

function cleanTrade(tr) {
  if (tr === undefined) return undefined; // 旧客户端不传：保留云端原值
  if (!tr || typeof tr !== 'object' || Array.isArray(tr)) return null;
  if (typeof tr.cash !== 'number' || !isFinite(tr.cash)) return null;
  if (!tr.positions || typeof tr.positions !== 'object' || Array.isArray(tr.positions)) return null;
  if (!Array.isArray(tr.trades) || tr.trades.length > 5000) return null;
  if (tr.equity !== undefined && !Array.isArray(tr.equity)) return null;
  const s = JSON.stringify(tr);
  if (s.length > 262144) return null;
  return JSON.parse(s);
}
function tradeOf(rec) {
  try { return rec && rec.trade_json ? JSON.parse(rec.trade_json) : null; }
  catch (e) { return null; }
}

let tablesReady = false;
async function ensureTables(DB) {
  if (tablesReady) return;
  await DB.batch([
    DB.prepare(`CREATE TABLE IF NOT EXISTS users(
      username TEXT NOT NULL, username_lower TEXT PRIMARY KEY,
      pw_hash TEXT NOT NULL, sync_hash TEXT NOT NULL,
      watch_json TEXT NOT NULL DEFAULT '[]', settings_json TEXT NOT NULL DEFAULT '{}',
      trade_json TEXT NOT NULL DEFAULT 'null',
      updated_at INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL)`),
    DB.prepare(`CREATE TABLE IF NOT EXISTS tokens(
      token_hash TEXT PRIMARY KEY, username_lower TEXT NOT NULL, expires_at INTEGER NOT NULL)`),
    DB.prepare(`CREATE TABLE IF NOT EXISTS fails(
      k TEXT PRIMARY KEY, count INTEGER NOT NULL DEFAULT 0, locked_until INTEGER NOT NULL DEFAULT 0)`)
  ]);
  try { await DB.prepare("ALTER TABLE users ADD COLUMN trade_json TEXT NOT NULL DEFAULT 'null'").run(); }
  catch (e) { /* 列已存在 */ }
  tablesReady = true;
}

async function handleApi(request, env, url) {
  const route = url.pathname;
  if (request.method === 'OPTIONS') {
    return new Response(null, { status: 204, headers: {
      'Access-Control-Allow-Origin': '*',
      'Access-Control-Allow-Headers': 'Authorization, Content-Type',
      'Access-Control-Allow-Methods': 'GET, POST, OPTIONS' } });
  }
  let data = {};
  try { data = await request.json(); if (!data || typeof data !== 'object') data = {}; }
  catch (e) { return err(400, '请求格式不对'); }
  const ip = request.headers.get('CF-Connecting-IP') || 'unknown';
  const auth = request.headers.get('Authorization') || '';
  const token = auth.toLowerCase().startsWith('bearer ') ? auth.slice(7).trim() : '';
  const DB = env.DB;
  await ensureTables(DB);

  async function rateWait(uname) {
    const v = await DB.prepare('SELECT locked_until FROM fails WHERE k=?')
      .bind(`${ip}:${uname}`).first();
    if (v && v.locked_until > Date.now()) return Math.ceil((v.locked_until - Date.now()) / 1000);
    return 0;
  }
  async function noteFail(uname) {
    const k = `${ip}:${uname}`;
    const v = await DB.prepare('SELECT count FROM fails WHERE k=?').bind(k).first();
    let count = (v ? v.count : 0) + 1, locked = 0;
    if (count >= 5) { locked = Date.now() + 600000; count = 0; }
    await DB.prepare('INSERT INTO fails(k,count,locked_until) VALUES(?,?,?) ' +
      'ON CONFLICT(k) DO UPDATE SET count=excluded.count, locked_until=excluded.locked_until')
      .bind(k, count, locked).run();
  }
  async function issueToken(uname) {
    const tok = makeToken();
    await DB.prepare('INSERT INTO tokens(token_hash,username_lower,expires_at) VALUES(?,?,?)')
      .bind(await sha256hex(tok), uname, Date.now() + 180 * 86400000).run();
    return tok;
  }
  function userRow(uname) {
    return DB.prepare('SELECT * FROM users WHERE username_lower=?').bind(uname).first();
  }

  if (route === '/api/register' || route === '/api/login' || route === '/api/recover') {
    const username = String(data.username || '').trim();
    const uname = username.toLowerCase();
    const wait = await rateWait(uname);
    if (wait) return err(429, `试错太多次，${Math.floor(wait / 60) + 1} 分钟后再试`);
    if (route === '/api/register') {
      const password = String(data.password || '');
      if (!USERNAME_RE.test(username)) return err(400, '用户名要 3-20 位，只能用汉字、字母、数字和下划线');
      if (password.length < 6 || password.length > 64) return err(400, '密码至少 6 位');
      if (await userRow(uname)) return err(409, '这个用户名已被注册，换一个或直接登录');
      const syncCode = makeSyncCode();
      try {
        await DB.prepare('INSERT INTO users(username,username_lower,pw_hash,sync_hash,created_at) VALUES(?,?,?,?,?)')
          .bind(username, uname, await hashSecret(password),
                await hashSecret(normSync(syncCode)), Date.now()).run();
      } catch (e) { return err(409, '这个用户名已被注册，换一个或直接登录'); }
      return jsonResp(200, { ok: true, username, token: await issueToken(uname),
                             sync_code: syncCode, watch: [], settings: {}, trade: null });
    }
    const rec = await userRow(uname);
    if (route === '/api/login') {
      if (!rec || !(await verifySecret(String(data.password || ''), rec.pw_hash))) {
        await noteFail(uname); return err(401, '用户名或密码不对');
      }
      await DB.prepare('DELETE FROM fails WHERE k=?').bind(`${ip}:${uname}`).run();
      return jsonResp(200, { ok: true, username: rec.username, token: await issueToken(uname),
                             watch: JSON.parse(rec.watch_json), settings: JSON.parse(rec.settings_json),
                             trade: tradeOf(rec) });
    }
    const newPassword = String(data.new_password || '');
    if (newPassword.length < 6 || newPassword.length > 64) return err(400, '新密码至少 6 位');
    if (!rec || !(await verifySecret(normSync(data.sync_code), rec.sync_hash))) {
      await noteFail(uname); return err(401, '用户名或同步码不对');
    }
    await DB.prepare('DELETE FROM fails WHERE k=?').bind(`${ip}:${uname}`).run();
    await DB.prepare('UPDATE users SET pw_hash=? WHERE username_lower=?')
      .bind(await hashSecret(newPassword), uname).run();
    await DB.prepare('DELETE FROM tokens WHERE username_lower=?').bind(uname).run();
    return jsonResp(200, { ok: true, username: rec.username, token: await issueToken(uname),
                           watch: JSON.parse(rec.watch_json), settings: JSON.parse(rec.settings_json),
                             trade: tradeOf(rec) });
  }

  // 以下接口都要登录
  const tokRow = token ? await DB.prepare(
    'SELECT username_lower FROM tokens WHERE token_hash=? AND expires_at>?')
    .bind(await sha256hex(token), Date.now()).first() : null;
  if (!tokRow) return err(401, '登录已过期，请重新登录');
  const uname = tokRow.username_lower;
  const rec = await userRow(uname);
  if (!rec) return err(401, '登录已过期，请重新登录');
  if (route === '/api/logout') {
    await DB.prepare('DELETE FROM tokens WHERE token_hash=?').bind(await sha256hex(token)).run();
    return jsonResp(200, { ok: true });
  }
  if (route === '/api/sync_get') {
    return jsonResp(200, { ok: true, username: rec.username, watch: JSON.parse(rec.watch_json),
                           settings: JSON.parse(rec.settings_json), trade: tradeOf(rec),
                           updated_at: rec.updated_at });
  }
  if (route === '/api/sync_put') {
    const watch = cleanWatch(data.watch);
    let settings = (data.settings && typeof data.settings === 'object' &&
                      JSON.stringify(data.settings).length <= 98304) ? data.settings : null;
    if (settings && settings.avatar !== undefined) {
      const av = settings.avatar;
      const okAvatar = av === '' || /^preset:[0-7]$/.test(av) ||
        (typeof av === 'string' && av.startsWith('data:image/jpeg;base64,') && av.length <= 65536);
      if (!okAvatar) settings = null;
    }
    const trade = cleanTrade(data.trade);
    if (!watch || !settings || trade === null) return err(400, '同步数据格式不对');
    const now = Date.now();
    if (trade === undefined) {
      await DB.prepare('UPDATE users SET watch_json=?,settings_json=?,updated_at=? WHERE username_lower=?')
        .bind(JSON.stringify(watch), JSON.stringify(settings), now, uname).run();
    } else {
      await DB.prepare('UPDATE users SET watch_json=?,settings_json=?,trade_json=?,updated_at=? WHERE username_lower=?')
        .bind(JSON.stringify(watch), JSON.stringify(settings), JSON.stringify(trade), now, uname).run();
    }
    return jsonResp(200, { ok: true, updated_at: now });
  }
  if (route === '/api/change_password') {
    const nw = String(data.new_password || '');
    if (nw.length < 6 || nw.length > 64) return err(400, '新密码至少 6 位');
    if (!(await verifySecret(String(data.old_password || ''), rec.pw_hash))) {
      await noteFail(uname); return err(401, '原密码不对');
    }
    await DB.prepare('UPDATE users SET pw_hash=? WHERE username_lower=?')
      .bind(await hashSecret(nw), uname).run();
    await DB.prepare('DELETE FROM tokens WHERE username_lower=? AND token_hash<>?')
      .bind(uname, await sha256hex(token)).run();
    return jsonResp(200, { ok: true });
  }
  if (route === '/api/regen_sync') {
    if (!(await verifySecret(String(data.password || ''), rec.pw_hash))) {
      await noteFail(uname); return err(401, '密码不对');
    }
    const syncCode = makeSyncCode();
    await DB.prepare('UPDATE users SET sync_hash=? WHERE username_lower=?')
      .bind(await hashSecret(normSync(syncCode)), uname).run();
    return jsonResp(200, { ok: true, sync_code: syncCode });
  }
  return err(404, '接口不存在');
}

export default { async fetch(request, env) {
  const url = new URL(request.url);
  if (url.pathname.startsWith('/api/')) return handleApi(request, env, url);
  const exe = /^\/releases\/caishen-zhilu-v(\d+(?:\.\d+)*)\.exe$/.exec(url.pathname);
  if (exe) return Response.redirect(
    'https://github.com/yg0082/caishen-zhilu/releases/download/v' + exe[1] +
    '/caishen-zhilu-v' + exe[1] + '.exe', 302);
  const origin = 'https://yg0082.github.io/caishen-zhilu' + url.pathname + url.search;
  const resp = await fetch(origin, { headers: { 'User-Agent': 'caishen-zhilu-proxy' }, cf: { cacheTtl: 60, cacheEverything: true } });
  const h = new Headers(resp.headers); h.set('Cache-Control', 'public, max-age=60');
  return new Response(resp.body, { status: resp.status, headers: h });
} };

