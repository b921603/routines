'use strict';
/* sweep v3 — weekly candidate discovery + S-tier archetype sweep + coverage probe + candidate DB merge.
 * Pulls 4 English-market charts (us/gb/au/ca) + 9 verified evergreen genre charts +
 * state/search_hints.json off-chart seeds + policies/taste_profile.json S-tier RSS archetypes,
 * enriches via Apple Lookup & RSS, evaluates Q1/Q3 redlines & gray zones,
 * probes target catalog channel coverage (4-state: absent/incomplete_or_stale/complete/unknown),
 * merges into state/candidates.json, and writes state/discovery-<week>.json. */
const fs = require('fs');
const path = require('path');
const X = require('../lib/eudic.cjs');
const DB = require('../lib/candidates.cjs');
const { fetchText, fetchJSON } = require('../lib/http_fetch.cjs');

const REPO_ROOT = path.join(__dirname, '..');
const P = X.readPolicies();
const D = (P.discovery || {});
const CUR = ((P.pipeline || {}).curation) || {};
const GENRE_BONUS = Array.from(new Set([
  ...(D.genre_bonus || []),
  ...((P.pipeline && P.pipeline.genre_bonus) || []),
]));
const WAF = (P.pacing && P.pacing.waf_ms) || 350;
const DEFAULT_PERENNIAL_CHART_IDS = [1304, 1533, 1321, 1318, 1512, 1487, 1324, 1301, 1314];
const FUNNEL_V3 = (CUR && CUR.funnel_v3) || {};
const TASTE_PROFILE_PATH = path.join(REPO_ROOT, FUNNEL_V3.taste_profile || 'policies/taste_profile.json');

function isojwk(d) {
  const dt = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()));
  const day = dt.getUTCDay() || 7;
  dt.setUTCDate(dt.getUTCDate() + 4 - day);
  const start = new Date(Date.UTC(dt.getUTCFullYear(), 0, 1));
  const wk = Math.ceil(((dt - start) / 864e5 + 1) / 7);
  return `${dt.getUTCFullYear()}-W${String(wk).padStart(2, '0')}`;
}

function parseLangArg(argv = process.argv.slice(2), env = process.env) {
  let lang = String((env && env.CURATION_LANG) || 'en').trim().toLowerCase();
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === '--lang' && argv[i + 1]) {
      lang = String(argv[++i]).trim().toLowerCase();
    } else if (argv[i].startsWith('--lang=')) {
      lang = argv[i].slice('--lang='.length).trim().toLowerCase();
    }
  }
  return lang === 'es' ? 'es' : 'en';
}

function norm(s) {
  return String(s || '').normalize('NFC').toLowerCase().replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
}

function score(entry, rank, total, genreBonus = GENRE_BONUS) {
  const rankScore = Math.round(((total - rank) / total) * 6);
  const genres = (entry.genres || []).map(norm);
  const bonus = (genreBonus || GENRE_BONUS).filter((g) => genres.includes(norm(g))).length;
  return Math.min(10, rankScore + bonus * 1.5);
}

async function lookupJSON(id, mk) {
  return fetchJSON(`https://itunes.apple.com/lookup?id=${id}&country=${mk}&entity=podcast`);
}

async function searchItunesPodcast(term, country = '') {
  const q = encodeURIComponent(String(term || '').trim());
  if (!q) return [];
  const cc = country ? `&country=${encodeURIComponent(country)}` : '';
  const j = await fetchJSON(`https://itunes.apple.com/search?term=${q}&media=podcast&entity=podcast${cc}&limit=3`);
  return (j && Array.isArray(j.results)) ? j.results : [];
}

function matchArchetypeTitle(archName, candName) {
  const a = norm(archName);
  const b = norm(candName);
  if (!a || !b) return false;
  if (a === b) return true;
  const bHead = norm(String(candName || '').split(/[:|—–]| - /)[0]);
  if (bHead && a === bHead) return true;
  if (/\b(summary|unofficial|recap|companion|fan club)\b/i.test(String(candName || ''))) return false;
  if (X.titleTokensMatch(archName, candName)) return true;
  // Handle renamed official feeds (e.g. "StarTalk Radio" <-> "StarTalk with Neil deGrasse Tyson")
  const stripBase = (s) => norm(String(s || '').split(/[:|—–]| - |\b(?:with|con)\b/i)[0])
    .replace(/^(?:the|el|la|los|las)\s+/, '')
    .replace(/\s+(radio|podcast|podcasts|show)$/, '')
    .trim();
  const aBase = stripBase(archName);
  const bBase = stripBase(candName);
  if (aBase && bBase && aBase.length >= 6 && aBase === bBase) return true;
  return false;
}

