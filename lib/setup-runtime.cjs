'use strict';
/* Runtime setup helper: ensures ~/.cache/ting-runtime/runtime.node (or $TING_RUNTIME)
 * is present and validated before running Linux signing jobs.
 * On cache hit, returns immediately (<1s). On miss, fetches official AppImage
 * (primary ting_en, fallback ting_es), extracts runtime.node, verifies ELF64 +
 * exported functions g/pwd, installs atomically, and cleans temporary files. */
const { execFileSync } = require('child_process');
const fs = require('fs');
const os = require('os');
const path = require('path');

const RUNTIME_PATH = process.env.TING_RUNTIME
  || path.join(os.homedir(), '.cache', 'ting-runtime', 'runtime.node');

const DEFAULT_URLS = [
  'https://static.frdic.com/pkg/ting_en/ting_en.AppImage?v=26.11.1',
  'https://static.frdic.com/pkg/ting_es/ting_es.AppImage?v=26.11.1',
];

const REFERER = 'https://dict.eudic.net/ting';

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

function candidateUrls() {
  return [process.env.TING_APPIMAGE_URL, ...DEFAULT_URLS].filter(Boolean);
}

function ensureRuntime(destPath = RUNTIME_PATH) {
  if (validateRuntime(destPath)) {
    console.log(`[setup-runtime] cache hit: ${destPath}`);
    return destPath;
  }
  if (process.platform !== 'linux') {
    throw new Error(`setup-runtime requires linux (got ${process.platform})`);
  }

  const urls = candidateUrls();
  let lastErr = null;
  for (const url of urls) {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ting-rt-'));
    try {
      const appImg = path.join(tmpDir, 'pkg.AppImage');
      console.log(`[setup-runtime] downloading ${url}`);
      execFileSync('curl', [
        '-fSL', '--retry', '3', '--retry-delay', '3',
        '-H', `Referer: ${REFERER}`,
        '-H', 'User-Agent: Mozilla/5.0',
        '-o', appImg,
        url,
      ], { stdio: ['ignore', 'pipe', 'pipe'], timeout: 300000 });
      fs.chmodSync(appImg, 0o755);

      console.log('[setup-runtime] extracting AppImage...');
      execFileSync(appImg, ['--appimage-extract'], {
        cwd: tmpDir,
        stdio: ['ignore', 'pipe', 'pipe'],
        timeout: 180000,
      });

      const sqRoot = path.join(tmpDir, 'squashfs-root');
      const nodeFiles = findNodeFiles(sqRoot);
      const hit = nodeFiles.find((f) => validateRuntime(f));
      if (!hit) {
        throw new Error(`no valid runtime .node found among ${nodeFiles.length} candidates`);
      }

      fs.mkdirSync(path.dirname(destPath), { recursive: true });
      const tmpDest = `${destPath}.tmp.${process.pid}`;
      fs.copyFileSync(hit, tmpDest);
      if (!validateRuntime(tmpDest)) {
        try { fs.unlinkSync(tmpDest); } catch (_) { /* ignore */ }
        throw new Error('copied runtime failed pre-install verification');
      }
      fs.renameSync(tmpDest, destPath);
      const sz = fs.statSync(destPath).size;
      console.log(`[setup-runtime] installed ${destPath} (${sz} bytes)`);
      return destPath;
    } catch (e) {
      lastErr = e;
      console.log(`[setup-runtime] source failed (${url}): ${String(e.message || e).slice(0, 140)}`);
    } finally {
      try {
        fs.rmSync(tmpDir, { recursive: true, force: true });
      } catch (_) { /* ignore */ }
    }
  }
  throw lastErr || new Error('failed to provision ting runtime');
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
  DEFAULT_URLS,
  REFERER,
  isElf64,
  validateRuntime,
  findNodeFiles,
  candidateUrls,
  ensureRuntime,
};
