'use strict';
/* ting_audit.cjs — decoupled read-only private-channel JSON audit sidecar for patrol.
 * Queries /api/v4/ting/channel/uploads/0 and /api/v4/ting/articles/{cid}/{page} across
 * managed accounts, producing an ephemeral sanitized JSON summary (/tmp/ting_audit.json)
 * consumed optionally by podcast/patrol.py (keeps media_core.py 100% pure Python).
 * Strictly read-only GET; never commits output to git; strips PII and upstream hostnames. */
const fs = require('fs');
const path = require('path');
const X = require('../lib/eudic.cjs');

const OUT_PATH = process.env.TING_AUDIT_OUT || '/tmp/ting_audit.json';
const MAX_PAGES_PER_CH = Math.max(1, Number(process.env.TING_AUDIT_MAX_PAGES || 10));
const PAGE_SIZE = 100;
const VALID_UNITS = new Set(['a', 'b']);

/* Parse PROTECTED_CHANNEL_IDS / MANAGED_CHANNEL_IDS from comma/whitespace/semicolon-separated
 * strings, JSON arrays (strings or channel objects), JSON objects ({channel_ids|protected_ids|
 * managed_ids|ids|channels|items|uuids}), malformed/trailing-comma JSON, arrays, or Sets.
 * Always normalizes IDs to trimmed lowercase strings so case/format quirks cannot bypass filtering. */
