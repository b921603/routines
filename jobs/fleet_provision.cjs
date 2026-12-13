'use strict';
/**
 * fleet_provision.cjs — 艦隊帳號擴編工具（Stage #3 Q6）
 *
 * 支援兩種郵箱提供者（FLEET_MAIL_PROVIDER，預設 gmail_manual）：
 *   1. gmail_manual（預設、推薦、本機互動）：
 *      - 透過環境變數 FLEET_GMAIL_BASE 提供基準信箱（絕不寫死在公開碼）
 *      - 組合 base+<nick>@gmail.com 寄送驗證碼 → 終端機互動輸入 6 位驗證碼 → 完成註冊
 *      - 零 Gmail App Password 存入 GitHub Secrets
 *   2. mail.tm（選配降級）：自動建立臨時信箱收碼
 *
 * 公開倉 PII 脫敏與安全不變式：
 *   - 寫入公開 state/fleet.json 時強制遮罩個人信箱（b92***+<nick>@gmail.com）
 *   - 預設標記 status: "pending_phone_bind"（須完成門號綁定後才手動轉 active 入池）
 *   - 完整明文帳密只入 AES-256-GCM 密文（FLEET_ENC_PATH / 本機 vault/）
 */
const crypto = require('crypto');
const fs = require('fs');
const https = require('https');
const readline = require('readline');

const DICT = 'https://dict.eudic.net';
const MAIL = 'https://api.mail.tm';

function maskEmail(email) {
  const s = String(email || '').trim();
  const at = s.indexOf('@');
  if (at <= 0) return '***';
  const local = s.slice(0, at);
  const dom = s.slice(at + 1);
  const plus = local.indexOf('+');
  if (plus > 0) {
    const base = local.slice(0, plus);
    const alias = local.slice(plus); // includes '+'
    const keep = base.slice(0, Math.min(3, Math.max(1, base.length - 1)));
    return `${keep}***${alias}@${dom}`;
  }
  const keep = local.slice(0, Math.min(3, Math.max(1, local.length - 1)));
  return `${keep}***@${dom}`;
}

function buildPlusAlias(gmailBase, nick) {
  const raw = String(gmailBase || '').trim();
  const cleanNick = String(nick || '').trim().replace(/[^a-zA-Z0-9_-]/g, '');
  if (!raw || !cleanNick) throw new Error('FLEET_GMAIL_BASE and nick are required');
  if (raw.includes('@')) {
    const [local, dom] = raw.split('@');
    const base = local.split('+')[0];
    return `${base}+${cleanNick}@${dom}`;
  }
  return `${raw}+${cleanNick}@gmail.com`;
}

function buildShadowEntry(nick, email, provider, createdDate) {
  return {
    account: nick,
    email: maskEmail(email),
    provider,
    role: 'worker',
    channels: [],
    created: createdDate || new Date().toISOString().slice(0, 10),
    status: 'pending_phone_bind',
    phone_bound: false,
  };
}

