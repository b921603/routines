'use strict';
/* Stage #4 offline Node unit tests:
 * - lib/setup-runtime.cjs: latest-linux.yml parsing, conditional SHA-512 (exact match,
 *   hard-reject mismatch, size-drift warning fallback, yml unavailable), .deb dpkg-deb
 *   extraction & AppImage fallback.
 * - lib/eudic.cjs: dual-portal call/lockShape/login support.
 * - jobs/index.cjs: 4-unit a/b/c/d notification formatting.
 * - jobs/ting_ops.cjs: badge countdown extraction, gold tasks HTML parsing, badge summary,
 *   read-only opReward, trail PII/domain sanitization.
 * - jobs/ting_audit.cjs: channel meta parsing, active fleet prefix filter, article audit
 *   (no_audio orphan & word_count==0 missing LRC detection), pagination, report build.
 */
const test = require('node:test');
const assert = require('node:assert/strict');
const crypto = require('crypto');
const fs = require('fs');
const os = require('os');
const path = require('path');

process.env.HKG_MOCK = '1';

const RT = require('../lib/setup-runtime.cjs');
const X = require('../lib/eudic.cjs');
const idx = require('../jobs/index.cjs');
const tingOps = require('../jobs/ting_ops.cjs');
const audit = require('../jobs/ting_audit.cjs');

function rmDirSync(dir) {
  if (!dir || !fs.existsSync(dir)) return;
  for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, ent.name);
    if (ent.isDirectory()) rmDirSync(full);
    else { try { fs.unlinkSync(full); } catch (_) { /* ignore */ } }
  }
  try { fs.rmdirSync(dir); } catch (_) { /* ignore */ }
}

const SAMPLE_YML = [
  'version: 26.10.1',
  'files:',
  '  - url: ting_en.AppImage?v=1793852626667',
  '    sha512: AAAA==',
  '    size: 344045932',
  '    blockMapSize: 360304',
  '  - url: ting_en.deb',
  '    sha512: BBBB==',
  '    size: 280785780',
  'path: ting_en.AppImage?v=1793852626667',
  'sha512: AAAA==',
  "releaseDate: '2026-11-05T04:23:46.632Z'",
].join('\n');

test('setup-runtime: parseLinuxYml handles arbitrary key order and strips query strings', () => {
  const parsed = RT.parseLinuxYml(SAMPLE_YML);
  assert.equal(parsed.version, '26.10.1');
  assert.equal(parsed.files.length, 2);
  const deb = RT.findYmlEntry(parsed, 'ting_en.deb');
  assert.equal(deb.size, 280785780);
  assert.equal(deb.sha512, 'BBBB==');
  const appImg = RT.findYmlEntry(parsed, 'ting_en.AppImage');
  assert.equal(appImg.size, 344045932);
  assert.equal(appImg.sha512, 'AAAA==');
  assert.equal(RT.findYmlEntry(parsed, 'missing.deb'), null);

  // Key order where sha512/size precede url inside files list item
  const reordered = RT.parseLinuxYml(
    'version: 26.11.1\nfiles:\n  - sha512: ZZZZ==\n    size: 123456\n    url: ting_en.deb?v=99\n'
  );
  const deb2 = RT.findYmlEntry(reordered, 'ting_en.deb');
  assert.ok(deb2);
  assert.equal(deb2.size, 123456);
  assert.equal(deb2.sha512, 'ZZZZ==');
});

test('setup-runtime: candidateSources prioritizes .deb over AppImage and keeps ?v=', () => {
  const sources = RT.candidateSources({});
  assert.equal(sources[0].kind, 'deb');
  assert.equal(sources[1].kind, 'deb');
  assert.equal(sources[2].kind, 'appimage');
  assert.equal(sources[3].kind, 'appimage');
  for (const s of sources) {
    assert.match(s.url, /\?v=/, 'static CDN URL must carry ?v= query param to avoid HTTP 410');
  }
  const withOverride = RT.candidateSources({ TING_PKG_URL: 'https://example.invalid/custom.deb?v=1' });
  assert.equal(withOverride[0].kind, 'deb');
  assert.equal(withOverride[0].url, 'https://example.invalid/custom.deb?v=1');
});

