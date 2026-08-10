import fs from 'node:fs';
import path from 'node:path';
import { Readable } from 'node:stream';
import { pipeline } from 'node:stream/promises';
import { CACHE_DIR } from '../config.js';
import { ensureDir, existsNonEmpty } from './fs.js';
import { log } from './log.js';

const UA = 'jpvocab-pipeline (+https://github.com/scriptin/jmdict-simplified)';

function ghHeaders(): Record<string, string> {
  const h: Record<string, string> = { 'User-Agent': UA, Accept: 'application/vnd.github+json' };
  if (process.env.GITHUB_TOKEN) h.Authorization = `Bearer ${process.env.GITHUB_TOKEN}`;
  return h;
}

/** Download `url` to CACHE_DIR/<name>, streaming to disk. Cached unless refresh. */
export async function download(url: string, name: string, refresh = false): Promise<string> {
  ensureDir(CACHE_DIR);
  const dest = path.join(CACHE_DIR, name);
  if (!refresh && existsNonEmpty(dest)) {
    log(`   cache hit: ${name}`);
    return dest;
  }
  log(`   downloading: ${name}`);
  const res = await fetch(url, { headers: { 'User-Agent': UA }, redirect: 'follow' });
  if (!res.ok || !res.body) throw new Error(`download failed ${res.status} ${res.statusText} for ${url}`);
  const tmp = dest + '.part';
  await pipeline(Readable.fromWeb(res.body as any), fs.createWriteStream(tmp));
  fs.renameSync(tmp, dest);
  return dest;
}

export async function ghJson<T = any>(apiUrl: string): Promise<T> {
  const res = await fetch(apiUrl, { headers: ghHeaders() });
  if (!res.ok) throw new Error(`github api ${res.status} for ${apiUrl}: ${await res.text()}`);
  return (await res.json()) as T;
}

export interface GhAsset {
  name: string;
  url: string;
}

/** Resolve the newest release of `repo` and return the first asset matching `re`. */
export async function ghLatestAsset(repo: string, re: RegExp): Promise<GhAsset & { tag: string; publishedAt: string }> {
  const rel = await ghJson<any>(`https://api.github.com/repos/${repo}/releases/latest`);
  const asset = (rel.assets ?? []).find((a: any) => re.test(a.name));
  if (!asset) {
    const names = (rel.assets ?? []).map((a: any) => a.name).join(', ');
    throw new Error(`no asset matching ${re} in ${repo}@${rel.tag_name}. Assets: ${names}`);
  }
  return { name: asset.name, url: asset.browser_download_url, tag: rel.tag_name, publishedAt: rel.published_at };
}

/** List a directory in a repo (default branch) and return the file matching `re`. */
export async function ghContentFile(repo: string, dir: string, re: RegExp): Promise<GhAsset> {
  const items = await ghJson<any[]>(`https://api.github.com/repos/${repo}/contents/${dir}`);
  const file = items.find((x) => x.type === 'file' && re.test(x.name));
  if (!file) {
    const names = items.map((x) => x.name).join(', ');
    throw new Error(`no file matching ${re} in ${repo}/${dir}. Files: ${names}`);
  }
  return { name: file.name, url: file.download_url };
}