function req(url, { method = 'GET', headers = {}, body = null, timeout = 40000 } = {}) {
  return new Promise((resolve, reject) => {
    const u = new URL(url);
    const h = Object.assign({ 'User-Agent': 'Mozilla/5.0', Accept: '*/*' }, headers);
    const data = body ? Buffer.from(body) : null;
    if (data) { h['Content-Length'] = data.length; }
    const r = https.request({ hostname: u.hostname, path: u.pathname + u.search, method, headers: h, timeout }, (res) => {
      let buf = '';
      res.on('data', (c) => (buf += c));
      res.on('end', () => resolve({ code: res.statusCode, loc: res.headers.location, setCookie: res.headers['set-cookie'] || [], text: buf }));
    });
    r.on('timeout', () => r.destroy(new Error('timeout')));
    r.on('error', reject);
    if (data) r.write(data);
    r.end();
  });
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const jarPush = (jar, setCookie) => { for (const c of setCookie) jar.add(c.split(';')[0]); };

function encLine(key, obj) {
  const iv = crypto.randomBytes(12);
  const c = crypto.createCipheriv('aes-256-gcm', key, iv);
  const ct = Buffer.concat([c.update(JSON.stringify(obj), 'utf8'), c.final()]);
  return JSON.stringify({ v: 1, iv: iv.toString('base64'), ct: ct.toString('base64'), tag: c.getAuthTag().toString('base64') });
}

function promptLine(question) {
  const rl = readline.createInterface({ input: process.stdin, output: process.stdout });
  return new Promise((resolve) => rl.question(question, (ans) => { rl.close(); resolve(String(ans || '').trim()); }));
}

async function main() {
  const KEY = process.env.FLEET_KEY || '';
  const COUNT = Math.min(parseInt(process.env.FLEET_COUNT || '1', 10) || 1, 3);
  const PROVIDER = (process.env.FLEET_MAIL_PROVIDER || 'gmail_manual').trim().toLowerCase();
  if (!KEY) { console.log('FLEET_KEY missing'); process.exit(1); }

  const key = crypto.scryptSync(KEY, 'eudic-fleet-v1', 32, { N: 16384, r: 8, p: 1 });
  const encPath = process.env.FLEET_ENC_PATH || '/tmp/fleet_provision.enc';
  const shadowPath = 'state/fleet.json';
  const enc = fs.existsSync(encPath) ? fs.readFileSync(encPath, 'utf8').trim().split('\n').filter(Boolean) : [];
  const shadow = fs.existsSync(shadowPath) ? JSON.parse(fs.readFileSync(shadowPath, 'utf8')) : { fleet: [] };

  let domain = '';
  const gmailBase = (process.env.FLEET_GMAIL_BASE || '').trim();
  if (PROVIDER === 'gmail_manual') {
    if (!gmailBase) {
      console.log('FLEET_GMAIL_BASE missing (set locally via env, never hardcode in public repo)');
      process.exit(1);
    }
  } else if (PROVIDER === 'mail.tm') {
    const d = await req(MAIL + '/domains');
    const doms = JSON.parse(d.text || '{}');
    const arr = Array.isArray(doms) ? doms : (doms['hydra:member'] || []);
    domain = (arr.find((x) => x.isActive) || {}).domain;
    if (!domain) { console.log('no active mail.tm domain'); process.exit(1); }
  } else {
    console.log(`unsupported FLEET_MAIL_PROVIDER: ${PROVIDER}`);
    process.exit(1);
  }

  let made = 0;
  for (let n = 0; n < COUNT; n++) {
    const hex = crypto.randomBytes(2).toString('hex');
    const nick = (process.env.FLEET_NICK || '').trim() || ('tingfleet' + hex);
    const epw = crypto.randomBytes(12).toString('base64').replace(/[^A-Za-z0-9]/g, 'x').slice(0, 16);
    let mpw = '';
    let email = '';
    let mtok = '';

    if (PROVIDER === 'gmail_manual') {
      email = buildPlusAlias(gmailBase, nick);
      console.log(`=== provisioning ${nick} via gmail_manual (${maskEmail(email)}) ===`);
    } else {
      email = nick + '@' + domain;
      mpw = crypto.randomBytes(12).toString('base64').replace(/[^A-Za-z0-9]/g, 'x').slice(0, 16);
      console.log(`=== provisioning ${nick} via mail.tm ===`);
      let r = await req(MAIL + '/accounts', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ address: email, password: mpw }) });
      if (r.code !== 201) { console.log('mail create fail', r.code, r.text.slice(0, 120)); continue; }
      r = await req(MAIL + '/token', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ address: email, password: mpw }) });
      mtok = (JSON.parse(r.text || '{}').token) || '';
      if (!mtok) { console.log('mail token fail', r.code); continue; }
    }

    // Send email verification code
    const jar = new Set();
    let r = await req(DICT + '/Account/Register', {});
    jarPush(jar, r.setCookie);
    r = await req(DICT + '/Account/SendEmailCode', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
        Referer: DICT + '/Account/Register',
        'X-Requested-With': 'XMLHttpRequest',
        Cookie: [...jar].join('; '),
      },
      body: 'email=' + encodeURIComponent(email),
    });
    const sendOk = (JSON.parse(r.text || '{}').success) === true;
    if (!sendOk) { console.log('send code fail', r.code, r.text.slice(0, 120)); continue; }

    let code = null;
    if (PROVIDER === 'gmail_manual') {
      console.log(`Verification code sent to ${maskEmail(email)}. Check your inbox locally.`);
      const entered = await promptLine('Enter 6-digit verification code (or empty to skip): ');
      if (/^\d{4,8}$/.test(entered)) code = entered;
    } else {
      for (let i = 0; i < 15 && !code; i++) {
        await sleep(12000);
        const b = await req(MAIL + '/messages?page=1', { headers: { Authorization: 'Bearer ' + mtok } });
        const box = JSON.parse(b.text || '{}');
        const msgs = Array.isArray(box) ? box : (box['hydra:member'] || []);
        for (const m of msgs) {
          const f = await req(MAIL + '/messages/' + m.id, { headers: { Authorization: 'Bearer ' + mtok } });
          const full = JSON.parse(f.text || '{}');
          const txt = full.text || (Array.isArray(full.html) ? full.html[0] : (full.html || ''));
          const mm = txt.match(/验证码是\s*(\d{4,8})/);
          if (mm && m.from && /eudic/i.test(m.from.address || '')) { code = mm[1]; break; }
        }
      }
    }
    if (!code) { console.log('code not received'); continue; }

    // Register (302 = success)
    r = await req(DICT + '/Account/Register?returnUrl=&recmdBy=&style=', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
        Referer: DICT + '/Account/Register',
        Cookie: [...jar].join('; '),
      },
      body: `Email=${encodeURIComponent(email)}&Password=${encodeURIComponent(epw)}&ConfirmPassword=${encodeURIComponent(epw)}&NickName=${encodeURIComponent(nick)}&EmailCheckCode=${code}&returnUrl=&recmdBy=&style=`,
    });
    if (r.code !== 302) { console.log('register fail', r.code, r.text.replace(/<[^>]+>/g, ' ').slice(0, 200)); continue; }

    const today = new Date().toISOString().slice(0, 10);
    enc.push(encLine(key, {
      account: nick, email, email_pw: mpw, eudic_pw: epw, provider: PROVIDER,
      role: 'worker', channels: '', created: today, status: 'pending_phone_bind',
    }));
    shadow.fleet.push(buildShadowEntry(nick, email, PROVIDER, today));
    made++;
    console.log(`provisioned: ${nick} ok (status=pending_phone_bind; bind phone before enabling in managed_accounts)`);
    await sleep(4000);
  }

  if (enc.length > 0) fs.writeFileSync(encPath, enc.join('\n') + '\n');
  if (made > 0) fs.writeFileSync(shadowPath, JSON.stringify(shadow, null, 1) + '\n');
  console.log(`done: ${made}/${COUNT} provisioned`);
}

module.exports = { maskEmail, buildPlusAlias, buildShadowEntry };

if (require.main === module) {
  main().catch((e) => { console.log('fatal', e.message); process.exit(1); });
}