test('setup-runtime: verifyConditionalSha512 handles match, mismatch, size drift, and missing yml', () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'rt-test-'));
  try {
    const f = path.join(tmpDir, 'pkg.deb');
    const data = Buffer.from('synthetic-deb-payload-for-sha512-verification');
    fs.writeFileSync(f, data);
    const exactHash = crypto.createHash('sha512').update(data).digest('base64');
    const logs = [];
    const logFn = (m) => logs.push(m);

    // 1) Exact size + matching sha512 -> verified
    const okRes = RT.verifyConditionalSha512(f, { size: data.length, sha512: exactHash }, logFn);
    assert.equal(okRes.ok, true);
    assert.equal(okRes.status, 'verified');

    // 2) Exact size + wrong sha512 -> HARD REJECT
    const badRes = RT.verifyConditionalSha512(f, { size: data.length, sha512: 'WRONG_HASH==' }, logFn);
    assert.equal(badRes.ok, false);
    assert.equal(badRes.status, 'hash_mismatch');

    // 3) Size drift (upstream replaced file without updating yml) -> warn + fallback allowed
    const driftRes = RT.verifyConditionalSha512(f, { size: data.length + 999, sha512: 'STALE_HASH==' }, logFn);
    assert.equal(driftRes.ok, true);
    assert.equal(driftRes.status, 'size_drift');
    assert.ok(logs.some((m) => m.includes('size drift')));

    // 4) YML unavailable -> fallback allowed
    const noYml = RT.verifyConditionalSha512(f, null, logFn);
    assert.equal(noYml.ok, true);
    assert.equal(noYml.status, 'yml_unavailable');
  } finally {
    rmDirSync(tmpDir);
  }
});

test('setup-runtime: ensureRuntime uses dpkg-deb for .deb and falls back to next source on sha512 mismatch', () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'rt-ens-'));
  try {
    const dest = path.join(tmpDir, 'out', 'runtime.node');
    const badPayload = Buffer.from('tampered-deb-bytes-123456');
    const goodPayload = Buffer.from('good-fallback-appimage-bytes');
    const goodHash = crypto.createHash('sha512').update(goodPayload).digest('base64');
    const invoked = [];

    const fakeExec = (cmd, args) => {
      invoked.push([cmd, args[0]]);
      if (cmd === 'curl' && args.includes('-o')) {
        const outPath = args[args.indexOf('-o') + 1];
        const url = args[args.length - 1];
        fs.writeFileSync(outPath, url.endsWith('.deb?v=1') ? badPayload : goodPayload);
        return '';
      }
      if (cmd === 'curl') {
        const url = args[args.length - 1];
        if (url.includes('yml-1')) {
          return `version: 26.10.1\nfiles:\n  - url: ting_en.deb\n    sha512: WRONG==\n    size: ${badPayload.length}\n`;
        }
        return `version: 26.10.1\nfiles:\n  - url: ting_en.AppImage?v=9\n    sha512: ${goodHash}\n    size: ${goodPayload.length}\n`;
      }
      if (cmd === 'dpkg-deb') {
        throw new Error('dpkg-deb should not run on sha512-mismatched deb');
      }
      if (args[0] === '--appimage-extract') {
        const sq = path.join(path.dirname(cmd), 'squashfs-root', 'resources');
        fs.mkdirSync(sq, { recursive: true });
        fs.writeFileSync(path.join(sq, 'addon.node'), Buffer.alloc(2048, 0x41));
        return '';
      }
      return '';
    };

    const logs = [];
    const res = RT.ensureRuntime(dest, {
      platform: 'linux',
      execFileSync: fakeExec,
      validateRuntime: (p) => fs.existsSync(p) && p.includes('.node') && fs.statSync(p).size >= 1024,
      log: (m) => logs.push(m),
      sources: [
        { url: 'https://example.invalid/ting_en.deb?v=1', kind: 'deb', ymlUrl: 'https://example.invalid/yml-1', ymlFile: 'ting_en.deb' },
        { url: 'https://example.invalid/ting_en.AppImage?v=1', kind: 'appimage', ymlUrl: 'https://example.invalid/yml-2', ymlFile: 'ting_en.AppImage' },
      ],
    });
    assert.equal(res, dest);
    assert.ok(fs.existsSync(dest));
    assert.ok(logs.some((m) => m.includes('sha512 mismatch')));
    assert.ok(logs.some((m) => m.includes('sha512 verified')));
    assert.ok(!invoked.some(([c]) => c === 'dpkg-deb'), 'tampered deb must be rejected before dpkg-deb');
  } finally {
    rmDirSync(tmpDir);
  }
});

