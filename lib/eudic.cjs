'use strict';
/* shared glue: runtime bridge, request helpers, session flow, catalog coverage probe.
 * all jobs import from here — policy changes land in ../policies and propagate. */
const https = require('https');
const path = require('path');
const fs = require('fs');
const { load } = require('./bridge.cjs');

const B = (s) => Buffer.from(s, 'base64').toString('utf8');

const E = {
  portal: B('aHR0cHM6Ly9hcGkuZnJkaWMuY29t'),
  portalAlt: B('aHR0cHM6Ly9hcGkuZXNkaWN0LmNu'),
  entry: B('L2FwaS92Mi9hdXRoL2F1dGhvcml6ZQ=='),
  profile: B('L2FwaS92Mi9hdXRoL1VzZXJJbmZv'),
  visit: B('L2FwaS92My91c2VyL2NoZWNraW4='),
  shareBonus: B('L2FwaS92NS91c2VyL2dvbGQvMg=='),
  hunt: B('L2FwaS92NC90aW5nL3NlYXJjaA=='),
  channel: B('L2FwaS92NC90aW5nL2NoYW5uZWwv'),
  kAuth: B('QXV0aG9yaXphdGlvbg=='),
  kTz: B('RXVkaWNUaW1lem9uZQ=='),
  kUa: B('RXVkaWNVc2VyQWdlbnQ='),
  kUser: B('dXNlcm5hbWU='),
  kHash: B('cGFzc2hhc2g='),
  kZone: B('dGltZXpvbmU='),
  kWord: B('a2V5d29yZA=='),
  stamp: B('MjYuMTEuMQ=='),
  mobileStamp: B('MjYuMTIuMQ=='),
  zone: '8',
};

const PORTALS = [E.portal, E.portalAlt];
const WEB_PORTALS = {
  a: B('aHR0cHM6Ly9kaWN0LmV1ZGljLm5ldA=='),
  b: B('aHR0cHM6Ly93d3cuZXNkaWN0LmNu'),
  c: B('aHR0cHM6Ly9kaWN0LmV1ZGljLm5ldA=='),
  d: B('aHR0cHM6Ly93d3cuZXNkaWN0LmNu'),
};

const UNITS = {
  a: { id: 'a', tag: B('ZXVzb2Z0X3RpbmdfZW5fZGVza3RvcA==') },
  b: { id: 'b', tag: B('ZXVzb2Z0X3RpbmdfZXNfZGVza3RvcA==') },
  // dict family (same endpoint family; app identity lives in the UA tag)
  c: { id: 'c', tag: B('ZXVzb2Z0X2V1ZGljX2VuX21hYw=='), stamp: '26.8.0', eic: 'eIcO' },
  d: { id: 'd', tag: B('ZXVzb2Z0X2V1ZGljX2VzX21hYw=='), stamp: '26.8.0', eic: 'eIcO' },
};

// Mobile UA tags (required by server for daily share bonus; desktop UA unsupported)
const MOBILE_TAGS = {
  a: B('ZXVzb2Z0X3RpbmdfZW5fYW5kcm9pZA=='),
  b: B('ZXVzb2Z0X3RpbmdfZXNfYW5kcm9pZA=='),
  c: B('ZXVzb2Z0X2V1ZGljX2VuX2FuZHJvaWQ='),
  d: B('ZXVzb2Z0X2VzaGVscGVyX2VzX2FuZHJvaWQ='),
};
// Independent per-language daily share pools (EN=a, ES=b; c/d share EN/ES pools)
const SHARE_UNITS = ['a', 'b'];

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const MOCK = !!process.env.HKG_MOCK;

function unit(id) {
  const u = UNITS[id];
  if (MOCK) {
    u.api = {
      pwd: (s) => 'mock' + Buffer.from(String(s)).toString('hex').slice(0, 12),
      g: (p, uid, vip, tok, f, l, c) =>
        'mock:' + [p, uid, vip, tok, f, l, c].join('|').slice(0, 40),
    };
  } else if (!u.api) {
    u.api = load();
  }
  return u;
}

