'use strict';
const assert = require('assert');
const fs = require('fs');
const http = require('http');
const os = require('os');
const path = require('path');

const { fetchText, fetchJSON } = require('../lib/http_fetch.cjs');
const candidates = require('../lib/candidates.cjs');
const setupRt = require('../lib/setup-runtime.cjs');
const bridge = require('../lib/bridge.cjs');

async function run() {
  const rssXml = `<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
  <channel>
    <title>HTTP Test Show</title>
    <language>en</language>
    <item>
      <title>Episode 1</title>
      <pubDate>Mon, 01 Dec 2026 10:00:00 GMT</pubDate>
      <itunes:duration>45:00</itunes:duration>
      <enclosure url="http://example.invalid/ep1.mp3" type="audio/mpeg"/>
    </item>
    <item>
      <title>Episode 2</title>
      <pubDate>Mon, 08 Dec 2026 10:00:00 GMT</pubDate>
      <itunes:duration>50:00</itunes:duration>
      <enclosure url="http://example.invalid/ep2.mp3" type="audio/mpeg"/>
    </item>
  </channel>
</rss>`;

  const server = http.createServer((req, res) => {
    if (req.url === '/ok') {
      res.writeHead(200, { 'Content-Type': 'text/plain' });
      return res.end('hello-http');
    }
    if (req.url === '/json') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      return res.end(JSON.stringify({ ok: true, n: 42 }));
    }
    if (req.url === '/r301') {
      res.writeHead(301, { Location: '/sub/r308' });
      return res.end();
    }
    if (req.url === '/sub/r308') {
      res.writeHead(308, { Location: '../r307' });
      return res.end();
    }
    if (req.url === '/r307') {
      res.writeHead(307, { Location: '/json' });
      return res.end();
    }
    if (req.url === '/loop') {
      res.writeHead(302, { Location: '/loop', 'Content-Type': 'text/html' });
      return res.end('<html><body>302 Found</body></html>');
    }
    if (req.url === '/err500') {
      res.writeHead(500, { 'Content-Type': 'application/json' });
      return res.end('{"error":"upstream failed"}');
    }
    if (req.url === '/feed.xml') {
      res.writeHead(302, { Location: '/real-feed.xml' });
      return res.end();
    }
    if (req.url === '/real-feed.xml') {
      res.writeHead(200, { 'Content-Type': 'application/rss+xml' });
      return res.end(rssXml);
    }
    res.writeHead(404);
    res.end('not found');
  });

  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  const port = server.address().port;
  const base = `http://127.0.0.1:${port}`;

  try {
    // 1. Plain http:// text fetch
    const txt = await fetchText(`${base}/ok`);
    assert.strictEqual(txt, 'hello-http', 'plain http fetch failed');

    // 2. Multi-hop 301 -> relative 308 -> relative 307 -> JSON
    const j = await fetchJSON(`${base}/r301`);
    assert.deepStrictEqual(j, { ok: true, n: 42 }, 'multi-hop relative redirect JSON failed');

    // 3. Redirect loop with standard HTML body terminates safely as '' after maxRedirects
    const loopRes = await fetchText(`${base}/loop`, { maxRedirects: 3 });
    assert.strictEqual(loopRes, '', 'redirect loop with body did not terminate as empty string');
    assert.strictEqual(await fetchJSON(`${base}/loop`, { maxRedirects: 3 }), null);

    // 3b. HTTP 4xx/5xx error responses return '' / null
    assert.strictEqual(await fetchText(`${base}/err500`), '');
    assert.strictEqual(await fetchJSON(`${base}/err500`), null);
    assert.strictEqual(await fetchText(`${base}/missing-404`), '');

    // 4. Invalid / unsupported URLs resolve cleanly without throwing
    assert.strictEqual(await fetchText(''), '');
    assert.strictEqual(await fetchText('not-a-url'), '');
    assert.strictEqual(await fetchText('ftp://example.invalid/x'), '');
    assert.strictEqual(await fetchJSON('not-a-url'), null);

    // 5. candidates.rssMetrics works natively on http:// with redirect (no blind http->https rewrite)
    const met = await candidates.rssMetrics(`${base}/feed.xml`);
    assert.ok(met, 'rssMetrics returned null for http:// feed');
    assert.strictEqual(met.items, 2);
    assert.strictEqual(met.enclosures, 2);
    assert.strictEqual(met.language, 'en');

    // 6. setup-runtime helpers sanity checks
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'rt-test-'));
    try {
      const fake = path.join(tmpDir, 'bad.node');
      fs.writeFileSync(fake, Buffer.from('not-an-elf-binary'));
      assert.strictEqual(setupRt.isElf64(fake), false);
      assert.strictEqual(setupRt.validateRuntime(fake), false);
      assert.deepStrictEqual(setupRt.findNodeFiles(tmpDir), [fake]);

      const urls = setupRt.candidateUrls();
      assert.ok(urls[0].includes('ting_en.deb?v=26.11.1'));
      assert.ok(urls[1].includes('ting_es.deb?v=26.11.1'));
      assert.ok(urls[2].includes('ting_en.AppImage?v=26.11.1'));
      assert.ok(urls[3].includes('ting_es.AppImage?v=26.11.1'));
      assert.strictEqual(setupRt.REFERER, 'https://dict.eudic.net/ting');

      // 7. bridge.resolveRuntimePath prefers TING_RUNTIME env when present
      const prevEnv = process.env.TING_RUNTIME;
      process.env.TING_RUNTIME = fake;
      try {
        const res = bridge.resolveRuntimePath();
        assert.strictEqual(res.full, path.resolve(fake));
        assert.strictEqual(res.source, 'env:TING_RUNTIME');
      } finally {
        if (prevEnv === undefined) delete process.env.TING_RUNTIME;
        else process.env.TING_RUNTIME = prevEnv;
      }
    } finally {
      try { fs.unlinkSync(fake); } catch (_) { /* ignore */ }
      try { fs.rmdirSync(tmpDir); } catch (_) { /* ignore */ }
    }

    console.log('ALL test_http_fetch.cjs assertions PASSED (8/8)');
  } finally {
    server.close();
  }
}

run().catch((e) => {
  console.error('TEST FAILED:', e);
  process.exit(1);
});