test('setup-runtime: extractPackage invokes dpkg-deb -x for .deb packages', () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'rt-deb-'));
  try {
    const calls = [];
    const root = RT.extractPackage(path.join(tmpDir, 'pkg.deb'), 'deb', tmpDir, (cmd, args) => {
      calls.push({ cmd, args });
    });
    assert.equal(calls.length, 1);
    assert.equal(calls[0].cmd, 'dpkg-deb');
    assert.equal(calls[0].args[0], '-x');
    assert.equal(root, path.join(tmpDir, 'deb-root'));
  } finally {
    rmDirSync(tmpDir);
  }
});

test('eudic.cjs exports PORTALS/WEB_PORTALS, forwards portal, and isolates lockShape cache per account & portal', async () => {
  assert.equal(X.PORTALS.length, 2);
  assert.ok(X.WEB_PORTALS.a && X.WEB_PORTALS.b && X.WEB_PORTALS.c && X.WEB_PORTALS.d);
  const origCall = X.call;
  const seen = [];
  X.call = async (method, rel, body, headers, timeout, portal) => {
    seen.push({ method, rel, portal });
    if (rel === X.E.entry) {
      const uid = body && body[X.E.kUser] === 'main-user' ? 'UID_MAIN' : 'UID_FLEET';
      return { code: 200, text: JSON.stringify({ status: 200, data: { token: 'TOK', userid: uid } }) };
    }
    if (rel === X.E.profile) {
      const isMain = headers && String(headers[X.E.kAuth] || '').includes('UID_MAIN');
      return { code: 200, text: JSON.stringify({ status: 200, data: { ting: { istingvip: isMain } } }) };
    }
    if (rel.startsWith(X.E.visit)) {
      return { code: 200, text: JSON.stringify({ ischeckin: true, checkin_date: '2026-12-14' }) };
    }
    return { code: 404, text: '{}' };
  };
  try {
    const sessMain = await X.login('main-user', 'p', 'a', 1, X.PORTALS[0]);
    sessMain.u.shape = null;
    const shapeMain = await X.lockShape(sessMain.u, sessMain.cred, X.PORTALS[0]);
    assert.equal(shapeMain.vip, true);

    // Second account (non-VIP) on the SAME unit 'a' MUST re-probe instead of inheriting main's vip=true!
    const sessFleet = await X.login('fleet-user', 'p', 'a', 1, X.PORTALS[0]);
    const shapeFleet = await X.lockShape(sessFleet.u, sessFleet.cred, X.PORTALS[0]);
    assert.equal(shapeFleet.vip, false, 'non-VIP second account must NOT inherit main cached vip=true shape');

    // Switching portal for same account MUST re-probe on the alt portal
    const callsBeforeAlt = seen.length;
    const shapeAlt = await X.lockShape(sessFleet.u, sessFleet.cred, X.PORTALS[1]);
    assert.equal(shapeAlt.vip, false);
    const altCalls = seen.slice(callsBeforeAlt);
    assert.ok(altCalls.length >= 2);
    assert.ok(altCalls.every((c) => c.portal === X.PORTALS[1]), 'lockShape must forward alt portal to X.call');
  } finally {
    X.call = origCall;
  }
});

test('index.cjs fullAttempt fails over across PORTALS and forwards active portal', async () => {
  const origCall = X.call;
  const origSleep = X.sleep;
  const calls = [];
  X.sleep = async () => {};
  X.call = async (method, rel, body, headers, timeout, portal) => {
    calls.push({ method, rel, portal });
    if (portal === X.PORTALS[0]) return { code: 503, text: '{}' };
    if (rel === X.E.entry) return { code: 200, text: JSON.stringify({ token: 'TOK2', userid: 'UID2' }) };
    if (rel === X.E.profile) return { code: 200, text: JSON.stringify({ ting: { istingvip: true } }) };
    if (rel.startsWith(X.E.visit)) {
      return { code: 200, text: JSON.stringify({ ischeckin: true, checkin_date: '2026-12-14' }) };
    }
    return { code: 404, text: '{}' };
  };
  try {
    X.unit('a').shape = null;
    const res = await idx.fullAttempt('u', 'p', '2026-12-14');
    assert.equal(res.ok, true);
    assert.deepEqual(res.codes, { a: 200, b: 200, c: 200, d: 200 });
    const checkinCalls = calls.filter((c) => c.rel.startsWith(X.E.visit) && c.portal === X.PORTALS[1]);
    assert.ok(checkinCalls.length >= 4, 'markUnit must use failover portal');
  } finally {
    X.call = origCall;
    X.sleep = origSleep;
  }
});