function loadSTierArchetypeSeeds(opts = {}) {
  const profilePath = opts.profilePath || TASTE_PROFILE_PATH;
  const managedPitNames = opts.managedPitNames || loadManagedPitNames(P);
  const existingNames = opts.existingNames || [];
  if (!fs.existsSync(profilePath)) return [];
  try {
    const raw = JSON.parse(fs.readFileSync(profilePath, 'utf8'));
    const list = Array.isArray(raw && raw.s_tier_rss_archetypes) ? raw.s_tier_rss_archetypes : [];
    const seen = new Set();
    const out = [];
    for (const a of list) {
      if (!a || !a.name) continue;
      const nm = String(a.name).trim();
      const k = norm(nm);
      if (!k || seen.has(k)) continue;
      if (managedPitNames.some((mn) => matchArchetypeTitle(mn, nm) || X.titleTokensMatch(nm, mn))) continue;
      if (existingNames.some((en) => matchArchetypeTitle(nm, en))) continue;
      seen.add(k);
      out.push({
        name: nm,
        subcat: String(a.subcat || '').trim(),
        secondary_subcats: Array.isArray(a.secondary_subcats) ? a.secondary_subcats : [],
        tags: Array.isArray(a.tags) ? a.tags : [],
      });
    }
    return out;
  } catch (_) {
    return [];
  }
}

async function resolveSTierArchetypeSeeds(archetypes, opts = {}) {
  const dbItems = opts.dbItems || {};
  const maxApiCalls = opts.maxApiCalls !== undefined ? Number(opts.maxApiCalls) : 18;
  const defaultMarket = opts.defaultMarket || 'us';
  const searchFn = opts.searchFn || ((term) => searchItunesPodcast(term, defaultMarket !== 'us' ? defaultMarket : ''));
  const sleepFn = opts.sleepFn || X.sleep;
  const wafMs = opts.wafMs !== undefined ? Number(opts.wafMs) : WAF;

  const dbList = Object.entries(dbItems)
    .filter(([k, v]) => /^\d+$/.test(String(k)) && v && v.name)
    .map(([k, v]) => ({ key: String(k), item: v }));

  const seeds = [];
  let apiCalls = 0;
  let cacheHits = 0;

  for (const arch of (archetypes || [])) {
    if (!arch || !arch.name) continue;
    // 1) Reuse existing candidates.json itunes_id cache (0 Apple Search calls)
    const cached = dbList.find((e) => matchArchetypeTitle(arch.name, e.item.name));
    if (cached) {
      cacheHits++;
      const it = cached.item;
      seeds.push({
        name: String(it.name || arch.name).trim(),
        artist: String(it.artist || '').trim(),
        url: String(it.view_url || '').trim(),
        view_url: String(it.view_url || '').trim(),
        itunes_id: cached.key,
        feed_url: String(it.feed_url || '').trim(),
        track_count: Number(it.track_count || 0),
        genre: String(it.genre || ''),
        genres: Array.isArray(it.genres) ? it.genres : (it.genre ? [it.genre] : []),
        score: 8.5,
        market: defaultMarket,
        seed_source: 's_tier_archetype',
        s_tier_archetype: true,
        s_tier_subcat: arch.subcat || '',
      });
      continue;
    }

    // 2) Apple Search API fallback (capped at maxApiCalls per weekly sweep)
    if (apiCalls >= maxApiCalls) continue;
    apiCalls++;
    try {
      const results = await searchFn(arch.name);
      const hit = (results || []).find((r) =>
        r && matchArchetypeTitle(arch.name, r.collectionName || r.trackName || '')
      );
      if (hit && hit.collectionId) {
        seeds.push({
          name: String(hit.collectionName || hit.trackName || arch.name).trim(),
          artist: String(hit.artistName || '').trim(),
          url: String(hit.collectionViewUrl || '').trim(),
          view_url: String(hit.collectionViewUrl || '').trim(),
          itunes_id: String(hit.collectionId),
          feed_url: String(hit.feedUrl || '').trim(),
          track_count: Number(hit.trackCount || 0),
          genre: String(hit.primaryGenreName || ''),
          genres: Array.isArray(hit.genres) ? hit.genres.filter((g) => g && g !== 'Podcasts') : [],
          artwork_url: String(hit.artworkUrl600 || ''),
          score: 8.5,
          market: defaultMarket,
          seed_source: 's_tier_archetype',
          s_tier_archetype: true,
          s_tier_subcat: arch.subcat || '',
        });
      }
    } catch (_) { /* isolated */ }
    if (wafMs > 0) await sleepFn(wafMs);
  }

  return { seeds, apiCalls, cacheHits };
}

