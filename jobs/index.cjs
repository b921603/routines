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

const CHECKIN_UNITS = ['a', 'b', 'c', 'd'];

function shouldSkipToday(st, day = todayKey()) {
  return Boolean(st && st.day === day && st.ok === true && st.share_ok === true);
}

async function claimShareUnit(id, cred, shape, day = todayKey(), portal = X.E.portal) {
  const res = await X.claimShareBonus(id, cred, shape, {
    day,
    portal,
    retries: UNIT_RETRIES,
    sleepMs: 5000,
  });
  console.log(`share ${id}: ${res.ok ? res.status : 'skip'} (${res.code || 0}${res.shareDate ? ', ' + res.shareDate : ''})`);
  return res;
}

async function fullAttempt(user, pass, day = todayKey(), prev = null) {
  const doneCheckin = Object.assign({}, (prev && prev.doneCheckin) || {});
  const doneShare = Object.assign({}, (prev && prev.doneShare) || {});
  let s = null;
  let portalUsed = X.E.portal;
  for (const portal of X.PORTALS) {
    s = await X.login(user, pass, 'a', 3, portal);
    if (s) { portalUsed = portal; break; }
  }
  if (!s) {
    return {
      ok: CHECKIN_UNITS.every((id) => Boolean(doneCheckin[id])),
      codes: Object.assign({}, doneCheckin),
      shareOk: X.SHARE_UNITS.every((id) => Boolean(doneShare[id])),
      shareCodes: Object.assign({}, doneShare),
      allOk: false,
      doneCheckin,
      doneShare,
    };
  }
  const shape = await X.lockShape(s.u, s.cred, portalUsed);
  if (!shape) {
    return {
      ok: CHECKIN_UNITS.every((id) => Boolean(doneCheckin[id])),
      codes: Object.assign({}, doneCheckin),
      shareOk: X.SHARE_UNITS.every((id) => Boolean(doneShare[id])),
      shareCodes: Object.assign({}, doneShare),
      allOk: false,
      doneCheckin,
      doneShare,
    };
  }
  console.log('shape locked');
  const codes = Object.assign({}, doneCheckin);
  let checkinOk = true;
  for (const id of CHECKIN_UNITS) {
    if (doneCheckin[id]) {
      codes[id] = doneCheckin[id];
      continue;
    }
    const res = await markUnit(id, s.cred, shape, day, portalUsed);
    codes[id] = res.code;
    console.log(`${id}: ${res.ok ? 'done' : 'skip'} (${res.code})`);
    if (res.ok) doneCheckin[id] = res.code;
    else checkinOk = false;
    await X.sleep(700);
  }
  const shareCodes = Object.assign({}, doneShare);
  let shareOk = true;
  for (const id of X.SHARE_UNITS) {
    if (doneShare[id]) {
      shareCodes[id] = doneShare[id];
      continue;
    }
    const sres = await claimShareUnit(id, s.cred, shape, day, portalUsed);
    shareCodes[id] = sres.code || 0;
    if (sres.ok) doneShare[id] = sres.code || 200;
    else shareOk = false;
    await X.sleep(700);
  }
  return {
    ok: checkinOk,
    codes,
    shareOk,
    shareCodes,
    allOk: checkinOk && shareOk,
    doneCheckin,
    doneShare,
  };
}

function formatStatusLine(ok, codes, pv, shareCodes) {
  const c = codes || {};
  const seq = `${c.a || 0}/${c.b || 0}/${c.c || 0}/${c.d || 0}`;
  let shareSeg = '';
  if (shareCodes && typeof shareCodes === 'object') {
    shareSeg = ` share ${shareCodes.a || 0}/${shareCodes.b || 0}`;
  }
  return ok ? `ok ${seq}${shareSeg} pv${pv}` : `FAIL ${seq}${shareSeg} — sweeps continue`;
}

async function run(opts = {}) {
  const user = opts.user !== undefined ? opts.user : (process.env.SVC_USER || '');
  const pass = opts.pass !== undefined ? opts.pass : (process.env.SVC_PASS || '');
  const day = opts.day || todayKey();
  const readSt = opts.readState || readState;
  const writeSt = opts.writeState || writeState;
  const attemptFn = opts.fullAttempt || fullAttempt;
  const notifyFn = opts.notify || X.notify;
  const sleepFn = opts.sleep || X.sleep;
  const rounds = opts.rounds !== undefined ? opts.rounds : ROUNDS;
  const pauseMs = opts.pauseMs !== undefined ? opts.pauseMs : (PAUSE * 1000);
  const exitFn = opts.exit || ((code) => process.exit(code));

  const st = readSt();
  if (shouldSkipToday(st, day)) {
    console.log('already ok today');
    exitFn(0);
    return { skipped: true, allOk: true };
  }
  if (!user || !pass) {
    console.log('missing credentials');
    exitFn(1);
    return { skipped: false, allOk: false };
  }

  const carried = { doneCheckin: {}, doneShare: {} };
  const lastCodes = {};
  const lastShareCodes = {};
  let last = { ok: false, codes: {}, shareOk: false, shareCodes: {}, allOk: false };
  for (let r = 1; r <= rounds; r++) {
    console.log(`— round ${r}/${rounds} —`);
    try {
      last = await attemptFn(user, pass, day, carried);
      if (last && last.doneCheckin) Object.assign(carried.doneCheckin, last.doneCheckin);
      if (last && last.doneShare) Object.assign(carried.doneShare, last.doneShare);
      if (last && last.codes) Object.assign(lastCodes, last.codes);
      if (last && last.shareCodes) Object.assign(lastShareCodes, last.shareCodes);
    } catch (e) { console.log('round error:', String(e).slice(0, 160)); }
    const stepOk = Boolean((last && last.ok) || CHECKIN_UNITS.every((id) => Boolean(carried.doneCheckin[id])));
    const stepShareOk = Boolean((last && last.shareOk) || X.SHARE_UNITS.every((id) => Boolean(carried.doneShare[id])));
    if (stepOk && stepShareOk) break;
    if (r < rounds && pauseMs > 0) await sleepFn(pauseMs);
  }

  const finalCodes = Object.assign({}, lastCodes, carried.doneCheckin);
  const finalShareCodes = Object.assign({}, lastShareCodes, carried.doneShare);
  const finalOk = Boolean((last && last.ok) || CHECKIN_UNITS.every((id) => Boolean(carried.doneCheckin[id])));
  const finalShareOk = Boolean((last && last.shareOk) || X.SHARE_UNITS.every((id) => Boolean(carried.doneShare[id])));
  const allOk = Boolean(finalOk && finalShareOk);
  writeSt({
    day,
    ok: finalOk,
    share_ok: finalShareOk,
    codes: finalCodes,
    share_codes: finalShareCodes,
    pv: P.policy_version,
    at: new Date().toISOString(),
  });
  const msg = formatStatusLine(allOk, finalCodes, P.policy_version, finalShareCodes);
  await notifyFn(msg);
  exitFn(allOk ? 0 : 1);
  return { skipped: false, ok: finalOk, shareOk: finalShareOk, allOk, codes: finalCodes, shareCodes: finalShareCodes };
}

if (require.main === module) {
  run().catch((e) => { console.log('fatal:', String(e).slice(0, 200)); process.exit(1); });
}

module.exports = {
  todayKey, shouldSkipToday, markUnit, claimShareUnit, fullAttempt, probeUnitChecked, formatStatusLine, run,
  parseCheckinStatus: X.parseCheckinStatus,
  parseShareBonusStatus: X.parseShareBonusStatus,
};
