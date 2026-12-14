'use strict';
/* routines — daily marks (ubuntu-latest runner; dynamic runtime via lib/setup-runtime.cjs).
 * retries until the day is done, then later sweeps exit quietly. */
const fs = require('fs');
const path = require('path');
const X = require('../lib/eudic.cjs');

const P = X.readPolicies();
const ROUNDS = Number(process.env.HKG_ROUNDS || P.pacing.rounds || 4);
const PAUSE = Number(process.env.HKG_PAUSE || P.pacing.round_pause_s || 90);
const UNIT_RETRIES = Number(process.env.HKG_UNIT_RETRIES || P.pacing.unit_retry || 3);

function todayKey(nowMs = Date.now()) {
  // Eudic server rolls over at 03:00 TPE (19:00 UTC)
  return X.logicalDay(nowMs);
}
function statePath() { return path.join(__dirname, '..', 'logs', 'state.json'); }
function readState() {
  try { return JSON.parse(fs.readFileSync(statePath(), 'utf8')); } catch (_) { return {}; }
}
function writeState(st) {
  try {
    fs.mkdirSync(path.dirname(statePath()), { recursive: true });
    fs.writeFileSync(statePath(), JSON.stringify(st));
  } catch (_) { /* silent */ }
}

async function probeUnitChecked(u, cred, shape, day, portal = X.E.portal) {
  const probe = X.E.visit + '?' + X.E.kZone + '=' + X.E.zone;
  const gr = await X.call('GET', probe, null, X.hdrs(u, probe, cred, shape), 40000, portal);
  if (gr.code !== 200) return { ok: false, getCode: gr.code, checked: false, checkinDate: null, hasFields: false };
  const parsed = X.parseCheckinStatus(X.jparse(gr.text), day);
  return { ok: true, getCode: gr.code, checked: parsed.checked, checkinDate: parsed.checkinDate, hasFields: parsed.hasFields };
}

async function markUnit(id, cred, shape, day = todayKey(), portal = X.E.portal) {
  const u = X.unit(id);
  let code = 0;
  for (let k = 0; k < UNIT_RETRIES; k++) {
    try {
      // 1) Pre-check GET status so already-checked-in units skip redundant POST,
      //    while stale previous-day check-ins still proceed to POST.
      try {
        const pre = await probeUnitChecked(u, cred, shape, day, portal);
        if (pre.ok && pre.checked) {
          console.log(`${id} already checked in for ${day}`);
          return { code: 200, ok: true, already: true, checkinDate: pre.checkinDate };
        }
      } catch (ge) {
        console.log(`${id} pre-check GET error:`, String(ge).slice(0, 80));
      }

      // 2) Submit POST check-in
      const r = await X.call('POST', X.E.visit, { [X.E.kZone]: Number(X.E.zone) },
        X.hdrs(u, X.E.visit, cred, shape), 40000, portal);
      code = r.code;
      if (code === 200) {
        const j = X.jparse(r.text);
        const parsed = X.parseCheckinStatus(j, day);
        if (parsed.checked) {
          if (parsed.checkinDate) console.log(`${id} marked ${parsed.checkinDate}`);
          return { code: 200, ok: true, checkinDate: parsed.checkinDate };
        }
        if (parsed.hasFields) {
          // Server explicitly returned ischeckin=false or a non-matching checkin_date (e.g. yesterday)
          console.log(`${id} try${k + 1} -> 200 NOT confirmed for ${day} (ischeckin=${parsed.isCheckin}, checkin_date=${parsed.checkinDate || 'none'})`);
        } else if (j && ((typeof j.status === 'number' && j.status >= 400) ||
                         (typeof j.code === 'number' && j.code >= 400))) {
          console.log(`${id} try${k + 1} -> 200 error payload (${j.status || j.code})`);
        } else {
          // Opaque 200 response (no checkin_date/ischeckin in POST body): confirm via GET
          let postGet = { ok: false, checked: false, checkinDate: null, hasFields: false };
          try {
            postGet = await probeUnitChecked(u, cred, shape, day, portal);
          } catch (ge2) {
            console.log(`${id} post-200 GET error:`, String(ge2).slice(0, 80));
          }
          if (postGet.ok && postGet.checked) {
            console.log(`${id} marked ${postGet.checkinDate} (GET-verified)`);
            return { code: 200, ok: true, checkinDate: postGet.checkinDate };
          }
          if (postGet.ok && postGet.hasFields && !postGet.checked) {
            console.log(`${id} try${k + 1} -> 200 opaque body rejected by GET (checkin_date=${postGet.checkinDate || 'none'})`);
          } else {
            console.log(`${id} marked (HTTP 200, GET verify unavailable)`);
            return { code: 200, ok: true, checkinDate: null };
          }
        }
      } else if (code === 409) {
        // NEVER blindly trust 409 — around 00:00-02:59 TPE or clock skew, 409 can
        // belong to yesterday! Verify via GET that checkin_date === logical day.
        const postGet = await probeUnitChecked(u, cred, shape, day, portal);
        if (postGet.ok && postGet.checked) {
          console.log(`${id} confirmed 409 for ${day}`);
          return { code: 409, ok: true, checkinDate: postGet.checkinDate };
        }
        console.log(`${id} try${k + 1} -> 409 NOT confirmed for ${day} (server checkin_date=${postGet.checkinDate || 'none'})`);
      } else {
        console.log(`${id} try${k + 1} -> ${code}`);
      }
    } catch (e) { console.log(`${id} try${k + 1} error:`, String(e).slice(0, 100)); }
    await X.sleep(5000 * (k + 1));
  }
  return { code, ok: false, checkinDate: null };
}

