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
    if (rel === X.E.shareBonus) {
      return { code: 200, text: JSON.stringify({ msg: 'ok', share_date: '2026-12-14', golds: 14050 }) };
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
    assert.deepEqual(res.shareCodes, { a: 200, b: 200 });
    const checkinCalls = calls.filter((c) => c.rel.startsWith(X.E.visit) && c.portal === X.PORTALS[1]);
    assert.ok(checkinCalls.length >= 4, 'markUnit must use failover portal');
    const shareCalls = calls.filter((c) => c.rel === X.E.shareBonus);
    assert.equal(shareCalls.length, 2, 'share must succeed on active failover portal without hitting dead primary');
    assert.ok(shareCalls.every((c) => c.portal === X.PORTALS[1]), 'claimShareUnit must use failover portal first');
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
    { uuid: 'ep-ok', title: 'Healthy', has_audio: true, duration: 120000, file_size: 500000, word_count: 3200, image_url_thumbnail: 'https://img/a.jpg', create_time: 1798340000 },
    { uuid: 'ep-nodur', title: 'Zero-Dur But Has Audio', has_audio: true, duration: 0, file_size: 59816271, word_count: 11527, image_url_thumbnail: 'https://img/b.jpg' },
    { uuid: 'ep-nosz', title: 'Omitted FileSize But Has Audio', has_audio: true, duration: 3599990, word_count: 2000, image_url_thumbnail: 'https://img/c.jpg' },
    { uuid: 'ep-orphan', title: 'Zoloth Orphan', has_audio: false, duration: 0, file_size: 0, word_count: 0, image_url_thumbnail: '', create_time: '2026-12-27 01:00:00' },
    { uuid: 'ep-nolrc', title: 'No LRC', has_audio: true, duration: 90000, file_size: 400000, image_url_thumbnail: 'https://img/default.png' },
  ]);
  assert.equal(res.audited_articles, 5);
  assert.equal(res.no_audio_mids.length, 1);
  assert.equal(res.no_audio_mids[0].mid, 'ep-orphan');
  assert.equal(res.no_audio_mids[0].created_at, '2026-12-27T01:00:00.000Z');
  assert.equal(res.article_times['ep-ok'], new Date(1798340000 * 1000).toISOString());
  assert.equal(res.missing_thumb_mids.length, 2);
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

  // buildAuditReport must include snapshot_started_at and not let secondary account ghost channel overwrite main's by_title
  const rep = audit.buildAuditReport({
    main: { ok: true, channels: [{ cid: 'cid-main', title: 'On Being 001-100', acct: 'main' }] },
    fleet6591: { ok: true, channels: [{ cid: 'cid-ghost', title: 'On Being 001-100', acct: 'fleet6591' }] },
  }, '2026-12-27T01:00:00.000Z');
  assert.equal(rep.snapshot_started_at, '2026-12-27T01:00:00.000Z');
  assert.equal(rep.by_title['On Being 001-100'], 'cid-main');
  assert.ok(rep.by_cid['cid-main'] && rep.by_cid['cid-ghost']);
});

