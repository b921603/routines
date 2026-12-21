'use strict';
/* candidate database maintenance: v3 metrics + Q1 hard redlines + scoring + weekly merge.
 * db = state/candidates.json keyed by itunes_id; grows across sweeps. */
const fs = require('fs');
const path = require('path');
const { fetchText } = require('./http_fetch.cjs');

const MAJOR = ['iHeart', 'Wondery', 'Spotify Studios', 'The New York Times', 'NPR', 'BBC',
  'Global', 'Goalhanger', 'Dear Media', 'audiochuck', 'The Daily Wire', 'MeidasTouch',
  'Comedy Central', 'The Athletic', 'Barstool', 'WWE', 'Campside', 'Sony', 'Warner',
  'NBC', 'Fox', 'Vox', 'Crooked', 'Pushkin', 'TED'];

const LEARN_HI = ['interview', 'history', 'science', 'documentary', 'story', 'deep dive',
  'explained', 'analysis', 'economics', 'war', 'empire', 'ww2', 'philosophy',
  'culture', 'business', 'how ', 'why ', 'journalism', 'conversation', 'ideas',
  'longevity', 'nutrition', 'biochemistry', 'neuroscience', 'investing', 'strategy',
  'ielts', 'toefl', 'fluency', 'architecture', 'design', 'literature'];
const LEARN_LO = ['sh**', 'banter', 'gossip', 'react', 'meme'];

// Evergreen perennial signals (5-year listenability)
const PEREN_HI = ['consciousness', 'meaning', 'philosophy', 'mind', 'cosmos', 'universe',
  'brain', 'ancient', 'history of', 'human nature', 'wisdom', 'ethics', 'mortality',
  'death', 'love', 'memory', 'sleep', 'science of', 'why we', 'how to live',
  'mystery', 'truth', 'art of', 'soul', 'time', 'civilization', 'biography',
  'longevity', 'healthspan', 'preventive medicine', 'biochemistry', 'neuroscience',
  'metabolism', 'capital allocation', 'systems thinking', 'linguistics',
  'literature', 'architecture'];

// Word-boundary regexes (fixes dead string 'episode \\d+' and false kills on 'Pollan'/'mismatch')
const PEREN_LO_RE = [
  /\bthis week\b/i, /\belection\b/i, /\blatest\b/i, /\btoday\b/i,
  /\bbreaking\b/i, /\bepisode\s+\d+\b/i, /\bmatch\b/i, /\bseason\s+\d+\b/i,
  /\bupdate\b/i, /\breaction\b/i, /\brecap\b/i, /\bweekly news\b/i,
  /\bdaily brief\b/i, /\btrump\b/i, /\bballot\b/i, /\bpoll\b/i,
];