async function enrich(c) {
  if (!c.itunes_id) return;
  try {
    const j = await lookupJSON(c.itunes_id, c.market || 'us');
    const r = (j && j.results && j.results[0]) || {};
    if (r.feedUrl) c.feed_url = r.feedUrl;
    if (r.trackCount) c.track_count = r.trackCount;
    if (r.releaseDate) c.release_date = r.releaseDate;
    if (r.primaryGenreName) c.genre = r.primaryGenreName;
    if (Array.isArray(r.genres) && r.genres.length) {
      c.genres = Array.from(new Set([...(c.genres || []), ...r.genres.filter((g) => g && g !== 'Podcasts')]));
    }
    if (r.trackViewUrl) c.view_url = r.trackViewUrl;
    if (r.artworkUrl600) c.artwork_url = r.artworkUrl600;
    if (!c.artist && r.artistName) c.artist = r.artistName;
  } catch (_) { /* stays blank */ }
}

async function feedCheck(c) {
  if (!c.feed_url) return;
  try {
    const txt = await fetchText(c.feed_url, { timeout: 30000 });
    const items = (txt.match(/<item\b[^>]*>[\s\S]*?<\/item>/gi) || []).length;
    const enc = (txt.match(/<enclosure\b[^>]*\burl=/gi) || []).length;
    c.feed_check = { ok: items > 0, items, enclosures: enc };
  } catch (_) { /* stays blank */ }
}

function loadSearchHints(hintsPath = path.join(REPO_ROOT, 'state', 'search_hints.json')) {
  if (!fs.existsSync(hintsPath)) return [];
  try {
    const raw = JSON.parse(fs.readFileSync(hintsPath, 'utf8'));
    const runs = Array.isArray(raw) ? raw : (Array.isArray(raw.runs) ? raw.runs : [raw]);
    const seeds = [];
    const seen = new Set();
    for (const run of runs) {
      const results = (run && Array.isArray(run.results)) ? run.results : (run && run.name ? [run] : []);
      for (const r of results) {
        if (!r || !r.name) continue;
        if (r.accepted === false) continue;
        const key = String(r.itunes_id || norm(r.name));
        if (!key || seen.has(key)) continue;
        seen.add(key);
        seeds.push({
          name: String(r.name).trim(),
          artist: String(r.artist || '').trim(),
          url: String(r.view_url || '').trim(),
          itunes_id: r.itunes_id ? String(r.itunes_id) : '',
          feed_url: String(r.feed_url || '').trim(),
          track_count: Number(r.track_count || 0),
          genres: Array.isArray(r.genres) ? r.genres : [],
          score: 7.5,
          market: 'us',
          seed_source: 'search_hints',
        });
      }
    }
    return seeds;
  } catch (_) {
    return [];
  }
}

function loadLocalKnownChannels(rootDir = REPO_ROOT) {
  const known = [];
  // 1) trail/ting_export.json (subscribed/personal channels with child_count & update_time)
  try {
    const tp = path.join(rootDir, 'trail', 'ting_export.json');
    if (fs.existsSync(tp)) {
      const te = JSON.parse(fs.readFileSync(tp, 'utf8'));
      const unitA = (te && (te.a || (te.results && te.results.a))) || null;
      const subs = (unitA && Array.isArray(unitA.subscribes_flat)) ? unitA.subscribes_flat : [];
      for (const s of subs) {
        if (!s || !s.title) continue;
        known.push({
          uuid: String(s.uuid || ''),
          title: String(s.title),
          name: String(s.title),
          episode_count: typeof s.child_count === 'number' ? s.child_count : null,
          last_update: String(s.media_latest_time || s.update_time || ''),
          source: 'ting_export',
        });
      }
    }
  } catch (_) { /* optional */ }
  // 2) state/channel_accounts.json (fleet-managed channels — exclude test channels)
  try {
    const cp = path.join(rootDir, 'state', 'channel_accounts.json');
    if (fs.existsSync(cp)) {
      const ca = JSON.parse(fs.readFileSync(cp, 'utf8'));
      for (const [cid, info] of Object.entries((ca && ca.channels) || {})) {
        if (!info || (info.source || '').toLowerCase() === 'test') continue;
        if (!info.series && !['ob', 'tff', 'htf'].includes((info.source || '').toLowerCase())) continue;
        known.push({
          uuid: cid,
          title: String(info.series || info.name || ''),
          name: String(info.name || info.series || ''),
          episode_count: null,
          last_update: String(info.at || ''),
          source: 'fleet_managed',
          managed: true,
        });
      }
    }
  } catch (_) { /* optional */ }
  return known;
}