test('ting_audit.cjs: PROTECTED_CHANNEL_IDS & MANAGED_CHANNEL_IDS hard-filter private channels in memory with zero title/ID leakage', async () => {
  // 1) parseIdList accepts CSV, whitespace/newline, JSON array, JSON object, case-insensitive
  assert.deepEqual([...audit.parseIdList('AAA-1, bbb-2;\nccc-3')], ['aaa-1', 'bbb-2', 'ccc-3']);
  assert.deepEqual([...audit.parseIdList('["UUID-A", "uuid-b"]')], ['uuid-a', 'uuid-b']);
  assert.deepEqual([...audit.parseIdList('{"channel_ids":["OBJ-1","obj-2"]}')], ['obj-1', 'obj-2']);
  assert.equal(audit.parseIdList('').size, 0);

  // 2) parseCliArgs handles --unit b / --unit=b / env fallback / rejects invalid
  assert.equal(audit.parseCliArgs(['--unit', 'b'], {}).unit, 'b');
  assert.equal(audit.parseCliArgs(['--unit=B'], {}).unit, 'b');
  assert.equal(audit.parseCliArgs([], { TING_AUDIT_UNIT: 'b' }).unit, 'b');
  assert.equal(audit.parseCliArgs([], {}).unit, 'a');
  assert.throws(() => audit.parseCliArgs(['--unit', 'z'], {}), /unsupported --unit/);

  // 3) filterFleetChannels: protected IDs dropped unconditionally even if matching prefix, bulCid, or managed whitelist
  const secretTitle1 = 'PRIVATE_ES_PERSONAL_DIARY_99';
  const secretTitle2 = 'On Being Secret Protected Override';
  const uploads = [
    { uuid: 'PROT-ES-001', title: secretTitle1, item_type: 1 },
    { uuid: 'prot-es-002', title: secretTitle2, item_type: 1 },
    { uuid: 'prot-grp-003', title: 'PRIVATE_ES_GROUP', item_type: 7 },
    { uuid: 'fleet-ok-001', title: 'On Being 001-100', item_type: 1 },
    { uuid: 'unmanaged-002', title: 'Random Unmanaged Channel', item_type: 1 },
  ];
  const protectedCsv = 'prot-es-001, PROT-ES-002, prot-grp-003';

  // Even with prefixes=[] (match-all) and bulCid='prot-es-001', protected channels MUST NOT pass
  const f1 = audit.filterFleetChannels(uploads, [], 'prot-es-001', true, { protectedIds: protectedCsv });
  assert.deepEqual(f1.map((c) => c.uuid), ['fleet-ok-001', 'unmanaged-002']);

  // Deny wins over MANAGED_CHANNEL_IDS allow
  const f2 = audit.filterFleetChannels(uploads, [], '', false, {
    protectedIds: '["prot-es-001","prot-es-002"]',
    managedIds: '["prot-es-001","fleet-ok-001"]',
  });
  assert.deepEqual(f2.map((c) => c.uuid), ['fleet-ok-001']);

  // 4) End-to-end auditAccount + buildAuditReport: 0 article fetches for protected channels,
  //    0 protected titles or IDs anywhere in report JSON
  const fetchedCids = [];
  const res = await audit.auditAccount(
    'main',
    { user: 'u', pass: 'p' },
    { unit: 'b', prefixes: [], bulCid: '', bulActive: false, protectedIds: protectedCsv, managedIds: 'fleet-ok-001,prot-es-001' },
    {
      unit: 'b',
      sleepMs: 0,
      loginFn: async (_u, _p, unitId) => {
        assert.equal(unitId, 'b');
        return { u: X.unit('b'), cred: { user: 'U1', token: 'T1' } };
      },
      lockShapeFn: async () => ({ vip: true, first: 0, launch: 1, camp: '' }),
      callFn: async (_m, rel) => {
        if (rel.includes('/channel/uploads/')) {
          return { code: 200, text: JSON.stringify(uploads) };
        }
        if (rel.includes('/articles/')) {
          fetchedCids.push(rel);
          return { code: 200, text: JSON.stringify([{ uuid: 'art-1', title: 'Ep 1', has_audio: true, word_count: 100, image_url_thumbnail: 'https://img/ok.jpg' }]) };
        }
        return { code: 404, text: '{}' };
      },
    }
  );
  assert.equal(res.ok, true);
  assert.equal(res.protected_filtered, 3);
  assert.equal(res.uploads_total, 2, 'uploads_total must exclude protected private channels');
  assert.equal(res.fleet_channels, 1);
  assert.equal(fetchedCids.length, 1);
  assert.ok(fetchedCids[0].includes('fleet-ok-001'), 'must NEVER fetch articles for protected channels');

  // Defense-in-depth: buildAuditReport also strips protected channels if injected directly
  const rep = audit.buildAuditReport(
    {
      main: {
        ok: true,
        uploads_total: res.uploads_total,
        protected_filtered: res.protected_filtered,
        channels: [
          ...res.channels,
          { cid: 'PROT-ES-001', title: secretTitle1, acct: 'main' },
        ],
      },
    },
    '2026-12-27T05:30:00.000Z',
    { unit: 'b', protectedIds: protectedCsv }
  );
  const serialized = JSON.stringify(rep);
  assert.equal(rep.unit, 'b');
  assert.equal(Object.keys(rep.by_cid).length, 1);
  assert.ok(rep.by_cid['fleet-ok-001']);
  assert.ok(!serialized.includes(secretTitle1), 'protected title 1 must NEVER appear in output JSON');
  assert.ok(!serialized.includes(secretTitle2), 'protected title 2 must NEVER appear in output JSON');
  assert.ok(!serialized.includes('PRIVATE_ES_GROUP'), 'protected group title must NEVER appear in output JSON');
  assert.ok(!serialized.toLowerCase().includes('prot-es-001'), 'protected cid 1 must NEVER appear in output JSON');
  assert.ok(!serialized.toLowerCase().includes('prot-es-002'), 'protected cid 2 must NEVER appear in output JSON');
  assert.ok(!serialized.toLowerCase().includes('prot-grp-003'), 'protected group cid must NEVER appear in output JSON');

  // 5) Hardened edge cases: malformed/trailing-comma JSON, BOM, object arrays, parent_uuid group lock,
  //    channel_id fallback, env fallback in filterFleetChannels, and fail-closed on main unit='b' without PROTECTED_CHANNEL_IDS
  assert.deepEqual([...audit.parseIdList('["prot-1", "prot-2",]')], ['prot-1', 'prot-2']);
  assert.deepEqual([...audit.parseIdList('["prot-1","prot-2"')], ['prot-1', 'prot-2']);
  assert.deepEqual([...audit.parseIdList('\uFEFF{"protected_ids":["PROT-A","prot-b"]}\u200B')], ['prot-a', 'prot-b']);
  assert.deepEqual([...audit.parseIdList('[{"uuid":"OBJ-A"},{"Id":"obj-b"}]')], ['obj-a', 'obj-b']);
  assert.equal(audit.parseCliArgs([], { TING_AUDIT_UNIT: '   ' }).unit, 'a');

  // Child channel belonging to a protected personal group (parent_uuid in protectedSet) MUST be dropped
  const childOfProtectedGroup = [
    { uuid: 'brand-new-child-999', parent_uuid: 'PROT-GRP-003', title: 'On Being New Personal Child', item_type: 1 },
    { channel_id: 'FLEET-CID-ONLY-1', title: 'On Being 001-100', item_type: 1 },
  ];
  const fParent = audit.filterFleetChannels(childOfProtectedGroup, ['On Being'], '', false, {
    protectedIds: 'prot-grp-003',
  });
  assert.deepEqual(fParent.map((c) => audit.primaryChannelId(c)), ['FLEET-CID-ONLY-1']);

  // filterFleetChannels falls back to process.env.PROTECTED_CHANNEL_IDS when opts.protectedIds is omitted
  const prevProtEnv = process.env.PROTECTED_CHANNEL_IDS;
  process.env.PROTECTED_CHANNEL_IDS = 'prot-env-999';
  try {
    const fEnv = audit.filterFleetChannels(
      [{ uuid: 'prot-env-999', title: 'On Being Env Protected', item_type: 1 }],
      ['On Being']
    );
    assert.equal(fEnv.length, 0, 'filterFleetChannels must honor process.env.PROTECTED_CHANNEL_IDS by default');
  } finally {
    if (prevProtEnv === undefined) delete process.env.PROTECTED_CHANNEL_IDS;
    else process.env.PROTECTED_CHANNEL_IDS = prevProtEnv;
  }

  // Fail-closed privacy hard-lock: main on unit='b' with empty PROTECTED_CHANNEL_IDS MUST refuse with 0 network calls
  let mainEsNetworkCalls = 0;
  const failClosed = await audit.auditAccount(
    'main',
    { user: 'u', pass: 'p' },
    { unit: 'b', prefixes: [], protectedIds: '' },
    {
      unit: 'b',
      sleepMs: 0,
      loginFn: async () => { mainEsNetworkCalls++; return { u: X.unit('b'), cred: { user: 'U1', token: 'T1' } }; },
      lockShapeFn: async () => { mainEsNetworkCalls++; return { vip: true, first: 0, launch: 1, camp: '' }; },
      callFn: async () => { mainEsNetworkCalls++; return { code: 200, text: '[]' }; },
    }
  );
  assert.equal(failClosed.ok, false);
  assert.equal(failClosed.skipped, true);
  assert.equal(failClosed.reason, 'protected_ids_required_for_main_es');
  assert.equal(mainEsNetworkCalls, 0, 'fail-closed main unit=b must make zero network calls');

  // Non-main worker (fleet6591) on unit='b' is NOT blocked when protectedIds is empty
  const workerEs = await audit.auditAccount(
    'fleet6591',
    { user: 'u', pass: 'p' },
    { unit: 'b', prefixes: [], protectedIds: '' },
    {
      unit: 'b',
      sleepMs: 0,
      loginFn: async () => ({ u: X.unit('b'), cred: { user: 'U2', token: 'T2' } }),
      lockShapeFn: async () => ({ vip: false, first: 0, launch: 1, camp: '' }),
      callFn: async () => ({ code: 200, text: '[]' }),
    }
  );
  assert.equal(workerEs.ok, true);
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

  // 6) HTTP 200 with error payload / WAF HTML / empty body / missing share_date MUST be rejected
  const err200 = X.parseShareBonusStatus(200, JSON.stringify({ status: 500, msg: 'busy' }), day);
  assert.equal(err200.ok, false);
  assert.equal(err200.status, 'error_payload');
  const errSuccessFalse = X.parseShareBonusStatus(200, JSON.stringify({ success: false, msg: 'rate limited' }), day);
  assert.equal(errSuccessFalse.ok, false);
  assert.equal(errSuccessFalse.status, 'error_payload');
  const errNested = X.parseShareBonusStatus(200, JSON.stringify({ status: 200, data: { status: 500 } }), day);
  assert.equal(errNested.ok, false);
  assert.equal(errNested.status, 'error_payload');
  const waf200 = X.parseShareBonusStatus(200, '<html>WAF Challenge</html>', day);
  assert.equal(waf200.ok, false);
  assert.equal(waf200.status, 'invalid_200');
  const empty200 = X.parseShareBonusStatus(200, '', day);
  assert.equal(empty200.ok, false);
  assert.equal(empty200.status, 'invalid_200');
  const opaque200 = X.parseShareBonusStatus(200, '{}', day);
  assert.equal(opaque200.ok, false);
  assert.equal(opaque200.status, 'unverified_200');

  // 7) Omitted golds on valid HTTP 200 stays null (never fabricates fake balance 5)
  const noGolds = X.parseShareBonusStatus(200, JSON.stringify({ msg: 'ok', share_date: '2026-12-14' }), day);
  assert.equal(noGolds.ok, true);
  assert.equal(noGolds.claimed, true);
  assert.equal(noGolds.golds, null);

  // 8) Wrapped .data fallback & ISO timestamp prefix
  const wrapped = X.parseShareBonusStatus(200, { data: { share_date: '2026-12-14T03:15:00+08:00', golds: 14050 } }, day);
  assert.equal(wrapped.ok, true);
  assert.equal(wrapped.claimed, true);
  assert.equal(wrapped.shareDate, '2026-12-14');
  assert.equal(wrapped.golds, 14050);

  // 9) HTTP 500 / 401 / 405
  assert.equal(X.parseShareBonusStatus(500, '{}', day).ok, false);
  assert.equal(X.parseShareBonusStatus(405, '{}', day).ok, false);
});

