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

test('discover.cjs: 9 verified perennial genre IDs & S-tier archetype sweep dedup/cache/cap', async () => {
  const pol = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'policies', 'policies.json'), 'utf8'));
  const expectedIds = [1304, 1533, 1321, 1318, 1512, 1487, 1324, 1301, 1314];
  assert.deepEqual(DISC.DEFAULT_PERENNIAL_CHART_IDS, expectedIds);
  assert.deepEqual(pol.discovery.perennial_chart_ids, expectedIds);
  for (const dead of [1325, 1404, 1465]) {
    assert.ok(!pol.discovery.perennial_chart_ids.includes(dead));
  }

  // loadSTierArchetypeSeeds skips managed fleet pits & already-collected chart names
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'tp-'));
  const tpPath = path.join(tmp, 'taste_profile.json');
  fs.writeFileSync(tpPath, JSON.stringify({
    s_tier_rss_archetypes: [
      { name: 'On Being with Krista Tippett', subcat: '6-2', tags: ['philosophy'] },
      { name: 'The Rest Is History', subcat: '6-1', tags: ['history'] },
      { name: 'The Peter Attia Drive', subcat: '5-1', tags: ['longevity'] },
      { name: 'Odd Lots', subcat: '3-1', tags: ['macro-finance'] },
      { name: 'Thinking in English', subcat: '1-1', tags: ['flow-speaking'] },
    ],
  }));
  const loaded = DISC.loadSTierArchetypeSeeds({
    profilePath: tpPath,
    managedPitNames: ['On Being with Krista Tippett', 'The Tim Ferriss Show'],
    existingNames: ['The Rest Is History'],
  });
  assert.deepEqual(loaded.map((x) => x.name), ['The Peter Attia Drive', 'Odd Lots', 'Thinking in English']);

  // resolveSTierArchetypeSeeds: reuses candidates.json cache first (0 API), caps Apple Search API calls
  let apiCalls = 0;
  const resolved = await DISC.resolveSTierArchetypeSeeds(loaded, {
    dbItems: {
      '1400828889': { name: 'The Peter Attia Drive', artist: 'Peter Attia', feed_url: 'https://a/rss', genre: 'Health & Fitness' },
    },
    maxApiCalls: 1,
    wafMs: 0,
    searchFn: async (term) => {
      apiCalls++;
      if (term === 'Odd Lots') {
        return [{ collectionId: 1056200096, collectionName: 'Odd Lots', artistName: 'Bloomberg', feedUrl: 'https://b/rss', primaryGenreName: 'Business', genres: ['Business', 'Podcasts'] }];
      }
      return [];
    },
  });
  assert.equal(resolved.cacheHits, 1);
  assert.equal(resolved.apiCalls, 1);
  assert.equal(apiCalls, 1, 'maxApiCalls=1 cap must be respected');
  assert.equal(resolved.seeds.length, 2);
  assert.equal(resolved.seeds[0].seed_source, 's_tier_archetype');
  assert.equal(resolved.seeds[0].s_tier_archetype, true);
  assert.equal(resolved.seeds[0].s_tier_subcat, '5-1');
  assert.equal(resolved.seeds[1].itunes_id, '1056200096');
  assert.equal(resolved.seeds[1].s_tier_subcat, '3-1');

  // Renamed S-tier official feed matching (StarTalk Radio <-> StarTalk with Neil deGrasse Tyson)
  assert.equal(DISC.matchArchetypeTitle('StarTalk Radio', 'StarTalk with Neil deGrasse Tyson'), true);
  assert.equal(DISC.matchArchetypeTitle('The Daily', 'Daily with Someone'), false);

  fs.unlinkSync(tpPath);
  fs.rmdirSync(tmp);
});