test('index.cjs formatStatusLine includes all 4 units a/b/c/d', () => {
  assert.equal(idx.formatStatusLine(true, { a: 200, b: 200, c: 200, d: 200 }, 6), 'ok 200/200/200/200 pv6');
  assert.equal(idx.formatStatusLine(false, { a: 200, b: 200, c: 500, d: 200 }, 6), 'FAIL 200/200/500/200 — sweeps continue');
  assert.equal(idx.formatStatusLine(false, { a: 200, b: 200 }, 6), 'FAIL 200/200/0/0 — sweeps continue');
});

test('ting_ops.cjs: sanitizeTrail strips PII and upstream hostnames while preserving catalog fields', () => {
  const synthUid = '11111111-2222-3333-4444-555555555555';
  const webHost = X.WEB_PORTALS.a;
  const esHost = X.WEB_PORTALS.b;
  const cdnHost = `https://static.${X.B('ZGVkaWMuY24=')}`;
  const bareWebHost = `https://${X.B('ZXVkaWMubmV0')}`;
  const sample = {
    a: {
      subscribes_flat: [
        {
          uuid: '372fa0de-b091-4d19-89f8-571e3b33b546',
          title: 'On Being 001-100',
          child_count: 100,
          media_latest_time: '2026-12-14T00:00:00Z',
          author_info: { user_id: synthUid, nick_name: 'secret_nick', avatar_url: `${esHost}/av` },
          source_url: `${webHost}/StudyPlan/StudyCourse?id=123&userid=${synthUid}&token=SECRET_JWT_TOKEN`,
          bare_url: `${bareWebHost}/ting/index`,
          raw_err: `{"userid":"${synthUid}","token":"RAW_TOK_99"}`,
          image_url_thumbnail: `${cdnHost}/MediaPool/ChannelImg/test.jpg`,
        },
      ],
      userid: 'raw-uid-leak',
      nick_name: 'raw-nick-leak',
    },
  };
  const clean = tingOps.sanitizeTrail(sample);
  const dump = JSON.stringify(clean);
  assert.equal(clean.a.subscribes_flat[0].uuid, '372fa0de-b091-4d19-89f8-571e3b33b546');
  assert.equal(clean.a.subscribes_flat[0].title, 'On Being 001-100');
  assert.equal(clean.a.subscribes_flat[0].child_count, 100);
  assert.equal(clean.a.subscribes_flat[0].author_info, undefined);
  assert.equal(clean.a.userid, undefined);
  assert.equal(clean.a.nick_name, undefined);
  assert.ok(!dump.includes(synthUid));
  assert.ok(!dump.includes('secret_nick'));
  assert.ok(!dump.includes('SECRET_JWT_TOKEN'));
  assert.ok(!dump.includes('RAW_TOK_99'));
  assert.ok(!dump.includes(new URL(webHost).host));
  assert.ok(!dump.includes(new URL(bareWebHost).host));
  assert.ok(!dump.includes(new URL(esHost).host));
  assert.ok(!dump.includes(new URL(cdnHost).host));
  assert.ok(dump.includes('userid={userid}'));
  assert.ok(dump.includes('token={token}'));
  assert.equal(clean.a.subscribes_flat[0].bare_url, 'https://<host>/ting/index');
});

test('ting_ops.cjs: resolveProducts defaults checkin to a,b,c,d and reward/export to a,b', () => {
  assert.deepEqual(tingOps.resolveProducts('checkin', ''), ['a', 'b', 'c', 'd']);
  assert.deepEqual(tingOps.resolveProducts('reward', ''), ['a', 'b']);
  assert.deepEqual(tingOps.resolveProducts('export', undefined), ['a', 'b']);
  assert.deepEqual(tingOps.resolveProducts('checkin', 'a,c'), ['a', 'c']);
  assert.deepEqual(tingOps.resolveProducts('checkin', 'invalid'), ['a', 'b', 'c', 'd']);
});