test('eudic.cjs: mobileUnit + claimShareBonus uses mobile UA, fails over portals (incl. WAF 200), blocks shared-pool c/d, and never mutates UNITS', async () => {
  const origTagA = X.UNITS.a.tag;
  const muA = X.mobileUnit('a');
  const muB = X.mobileUnit('b');
  assert.ok(muA && muB);
  assert.notEqual(muA.tag, origTagA, 'mobileUnit must use mobile tag, not desktop tag');
  assert.equal(X.UNITS.a.tag, origTagA, 'mobileUnit must NOT mutate desktop UNITS.a');
  assert.equal(X.mobileUnit('z'), null);

  // Shared-pool units c/d MUST be rejected with zero HTTP calls
  let sharedCalls = 0;
  for (const uid of ['c', 'd']) {
    const rs = await X.claimShareBonus(uid, { user: 'U1', token: 'T1' }, { vip: true, first: 0, launch: 1, camp: '' }, {
      day: '2026-12-14',
      retries: 1,
      sleepMs: 0,
      callFn: async () => { sharedCalls++; return { code: 200, text: '{}' }; },
    });
    assert.equal(rs.ok, false);
    assert.equal(rs.status, 'unsupported_unit');
  }
  assert.equal(sharedCalls, 0);

  const seen = [];
  const res = await X.claimShareBonus('a', { user: 'U1', token: 'T1' }, { vip: true, first: 0, launch: 1, camp: '' }, {
    day: '2026-12-14',
    retries: 1,
    sleepMs: 0,
    callFn: async (method, rel, body, headers, _timeout, portal) => {
      seen.push({ method, rel, body, ua: headers[X.E.kUa], portal });
      if (portal === X.PORTALS[0]) return { code: 200, text: '<html>WAF Challenge</html>' };
      return { code: 200, text: JSON.stringify({ msg: 'ok', share_date: '2026-12-14', golds: 14050 }) };
    },
  });
  assert.equal(res.ok, true);
  assert.equal(res.claimed, true);
  assert.equal(res.golds, 14050);
  assert.equal(seen.length, 2, 'must fail over from primary portal WAF 200 HTML to alt portal');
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

  // Dry-run postOk=false WITHOUT pre-supplied shape MUST skip BEFORE lockShape (0 network calls)
  let calledDry = 0;
  const origCall = X.call;
  X.call = async () => { calledDry++; return { code: 500, text: '{}' }; };
  X.unit('a').shape = null;
  try {
    const resDry = await tingOps.opShare({ u: X.unit('a'), cred: { user: 'U1', token: 'T1' } }, X.PORTALS[0], 'unit-a', {
      day: '2026-12-14',
      postOk: false,
      callPortal: async () => { calledDry++; return { code: 200, text: '{}' }; },
    });
    assert.equal(calledDry, 0, 'dry-run postOk=false must make zero network calls including lockShape');
    assert.equal(resDry.ok, true);
    assert.equal(resDry.skipped, 'post disabled');
  } finally {
    X.call = origCall;
  }

  // resolvePostFlags handles explicit 0/1 and empty fallback
  assert.deepEqual(tingOps.resolvePostFlags({ TING_CHECKIN_POST: '1' }), { postOk: true, shareOk: true });
  assert.deepEqual(tingOps.resolvePostFlags({ TING_CHECKIN_POST: '1', TING_SHARE_POST: '' }), { postOk: true, shareOk: true });
  assert.deepEqual(tingOps.resolvePostFlags({ TING_CHECKIN_POST: '1', TING_SHARE_POST: '0' }), { postOk: true, shareOk: false });
  assert.deepEqual(tingOps.resolvePostFlags({ TING_CHECKIN_POST: '0', TING_SHARE_POST: '1' }), { postOk: false, shareOk: true });

  // Sanitization & brief formatting (golds is total balance, delta is +5)
  const cleanShare = tingOps.sanitizeTrail({ a: resA, b: resB });
  assert.equal(tingOps.formatBrief('share', cleanShare), 'a:POST200分享+5(金14050)｜b:POST403分享已領(金17205)');
  const briefCkWithShare = tingOps.formatBrief('checkin', {
    a: { get_code: 200, checked_in_today: true, stats: { continuous: 5, goldcount: 14050 }, share: resA },
    b: { get_code: 200, checked_in_today: true, stats: { continuous: 38, goldcount: 17205 }, share: resB },
  });
  assert.match(briefCkWithShare, /分享\+5/);
  assert.match(briefCkWithShare, /分享已領/);

  // Explicit null share MUST be surfaced as failure in formatBrief and hasModeFailure
  const briefNullShare = tingOps.formatBrief('checkin', {
    a: { get_code: 200, checked_in_today: true, stats: { continuous: 5, goldcount: 14050 }, share: null },
  });
  assert.match(briefNullShare, /分享失敗0/);
  assert.equal(tingOps.hasModeFailure('checkin', {
    a: { get_code: 200, checked_in_today: true, share: null },
  }), true);
  assert.equal(tingOps.hasModeFailure('share', { a: resA, b: resB }), false);
  assert.equal(tingOps.hasModeFailure('share', { a: { ok: false, code: 500, status: 'http_500' } }), true);
  assert.equal(tingOps.hasModeFailure('share', { a: { ok: true, skipped: 'post disabled' } }), false);
  assert.equal(tingOps.hasModeFailure('checkin', {
    a: { get_code: 200, checked_in_today: true, share: { ok: true, skipped: 'post disabled' } },
  }), false);

  // opCheckin racing 409 verified by follow-up GET sets post_verified=true
  let ckGetCount = 0;
  const raceCk = await tingOps.opCheckin({ u: X.unit('a'), cred: { user: 'U1', token: 'T1' } }, X.PORTALS[0], 'unit-a', {
    day: '2026-12-14',
    postOk: true,
    shape,
    sleepMs: 0,
    callPortal: async (_p, method) => {
      if (method === 'GET') {
        ckGetCount++;
        return ckGetCount === 1
          ? { code: 200, text: JSON.stringify({ ischeckin: false, checkin_date: '2026-12-13' }) }
          : { code: 200, text: JSON.stringify({ ischeckin: true, checkin_date: '2026-12-14', continuous: 5, goldcount: 14050 }) };
      }
      return { code: 409, text: JSON.stringify({ msg: 'already checked in' }) };
    },
  });
  assert.equal(raceCk.post_code, 409);
  assert.equal(raceCk.post_verified, true);
  assert.equal(tingOps.hasModeFailure('checkin', { a: raceCk }), false);
});

