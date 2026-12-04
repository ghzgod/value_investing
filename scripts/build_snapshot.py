#!/usr/bin/env python3
"""Build the US-listed common-stock snapshot used by the site.

Stdlib only, no keys. Output (default data/us/):
  <A-Z>.json     shard per first letter: {"generated", "t": {SYM: {...}}}
  h/<SYM>.json   20y monthly closes for the backtest (best effort, time boxed)
  crypto.json    {"generated", "t": {COIN: {n, p, m, cs, lo, hi, ch, t}}} for COINS
  c/<COIN>.json  max-range monthly closes for each coin: {"d": [...], "c": [...]}
  meta.json      {"generated", "count", "crypto", "aaa": {"yieldPct", "asOf"}}

Symbols come from nasdaqtrader.com. Prices and fundamentals come from Yahoo's
batch quote endpoint (cookie + crumb handshake) and its quoteSummary endpoint
for growth rates.
"""
import argparse, threading, csv, http.cookiejar, io, json, os, re, subprocess, sys, tempfile, time
import urllib.request, urllib.error, urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Safari/605.1.15"
SEC_UA = "value_investing github.com/ghzgod/value_investing ghzgod@users.noreply.github.com"
LISTS = ("https://www.nasdaqtrader.com/dynamic/symdir/nasdaqlisted.txt",
         "https://www.nasdaqtrader.com/dynamic/symdir/otherlisted.txt")
NOT_COMMON = re.compile(r"warrant|\bright|\bunit|preferred|\bnotes?\b|debenture|subordinated|"
                        r"\bbond|\bfund\b|\btrust\b.*\bunits?\b|depositary shares? .*(preferred|%)|\d%|"
                        r"when issued|contingent value|acquisition corp.*(unit|warrant|right)", re.I)
COMMON = re.compile(r"common stock|ordinary shares?|common shares?|class [a-z]\b|american depositary|"
                    r"depositary shares|capital stock|shares of beneficial interest|\badr\b", re.I)

# Major coins offered next to the stocks. The browser reads coverage from crypto.json.
COINS = ["BTC", "ETH", "XRP", "BNB", "SOL", "DOGE", "ADA", "TRX", "LINK", "AVAX", "XLM", "SUI",
         "BCH", "HBAR", "LTC", "DOT", "SHIB", "TON", "PEPE", "UNI"]
# Yahoo files a few coins under a numbered symbol because the bare ticker is taken by another coin.
YSYM = {"SUI": "SUI20947-USD", "UNI": "UNI7083-USD", "PEPE": "PEPE24478-USD"}
ysym = lambda c: YSYM.get(c, c + "-USD")