test('candidates.cjs: v3 scoring boosts longevity/neuroscience/investing & Q3 three gray zones precision', () => {
  const now = Date.parse('2026-12-16T12:00:00Z');

  // Upgraded perennial/learning weights for longevity, medicine, neuroscience, investing
  const attia = {
    name: 'The Peter Attia Drive',
    genre: 'Health & Fitness',
    genres: ['Health & Fitness', 'Medicine'],
    description: 'Deep dives on longevity, healthspan, preventive medicine, biochemistry and metabolism.',
    rss: { items: 320, enclosures: 320, eps_week: 1.0, median_min: 95, latest: '2026-12-10', language: 'en', sample_titles: ['Longevity and Biochemistry'] },
  };
  assert.ok(DB.perenScore(attia) >= 14, `expected longevity/medicine peren >= 14, got ${DB.perenScore(attia)}`);
  assert.ok(DB.learnScore(attia) >= 12, `expected longevity/medicine learn >= 12, got ${DB.learnScore(attia)}`);

  // Q3 Gray Zone #1: Longform low-cadence policy/investigative ALLOWED vs daily/short/partisan REJECTED
  const ezra = DB.evaluateHardRedlines({
    name: 'The Ezra Klein Show', genre: 'Politics', genres: ['Politics', 'News'],
    description: 'Longform interviews on public policy, institutions, economics and ideas.',
    rss: { items: 400, enclosures: 400, eps_week: 2.0, median_min: 68, latest: '2026-12-12', language: 'en' },
  }, now);
  assert.equal(ezra.rejected, false, `Ezra Klein longform policy must pass: ${ezra.reason}`);
  assert.equal(ezra.gray_zone, 'longform_policy_investigative');

  const sixty = DB.evaluateHardRedlines({
    name: '60 Minutes', genre: 'News', genres: ['News'],
    description: 'Longform investigative journalism and in-depth special reports.',
    rss: { items: 300, enclosures: 300, eps_week: 1.0, median_min: 45, latest: '2026-12-12', language: 'en' },
  }, now);
  assert.equal(sixty.rejected, false, `60 Minutes investigative must pass: ${sixty.reason}`);
  assert.equal(sixty.gray_zone, 'longform_policy_investigative');

  const bulwark = DB.evaluateHardRedlines({
    name: 'The Bulwark Daily', genre: 'Politics', genres: ['Politics'],
    description: 'Daily political news and election commentary.',
    rss: { items: 500, enclosures: 500, eps_week: 5.0, median_min: 55, latest: '2026-12-12', language: 'en' },
  }, now);
  assert.equal(bulwark.rejected, true, 'High-frequency daily politics must remain hard-rejected');

  const shortPol = DB.evaluateHardRedlines({
    name: 'Quick Policy Brief', genre: 'Politics', genres: ['Politics'],
    rss: { items: 200, enclosures: 200, eps_week: 2.0, median_min: 22, latest: '2026-12-12', language: 'en' },
  }, now);
  assert.equal(shortPol.rejected, true, 'Short politics (<40m) must remain hard-rejected');

  const partisanCallIn = DB.evaluateHardRedlines({
    name: 'Outrage Hour', genre: 'Politics', genres: ['Politics'],
    description: 'Live partisan talk radio call-in show with hot takes.',
    rss: { items: 100, enclosures: 100, eps_week: 1.5, median_min: 55, latest: '2026-12-12', language: 'en' },
  }, now);
  assert.equal(partisanCallIn.rejected, true, 'Partisan call-in talk radio must remain hard-rejected');

  // Q3 Gray Zone #2: English flow / IELTS ALLOWED vs rote bilingual drills REJECTED
  const flow = DB.evaluateHardRedlines({
    name: 'Thinking in English', genre: 'Language Learning', genres: ['Language Learning', 'Education'],
    description: 'Develop English fluency by exploring philosophy, science and world affairs.',
    rss: { items: 350, enclosures: 350, eps_week: 2.0, median_min: 24, latest: '2026-12-12', language: 'en' },
  }, now);
  assert.equal(flow.rejected, false, `Thinking in English must pass: ${flow.reason}`);
  assert.equal(flow.gray_zone, 'english_flow_exam');

  const rote = DB.evaluateHardRedlines({
    name: 'Gwen每日早读英语', genre: 'Language Learning', genres: ['Language Learning'],
    description: '每日一句英文早读跟读打卡。',
    rss: { items: 500, enclosures: 500, eps_week: 7.0, median_min: 20, latest: '2026-12-12', language: 'en' },
  }, now);
  assert.equal(rote.rejected, true, 'Rote daily-sentence bilingual drill must be hard-rejected');

  // Q3 Gray Zone #3: Nonfiction humanities analysis ALLOWED vs audio drama / true crime / comedy REJECTED
  const lit = DB.evaluateHardRedlines({
    name: 'Hardcore Literature', genre: 'Books', genres: ['Arts', 'Books'],
    description: 'Deep close reading and literary criticism of classic literature.',
    rss: { items: 180, enclosures: 180, eps_week: 1.0, median_min: 62, latest: '2026-12-12', language: 'en' },
  }, now);
  assert.equal(lit.rejected, false);
  assert.equal(lit.gray_zone, 'nonfiction_humanities_analysis');

  const musicology = DB.evaluateHardRedlines({
    name: 'Switched on Pop', genre: 'Music', genres: ['Music', 'Leisure'],
    description: 'A musicology podcast breaking down songwriting and music history.',
    rss: { items: 260, enclosures: 260, eps_week: 1.0, median_min: 44, latest: '2026-12-12', language: 'en' },
  }, now);
  assert.equal(musicology.rejected, false, `Musicology analysis must pass: ${musicology.reason}`);
  assert.equal(musicology.gray_zone, 'nonfiction_humanities_analysis');

  const mythAnalysis = DB.evaluateHardRedlines({
    name: 'Nordic Mythology Podcast', genre: 'Fiction', genres: ['Fiction'],
    description: 'Academic scholarly analysis of ancient history, Norse myths and folklore.',
    rss: { items: 200, enclosures: 200, eps_week: 1.0, median_min: 55, latest: '2026-12-12', language: 'en' },
  }, now);
  assert.equal(mythAnalysis.rejected, false, `Scholarly mythology analysis must pass: ${mythAnalysis.reason}`);
  assert.equal(mythAnalysis.gray_zone, 'nonfiction_humanities_analysis');

  const audioDrama = DB.evaluateHardRedlines({
    name: 'The Sandman', genre: 'Fiction', genres: ['Fiction', 'Drama'],
    description: 'Full cast scripted audio drama adaptation of mythology.',
    rss: { items: 40, enclosures: 40, eps_week: 1.0, median_min: 50, latest: '2026-12-12', language: 'en' },
  }, now);
  assert.equal(audioDrama.rejected, true, 'Scripted audio drama must remain hard-rejected');

  const oldRadio = DB.evaluateHardRedlines({
    name: 'The Great Detectives of Old Time Radio | Daily Mystery Dramas', genre: 'Performing Arts', genres: ['Arts', 'Performing Arts'],
    description: 'Classic old time radio mystery dramas.',
    rss: { items: 300, enclosures: 300, eps_week: 6.0, median_min: 30, latest: '2026-12-12', language: 'en' },
  }, now);
  assert.equal(oldRadio.rejected, true, 'Old time radio mystery drama must be hard-rejected');

  const comedy = DB.evaluateHardRedlines({
    name: 'Spitballers Comedy Podcast', genre: 'Comedy', genres: ['Comedy'],
    description: 'Hilarious banter and comedy chat.',
    rss: { items: 300, enclosures: 300, eps_week: 1.0, median_min: 50, latest: '2026-12-12', language: 'en' },
  }, now);
  assert.equal(comedy.rejected, true, 'Pure comedy must remain hard-rejected');

  // Precision regressions verified against live Apple charts:
  // 1) Luke's English Podcast (primary Language Learning, secondary Comedy) -> ALLOWED + english_flow_exam
  const luke = DB.evaluateHardRedlines({
    name: "Luke's ENGLISH Podcast - Learn British English with Luke Thompson",
    genre: 'Language Learning', genres: ['Language Learning', 'Education', 'Comedy'],
    description: 'Award-winning podcast for learners of English picking up natural British English.',
    rss: { items: 1000, enclosures: 1000, eps_week: 1.0, median_min: 94, latest: '2026-12-12', language: 'en' },
  }, now);
  assert.equal(luke.rejected, false, `Luke's English must pass despite secondary Comedy: ${luke.reason}`);
  assert.equal(luke.gray_zone, 'english_flow_exam');

  // 2) Coffee Break French (non-English language course taught in English) -> REJECTED, NOT english_flow_exam
  const cbf = DB.evaluateHardRedlines({
    name: 'Coffee Break French', genre: 'Language Learning', genres: ['Language Learning', 'Education', 'Courses'],
    description: 'Learn French in coffee-break lessons with native French speakers.',
    rss: { items: 340, enclosures: 340, eps_week: 0.7, median_min: 19, latest: '2026-11-30', language: 'en' },
  }, now);
  assert.equal(cbf.rejected, true, 'Non-English language course must be rejected');
  assert.equal(cbf.gray_zone, '');

  // 3) UK/AU Sports & Sports News (Stick to Football / The Rest Is Football) -> REJECTED, NEVER longform_policy_investigative
  const stick = DB.evaluateHardRedlines({
    name: 'Stick to Football', genre: 'Football', genres: ['Football', 'Sport', 'News', 'Sports News'],
    description: 'Football pundits discuss Premier League matches.',
    rss: { items: 180, enclosures: 180, eps_week: 1.5, median_min: 62, latest: '2026-12-12', language: 'en' },
  }, now);
  assert.equal(stick.rejected, true, 'Sports show must be rejected');
  assert.equal(stick.gray_zone, '', 'Sports News must never trigger longform_policy_investigative');

  // 4) True Crime primaryGenre with secondary Society & Culture / Documentary -> REJECTED
  const casefile = DB.evaluateHardRedlines({
    name: 'Casefile True Crime', genre: 'True Crime', genres: ['True Crime', 'Society & Culture', 'Documentary'],
    description: 'Fact is scarier than fiction. True crime cases.',
    rss: { items: 300, enclosures: 300, eps_week: 0.8, median_min: 65, latest: '2026-12-10', language: 'en' },
  }, now);
  assert.equal(casefile.rejected, true, 'Primary True Crime must be rejected even with secondary Society & Culture');

  // 5) Nonfiction History with secondary Drama tag (Real Dictators) -> ALLOWED (not false audio_drama kill)
  const dictators = DB.evaluateHardRedlines({
    name: 'Real Dictators', genre: 'History', genres: ['History', 'Fiction', 'Drama'],
    description: "Explores the hidden lives of history's tyrants with eyewitnesses and expert historians.",
    rss: { items: 200, enclosures: 200, eps_week: 1.0, median_min: 48, latest: '2026-12-10', language: 'en' },
  }, now);
  assert.equal(dictators.rejected, false, `Nonfiction history with secondary Drama must pass: ${dictators.reason}`);

  // 6) Fiction readings (Selected Shorts / Treasure Island) & pure History (In Our Time) -> NO false nonfiction_humanities_analysis badge
  const shorts = DB.evaluateHardRedlines({
    name: 'Selected Shorts', genre: 'Books', genres: ['Books', 'Arts', 'Fiction'],
    description: 'Our greatest actors transport us through the magic of fiction, one short story at a time, from literature and theater.',
    rss: { items: 200, enclosures: 200, eps_week: 1.0, median_min: 50, latest: '2026-12-10', language: 'en' },
  }, now);
  assert.equal(shorts.gray_zone, '', 'Fiction reading show must not get nonfiction_humanities_analysis');

  const inOurTime = DB.evaluateHardRedlines({
    name: 'In Our Time', genre: 'History', genres: ['History'],
    description: 'Explores history, philosophy, religion, science, literature, art and culture.',
    rss: { items: 1000, enclosures: 1000, eps_week: 1.0, median_min: 45, latest: '2026-12-10', language: 'en-gb' },
  }, now);
  assert.equal(inOurTime.rejected, false);
  assert.equal(inOurTime.gray_zone, '', 'Pure History show should not receive noisy gray_zone badge');
});