function mobileUnit(id) {
  if (!UNITS[id] || !MOBILE_TAGS[id]) return null;
  const u = unit(id);
  return {
    id: u.id,
    tag: MOBILE_TAGS[id],
    stamp: E.mobileStamp,
    eic: 'eico',
    api: u.api,
  };
}

function ua(u) {
  const dev = process.env.SHAPE_DEV || '9f2c1a67-40d8-4e55-a1b3-8c6f22d90e14_mac_00:00:00:00:00:00';
  const stamp = u.stamp || E.stamp;
  const eic = u.eic || 'eico';
  return `/${u.tag}/${stamp}/${dev}/${eic}//`;
}

function sign(u, rel, cred, shape) {
  return u.api.g(rel, cred.user || '', !!shape.vip, cred.token || '',
    shape.first, shape.launch, shape.camp || '');
}

function hdrs(u, rel, cred, shape) {
  return {
    [E.kAuth]: sign(u, rel, cred, shape),
    [E.kTz]: E.zone,
    [E.kUa]: ua(u),
  };
}

function call(method, rel, body, headers, timeout = 40000, portal = E.portal) {
  if (MOCK) return mockCall(method, rel, body);
  return new Promise((resolve, reject) => {
    const payload = body ? Buffer.from(JSON.stringify(body)) : null;
    const u = new URL((portal || E.portal) + rel);
    const h = Object.assign({}, headers);
    if (payload) {
      h['Content-Type'] = 'application/json';
      h['Content-Length'] = payload.length;
    } else {
      h['Content-Length'] = 0;
    }
    const req = https.request({
      hostname: u.hostname,
      path: u.pathname + u.search,
      method,
      headers: h,
      timeout,
    }, (res) => {
      let buf = '';
      res.on('data', (c) => { buf += c; });
      res.on('end', () => resolve({ code: res.statusCode, text: buf }));
    });
    req.on('timeout', () => req.destroy(new Error('timeout')));
    req.on('error', reject);
    if (payload) req.write(payload);
    req.end();
  });
}

let mockSignedIn = false;
function mockCall(method, rel, body) {
  return sleep(40).then(() => {
    if (rel === E.entry) {
      if (!body || !body[E.kUser] || !body[E.kHash]) return { code: 401, text: '{}' };
      mockSignedIn = true;
      return { code: 200, text: JSON.stringify({ status: 200, data: { token: 'T0K', userid: 'U1' } }) };
    }
    if (rel === E.profile) {
      return { code: mockSignedIn ? 200 : 401, text: JSON.stringify({ status: 200, data: { ting: { istingvip: true } } }) };
    }
    if (rel.startsWith(E.visit)) {
      if (!mockSignedIn) return { code: 401, text: '{}' };
      if (process.env.HKG_MOCK_FAIL) return { code: 500, text: '{"status":500}' };
      if (method === 'POST') return { code: 200, text: JSON.stringify({ status: 200, data: { checkin_date: logicalDay() } }) };
      return { code: 200, text: JSON.stringify({ status: 200, data: false }) };
    }
    if (rel === E.shareBonus) {
      if (!mockSignedIn) return { code: 401, text: '{}' };
      if (process.env.HKG_MOCK_FAIL) return { code: 500, text: '{"status":500}' };
      if (method === 'POST') return { code: 200, text: JSON.stringify({ msg: 'ok', share_date: logicalDay(), golds: 5 }) };
      return { code: 405, text: '{}' };
    }
    if (rel.startsWith(E.hunt)) {
      if (!mockSignedIn) return { code: 401, text: '{}' };
      return { code: 200, text: JSON.stringify({ status: 200, items: [] }) };
    }
    return { code: 404, text: '{}' };
  });
}

function jparse(t) { try { return JSON.parse(t); } catch (_) { return null; } }

