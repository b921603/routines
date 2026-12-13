'use strict';
/* Native runtime bridge: resolves the runtime addon in priority order:
 *   1. $TING_RUNTIME
 *   2. ~/.cache/ting-runtime/runtime.node (provisioned by lib/setup-runtime.cjs)
 *   3. optional legacy lib/native/<file> fallback (when present)
 * Exports used: g(path, uid, vip, tok, firstMs, launches, campaign) -> string
 *               pwd(secret) -> string
 */
const fs = require('fs');
const os = require('os');
const path = require('path');

const DEFAULT_RUNTIME = path.join(os.homedir(), '.cache', 'ting-runtime', 'runtime.node');
const _cache = new Map();

function resolveRuntimePath(legacyFile) {
  const envPath = process.env.TING_RUNTIME;
  if (envPath && fs.existsSync(envPath)) {
    return { full: path.resolve(envPath), source: 'env:TING_RUNTIME' };
  }
  if (fs.existsSync(DEFAULT_RUNTIME)) {
    return { full: DEFAULT_RUNTIME, source: 'cache:runtime.node' };
  }
  if (legacyFile) {
    const leg = path.join(__dirname, 'native', legacyFile);
    if (fs.existsSync(leg)) {
      return { full: leg, source: `legacy:${path.basename(leg)}` };
    }
  }
  if (process.platform === 'linux') {
    const legLinux = path.join(__dirname, 'native', 'core-linux.node');
    if (fs.existsSync(legLinux)) {
      return { full: legLinux, source: 'legacy:core-linux.node' };
    }
  }
  throw new Error(`ting runtime not found (${DEFAULT_RUNTIME}) — run: node lib/setup-runtime.cjs`);
}

function load(legacyFile) {
  const { full, source } = resolveRuntimePath(legacyFile);
  if (_cache.has(full)) return _cache.get(full);
  const m = { exports: {} };
  process.dlopen(m, full);
  console.log(`[bridge] loaded runtime (${source})`);
  _cache.set(full, m.exports);
  return m.exports;
}

module.exports = { load, resolveRuntimePath, DEFAULT_RUNTIME };
