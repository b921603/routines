'use strict';
/* ting_ops.cjs — daily sync, daily share bonus, read-only reward/badge observability, and catalog export.
 * Uses lib/eudic.cjs (dual-portal call + login + lockShape + claimShareBonus) and lib/bridge.cjs (dynamic runtime).
 * Modes:
 *   checkin — GET/POST check-in per product (a/b/c/d) + daily share bonus (a/b) when TING_SHARE_POST=1
 *   share   — daily share bonus (+5 EN / +5 ES) for independent pools (a/b); idempotent 200/403
 *   reward  — strictly read-only GET summary (todayplan, purchased, homepage, badges, daily gold tasks)
 *   export  — subscription collections + flat subscribes -> sanitized trail/ting_export.json
 */
const fs = require('fs');
const https = require('https');
const path = require('path');
const X = require('../lib/eudic.cjs');

const TRAIL_DIR = path.join(__dirname, '..', 'trail');
const MODE = process.env.TING_MODE || 'checkin';

function resolveProducts(mode, rawProducts) {
  const raw = String(rawProducts || '').trim();
  const fallback = mode === 'checkin' ? 'a,b,c,d' : 'a,b';
  const list = (raw || fallback)
    .split(',')
    .map((s) => s.trim())
    .filter((id) => Boolean(X.UNITS[id]));
  return list.length ? list : fallback.split(',');
}

function resolvePostFlags(env = process.env) {
  const postOk = env.TING_CHECKIN_POST === '1';
  const rawShare = env.TING_SHARE_POST;
  const shareOk = (rawShare !== undefined && String(rawShare).trim() !== '')
    ? String(rawShare).trim() === '1'
    : postOk;
  return { postOk, shareOk };
}

const PRODUCTS = resolveProducts(MODE, process.env.TING_PRODUCTS);
const { postOk: POST_OK, shareOk: SHARE_OK } = resolvePostFlags(process.env);

const PII_KEYS = new Set([
  'userid', 'user_id', 'nick_name', 'nickname', 'avatar_url', 'avatar',
  'email', 'phone', 'token', 'access_token', 'passhash', 'password',
]);