function parseIdList(raw) {
  const out = new Set();
  if (!raw) return out;
  const cleanStr = (v) => String(v)
    .replace(/[\uFEFF\u200B]/g, '')
    .trim()
    .replace(/^['"`]+|['"`]+$/g, '')
    .trim()
    .toLowerCase();
  const addVal = (v) => {
    if (v === null || v === undefined) return;
    if (typeof v === 'object') {
      if (v instanceof Set || Array.isArray(v)) {
        for (const item of v) addVal(item);
        return;
      }
      for (const id of channelIdsOf(v)) out.add(id);
      return;
    }
    const s = cleanStr(v);
    if (s) out.add(s);
  };
  if (raw instanceof Set || Array.isArray(raw)) {
    for (const item of raw) addVal(item);
    return out;
  }
  const text = String(raw).replace(/[\uFEFF\u200B]/g, '').trim();
  if (!text) return out;
  if (text.startsWith('[') || text.startsWith('{')) {
    const parsed = X.jparse(text);
    if (Array.isArray(parsed)) {
      for (const item of parsed) addVal(item);
      return out;
    }
    if (parsed && typeof parsed === 'object') {
      const objKeys = ['channel_ids', 'protected_ids', 'managed_ids', 'ids', 'channels', 'items', 'uuids'];
      let matchedAny = false;
      for (const k of objKeys) {
        if (Array.isArray(parsed[k])) {
          matchedAny = true;
          for (const item of parsed[k]) addVal(item);
        }
      }
      if (matchedAny) return out;
      // Fallback: if single-key or custom-key JSON object contains arrays of IDs, harvest them
      for (const val of Object.values(parsed)) {
        if (Array.isArray(val)) {
          matchedAny = true;
          for (const item of val) addVal(item);
        }
      }
      if (matchedAny) return out;
    }
  }
  // Robust token fallback: also strips stray JSON brackets/braces from malformed/trailing-comma JSON
  for (const part of text.split(/[\s,;[\]{}]+/)) {
    const trimmed = part.trim();
    if (!trimmed) continue;
    // Skip malformed JSON key tokens like `"protected_ids":` or take value after `key:value`
    if (trimmed.endsWith(':')) continue;
    const colonIdx = trimmed.indexOf(':');
    const candidate = (colonIdx > 0 && /^['"]?[a-zA-Z0-9_-]+['"]?$/.test(trimmed.slice(0, colonIdx)))
      ? trimmed.slice(colonIdx + 1)
      : trimmed;
    addVal(candidate);
  }
  return out;
}

function primaryChannelId(ch) {
  if (!ch || typeof ch !== 'object') return '';
  for (const k of ['uuid', 'id', 'channel_id', 'cid', 'Uuid', 'Id', 'ChannelId']) {
    const v = ch[k];
    if (v !== undefined && v !== null) {
      const s = String(v).trim();
      if (s) return s;
    }
  }
  return '';
}

function channelIdsOf(ch) {
  if (!ch || typeof ch !== 'object') return [];
  const ids = [];
  for (const k of ['cid', 'uuid', 'id', 'channel_id', 'Id', 'Uuid', 'ChannelId']) {
    const v = ch[k];
    if (v !== undefined && v !== null) {
      const s = String(v).trim().toLowerCase();
      if (s && !ids.includes(s)) ids.push(s);
    }
  }
  return ids;
}

function parentIdsOf(ch) {
  if (!ch || typeof ch !== 'object') return [];
  const ids = [];
  for (const k of ['parent_uuid', 'parent_id', 'group_id', 'ParentUuid', 'ParentId', 'GroupId']) {
    const v = ch[k];
    if (v !== undefined && v !== null) {
      const s = String(v).trim().toLowerCase();
      if (s && !ids.includes(s)) ids.push(s);
    }
  }
  return ids;
}

function isProtectedChannel(ch, protectedSet) {
  if (!protectedSet || protectedSet.size === 0) return false;
  for (const id of channelIdsOf(ch)) {
    if (protectedSet.has(id)) return true;
  }
  for (const pid of parentIdsOf(ch)) {
    if (protectedSet.has(pid)) return true;
  }
  return false;
}

function parseCliArgs(argv = process.argv.slice(2), env = process.env) {
  let unit = (String((env && env.TING_AUDIT_UNIT) || '').trim() || 'a').toLowerCase();
  let outPath = (env && env.TING_AUDIT_OUT) || OUT_PATH;
  const args = Array.isArray(argv) ? argv : [];
  for (let i = 0; i < args.length; i++) {
    const a = String(args[i] || '');
    if (a === '--unit' || a === '-u') {
      unit = String(args[++i] || '').trim().toLowerCase();
    } else if (a.startsWith('--unit=')) {
      unit = a.slice('--unit='.length).trim().toLowerCase();
    } else if (a === '--out' || a === '-o') {
      outPath = String(args[++i] || '').trim() || outPath;
    } else if (a.startsWith('--out=')) {
      outPath = a.slice('--out='.length).trim() || outPath;
    }
  }
  if (!VALID_UNITS.has(unit)) {
    throw new Error(`unsupported --unit "${unit}" (expected: a or b)`);
  }
  return { unit, outPath };
}

function parseChannelMeta(metaRaw) {
  const obj = typeof metaRaw === 'string' ? X.jparse(metaRaw) : metaRaw;
  if (!obj || typeof obj !== 'object') {
    return {
      has_audited: null,
      public_count: null,
      private_count: null,
      media_count: null,
      word_count: null,
      file_size: null,
    };
  }
  const num = (v) => (typeof v === 'number' && Number.isFinite(v) ? v : null);
  return {
    has_audited: typeof obj.HasAudited === 'boolean' ? obj.HasAudited : null,
    public_count: num(obj.ArticleCount),
    private_count: num(obj.PrivateArticleCount),
    media_count: num(obj.MediaArticleCount),
    word_count: num(obj.WordCount),
    file_size: num(obj.FileSize),
  };
}

function activePrefixesFromPolicy(pol) {
  const pits = (pol && pol.pipeline && Array.isArray(pol.pipeline.pits)) ? pol.pipeline.pits : [];
  const prefixes = [];
  let bulActive = false;
  for (const p of pits) {
    if (!p || p.status === 'paused') continue;
    if (p.family === 'bulwark') bulActive = true;
    const pref = String(p.prefix || '').trim();
    if (pref && !prefixes.includes(pref)) prefixes.push(pref);
  }
  return { prefixes, bulActive };
}

function filterFleetChannels(uploads, prefixes, bulCid = '', bulActive = false, opts = {}) {
  const list = Array.isArray(uploads) ? uploads : [];
  const prefs = Array.isArray(prefixes) ? prefixes.filter(Boolean) : [];
  const protectedSet = parseIdList(
    opts && opts.protectedIds !== undefined ? opts.protectedIds : process.env.PROTECTED_CHANNEL_IDS
  );
  const managedSet = parseIdList(
    opts && opts.managedIds !== undefined ? opts.managedIds : process.env.MANAGED_CHANNEL_IDS
  );
  const hasManagedWhitelist = managedSet.size > 0;
  const bulCidNorm = String(bulCid || '').trim().toLowerCase();
  const out = [];
  for (const ch of list) {
    if (!ch || typeof ch !== 'object') continue;
    // Hard privacy lock: protected channels/groups (and child channels of protected groups)
    // are ALWAYS dropped in memory first, regardless of prefix match, bulCid, or managed whitelist.
    if (isProtectedChannel(ch, protectedSet)) continue;
    // item_type === 1 = regular channel (item_type === 7 = group)
    if (ch.item_type !== undefined && Number(ch.item_type) !== 1) continue;
    const cid = primaryChannelId(ch);
    const title = String(ch.title || ch.name || ch.Name || '').trim();
    if (!cid || !title) continue;
    if (hasManagedWhitelist) {
      const inManaged = channelIdsOf(ch).some((id) => managedSet.has(id));
      if (!inManaged) continue;
      out.push(ch);
      continue;
    }
    const matched = (prefs.length === 0)
      || prefs.some((p) => title.startsWith(p))
      || (bulActive && bulCidNorm && channelIdsOf(ch).includes(bulCidNorm));
    if (matched) out.push(ch);
  }
  return out;
}

function extractArticleCreatedAt(ep) {
  if (!ep || typeof ep !== 'object') return null;
  let raw = ep.create_time ?? ep.created_at ?? ep.add_time ?? ep.publish_time
    ?? ep.sort_time ?? ep.update_time ?? ep.last_update ?? ep.media_time
    ?? ep.upload_time ?? ep.createtime ?? ep.addtime ?? ep.date ?? ep.time ?? null;
  if (raw === null || raw === undefined || raw === '') {
    const u = String(ep.image_url_thumbnail || ep.image_url_origin || '');
    const m = u.match(/[?&]stamp=(\d{10,13})/);
    if (m) raw = Number(m[1]);
  }
  if (raw === null || raw === undefined || raw === '') return null;
  if (typeof raw === 'number' && Number.isFinite(raw) && raw > 0) {
    const ms = raw > 1e12 ? raw : raw * 1000;
    const d = new Date(ms);
    if (!Number.isNaN(d.getTime()) && d.getUTCFullYear() >= 2000 && d.getUTCFullYear() <= 2100) {
      return d.toISOString();
    }
    return null;
  }
  const s = String(raw).trim();
  if (!s) return null;
  if (/^\d{10,13}$/.test(s)) {
    const num = Number(s);
    const ms = num > 1e12 ? num : num * 1000;
    const d = new Date(ms);
    if (!Number.isNaN(d.getTime()) && d.getUTCFullYear() >= 2000 && d.getUTCFullYear() <= 2100) {
      return d.toISOString();
    }
  }
  const isoCand = /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(s) ? s.replace(' ', 'T') + 'Z' : s;
  const parsed = Date.parse(isoCand);
  if (!Number.isNaN(parsed)) {
    const d = new Date(parsed);
    if (d.getUTCFullYear() >= 2000 && d.getUTCFullYear() <= 2100) {
      return d.toISOString();
    }
  }
  return s.slice(0, 32);
}

function auditArticles(articles) {
  const list = Array.isArray(articles) ? articles : [];
  const noAudioMids = [];
  const missingLrcMids = [];
  const missingThumbMids = [];
  const articleTimes = {};
  const articleTitles = {};
  const articlesBrief = [];
  let latestItemId = '';
  let missingThumbCount = 0;
  for (const ep of list) {
    if (!ep || typeof ep !== 'object') continue;
    const mid = String(ep.uuid || ep.id || '').trim();
    if (!mid) continue;
    if (!latestItemId) latestItemId = mid;
    const fullTitle = String(ep.title || '').trim();
    const title = fullTitle.slice(0, 60);
    if (fullTitle) articleTitles[mid] = fullTitle.slice(0, 120);
    const createdAt = extractArticleCreatedAt(ep);
    if (createdAt) articleTimes[mid] = createdAt;
    const missingAudio = ep.has_audio === false
      || (!ep.has_audio && !Number(ep.duration || 0) && !Number(ep.file_size || 0));
    if (missingAudio) {
      const rec = { mid, title };
      if (createdAt) rec.created_at = createdAt;
      if (noAudioMids.length === 0) rec.sample_keys = Object.keys(ep).slice(0, 25);
      noAudioMids.push(rec);
    } else if (!Number(ep.word_count || 0)) {
      // Only episodes with valid audio are eligible for AI subtitle generation
      missingLrcMids.push(mid);
    }
    const thumb = String(ep.image_url_thumbnail || '').trim();
    const bare = !thumb || thumb.includes('default.png');
    if (bare) {
      missingThumbCount++;
      if (missingThumbMids.length < 20) missingThumbMids.push({ mid, title });
    }
    articlesBrief.push({
      mid,
      title: fullTitle.slice(0, 160),
      bare,
      has_audio: !missingAudio,
    });
  }
  const out = {
    audited_articles: list.length,
    latest_item_id: latestItemId,
    no_audio_mids: noAudioMids,
    missing_lrc_mids: missingLrcMids,
    missing_thumb_count: missingThumbCount,
    missing_thumb_mids: missingThumbMids,
    articles: articlesBrief,
  };
  if (Object.keys(articleTimes).length > 0) {
    out.article_times = articleTimes;
  }
  if (Object.keys(articleTitles).length > 0) {
    out.article_titles = articleTitles;
  }
  return out;
}

function credsForAccount(acct, env = process.env) {
  const key = String(acct || 'main').trim().toLowerCase() || 'main';
  let user = '';
  let pass = '';
  if (key === 'main') {
    user = env.SVC_USER || '';
    pass = env.SVC_PASS || '';
  } else {
    const up = key.toUpperCase();
    user = env[`SVC_USER__${up}`] || env[`${up}_SVC_USER`] || '';
    pass = env[`SVC_PASS__${up}`] || env[`${up}_SVC_PASS`] || '';
  }
  if ((!user || !pass) && env.FLEET_ACCTS_JSON) {
    try {
      const parsed = JSON.parse(String(env.FLEET_ACCTS_JSON));
      if (parsed && typeof parsed === 'object') {
        const hit = parsed[key] || parsed[acct] || null;
        if (hit && typeof hit === 'object') {
          user = user || String(hit.user || hit.svc_user || hit.username || '').trim();
          pass = pass || String(hit.pass || hit.password || hit.svc_pass || '').trim();
        }
      }
    } catch (_) {
      // Ignore malformed JSON; keep legacy env fallback
    }
  }
  return { user, pass };
}

async function fetchChannelArticlesDetailed(u, cred, shape, portal, cid, opts = {}) {
  const callFn = opts.callFn || ((m, rel, b, h) => X.call(m, rel, b, h, 30000, portal));
  const sleepMs = opts.sleepMs !== undefined ? opts.sleepMs : 250;
  const maxPages = opts.maxPages || MAX_PAGES_PER_CH;
  const pageRetries = opts.pageRetries !== undefined ? opts.pageRetries : 2;
  const all = [];
  const seen = new Set();
  let fetchOk = true;
  let partial = false;
  let error = null;
  let pagesFetched = 0;

  for (let page = 0; page < maxPages; page++) {
    const rel = `/api/v4/ting/articles/${encodeURIComponent(cid)}/${page}?page_size=${PAGE_SIZE}&sort=0`;
    let r = null;
    let lastErr = null;
    for (let attempt = 0; attempt < Math.max(1, pageRetries); attempt++) {
      try {
        r = await callFn('GET', rel, null, X.hdrs(u, rel, cred, shape));
        if (r && r.code === 200) break;
        lastErr = `http_${r ? r.code : 0}`;
        if (r && r.code < 500 && r.code !== 429) break;
      } catch (e) {
        lastErr = String(e.message || e).slice(0, 80);
        r = null;
      }
      if (attempt < pageRetries - 1 && sleepMs > 0) await X.sleep(sleepMs * 2);
    }
    if (!r || r.code !== 200) {
      fetchOk = false;
      partial = page > 0;
      error = lastErr || 'fetch_failed';
      break;
    }
    pagesFetched++;
    const parsed = X.jparse(r.text);
    const items = Array.isArray(parsed)
      ? parsed
      : (parsed && Array.isArray(parsed.items) ? parsed.items : []);
    if (!items.length) break;
    let added = 0;
    for (const it of items) {
      const mid = String((it && (it.uuid || it.id)) || '');
      if (mid && !seen.has(mid)) {
        seen.add(mid);
        all.push(it);
        added++;
      }
    }
    if (items.length < PAGE_SIZE || added === 0) break;
    if (page === maxPages - 1) {
      partial = true;
    }
    if (sleepMs > 0) await X.sleep(sleepMs);
  }
  return { items: all, fetch_ok: fetchOk, partial, pages_fetched: pagesFetched, error };
}

async function fetchChannelArticles(u, cred, shape, portal, cid, opts = {}) {
  const res = await fetchChannelArticlesDetailed(u, cred, shape, portal, cid, opts);
  return res.items;
}

async function auditAccount(acct, creds, scope, opts = {}) {
  if (!creds.user || !creds.pass) {
    return { ok: false, skipped: true, reason: 'no_creds', channels: [] };
  }
  const unitId = String(opts.unit || (scope && scope.unit) || 'a').trim().toLowerCase();
  const protectedSet = parseIdList(
    opts.protectedIds !== undefined
      ? opts.protectedIds
      : ((scope && scope.protectedIds !== undefined) ? scope.protectedIds : process.env.PROTECTED_CHANNEL_IDS)
  );
  const managedSet = parseIdList(
    opts.managedIds !== undefined
      ? opts.managedIds
      : ((scope && scope.managedIds !== undefined) ? scope.managedIds : process.env.MANAGED_CHANNEL_IDS)
  );
  // Fail-closed privacy hard-lock: NEVER audit main's Spanish (unit='b') uploads when
  // PROTECTED_CHANNEL_IDS is absent/empty, preventing accidental secret-misconfig exposure.
  if (String(acct || '').trim().toLowerCase() === 'main' && unitId === 'b' && protectedSet.size === 0) {
    return {
      ok: false,
      skipped: true,
      reason: 'protected_ids_required_for_main_es',
      uploads_total: 0,
      protected_filtered: 0,
      fleet_channels: 0,
      channels: [],
    };
  }
  const loginFn = opts.loginFn || ((u, p, id, tries, portal) => X.login(u, p, id, tries, portal));
  const lockShapeFn = opts.lockShapeFn || ((u, cred, portal) => X.lockShape(u, cred, portal));
  const callFn = opts.callFn || ((m, rel, b, h, t, portal) => X.call(m, rel, b, h, t, portal));

  let sess = null;
  let portalUsed = null;
  for (const portal of (opts.portals || X.PORTALS)) {
    sess = await loginFn(creds.user, creds.pass, unitId, 3, portal);
    if (sess) { portalUsed = portal; break; }
  }
  if (!sess) {
    return { ok: false, skipped: false, reason: 'login_failed', channels: [] };
  }
  const shape = await lockShapeFn(sess.u, sess.cred, portalUsed);
  if (!shape) {
    return { ok: false, skipped: false, reason: 'shape_failed', channels: [] };
  }
  const upRel = '/api/v4/ting/channel/uploads/0?page_size=9999';
  const ur = await callFn('GET', upRel, null, X.hdrs(sess.u, upRel, sess.cred, shape), 30000, portalUsed);
  if (ur.code !== 200) {
    return { ok: false, skipped: false, reason: `uploads_http_${ur.code}`, channels: [] };
  }
  const uploads = X.jparse(ur.text);
  const arr = Array.isArray(uploads) ? uploads : ((uploads && uploads.items) || []);
  // Strip all protected private channels/groups in memory BEFORE any further processing or article fetch
  let protectedFiltered = 0;
  const visibleUploads = [];
  for (const ch of arr) {
    if (!ch || typeof ch !== 'object') continue;
    if (isProtectedChannel(ch, protectedSet)) {
      protectedFiltered++;
      continue;
    }
    visibleUploads.push(ch);
  }
  const fleetChs = filterFleetChannels(
    visibleUploads,
    scope && scope.prefixes,
    (scope && scope.bulCid) || '',
    Boolean(scope && scope.bulActive),
    { protectedIds: protectedSet, managedIds: managedSet }
  );
  const channels = [];
  for (const ch of fleetChs) {
    const cid = primaryChannelId(ch);
    const title = String(ch.title || ch.name || ch.Name || '').trim();
    const meta = parseChannelMeta(ch.meta);
    const chTimes = {};
    const chLatest = extractArticleCreatedAt({ create_time: ch.media_latest_time || ch.update_time || ch.create_time });
    if (chLatest) chTimes.media_latest_time = chLatest;
    try {
      const fetched = await fetchChannelArticlesDetailed(sess.u, sess.cred, shape, portalUsed, cid, opts);
      const artAudit = auditArticles(fetched.items);
      channels.push(Object.assign(
        { cid, title, acct, fetch_ok: fetched.fetch_ok, partial: fetched.partial },
        fetched.error ? { fetch_error: fetched.error } : {},
        chTimes,
        meta,
        artAudit
      ));
    } catch (ce) {
      channels.push(Object.assign(
        {
          cid,
          title,
          acct,
          fetch_ok: false,
          partial: false,
          fetch_error: String(ce.message || ce).slice(0, 80),
          audited_articles: 0,
          no_audio_mids: [],
          missing_lrc_mids: [],
          missing_thumb_count: 0,
        },
        meta
      ));
    }
    if (opts.sleepMs !== 0) await X.sleep(200);
  }
  return {
    ok: true,
    uploads_total: visibleUploads.length,
    protected_filtered: protectedFiltered,
    fleet_channels: channels.length,
    channels,
  };
}

function buildAuditReport(accountResults, snapshotStartedAt = null, opts = {}) {
  const protectedSet = parseIdList(
    opts && opts.protectedIds !== undefined ? opts.protectedIds : process.env.PROTECTED_CHANNEL_IDS
  );
  const managedSet = parseIdList(
    opts && opts.managedIds !== undefined ? opts.managedIds : process.env.MANAGED_CHANNEL_IDS
  );
  const hasManagedWhitelist = managedSet.size > 0;
  const accounts = {};
  const byCid = {};
  const byTitle = {};
  for (const [acct, res] of Object.entries(accountResults || {})) {
    let emitted = 0;
    let extraProtectedFiltered = 0;
    for (const ch of ((res && res.channels) || [])) {
      const cid = primaryChannelId(ch);
      if (!ch || !cid) continue;
      if (isProtectedChannel(ch, protectedSet)) {
        extraProtectedFiltered++;
        continue;
      }
      if (hasManagedWhitelist && !channelIdsOf(ch).some((id) => managedSet.has(id))) {
        continue;
      }
      byCid[cid] = ch;
      if (ch.title && !byTitle[ch.title]) byTitle[ch.title] = cid;
      emitted++;
    }
    accounts[acct] = {
      ok: Boolean(res && res.ok),
      skipped: Boolean(res && res.skipped),
      reason: (res && res.reason) || null,
      uploads_total: (res && res.uploads_total) || 0,
      protected_filtered: ((res && res.protected_filtered) || 0) + extraProtectedFiltered,
      fleet_channels: emitted,
    };
  }
  const nowIso = new Date().toISOString();
  const report = {
    v: 1,
    snapshot_started_at: snapshotStartedAt || nowIso,
    at: nowIso,
    accounts,
    by_cid: byCid,
    by_title: byTitle,
  };
  if (opts && opts.unit) report.unit = opts.unit;
  return report;
}

async function main() {
  const snapshotStartedAt = new Date().toISOString();
  const { unit: unitId, outPath } = parseCliArgs(process.argv.slice(2), process.env);
  const protectedSet = parseIdList(process.env.PROTECTED_CHANNEL_IDS);
  const managedSet = parseIdList(process.env.MANAGED_CHANNEL_IDS);
  const pol = X.readPolicies();
  const managed = (pol.allocation && Array.isArray(pol.allocation.managed_accounts))
    ? pol.allocation.managed_accounts
    : ['main', 'fleet6591'];
  const accts = Array.from(new Set(['main', ...managed]));
  const { prefixes, bulActive } = activePrefixesFromPolicy(pol);
  const scope = {
    unit: unitId,
    prefixes,
    bulActive,
    bulCid: process.env.PODCAST_CID || '',
    protectedIds: protectedSet,
    managedIds: managedSet,
  };

  console.log(`[ting-audit] unit=${unitId} protected_ids=${protectedSet.size} managed_ids=${managedSet.size}`);
  const results = {};
  for (const acct of accts) {
    try {
      const creds = credsForAccount(acct);
      results[acct] = await auditAccount(acct, creds, scope, { unit: unitId });
      const r = results[acct];
      console.log(`[ting-audit] ${acct}: ok=${r.ok} uploads=${r.uploads_total || 0} protected_filtered=${r.protected_filtered || 0} fleet=${r.fleet_channels || 0}${r.reason ? ' (' + r.reason + ')' : ''}`);
    } catch (e) {
      results[acct] = { ok: false, reason: String(e.message || e).slice(0, 100), channels: [] };
      console.log(`[ting-audit] ${acct} error: ${results[acct].reason}`);
    }
  }

  const report = buildAuditReport(results, snapshotStartedAt, {
    unit: unitId,
    protectedIds: protectedSet,
    managedIds: managedSet,
  });
  fs.mkdirSync(path.dirname(outPath), { recursive: true });
  fs.writeFileSync(outPath, JSON.stringify(report, null, 1));
  const chCount = Object.keys(report.by_cid).length;
  const allNoAud = Object.values(report.by_cid).flatMap((c) => c.no_audio_mids || []);
  const noAud = allNoAud.length;
  const noLrc = Object.values(report.by_cid).reduce((a, c) => a + (c.missing_lrc_mids || []).length, 0);
  console.log(`[ting-audit] wrote ${outPath}: ${chCount} channels, no_audio=${noAud}, missing_lrc=${noLrc}`);
  if (noAud > 0) {
    const withTs = allNoAud.filter((x) => x && x.created_at).length;
    const sample = allNoAud[0] || {};
    console.log(`[ting-audit] no_audio diag: with_created_at=${withTs}/${noAud} sample_ts=${sample.created_at || 'none'} keys=${(sample.sample_keys || []).join(',')}`);
  }
}

if (require.main === module) {
  main().catch((e) => {
    console.error('[ting-audit] FATAL:', String(e.message || e).slice(0, 200));
    process.exit(1);
  });
}

module.exports = {
  parseIdList,
  primaryChannelId,
  channelIdsOf,
  parentIdsOf,
  isProtectedChannel,
  parseCliArgs,
  parseChannelMeta,
  activePrefixesFromPolicy,
  filterFleetChannels,
  extractArticleCreatedAt,
  auditArticles,
  credsForAccount,
  fetchChannelArticlesDetailed,
  fetchChannelArticles,
  auditAccount,
  buildAuditReport,
};
