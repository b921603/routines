'use strict';
/* Runtime setup helper: ensures ~/.cache/ting-runtime/runtime.node (or $TING_RUNTIME)
 * is present and validated before running Linux signing jobs.
 * On cache hit, returns immediately (<1s). On miss, prefers official .deb packages
 * (extracted via dpkg-deb -x, ~63 MB smaller than AppImage and FUSE-free) with
 * AppImage fallback (primary ting_en, secondary ting_es).
 * Integrity: checks official latest-linux.yml when reachable — if downloaded file
 * size matches yml.size, enforces SHA-512 base64 match; if upstream replaced the
 * binary without updating YAML (size drift), logs a warning and falls back to
 * ELF64 + dlopen(g/pwd) validation. */
const crypto = require('crypto');
const { execFileSync } = require('child_process');
const fs = require('fs');
const os = require('os');
const path = require('path');

const RUNTIME_PATH = process.env.TING_RUNTIME
  || path.join(os.homedir(), '.cache', 'ting-runtime', 'runtime.node');

const B = (s) => Buffer.from(s, 'base64').toString('utf8');
const CDN_BASE = B('aHR0cHM6Ly9zdGF0aWMuZnJkaWMuY29tL3BrZw==');
const REFERER = B('aHR0cHM6Ly9kaWN0LmV1ZGljLm5ldC90aW5n');
const DEFAULT_VER = '26.11.1';

const DEFAULT_SOURCES = [
  {
    url: `${CDN_BASE}/ting_en/ting_en.deb?v=${DEFAULT_VER}`,
    kind: 'deb',
    ymlUrl: `${CDN_BASE}/ting_en/latest-linux.yml`,
    ymlFile: 'ting_en.deb',
  },
  {
    url: `${CDN_BASE}/ting_es/ting_es.deb?v=${DEFAULT_VER}`,
    kind: 'deb',
    ymlUrl: `${CDN_BASE}/ting_es/latest-linux.yml`,
    ymlFile: 'ting_es.deb',
  },
  {
    url: `${CDN_BASE}/ting_en/ting_en.AppImage?v=${DEFAULT_VER}`,
    kind: 'appimage',
    ymlUrl: `${CDN_BASE}/ting_en/latest-linux.yml`,
    ymlFile: 'ting_en.AppImage',
  },
  {
    url: `${CDN_BASE}/ting_es/ting_es.AppImage?v=${DEFAULT_VER}`,
    kind: 'appimage',
    ymlUrl: `${CDN_BASE}/ting_es/latest-linux.yml`,
    ymlFile: 'ting_es.AppImage',
  },
];

const DEFAULT_URLS = DEFAULT_SOURCES.map((s) => s.url);

function isElf64(filePath) {
  try {
    const fd = fs.openSync(filePath, 'r');
    const hdr = Buffer.alloc(5);
    const n = fs.readSync(fd, hdr, 0, 5, 0);
    fs.closeSync(fd);
    return n === 5
      && hdr[0] === 0x7f && hdr[1] === 0x45 && hdr[2] === 0x4c && hdr[3] === 0x46
      && hdr[4] === 2;
  } catch (_) {
    return false;
  }
}

function validateRuntime(filePath) {
  if (!filePath || !fs.existsSync(filePath)) return false;
  try {
    if (fs.statSync(filePath).size < 1024) return false;
    if (process.platform === 'linux' && !isElf64(filePath)) return false;
    const m = { exports: {} };
    process.dlopen(m, path.resolve(filePath));
    return typeof m.exports.g === 'function' && typeof m.exports.pwd === 'function';
  } catch (_) {
    return false;
  }
}

function rmDirSync(dir) {
  if (!dir || !fs.existsSync(dir)) return;
  for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, ent.name);
    if (ent.isDirectory()) rmDirSync(full);
    else { try { fs.unlinkSync(full); } catch (_) { /* ignore */ } }
  }
  try { fs.rmdirSync(dir); } catch (_) { /* ignore */ }
}

function findNodeFiles(dir, out = []) {
  if (!fs.existsSync(dir)) return out;
  for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, ent.name);
    if (ent.isDirectory()) {
      findNodeFiles(full, out);
    } else if (ent.isFile() && ent.name.endsWith('.node')) {
      out.push(full);
    }
  }
  return out;
}

function detectKind(url) {
  const clean = String(url || '').split('?')[0].toLowerCase();
  if (clean.endsWith('.deb')) return 'deb';
  return 'appimage';
}

function candidateSources(env = process.env) {
  const overrides = [env.TING_PKG_URL, env.TING_APPIMAGE_URL]
    .filter(Boolean)
    .map((url) => ({
      url,
      kind: detectKind(url),
      ymlUrl: null,
      ymlFile: path.basename(String(url).split('?')[0]),
    }));
  return [...overrides, ...DEFAULT_SOURCES];
}