function digKey(obj, key) {
  if (!obj || typeof obj !== 'object') return null;
  if (Object.prototype.hasOwnProperty.call(obj, key)) return obj[key];
  for (const k of Object.keys(obj)) {
    const hit = digKey(obj[k], key);
    if (hit !== null) return hit;
  }
  return null;
}

const baseShapes = [
  { vip: true, first: 1600000000000, launch: 1, camp: '' },
  { vip: false, first: 1600000000000, launch: 1, camp: '' },
  { vip: true, first: 1600000000000, launch: 42, camp: '' },
  { vip: true, first: 0, launch: 1, camp: '' },
  { vip: false, first: 0, launch: 1, camp: '' },
  { vip: true, first: 1577836800000, launch: 1, camp: '' },
  { vip: false, first: 1600000000000, launch: 42, camp: '' },
  { vip: true, first: 1600000000000, launch: 1, camp: 'eudic' },
];
function shapes() {
  const out = [];
  if (process.env.SHAPE_FIRST || process.env.SHAPE_LAUNCH || process.env.SHAPE_CAMP) {
    out.push({
      vip: (process.env.SHAPE_VIP || 'true') === 'true',
      first: Number(process.env.SHAPE_FIRST || 1600000000000),
      launch: Number(process.env.SHAPE_LAUNCH || 1),
      camp: process.env.SHAPE_CAMP || '',
    });
  }
  out.push(...baseShapes);
  return out;
}

const LOGIN_BACKOFF_MS = [2000, 4000, 8000, 16000, 24000];

async function login(user, pass, id = 'a', tries = 5, portal = E.portal) {
  const u = unit(id);
  const maxTries = Math.max(1, tries);
  const callFn = module.exports.call || call;
  for (let i = 0; i < maxTries; i++) {
    let r = null;
    try {
      r = await callFn('POST', E.entry, { [E.kUser]: user, [E.kHash]: String(u.api.pwd(pass)) },
        hdrs(u, E.entry, {}, shapes()[0]), 40000, portal);
    } catch (_) { r = null; }
    const j = r && jparse(r.text);
    const d = (j && j.data) || {};
    const tok = (j && j.token) || d.token || (d.user && d.user.token) || '';
    const uid = (j && j.userid) || d.userid || d.uid || (d.user && d.user.userid) || '';
    if (r && r.code === 200 && tok) return { u, cred: { user: uid, token: tok } };
    console.log(`login attempt ${i + 1}/${maxTries}: ${r ? r.code : 'err'}`);
    if (i < maxTries - 1 && !MOCK) {
      const baseMs = LOGIN_BACKOFF_MS[Math.min(i, LOGIN_BACKOFF_MS.length - 1)];
      const jitter = Math.floor(Math.random() * 1000);
      await sleep(baseMs + jitter);
    }
  }
  return null;
}

async function lockShape(u, cred, portal = E.portal) {
  const effectivePortal = portal || E.portal;
  const cacheKey = `${(cred && cred.user) || ''}|${effectivePortal}`;
  if (u.shape && u._shapeKey === cacheKey) return u.shape;
  const callFn = module.exports.call || call;
  for (let i = 0; i < shapes().length; i++) {
    const c = shapes()[i];
    let refined = c;
    try {
      const pf = await callFn('GET', E.profile, null, hdrs(u, E.profile, cred, c), 40000, effectivePortal);
      const pv = pf.code === 200 ? digKey(jparse(pf.text), 'istingvip') : null;
      if (typeof pv === 'boolean') refined = Object.assign({}, c, { vip: pv });
    } catch (_) { /* keep */ }
    const probe = E.visit + '?' + E.kZone + '=' + E.zone;
    try {
      const pr = await callFn('GET', probe, null, hdrs(u, probe, cred, refined), 40000, effectivePortal);
      console.log(`probe ${i + 1}/${shapes().length} -> ${pr.code}`);
      if (pr.code === 200) {
        u.shape = refined;
        u._shapeKey = cacheKey;
        return refined;
      }
    } catch (e) { console.log('probe error:', String(e).slice(0, 100)); }
    if (!MOCK) await sleep(600);
  }
  return null;
}