function loadManagedPitNames(pol = P, rootDir = null) {
  const seen = new Set();
  const names = [];
  const add = (v) => {
    const s = String(v || '').trim();
    const k = norm(s);
    if (s && k.length >= 4 && !seen.has(k)) {
      seen.add(k);
      names.push(s);
    }
  };
  for (const p of ((pol && pol.pipeline && pol.pipeline.pits) || [])) {
    if (!p) continue;
    add(p.search);
    add(p.prefix);
    add(p.family);
  }
  const owners = (pol && pol.podcast && pol.podcast.owners) || {};
  for (const showName of Object.keys(owners)) {
    if (!showName.startsWith('_')) add(showName);
  }
  const anchors = (pol && pol.allocation && pol.allocation.series_anchor) || {};
  for (const seriesName of Object.keys(anchors)) {
    if (!seriesName.startsWith('_')) add(seriesName);
  }
  if (rootDir) {
    for (const relDir of [['podcast'], ['state', 'ships']]) {
      const dir = path.join(rootDir, ...relDir);
      if (!fs.existsSync(dir)) continue;
      try {
        for (const fn of fs.readdirSync(dir)) {
          if (relDir[0] === 'podcast' && !fn.endsWith('_onboard.json')) continue;
          if (relDir[0] === 'state' && !fn.endsWith('.json')) continue;
          const sc = JSON.parse(fs.readFileSync(path.join(dir, fn), 'utf8'));
          if (sc && typeof sc === 'object') {
            add(sc.name);
            add(sc.short);
            add(sc.slug);
          }
        }
      } catch (_) { /* optional */ }
    }
  }
  return names;
}

function loadOwnedFleet(pol = P, rootDir = REPO_ROOT) {
  const names = loadManagedPitNames(pol, rootDir);
  const feedUrls = new Set();
  const ids = new Set();
  const addFeed = (u) => {
    const nf = DB.normalizeFeedUrl(u);
    if (nf) feedUrls.add(nf);
  };
  const addId = (v) => {
    const s = String(v || '').trim();
    if (/^\d+$/.test(s)) ids.add(s);
  };
  const addName = (v) => {
    const s = String(v || '').trim();
    if (s && norm(s).length >= 3 && !names.some((x) => norm(x) === norm(s))) names.push(s);
  };

  for (const p of ((pol && pol.pipeline && pol.pipeline.pits) || [])) {
    if (!p) continue;
    addFeed(p.rss || p.feed_url);
    addId(p.itunes_id);
  }
  if (rootDir) {
    for (const relDir of [['podcast'], ['state', 'ships']]) {
      const dir = path.join(rootDir, ...relDir);
      if (!fs.existsSync(dir)) continue;
      try {
        for (const fn of fs.readdirSync(dir)) {
          if (relDir[0] === 'podcast' && !fn.endsWith('_onboard.json')) continue;
          if (relDir[0] === 'state' && !fn.endsWith('.json')) continue;
          const sc = JSON.parse(fs.readFileSync(path.join(dir, fn), 'utf8'));
          if (sc && typeof sc === 'object') {
            addName(sc.name);
            addName(sc.short);
            addFeed(sc.rss || sc.feed_url);
            addId(sc.itunes_id);
          }
        }
      } catch (_) { /* optional */ }
    }
    try {
      const gsPath = path.join(rootDir, 'state', 'gate-state.json');
      if (fs.existsSync(gsPath)) {
        const gs = JSON.parse(fs.readFileSync(gsPath, 'utf8'));
        for (const ap of ((gs && gs.approvals) || [])) {
          if (!ap || ap.refunded) continue;
          addId(ap.itunes_id);
          addName(ap.name);
          addName(ap.slug);
          addFeed(ap.feed_url || ap.rss);
        }
      }
    } catch (_) { /* optional */ }
    try {
      const woPath = path.join(rootDir, 'state', 'pit-work-order.json');
      if (fs.existsSync(woPath)) {
        const wo = JSON.parse(fs.readFileSync(woPath, 'utf8'));
        if (wo && !wo.consumed) {
          addId(wo.itunes_id);
          addFeed(wo.feed_url || wo.rss);
          addName(wo.name);
          addName(wo.channel_name);
          addName(wo.short_name);
        }
      }
    } catch (_) { /* optional */ }
  }
  return { names, feedUrls: Array.from(feedUrls), ids: Array.from(ids) };
}

function isOwnedCandidate(cand, owned) {
  if (!cand || !owned) return false;
  const idSet = new Set((owned.ids || []).map(String));
  if (cand.itunes_id && idSet.has(String(cand.itunes_id))) return true;
  const rawFeed = typeof cand.feed_url === 'string' && cand.feed_url ? cand.feed_url : (typeof cand.rss === 'string' ? cand.rss : '');
  const nf = DB.normalizeFeedUrl(rawFeed);
  if (nf && (owned.feedUrls || []).includes(nf)) return true;
  const nm = String(cand.name || '').trim();
  if (nm && (owned.names || []).some((mn) => X.titleTokensMatch(nm, mn) || matchArchetypeTitle(mn, nm))) {
    return true;
  }
  return false;
}