test('ting_ops.cjs: extractCheckinStats, parseGoldTasksHtml, summarizeBadges, opReward, formatBrief', async () => {
  const stats = tingOps.extractCheckinStats({
    count: 444,
    continuous: 4,
    goldcount: 14045,
    ischeckin: true,
    checkin_date: '2026-12-14',
    tip_items: [
      { item_action: 5, title: '今日已获得 10 积分', excerpt: 'ok' },
      { item_action: 43, title: '继续打卡 8 天', excerpt: '可获得 12月挑战 徽章' },
    ],
  });
  assert.equal(stats.continuous, 4);
  assert.equal(stats.goldcount, 14045);
  assert.equal(stats.badge_challenge.days_left, 8);

  const html = '<script>var tasksData = [{"gold_type":0,"title":"每日坚持打卡","gold":10,"finish":true},{"gold_type":2,"title":"每日分享内容","gold":5,"finish":false},{"gold_type":500,"title":"一次性","gold":100,"finish":false}];</script>';
  const tasks = tingOps.parseGoldTasksHtml(html);
  assert.equal(tasks.length, 2);
  assert.equal(tasks[1].gold_type, 2);
  assert.equal(tasks[1].finish, false);

  const sess = { u: X.unit('a'), cred: { user: 'U1', token: 'T1' } };
  const shape = { vip: true, first: 0, launch: 1, camp: '' };
  const methods = [];
  const rw = await tingOps.opReward(sess, X.PORTALS[0], 'unit-a', {
    shape,
    fetchWeb: false,
    callPortal: async (_portal, method, rel) => {
      methods.push([method, rel]);
      if (rel.includes('todayplan')) return { code: 200, text: JSON.stringify({ plan_duration: 15, channels: [], courses_total_count: 249, purchased_courses: [] }) };
      if (rel.includes('purchased')) return { code: 200, text: JSON.stringify({ courses_total_count: 249, purchased_courses: [] }) };
      if (rel.includes('badges')) return { code: 200, text: JSON.stringify({ sections: [{}, {}], badges: [{ owned: true, section: '2026年每月挑战', title: '1月' }, { owned: false, section: '其他', title: 'X' }] }) };
      return { code: 200, text: JSON.stringify({ ok: true }) };
    },
  });
  assert.ok(methods.every(([m]) => m === 'GET'), 'opReward MUST be strictly read-only GET');
  assert.equal(rw.read_only, true);
  assert.equal(rw.badges.owned, 1);
  assert.equal(rw.badges.total, 2);

  rw.gold_tasks = { http: 200, daily: tasks };
  const briefRw = tingOps.formatBrief('reward', { a: rw });
  assert.match(briefRw, /徽章1\/2/);
  assert.match(briefRw, /分享待領/);

  const briefCk = tingOps.formatBrief('checkin', {
    a: { get_code: 200, checked_in_today: true, stats },
  });
  assert.match(briefCk, /連4天/);
  assert.match(briefCk, /金14045/);
  assert.match(briefCk, /徽章剩8天/);
});