function candidateUrls(env = process.env) {
  return candidateSources(env).map((s) => s.url);
}

function parseLinuxYml(text) {
  const out = { version: null, files: [], path: null, sha512: null };
  if (!text || typeof text !== 'string') return out;
  const lines = text.split(/\r?\n/);
  let inFiles = false;
  let cur = null;
  for (const raw of lines) {
    if (/^\S/.test(raw)) {
      if (cur) { out.files.push(cur); cur = null; }
      inFiles = false;
      const mVer = raw.match(/^version:\s*['"]?([^'"\s]+)['"]?/);
      if (mVer) { out.version = mVer[1]; continue; }
      const mPath = raw.match(/^path:\s*['"]?([^'"\s]+)['"]?/);
      if (mPath) { out.path = mPath[1]; continue; }
      const mSha = raw.match(/^sha512:\s*['"]?([A-Za-z0-9+/=]+)['"]?/);
      if (mSha) { out.sha512 = mSha[1]; continue; }
      if (/^files:\s*$/.test(raw)) { inFiles = true; continue; }
    } else if (inFiles) {
      let line = raw;
      if (/^\s*-\s+/.test(line)) {
        if (cur) out.files.push(cur);
        cur = { url: null, sha512: null, size: null };
        line = line.replace(/^\s*-\s+/, '  ');
      }
      if (cur) {
        const mUrl = line.match(/^\s+url:\s*['"]?([^'"\s]+)['"]?/);
        if (mUrl) cur.url = mUrl[1];
        const mS = line.match(/^\s+sha512:\s*['"]?([A-Za-z0-9+/=]+)['"]?/);
        if (mS) cur.sha512 = mS[1];
        const mZ = line.match(/^\s+size:\s*(\d+)/);
        if (mZ) cur.size = Number(mZ[1]);
      }
    }
  }
  if (cur) out.files.push(cur);
  return out;
}

function findYmlEntry(parsed, targetFile) {
  if (!parsed || !Array.isArray(parsed.files) || !targetFile) return null;
  const want = String(targetFile).split('?')[0].toLowerCase();
  return parsed.files.find((f) => String(f.url || '').split('?')[0].toLowerCase() === want) || null;
}

function sha512Base64(filePath) {
  const hash = crypto.createHash('sha512');
  const fd = fs.openSync(filePath, 'r');
  const buf = Buffer.allocUnsafe(1024 * 1024);
  try {
    let n;
    while ((n = fs.readSync(fd, buf, 0, buf.length, null)) > 0) {
      hash.update(n === buf.length ? buf : buf.subarray(0, n));
    }
  } finally {
    fs.closeSync(fd);
  }
  return hash.digest('base64');
}

function verifyConditionalSha512(filePath, ymlEntry, logFn = console.log) {
  const actualSize = fs.statSync(filePath).size;
  if (!ymlEntry || !ymlEntry.sha512 || !Number.isFinite(ymlEntry.size)) {
    logFn(`[setup-runtime] yml metadata unavailable for ${path.basename(filePath)} (${actualSize} B); relying on ELF64+dlopen`);
    return { ok: true, status: 'yml_unavailable', actualSize, expectedSize: null };
  }
  if (actualSize !== ymlEntry.size) {
    logFn(`[setup-runtime] WARN size drift (${actualSize} B != yml ${ymlEntry.size} B); skipping strict sha512, relying on ELF64+dlopen`);
    return { ok: true, status: 'size_drift', actualSize, expectedSize: ymlEntry.size };
  }
  const actualHash = sha512Base64(filePath);
  if (actualHash !== ymlEntry.sha512) {
    return {
      ok: false,
      status: 'hash_mismatch',
      actualSize,
      expectedSize: ymlEntry.size,
      actualHash,
      expectedHash: ymlEntry.sha512,
    };
  }
  logFn(`[setup-runtime] sha512 verified (${actualSize} B)`);
  return { ok: true, status: 'verified', actualSize, expectedSize: ymlEntry.size };
}

function fetchLinuxYml(ymlUrl, execFn = execFileSync) {
  if (!ymlUrl) return null;
  try {
    const out = execFn('curl', [
      '-fsSL', '--retry', '2', '--retry-delay', '2',
      '-H', `Referer: ${REFERER}`,
      '-H', 'User-Agent: Mozilla/5.0',
      ymlUrl,
    ], { stdio: ['ignore', 'pipe', 'pipe'], timeout: 30000, encoding: 'utf8' });
    return parseLinuxYml(String(out || ''));
  } catch (_) {
    return null;
  }
}

function extractPackage(pkgPath, kind, tmpDir, execFn = execFileSync) {
  if (kind === 'deb') {
    const outDir = path.join(tmpDir, 'deb-root');
    fs.mkdirSync(outDir, { recursive: true });
    execFn('dpkg-deb', ['-x', pkgPath, outDir], {
      cwd: tmpDir,
      stdio: ['ignore', 'pipe', 'pipe'],
      timeout: 180000,
    });
    return outDir;
  }
  fs.chmodSync(pkgPath, 0o755);
  execFn(pkgPath, ['--appimage-extract'], {
    cwd: tmpDir,
    stdio: ['ignore', 'pipe', 'pipe'],
    timeout: 180000,
  });
  return path.join(tmpDir, 'squashfs-root');
}

function ensureRuntime(destPath = RUNTIME_PATH, opts = {}) {
  const validateFn = opts.validateRuntime || validateRuntime;
  const execFn = opts.execFileSync || execFileSync;
  const logFn = opts.log || console.log;
  const platform = opts.platform || process.platform;
  const sources = opts.sources || candidateSources(opts.env || process.env);

  if (validateFn(destPath)) {
    logFn(`[setup-runtime] cache hit: ${destPath}`);
    return destPath;
  }
  if (platform !== 'linux') {
    throw new Error(`setup-runtime requires linux (got ${platform})`);
  }

  const ymlCache = new Map();
  let lastErr = null;
  for (const src of sources) {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ting-rt-'));
    try {
      const ext = src.kind === 'deb' ? 'pkg.deb' : 'pkg.AppImage';
      const pkgPath = path.join(tmpDir, ext);
      logFn(`[setup-runtime] downloading (${src.kind}) ${src.url}`);
      execFn('curl', [
        '-fSL', '--retry', '3', '--retry-delay', '3',
        '-H', `Referer: ${REFERER}`,
        '-H', 'User-Agent: Mozilla/5.0',
        '-o', pkgPath,
        src.url,
      ], { stdio: ['ignore', 'pipe', 'pipe'], timeout: 300000 });

      let ymlEntry = null;
      if (src.ymlUrl) {
        if (!ymlCache.has(src.ymlUrl)) {
          ymlCache.set(src.ymlUrl, fetchLinuxYml(src.ymlUrl, execFn));
        }
        ymlEntry = findYmlEntry(ymlCache.get(src.ymlUrl), src.ymlFile);
      }
      const ver = verifyConditionalSha512(pkgPath, ymlEntry, logFn);
      if (!ver.ok) {
        throw new Error(`sha512 mismatch for ${src.ymlFile || src.url} (size ${ver.actualSize} B)`);
      }

      logFn(`[setup-runtime] extracting ${src.kind}...`);
      const extractRoot = extractPackage(pkgPath, src.kind, tmpDir, execFn);
      const nodeFiles = findNodeFiles(extractRoot).sort((a, b) => {
        const aHit = path.basename(a).toLowerCase() === 'addon.node' ? 0 : 1;
        const bHit = path.basename(b).toLowerCase() === 'addon.node' ? 0 : 1;
        return aHit - bHit || a.localeCompare(b);
      });
      const hit = nodeFiles.find((f) => validateFn(f));
      if (!hit) {
        throw new Error(`no valid runtime .node found among ${nodeFiles.length} candidates`);
      }

      fs.mkdirSync(path.dirname(destPath), { recursive: true });
      const tmpDest = `${destPath}.tmp.${process.pid}`;
      fs.copyFileSync(hit, tmpDest);
      if (!validateFn(tmpDest)) {
        try { fs.unlinkSync(tmpDest); } catch (_) { /* ignore */ }
        throw new Error('copied runtime failed pre-install verification');
      }
      fs.renameSync(tmpDest, destPath);
      const sz = fs.statSync(destPath).size;
      logFn(`[setup-runtime] installed ${destPath} (${sz} bytes)`);
      return destPath;
    } catch (e) {
      lastErr = e;
      logFn(`[setup-runtime] source failed (${src.url}): ${String(e.message || e).slice(0, 140)}`);
    } finally {
      try {
        rmDirSync(tmpDir);
      } catch (_) { /* ignore */ }
    }
  }
  throw lastErr || new Error('failed to provision runtime');
}

if (require.main === module) {
  try {
    ensureRuntime();
  } catch (e) {
    console.error('[setup-runtime] FATAL:', e.message || e);
    process.exit(1);
  }
}

module.exports = {
  RUNTIME_PATH,
  DEFAULT_SOURCES,
  DEFAULT_URLS,
  REFERER,
  isElf64,
  validateRuntime,
  findNodeFiles,
  detectKind,
  candidateSources,
  candidateUrls,
  parseLinuxYml,
  findYmlEntry,
  sha512Base64,
  verifyConditionalSha512,
  fetchLinuxYml,
  extractPackage,
  ensureRuntime,
};
