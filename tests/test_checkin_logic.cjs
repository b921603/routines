'use strict';
/* Offline Node unit tests for Phase A2:
 * - Eudic 03:00 TPE (19:00 UTC) logical day boundary
 * - Flat-JSON { ischeckin, checkin_date } & wrapped .data fallback parsing
 * - jobs/index.cjs markUnit() 409 verification (never falsely trusts yesterday's 409!)
 * - jobs/ting_ops.cjs opCheckin() flat-JSON check (actually POSTs when unchecked!)
 */
const assert = require('assert');

// Enable HKG_MOCK before requiring lib/eudic.cjs so native .node binaries are never loaded
process.env.HKG_MOCK = '1';
process.env.HKG_UNIT_RETRIES = '2';

const X = require('../lib/eudic.cjs');
const idx = require('../jobs/index.cjs');
const tingOps = require('../jobs/ting_ops.cjs');

let passed = 0;
async function test(name, fn) {
  await fn();
  passed++;
  console.log(`  PASS: ${name}`);
}

async function run() {
  console.log('== Phase A2 Node Check-in Unit Tests ==');

  await test('logicalDay 03:00 TPE (19:00 UTC) boundary', () => {
    // 2026-12-10 00:40 TPE = 2026-12-09T16:40:00Z -> still 2026-12-09
    assert.strictEqual(X.logicalDay(Date.parse('2026-12-09T16:40:00Z')), '2026-12-09');
    // 2026-12-10 02:59:59 TPE = 2026-12-09T18:59:59Z -> still 2026-12-09
    assert.strictEqual(X.logicalDay(Date.parse('2026-12-09T18:59:59Z')), '2026-12-09');
    // 2026-12-10 03:00:00 TPE = 2026-12-09T19:00:00Z -> rolls over to 2026-12-10
    assert.strictEqual(X.logicalDay(Date.parse('2026-12-09T19:00:00Z')), '2026-12-10');
    // 2026-12-10 03:15:00 TPE = 2026-12-09T19:15:00Z -> 2026-12-10
    assert.strictEqual(X.logicalDay(Date.parse('2026-12-09T19:15:00Z')), '2026-12-10');
    // 2026-12-10 23:59:59 TPE = 2026-12-10T15:59:59Z -> 2026-12-10
    assert.strictEqual(X.logicalDay(Date.parse('2026-12-10T15:59:59Z')), '2026-12-10');
    // 2026-12-11 00:00:00 TPE = 2026-12-10T16:00:00Z -> still 2026-12-10
    assert.strictEqual(X.logicalDay(Date.parse('2026-12-10T16:00:00Z')), '2026-12-10');
    // index.cjs todayKey matches X.logicalDay
    assert.strictEqual(idx.todayKey(Date.parse('2026-12-09T18:59:59Z')), '2026-12-09');
    assert.strictEqual(idx.todayKey(Date.parse('2026-12-09T19:00:00Z')), '2026-12-10');
  });

  await test('parseCheckinStatus handles flat JSON & .data wrapper & stale dates', () => {
    const day = '2026-12-12';
    // Live flat JSON: checked in today
    assert.strictEqual(
      X.parseCheckinStatus({ count: 442, ischeckin: true, checkin_date: '2026-12-12' }, day).checked,
      true
    );
    // Live flat JSON: NOT checked in today (previous bug in ting_ops.cjs evaluated undefined !== false -> true!)
    assert.strictEqual(
      X.parseCheckinStatus({ count: 441, ischeckin: false, checkin_date: '2026-12-11' }, day).checked,
      false
    );
    // Flat JSON: ischeckin=false even with today's date
    assert.strictEqual(
      X.parseCheckinStatus({ ischeckin: false, checkin_date: '2026-12-12' }, day).checked,
      false
    );
    // Flat JSON: stale yesterday's ischeckin=true (00:40 TPE / clock skew)
    assert.strictEqual(
      X.parseCheckinStatus({ ischeckin: true, checkin_date: '2026-12-11' }, day).checked,
      false
    );
    // Flat JSON: missing checkin_date
    assert.strictEqual(
      X.parseCheckinStatus({ ischeckin: true, checkin_date: null }, day).checked,
      false
    );
    // Flat JSON: ISO timestamp prefix
    assert.strictEqual(
      X.parseCheckinStatus({ ischeckin: true, checkin_date: '2026-12-12T03:15:00+08:00' }, day).checked,
      true
    );
    // Wrapped fallback: data=false
    assert.strictEqual(X.parseCheckinStatus({ status: 200, data: false }, day).checked, false);
    // Wrapped fallback: data={ ischeckin: true, checkin_date: today }
    assert.strictEqual(
      X.parseCheckinStatus({ status: 200, data: { ischeckin: true, checkin_date: '2026-12-12' } }, day).checked,
      true
    );
    // Wrapped fallback: stale yesterday
    assert.strictEqual(
      X.parseCheckinStatus({ status: 200, data: { ischeckin: true, checkin_date: '2026-12-11' } }, day).checked,
      false
    );
    // Wrapped fallback: legacy mock shape without ischeckin
    assert.strictEqual(
      X.parseCheckinStatus({ status: 200, data: { checkin_date: '2026-12-12' } }, day).checked,
      true
    );
    // Null / malformed
    assert.strictEqual(X.parseCheckinStatus(null, day).checked, false);
    assert.strictEqual(X.parseCheckinStatus({}, day).checked, false);
  });

  await test('index.cjs markUnit skips POST if already checked in for logical day', async () => {
    const origCall = X.call;
    const origSleep = X.sleep;
    const calls = [];
    X.sleep = async () => {};
    X.call = async (method, rel) => {
      calls.push([method, rel]);
      return { code: 200, text: JSON.stringify({ ischeckin: true, checkin_date: '2026-12-12' }) };
    };
    try {
      const res = await idx.markUnit('a', { user: 'u', token: 't' }, { vip: true, first: 0, launch: 1 }, '2026-12-12');
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.already, true);
      assert.strictEqual(calls.length, 1);
      assert.strictEqual(calls[0][0], 'GET');
    } finally {
      X.call = origCall;
      X.sleep = origSleep;
    }
  });

  await test('index.cjs markUnit rejects stale yesterday 409 (never falsely locks out today)', async () => {
    const origCall = X.call;
    const origSleep = X.sleep;
    X.sleep = async () => {};
    X.call = async (method) => {
      if (method === 'GET') {
        return { code: 200, text: JSON.stringify({ ischeckin: true, checkin_date: '2026-12-11' }) };
      }
      return { code: 409, text: JSON.stringify({ message: 'already checked in' }) };
    };
    try {
      const res = await idx.markUnit('a', { user: 'u', token: 't' }, { vip: true, first: 0, launch: 1 }, '2026-12-12');
      assert.strictEqual(res.ok, false, 'stale yesterday 409 MUST NOT be treated as checked in for today');
      assert.strictEqual(res.code, 409);
    } finally {
      X.call = origCall;
      X.sleep = origSleep;
    }
  });

  await test('index.cjs markUnit accepts 409 ONLY when GET confirms today logical day', async () => {
    const origCall = X.call;
    const origSleep = X.sleep;
    let getCount = 0;
    X.sleep = async () => {};
    X.call = async (method) => {
      if (method === 'GET') {
        getCount++;
        // First GET says unchecked; racing client checks in; post-409 GET confirms today
        if (getCount === 1) {
          return { code: 200, text: JSON.stringify({ ischeckin: false, checkin_date: '2026-12-11' }) };
        }
        return { code: 200, text: JSON.stringify({ ischeckin: true, checkin_date: '2026-12-12' }) };
      }
      return { code: 409, text: '{}' };
    };
    try {
      const res = await idx.markUnit('a', { user: 'u', token: 't' }, { vip: true, first: 0, launch: 1 }, '2026-12-12');
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.code, 409);
      assert.strictEqual(getCount, 2);
    } finally {
      X.call = origCall;
      X.sleep = origSleep;
    }
  });

  await test('index.cjs markUnit proceeds to POST when pre-check GET returns HTTP 500 or times out', async () => {
    const origCall = X.call;
    const origSleep = X.sleep;
    X.sleep = async () => {};
    try {
      // Case A: pre-check GET 500 -> POST 200 confirmed for today
      const callsA = [];
      X.call = async (method) => {
        callsA.push(method);
        if (method === 'GET') return { code: 500, text: '{"status":500}' };
        return { code: 200, text: JSON.stringify({ ischeckin: true, checkin_date: '2026-12-12' }) };
      };
      const resA = await idx.markUnit('a', { user: 'u', token: 't' }, { vip: true, first: 0, launch: 1 }, '2026-12-12');
      assert.strictEqual(resA.ok, true);
      assert.strictEqual(resA.code, 200);
      assert.deepStrictEqual(callsA, ['GET', 'POST']);

      // Case B: pre-check GET throws timeout -> POST 200 confirmed for today
      const callsB = [];
      X.call = async (method) => {
        callsB.push(method);
        if (method === 'GET') throw new Error('timeout');
        return { code: 200, text: JSON.stringify({ ischeckin: true, checkin_date: '2026-12-12' }) };
      };
      const resB = await idx.markUnit('a', { user: 'u', token: 't' }, { vip: true, first: 0, launch: 1 }, '2026-12-12');
      assert.strictEqual(resB.ok, true);
      assert.strictEqual(resB.code, 200);
      assert.deepStrictEqual(callsB, ['GET', 'POST']);
    } finally {
      X.call = origCall;
      X.sleep = origSleep;
    }
  });

  await test('index.cjs markUnit rejects POST 200 with stale yesterday checkin_date or ischeckin=false', async () => {
    const origCall = X.call;
    const origSleep = X.sleep;
    X.sleep = async () => {};
    try {
      // Stale yesterday checkin_date on HTTP 200 MUST NOT falsely lock out today
      X.call = async (method) => {
        if (method === 'GET') return { code: 200, text: JSON.stringify({ ischeckin: false, checkin_date: '2026-12-11' }) };
        return { code: 200, text: JSON.stringify({ ischeckin: true, checkin_date: '2026-12-11' }) };
      };
      const res1 = await idx.markUnit('a', { user: 'u', token: 't' }, { vip: true, first: 0, launch: 1 }, '2026-12-12');
      assert.strictEqual(res1.ok, false, 'POST 200 with yesterday checkin_date MUST be rejected');

      // Explicit ischeckin=false on HTTP 200 MUST be rejected
      X.call = async (method) => {
        if (method === 'GET') return { code: 200, text: JSON.stringify({ ischeckin: false, checkin_date: '2026-12-11' }) };
        return { code: 200, text: JSON.stringify({ ischeckin: false, checkin_date: '2026-12-12' }) };
      };
      const res2 = await idx.markUnit('a', { user: 'u', token: 't' }, { vip: true, first: 0, launch: 1 }, '2026-12-12');
      assert.strictEqual(res2.ok, false, 'POST 200 with ischeckin=false MUST be rejected');

      // HTTP 200 with error status payload MUST be rejected
      X.call = async (method) => {
        if (method === 'GET') return { code: 200, text: JSON.stringify({ ischeckin: false, checkin_date: '2026-12-11' }) };
        return { code: 200, text: JSON.stringify({ status: 500, message: 'busy' }) };
      };
      const res3 = await idx.markUnit('a', { user: 'u', token: 't' }, { vip: true, first: 0, launch: 1 }, '2026-12-12');
      assert.strictEqual(res3.ok, false, 'POST 200 with status=500 MUST be rejected');
    } finally {
      X.call = origCall;
      X.sleep = origSleep;
    }
  });

  await test('index.cjs markUnit verifies opaque POST 200 via GET & rejects unverified 409 on GET failure', async () => {
    const origCall = X.call;
    const origSleep = X.sleep;
    X.sleep = async () => {};
    try {
      // Opaque POST 200 {} confirmed by follow-up GET -> ok=true
      let g1 = 0;
      X.call = async (method) => {
        if (method === 'GET') {
          g1++;
          if (g1 === 1) return { code: 200, text: JSON.stringify({ ischeckin: false, checkin_date: '2026-12-11' }) };
          return { code: 200, text: JSON.stringify({ ischeckin: true, checkin_date: '2026-12-12' }) };
        }
        return { code: 200, text: '{}' };
      };
      const resOk = await idx.markUnit('a', { user: 'u', token: 't' }, { vip: true, first: 0, launch: 1 }, '2026-12-12');
      assert.strictEqual(resOk.ok, true);
      assert.strictEqual(resOk.checkinDate, '2026-12-12');

      // Opaque POST 200 {} contradicted by follow-up GET (still yesterday) -> ok=false
      X.call = async (method) => {
        if (method === 'GET') return { code: 200, text: JSON.stringify({ ischeckin: false, checkin_date: '2026-12-11' }) };
        return { code: 200, text: '{}' };
      };
      const resBad = await idx.markUnit('a', { user: 'u', token: 't' }, { vip: true, first: 0, launch: 1 }, '2026-12-12');
      assert.strictEqual(resBad.ok, false);

      // POST 409 when follow-up GET returns 500 -> MUST NOT falsely accept 409
      X.call = async (method) => {
        if (method === 'GET') return { code: 500, text: '{}' };
        return { code: 409, text: '{}' };
      };
      const res409Fail = await idx.markUnit('a', { user: 'u', token: 't' }, { vip: true, first: 0, launch: 1 }, '2026-12-12');
      assert.strictEqual(res409Fail.ok, false);
    } finally {
      X.call = origCall;
      X.sleep = origSleep;
    }
  });

  await test('ting_ops.cjs opCheckin POSTs on flat JSON ischeckin=false (fixes permanent skip bug)', async () => {
    const calls = [];
    const sess = { u: X.unit('a'), cred: { user: 'U1', token: 'T1' } };
    const shape = { vip: true, first: 0, launch: 1, camp: '' };
    const res = await tingOps.opCheckin(sess, 'https://api.frdic.com', 'unit-a', {
      day: '2026-12-12',
      postOk: true,
      shape,
      sleepMs: 0,
      callPortal: async (portal, method, rel) => {
        calls.push([method, rel]);
        if (method === 'GET') {
          return { code: 200, text: JSON.stringify({ ischeckin: false, checkin_date: '2026-12-11', count: 441 }) };
        }
        return { code: 200, text: JSON.stringify({ ischeckin: true, checkin_date: '2026-12-12', count: 442 }) };
      },
    });
    assert.strictEqual(res.checked_in_today, false);
    assert.strictEqual(res.post_code, 200);
    assert.deepStrictEqual(calls.map((c) => c[0]), ['GET', 'POST']);
  });

  await test('ting_ops.cjs opCheckin POSTs when flat JSON has stale yesterday checkin_date', async () => {
    const calls = [];
    const sess = { u: X.unit('a'), cred: { user: 'U1', token: 'T1' } };
    const shape = { vip: true, first: 0, launch: 1, camp: '' };
    const res = await tingOps.opCheckin(sess, 'https://api.frdic.com', 'unit-a', {
      day: '2026-12-12',
      postOk: true,
      shape,
      sleepMs: 0,
      callPortal: async (portal, method, rel) => {
        calls.push([method, rel]);
        if (method === 'GET') {
          return { code: 200, text: JSON.stringify({ ischeckin: true, checkin_date: '2026-12-11' }) };
        }
        return { code: 200, text: JSON.stringify({ ischeckin: true, checkin_date: '2026-12-12' }) };
      },
    });
    assert.strictEqual(res.checked_in_today, false);
    assert.strictEqual(res.post_code, 200);
    assert.deepStrictEqual(calls.map((c) => c[0]), ['GET', 'POST']);
  });

  await test('ting_ops.cjs opCheckin skips POST when flat JSON confirms today checked in', async () => {
    const calls = [];
    const sess = { u: X.unit('a'), cred: { user: 'U1', token: 'T1' } };
    const shape = { vip: true, first: 0, launch: 1, camp: '' };
    const res = await tingOps.opCheckin(sess, 'https://api.frdic.com', 'unit-a', {
      day: '2026-12-12',
      postOk: true,
      shape,
      sleepMs: 0,
      callPortal: async (portal, method, rel) => {
        calls.push([method, rel]);
        return { code: 200, text: JSON.stringify({ ischeckin: true, checkin_date: '2026-12-12' }) };
      },
    });
    assert.strictEqual(res.checked_in_today, true);
    assert.strictEqual(res.post_code, undefined);
    assert.deepStrictEqual(calls.map((c) => c[0]), ['GET']);
  });

  console.log(`\nALL ${passed} NODE CHECK-IN TESTS PASSED`);
}

run().catch((e) => {
  console.error('TEST FAIL:', e);
  process.exit(1);
});