test('ting_audit.cjs: parses channel meta, filters active fleet prefixes, detects no_audio & missing_lrc', async () => {
  const meta = audit.parseChannelMeta('{"HasAudited":false,"ArticleCount":57,"PrivateArticleCount":59,"MediaArticleCount":59,"WordCount":12000,"FileSize":999}');
  assert.equal(meta.has_audited, false);
  assert.equal(meta.public_count, 57);
  assert.equal(meta.private_count, 59);

  const pol = {
    pipeline: {
      pits: [
        { family: 'ob', prefix: 'On Being', status: 'active' },
        { family: 'bulwark', prefix: 'The Bulwark Daily #', status: 'paused' },
      ],
    },
  };
  const { prefixes, bulActive } = audit.activePrefixesFromPolicy(pol);
  assert.deepEqual(prefixes, ['On Being']);
  assert.equal(bulActive, false);

  const uploads = [
    { uuid: 'cid-1', title: 'On Being 001-100', item_type: 1 },
    { uuid: 'cid-grp', title: 'On Being with Krista Tippett', item_type: 7 },
    { uuid: 'cid-pers', title: 'Personal Notes', item_type: 1 },
    { uuid: 'cid-bul', title: 'The Bulwark Daily #001-100', item_type: 1 },
  ];
  const filtered = audit.filterFleetChannels(uploads, prefixes, 'cid-bul', bulActive);
  assert.equal(filtered.length, 1);
  assert.equal(filtered[0].uuid, 'cid-1');

  const res = audit.auditArticles([
    { uuid: 'ep-ok', title: 'Healthy', has_audio: true, duration: 120000, file_size: 500000, word_count: 3200, image_url_thumbnail: 'https://img/a.jpg' },
    { uuid: 'ep-nodur', title: 'Zero-Dur But Has Audio', has_audio: true, duration: 0, file_size: 59816271, word_count: 11527, image_url_thumbnail: 'https://img/b.jpg' },
    { uuid: 'ep-nosz', title: 'Omitted FileSize But Has Audio', has_audio: true, duration: 3599990, word_count: 2000, image_url_thumbnail: 'https://img/c.jpg' },
    { uuid: 'ep-orphan', title: 'Zoloth Orphan', has_audio: false, duration: 0, file_size: 0, word_count: 0, image_url_thumbnail: '' },
    { uuid: 'ep-nolrc', title: 'No LRC', has_audio: true, duration: 90000, file_size: 400000, image_url_thumbnail: 'https://img/default.png' },
  ]);
  assert.equal(res.audited_articles, 5);
  assert.equal(res.no_audio_mids.length, 1);
  assert.equal(res.no_audio_mids[0].mid, 'ep-orphan');
  // Audio-less orphan MUST be excluded from missing_lrc_mids (cannot run AI subtitle on missing audio)
  assert.deepEqual(res.missing_lrc_mids, ['ep-nolrc']);
  assert.equal(res.missing_thumb_count, 2);

  // Pagination test (2 pages: 100 items + 2 items, deduped)
  const sessU = X.unit('a');
  const pagesCalled = [];
  const fetched = await audit.fetchChannelArticles(sessU, { user: 'U', token: 'T' }, { vip: true, first: 0, launch: 1 }, X.PORTALS[0], 'cid-1', {
    sleepMs: 0,
    callFn: async (_m, rel) => {
      pagesCalled.push(rel);
      if (rel.includes('/0?')) {
        return { code: 200, text: JSON.stringify(Array.from({ length: 100 }, (_, i) => ({ uuid: `m-${i}` }))) };
      }
      return { code: 200, text: JSON.stringify([{ uuid: 'm-100' }, { uuid: 'm-99' }]) };
    },
  });
  assert.equal(pagesCalled.length, 2);
  assert.equal(fetched.length, 101);

  // Partial fetch error tracking: HTTP 500 on page 1 must flag fetch_ok=false & partial=true
  const detErr = await audit.fetchChannelArticlesDetailed(sessU, { user: 'U', token: 'T' }, { vip: true, first: 0, launch: 1 }, X.PORTALS[0], 'cid-1', {
    sleepMs: 0,
    pageRetries: 2,
    callFn: async (_m, rel) => {
      if (rel.includes('/0?')) {
        return { code: 200, text: JSON.stringify(Array.from({ length: 100 }, (_, i) => ({ uuid: `m-${i}` }))) };
      }
      return { code: 500, text: 'err' };
    },
  });
  assert.equal(detErr.fetch_ok, false);
  assert.equal(detErr.partial, true);
  assert.equal(detErr.items.length, 100);
  assert.equal(detErr.error, 'http_500');

  // buildAuditReport must not let secondary account ghost channel overwrite main's by_title
  const rep = audit.buildAuditReport({
    main: { ok: true, channels: [{ cid: 'cid-main', title: 'On Being 001-100', acct: 'main' }] },
    fleet6591: { ok: true, channels: [{ cid: 'cid-ghost', title: 'On Being 001-100', acct: 'fleet6591' }] },
  });
  assert.equal(rep.by_title['On Being 001-100'], 'cid-main');
  assert.ok(rep.by_cid['cid-main'] && rep.by_cid['cid-ghost']);
});