function _parseMetaCounts(metaRaw) {
  if (!metaRaw) return null;
  const obj = typeof metaRaw === 'string' ? jparse(metaRaw) : metaRaw;
  if (!obj || typeof obj !== 'object') return null;
  for (const k of ['MediaArticleCount', 'PrivateArticleCount', 'ArticleCount', 'child_count', 'count']) {
    const v = Number(obj[k]);
    if (Number.isFinite(v) && v >= 0) return v;
  }
  return null;
}

function _extractChannelRecord(x) {
  if (!x || typeof x !== 'object') return null;
  let epCount = null;
  for (const k of ['child_count', 'count', 'media_count', 'article_count', 'total_count', 'TotalMediaCount']) {
    if (x[k] !== undefined && x[k] !== null && x[k] !== '') {
      const n = Number(x[k]);
      if (Number.isFinite(n) && n >= 0) { epCount = n; break; }
    }
  }
  if (epCount === null) epCount = _parseMetaCounts(x.meta);
  const lastUpdate = x.media_latest_time || x.update_time || x.latest_time ||
    x.sort_time || x.create_time || x.last_update || '';
  return {
    uuid: String(x.uuid || x.id || x.channel_id || ''),
    title: String(x.title || x.name || x.specialtitle || '').trim(),
    name: String(x.name || x.title || '').trim(),
    episode_count: epCount,
    last_update: lastUpdate ? String(lastUpdate) : '',
    excerpt: String(x.excerpt || x.description || '').replace(/\s+/g, ' ').trim().slice(0, 240),
    item_type: x.item_type !== undefined ? x.item_type : null,
  };
}

function extractChannelGroup(parsedJson) {
  const groups = (parsedJson && Array.isArray(parsedJson.items)) ? parsedJson.items : [];
  const channels = [];
  const seen = new Set();
  const channelGroups = groups.filter((g) => {
    if (!g || typeof g !== 'object') return false;
    const nm = String(g.name || g.title || '').trim().toLowerCase();
    return nm === '频道' || nm === '頻道' || nm === 'channel' || nm === 'channels' || g.type === 'channel';
  });
  const sourceGroups = channelGroups.length > 0
    ? channelGroups
    : groups.filter((g) => {
        const nm = String((g && (g.name || g.title)) || '').trim().toLowerCase();
        // Never treat episode/article groups as channel hits
        if (nm && /单集|單集|文章|音频|音頻|episode|article|media/.test(nm)) return false;
        return true;
      });
  for (const g of sourceGroups) {
    for (const raw of (g && Array.isArray(g.items)) ? g.items : []) {
      const rec = _extractChannelRecord(raw);
      if (!rec || !rec.title) continue;
      // If fallback group without explicit name, require channel-like fields when present
      if (channelGroups.length === 0 && raw.item_type !== undefined &&
          ![1, 7].includes(Number(raw.item_type)) && rec.episode_count === null) {
        continue;
      }
      const k = rec.uuid || rec.title.toLowerCase();
      if (seen.has(k)) continue;
      seen.add(k);
      channels.push(rec);
    }
  }
  return { channels, groupCount: groups.length, matchedGroupCount: channelGroups.length };
}

async function hunt(u, cred, shape, keyword) {
  const rel = E.hunt + '?' + E.kWord + '=' + encodeURIComponent(keyword) +
    '&type=homepage&showtype=1&page=0&pageSize=20&classification=0';
  const r = await call('GET', rel, null, hdrs(u, rel, cred, shape));
  const j = jparse(r.text);
  const { channels, groupCount } = extractChannelGroup(j);
  return { code: r.code, flat: channels, channels, groups: groupCount };
}

async function channelDetail(u, cred, shape, uuid) {
  if (!uuid) return null;
  const rel = E.channel + encodeURIComponent(String(uuid));
  try {
    const r = await call('GET', rel, null, hdrs(u, rel, cred, shape), 20000);
    if (r.code !== 200) return null;
    const j = jparse(r.text);
    const obj = (j && (j.data || j.channel || j)) || null;
    return _extractChannelRecord(obj);
  } catch (_) {
    return null;
  }
}