async function main() {
  const lang = parseLangArg(process.argv.slice(2), process.env);
  const isEs = lang === 'es';
  const langPack = DB.loadLangPack(lang);
  const unitId = (langPack && langPack.unit) || (isEs ? 'b' : 'a');

  const user = (isEs && process.env.SVC_USER__FLEET6591) ? process.env.SVC_USER__FLEET6591 : (process.env.SVC_USER || '');
  const pass = (isEs && process.env.SVC_PASS__FLEET6591) ? process.env.SVC_PASS__FLEET6591 : (process.env.SVC_PASS || '');
  if (!user || !pass) { console.log('missing credentials'); process.exit(1); return; }
  const protectedIds = new Set(
    String(process.env.PROTECTED_CHANNEL_IDS || '')
      .split(/[\s,;]+/)
      .map((s) => s.trim().toLowerCase())
      .filter(Boolean)
  );

  const markets = (langPack && Array.isArray(langPack.markets) && langPack.markets.length)
    ? langPack.markets
    : (CUR.markets || D.markets || ['us', 'gb', 'au', 'ca']);
  const GENRE_IDS = (langPack && Array.isArray(langPack.perennial_chart_ids) && langPack.perennial_chart_ids.length)
    ? langPack.perennial_chart_ids
    : (D.perennial_chart_ids || DEFAULT_PERENNIAL_CHART_IDS);
  const genreBonus = (langPack && Array.isArray(langPack.genre_bonus) && langPack.genre_bonus.length)
    ? langPack.genre_bonus
    : GENRE_BONUS;
  const grayZones = (langPack && langPack.gray_zones) || (FUNNEL_V3 && FUNNEL_V3.gray_zones) || {};
  const tasteProfilePath = (langPack && langPack.taste_profile)
    ? path.join(REPO_ROOT, langPack.taste_profile)
    : TASTE_PROFILE_PATH;
  const candDbPath = (langPack && langPack.candidates_path)
    ? path.join(REPO_ROOT, langPack.candidates_path)
    : DB.dbPath(lang);
  const discoveryPrefix = (langPack && langPack.discovery_prefix) || (isEs ? 'discovery-es' : 'discovery');
  const defaultMarket = markets[0] || (isEs ? 'es' : 'us');
  const covCfg = CUR.eudic_coverage || {};
  const covThresholds = {
    minRatio: covCfg.min_ratio !== undefined ? Number(covCfg.min_ratio) : 0.70,
    staleDays: covCfg.stale_days !== undefined ? Number(covCfg.stale_days) : 60,
  };

  console.log(`[discover] lang=${lang} unit=${unitId} markets=${markets.join('/')} db=${path.relative(REPO_ROOT, candDbPath)}`);

  // 1. Collect market top charts + verified evergreen genre charts + capture ALL chart ranks
  const charts = [];
  for (const mk of markets) {
    charts.push([mk, 'top', `https://itunes.apple.com/${mk}/rss/toppodcasts/limit=${D.candidates || 40}/json`]);
    for (const gid of GENRE_IDS) {
      charts.push([mk, `g${gid}`, `https://itunes.apple.com/${mk}/rss/toppodcasts/genre=${gid}/limit=20/json`]);
    }
  }

  const cands = [];
  const rank = {};
  for (const [mk, chartKey, u] of charts) {
    try {
      const j = await fetchJSON(u);
      const items = (j && j.feed && j.feed.entry) || [];
      items.forEach((r, i) => {
        const name = r['im:name'] && r['im:name'].label;
        if (!name) return;
        const iid = (r.id && r.id.attributes && r.id.attributes['im:id']) || '';
        const genres = [(r.category && r.category.attributes && r.category.attributes.label) || '',
          (r['im:genre'] && r['im:genre'].label) || ''].filter(Boolean);
        if (iid) {
          rank[iid] = rank[iid] || {};
          const rkKey = chartKey === 'top' ? mk : `${mk}:${chartKey}`;
          if (!rank[iid][rkKey] || (i + 1) < rank[iid][rkKey]) {
            rank[iid][rkKey] = i + 1;
          }
        }
        cands.push({
          name,
          artist: (r['im:artist'] && r['im:artist'].label) || '',
          url: (r.id && r.id.label) || '',
          itunes_id: iid,
          genres,
          score: score({ genres }, i, Math.max(items.length, 20), genreBonus),
          market: mk,
          lang,
          seed_source: chartKey === 'top' ? `chart:${mk}` : `genre:${mk}:${chartKey}`,
        });
      });
    } catch (e) {
      console.log(`chart fetch err ${mk}/${chartKey}: ${String(e).slice(0, 80)}`);
    }
    await X.sleep(WAF);
  }

  // Merge off-chart search_hints seeds (language-isolated: state/search_hints_es.json for ES)
  const hintsFile = path.join(REPO_ROOT, 'state', isEs ? 'search_hints_es.json' : 'search_hints.json');
  const hintSeeds = loadSearchHints(hintsFile);
  if (hintSeeds.length) {
    console.log(`search_hints seeds loaded: ${hintSeeds.length}`);
    for (const hs of hintSeeds) {
      hs.lang = lang;
      if (isEs && hs.market === 'us') hs.market = defaultMarket;
    }
    cands.push(...hintSeeds);
  }

  // Track 3: Tag chart/hint matches against S-tier archetypes & sweep remaining off-chart S-tier archetypes
  const ownedFleet = isEs ? { names: [], feedUrls: [], ids: [] } : loadOwnedFleet(P, REPO_ROOT);
  const managedPitNames = ownedFleet.names;
  const allArchetypes = loadSTierArchetypeSeeds({ profilePath: tasteProfilePath, managedPitNames, existingNames: [] });
  for (const c of cands) {
    const matchedArch = allArchetypes.find((a) => matchArchetypeTitle(a.name, c.name));
    if (matchedArch) {
      c.s_tier_archetype = true;
      if (!c.s_tier_subcat) c.s_tier_subcat = matchedArch.subcat;
    }
  }
  const existingNames = cands.map((c) => c.name);
  const missingArchetypes = loadSTierArchetypeSeeds({ profilePath: tasteProfilePath, managedPitNames, existingNames });
  if (missingArchetypes.length) {
    const existingDb = DB.loadDB(candDbPath);
    const resolved = await resolveSTierArchetypeSeeds(missingArchetypes, {
      dbItems: (existingDb && existingDb.items) || {},
      maxApiCalls: 18,
      defaultMarket,
    });
    console.log(
      `s_tier_archetypes sweep: missing=${missingArchetypes.length} resolved=${resolved.seeds.length} ` +
      `cache_hits=${resolved.cacheHits} api_calls=${resolved.apiCalls}`
    );
    for (const sd of resolved.seeds) sd.lang = lang;
    cands.push(...resolved.seeds);
  }

  // Dedupe by itunes_id (or normalized title), keeping highest score and merging genres/tags
  const byKey = new Map();
  for (const c of cands) {
    const k = c.itunes_id ? `id:${c.itunes_id}` : `nm:${norm(c.name)}`;
    const prev = byKey.get(k);
    if (!prev) {
      byKey.set(k, Object.assign({}, c));
    } else {
      if (c.score > prev.score) prev.score = c.score;
      prev.genres = Array.from(new Set([...(prev.genres || []), ...(c.genres || [])]));
      if (!prev.feed_url && c.feed_url) prev.feed_url = c.feed_url;
      if (c.seed_source === 'search_hints') prev.seed_source = 'search_hints';
      else if (c.seed_source === 's_tier_archetype' && !prev.seed_source) prev.seed_source = 's_tier_archetype';
      if (c.s_tier_archetype) prev.s_tier_archetype = true;
      if (c.s_tier_subcat && !prev.s_tier_subcat) prev.s_tier_subcat = c.s_tier_subcat;
    }
  }
  const list = Array.from(byKey.values());
  // Prioritize S-tier archetypes & search_hints before overall score so detail probe quotas never starve them
  list.sort((a, b) => {
    const pa = (a.s_tier_archetype || a.seed_source === 'search_hints') ? 1 : 0;
    const pb = (b.s_tier_archetype || b.seed_source === 'search_hints') ? 1 : 0;
    if (pb !== pa) return pb - pa;
    return b.score - a.score;
  });
  console.log(`candidates (lang=${lang}, deduped across ${markets.join('/')} + ${GENRE_IDS.length} genre charts + hints + S-tier): ${list.length}`);

  // 2. Apple Lookup enrichment + RSS metrics (needed before Q3 coverage ratio calc)
  for (const c of list) {
    c.lang = lang;
    await enrich(c);
    if (c.feed_url) {
      try {
        const rm = await DB.rssMetrics(c.feed_url);
        if (rm) {
          c.rss = rm;
          if (rm.description) c.description = rm.description;
        }
      } catch (_) { /* isolated */ }
    }
    const rl = DB.evaluateHardRedlines(c, Date.now(), { lang, langPack, grayZones });
    c.hard_reject_reason = rl.reason;
    c.gray_zone = rl.gray_zone || '';
  }

  // 3. Session for signed catalog coverage probe (5-try exponential backoff)
  const localKnown = isEs ? [] : loadLocalKnownChannels();
  const s = await X.login(user, pass, unitId, 5);
  let shape = null;
  if (s) shape = await X.lockShape(s.u, s.cred);
  if (!shape) console.log('coverage probe unavailable this round (all marked unknown — gate blocked)');

  // 4. 4-state coverage probe per candidate (channel-group only, word-boundary token matching)
  const results = [];
  let detailCalls = 0;
  let priorityDetailCalls = 0;
  for (const c of list) {
    const feedMeta = {
      items: (c.rss && c.rss.items) || 0,
      track_count: c.track_count || 0,
      latest: (c.rss && c.rss.latest) || '',
      eps_week: (c.rss && c.rss.eps_week) || 0,
    };

    // Already managed by our own fleet (pits / cross-repo owners / sidecars / approvals / work order) -> mark complete/active immediately
    const isManaged = isOwnedCandidate(c, ownedFleet);
    let cov;
    if (isManaged) {
      c.status = 'active';
      cov = {
        status: 'complete',
        present: true,
        hits: 1,
        best_ratio: 1.0,
        best_ep_count: feedMeta.items || null,
        stale_days: 0,
        latest_update: new Date().toISOString().slice(0, 10),
        gap_summary: '艦隊既有維護節目（跳過）',
      };
    } else if (!shape) {
      cov = X.classifyCoverage(null, feedMeta, covThresholds);
    } else {
      try {
        const r = await X.hunt(s.u, s.cred, shape, c.name.slice(0, 40));
        if (r.code !== 200) {
          cov = X.classifyCoverage(null, feedMeta, covThresholds);
        } else {
          const remoteHits = (r.channels || [])
            .filter((ch) => !protectedIds.has(String((ch && (ch.uuid || ch.id)) || '').trim().toLowerCase()))
            .filter((ch) => X.titleTokensMatch(c.name, ch.title || ch.name));
          // Cross-check local ting_export subscriptions for richer episode counts if remote lacked count
          const localHits = localKnown.filter((ch) => !ch.managed && X.titleTokensMatch(c.name, ch.title || ch.name));
          const mergedMap = new Map();
          for (const ch of [...remoteHits, ...localHits]) {
            const key = ch.uuid || norm(ch.title);
            const ex = mergedMap.get(key);
            if (!ex) {
              mergedMap.set(key, Object.assign({}, ch));
            } else {
              if (ex.episode_count === null && ch.episode_count !== null) ex.episode_count = ch.episode_count;
              if (!ex.last_update && ch.last_update) ex.last_update = ch.last_update;
            }
          }
          const matched = Array.from(mergedMap.values());
          // Dedicated detail probe quota for S-tier archetypes & search_hints + general quota for top charts
          const isPrioritySeed = Boolean(c.s_tier_archetype || c.seed_source === 'search_hints' || c.seed_source === 's_tier_archetype');
          const allowDetail = !c.hard_reject_reason && matched.length > 0 && (
            isPrioritySeed ? (priorityDetailCalls < 25) : (detailCalls < 30)
          );
          if (allowDetail) {
            for (const m of matched.slice(0, 2)) {
              if (m.episode_count === null && m.uuid) {
                if (isPrioritySeed) priorityDetailCalls++;
                else detailCalls++;
                const det = await X.channelDetail(s.u, s.cred, shape, m.uuid);
                if (det) {
                  if (det.episode_count !== null) m.episode_count = det.episode_count;
                  if (det.last_update && !m.last_update) m.last_update = det.last_update;
                }
                await X.sleep(250);
              }
            }
          }
          cov = X.classifyCoverage(matched, feedMeta, covThresholds);
        }
      } catch (_) {
        cov = X.classifyCoverage(null, feedMeta, covThresholds);
      }
    }

    const row = Object.assign({}, c, {
      present: cov.present,
      hits: cov.hits,
      coverage_status: cov.status,
      best_ratio: cov.best_ratio,
      best_ep_count: cov.best_ep_count,
      stale_days: cov.stale_days,
      latest_update: cov.latest_update,
      gap_summary: cov.gap_summary,
    });
    results.push(row);
    console.log(`${c.score.toFixed(1)} ${c.name.slice(0, 34).padEnd(34)} cov=${cov.status.padEnd(19)} hits=${cov.hits}${c.hard_reject_reason ? ' REJ=' + c.hard_reject_reason.slice(0, 32) : ''}`);
    await X.sleep(WAF);
  }

  const actionable = results
    .filter((r) => !r.hard_reject_reason && (r.coverage_status === 'absent' || r.coverage_status === 'incomplete_or_stale'))
    .sort((a, b) => b.score - a.score);
  const feedCheckTargets = [];
  const fcSeen = new Set();
  for (const c of [...actionable.filter((x) => x.s_tier_archetype).slice(0, 8), ...actionable.slice(0, 8)]) {
    const fk = c.itunes_id || c.name;
    if (!fcSeen.has(fk)) {
      fcSeen.add(fk);
      feedCheckTargets.push(c);
    }
  }
  for (const c of feedCheckTargets) await feedCheck(c);

  // 5. Merge into state/candidates(_es).json (also sweeping untouched historical owned-fleet items)
  const week = DB.wk();
  try {
    const db = await DB.mergeDB(results, rank, week, {
      lang,
      langPack,
      dbPath: candDbPath,
      grayZones,
      ownedFleet,
      isOwnedFn: (key, item, fleet) => isOwnedCandidate(Object.assign({ itunes_id: key }, item), fleet),
    });
    console.log(`db merged (${path.basename(candDbPath)}): ${Object.keys(db.items).length} items`);
  } catch (e) {
    console.log('db merge error:', String(e).slice(0, 120));
  }

  // 6. Save weekly discovery snapshot
  const wk = isojwk(new Date());
  const dir = path.join(REPO_ROOT, 'state');
  fs.mkdirSync(dir, { recursive: true });
  const out = {
    week: wk,
    lang,
    pv: P.policy_version,
    markets,
    genre_ids: GENRE_IDS,
    at: new Date().toISOString(),
    summary: {
      total: results.length,
      absent: results.filter((r) => r.coverage_status === 'absent').length,
      incomplete_or_stale: results.filter((r) => r.coverage_status === 'incomplete_or_stale').length,
      complete: results.filter((r) => r.coverage_status === 'complete').length,
      unknown: results.filter((r) => r.coverage_status === 'unknown').length,
      hard_rejected: results.filter((r) => !!r.hard_reject_reason).length,
      gray_zones: results.filter((r) => !!r.gray_zone).length,
      s_tier_archetypes: results.filter((r) => !!r.s_tier_archetype).length,
      actionable: actionable.length,
    },
    candidates: results,
  };
  fs.writeFileSync(path.join(dir, `${discoveryPrefix}-${wk}.json`), JSON.stringify(out));
  const pruned = pruneOldDiscoverySnapshots(dir, 8, new Date(), discoveryPrefix);
  if (pruned.length) {
    console.log(`pruned ${pruned.length} discovery snapshot(s) >8w: ${pruned.join(', ')}`);
  }

  // 7. Notify (unless skipped by discover.yml so weekly_report.py can send the enriched notification with Pages link)
  if (process.env.DISCOVER_SKIP_NOTIFY !== '1') {
    const topStr = actionable.slice(0, 5)
      .map((r) => `${r.score.toFixed(0)} ${r.name.slice(0, 26)}[${r.coverage_status === 'absent' ? '空缺' : '殘缺'}]`);
    const link = process.env.NTFY_CLICK || '';
    const msg = (topStr.length
      ? `sweep ${wk} pv${P.policy_version}: ${actionable.length} 可選 (${out.summary.absent} 空缺 / ${out.summary.incomplete_or_stale} 殘缺) | top: ${topStr.join(' · ')}`
      : `sweep ${wk} pv${P.policy_version}: 本週無新增合格候選`) +
      (link ? `\n週報: ${link}` : '');
    console.log(msg);
    await X.notify(msg, link || '', `每週策展海選 ${wk}`);
  }
}