test('eudic.cjs: parseShareBonusStatus enforces 03:00 TPE day boundary and rejects stale/WAF 403', () => {
  const day = '2026-12-14';
  // 1) First claim of logical day: HTTP 200 with matching share_date
  const c1 = X.parseShareBonusStatus(200, JSON.stringify({ msg: 'ok', share_date: '2026-12-14', golds: 5 }), day);
  assert.equal(c1.ok, true);
  assert.equal(c1.claimed, true);
  assert.equal(c1.already, false);
  assert.equal(c1.status, 'claimed');
  assert.equal(c1.golds, 5);

  // 2) Subsequent claim same logical day (idempotent): HTTP 403 with matching share_date
  const c2 = X.parseShareBonusStatus(403, JSON.stringify({ msg: 'ok', share_date: '2026-12-14', golds: 5 }), day);
  assert.equal(c2.ok, true);
  assert.equal(c2.claimed, false);
  assert.equal(c2.already, true);
  assert.equal(c2.status, 'already_claimed');

  // 3) Stale yesterday share_date on HTTP 403 near 03:00 TPE boundary MUST be rejected
  const stale403 = X.parseShareBonusStatus(403, JSON.stringify({ msg: 'ok', share_date: '2026-12-13', golds: 5 }), day);
  assert.equal(stale403.ok, false);
  assert.equal(stale403.status, 'stale_403');

  // 4) Stale yesterday share_date on HTTP 200 MUST be rejected
  const stale200 = X.parseShareBonusStatus(200, JSON.stringify({ msg: 'ok', share_date: '2026-12-13', golds: 5 }), day);
  assert.equal(stale200.ok, false);
  assert.equal(stale200.status, 'stale_date');

  // 5) HTTP 403 without share_date (WAF HTML / desktop UA rejection) MUST be rejected
  const waf403 = X.parseShareBonusStatus(403, '<html>Access Denied</html>', day);
  assert.equal(waf403.ok, false);
  assert.equal(waf403.status, 'unverified_403');

  // 6) HTTP 200 with error payload MUST be rejected
  const err200 = X.parseShareBonusStatus(200, JSON.stringify({ status: 500, msg: 'busy' }), day);
  assert.equal(err200.ok, false);
  assert.equal(err200.status, 'error_payload');

  // 7) Wrapped .data fallback & ISO timestamp prefix
  const wrapped = X.parseShareBonusStatus(200, { data: { share_date: '2026-12-14T03:15:00+08:00', golds: 5 } }, day);
  assert.equal(wrapped.ok, true);
  assert.equal(wrapped.claimed, true);
  assert.equal(wrapped.shareDate, '2026-12-14');

  // 8) HTTP 500 / 401 / 405
  assert.equal(X.parseShareBonusStatus(500, '{}', day).ok, false);
  assert.equal(X.parseShareBonusStatus(405, '{}', day).ok, false);
});

test('eudic.cjs: mobileUnit + claimShareBonus uses mobile UA, fails over portals, and never mutates UNITS', async () => {
  const origTagA = X.UNITS.a.tag;
  const muA = X.mobileUnit('a');
  const muB = X.mobileUnit('b');
  assert.ok(muA && muB);
  assert.notEqual(muA.tag, origTagA, 'mobileUnit must use mobile tag, not desktop tag');
  assert.equal(X.UNITS.a.tag, origTagA, 'mobileUnit must NOT mutate desktop UNITS.a');
  assert.equal(X.mobileUnit('z'), null);

  const seen = [];
  const res = await X.claimShareBonus('a', { user: 'U1', token: 'T1' }, { vip: true, first: 0, launch: 1, camp: '' }, {
    day: '2026-12-14',
    retries: 1,
    sleepMs: 0,
    callFn: async (method, rel, body, headers, _timeout, portal) => {
      seen.push({ method, rel, body, ua: headers[X.E.kUa], portal });
      if (portal === X.PORTALS[0]) return { code: 503, text: '{}' };
      return { code: 200, text: JSON.stringify({ msg: 'ok', share_date: '2026-12-14', golds: 5 }) };
    },
  });
  assert.equal(res.ok, true);
  assert.equal(res.claimed, true);
  assert.equal(res.golds, 5);
  assert.equal(seen.length, 2, 'must fail over from primary portal to alt portal');
  assert.equal(seen[0].method, 'POST');
  assert.equal(seen[0].rel, X.E.shareBonus);
  assert.equal(seen[0].body, null);
  assert.ok(seen[0].ua.includes(X.MOBILE_TAGS.a), 'must send EN mobile UA');
  assert.equal(seen[1].portal, X.PORTALS[1]);
});

test('index.cjs: fullAttempt claims share bonus for a/b only, reports shareOk/allOk, and formats status line', async () => {
  const origCall = X.call;
  const origSleep = X.sleep;
  const shareCalls = [];
  X.sleep = async () => {};
  X.call = async (method, rel, _body, headers, _timeout, portal) => {
    if (rel === X.E.entry) return { code: 200, text: JSON.stringify({ token: 'TOK', userid: 'UID' }) };
    if (rel === X.E.profile) return { code: 200, text: JSON.stringify({ ting: { istingvip: true } }) };
    if (rel.startsWith(X.E.visit)) {
      return { code: 200, text: JSON.stringify({ ischeckin: true, checkin_date: '2026-12-14' }) };
    }
    if (rel === X.E.shareBonus) {
      const uaHdr = headers[X.E.kUa] || '';
      shareCalls.push({ method, uaHdr, portal });
      if (uaHdr.includes(X.MOBILE_TAGS.a)) {
        return { code: 200, text: JSON.stringify({ msg: 'ok', share_date: '2026-12-14', golds: 5 }) };
      }
      if (uaHdr.includes(X.MOBILE_TAGS.b)) {
        return { code: 403, text: JSON.stringify({ msg: 'ok', share_date: '2026-12-14', golds: 5 }) };
      }
    }
    return { code: 404, text: '{}' };
  };
  try {
    X.unit('a').shape = null;
    const res = await idx.fullAttempt('u', 'p', '2026-12-14');
    assert.equal(res.ok, true);
    assert.equal(res.shareOk, true);
    assert.equal(res.allOk, true);
    assert.deepEqual(res.codes, { a: 200, b: 200, c: 200, d: 200 });
    assert.deepEqual(res.shareCodes, { a: 200, b: 403 });
    assert.equal(shareCalls.length, 2, 'only independent EN(a) and ES(b) share pools should be posted');
    assert.equal(idx.formatStatusLine(true, res.codes, 6, res.shareCodes), 'ok 200/200/200/200 share 200/403 pv6');
    assert.equal(idx.formatStatusLine(false, res.codes, 6, { a: 200, b: 500 }), 'FAIL 200/200/200/200 share 200/500 — sweeps continue');
  } finally {
    X.call = origCall;
    X.sleep = origSleep;
  }
});

