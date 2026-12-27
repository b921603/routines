'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const X = require('../lib/eudic.cjs');
const DB = require('../lib/candidates.cjs');
const DISC = require('../jobs/discover.cjs');

test('Milestone 4 Unicode: Spanish accents preserved in title norm/matching & NFKD-folded in slugs', () => {
  assert.equal(DISC.norm('Español con Juan'), 'español con juan');
  assert.equal(DISC.norm('Nómadas: viajes y cultura'), 'nómadas viajes y cultura');
  assert.equal(DISC.norm('¡Qué pasa! Español'), 'qué pasa español');
  assert.equal(DISC.norm('Átomos y Bits'), 'átomos y bits');

  assert.equal(DB._normTitleBasic('Español Automático'), 'español automático');
  assert.equal(DB.slugFoldAscii('Español con Juan'), 'espanol_con_juan');
  assert.equal(DB.slugFoldAscii('Nómadas — RNE'), 'nomadas_rne');
  assert.equal(DB.slugFoldAscii('¡Qué pasa! Español'), 'que_pasa_espanol');
  assert.ok(!DB.slugFoldAscii('Español con Juan').includes('espa_ol'));

  assert.equal(X.titleTokensMatch('Español con Juan', '¡Español con Juan!'), true);
  assert.equal(X.titleTokensMatch('La Brújula de la Ciencia', 'Brújula de la Ciencia'), true);
  assert.equal(X.titleTokensMatch('Nómadas', 'Nómadas'), true);
  assert.equal(DISC.matchArchetypeTitle('Así como suena', 'Así como suena: crónicas'), true);
  assert.equal(DISC.parseLangArg(['--lang', 'es'], {}), 'es');
  assert.equal(DISC.parseLangArg([], {}), 'en');
});

test('Milestone 4 ES lang pack, redlines, DELE gray zone, and isolated dbPath', () => {
  const pack = DB.loadLangPack('es');
  assert.ok(pack && pack.lang === 'es');
  assert.deepEqual(pack.markets, ['es', 'mx', 'ar', 'co', 'cl']);
  assert.ok(DB.dbPath('es').endsWith(path.join('state', 'candidates_es.json')));
  assert.ok(DB.dbPath('en').endsWith(path.join('state', 'candidates.json')));

  // 1) English podcast rejected under ES language gate
  const enInEs = DB.evaluateHardRedlines({
    name: 'The Rest Is History',
    genre: 'History',
    rss: { items: 200, enclosures: 200, eps_week: 2, median_min: 50, language: 'en-US', latest: '2026-12-20' },
  }, Date.parse('2026-12-27T00:00:00Z'), { lang: 'es', langPack: pack });
  assert.equal(enInEs.rejected, true);
  assert.match(enInEs.reason, /non_spanish_language/);

  // 2) Spanish DELE / natural Spanish flow show passes via spanish_flow_exam gray zone
  const esFlow = DB.evaluateHardRedlines({
    name: 'Español con Juan',
    genre: 'Language Learning',
    description: 'Aprender español de forma natural para DELE B2/C1 con historias.',
    rss: { items: 300, enclosures: 300, eps_week: 1, median_min: 25, language: 'es-ES', latest: '2026-12-20' },
  }, Date.parse('2026-12-27T00:00:00Z'), { lang: 'es', langPack: pack });
  assert.equal(esFlow.rejected, false, `unexpected reject: ${esFlow.reason}`);
  assert.equal(esFlow.gray_zone, 'spanish_flow_exam');

  // 3) Spanish daily headline briefing rejected
  const esDaily = DB.evaluateHardRedlines({
    name: 'Un tema al día',
    genre: 'Daily News',
    rss: { items: 600, enclosures: 600, eps_week: 5, median_min: 18, language: 'es-ES', latest: '2026-12-26' },
  }, Date.parse('2026-12-27T00:00:00Z'), { lang: 'es', langPack: pack });
  assert.equal(esDaily.rejected, true);

  // 4) Spanish longform investigative (El hilo) allowed via longform_policy_investigative gray zone
  const esInv = DB.evaluateHardRedlines({
    name: 'El hilo',
    genre: 'News',
    description: 'Periodismo de investigación y crónica profunda sobre América Latina.',
    rss: { items: 240, enclosures: 240, eps_week: 1.0, median_min: 45, language: 'es', latest: '2026-12-18' },
  }, Date.parse('2026-12-27T00:00:00Z'), { lang: 'es', langPack: pack });
  assert.equal(esInv.rejected, false, `unexpected reject: ${esInv.reason}`);
  assert.equal(esInv.gray_zone, 'longform_policy_investigative');

  // 5) Spanish perennial & learning scores recognize Spanish keywords
  const pSc = DB.perenScore({
    name: 'La Brújula de la Ciencia',
    genre: 'Ciencia',
    description: 'Divulgación de física, cosmos, neurociencia e historia de la ciencia.',
    rss: { median_min: 50, sample_titles: ['El universo y el cerebro'] },
  }, { lang: 'es', langPack: pack });
  assert.ok(pSc >= 14, `expected high ES perenScore, got ${pSc}`);

  const lSc = DB.learnScore({
    name: 'Historia y Filosofía',
    genre: 'Historia',
    description: 'Análisis profundo de historia, filosofía y literatura.',
    rss: { sample_titles: ['Entrevista sobre arquitectura y ciencia'] },
  }, { lang: 'es', langPack: pack });
  assert.ok(lSc >= 14, `expected high ES learnScore, got ${lSc}`);
});