async function fullAttempt(user, pass, day = todayKey()) {
  let s = null;
  let portalUsed = X.E.portal;
  for (const portal of X.PORTALS) {
    s = await X.login(user, pass, 'a', 3, portal);
    if (s) { portalUsed = portal; break; }
  }
  if (!s) return { ok: false, codes: {} };
  const shape = await X.lockShape(s.u, s.cred, portalUsed);
  if (!shape) return { ok: false, codes: {} };
  console.log('shape locked');
  const codes = {};
  let allOk = true;
  for (const id of ['a', 'b', 'c', 'd']) {
    const res = await markUnit(id, s.cred, shape, day, portalUsed);
    codes[id] = res.code;
    console.log(`${id}: ${res.ok ? 'done' : 'skip'} (${res.code})`);
    if (!res.ok) allOk = false;
    await X.sleep(700);
  }
  return { ok: allOk, codes };
}

function formatStatusLine(ok, codes, pv) {
  const c = codes || {};
  const seq = `${c.a || 0}/${c.b || 0}/${c.c || 0}/${c.d || 0}`;
  return ok ? `ok ${seq} pv${pv}` : `FAIL ${seq} — sweeps continue`;
}

async function run() {
  const user = process.env.SVC_USER || '';
  const pass = process.env.SVC_PASS || '';
  const day = todayKey();

  const st = readState();
  if (st.day === day && st.ok) { console.log('already ok today'); process.exit(0); return; }
  if (!user || !pass) { console.log('missing credentials'); process.exit(1); return; }

  let last = { ok: false, codes: {} };
  for (let r = 1; r <= ROUNDS; r++) {
    console.log(`— round ${r}/${ROUNDS} —`);
    try { last = await fullAttempt(user, pass, day); }
    catch (e) { console.log('round error:', String(e).slice(0, 160)); }
    if (last.ok) break;
    if (r < ROUNDS) await X.sleep(PAUSE * 1000);
  }

  writeState({ day, ok: last.ok, codes: last.codes || {}, pv: P.policy_version, at: new Date().toISOString() });
  const msg = formatStatusLine(last.ok, last.codes, P.policy_version);
  await X.notify(msg);
  process.exit(last.ok ? 0 : 1);
}

if (require.main === module) {
  run().catch((e) => { console.log('fatal:', String(e).slice(0, 200)); process.exit(1); });
}

module.exports = {
  todayKey, markUnit, fullAttempt, probeUnitChecked, formatStatusLine,
  parseCheckinStatus: X.parseCheckinStatus,
};