const BUCKET_RANGE_RE = /\s*#?\d{3,4}\s*[-–—~]\s*\d{3,4}\s*$/i;
const STOP_WORDS = new Set([
  'the', 'a', 'an', 'podcast', 'podcasts', 'show', 'with', 'official',
  'el', 'la', 'los', 'las', 'de', 'del', 'un', 'una', 'con', 'por', 'para', 'en', 'y',
]);

function _cleanTitleForMatch(s) {
  let t = String(s || '').normalize('NFC').toLowerCase()
    .replace(BUCKET_RANGE_RE, '')
    .replace(/\b(season|vol|part|temporada|episodio)\s*\d+\b/gi, '')
    .replace(/[^\p{L}\p{N}]+/gu, ' ')
    .trim();
  t = t.replace(/^(?:the|el|la|los|las)\s+/, '').replace(/\s+(podcasts?|show)$/, '').trim();
  return t;
}

function _tokensForMatch(s) {
  return _cleanTitleForMatch(s).split(/\s+/).filter(Boolean);
}

function titleTokensMatch(candidateTitle, platformTitle) {
  const cClean = _cleanTitleForMatch(candidateTitle);
  const pClean = _cleanTitleForMatch(platformTitle);
  if (!cClean || !pClean) return false;
  if (cClean === pClean) return true;

  // Also strip subtitle after ":" or " - " on candidate/platform for exact base match
  const cBase = _cleanTitleForMatch(String(candidateTitle || '').split(/[:：|—–]/)[0]);
  const pBase = _cleanTitleForMatch(String(platformTitle || '').split(/[:：|—–]/)[0]);
  if (cBase && pBase && cBase === pBase && cBase.length >= 4) return true;

  const cToks = _tokensForMatch(candidateTitle);
  const pToks = _tokensForMatch(platformTitle);
  if (!cToks.length || !pToks.length) return false;

  // Word-boundary exact token-sequence containment ONLY when shorter sequence has >=2 tokens
  const shorter = cToks.length <= pToks.length ? cToks : pToks;
  const longer = cToks.length <= pToks.length ? pToks : cToks;
  const sigShorter = shorter.filter((w) => !STOP_WORDS.has(w));
  if (sigShorter.length >= 2) {
    const shortStr = shorter.join(' ');
    const longStr = longer.join(' ');
    const re = new RegExp(`(?:^|\\s)${shortStr.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}(?:\\s|$)`);
    if (re.test(longStr)) return true;
  }

  // Significant-token Jaccard similarity >= 0.60 with at least 2 overlapping tokens
  const cSet = new Set(cToks.filter((w) => !STOP_WORDS.has(w)));
  const pSet = new Set(pToks.filter((w) => !STOP_WORDS.has(w)));
  if (!cSet.size || !pSet.size) return false;
  let inter = 0;
  for (const w of cSet) if (pSet.has(w)) inter++;
  const union = cSet.size + pSet.size - inter;
  if (inter >= 2 && union > 0 && (inter / union) >= 0.6) return true;
  // Single-word distinctive show title (e.g. "Radiolab", "Lore") only matches if exact token equals platform's sole/leading distinct token and length >= 4
  if (cSet.size === 1 && pSet.size === 1 && inter === 1 && [...cSet][0].length >= 4) return true;
  return false;
}

