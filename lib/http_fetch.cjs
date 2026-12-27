'use strict';
/* Shared HTTP/HTTPS text & JSON fetcher with automatic protocol selection
 * and up to maxRedirects (default 5) 301/302/303/307/308 redirect resolution. */
const http = require('http');
const https = require('https');

const REDIRECT_CODES = new Set([301, 302, 303, 307, 308]);

function decodeBody(rawBuf, contentType = '') {
  if (!rawBuf || !rawBuf.length) return '';
  let charset = '';
  const mHdr = /charset\s*=\s*['"]?([A-Za-z0-9._-]+)/i.exec(String(contentType || ''));
  if (mHdr) charset = mHdr[1].trim().toLowerCase();
  if (!charset) {
    const headAscii = rawBuf.subarray(0, 256).toString('latin1');
    const mXml = /<\?xml[^>]+encoding\s*=\s*['"]([A-Za-z0-9._-]+)['"]/i.exec(headAscii);
    if (mXml) charset = mXml[1].trim().toLowerCase();
  }
  if (!charset || charset === 'utf8' || charset === 'utf-8') {
    return rawBuf.toString('utf8');
  }
  try {
    return new TextDecoder(charset, { fatal: false }).decode(rawBuf);
  } catch (_) {
    if (charset === 'iso-8859-1' || charset === 'latin1' || charset === 'latin-1') {
      return rawBuf.toString('latin1');
    }
    return rawBuf.toString('utf8');
  }
}

function fetchText(url, opts = {}) {
  const timeout = opts.timeout !== undefined ? opts.timeout : 30000;
  const maxRedirects = opts.maxRedirects !== undefined ? opts.maxRedirects : 5;
  const headers = Object.assign({ 'User-Agent': 'Mozilla/5.0' }, opts.headers || {});

  return new Promise((resolve) => {
    let settled = false;
    const done = (val) => {
      if (!settled) {
        settled = true;
        resolve(val);
      }
    };

    const go = (rawUrl, hops) => {
      let u;
      try {
        u = new URL(String(rawUrl || ''));
      } catch (_) {
        return done('');
      }
      if (u.protocol !== 'http:' && u.protocol !== 'https:') {
        return done('');
      }
      const mod = u.protocol === 'http:' ? http : https;
      const req = mod.get(u, { headers, timeout }, (res) => {
        if (REDIRECT_CODES.has(res.statusCode)) {
          res.resume();
          if (res.headers.location && hops < maxRedirects) {
            try {
              const next = new URL(res.headers.location, u).toString();
              return go(next, hops + 1);
            } catch (_) {
              return done('');
            }
          }
          return done('');
        }
        if (res.statusCode >= 400) {
          res.resume();
          return done('');
        }
        const chunks = [];
        res.on('data', (c) => { chunks.push(Buffer.isBuffer(c) ? c : Buffer.from(c)); });
        res.on('end', () => done(decodeBody(Buffer.concat(chunks), res.headers['content-type'] || '')));
        res.on('error', () => done(''));
      });
      req.on('timeout', () => {
        req.destroy();
        done('');
      });
      req.on('error', () => done(''));
    };

    go(url, 0);
  });
}

async function fetchJSON(url, opts = {}) {
  const txt = await fetchText(url, opts);
  if (!txt) return null;
  try {
    return JSON.parse(txt);
  } catch (_) {
    return null;
  }
}

module.exports = { fetchText, fetchJSON, decodeBody, REDIRECT_CODES };
