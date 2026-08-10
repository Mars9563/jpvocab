import fs from 'node:fs';
import path from 'node:path';

export function ensureDir(dir: string): string {
  fs.mkdirSync(dir, { recursive: true });
  return dir;
}

export function exists(p: string): boolean {
  return fs.existsSync(p);
}

/** True if a file exists and is non-empty (a 0-byte file means a broken download). */
export function existsNonEmpty(p: string): boolean {
  try {
    return fs.statSync(p).size > 0;
  } catch {
    return false;
  }
}

export function readText(p: string): string {
  return fs.readFileSync(p, 'utf8');
}

export function writeJson(p: string, obj: unknown): void {
  ensureDir(path.dirname(p));
  fs.writeFileSync(p, JSON.stringify(obj, null, 2));
}

/** Reads a text file line by line via a streaming reader (for large TSVs). */
export async function* readLines(p: string): AsyncGenerator<string> {
  const rl = (await import('node:readline')).createInterface({
    input: fs.createReadStream(p, { encoding: 'utf8' }),
    crlfDelay: Infinity,
  });
  for await (const line of rl) yield line;
}
