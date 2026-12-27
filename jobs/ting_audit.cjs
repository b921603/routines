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

function filterFleetChannels(uploads, prefixes, bulCid = '', bulActive = false) {
  const list = Array.isArray(uploads) ? uploads : [];
  const prefs = Array.isArray(prefixes) ? prefixes.filter(Boolean) : [];
  const out = [];
  for (const ch of list) {
    if (!ch || typeof ch !== 'object') continue;
    // item_type === 1 = regular channel (item_type === 7 = group)
    if (ch.item_type !== undefined && Number(ch.item_type) !== 1) continue;
    const cid = String(ch.uuid || ch.id || '').trim();
    const title = String(ch.title || ch.name || '').trim();
    if (!cid || !title) continue;
    const matched = (prefs.length === 0)
      || prefs.some((p) => title.startsWith(p))
      || (bulActive && bulCid && cid === bulCid);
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
  let missingThumbCount = 0;
  for (const ep of list) {
    if (!ep || typeof ep !== 'object') continue;
    const mid = String(ep.uuid || ep.id || '').trim();
    if (!mid) continue;
    const title = String(ep.title || '').trim().slice(0, 60);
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
    if (!thumb || thumb.includes('default.png')) {
      missingThumbCount++;
      if (missingThumbMids.length < 20) missingThumbMids.push({ mid, title });
    }
  }
  const out = {
    audited_articles: list.length,
    no_audio_mids: noAudioMids,
    missing_lrc_mids: missingLrcMids,
    missing_thumb_count: missingThumbCount,
    missing_thumb_mids: missingThumbMids,
  };
  if (Object.keys(articleTimes).length > 0) {
    out.article_times = articleTimes;
  }
  return out;
}

function credsForAccount(acct, env = process.env) {
  if (acct === 'main') {
    return { user: env.SVC_USER || '', pass: env.SVC_PASS || '' };
  }
  const up = String(acct || '').toUpperCase();
  return {
    user: env[`SVC_USER__${up}`] || env[`${up}_SVC_USER`] || '',
    pass: env[`SVC_PASS__${up}`] || env[`${up}_SVC_PASS`] || '',
  };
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
  let sess = null;
  let portalUsed = null;
  for (const portal of (opts.portals || X.PORTALS)) {
    sess = await X.login(creds.user, creds.pass, 'a', 3, portal);
    if (sess) { portalUsed = portal; break; }
  }
  if (!sess) {
    return { ok: false, skipped: false, reason: 'login_failed', channels: [] };
  }
  const shape = await X.lockShape(sess.u, sess.cred, portalUsed);
  if (!shape) {
    return { ok: false, skipped: false, reason: 'shape_failed', channels: [] };
  }
  const upRel = '/api/v4/ting/channel/uploads/0?page_size=9999';
  const ur = await X.call('GET', upRel, null, X.hdrs(sess.u, upRel, sess.cred, shape), 30000, portalUsed);
  if (ur.code !== 200) {
    return { ok: false, skipped: false, reason: `uploads_http_${ur.code}`, channels: [] };
  }
  const uploads = X.jparse(ur.text);
  const arr = Array.isArray(uploads) ? uploads : ((uploads && uploads.items) || []);
  const fleetChs = filterFleetChannels(arr, scope.prefixes, scope.bulCid, scope.bulActive);
  const channels = [];
  for (const ch of fleetChs) {
    const cid = String(ch.uuid || ch.id || '').trim();
    const title = String(ch.title || ch.name || '').trim();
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
    uploads_total: arr.length,
    fleet_channels: channels.length,
    channels,
  };
}

function buildAuditReport(accountResults, snapshotStartedAt = null) {
  const accounts = {};
  const byCid = {};
  const byTitle = {};
  for (const [acct, res] of Object.entries(accountResults || {})) {
    accounts[acct] = {
      ok: Boolean(res && res.ok),
      skipped: Boolean(res && res.skipped),
      reason: (res && res.reason) || null,
      uploads_total: (res && res.uploads_total) || 0,
      fleet_channels: (res && res.fleet_channels) || 0,
    };
    for (const ch of ((res && res.channels) || [])) {
      if (!ch || !ch.cid) continue;
      byCid[ch.cid] = ch;
      if (ch.title && !byTitle[ch.title]) byTitle[ch.title] = ch.cid;
    }
  }
  const nowIso = new Date().toISOString();
  return {
    v: 1,
    snapshot_started_at: snapshotStartedAt || nowIso,
    at: nowIso,
    accounts,
    by_cid: byCid,
    by_title: byTitle,
  };
}

async function main() {
  const snapshotStartedAt = new Date().toISOString();
  const pol = X.readPolicies();
  const managed = (pol.allocation && Array.isArray(pol.allocation.managed_accounts))
    ? pol.allocation.managed_accounts
    : ['main', 'fleet6591'];
  const accts = Array.from(new Set(['main', ...managed]));
  const { prefixes, bulActive } = activePrefixesFromPolicy(pol);
  const scope = { prefixes, bulActive, bulCid: process.env.PODCAST_CID || '' };

  const results = {};
  for (const acct of accts) {
    try {
      const creds = credsForAccount(acct);
      results[acct] = await auditAccount(acct, creds, scope);
      const r = results[acct];
      console.log(`[ting-audit] ${acct}: ok=${r.ok} uploads=${r.uploads_total || 0} fleet=${r.fleet_channels || 0}${r.reason ? ' (' + r.reason + ')' : ''}`);
    } catch (e) {
      results[acct] = { ok: false, reason: String(e.message || e).slice(0, 100), channels: [] };
      console.log(`[ting-audit] ${acct} error: ${results[acct].reason}`);
    }
  }

  const report = buildAuditReport(results, snapshotStartedAt);
  fs.mkdirSync(path.dirname(OUT_PATH), { recursive: true });
  fs.writeFileSync(OUT_PATH, JSON.stringify(report, null, 1));
  const chCount = Object.keys(report.by_cid).length;
  const allNoAud = Object.values(report.by_cid).flatMap((c) => c.no_audio_mids || []);
  const noAud = allNoAud.length;
  const noLrc = Object.values(report.by_cid).reduce((a, c) => a + (c.missing_lrc_mids || []).length, 0);
  console.log(`[ting-audit] wrote ${OUT_PATH}: ${chCount} channels, no_audio=${noAud}, missing_lrc=${noLrc}`);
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
  parseChannelMeta,
  activePrefixesFromPolicy,
  filterFleetChannels,
  extractArticleCreatedAt,
  auditArticles,
  credsForAccount,
  fetchChannelArticlesDetailed,
  fetchChannelArticles,
  buildAuditReport,
};
