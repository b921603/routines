'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const X = require('../lib/eudic.cjs');
const DB = require('../lib/candidates.cjs');
const DISC = require('../jobs/discover.cjs');
const PROV = require('../jobs/fleet_provision.cjs');

test('candidates: PEREN_LO_RE uses word boundaries (no false kill on Pollan/mismatch)', () => {
  const clean = {
    name: 'Consciousness & Wisdom with Michael Pollan',
    genre: 'Philosophy',
    description: 'Deep conversations on mismatch between ancient biology and modern life.',
    rss: { median_min: 55, sample_titles: ['Michael Pollan on Mind', 'The Mismatch Hypothesis'] },
  };
  const noisy = {
    name: 'Weekly News Recap',
    genre: 'News',
    description: 'Latest breaking election poll update, episode 42.',
    rss: { median_min: 20, sample_titles: ['Breaking Election Poll Today', 'Episode 42 Recap'] },
  };
  assert.ok(DB.perenScore(clean) >= 13, `expected >=13, got ${DB.perenScore(clean)}`);
  assert.ok(DB.perenScore(noisy) <= 2, `expected <=2, got ${DB.perenScore(noisy)}`);
});

test('candidates: parseRssXml handles <item attr>, channel description, clean sample_titles', () => {
  const xml = `<?xml version="1.0"?>
  <rss><channel>
    <title>History Deep Dive</title>
    <image><title>Channel Logo Title Should Not Pollute</title></image>
    <language>en-GB</language>
    <itunes:type>episodic</itunes:type>
    <description><![CDATA[<p>Rich <b>history</b> &amp; philosophy conversations.</p>]]></description>
    <item id="1"><title><![CDATA[Episode [One] — Ancient Greece]]></title><pubDate>Mon, 01 Dec 2026 10:00:00 GMT</pubDate><itunes:duration>01:02:00</itunes:duration><enclosure url="https://a/1.mp3" /></item>
    <item class="x"><title>Episode Two — Stoic Ethics</title><pubDate>Mon, 24 Nov 2026 10:00:00 GMT</pubDate><itunes:duration>48:30</itunes:duration><enclosure url="https://a/2.mp3" /></item>
  </channel></rss>`;
  const m = DB.parseRssXml(xml);
  assert.equal(m.items, 2);
  assert.equal(m.enclosures, 2);
  assert.equal(m.description, 'Rich history & philosophy conversations.');
  assert.equal(m.sample_titles[0], 'Episode [One] — Ancient Greece');
  assert.ok(!m.sample_titles.some((t) => t.includes('Channel Logo')));
  assert.equal(m.language, 'en-GB');
  assert.ok(m.est_backfill_days > 0);
});

test('candidates: Q1 four hard redlines + >2000 evergreen protection + major allowed', () => {
  const now = Date.parse('2026-12-13T12:00:00Z');
  // 1) Pure Entertainment / Fiction -> rejected
  assert.equal(DB.evaluateHardRedlines({ name: 'Murder Files', genre: 'True Crime', genres: ['True Crime'], rss: { items: 50, enclosures: 50, median_min: 40, latest: '2026-12-01', language: 'en' } }, now).rejected, true);
  // 2) Ephemeral Politics / Daily News -> rejected
  assert.equal(DB.evaluateHardRedlines({ name: 'Daily News Brief', genre: 'Daily News', genres: ['Daily News'], rss: { items: 200, enclosures: 200, median_min: 25, latest: '2026-12-12', eps_week: 5, language: 'en' } }, now).rejected, true);
  // 3) Truncated / Paywall RSS -> rejected
  assert.equal(DB.evaluateHardRedlines({ name: 'Paywall Pod', genre: 'History', track_count: 400, rss: { items: 30, enclosures: 30, median_min: 45, latest: '2026-12-01', oldest: '2020-01-01', language: 'en' } }, now).rejected, true);
  // 4) Too short (< 15 min) or Abandoned (> 365d non-serial) -> rejected
  assert.equal(DB.evaluateHardRedlines({ name: 'Short Tips', genre: 'Science', rss: { items: 100, enclosures: 100, median_min: 8.5, latest: '2026-12-01', language: 'en' } }, now).rejected, true);
  assert.equal(DB.evaluateHardRedlines({ name: 'Dead Pod', genre: 'Science', rss: { items: 100, enclosures: 100, median_min: 45, latest: '2024-01-01', language: 'en' } }, now).rejected, true);
  // Non-English -> rejected
  assert.equal(DB.evaluateHardRedlines({ name: 'Podcast FR', genre: 'History', rss: { items: 100, enclosures: 100, median_min: 45, latest: '2026-12-01', language: 'fr' } }, now).rejected, true);
  // >2000 evergreen major show with open RSS -> ALLOWED!
  const giant = DB.evaluateHardRedlines({
    name: 'In Our Time', artist: 'BBC Radio 4', genre: 'History', genres: ['History'],
    track_count: 2500, rss: { items: 2450, enclosures: 2450, median_min: 46, latest: '2026-12-10', oldest: '2001-01-01', language: 'en-gb' },
  }, now);
  assert.equal(giant.rejected, false, `evergreen giant must pass: ${giant.reason}`);
});