function classifyCoverage(matchedChannels, feedMeta = {}, thresholds = {}, nowMs = Date.now()) {
  const minRatio = thresholds.minRatio !== undefined ? Number(thresholds.minRatio) : 0.70;
  const staleLimit = thresholds.staleDays !== undefined ? Number(thresholds.staleDays) : 60;

  if (matchedChannels === null || matchedChannels === undefined) {
    return {
      status: 'unknown',
      present: null,
      hits: 0,
      best_ratio: null,
      best_ep_count: null,
      stale_days: null,
      latest_update: '',
      gap_summary: '探測失敗（禁止入選）',
    };
  }
  if (!Array.isArray(matchedChannels) || matchedChannels.length === 0) {
    return {
      status: 'absent',
      present: false,
      hits: 0,
      best_ratio: 0,
      best_ep_count: 0,
      stale_days: null,
      latest_update: '',
      gap_summary: '目標平台尚無同名頻道',
    };
  }

  const counts = matchedChannels
    .map((c) => (typeof c.episode_count === 'number' && Number.isFinite(c.episode_count) ? c.episode_count : null))
    .filter((n) => n !== null);
  const bucketMatches = matchedChannels.filter((c) => BUCKET_RANGE_RE.test(c.title || c.name || ''));
  let bestCount = null;
  if (counts.length > 0) {
    const maxSingle = Math.max(...counts);
    const bucketSum = bucketMatches.reduce((acc, c) => acc + (typeof c.episode_count === 'number' ? c.episode_count : 0), 0);
    bestCount = Math.max(maxSingle, bucketSum);
  }

  let newestMs = null;
  let newestStr = '';
  for (const c of matchedChannels) {
    if (!c.last_update) continue;
    const ms = Date.parse(c.last_update);
    if (!Number.isNaN(ms) && (newestMs === null || ms > newestMs)) {
      newestMs = ms;
      newestStr = new Date(ms).toISOString().slice(0, 10);
    }
  }
  const staleDays = newestMs !== null ? Math.max(0, Math.round((nowMs - newestMs) / 86400e3)) : null;

  const officialItems = Number(feedMeta.items || feedMeta.track_count || 0);
  const bestRatio = (bestCount !== null && officialItems > 0)
    ? Math.round((bestCount / officialItems) * 1000) / 1000
    : null;

  let officialRecent = Number(feedMeta.eps_week || 0) > 0;
  if (!officialRecent && feedMeta.latest) {
    const lms = Date.parse(String(feedMeta.latest));
    if (!Number.isNaN(lms) && (nowMs - lms) <= 90 * 86400e3) officialRecent = true;
  }

  const lowRatio = bestRatio !== null && bestRatio < minRatio;
  const tooStale = officialRecent && staleDays !== null && staleDays > staleLimit;

  if (lowRatio || tooStale) {
    const reasons = [];
    if (lowRatio) reasons.push(`平台覆蓋率 ${Math.round(bestRatio * 100)}% < ${Math.round(minRatio * 100)}% (${bestCount}/${officialItems})`);
    if (tooStale) reasons.push(`平台鏡像停更落後 ${staleDays} 天 > ${staleLimit} 天（平台最近更新 ${newestStr}）`);
    return {
      status: 'incomplete_or_stale',
      present: true,
      hits: matchedChannels.length,
      best_ratio: bestRatio,
      best_ep_count: bestCount,
      stale_days: staleDays,
      latest_update: newestStr,
      gap_summary: reasons.join('；'),
    };
  }

  return {
    status: 'complete',
    present: true,
    hits: matchedChannels.length,
    best_ratio: bestRatio,
    best_ep_count: bestCount,
    stale_days: staleDays,
    latest_update: newestStr,
    gap_summary: bestRatio !== null
      ? `已有完整鏡像（覆蓋 ${Math.round(bestRatio * 100)}%，距今 ${staleDays ?? '?'} 天）`
      : `已有同名頻道（${matchedChannels.length} 個，未取得缺口證據，保守略過）`,
  };
}