test('discover.cjs & candidates.cjs: owned-fleet matching (owners/sidecar RSS/approvals) and mergeDB historical sweep', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'owned-fleet-'));
  fs.mkdirSync(path.join(tmp, 'podcast'), { recursive: true });
  fs.mkdirSync(path.join(tmp, 'state'), { recursive: true });

  fs.writeFileSync(path.join(tmp, 'podcast', 'hardcore_lit_onboard.json'), JSON.stringify({
    slug: 'hardcore_lit',
    name: 'Hardcore Literature',
    short: 'Hardcore Literature',
    rss: 'https://rss.libsyn.com/shows/220640/destinations/1608563.xml',
  }));
  fs.writeFileSync(path.join(tmp, 'state', 'gate-state.json'), JSON.stringify({
    approvals: [
      { itunes_id: 1537788786, name: 'The Rest Is History', slug: 'the_rest_is_history', refunded: false },
      { itunes_id: 999999999, name: 'Refunded Show', slug: 'refunded_show', refunded: true },
    ],
  }));
  const pol = {
    podcast: { owners: { 'The Tim Ferriss Show': { repo: 'tf-engine', writer: 'tfs_engine' } } },
    allocation: { series_anchor: { 'Anchored Show': 'fleet6591' } },
    pipeline: { pits: [{ family: 'hardcore_lit', prefix: 'Hardcore Literature', search: 'Hardcore Literature' }] },
  };

  const owned = DISC.loadOwnedFleet(pol, tmp);
  assert.equal(DISC.isOwnedCandidate({ itunes_id: '1537788786', name: 'Renamed TRIH' }, owned), true);
  assert.equal(DISC.isOwnedCandidate({ name: 'Different Name', feed_url: 'http://www.rss.libsyn.com/shows/220640/destinations/1608563.xml?utm_source=x' }, owned), true);
  assert.equal(DISC.isOwnedCandidate({ name: 'The Tim Ferriss Show' }, owned), true);
  assert.equal(DISC.isOwnedCandidate({ name: 'Anchored Show' }, owned), true);
  assert.equal(DISC.isOwnedCandidate({ itunes_id: '999999999', name: 'Refunded Show' }, owned), false);
  assert.equal(DISC.isOwnedCandidate({ name: 'The Rest Is Science', feed_url: 'https://other/rss' }, owned), false);

  // mergeDB must sweep untouched off-chart owned items (e.g. Hardcore Literature) to active + complete
  const dbFile = path.join(tmp, 'state', 'candidates.json');
  fs.writeFileSync(dbFile, JSON.stringify({
    version: 2,
    items: {
      '1485574125': {
        name: 'Hardcore Literature',
        genre: 'Books',
        feed_url: 'https://rss.libsyn.com/shows/220640/destinations/1608563.xml',
        status: 'candidate',
        coverage_status: 'incomplete_or_stale',
        coverage: { '2026-W50': { status: 'incomplete_or_stale' } },
        rss: { items: 93, enclosures: 93, median_min: 60, latest: '2026-11-20', language: 'en' },
      },
      '777777': {
        name: 'The Rest Is Science',
        genre: 'Science',
        feed_url: 'https://feeds.example.org/rest-is-science',
        status: 'candidate',
        coverage_status: 'absent',
        coverage: { '2026-W50': { status: 'absent' } },
        rss: { items: 40, enclosures: 40, median_min: 48, latest: '2026-12-10', language: 'en' },
      },
    },
  }));

  const merged = await DB.mergeDB([], {}, '2026-W51', {
    dbPath: dbFile,
    ownedFleet: owned,
    isOwnedFn: (key, item, fleet) => DISC.isOwnedCandidate(Object.assign({ itunes_id: key }, item), fleet),
  });
  assert.equal(merged.items['1485574125'].status, 'active');
  assert.equal(merged.items['1485574125'].coverage_status, 'complete');
  assert.equal(merged.items['1485574125'].coverage['2026-W51'].gap_summary, '艦隊既有維護節目（跳過）');
  assert.equal(merged.items['777777'].status, 'candidate');
  assert.equal(merged.items['777777'].coverage_status, 'absent');

  fs.unlinkSync(path.join(tmp, 'podcast', 'hardcore_lit_onboard.json'));
  fs.unlinkSync(path.join(tmp, 'state', 'gate-state.json'));
  fs.unlinkSync(dbFile);
  fs.rmdirSync(path.join(tmp, 'podcast'));
  fs.rmdirSync(path.join(tmp, 'state'));
  fs.rmdirSync(tmp);
});