test('eudic.cjs: channel-group filter, word-boundary token match & 4-state Q3 coverage', () => {
  // Channel-group filter ignores 单集 hits
  const raw = {
    items: [
      { name: '单集', items: [{ uuid: 'ep1', title: 'Lore Episode 1', item_type: 2 }] },
      { name: '频道', items: [{ uuid: 'ch1', title: 'Reading Explorer L1', child_count: 40, update_time: '2026-12-01T00:00:00Z' }] },
    ],
  };
  const { channels } = X.extractChannelGroup(raw);
  assert.equal(channels.length, 1);
  assert.equal(channels[0].uuid, 'ch1');

  // Word-boundary token matching prevents "Lore" matching "Reading Explorer"
  assert.equal(X.titleTokensMatch('Lore', 'Reading Explorer L1'), false);
  assert.equal(X.titleTokensMatch('The Tim Ferriss Show', 'The Tim Ferriss Show #001-100'), true);
  assert.equal(X.titleTokensMatch('In Our Time', 'In Our Time: History'), true);

  const now = Date.parse('2026-12-13T00:00:00Z');
  const feed = { items: 200, latest: '2026-12-10', eps_week: 1.0 };

  assert.equal(X.classifyCoverage(null, feed, {}, now).status, 'unknown');
  assert.equal(X.classifyCoverage([], feed, {}, now).status, 'absent');
  // Ratio 50/200 = 25% < 70% -> incomplete_or_stale (eligible!)
  const lowCov = X.classifyCoverage([{ title: 'Show', episode_count: 50, last_update: '2026-12-05T00:00:00Z' }], feed, {}, now);
  assert.equal(lowCov.status, 'incomplete_or_stale');
  // Ratio 180/200 = 90%, but stale 90 days > 60d -> incomplete_or_stale (eligible!)
  const staleCov = X.classifyCoverage([{ title: 'Show', episode_count: 180, last_update: '2026-09-01T00:00:00Z' }], feed, {}, now);
  assert.equal(staleCov.status, 'incomplete_or_stale');
  // Multi-bucket archive: 100 + 80 = 180/200 (90%) and fresh -> complete (skip!)
  const fullBuckets = X.classifyCoverage([
    { title: 'Show 001-100', episode_count: 100, last_update: '2026-10-01T00:00:00Z' },
    { title: 'Show 101-200', episode_count: 80, last_update: '2026-12-09T00:00:00Z' },
  ], feed, {}, now);
  assert.equal(fullBuckets.status, 'complete');
});

test('discover.cjs: loadSearchHints loads accepted off-chart seeds', () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'hints-'));
  const fp = path.join(tmp, 'search_hints.json');
  fs.writeFileSync(fp, JSON.stringify([
    {
      results: [
        { name: 'Hidden Brain', itunes_id: '1028908750', feed_url: 'https://feeds.simplecast.com/hb', accepted: true },
        { name: 'Rejected Show', itunes_id: '999', accepted: false },
      ],
    },
  ]));
  const seeds = DISC.loadSearchHints(fp);
  assert.equal(seeds.length, 1);
  assert.equal(seeds[0].name, 'Hidden Brain');
  assert.equal(seeds[0].seed_source, 'search_hints');
  fs.unlinkSync(fp);
  fs.rmdirSync(tmp);
});

test('fleet_provision.cjs: gmail_manual masks PII email and defaults to pending_phone_bind', () => {
  const email = PROV.buildPlusAlias('exampleuser@gmail.com', 'tingfleet99aa');
  assert.equal(email, 'exampleuser+tingfleet99aa@gmail.com');
  const masked = PROV.maskEmail(email);
  assert.equal(masked, 'exa***+tingfleet99aa@gmail.com');
  assert.ok(!masked.includes('exampleuser'));
  const entry = PROV.buildShadowEntry('tingfleet99aa', email, 'gmail_manual', '2026-12-13');
  assert.equal(entry.email, 'exa***+tingfleet99aa@gmail.com');
  assert.equal(entry.status, 'pending_phone_bind');
  assert.equal(entry.phone_bound, false);
});