test('index.cjs: shouldSkipToday + run() early exit, legacy state upgrade, and multi-round partial recovery', async () => {
  const day = '2026-12-14';
  assert.equal(idx.shouldSkipToday({ day, ok: true, share_ok: true }, day), true);
  assert.equal(idx.shouldSkipToday({ day, ok: true }, day), false, 'legacy state without share_ok must NOT early-exit');
  assert.equal(idx.shouldSkipToday({ day, ok: true, share_ok: false }, day), false);
  assert.equal(idx.shouldSkipToday({ day: '2026-12-13', ok: true, share_ok: true }, day), false);

  // 1) Early exit when state already has ok=true and share_ok=true for today
  let attempts1 = 0;
  let exitCode1 = null;
  const r1 = await idx.run({
    user: 'u',
    pass: 'p',
    day,
    readState: () => ({ day, ok: true, share_ok: true }),
    writeState: () => { throw new Error('must not writeState on early exit'); },
    fullAttempt: async () => { attempts1++; return {}; },
    notify: async () => { throw new Error('must not notify on early exit'); },
    exit: (c) => { exitCode1 = c; },
  });
  assert.equal(r1.skipped, true);
  assert.equal(attempts1, 0);
  assert.equal(exitCode1, 0);

  // 2) Legacy state (missing share_ok) does NOT skip, and multi-round carries verified successes
  const origCall = X.call;
  const origSleep = X.sleep;
  const sharePosts = [];
  let bShareTries = 0;
  let checkinCalls = 0;
  X.sleep = async () => {};
  X.call = async (method, rel, _body, headers) => {
    if (rel === X.E.entry) return { code: 200, text: JSON.stringify({ token: 'TOK', userid: 'UID' }) };
    if (rel === X.E.profile) return { code: 200, text: JSON.stringify({ ting: { istingvip: true } }) };
    if (rel.startsWith(X.E.visit)) {
      checkinCalls++;
      return { code: 200, text: JSON.stringify({ ischeckin: true, checkin_date: day }) };
    }
    if (rel === X.E.shareBonus) {
      const uaHdr = headers[X.E.kUa] || '';
      if (uaHdr.includes(X.MOBILE_TAGS.a)) {
        sharePosts.push('a');
        return { code: 200, text: JSON.stringify({ msg: 'ok', share_date: day, golds: 14050 }) };
      }
      if (uaHdr.includes(X.MOBILE_TAGS.b)) {
        sharePosts.push('b');
        bShareTries++;
        // Fail on round 1 (all retries), succeed on round 2
        if (bShareTries <= 6) return { code: 500, text: '{}' };
        return { code: 200, text: JSON.stringify({ msg: 'ok', share_date: day, golds: 17205 }) };
      }
    }
    return { code: 404, text: '{}' };
  };
  let written = null;
  let notified = '';
  let exitCode2 = null;
  try {
    X.unit('a').shape = null;
    const r2 = await idx.run({
      user: 'u',
      pass: 'p',
      day,
      rounds: 2,
      pauseMs: 0,
      readState: () => ({ day, ok: true }),
      writeState: (st) => { written = st; },
      notify: async (m) => { notified = m; },
      sleep: async () => {},
      exit: (c) => { exitCode2 = c; },
    });
    assert.equal(r2.skipped, false);
    assert.equal(r2.allOk, true);
    assert.equal(exitCode2, 0);
    assert.equal(written.ok, true);
    assert.equal(written.share_ok, true);
    assert.deepEqual(written.share_codes, { a: 200, b: 200 }, 'round 1 share a=200 must be preserved without re-POSTing');
    assert.equal(sharePosts.filter((x) => x === 'a').length, 1, 'already-verified share a must NOT be re-POSTed in round 2');
    // 1 lockShape probe + 4 markUnit GETs in round 1; round 2 skips already-verified check-ins!
    assert.equal(checkinCalls, 5, 'round 2 must skip already-verified a/b/c/d check-ins');
    assert.match(notified, /^ok 200\/200\/200\/200 share 200\/200 pv/);
  } finally {
    X.call = origCall;
    X.sleep = origSleep;
  }
});