async function notify(text, click, title) {
  const raw = (process.env.NTFY_URL || '').trim();
  if (!raw) return;
  try {
    let root = 'https://ntfy.sh/';
    let topic = raw.replace(/^\/+|\/+$/g, '');
    if (raw.includes('://')) {
      const u = new URL(raw);
      const clean = u.pathname.replace(/^\/+|\/+$/g, '');
      if (!clean) return;
      const idx = clean.lastIndexOf('/');
      if (idx >= 0) {
        root = `${u.protocol}//${u.host}/${clean.slice(0, idx)}/`;
        topic = clean.slice(idx + 1);
      } else {
        root = `${u.protocol}//${u.host}/`;
        topic = clean;
      }
    }
    const payload = {
      topic,
      title: title || 'weekly curation',
      message: String(text || ''),
      priority: 3,
      tags: ['podcast'],
    };
    if (click) payload.click = String(click).trim();
    await fetch(root, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
  } catch (_) { /* silent */ }
}

// Daily check-in logical day boundary: 03:00 TPE (UTC+8) = 19:00 UTC.
// Shifting UTC by +5h maps [19:00 UTC .. next 18:59 UTC] onto the matching YYYY-MM-DD.
function logicalDay(nowMs = Date.now()) {
  return new Date(nowMs + 5 * 3600e3).toISOString().slice(0, 10);
}

// Parse GET/POST /api/v3/user/checkin response.
// Real API returns flat JSON: { ischeckin, checkin_date, ... }.
// Safely falls back to wrapped { data: ... } (mock / legacy portals).
function parseCheckinStatus(body, day = logicalDay()) {
  if (!body || typeof body !== 'object') {
    return { checked: false, checkinDate: null, isCheckin: false, hasFlag: false, hasFields: false };
  }
  let payload = body;
  if (body.ischeckin === undefined && body.checkin_date === undefined &&
      Object.prototype.hasOwnProperty.call(body, 'data')) {
    if (body.data === false || body.data === 'false' || body.data === null ||
        typeof body.data !== 'object') {
      return { checked: false, checkinDate: null, isCheckin: false, hasFlag: true, hasFields: true };
    }
    payload = body.data;
  }
  const checkinDate = typeof payload.checkin_date === 'string' && payload.checkin_date.trim()
    ? payload.checkin_date.trim().slice(0, 10)
    : null;
  const hasFlag = payload.ischeckin !== undefined;
  const isCheckin = payload.ischeckin === true || payload.ischeckin === 'true' || payload.ischeckin === 1;
  let checked = false;
  if (hasFlag) {
    checked = isCheckin && checkinDate === day;
  } else if (checkinDate) {
    checked = checkinDate === day;
  }
  return { checked, checkinDate, isCheckin, hasFlag, hasFields: hasFlag || checkinDate !== null };
}

// Parse daily share bonus POST response (E.shareBonus).
// Server returns HTTP 200 { msg, share_date, golds: <total_balance> } on first claim of the logical day,
// and HTTP 403 { msg, share_date, golds: <total_balance> } on subsequent claims of the same logical day.
// Strictly honors the 03:00 TPE logical day boundary: stale yesterday dates, HTML/empty/non-JSON bodies,
// error wrappers, or 200/403 without a matching share_date MUST NOT be treated as claimed today.
function parseShareBonusStatus(code, body, day = logicalDay()) {
  const obj = typeof body === 'string' ? jparse(body) : body;
  let payload = (obj && typeof obj === 'object' && !Array.isArray(obj)) ? obj : null;
  if (payload && payload.share_date === undefined && payload.golds === undefined &&
      payload.data && typeof payload.data === 'object' && !Array.isArray(payload.data)) {
    payload = payload.data;
  }
  const shareDate = (payload && typeof payload.share_date === 'string' && payload.share_date.trim())
    ? payload.share_date.trim().slice(0, 10)
    : null;
  const golds = (payload && typeof payload.golds === 'number' && Number.isFinite(payload.golds))
    ? payload.golds
    : null;
  const isErrObj = (o) => Boolean(
    o && typeof o === 'object' && (
      (typeof o.status === 'number' && o.status >= 400) ||
      (typeof o.code === 'number' && o.code >= 400) ||
      o.success === false ||
      o.ok === false ||
      (typeof o.errno === 'number' && o.errno !== 0) ||
      (typeof o.errcode === 'number' && o.errcode !== 0) ||
      Boolean(o.error)
    )
  );
  const hasErr = isErrObj(obj) || isErrObj(payload);

  if (code === 200) {
    if (!payload) {
      return { ok: false, claimed: false, already: false, status: 'invalid_200', shareDate: null, golds: null };
    }
    if (hasErr) {
      return { ok: false, claimed: false, already: false, status: 'error_payload', shareDate, golds };
    }
    if (shareDate) {
      if (shareDate === day) {
        return { ok: true, claimed: true, already: false, status: 'claimed', shareDate, golds };
      }
      return { ok: false, claimed: false, already: false, status: 'stale_date', shareDate, golds };
    }
    return { ok: false, claimed: false, already: false, status: 'unverified_200', shareDate: null, golds };
  }
  if (code === 403) {
    if (shareDate === day) {
      return { ok: true, claimed: false, already: true, status: 'already_claimed', shareDate, golds };
    }
    if (shareDate) {
      return { ok: false, claimed: false, already: false, status: 'stale_403', shareDate, golds };
    }
    return { ok: false, claimed: false, already: false, status: 'unverified_403', shareDate: null, golds };
  }
  return { ok: false, claimed: false, already: false, status: `http_${code || 0}`, shareDate, golds };
}

async function claimShareBonus(id, cred, shape, opts = {}) {
  const mu = SHARE_UNITS.includes(id) ? mobileUnit(id) : null;
  if (!mu) {
    return {
      ok: false, code: 0, claimed: false, already: false,
      status: 'unsupported_unit', shareDate: null, golds: null,
    };
  }
  const day = opts.day || logicalDay();
  const primary = opts.portal || E.portal;
  const portals = Array.isArray(opts.portals) && opts.portals.length
    ? opts.portals
    : [primary, ...PORTALS.filter((p) => p !== primary)];
  const retries = Math.max(1, opts.retries !== undefined ? Number(opts.retries) : 2);
  const sleepMs = opts.sleepMs !== undefined ? Number(opts.sleepMs) : 3000;
  const timeout = opts.timeout !== undefined ? Number(opts.timeout) : 40000;
  const callFn = opts.callFn || ((m, rel, b, h, t, p) => (module.exports.call || call)(m, rel, b, h, t, p));
  const sleepFn = opts.sleepFn || ((ms) => (module.exports.sleep || sleep)(ms));

  let last = {
    ok: false, code: 0, claimed: false, already: false,
    status: 'error', shareDate: null, golds: null,
  };
  for (let k = 0; k < retries; k++) {
    for (const portal of portals) {
      try {
        const r = await callFn('POST', E.shareBonus, null, hdrs(mu, E.shareBonus, cred, shape), timeout, portal);
        const parsed = parseShareBonusStatus(r ? r.code : 0, r ? r.text : '', day);
        last = Object.assign({ code: r ? r.code : 0 }, parsed);
        if (parsed.ok) return last;
        // Stale logical-day date: both portals share the same server clock; don't hammer alt portal in same attempt
        if (parsed.status === 'stale_date' || parsed.status === 'stale_403') break;
      } catch (_) {
        last = {
          ok: false, code: 0, claimed: false, already: false,
          status: 'network_error', shareDate: null, golds: null,
        };
      }
    }
    if (k < retries - 1 && sleepMs > 0) {
      await sleepFn(sleepMs * (k + 1));
    }
  }
  return last;
}

function readPolicies() {
  try {
    return JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'policies', 'policies.json'), 'utf8'));
  } catch (_) { return { policy_version: 0, pacing: {} }; }
}

module.exports = {
  E, PORTALS, WEB_PORTALS, UNITS, MOBILE_TAGS, SHARE_UNITS,
  sleep, MOCK, unit, mobileUnit, ua, sign, hdrs, call, jparse, digKey,
  shapes, login, lockShape, hunt, channelDetail, extractChannelGroup,
  titleTokensMatch, classifyCoverage, notify, logicalDay, parseCheckinStatus,
  parseShareBonusStatus, claimShareBonus, readPolicies, B,
};
