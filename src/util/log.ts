/* Minimal timestamped logger + a stage timer. */

function ts(): string {
  return new Date().toISOString().slice(11, 23);
}

export function log(...args: unknown[]): void {
  console.log(`[${ts()}]`, ...args);
}

export function warn(...args: unknown[]): void {
  console.warn(`[${ts()}] WARN`, ...args);
}

export function stage(name: string): () => void {
  const start = Date.now();
  log(`── ${name} ──`);
  return () => log(`   ✓ ${name} (${((Date.now() - start) / 1000).toFixed(1)}s)`);
}

/** Emits a heartbeat every `every` items so long loops show progress. */
export function progress(label: string, every = 50_000) {
  let n = 0;
  const start = Date.now();
  return {
    tick(step = 1) {
      n += step;
      if (n % every < step) {
        const rate = Math.round(n / ((Date.now() - start) / 1000));
        log(`   ${label}: ${n.toLocaleString()} (${rate.toLocaleString()}/s)`);
      }
    },
    done() {
      log(`   ${label}: ${n.toLocaleString()} total (${((Date.now() - start) / 1000).toFixed(1)}s)`);
      return n;
    },
  };
}