jar = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
crumb = None


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def get(url, headers=None, retries=3, timeout=30):
    h = {"User-Agent": UA, "Accept": "*/*"}
    h.update(headers or {})
    for i in range(retries):
        try:
            with opener.open(urllib.request.Request(url, headers=h), timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code == 404 and "fc.yahoo.com" in url:
                return ""
            if e.code in (429, 502, 503, 504) and i < retries - 1:
                time.sleep(3 * (i + 1) ** 2)
                continue
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if i == retries - 1:
                raise
            time.sleep(2 * (i + 1))


COOKIES = os.path.join(tempfile.mkdtemp(), "yahoo.cookies")


LOCK = threading.Lock()


def ycurl(url, retries=3, timeout=30, save=False):
    """Yahoo answers urllib's TLS fingerprint with 429, so its requests go through curl."""
    for i in range(retries):
        p = subprocess.run(["curl", "-sS", "-m", str(timeout), "-b", COOKIES] + (["-c", COOKIES] if save else []) + [
                            "-A", UA, "-w", "\n%{http_code}", url],
                           capture_output=True, text=True)
        body, _, code = p.stdout.rpartition("\n")
        if code == "200" or (code == "404" and "fc.yahoo.com" in url):
            return body
        if code in ("429", "502", "503", "504", "000") and i < retries - 1:
            time.sleep(3 * (i + 1) ** 2)
            continue
        raise RuntimeError("HTTP %s for %s" % (code, url.split("?")[0]))


def plain_get(url):
    """No cookies, plain client id: nasdaqtrader's bot guard rejects browser-like sessions."""
    for i in range(4):
        req = urllib.request.Request(url, headers={"User-Agent": "curl/8.4.0"})
        with urllib.request.urlopen(req, timeout=60) as r:
            txt = r.read().decode("utf-8", "replace")
        if "|" in txt and "<html" not in txt[:50].lower():
            return txt
        time.sleep(5 * (i + 1))
    raise RuntimeError("symbol list unavailable: " + url)


def universe():
    out = {}
    for url in LISTS:
        txt = plain_get(url)
        rows = [r for r in txt.splitlines() if "|" in r and not r.startswith("File Creation")]
        head = rows[0].split("|")
        for r in rows[1:]:
            d = dict(zip(head, r.split("|")))
            sym = (d.get("Symbol") or d.get("ACT Symbol") or "").strip()
            name = (d.get("Security Name") or "").strip()
            if not sym or d.get("Test Issue") == "Y" or d.get("ETF") == "Y":
                continue
            if d.get("NextShares") == "Y" or "$" in sym or NOT_COMMON.search(name):
                continue
            if not COMMON.search(name) and not re.search(r"\b(inc|corp|ltd|plc|co|company|holdings|group)\b", name, re.I):
                continue
            out[sym.replace(".", "-")] = name
    return out


def handshake():
    global crumb
    last = None
    for i in range(6):
        host = "query1" if i % 2 == 0 else "query2"
        try:
            ycurl("https://fc.yahoo.com", retries=1, save=True)
            c = ycurl("https://%s.finance.yahoo.com/v1/test/getcrumb" % host, retries=1, save=True).strip()
            if c and "<" not in c and " " not in c:
                crumb = c
                return
            last = c[:60]
        except Exception as e:
            last = str(e)
        log("crumb attempt", i, "failed:", last)
        time.sleep(20 * (i + 1))
    raise RuntimeError("no crumb: " + str(last))


def num(v, nd=4):
    return round(v, nd) if isinstance(v, (int, float)) and v == v and abs(v) != float("inf") else None


def quote_batch(syms):
    url = ("https://query1.finance.yahoo.com/v7/finance/quote?symbols=" +
           urllib.parse.quote(",".join(syms)) + "&crumb=" + urllib.parse.quote(crumb))
    res = json.loads(ycurl(url))["quoteResponse"]["result"]
    out = {}
    for q in res:
        if q.get("quoteType") not in ("EQUITY", None):
            continue
        p = q.get("regularMarketPrice")
        if p is None:
            continue
        out[q["symbol"]] = {
            "n": q.get("longName") or q.get("shortName"),
            "p": num(p, 4),
            "e": num(q.get("epsTrailingTwelveMonths")),
            "f": num(q.get("epsForward")),
            "m": q.get("marketCap"),
            "pe": num(q.get("trailingPE"), 2),
            "pb": num(q.get("priceToBook"), 3),
            "b": num(q.get("bookValue"), 3),
            "x": q.get("fullExchangeName"),
            "t": q.get("regularMarketTime"),
        }
    return out


def sig(v, n=6):
    if not isinstance(v, (int, float)) or isinstance(v, bool) or v != v or abs(v) == float("inf"):
        return None
    return float(f"{v:.{n}g}")


def crypto_quotes():
    back = {ysym(c): c for c in COINS}
    syms = list(back)
    url = ("https://query1.finance.yahoo.com/v7/finance/quote?symbols=" +
           urllib.parse.quote(",".join(syms)) + "&crumb=" + urllib.parse.quote(crumb))
    res = json.loads(ycurl(url))["quoteResponse"]["result"]
    out = {}
    for q in res:
        if q.get("quoteType") != "CRYPTOCURRENCY" or q.get("regularMarketPrice") is None:
            continue
        name = q.get("shortName") or q.get("longName") or ""
        if name.endswith(" USD"):
            name = name[:-4]
        rec = {"n": name or None,
               "p": sig(q["regularMarketPrice"]),
               "m": q.get("marketCap"),
               "cs": q.get("circulatingSupply"),
               "lo": sig(q.get("fiftyTwoWeekLow")),
               "hi": sig(q.get("fiftyTwoWeekHigh")),
               "ch": num(q.get("regularMarketChangePercent"), 2),
               "t": q.get("regularMarketTime")}
        coin = back.get(q["symbol"])
        if coin:
            out[coin] = {k: v for k, v in rec.items() if v is not None}
    return out


FAILS = {"growth": 0}


def growth(sym):
    r = None
    for attempt in range(3):
        url = ("https://query1.finance.yahoo.com/v10/finance/quoteSummary/" + urllib.parse.quote(sym) +
               "?modules=financialData,assetProfile&crumb=" + urllib.parse.quote(crumb))
        used = crumb
        try:
            r = json.loads(ycurl(url, retries=2, timeout=20))["quoteSummary"]["result"][0]
            break
        except Exception as e:
            if "401" in str(e) and attempt < 2:
                with LOCK:
                    if crumb == used:  # nobody refreshed it yet
                        FAILS["rehandshake"] = FAILS.get("rehandshake", 0) + 1
                        try:
                            handshake()
                        except Exception as he:
                            log("re-handshake failed", he)
                continue
            FAILS["growth"] += 1
            if FAILS["growth"] <= 5:
                log("growth error", sym, str(e)[:120])
            return sym, None
    if r is None:
        FAILS["growth"] += 1
        return sym, None
    fd = r.get("financialData") or {}
    raw = lambda k: (fd.get(k) or {}).get("raw")
    return sym, {"g": num(raw("earningsGrowth")), "r": num(raw("revenueGrowth")),
                 "s": (r.get("assetProfile") or {}).get("sector")}


def history(sym, rng="20y", rnd=lambda c: round(c, 2), ysym=None):
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/" + urllib.parse.quote(ysym or sym) +
           "?range=" + rng + "&interval=1mo")
    try:
        r = json.loads(ycurl(url, retries=2, timeout=20))["chart"]["result"][0]
    except Exception:
        return sym, None
    ts = r.get("timestamp") or []
    cl = (r.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
    pts = [(datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d"), rnd(c))
           for t, c in zip(ts, cl) if c is not None and c > 0]
    return sym, ([[d, c] for d, c in pts] if len(pts) >= 2 else None)


def aaa_yield():
    try:
        txt = get("https://fred.stlouisfed.org/graph/fredgraph.csv?id=DAAA", retries=3, timeout=90)
        for date, val in reversed(list(csv.reader(io.StringIO(txt)))[1:]):
            try:
                y = float(val)
            except ValueError:
                continue
            if y > 0:
                return {"yieldPct": y, "asOf": date}
    except Exception as e:
        log("AAA yield unavailable:", e)
    return None


def sp500_file(data, generated, repo_list):
    """Rebuild the S&P 500 screener file from the fresh snapshot.

    Membership and names come from the committed list; prices and fundamentals
    come from today's shards. A name missing from today's data keeps its old
    record, so the file never loses a row.
    """
    out, fresh = [], 0
    for old in repo_list:
        d = data.get(old["ticker"].replace(".", "-"))
        if not d or d.get("p") is None:
            out.append(old)
            continue
        fresh += 1
        rec = dict(old)
        rec.update({"price": d["p"], "eps": d.get("e"), "forwardEps": d.get("f"),
                    "marketCap": d.get("m"), "pe": d.get("pe"), "pb": d.get("pb"),
                    "bookValue": d.get("b", old.get("bookValue"))})
        if d.get("g") is not None:
            rec["growth"] = d["g"]
        if d.get("r") is not None:
            rec["revGrowth"] = d["r"]
        out.append(rec)
    log("sp500 refreshed:", fresh, "of", len(out))
    return {"generated": generated, "source": "scheduled snapshot", "count": len(out), "constituents": out}


def write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(obj, f, separators=(",", ":"), sort_keys=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data/us")
    ap.add_argument("--only", help="comma list of symbols (smoke test)")
    ap.add_argument("--growth-budget", type=int, default=1800, help="seconds")
    ap.add_argument("--history-budget", type=int, default=1500, help="seconds")
    ap.add_argument("--workers", type=int, default=2)
    a = ap.parse_args()

    uni = universe()
    if a.only:
        want = [s.strip().upper().replace(".", "-") for s in a.only.split(",")]
        uni = {s: uni.get(s, s) for s in want}
    log("universe:", len(uni))
    handshake()

    data = {}
    syms = sorted(uni)
    for i in range(0, len(syms), 100):
        try:
            data.update(quote_batch(syms[i:i + 100]))
        except Exception as e:
            log("quote batch failed", i, e)
            time.sleep(5)
        time.sleep(0.4)
    for s in data:
        if not data[s]["n"]:
            data[s]["n"] = uni.get(s)
    log("quoted:", len(data))
    if len(data) < (1 if a.only else 1000):
        sys.exit("too few quotes, refusing to publish")

    by_cap = sorted(data, key=lambda s: -(data[s]["m"] or 0))

    def staged(fn, items, budget, label):
        t0, n = time.time(), 0
        with ThreadPoolExecutor(a.workers) as ex:
            for i in range(0, len(items), 40):
                if time.time() - t0 > budget:
                    log(label, "budget reached at", i)
                    break
                for res in ex.map(fn, items[i:i + 40]):
                    n += 1
                    yield res
                time.sleep(0.3)
        log(label, "done:", n)

    for s, g in staged(growth, by_cap, a.growth_budget, "growth"):
        if g:
            for k, v in g.items():
                if v is not None:
                    data[s][k] = v

    log("growth failures:", FAILS["growth"], "re-handshakes:", FAILS.get("rehandshake", 0))
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    shards = {}
    for s, d in data.items():
        d = {k: v for k, v in d.items() if v is not None}
        shards.setdefault(s[0] if s[0].isalpha() else "_", {})[s] = d
    for letter, t in shards.items():
        write(os.path.join(a.out, letter + ".json"), {"generated": generated, "t": t})

    repo_sp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "sp500.json")
    try:
        with open(repo_sp) as f:
            base = json.load(f)["constituents"]
        write(os.path.join(a.out, "sp500.json"), sp500_file(data, generated, base))
    except FileNotFoundError:
        log("no data/sp500.json, skipping S&P 500 file")

    ncrypto = 0
    try:
        coins = crypto_quotes()
        write(os.path.join(a.out, "crypto.json"), {"generated": generated, "t": coins})
        ncrypto = len(coins)
        for c in sorted(coins):
            _, h = history(c, "max", lambda v: sig(v, 6), ysym(c))
            if h:
                write(os.path.join(a.out, "c", c + ".json"), {"d": [d for d, _ in h], "c": [v for _, v in h]})
            time.sleep(0.3)
        log("crypto:", ncrypto)
    except Exception as e:
        log("crypto step failed:", e)

    nh = 0
    for s, h in staged(history, by_cap, a.history_budget, "history"):
        if h:
            write(os.path.join(a.out, "h", s + ".json"), {"d": [d for d, _ in h], "c": [c for _, c in h]})
            nh += 1
    meta = {"generated": generated, "count": len(data), "history": nh, "crypto": ncrypto, "aaa": aaa_yield()}
    write(os.path.join(a.out, "meta.json"), meta)
    log("wrote", meta)


if __name__ == "__main__":
    main()