const HOST_SCRUB_RE = new RegExp(
  'https?://(?:[A-Za-z0-9._-]+\\.)?(?:' + [
    X.B('ZnJkaWMuY29t'),
    X.B('ZXVkaWMubmV0'),
    X.B('ZXNkaWN0LmNu'),
    X.B('ZGVkaWMuY24='),
    X.B('Z29kaWMubmV0'),
  ].map((d) => d.replace(/\./g, '\\.')).join('|') + ')',
  'gi'
);
const UID_PARAM_RE = /([?&]userid=)[0-9a-f-]{16,40}/gi;
const TOKEN_PARAM_RE = /([?&](?:token|access_token)=)[^&\s"'<>]+/gi;
const JSON_PII_RE = /("(?:userid|user_id|token|access_token|nick_name|nickname|passhash|password)"\s*:\s*")[^"]*(")/gi;

const MOBILE_UA_TAGS = X.MOBILE_TAGS;

function sanitizeString(s) {
  return String(s)
    .replace(UID_PARAM_RE, '$1{userid}')
    .replace(TOKEN_PARAM_RE, '$1{token}')
    .replace(JSON_PII_RE, '$1{redacted}$2')
    .replace(HOST_SCRUB_RE, 'https://<host>');
}

function sanitizeTrail(val) {
  if (val === null || val === undefined) return val;
  if (typeof val === 'string') return sanitizeString(val);
  if (Array.isArray(val)) return val.map((item) => sanitizeTrail(item));
  if (typeof val !== 'object') return val;
  const out = {};
  for (const [k, v] of Object.entries(val)) {
    const kl = k.toLowerCase();
    if (PII_KEYS.has(kl)) continue;
    if (kl === 'author_info') continue;
    out[k] = sanitizeTrail(v);
  }
  return out;
}

function extractCheckinStats(body) {
  if (!body || typeof body !== 'object') return null;
  const payload = (body.ischeckin === undefined && body.count === undefined &&
    body.data && typeof body.data === 'object') ? body.data : body;
  const stats = {
    count: typeof payload.count === 'number' ? payload.count : null,
    continuous: typeof payload.continuous === 'number' ? payload.continuous : null,
    goldcount: typeof payload.goldcount === 'number' ? payload.goldcount : null,
    badge_challenge: null,
  };
  const tips = Array.isArray(payload.tip_items) ? payload.tip_items : [];
  const badgeTip = tips.find((t) => t && Number(t.item_action) === 43);
  if (badgeTip) {
    const title = String(badgeTip.title || '').trim();
    const excerpt = String(badgeTip.excerpt || '').trim();
    const m = title.match(/(\d+)/);
    stats.badge_challenge = {
      title,
      excerpt,
      days_left: m ? Number(m[1]) : null,
    };
  }
  return stats;
}

function parseGoldTasksHtml(html) {
  if (!html || typeof html !== 'string') return null;
  const m = html.match(/var\s+tasksData\s*=\s*(\[[\s\S]*?\]);/);
  if (!m) return null;
  const arr = X.jparse(m[1]);
  if (!Array.isArray(arr)) return null;
  return arr
    .filter((t) => t && typeof t === 'object' && Number(t.gold_type) < 100)
    .map((t) => ({
      gold_type: Number(t.gold_type),
      title: String(t.title || '').trim(),
      gold: Number(t.gold || 0),
      finish: Boolean(t.finish),
    }));
}

function fetchWebText(urlStr, timeout = 20000, maxRedirects = 3) {
  return new Promise((resolve, reject) => {
    const u = new URL(urlStr);
    const req = https.request({
      hostname: u.hostname,
      path: u.pathname + u.search,
      method: 'GET',
      headers: { 'User-Agent': 'Mozilla/5.0' },
      timeout,
    }, (res) => {
      if ([301, 302, 303, 307, 308].includes(res.statusCode) && res.headers.location && maxRedirects > 0) {
        res.resume();
        const nextUrl = new URL(res.headers.location, u).toString();
        return fetchWebText(nextUrl, timeout, maxRedirects - 1).then(resolve, reject);
      }
      let buf = '';
      res.on('data', (c) => { buf += c; });
      res.on('end', () => resolve({ code: res.statusCode, text: buf }));
    });
    req.on('timeout', () => req.destroy(new Error('timeout')));
    req.on('error', reject);
    req.end();
  });
}

function summarizeBadges(parsed) {
  if (!parsed || typeof parsed !== 'object') return null;
  const badges = Array.isArray(parsed.badges) ? parsed.badges : [];
  const sections = Array.isArray(parsed.sections) ? parsed.sections : [];
  const owned = badges.filter((b) => b && b.owned).length;
  const monthly = badges
    .filter((b) => b && typeof b.section === 'string' && b.section.includes('每月'))
    .slice(0, 12)
    .map((b) => ({
      title: String(b.title || ''),
      owned: Boolean(b.owned),
      progress: b.badge_progress || null,
    }));
  return {
    total: badges.length,
    owned,
    sections_count: sections.length,
    monthly_sample: monthly,
  };
}

function defaultCallPortal(portal, method, rel, body, headers, timeout = 40000) {
  return X.call(method, rel, body, headers, timeout, portal);
}

async function loginPortal(portal, user, pass, id) {
  return X.login(user, pass, id, 3, portal);
}

async function opExport(sess, portal, tag, opts = {}) {
  const { u, cred } = sess;
  const callFn = opts.callPortal || defaultCallPortal;
  const protRaw = opts.protectedIds !== undefined ? opts.protectedIds : (process.env.PROTECTED_CHANNEL_IDS || '');
  const protSet = new Set(
    (Array.isArray(protRaw) ? protRaw : String(protRaw || '').split(/[\s,;[\]{}'"]+/))
      .map((s) => String(s || '').trim().toLowerCase())
      .filter((s) => s.length >= 8)
  );
  const isProt = (obj) => {
    if (!protSet.size || !obj || typeof obj !== 'object') return false;
    for (const k of ['uuid', 'id', 'channel_id', 'cid', 'parent_uuid', 'parent_id']) {
      const v = String(obj[k] || '').trim().toLowerCase();
      if (v && protSet.has(v)) return true;
    }
    return false;
  };
  const shape = opts.shape || await X.lockShape(u, cred, portal);
  if (!shape) { console.log(`[${tag}] lockShape failed`); return null; }
  const H = (rel) => X.hdrs(u, rel, cred, shape);
  const out = {};
  const subs = await callFn(portal, 'GET', '/api/v5/ting/subscribecollections', null,
    H('/api/v5/ting/subscribecollections'));
  const sj = X.jparse(subs.text) || {};
  const cols = sj.collections || [];
  const flat = await callFn(portal, 'GET', '/api/v5/ting/subscribes', null, H('/api/v5/ting/subscribes'));
  console.log(`[${tag}] subscribes: ${flat.code} len=${(flat.text || '').length}`);
  const parsedFlat = X.jparse(flat.text);
  out.subscribes_flat = Array.isArray(parsedFlat)
    ? parsedFlat.filter((ch) => !isProt(ch))
    : parsedFlat;
  const tree = [];
  for (const c of cols) {
    const cid = c.id || c.uuid || c.collection_id || '';
    const entry = {
      collection: c.name || c.title || '',
      collection_id: cid,
      via: '',
      channels: [],
    };
    if (cid) {
      const tries = [
        `/api/v5/ting/channelgroups/${cid}/0?pagesize=200`,
        `/api/v5/ting/channelgroup/${cid}`,
        `/api/v5/ting/subscribecollection/${cid}`,
      ];
      for (const rel of tries) {
        await X.sleep(opts.sleepMs !== undefined ? opts.sleepMs : 300);
        const r = await callFn(portal, 'GET', rel, null, H(rel));
        const j = r.code === 200 ? X.jparse(r.text) : null;
        const chans = j ? (j.channels || j.items || j.list ||
          (Array.isArray(j) ? j : null)) : null;
        if (Array.isArray(chans) && chans.length) {
          entry.channels = chans
            .filter((ch) => !isProt(ch))
            .map((ch) => ({
              name: ch.name || ch.title || '',
              id: ch.id || ch.uuid || '',
              subscribed: ch.subscribed,
            }));
          entry.via = rel.replace('/api/v5/ting/', '').split('?')[0];
          break;
        }
      }
    }
    tree.push(entry);
  }
  out.subscription_tree = tree;
  const n = tree.reduce((a, t) => a + t.channels.length, 0);
  console.log(`[${tag}] export done: ${tree.length} collections / ${n} channels`);
  return out;
}

/* Strictly read-only GET summary for study plan, purchased books, badges, and daily gold tasks.
 * Never performs automated reward-farming writes. */
async function opReward(sess, portal, tag, opts = {}) {
  const { u, cred } = sess;
  const callFn = opts.callPortal || defaultCallPortal;
  const webFn = opts.fetchWeb || fetchWebText;
  const shape = opts.shape || await X.lockShape(u, cred, portal);
  if (!shape) { console.log(`[${tag}] lockShape failed`); return null; }
  const g = async (rel) => {
    const r = await callFn(portal, 'GET', rel, null, X.hdrs(u, rel, cred, shape));
    console.log(`[${tag}] GET ${rel.split('?')[0]} -> ${r.code} (${(r.text || '').length} B)`);
    return r;
  };

  const out = { read_only: true };
  const tp = await g('/api/v5/ting/todayplan');
  const tpj = X.jparse(tp.text) || {};
  out.todayplan = {
    http: tp.code,
    plan_duration: tpj.plan_duration ?? null,
    channels_count: Array.isArray(tpj.channels) ? tpj.channels.length : 0,
    courses_total_count: tpj.courses_total_count ?? null,
    purchased_count: Array.isArray(tpj.purchased_courses) ? tpj.purchased_courses.length : 0,
  };

  const pd = await g('/api/v5/jingting/purchased');
  const pdj = X.jparse(pd.text) || {};
  out.purchased = {
    http: pd.code,
    courses_total_count: pdj.courses_total_count ?? null,
    purchased_count: Array.isArray(pdj.purchased_courses) ? pdj.purchased_courses.length : 0,
    purchased_books: Array.isArray(pdj.purchased_courses)
      ? pdj.purchased_courses.map((b) => ({ book_id: b.book_id || b.uuid || '', title: b.title || '' }))
      : [],
  };

  const ej = await g('/api/v5/ting/eicojingtinghomepage');
  const ejj = X.jparse(ej.text);
  out.jt_home = {
    http: ej.code,
    has_data: Boolean(ejj && Object.keys(ejj).length > 0),
  };

  const sh = await g('/api/v2/dicts/studyhomepage');
  const shj = X.jparse(sh.text) || {};
  out.study_homepage = {
    http: sh.code,
    classmate_status: shj.classmate ? shj.classmate.status : null,
  };

  const sc = await g('/api/v2/appsupport/shareconfig');
  const scj = X.jparse(sc.text);
  out.share_config = {
    http: sc.code,
    keys: scj && typeof scj === 'object' ? Object.keys(scj).slice(0, 12) : [],
  };

  if (cred.user) {
    const bg = await g(`/api/v3/user/badges?withsection=true&userid=${encodeURIComponent(cred.user)}`);
    out.badges = Object.assign({ http: bg.code }, summarizeBadges(X.jparse(bg.text)) || {});
  }

  const webRoot = X.WEB_PORTALS[u.id] || X.WEB_PORTALS.a;
  const mobileTag = MOBILE_UA_TAGS[u.id] || MOBILE_UA_TAGS.a;
  if (!X.MOCK && opts.fetchWeb !== false && cred.user && webRoot) {
    try {
      const uaStr = `/${mobileTag}/26.12.1/00000000-0000-0000-0000-000000000000_and_00:00:00:00:00:00/eico//`;
      const gr = await webFn(`${webRoot}/account/gold?userid=${encodeURIComponent(cred.user)}&useragent=${encodeURIComponent(uaStr)}`);
      const tasks = gr.code === 200 ? parseGoldTasksHtml(gr.text) : null;
      out.gold_tasks = { http: gr.code, daily: tasks || [] };
    } catch (_) {
      out.gold_tasks = { http: 0, daily: [] };
    }
  }
  return out;
}

async function opCheckin(sess, portal, tag, opts = {}) {
  const { u, cred } = sess;
  const callFn = opts.callPortal || defaultCallPortal;
  const postOk = opts.postOk !== undefined ? opts.postOk : POST_OK;
  const day = opts.day || X.logicalDay();
  const shape = opts.shape || await X.lockShape(u, cred, portal);
  if (!shape) { console.log(`[${tag}] lockShape failed`); return null; }
  const probe = '/api/v3/user/checkin?timezone=8';
  const st = await callFn(portal, 'GET', probe, null, X.hdrs(u, probe, cred, shape));
  console.log(`[${tag}] checkin GET ${st.code} (${(st.text || '').length} B)`);
  const parsedBody = X.jparse(st.text);
  const res = {
    logical_day: day,
    get_code: st.code,
    get_body: parsedBody,
    stats: extractCheckinStats(parsedBody),
  };
  if (st.code !== 200) return res;
  // Real API returns flat JSON { ischeckin, checkin_date, ... } (safe fallback for .data wrapper)
  const parsed = X.parseCheckinStatus(res.get_body, day);
  const checked = parsed.checked;
  res.checked_in_today = checked;
  res.checkin_date = parsed.checkinDate;
  if (!checked && postOk) {
    await X.sleep(opts.sleepMs !== undefined ? opts.sleepMs : 800);
    const p = await callFn(portal, 'POST', '/api/v3/user/checkin',
      { timezone: 8 }, X.hdrs(u, '/api/v3/user/checkin', cred, shape));
    console.log(`[${tag}] checkin POST ${p.code} (${(p.text || '').length} B)`);
    res.post_code = p.code;
    res.post_body = X.jparse(p.text);
    if (res.post_body) {
      res.post_verified = X.parseCheckinStatus(res.post_body, day).checked;
    } else {
      res.post_raw = sanitizeString((p.text || '').slice(0, 400));
      res.post_verified = false;
    }
    if (!res.post_verified && (p.code === 200 || p.code === 409)) {
      try {
        const g2 = await callFn(portal, 'GET', probe, null, X.hdrs(u, probe, cred, shape));
        if (g2 && g2.code === 200) {
          const g2Body = X.jparse(g2.text);
          const g2Parsed = X.parseCheckinStatus(g2Body, day);
          if (g2Parsed.checked) {
            res.post_verified = true;
            res.checkin_date = g2Parsed.checkinDate;
            const g2Stats = extractCheckinStats(g2Body);
            if (g2Stats && (g2Stats.continuous !== null || g2Stats.goldcount !== null)) {
              res.stats = g2Stats;
            }
          }
        }
      } catch (_) { /* keep unverified */ }
    }
    const postStats = extractCheckinStats(res.post_body);
    if (postStats && (postStats.continuous !== null || postStats.goldcount !== null)) {
      res.stats = postStats;
    }
  } else if (!checked) {
    res.post_skipped = 'TING_CHECKIN_POST disabled';
  }
  return res;
}

async function opShare(sess, portal, tag, opts = {}) {
  const { u, cred } = sess;
  const callFn = opts.callPortal
    ? (m, rel, b, h, t, p) => opts.callPortal(p, m, rel, b, h, t)
    : undefined;
  const postOk = opts.postOk !== undefined ? opts.postOk : SHARE_OK;
  const day = opts.day || X.logicalDay();
  if (!X.SHARE_UNITS.includes(u.id)) {
    return { logical_day: day, unit: u.id, skipped: 'shared_pool_unit', ok: true };
  }
  if (!postOk) {
    return { logical_day: day, unit: u.id, skipped: 'post disabled', ok: true };
  }
  const shape = opts.shape || await X.lockShape(u, cred, portal);
  if (!shape) { console.log(`[${tag}] lockShape failed`); return null; }
  const res = await X.claimShareBonus(u.id, cred, shape, {
    day,
    portal,
    portals: opts.portals,
    retries: opts.retries !== undefined ? opts.retries : 2,
    sleepMs: opts.sleepMs !== undefined ? opts.sleepMs : 800,
    callFn,
  });
  console.log(`[${tag}] share POST ${res.code} (${res.status}${res.golds !== null ? ', gold=' + res.golds : ''})`);
  return {
    logical_day: day,
    code: res.code,
    ok: res.ok,
    status: res.status,
    claimed: res.claimed,
    already: res.already,
    share_date: res.shareDate,
    golds: res.golds,
  };
}

function hasModeFailure(mode, results) {
  const entries = Object.entries(results || {});
  if (!entries.length) return true;
  for (const [, v] of entries) {
    if (!v || typeof v !== 'object' || v.error) return true;
    if (mode === 'share') {
      if (v.ok !== true) return true;
    } else if (mode === 'checkin') {
      if (v.get_code !== 200) return true;
      if (v.post_code !== undefined && v.post_verified !== true) return true;
      if (Object.prototype.hasOwnProperty.call(v, 'share')) {
        if (!v.share || typeof v.share !== 'object' || v.share.ok !== true) return true;
      }
    }
  }
  return false;
}

function formatBrief(mode, results) {
  return Object.entries(results || {}).map(([k, v]) => {
    if (!v) return `${k}:null`;
    if (v.error) return `${k}:login_err`;
    if (mode === 'checkin') {
      const st = v.stats || {};
      const status = v.checked_in_today === undefined ? '' : (v.checked_in_today ? '已簽' : '未簽');
      const post = v.post_code ? `→POST${v.post_code}` : '';
      const streak = st.continuous !== null && st.continuous !== undefined ? ` 連${st.continuous}天` : '';
      const gold = st.goldcount ? ` 金${st.goldcount}` : '';
      const badge = st.badge_challenge && st.badge_challenge.days_left !== null
        ? ` 徽章剩${st.badge_challenge.days_left}天` : '';
      let share = '';
      if (Object.prototype.hasOwnProperty.call(v, 'share')) {
        if (!v.share || typeof v.share !== 'object') share = ' 分享失敗0';
        else if (v.share.claimed) share = ' 分享+5';
        else if (v.share.already) share = ' 分享已領';
        else if (v.share.skipped) share = '';
        else if (!v.share.ok) share = ` 分享失敗${v.share.code || 0}`;
      }
      return `${k}:GET${v.get_code}${status}${post}${streak}${gold}${badge}${share}`;
    }
    if (mode === 'share') {
      const bal = typeof v.golds === 'number' && v.golds > 0 ? `(金${v.golds})` : '';
      if (v.claimed) return `${k}:POST${v.code}分享+5${bal}`;
      if (v.already) return `${k}:POST${v.code}分享已領${bal}`;
      if (v.skipped) return `${k}:跳過(${v.skipped})`;
      return `${k}:失敗(${v.code || 0}/${v.status || 'err'})`;
    }
    if (mode === 'reward') {
      const owned = v.badges && typeof v.badges.owned === 'number' ? `${v.badges.owned}/${v.badges.total}` : '?';
      const pur = v.purchased && typeof v.purchased.purchased_count === 'number' ? v.purchased.purchased_count : 0;
      const daily = (v.gold_tasks && Array.isArray(v.gold_tasks.daily)) ? v.gold_tasks.daily : [];
      const shareTask = daily.find((t) => t.gold_type === 2);
      const shareFlag = shareTask ? (shareTask.finish ? '分享✓' : '分享待領') : '';
      return `${k}:徽章${owned} 精聽購${pur}${shareFlag ? ' ' + shareFlag : ''}`;
    }
    const tr = v.subscription_tree || [];
    return `${k}:${tr.length}夾/${tr.reduce((a, t) => a + t.channels.length, 0)}頻道`;
  }).join('｜');
}

async function main() {
  const user = process.env.SVC_USER || '';
  const pass = process.env.SVC_PASS || '';
  if (!user || !pass) { console.log('no creds'); process.exit(1); }
  const results = {};
  for (const id of PRODUCTS) {
    const tag = `unit-${id}`;
    if (MODE === 'share') {
      if (!X.SHARE_UNITS.includes(id)) {
        results[id] = { logical_day: X.logicalDay(), unit: id, skipped: 'shared_pool_unit', ok: true };
        continue;
      }
      if (!SHARE_OK) {
        results[id] = { logical_day: X.logicalDay(), unit: id, skipped: 'post disabled', ok: true };
        continue;
      }
    }
    let sess = null;
    let portalUsed = null;
    for (const portal of X.PORTALS) {
      sess = await loginPortal(portal, user, pass, id);
      if (sess) { portalUsed = portal; break; }
    }
    if (!sess) { results[id] = { error: 'login failed on all portals' }; continue; }
    console.log(`[${tag}] login OK`);
    if (MODE === 'export') {
      results[id] = await opExport(sess, portalUsed, tag);
    } else if (MODE === 'reward') {
      results[id] = await opReward(sess, portalUsed, tag);
    } else if (MODE === 'share') {
      results[id] = await opShare(sess, portalUsed, tag);
    } else {
      const ck = await opCheckin(sess, portalUsed, tag);
      if (ck && X.SHARE_UNITS.includes(id)) {
        if (SHARE_OK) await X.sleep(500);
        ck.share = await opShare(sess, portalUsed, tag);
      }
      results[id] = ck;
    }
  }

  fs.mkdirSync(TRAIL_DIR, { recursive: true });
  const safeResults = sanitizeTrail(results);
  const outPath = path.join(TRAIL_DIR, `ting_${MODE}.json`);
  // Export preserves top-level unit keys (a/b) for discover.cjs compatibility in a single write
  const payload = MODE === 'export'
    ? Object.assign({ at: new Date().toISOString(), mode: MODE }, safeResults)
    : { at: new Date().toISOString(), mode: MODE, results: safeResults };
  fs.writeFileSync(outPath, JSON.stringify(payload, null, 1));

  const brief = formatBrief(MODE, safeResults);
  console.log('SUMMARY ' + brief);
  await X.notify(`Ting ${MODE}: ${brief}`, '');
  if (hasModeFailure(MODE, safeResults)) {
    process.exitCode = 1;
  }
}

if (require.main === module) {
  main().catch((e) => { console.error('FATAL', e); process.exit(1); });
}

module.exports = {
  resolveProducts,
  resolvePostFlags,
  opCheckin,
  opShare,
  opReward,
  opExport,
  hasModeFailure,
  sanitizeTrail,
  sanitizeString,
  extractCheckinStats,
  parseGoldTasksHtml,
  summarizeBadges,
  formatBrief,
  logicalDay: X.logicalDay,
  parseCheckinStatus: X.parseCheckinStatus,
  parseShareBonusStatus: X.parseShareBonusStatus,
};