function isoWeekToUtcMs(year, week) {
  // ISO week 1 always contains Jan 4; compute Monday 00:00:00Z of (year, week)
  const jan4 = Date.UTC(year, 0, 4);
  const jan4Day = new Date(jan4).getUTCDay() || 7;
  const week1Mon = jan4 - (jan4Day - 1) * 86400000;
  return week1Mon + (week - 1) * 7 * 86400000;
}

function pruneOldDiscoverySnapshots(dir, keepWeeks = 8, nowDate = new Date(), prefix = 'discovery') {
  const removed = [];
  if (!dir || !fs.existsSync(dir)) return removed;
  const maxAgeMs = Math.max(1, Number(keepWeeks) || 8) * 7 * 86400000;
  const nowMs = nowDate instanceof Date ? nowDate.getTime() : Number(nowDate);
  const currentWk = isojwk(new Date(nowMs));
  const escPrefix = String(prefix || 'discovery').replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const snapRe = new RegExp(`^${escPrefix}-(\\d{4})-W(\\d{2})\\.json$`);
  let entries = [];
  try {
    entries = fs.readdirSync(dir);
  } catch (_) {
    return removed;
  }
  for (const fn of entries) {
    const m = snapRe.exec(fn);
    if (!m) continue;
    const wkTag = `${m[1]}-W${m[2]}`;
    if (wkTag === currentWk) continue;
    const snapMs = isoWeekToUtcMs(Number(m[1]), Number(m[2]));
    if (nowMs - snapMs > maxAgeMs) {
      try {
        fs.unlinkSync(path.join(dir, fn));
        removed.push(fn);
      } catch (_) {}
    }
  }
  return removed;
}

module.exports = {
  DEFAULT_PERENNIAL_CHART_IDS, isojwk, norm, score, parseLangArg,
  loadSearchHints, loadLocalKnownChannels, loadManagedPitNames, loadOwnedFleet, isOwnedCandidate,
  matchArchetypeTitle, loadSTierArchetypeSeeds, resolveSTierArchetypeSeeds,
  isoWeekToUtcMs, pruneOldDiscoverySnapshots,
};

if (require.main === module) {
  main().catch((e) => { console.log('fatal:', String(e).slice(0, 200)); process.exit(1); });
}
