// data.js – data layer. GitHub Pages is static, and no public CORS relay for
// Yahoo Finance works from a browser any more, so quotes and fundamentals are
// built server-side by a scheduled workflow (scripts/build_snapshot.py) into
// small static JSON shards: data/us/<first letter>.json holds every US-listed
// common stock starting with that letter; data/us/h/<TICKER>.json holds monthly
// closes for the backtest. The S&P 500 file (data/sp500.json) still powers the
// screener and is the fallback when the wider shards are unavailable.

import { bookPerShare } from './finance.js?v=__BUILD__';

// Only A–Z, dot and dash; 1–7 chars. Blocks anything that could poison a URL.
export function sanitizeTicker(raw) {
  const t = String(raw || '').trim().toUpperCase();
  return /^[A-Z][A-Z.\-]{0,6}$/.test(t) ? t : null;
}

// Share-class tickers are stored with a dash (BRK-B); accept BRK.B too.
const keyOf = (ticker) => ticker.replace(/\./g, '-');

async function fetchJson(url, timeout = 8000) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeout);
  try {
    // no-cache: always revalidate, so a returning visitor gets the newest snapshot.
    const res = await fetch(url, { signal: ctrl.signal, cache: 'no-cache' });
    if (res.status === 404) return null;
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return await res.json();
  } finally {
    clearTimeout(timer);
  }
}

const _shards = new Map();
function loadShard(letter) {
  if (!_shards.has(letter)) {
    const p = fetchJson(`data/us/${letter}.json`).catch((err) => { _shards.delete(letter); throw err; });
    _shards.set(letter, p);
  }
  return _shards.get(letter);
}

let _metaPromise;
export function loadMeta() {
  if (!_metaPromise) _metaPromise = fetchJson('data/us/meta.json').catch(() => null);
  return _metaPromise;
}

// Look a ticker up in the workflow-built snapshot.
// Resolves { rec, generated } (rec null when the ticker isn't listed) or
// { rec: null, generated: null, unavailable: true } when the shard can't be read.
export async function lookupQuote(ticker) {
  try {
    const shard = await loadShard(keyOf(ticker)[0]);
    if (!shard) {
      const m = await loadMeta();
      return m ? { rec: null, generated: m.generated } : { rec: null, generated: null, unavailable: true };
    }
    const rec = shard.t?.[keyOf(ticker)] || null;
    return { rec, generated: shard.generated };
  } catch (_) {
    return { rec: null, generated: null, unavailable: true };
  }
}

// Monthly closes for the backtest, or [] when none were captured.
export async function fetchHistory(ticker) {
  try {
    const h = await fetchJson(`data/us/h/${encodeURIComponent(keyOf(ticker))}.json`);
    if (!h?.d || !h?.c) return [];
    return h.d.map((date, i) => ({ date, close: h.c[i] }));
  } catch (_) {
    return [];
  }
}

let _cryptoPromise;
function loadCrypto() {
  if (!_cryptoPromise) _cryptoPromise = fetchJson('data/us/crypto.json').catch(() => null);
  return _cryptoPromise;
}

// Look a coin up in the snapshot's crypto file. Resolves { rec, generated, count }
// (rec null when the coin isn't covered) or { rec: null, generated: null, unavailable: true }.
export async function lookupCrypto(sym) {
  const file = await loadCrypto();
  if (!file?.t) return { rec: null, generated: null, unavailable: true };
  return { rec: file.t[sym] || null, generated: file.generated, count: Object.keys(file.t).length };
}

// Monthly closes for a coin, or [] when none were captured.
export async function fetchCryptoHistory(sym) {
  try {
    const h = await fetchJson(`data/us/c/${encodeURIComponent(sym)}.json`);
    if (!h?.d || !h?.c) return [];
    return h.d.map((date, i) => ({ date, close: h.c[i] }));
  } catch (_) {
    return [];
  }
}

const EMPTY_FUND = { source: 'none', name: null, sector: null, eps: null, forwardEps: null,
  earningsGrowth: null, growth: null, revGrowth: null, marketCap: null, pe: null, pb: null, bookValue: null };

// Fundamentals from a snapshot record; missing growth/sector is filled from the
// S&P 500 file when that company is in it.
export function fundamentalsFrom(rec, sp) {
  if (!rec) return { ...EMPTY_FUND };
  return {
    source: 'snapshot',
    name: rec.n ?? sp?.name ?? null,
    sector: rec.s ?? sp?.sector ?? null,
    eps: rec.e ?? null,
    forwardEps: rec.f ?? null,
    earningsGrowth: rec.g ?? sp?.growth ?? null,
    growth: rec.g ?? sp?.growth ?? null,
    revGrowth: rec.r ?? sp?.revGrowth ?? null,
    marketCap: rec.m ?? null,
    pe: rec.pe ?? null,
    pb: rec.pb ?? null,
    bookValue: bookPerShare({ bookValue: rec.b, price: rec.p, pb: rec.pb }) ?? sp?.bookValue ?? null,
  };
}

// Moody's Seasoned Aaa corporate-bond yield (FRED series DAAA), the real "Y" in
// Graham's formula. The workflow reads it from FRED and stores it in
// data/us/meta.json; a static value stands in if that file is unavailable.
// Returns { yieldPct, asOf, source } – `asOf` is the FRED observation date, or
// null on fallback. The UI keys off these field names.
const AAA_FALLBACK = 5.7;
let _aaaPromise;
export function fetchAAAYield() {
  if (_aaaPromise) return _aaaPromise;
  _aaaPromise = loadMeta().then((m) => {
    const y = m?.aaa?.yieldPct;
    return isFinite(y) && y > 0
      ? { yieldPct: y, asOf: m.aaa.asOf, source: 'live' }
      : { yieldPct: AAA_FALLBACK, asOf: null, source: 'fallback' };
  });
  return _aaaPromise;
}

// Back-compat alias in case any caller uses the lowercase spelling.
export { fetchAAAYield as fetchAaaYield };

// Load the locally generated S&P 500 snapshot (name/sector/EPS/growth/price).
let _snapshotPromise;
export function loadSnapshot() {
  if (_snapshotPromise) return _snapshotPromise;
  // The workflow rebuilds the S&P 500 file from the fresh US snapshot; the
  // copy committed in the repo is the fallback.
  const read = (url) => fetch(url, { cache: 'no-cache' }).then((r) => (r.ok ? r.json() : Promise.reject(new Error('snapshot missing'))));
  _snapshotPromise = read('data/us/sp500.json')
    .catch(() => read('data/sp500.json'))
    .then((snap) => {
      const list = snap.constituents || [];
      const byTicker = new Map(list.map((c) => [c.ticker, c]));
      return { ...snap, list, byTicker };
    })
    .catch(() => null);
  return _snapshotPromise;
}
