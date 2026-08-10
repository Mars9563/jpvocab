import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { CACHE_DIR } from '../config.js';
import { ensureDir, existsNonEmpty } from './fs.js';

/** Extract a .zip into destDir (created). Returns destDir. Uses system `unzip`. */
export function unzip(zipPath: string, destDir: string): string {
  ensureDir(destDir);
  execFileSync('unzip', ['-o', '-q', zipPath, '-d', destDir], { stdio: 'inherit' });
  return destDir;
}

/** List entry names inside a zip. */
export function listZip(zipPath: string): string[] {
  const out = execFileSync('unzip', ['-Z1', zipPath], { encoding: 'utf8' });
  return out.split('\n').map((s) => s.trim()).filter(Boolean);
}

/** Extract a .tar.bz2 into destDir. Uses system `tar` (auto-detects bzip2). */
export function untarBz2(tarBz2Path: string, destDir: string): string {
  ensureDir(destDir);
  execFileSync('tar', ['-xjf', tarBz2Path, '-C', destDir], { stdio: 'inherit' });
  return destDir;
}

/** Decompress a single .bz2 file to `outPath` (cached). Uses system `bzip2`. */
export function bunzip2(bz2Path: string, outName: string): string {
  const outPath = path.join(CACHE_DIR, outName);
  if (existsNonEmpty(outPath)) return outPath;
  const tmp = outPath + '.part';
  const data = execFileSync('bzip2', ['-dc', bz2Path], { maxBuffer: 1024 * 1024 * 1024 });
  fs.writeFileSync(tmp, data);
  fs.renameSync(tmp, outPath);
  return outPath;
}

/** Recursively collect files under `dir` whose basename matches `re`. */
export function findFiles(dir: string, re: RegExp): string[] {
  const out: string[] = [];
  for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, ent.name);
    if (ent.isDirectory()) out.push(...findFiles(p, re));
    else if (re.test(ent.name)) out.push(p);
  }
  return out;
}