const ENTERTAINMENT_FICTION_GENRES = new Set([
  'true crime', 'fiction', 'comedy', 'comedy interviews', 'improv', 'stand-up',
  'kids & family', 'leisure', 'tv & film', 'sports', 'sport', 'football',
  'american football', 'rugby', 'soccer', 'cricket', 'basketball', 'baseball',
  'hockey', 'golf', 'tennis', 'boxing', 'wrestling', 'motorsport', 'fantasy sports',
  'sports news', 'entertainment news', 'after shows', 'drama',
  'science fiction', 'comedy fiction', 'stories for kids', 'parenting',
]);
const SUBSTANTIVE_GENRES = new Set([
  'science', 'history', 'philosophy', 'education', 'documentary', 'business',
  'technology', 'society & culture', 'religion & spirituality', 'arts',
  'social sciences', 'natural sciences', 'earth sciences', 'life sciences',
  'physics', 'astronomy', 'books', 'design', 'health & fitness', 'mental health',
  'medicine', 'nutrition', 'language learning', 'personal journals',
  'management', 'entrepreneurship', 'investing', 'careers', 'courses', 'self-improvement',
]);
const STRICT_ENTERTAINMENT_GENRES = new Set([
  'true crime', 'comedy', 'comedy interviews', 'improv', 'stand-up',
  'comedy fiction', 'kids & family', 'stories for kids', 'sports', 'sport',
  'football', 'american football', 'rugby', 'soccer', 'cricket', 'basketball',
  'baseball', 'hockey', 'golf', 'tennis', 'boxing', 'wrestling', 'motorsport',
  'fantasy sports', 'sports news', 'entertainment news',
]);
const NEWS_POLITICS_GENRES = new Set([
  'news', 'daily news', 'politics', 'news commentary', 'government', 'tech news',
  'business news', 'entertainment news', 'sports news',
]);
const LONGFORM_POLICY_GENRES = new Set([
  'news', 'politics', 'news commentary', 'government',
]);
const PAYWALL_TITLE_RE = /\b(preview|trailer|subscriber[\s-]*only|unlock|teaser|bonus preview|members[\s-]*only|early access)\b/i;
const NEWS_SIGNAL_RE = /\b(daily news|morning brief|news roundup|breaking|headlines|election|senate|congress|white house|parliament|trump|biden|gop|democrats)\b/i;
const DAILY_NEWS_TITLE_RE = /\b(daily news|daily brief|morning brief|the daily|up first|news now|5 things|headlines|rundown|newsnight|this morning|what'?s news|news roundup|bulwark daily)\b/i;
const PARTISAN_NOISE_RE = /\b(partisan|talk radio|call-?in|hot takes?|culture war|pundit|daily wire|meidas|fox news|ramsey show|ben shapiro|pod save)\b/i;
const ROTE_DRILL_RE = /(每日一句|每日早读|每日早讀|双语精读|雙語精讀|早读英语|早讀英語|每日外刊|双语早读|跟读打卡|跟讀打卡|\bword of the day\b|\bphrase of the day\b)/i;
const ENGLISH_FLOW_RE = /\b(thinking in english|ielts|toefl|fluency|natural english|spoken english|luke'?s english|all ears english|aussie english)\b/i;
const ENGLISH_TARGET_RE = /\b(english|esl|efl|ielts|toefl|pte)\b/i;
const NON_ENGLISH_COURSE_RE = /\b(?:learn(?:ing)?|speak(?:ing)?|coffee break|study(?:ing)?)\s+(?:french|italian|spanish|german|japanese|korean|chinese|mandarin|portuguese|russian|arabic|dutch|swedish|greek|polish|hindi|irish|welsh|gaelic)\b/i;
const AUDIO_DRAMA_RE = /\b(audio drama|radio drama|audio fiction|fictional podcast|scripted fiction|serialized fiction|voice cast|full cast drama|mystery dramas?|old time radio)\b/i;
const FICTION_READING_RE = /\b(unabridged|magic of fiction|short stor(?:y|ies)\s+(?:read|performed)|dramatized adaptation|narrated novel|audiobook)\b/i;
const LIT_ANALYSIS_RE = /\b(literature|literary criticism|literary analysis|close reading|classic books|book review|hardcore literature)\b/i;
const LIT_CRITICISM_RE = /\b(literary criticism|literary analysis|close reading|book review|hardcore literature|literary commentary|scholarly|academic analysis)\b/i;
const MUSICOLOGY_RE = /\b(musicology|music history|songwriting|switched on pop|music theory|classical music analysis|music commentary)\b/i;
const MYTH_HISTORY_RE = /\b(mythology|folklore|ancient myths?|greek myths?|norse myths?|nordic mythology)\b/i;

function decodeEntities(s) {
  return String(s || '')
    .replace(/<!\[CDATA\[([\s\S]*?)\]\]>/g, '$1')
    .replace(/&amp;/g, '&')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&#39;|&apos;/g, "'")
    .replace(/&#(\d+);/g, (_, n) => String.fromCharCode(Number(n)))
    .replace(/&#x([0-9a-f]+);/gi, (_, h) => String.fromCharCode(parseInt(h, 16)));
}

function stripTags(s) {
  let out = decodeEntities(s);
  out = out.replace(/<[^>]+>/g, ' ');
  out = decodeEntities(out);
  return out.replace(/\s+/g, ' ').trim();
}

function perenScore(c) {
  const g = String(c.genre || '').toLowerCase();
  const hiG = {
    'neuroscience': 12, 'medicine': 11, 'nutrition': 10, 'investing': 9,
    'language learning': 10, 'books': 10,
    'science': 13, 'philosophy': 13, 'history': 12, 'documentary': 12,
    'arts': 10, 'society': 9, 'culture': 9, 'education': 9, 'religion': 9,
    'psychology': 11, 'health': 7, 'business': 7, 'technology': 7, 'design': 8,
    'self': 7, 'fiction': 4, 'comedy': 3, 'news': 2, 'politics': 2, 'sports': 2,
    'crime': 3, 'music': 6, 'tv': 3, 'film': 4,
  };
  let base = 5;
  for (const k of Object.keys(hiG)) if (g.includes(k)) { base = hiG[k]; break; }
  // Upgrade broad parent genres (e.g. Health & Fitness / Business / Arts) when specific subgenres exist
  if (base >= 5 && Array.isArray(c.genres)) {
    const specificBoost = {
      'neuroscience': 12, 'medicine': 11, 'nutrition': 10, 'investing': 9,
      'philosophy': 13, 'history': 12, 'documentary': 12, 'science': 13,
      'language learning': 10, 'books': 10, 'design': 8,
    };
    for (const sgRaw of c.genres) {
      const sg = String(sgRaw || '').toLowerCase();
      for (const [k, sc] of Object.entries(specificBoost)) {
        if (sg.includes(k) && sc > base) base = sc;
      }
    }
  }
  const txt = (String(c.name || '') + ' ' + String(c.description || '') + ' ' +
    ((c.rss && c.rss.sample_titles) || []).join(' ')).toLowerCase();
  const hi = PEREN_HI.filter((k) => txt.includes(k)).length;
  const lo = PEREN_LO_RE.filter((re) => re.test(txt)).length;
  const med = (c.rss && c.rss.median_min) || 0;
  const longForm = med >= 45 ? 1 : 0;
  return Math.max(0, Math.min(15, base + hi - lo * 2 + longForm));
}

function get(url, timeout = 30000) {
  return fetchText(url, { timeout });
}

function pubClass(artist) {
  const a = String(artist || '');
  if (MAJOR.some((k) => a.toLowerCase().includes(k.toLowerCase()))) return 'major';
  if (/Network|Studios|Digital|Entertainment|Media Group|Media\b/i.test(a)) return 'mid';
  return 'independent';
}

function learnScore(c) {
  const allG = [String(c.genre || ''), ...(Array.isArray(c.genres) ? c.genres : [])].join(' ').toLowerCase();
  const hiG = ['education', 'science', 'history', 'business', 'technology', 'documentary',
    'society', 'culture', 'philosophy', 'arts', 'medicine', 'nutrition', 'investing',
    'design', 'books', 'language learning'].some((k) => allG.includes(k));
  const titles = (((c.rss && c.rss.sample_titles) || []).join(' ') + ' ' + String(c.description || '')).toLowerCase();
  const hiT = LEARN_HI.filter((k) => titles.includes(k)).length;
  const loT = LEARN_LO.filter((k) => titles.includes(k)).length;
  const name = String(c.name || '').toLowerCase();
  let base = hiG ? 9 : 5;
  if (['history', 'war', 'empire', 'business', 'science', 'philosophy', 'ideas', 'econom',
    'longevity', 'neuroscience', 'investing', 'literature', 'architecture', 'ielts', 'english']
    .some((k) => name.includes(k))) base += 3;
  return Math.max(0, Math.min(15, base + hiT - loT * 2));
}

function estimateBackfillDays(rss) {
  if (!rss || !rss.items) return null;
  const med = Number(rss.median_min || 40);
  const avgSegs = Math.max(1, Math.ceil(med / 58));
  return Math.max(0.1, Math.round(((rss.items * avgSegs) / 600) * 10) / 10);
}

function parseRssXml(txt) {
  if (!txt || typeof txt !== 'string') return null;
  const head = txt.split(/<item\b/i)[0] || '';

  // Channel-level description (prefer richer text between <itunes:summary> and <description>)
  const sumMatch = head.match(/<itunes:summary[^>]*>([\s\S]*?)<\/itunes:summary>/i);
  const descMatch = head.match(/<description[^>]*>([\s\S]*?)<\/description>/i);
  const sumText = sumMatch ? stripTags(sumMatch[1]) : '';
  const descText = descMatch ? stripTags(descMatch[1]) : '';
  const description = (descText.length >= sumText.length ? descText : sumText).slice(0, 1200);

  const langMatch = head.match(/<language[^>]*>([^<]+)<\/language>/i);
  const typeMatch = head.match(/<itunes:type[^>]*>([^<]+)<\/itunes:type>/i);

  const itemBlocks = txt.match(/<item\b[^>]*>[\s\S]*?<\/item>/gi) || [];
  const dates = [];
  const durs = [];
  const sampleTitles = [];
  let enclosures = 0;
  let previewHits = 0;

  for (let idx = 0; idx < itemBlocks.length; idx++) {
    const blk = itemBlocks[idx];
    if (/<enclosure\b[^>]*\burl\s*=/i.test(blk)) enclosures++;

    if (idx < 60 || idx >= itemBlocks.length - 5) {
      const dm = blk.match(/<pubDate[^>]*>([^<]+)<\/pubDate>/i);
      if (dm) {
        const t = Date.parse(dm[1].trim());
        if (!Number.isNaN(t)) dates.push(t);
      }
    }

    if (durs.length < 200) {
      const rm = blk.match(/<itunes:duration[^>]*>([^<]+)<\/itunes:duration>/i);
      if (rm) {
        const raw = rm[1].trim();
        const p = raw.split(':').map(Number);
        if (p.length && p.every((x) => !Number.isNaN(x) && x >= 0)) {
          const secs = p.length === 3 ? p[0] * 3600 + p[1] * 60 + p[2]
            : p.length === 2 ? p[0] * 60 + p[1]
            : p[0];
          if (secs > 0) durs.push(secs);
        }
      }
    }

    if (sampleTitles.length < 12) {
      const tm = blk.match(/<title[^>]*>([\s\S]*?)<\/title>/i);
      if (tm) {
        const cleanTitle = stripTags(tm[1]).slice(0, 110);
        if (cleanTitle) {
          sampleTitles.push(cleanTitle);
          if (PAYWALL_TITLE_RE.test(cleanTitle)) previewHits++;
        }
      }
    }
  }

  durs.sort((a, b) => a - b);
  const recentDates = dates.slice(0, 60);
  const spanWeeks = recentDates.length >= 2
    ? Math.max((Math.max(...recentDates) - Math.min(...recentDates)) / 604800e3, 1)
    : 1;
  const epsWeek = recentDates.length >= 5
    ? Math.round(((recentDates.length - 1) / spanWeeks) * 10) / 10
    : (recentDates.length >= 2 ? Math.round(((recentDates.length - 1) / spanWeeks) * 10) / 10 : 0);
  const medSec = durs.length ? durs[Math.floor(durs.length / 2)] : 0;
  const medianMin = Math.round((medSec / 60) * 10) / 10;
  const previewRatio = sampleTitles.length ? Math.round((previewHits / sampleTitles.length) * 100) / 100 : 0;

  const out = {
    items: itemBlocks.length,
    enclosures,
    eps_week: epsWeek,
    median_min: medianMin,
    latest: dates.length ? new Date(Math.max(...dates)).toISOString().slice(0, 10) : '',
    oldest: dates.length ? new Date(Math.min(...dates)).toISOString().slice(0, 10) : '',
    language: langMatch ? langMatch[1].trim() : '',
    itunes_type: typeMatch ? typeMatch[1].trim().toLowerCase() : '',
    transcript_tag: /<podcast:transcript\b/i.test(txt),
    sample_titles: sampleTitles.slice(0, 8),
    preview_ratio: previewRatio,
    description,
  };
  out.est_backfill_days = estimateBackfillDays(out);
  return out;
}

async function rssMetrics(feedUrl) {
  if (!feedUrl) return null;
  const txt = await get(String(feedUrl));
  if (!txt) return null;
  return parseRssXml(txt);
}

// Q1 Four Hard Redlines + Q2 English Gate + Q3 Three Gray-Zone Allowances
function evaluateHardRedlines(c, nowMs = Date.now(), opts = {}) {
  const flags = [];
  const grayZones = [];
  const rss = c.rss || {};
  const primaryGenre = String(c.genre || '').trim().toLowerCase();
  const allGenres = Array.from(new Set([
    primaryGenre,
    ...((Array.isArray(c.genres) ? c.genres : []).map((g) => String(g || '').trim().toLowerCase())),
  ].filter(Boolean)));
  const hasSubstantive = allGenres.some((g) => SUBSTANTIVE_GENRES.has(g));

  const gzCfg = (opts && opts.grayZones) || {};
  const lpCfg = gzCfg.allow_longform_policy_investigative !== undefined
    ? gzCfg.allow_longform_policy_investigative
    : { max_eps_week: 2.5, min_median_min: 40 };
  const allowEnglishFlow = gzCfg.allow_english_flow_exam !== false;
  const allowHumanities = gzCfg.allow_nonfiction_humanities_analysis !== false;

  const epsWeek = Number(rss.eps_week || 0);
  const med = Number(rss.median_min || 0);
  const nameDescBlob = `${c.name || ''} ${c.description || ''} ${rss.description || ''}`;

  // Language gate (Q2: English-first)
  const lang = String(rss.language || '').trim().toLowerCase();
  if (lang && !/^en(?:[-_]|$)/.test(lang)) {
    flags.push(`non_english_language:${lang}`);
  }

  // Rote bilingual / daily sentence drill hard redline (1-3 / 1-4 C-tier)
  const isRoteDrill = ROTE_DRILL_RE.test(nameDescBlob);
  if (isRoteDrill) {
    flags.push('rote_bilingual_drill');
  }

  // Non-English language-learning courses (e.g. Coffee Break French/Italian taught in English)
  const isNonEnglishCourse = allGenres.includes('language learning') &&
    NON_ENGLISH_COURSE_RE.test(nameDescBlob) &&
    !ENGLISH_FLOW_RE.test(nameDescBlob);
  if (isNonEnglishCourse) {
    flags.push('non_english_language_course');
  }

  // Q3 Gray Zone #2: 1-1/1-2 English flow & high-level exam speaking (non-rote, >=15m)
  // Check primaryGenre for strict entertainment so substantive Language Learning shows with secondary Comedy (e.g. Luke's English) still qualify.
  const isStrictBannedPrimary = STRICT_ENTERTAINMENT_GENRES.has(primaryGenre) ||
    (!primaryGenre && allGenres.some((g) => STRICT_ENTERTAINMENT_GENRES.has(g)));
  const isEnglishFlow = allowEnglishFlow &&
    !isRoteDrill &&
    !isNonEnglishCourse &&
    !isStrictBannedPrimary &&
    !(med > 0 && med < 15) &&
    (ENGLISH_FLOW_RE.test(nameDescBlob) ||
      (allGenres.includes('language learning') && ENGLISH_TARGET_RE.test(nameDescBlob)));
  if (isEnglishFlow) {
    grayZones.push('english_flow_exam');
  }

  // Q3 Gray Zone #3: 6-4/8-5/9-4 Nonfiction humanities analysis (literature, musicology, scholarly mythology)
  const hasFictionTag = allGenres.includes('fiction');
  const isScriptedAudioDrama = AUDIO_DRAMA_RE.test(nameDescBlob) ||
    ['drama', 'science fiction', 'comedy fiction'].includes(primaryGenre) ||
    (!hasSubstantive && (allGenres.includes('drama') || allGenres.includes('science fiction') || allGenres.includes('comedy fiction')));
  const isFictionReading = hasFictionTag && FICTION_READING_RE.test(nameDescBlob);
  const isMythAnalysis = MYTH_HISTORY_RE.test(nameDescBlob) &&
    (!hasFictionTag ||
      /\b(history|ancient|analysis|scholar|academic|explained|folklore|mythology)\b/i.test(nameDescBlob));
  const humanitiesPrimaryScope = ['books', 'music', 'music history', 'music commentary', 'performing arts', 'fiction', 'leisure', 'arts'].includes(primaryGenre);
  const humanitiesSecondaryScope = !['history', 'science', 'fashion & beauty', 'health & fitness', 'mental health', 'fitness'].includes(primaryGenre) &&
    allGenres.some((g) => ['books', 'music', 'music history', 'music commentary', 'performing arts'].includes(g));
  const titleHumanitiesHit = LIT_CRITICISM_RE.test(String(c.name || '')) ||
    MUSICOLOGY_RE.test(String(c.name || '')) ||
    MYTH_HISTORY_RE.test(String(c.name || ''));
  const hasLitSignal = hasFictionTag ? LIT_CRITICISM_RE.test(nameDescBlob) : LIT_ANALYSIS_RE.test(nameDescBlob);
  const isHumanitiesAnalysis = allowHumanities &&
    !isScriptedAudioDrama &&
    !isFictionReading &&
    !isStrictBannedPrimary &&
    (humanitiesPrimaryScope || humanitiesSecondaryScope || titleHumanitiesHit) &&
    (hasLitSignal ||
      MUSICOLOGY_RE.test(nameDescBlob) ||
      allGenres.includes('music history') ||
      allGenres.includes('music commentary') ||
      isMythAnalysis);
  if (isHumanitiesAnalysis) {
    grayZones.push('nonfiction_humanities_analysis');
  }

  // Redline 1: Pure Entertainment / Fiction / True Crime / Comedy / Sports / Kids / Scripted Audio Drama
  const isPureEntertainment = isStrictBannedPrimary ||
    (allGenres.some((g) => ENTERTAINMENT_FICTION_GENRES.has(g)) && !hasSubstantive);
  if (isScriptedAudioDrama && !isHumanitiesAnalysis) {
    flags.push('entertainment_or_fiction:audio_drama');
  } else if (isPureEntertainment && !isHumanitiesAnalysis && !isEnglishFlow) {
    flags.push(`entertainment_or_fiction:${primaryGenre || allGenres.join(',')}`);
  }

  // Redline 2: Ephemeral Politics / Daily News (+ Q3 Gray Zone #1 longform low-cadence allowance)
  const isNewsGenre = NEWS_POLITICS_GENRES.has(primaryGenre) ||
    (allGenres.some((g) => NEWS_POLITICS_GENRES.has(g)) && !hasSubstantive);
  const titleBlob = `${c.name || ''} ${(rss.sample_titles || []).join(' ')}`;
  const isDailyNewsCadence = epsWeek >= 4.5 && NEWS_SIGNAL_RE.test(titleBlob);
  if (isNewsGenre || isDailyNewsCadence) {
    const maxEpsWeek = (lpCfg && typeof lpCfg === 'object' && lpCfg.max_eps_week !== undefined)
      ? Number(lpCfg.max_eps_week) : 2.5;
    const minMedMin = (lpCfg && typeof lpCfg === 'object' && lpCfg.min_median_min !== undefined)
      ? Number(lpCfg.min_median_min) : 40;
    const isDailyExplicit = primaryGenre === 'daily news' ||
      allGenres.includes('daily news') ||
      DAILY_NEWS_TITLE_RE.test(String(c.name || '')) ||
      isDailyNewsCadence;
    const isPartisanNoise = PARTISAN_NOISE_RE.test(nameDescBlob);
    const inLongformPolicyScope = LONGFORM_POLICY_GENRES.has(primaryGenre) ||
      allGenres.some((g) => LONGFORM_POLICY_GENRES.has(g));
    const passesLongformPolicy = Boolean(lpCfg) &&
      !isStrictBannedPrimary &&
      inLongformPolicyScope &&
      !isDailyExplicit &&
      !isPartisanNoise &&
      epsWeek > 0 && epsWeek <= maxEpsWeek &&
      med >= minMedMin;
    if (passesLongformPolicy) {
      grayZones.push('longform_policy_investigative');
    } else {
      flags.push(isNewsGenre ? `news_or_politics:${primaryGenre || allGenres.join(',')}` : 'daily_news_cadence');
    }
  }

  // Redline 3: Paywall / Truncated RSS
  const items = Number(rss.items || 0);
  const trackCount = Number(c.track_count || 0);
  let startedRecently = false;
  if (rss.oldest) {
    const oms = Date.parse(rss.oldest);
    if (!Number.isNaN(oms) && (nowMs - oms) < 180 * 86400e3) startedRecently = true;
  }
  if (trackCount >= 50 && items > 0 && (items / trackCount) < 0.60 && !startedRecently) {
    flags.push(`truncated_rss:${items}/${trackCount}`);
  }
  if (items > 0 && Number(rss.enclosures || 0) / items < 0.70) {
    flags.push(`low_enclosure_rate:${rss.enclosures || 0}/${items}`);
  }
  if (Number(rss.preview_ratio || 0) >= 0.35) {
    flags.push(`paywall_previews:${Math.round(rss.preview_ratio * 100)}%`);
  }

  // Redline 4: Too short (< 15 min median) or abandoned (> 365 days unless completed classic series)
  if (med > 0 && med < 15) {
    flags.push(`too_short:${med}min`);
  }
  if (rss.latest) {
    const lms = Date.parse(rss.latest);
    if (!Number.isNaN(lms)) {
      const staleDays = Math.floor((nowMs - lms) / 86400e3);
      if (staleDays > 365) {
        const descBlob = `${c.description || ''} ${rss.description || ''}`;
        const peren = perenScore(c);
        const completedClassic = (
          rss.itunes_type === 'serial' ||
          (items >= 6 && items <= 40 && /\b(limited series|mini-?series|complete series|completed|all \d+ episodes)\b/i.test(descBlob))
        ) && peren >= 11;
        if (!completedClassic) {
          flags.push(`abandoned_show:${staleDays}d`);
        }
      }
    }
  }

  return {
    rejected: flags.length > 0,
    reason: flags.join('; '),
    flags,
    gray_zone: flags.length === 0 ? (grayZones[0] || '') : '',
    gray_zones: flags.length === 0 ? grayZones : [],
  };
}

function scoreV2(c, rank) {
  const r = c.rss || {};
  const rk = (rank && rank[c.itunes_id]) || c.chart_rank || {};
  const rankVals = Object.values(rk).map(Number).filter((v) => Number.isFinite(v) && v > 0);
  const best = rankVals.length ? Math.min(...rankVals) : 41;
  const heat = Math.round((20 - (Math.min(best, 41) - 1) * 17 / 39) * 10) / 10;
  const ew = r.eps_week || 0;
  let stale = false;
  if (r.latest) stale = (Date.now() - new Date(r.latest + 'T00:00:00Z').getTime()) > 60 * 864e5;
  const cadence = stale ? 0 : (ew >= 4 ? 12 : ew >= 2 ? 12 : ew >= 1 ? 11 : ew >= 0.5 ? 8 : ew > 0 ? 5 : 2);
  const n = r.items || 0;
  const depth = n >= 500 ? 10 : n >= 200 ? 8 : n >= 100 ? 6 : n >= 30 ? 4 : n > 0 ? 2 : 0;
  const med = r.median_min || 0;
  // Q2 preference: deep long interviews (40-90 min) and quality 15-40 min narratives
  const fit = (med >= 35 && med <= 85) ? 15
    : (med >= 15 && med < 35) ? 13
    : (med > 85 && med <= 120) ? 11
    : (med > 120) ? 8
    : (med > 0 && med < 15) ? 3 : 4;
  const learning = learnScore(c);
  const perennial = perenScore(c);
  const encRate = n ? (r.enclosures || 0) / n : 0;
  const transfer = (r.transcript_tag ? 6 : 0) + (n && encRate > 0.9 ? 4 : n && encRate > 0.5 ? 2 : 0);
  const pc = pubClass(c.artist);
  // Q5: open-RSS majors are allowed; keep publisher_class informational with moderate weighting
  const legal = pc === 'independent' ? 10 : pc === 'mid' ? 8 : 6;
  const rt = c.rating;
  const audience = rt >= 4.5 ? 5 : rt >= 4.3 ? 4 : rt >= 4.0 ? 3 : rt >= 3.5 ? 2 : rt > 0 ? 1 : 2.5;
  const total = Math.round((heat + cadence + depth + fit + learning + perennial + transfer + legal + audience) * 10) / 10;
  return { total, heat, cadence, depth, fit, learning, perennial, transfer, legal, audience, pub_class: pc, chart_rank: rk };
}

async function webRating(viewUrl) {
  const x = await get(viewUrl || '');
  if (!x) return {};
  const m = x.match(/"ratingValue"\s*:\s*([0-9.]+)/);
  const mc = x.match(/"ratingCount"\s*:\s*"?(\d+)"?/);
  if (m && mc) return { rating: parseFloat(m[1]), rating_count: parseInt(mc[1], 10) };
  return {};
}

const dbPath = () => path.join(__dirname, '..', 'state', 'candidates.json');

function normalizeFeedUrl(raw) {
  if (typeof raw !== 'string') return '';
  const s = raw.trim();
  if (!s) return '';
  try {
    const u = new URL(s);
    let host = (u.hostname || '').toLowerCase();
    if (host.startsWith('www.')) host = host.slice(4);
    const p = (u.pathname || '').replace(/\/+$/, '');
    const kept = [];
    for (const [k, v] of u.searchParams.entries()) {
      const kl = k.toLowerCase();
      if (/^(?:utm_|ref$|source$|fbclid$|gclid$)/.test(kl)) continue;
      kept.push([kl, v]);
    }
    kept.sort((a, b) => a[0].localeCompare(b[0]) || a[1].localeCompare(b[1]));
    const qs = kept.length ? '?' + kept.map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`).join('&') : '';
    if (host) return `${host}${p}${qs}`;
  } catch (_) { /* fallback below */ }
  return s.replace(/^https?:\/\/(?:www\.)?/i, '').replace(/\/+$/, '').toLowerCase();
}

function _normTitleBasic(s) {
  return String(s || '').toLowerCase().replace(/[^a-z0-9\u4e00-\u9fff]+/g, ' ').trim();
}

function _isOwnedFallback(key, item, ownedFleet) {
  if (!ownedFleet || typeof ownedFleet !== 'object') return false;
  const ids = new Set((ownedFleet.ids || []).map(String));
  if (key && ids.has(String(key))) return true;
  const feeds = new Set((ownedFleet.feedUrls || []).map(normalizeFeedUrl).filter(Boolean));
  const rawFeed = item && (typeof item.feed_url === 'string' && item.feed_url ? item.feed_url : (typeof item.rss === 'string' ? item.rss : ''));
  const nf = normalizeFeedUrl(rawFeed);
  if (nf && feeds.has(nf)) return true;
  const nm = _normTitleBasic(item && item.name);
  if (nm && (ownedFleet.names || []).some((n) => _normTitleBasic(n) === nm)) return true;
  return false;
}

function loadDB(customPath = null) {
  try { return JSON.parse(fs.readFileSync(customPath || dbPath(), 'utf8')); }
  catch (_) { return { version: 2, updated: '', score_schema: 'v3', items: {} }; }
}

function saveDB(db, customPath = null) {
  const target = customPath || dbPath();
  db.updated = new Date().toISOString();
  fs.mkdirSync(path.dirname(target), { recursive: true });
  fs.writeFileSync(target, JSON.stringify(db));
}

function wk() {
  const d = new Date();
  const dt = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()));
  const day = dt.getUTCDay() || 7;
  dt.setUTCDate(dt.getUTCDate() + 4 - day);
  const start = new Date(Date.UTC(dt.getUTCFullYear(), 0, 1));
  return `${dt.getUTCFullYear()}-W${String(Math.ceil((((dt - start) / 864e5 + 1) / 7))).padStart(2, '0')}`;
}

async function mergeDB(results, rank, week, opts = {}) {
  const targetPath = opts.dbPath || null;
  const ownedFleet = opts.ownedFleet || null;
  const isOwnedFn = typeof opts.isOwnedFn === 'function' ? opts.isOwnedFn : _isOwnedFallback;
  const db = loadDB(targetPath);
  db.version = 2;
  db.score_schema = 'v3';
  let merged = 0, skipped = 0;
  const touchedKeys = new Set();
  for (const c of results) {
    try {
      const key = c.itunes_id || 'name:' + c.name;
      touchedKeys.add(String(key));
      const ex = db.items[key];
      const r = c.rss || await rssMetrics(c.feed_url);
      if (r && r.items > 0) {
        c.rss = r;
      } else if (ex && ex.rss && ex.rss.items > 0) {
        // Never overwrite valid existing RSS data on transient fetch failure
        c.rss = ex.rss;
      }
      if (!c.description) {
        c.description = (c.rss && c.rss.description) || (ex && ex.description) || '';
      }
      if (c.rating === undefined && c.view_url) {
        const wr = await webRating(c.view_url);
        Object.assign(c, wr);
      }
      c.score_v2 = scoreV2(c, rank);
      const redline = evaluateHardRedlines(c, Date.now(), opts);
      c.hard_reject_reason = redline.reason;
      c.gray_zone = redline.gray_zone || '';
      c.est_backfill_days = (c.rss && c.rss.est_backfill_days !== undefined)
        ? c.rss.est_backfill_days
        : estimateBackfillDays(c.rss);

      const isOwned = Boolean(
        c.status === 'active'
        || c.gap_summary === '艦隊既有維護節目（跳過）'
        || (ownedFleet && isOwnedFn(String(key), c, ownedFleet))
      );
      const covEntry = isOwned
        ? {
            present: true,
            hits: 1,
            status: 'complete',
            best_ratio: 1,
            best_ep_count: (c.rss && c.rss.items) || c.track_count || null,
            stale_days: 0,
            latest_update: new Date().toISOString().slice(0, 10),
            gap_summary: '艦隊既有維護節目（跳過）',
          }
        : {
            present: c.present !== undefined ? c.present : null,
            hits: c.hits || 0,
            status: c.coverage_status || (c.present === false ? 'absent' : (c.present === true ? 'complete' : 'unknown')),
            best_ratio: c.best_ratio !== undefined ? c.best_ratio : null,
            best_ep_count: c.best_ep_count !== undefined ? c.best_ep_count : null,
            stale_days: c.stale_days !== undefined ? c.stale_days : null,
            latest_update: c.latest_update || '',
            gap_summary: c.gap_summary || '',
          };

      if (ex) {
        ex.chart_rank = { ...(ex.chart_rank || {}), ...(c.score_v2.chart_rank || {}) };
        ex.coverage = ex.coverage || {};
        ex.coverage[week] = covEntry;
        ex.coverage_status = covEntry.status;
        if (isOwned && (ex.status || 'candidate') === 'candidate') ex.status = 'active';
        if (c.rss && c.rss.items > 0) ex.rss = c.rss;
        if (c.description) ex.description = c.description;
        if (c.rating !== undefined) ex.rating = c.rating;
        if (c.rating_count !== undefined) ex.rating_count = c.rating_count;
        if (c.track_count) ex.track_count = c.track_count;
        ex.score = { v1: c.score, v2: c.score_v2 };
        ex.publisher_class = c.score_v2.pub_class;
        ex.last_seen = week;
        if (c.feed_url) ex.feed_url = c.feed_url;
        if (c.view_url) ex.view_url = c.view_url;
        if (c.genre) ex.genre = c.genre;
        if (Array.isArray(c.genres) && c.genres.length) ex.genres = c.genres;
        ex.hard_reject_reason = c.hard_reject_reason || '';
        ex.gray_zone = c.gray_zone || '';
        ex.est_backfill_days = c.est_backfill_days;
        if (c.seed_source) ex.seed_source = c.seed_source;
        if (c.s_tier_archetype) ex.s_tier_archetype = true;
        if (c.s_tier_subcat) ex.s_tier_subcat = c.s_tier_subcat;
      } else {
        db.items[key] = {
          name: c.name,
          artist: c.artist,
          genre: c.genre,
          genres: c.genres || (c.genre ? [c.genre] : []),
          description: c.description || '',
          feed_url: c.feed_url,
          view_url: c.view_url,
          markets: Object.keys(c.score_v2.chart_rank || {}),
          chart_rank: c.score_v2.chart_rank || {},
          track_count: c.track_count,
          rss: c.rss,
          rating: c.rating,
          rating_count: c.rating_count,
          coverage: { [week]: covEntry },
          coverage_status: covEntry.status,
          publisher_class: c.score_v2.pub_class,
          score: { v1: c.score, v2: c.score_v2 },
          hard_reject_reason: c.hard_reject_reason || '',
          gray_zone: c.gray_zone || '',
          est_backfill_days: c.est_backfill_days,
          seed_source: c.seed_source || 'charts',
          s_tier_archetype: Boolean(c.s_tier_archetype),
          s_tier_subcat: c.s_tier_subcat || '',
          status: isOwned ? 'active' : 'candidate',
          first_seen: week,
          last_seen: week,
          notes: '',
        };
      }
      merged++;
    } catch (_) {
      skipped++;
    }
  }
  // Re-evaluate untouched historical DB items under current redline/gray-zone rules & sweep owned-fleet items
  const nowMs = Date.now();
  const todayStr = new Date(nowMs).toISOString().slice(0, 10);
  let reeval = 0;
  let ownedSwept = 0;
  for (const [key, item] of Object.entries(db.items || {})) {
    if (touchedKeys.has(String(key)) || !item || typeof item !== 'object') continue;
    try {
      const rl = evaluateHardRedlines(item, nowMs, opts);
      item.hard_reject_reason = rl.reason || '';
      item.gray_zone = rl.gray_zone || '';
      if (ownedFleet && isOwnedFn(String(key), item, ownedFleet)) {
        if ((item.status || 'candidate') === 'candidate') item.status = 'active';
        item.coverage = item.coverage || {};
        item.coverage[week] = {
          present: true,
          hits: 1,
          status: 'complete',
          best_ratio: 1,
          best_ep_count: (item.rss && item.rss.items) || item.track_count || null,
          stale_days: 0,
          latest_update: todayStr,
          gap_summary: '艦隊既有維護節目（跳過）',
        };
        item.coverage_status = 'complete';
        ownedSwept++;
      }
      reeval++;
    } catch (_) { /* isolated */ }
  }
  saveDB(db, targetPath);
  console.log(`db merge: ${merged} merged, ${skipped} skipped, ${reeval} historical re-evaluated, ${ownedSwept} owned swept (per-candidate isolation)`);
  return db;
}

module.exports = {
  scoreV2, perenScore, learnScore, rssMetrics, parseRssXml, evaluateHardRedlines,
  estimateBackfillDays, webRating, pubClass, normalizeFeedUrl, loadDB, saveDB, mergeDB, wk,
};