test('ting_ops.cjs: opShare handles 200/403/dry-run/shared-pool skip, resolveProducts(share), and formatBrief', async () => {
  assert.deepEqual(tingOps.resolveProducts('share', ''), ['a', 'b']);

  const shape = { vip: true, first: 0, launch: 1, camp: '' };
  // Unit a: HTTP 200 claimed (note: server returns post-claim total gold balance in golds)
  const resA = await tingOps.opShare({ u: X.unit('a'), cred: { user: 'U1', token: 'T1' } }, X.PORTALS[0], 'unit-a', {
    day: '2026-12-14',
    postOk: true,
    shape,
    sleepMs: 0,
    callPortal: async (_p, method, rel, _b, headers) => {
      assert.equal(method, 'POST');
      assert.equal(rel, X.E.shareBonus);
      assert.ok(headers[X.E.kUa].includes(X.MOBILE_TAGS.a));
      return { code: 200, text: JSON.stringify({ msg: 'ok', share_date: '2026-12-14', golds: 14050 }) };
    },
  });
  assert.equal(resA.ok, true);
  assert.equal(resA.claimed, true);
  assert.equal(resA.golds, 14050);

  // Unit b: HTTP 403 already claimed today
  const resB = await tingOps.opShare({ u: X.unit('b'), cred: { user: 'U1', token: 'T1' } }, X.PORTALS[0], 'unit-b', {
    day: '2026-12-14',
    postOk: true,
    shape,
    sleepMs: 0,
    callPortal: async () => ({ code: 403, text: JSON.stringify({ msg: 'ok', share_date: '2026-12-14', golds: 17205 }) }),
  });
  assert.equal(resB.ok, true);
  assert.equal(resB.already, true);

  // Unit c: skipped (shares EN pool with a) with zero HTTP calls
  let calledC = 0;
  const resC = await tingOps.opShare({ u: X.unit('c'), cred: { user: 'U1', token: 'T1' } }, X.PORTALS[0], 'unit-c', {
    day: '2026-12-14',
    postOk: true,
    shape,
    callPortal: async () => { calledC++; return { code: 200, text: '{}' }; },
  });
  assert.equal(calledC, 0);
  assert.equal(resC.skipped, 'shared_pool_unit');

  // Dry-run postOk=false skips POST
  let calledDry = 0;
  const resDry = await tingOps.opShare({ u: X.unit('a'), cred: { user: 'U1', token: 'T1' } }, X.PORTALS[0], 'unit-a', {
    day: '2026-12-14',
    postOk: false,
    shape,
    callPortal: async () => { calledDry++; return { code: 200, text: '{}' }; },
  });
  assert.equal(calledDry, 0);
  assert.equal(resDry.skipped, 'post disabled');

  // Sanitization & brief formatting (golds is total balance, delta is +5)
  const cleanShare = tingOps.sanitizeTrail({ a: resA, b: resB });
  assert.equal(tingOps.formatBrief('share', cleanShare), 'a:POST200分享+5(金14050)｜b:POST403分享已領(金17205)');
  const briefCkWithShare = tingOps.formatBrief('checkin', {
    a: { get_code: 200, checked_in_today: true, stats: { continuous: 5, goldcount: 14050 }, share: resA },
    b: { get_code: 200, checked_in_today: true, stats: { continuous: 38, goldcount: 17205 }, share: resB },
  });
  assert.match(briefCkWithShare, /分享\+5/);
  assert.match(briefCkWithShare, /分享已領/);
});
