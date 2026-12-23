"""
Portfolio Compass — local data server
=====================================
Provides live benchmark + fund data to the Portfolio Compass dashboard's
second tab. Runs entirely on your machine. Nothing is sent anywhere except
the read-only public requests this server makes to Yahoo Finance / AMFI.

WHY THIS EXISTS
---------------
A local HTML file cannot fetch market data directly (browser CORS security).
This tiny server sits alongside the dashboard: the dashboard calls
http://127.0.0.1:5057/... and this server does the fetching (no browser
sandbox applies to a Python process).

SETUP (one time)
----------------
    pip install flask flask-cors yfinance requests

    # OPTIONAL — only if you want gold/silver scraped from AuraGold exactly:
    pip install playwright
    playwright install chromium

    Without playwright, gold/silver still refresh from a free spot source
    (GC=F/SI=F futures converted to INR/gram) — very close to AuraGold's rate.

RUN
---
    python compass_server.py

Then open Portfolio Compass in your browser. Tab 2 detects the server
automatically. Close the terminal to stop it.

If the server is NOT running, the dashboard still works — tab 2 simply
shows a "start the server" note and any manual benchmark numbers you set.
"""

from flask import Flask, jsonify, request
from flask_cors import CORS
import datetime as dt

app = Flask(__name__)
# Allow the dashboard (opened as a local file, origin "null", or localhost) to call us.
CORS(app, resources={r"/*": {"origins": "*"}})

# ---- optional deps, imported lazily so the server still starts if one is missing ----
def _yf():
    import yfinance as yf
    return yf

import requests
import re

# Category → Yahoo Finance index ticker.
# These are the broad NSE indices that correspond to fund categories.
CATEGORY_INDEX = {
    "Large Cap":  "^NSEI",          # NIFTY 50
    "Nifty 50":   "^NSEI",
    "Mid Cap":    "^NSEMDCP50",     # NIFTY Midcap 50
    "Small Cap":  "^NSESMCP50",     # NIFTY Smallcap 50 (falls back below if unavailable)
    "Flexi Cap":  "^CRSLDX",        # NIFTY 500 (broad proxy for flexi/multi)
    "Multi Cap":  "^CRSLDX",        # NIFTY 500
    "Large & Mid":"^NSEI",
    "International":"^GSPC",         # S&P 500 as a rough global proxy
    "ELSS":       "^NSEI",
}

DEFAULT_BENCHMARK = "^NSEI"


def _close_series(data):
    """Extract a clean 1-D Close price Series regardless of yfinance version.
    Modern yfinance returns a MultiIndex column frame for a single ticker, so
    data['Close'] can be a DataFrame — take its first column in that case."""
    if data is None or len(data) == 0:
        return None
    c = data["Close"]
    if hasattr(c, "columns"):      # DataFrame (MultiIndex or multi-col) → first column
        c = c.iloc[:, 0]
    return c.dropna()


# ---------------------------------------------------------------------
#  Stooq — a SECOND, independent price source for indices.
#  Yahoo is unreliable for several NSE sectoral indices (AUTO, PHARMA,
#  FMCG frequently return empty under every alias, while BANK/IT work).
#  Stooq serves the same indices as plain CSV, is not rate-limited, and
#  fills exactly those gaps. We map each yfinance index symbol to its
#  stooq symbol and, when Yahoo comes back blank, pull the series here.
# ---------------------------------------------------------------------
YF_TO_STOOQ = {
    "^NSEI": "^nsei", "^NSEBANK": "^cnxbn", "^CNXIT": "^cnxit",
    "^CNXAUTO": "^cnxauto", "^CNXPHARMA": "^cnxpharma", "^CNXFMCG": "^cnxfmcg",
    "^CNXENERGY": "^cnxenergy", "^CNXMETAL": "^cnxmetal", "^CNXREALTY": "^cnxrealty",
    "^CRSLDX": "^crsldx", "^NSEMDCP50": "^nsemcp50",
    # thematic — stooq's symbols for these are best-effort; if they don't
    # resolve, the P/E still shows from NSE and returns simply read "—".
    "^NIFTYDEF": "^niftydef", "^NIFTYTRANSLOG": "^niftytranslog",
}
_STOOQ_CACHE = {}  # yf_ticker -> (time, pandas.Series)

def _stooq_close(yf_ticker, days=1100):
    """Daily Close series for an index from stooq.com. Cached 6h. Returns a
    pandas Series indexed by Timestamp (oldest→newest), or None."""
    sym = YF_TO_STOOQ.get(yf_ticker)
    if not sym:
        return None
    hit = _STOOQ_CACHE.get(yf_ticker)
    if hit and (dt.datetime.now() - hit[0]).total_seconds() < 6 * 3600:
        return hit[1]
    try:
        import pandas as pd, io
        start = (dt.date.today() - dt.timedelta(days=days)).strftime("%Y%m%d")
        end = dt.date.today().strftime("%Y%m%d")
        # stooq daily CSV endpoint: d1=start d2=end i=d (daily)
        url = "https://stooq.com/q/d/l/?s={}&d1={}&d2={}&i=d".format(sym, start, end)
        r = requests.get(url, timeout=12, headers={"User-Agent": "Mozilla/5.0"})
        txt = r.text.strip()
        if not txt or txt.lower().startswith("<") or "Date,Open" not in txt:
            return None
        df = pd.read_csv(io.StringIO(txt))
        if "Close" not in df.columns or "Date" not in df.columns or len(df) < 5:
            return None
        df["Date"] = pd.to_datetime(df["Date"])
        s = df.set_index("Date")["Close"].dropna()
        if len(s) < 5:
            return None
        _STOOQ_CACHE[yf_ticker] = (dt.datetime.now(), s)
        return s
    except Exception:
        return None


def _period_return(ticker: str, start: str):
    """Return % change of `ticker` from `start` date to latest close."""
    yf = _yf()
    try:
        data = yf.download(ticker, start=start, progress=False, auto_adjust=True)
        close = _close_series(data)
        if close is None or len(close) < 2:
            return None
        first = float(close.iloc[0])
        last = float(close.iloc[-1])
        if first == 0:
            return None
        return {
            "ticker": ticker,
            "start_price": round(first, 2),
            "latest_price": round(last, 2),
            "return_pct": round((last - first) / first * 100, 2),
            "start": start,
            "as_of": dt.date.today().isoformat(),
        }
    except Exception as e:
        return {"error": str(e)[:200], "ticker": ticker}


@app.route("/health")
def health():
    return jsonify({"ok": True, "service": "portfolio-compass", "time": dt.datetime.now().isoformat()})


@app.route("/index_series")
def index_series():
    """
    /index_series?symbol=^NSEI&from=2024-04-01
    Returns a date->close map so the dashboard can value each transaction's
    amount as if invested in the index on that date (timing-matched sim).
    """
    symbol = request.args.get("symbol", DEFAULT_BENCHMARK)
    start = request.args.get("from") or (dt.date.today() - dt.timedelta(days=365*3)).isoformat()
    yf = _yf()
    try:
        data = yf.download(symbol, start=start, progress=False, auto_adjust=True)
        close = _close_series(data)
        if close is None or len(close) == 0:
            return jsonify({"error": "no data", "symbol": symbol}), 404
        series = {d.strftime("%Y-%m-%d"): round(float(v), 2) for d, v in close.items()}
        return jsonify({"symbol": symbol, "from": start,
                        "latest": round(float(close.iloc[-1]), 2),
                        "series": series, "as_of": dt.date.today().isoformat()})
    except Exception as e:
        return jsonify({"error": str(e)[:200], "symbol": symbol}), 502


@app.route("/benchmark")
def benchmark():
    """
    /benchmark?symbol=^NSEI&from=2024-01-01
    Returns the index's return over the period since `from`.
    """
    symbol = request.args.get("symbol", DEFAULT_BENCHMARK)
    start = request.args.get("from") or (dt.date.today() - dt.timedelta(days=365)).isoformat()
    res = _period_return(symbol, start)
    if res is None:
        return jsonify({"error": "no data", "ticker": symbol}), 404
    return jsonify(res)


@app.route("/category/<path:category>")
def category(category):
    """
    /category/Small Cap?from=2024-01-01
    Maps a fund category to its index and returns the index's period return.
    """
    start = request.args.get("from") or (dt.date.today() - dt.timedelta(days=365)).isoformat()
    ticker = CATEGORY_INDEX.get(category, DEFAULT_BENCHMARK)
    res = _period_return(ticker, start)
    # small-cap ticker sometimes varies; try a fallback
    if (res is None or res.get("error")) and category == "Small Cap":
        res = _period_return("^CNXSC", start)
    if res is None:
        return jsonify({"error": "no data", "category": category, "ticker": ticker}), 404
    res["category"] = category
    return jsonify(res)


@app.route("/categories")
def categories():
    """Return period returns for ALL category indices at once (for the rebalance view)."""
    start = request.args.get("from") or (dt.date.today() - dt.timedelta(days=365)).isoformat()
    out = {}
    seen = {}
    for cat, tk in CATEGORY_INDEX.items():
        if tk in seen:
            out[cat] = dict(seen[tk], category=cat)
            continue
        r = _period_return(tk, start)
        if r:
            r["category"] = cat
            seen[tk] = r
        out[cat] = r
    return jsonify({"from": start, "as_of": dt.date.today().isoformat(), "categories": out})


# ---- Mutual fund NAV history via AMFI (free, official) ----
_AMFI_CACHE = {"date": None, "map": None, "name_index": None}

def _norm_fund_name(s):
    """Normalise a fund name so Groww's spelling matches AMFI's.
    Lowercase, drop punctuation, and collapse the many ways 'Direct Growth'
    is written ('- Direct Plan - Growth Option' etc.) to bare tokens."""
    s = (s or "").lower()
    # unify plan/option wording before stripping punctuation
    s = s.replace("growth option", "growth").replace("payout", "")
    s = re.sub(r"[^a-z0-9]+", " ", s)       # punctuation -> space
    # drop filler words that AMFI includes but Groww often omits (and vice-versa)
    drop = {"fund", "plan", "option", "the", "scheme", "nav"}
    toks = [t for t in s.split() if t and t not in drop]
    return " ".join(toks)

def _load_amfi():
    """Download AMFI's full NAV file once per day; parse scheme_code -> (name, nav),
    and build a normalised-name index so funds can be matched by name when the
    caller has no AMFI code (Groww's MF export omits the code)."""
    today = dt.date.today().isoformat()
    if _AMFI_CACHE["date"] == today and _AMFI_CACHE["map"]:
        return _AMFI_CACHE["map"]
    url = "https://www.amfiindia.com/spages/NAVAll.txt"
    r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=20)
    r.raise_for_status()
    m = {}
    name_index = {}
    for line in r.text.splitlines():
        parts = line.split(";")
        if len(parts) >= 5 and parts[0].strip().isdigit():
            code = parts[0].strip()
            name = parts[3].strip()
            nav = parts[4].strip()
            try:
                rec = {"name": name, "nav": float(nav)}
            except ValueError:
                continue
            m[code] = rec
            key = _norm_fund_name(name)
            if key:
                # keep the first; AMFI lists direct & regular — prefer 'direct'
                if key not in name_index or "direct" in key:
                    name_index[key] = {"code": code, **rec}
    _AMFI_CACHE.update(date=today, map=m, name_index=name_index)
    return m

def _mf_by_name(query):
    """Resolve a fund NAV by (fuzzy) name. Returns {code,name,nav} or None."""
    _load_amfi()
    idx = _AMFI_CACHE.get("name_index") or {}
    key = _norm_fund_name(query)
    if not key:
        return None
    # 1) exact normalised match
    if key in idx:
        return idx[key]
    # 2) token-subset match: every token of the query appears in a candidate
    q_tokens = set(key.split())
    best = None; best_score = 0
    for cand_key, rec in idx.items():
        c_tokens = set(cand_key.split())
        if not q_tokens:
            break
        overlap = len(q_tokens & c_tokens)
        # require the query to be essentially contained in the candidate
        if overlap >= max(1, len(q_tokens) - 1):
            # score favours the closest-length candidate that is 'direct'
            score = overlap - abs(len(c_tokens) - len(q_tokens)) * 0.5
            if "direct" in cand_key and "direct" in key:
                score += 0.5
            if score > best_score:
                best_score = score; best = rec
    return best


@app.route("/mf/<scheme_code>")
def mf(scheme_code):
    """Current NAV for an AMFI scheme code."""
    try:
        m = _load_amfi()
    except Exception as e:
        return jsonify({"error": "AMFI fetch failed: " + str(e)[:150]}), 502
    rec = m.get(str(scheme_code).strip())
    if not rec:
        return jsonify({"error": "scheme not found", "code": scheme_code}), 404
    return jsonify({"code": scheme_code, **rec, "as_of": dt.date.today().isoformat()})


@app.route("/mf_by_name")
def mf_by_name():
    """Current NAV for a fund matched by NAME (for Groww imports with no AMFI code).
    Usage: /mf_by_name?name=Parag%20Parikh%20Flexi%20Cap%20Fund%20Direct%20Growth"""
    name = request.args.get("name", "").strip()
    if not name:
        return jsonify({"error": "missing name"}), 400
    try:
        rec = _mf_by_name(name)
    except Exception as e:
        return jsonify({"error": "AMFI fetch failed: " + str(e)[:150]}), 502
    if not rec:
        return jsonify({"error": "fund not found", "query": name}), 404
    return jsonify({**rec, "query": name, "as_of": dt.date.today().isoformat()})


# ---- Live stock / ETF price via yfinance ----
def _last_price(symbol: str):
    yf = _yf()
    # history() is the most reliable across yfinance versions; fast_info is a fallback.
    try:
        t = yf.Ticker(symbol)
        try:
            hist = t.history(period="5d", auto_adjust=False)
            if hist is not None and len(hist):
                s = hist["Close"].dropna()
                if len(s):
                    px = float(s.iloc[-1])
                    if px == px and px > 0:
                        return round(px, 4)
        except Exception:
            pass
        try:
            px = float(t.fast_info["last_price"])
            if px == px and px > 0:
                return round(px, 4)
        except Exception:
            pass
    except Exception:
        pass
    return None


@app.route("/stock")
def stock():
    """/stock?symbol=RELIANCE.NS  → latest price in INR. Tries .NS then .BO."""
    symbol = request.args.get("symbol", "").strip()
    if not symbol:
        return jsonify({"error": "no symbol"}), 400
    tried = [symbol]
    px = _last_price(symbol)
    if px is None and symbol.endswith(".NS"):
        alt = symbol[:-3] + ".BO"
        tried.append(alt)
        px = _last_price(alt)
    if px is None:
        return jsonify({"error": "no price", "symbol": symbol, "tried": tried}), 404
    return jsonify({"symbol": symbol, "price": px, "as_of": dt.date.today().isoformat()})


# ---- Live crypto via CoinGecko (server-side, no CORS issue) ----
CRYPTO_MAP = {"btc": "bitcoin", "eth": "ethereum", "sol": "solana", "doge": "dogecoin",
              "xrp": "ripple", "ada": "cardano", "matic": "matic-network", "bnb": "binancecoin",
              "usdt": "tether", "usdc": "usd-coin"}

@app.route("/crypto")
def crypto():
    """/crypto?symbol=BTC-INR  → latest INR price."""
    symbol = request.args.get("symbol", "").strip()
    coin = symbol.split("-")[0].lower()
    cid = CRYPTO_MAP.get(coin, coin)
    try:
        r = requests.get(f"https://api.coingecko.com/api/v3/simple/price?ids={cid}&vs_currencies=inr", timeout=10)
        j = r.json()
        if cid in j and "inr" in j[cid]:
            return jsonify({"symbol": symbol, "price": j[cid]["inr"], "as_of": dt.date.today().isoformat()})
    except Exception as e:
        return jsonify({"error": str(e)[:150], "symbol": symbol}), 502
    return jsonify({"error": "no price", "symbol": symbol}), 404


# ---- Live gold / silver per gram in INR ----
# Primary: scrape AuraGold (exact rate the user buys at) via headless browser.
# Fallback: free spot metal source converted to INR/gram.
_METAL_CACHE = {"time": None, "gold": None, "silver": None}

def _auragold_prices():
    """Try to read AuraGold's live 24K gold + silver per-gram price (JS-rendered)."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        return None  # playwright not installed
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto("https://auragold.in/", wait_until="networkidle", timeout=25000)
            page.wait_for_timeout(2500)
            text = page.content()
            browser.close()
        import re
        # look for "₹15641.75/gm" style patterns near gold/silver
        gold = silver = None
        gm = re.findall(r'Gold Price[^₹]*₹\s*([\d,]+\.?\d*)', text, re.I)
        sm = re.findall(r'Silver Price[^₹]*₹\s*([\d,]+\.?\d*)', text, re.I)
        if gm: gold = float(gm[0].replace(",", ""))
        if sm: silver = float(sm[0].replace(",", ""))
        if gold or silver:
            return {"gold": gold, "silver": silver, "source": "auragold"}
    except Exception:
        return None
    return None

def _spot_metals():
    """Fallback: free spot gold/silver (USD/oz) → INR/gram. Uses no-key sources."""
    try:
        # gold-price-api style public JSON (XAU/USD). Try a couple of no-key endpoints.
        usd_per_oz = {}
        for metal, url in [
            ("gold", "https://raw.githubusercontent.com/alphaitas/gold-price-api/main/ironstone/api-price-gold-v1.9.json"),
        ]:
            pass  # placeholder; primary path is yfinance futures below
        yf = _yf()
        out = {}
        # GC=F gold futures USD/oz, SI=F silver futures USD/oz, INR=X usdinr
        data = yf.download(["GC=F", "SI=F", "INR=X"], period="5d", progress=False)
        close = data["Close"].dropna()
        if len(close):
            row = close.iloc[-1]
            usdinr = float(row["INR=X"])
            g_oz = float(row["GC=F"]); s_oz = float(row["SI=F"])
            oz_to_g = 31.1035
            out["gold"] = round(g_oz * usdinr / oz_to_g, 2)      # 24K spot ~ per gram
            out["silver"] = round(s_oz * usdinr / oz_to_g, 2)
            out["source"] = "spot (GC=F/SI=F via INR=X)"
            return out
    except Exception:
        return None
    return None

@app.route("/metals")
def metals():
    """Live gold & silver per-gram INR. Tries AuraGold, falls back to spot."""
    # 10-min cache
    now = dt.datetime.now()
    if _METAL_CACHE["time"] and (now - _METAL_CACHE["time"]).total_seconds() < 600 and _METAL_CACHE["gold"]:
        return jsonify({"gold": _METAL_CACHE["gold"], "silver": _METAL_CACHE["silver"],
                        "source": _METAL_CACHE.get("source", "cache"), "cached": True})
    res = _auragold_prices() or _spot_metals()
    if not res:
        return jsonify({"error": "metals unavailable — install playwright for AuraGold, or check network"}), 502
    _METAL_CACHE.update(time=now, gold=res.get("gold"), silver=res.get("silver"), source=res.get("source"))
    return jsonify({**res, "as_of": dt.date.today().isoformat()})


# ---- Gold Chit: 22K Chennai rate from goodreturns.in (SEPARATE from Aura 24K) ----
_CHIT_CACHE = {"time": None, "rate": None, "source": None}

def _chit_gold_rate():
    """22K gold per-gram INR from goodreturns Chennai page. Tries static HTML, then browser."""
    import re
    url = "https://www.goodreturns.in/gold-rates/chennai.html"
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    # 1) static HTML
    try:
        html = requests.get(url, headers=headers, timeout=20).text
        pats = [
            r'22\s*Carat[^₹]{0,400}?₹\s*([\d,]+(?:\.\d+)?)',
            r'22\s*K[^₹]{0,400}?₹\s*([\d,]+(?:\.\d+)?)',
            r'Gold\s*Rate[^₹]{0,120}?22[^₹]{0,120}?₹\s*([\d,]+(?:\.\d+)?)',
        ]
        for p in pats:
            for m in re.finditer(p, html, re.I | re.S):
                v = float(m.group(1).replace(",", ""))
                if 3000 < v < 20000:  # plausible 1-gram 22K price
                    return {"rate_22k": round(v, 2), "source": "goodreturns.in (Chennai 22K)"}
    except Exception:
        pass
    # 2) browser fallback (JS-rendered)
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            b = pw.chromium.launch(headless=True); pg = b.new_page()
            pg.goto(url, wait_until="networkidle", timeout=25000); pg.wait_for_timeout(2000)
            txt = pg.content(); b.close()
        for m in re.finditer(r'22\s*Carat[^₹]{0,400}?₹\s*([\d,]+(?:\.\d+)?)', txt, re.I | re.S):
            v = float(m.group(1).replace(",", ""))
            if 3000 < v < 20000:
                return {"rate_22k": round(v, 2), "source": "goodreturns.in (via browser)"}
    except Exception:
        pass
    return None

@app.route("/chit_gold")
def chit_gold():
    """Today's 22K Chennai gold rate per gram, for Gold Chit valuation."""
    now = dt.datetime.now()
    if _CHIT_CACHE["time"] and (now - _CHIT_CACHE["time"]).total_seconds() < 600 and _CHIT_CACHE["rate"]:
        return jsonify({"rate_22k": _CHIT_CACHE["rate"], "source": _CHIT_CACHE["source"], "cached": True})
    res = _chit_gold_rate()
    if not res:
        return jsonify({"error": "22K rate unavailable — check network, or install playwright for JS-rendered pages"}), 502
    _CHIT_CACHE.update(time=now, rate=res["rate_22k"], source=res.get("source"))
    return jsonify({**res, "as_of": dt.date.today().isoformat()})


# ============================================================
#  STOCK EXPLORER (new tab) — price history, fundamentals,
#  computed scores, alpha/beta, and index comparison.
#  All additive; nothing above is modified.
# ============================================================

# yfinance sector → NSE sector index ticker (best-effort; falls back to NIFTY 50 only)
SECTOR_INDEX = {
    "Technology":               ("^CNXIT", "NIFTY IT"),
    "Financial Services":       ("^NSEBANK", "NIFTY BANK"),
    "Healthcare":               ("^CNXPHARMA", "NIFTY PHARMA"),
    "Consumer Defensive":       ("^CNXFMCG", "NIFTY FMCG"),
    "Consumer Cyclical":        ("^CNXAUTO", "NIFTY AUTO"),
    "Energy":                   ("^CNXENERGY", "NIFTY ENERGY"),
    "Basic Materials":          ("^CNXMETAL", "NIFTY METAL"),
    "Utilities":                ("^CNXENERGY", "NIFTY ENERGY"),
    "Industrials":              ("^CNXAUTO", "NIFTY AUTO"),
    "Communication Services":   ("^NSEI", "NIFTY 50"),
    "Real Estate":              ("^CNXREALTY", "NIFTY REALTY"),
}
# New thematic index targets used by the hints below.
IDX_DEFENCE  = ("^NIFTYDEF", "NIFTY IND DEFENCE")
IDX_TRANSLOG = ("^NIFTYTRANSLOG", "NIFTY TRANSPORTATION & LOGISTICS")

# Industry keyword → sector index override (yfinance 'sector' is coarse for Indian names).
# ORDER MATTERS: more specific / thematic hints come FIRST so they win over the
# generic ones (e.g. HAL's industry is "Aerospace & Defense" — that must map to
# the Defence index, not fall through to Industrials→AUTO). Likewise Eternal
# (internet retail / food delivery) and Delhivery (freight & logistics) map to
# the Transportation & Logistics index rather than the AUTO default.
INDUSTRY_HINTS = [
    # --- thematic first ---
    ("aerospace", IDX_DEFENCE),
    ("defense", IDX_DEFENCE), ("defence", IDX_DEFENCE),
    ("logistic", IDX_TRANSLOG), ("freight", IDX_TRANSLOG),
    ("courier", IDX_TRANSLOG), ("shipping", IDX_TRANSLOG),
    ("marine", IDX_TRANSLOG), ("airline", IDX_TRANSLOG),
    ("air freight", IDX_TRANSLOG), ("railroad", IDX_TRANSLOG),
    ("trucking", IDX_TRANSLOG), ("transport", IDX_TRANSLOG),
    ("internet retail", IDX_TRANSLOG),   # Eternal/Zomato quick-commerce & delivery
    ("food delivery", IDX_TRANSLOG),
    # --- broad sector hints ---
    ("auto", ("^CNXAUTO", "NIFTY AUTO")),
    ("bank", ("^NSEBANK", "NIFTY BANK")),
    ("pharma", ("^CNXPHARMA", "NIFTY PHARMA")),
    ("drug", ("^CNXPHARMA", "NIFTY PHARMA")),
    ("software", ("^CNXIT", "NIFTY IT")),
    ("information tech", ("^CNXIT", "NIFTY IT")),
    ("it services", ("^CNXIT", "NIFTY IT")),
    ("metal", ("^CNXMETAL", "NIFTY METAL")),
    ("steel", ("^CNXMETAL", "NIFTY METAL")),
    ("fmcg", ("^CNXFMCG", "NIFTY FMCG")),
    ("energy", ("^CNXENERGY", "NIFTY ENERGY")),
    ("oil", ("^CNXENERGY", "NIFTY ENERGY")),
    ("power", ("^CNXENERGY", "NIFTY ENERGY")),
    ("realty", ("^CNXREALTY", "NIFTY REALTY")),
    ("real estate", ("^CNXREALTY", "NIFTY REALTY")),
]

# Company-symbol overrides — the final safety net for well-known names whose
# yfinance industry string is ambiguous. Keyed by NSE symbol (no .NS).
SYMBOL_SECTOR_OVERRIDE = {
    "HAL": IDX_DEFENCE, "BEL": IDX_DEFENCE, "BDL": IDX_DEFENCE,
    "MAZDOCK": IDX_DEFENCE, "COCHINSHIP": IDX_DEFENCE, "GRSE": IDX_DEFENCE,
    "DATAPATTNS": IDX_DEFENCE, "PARAS": IDX_DEFENCE, "ZENTEC": IDX_DEFENCE,
    "ETERNAL": IDX_TRANSLOG, "ZOMATO": IDX_TRANSLOG, "DELHIVERY": IDX_TRANSLOG,
    "BLUEDART": IDX_TRANSLOG, "TCIEXP": IDX_TRANSLOG, "VRLLOG": IDX_TRANSLOG,
    "CONCOR": IDX_TRANSLOG, "ADANIPORTS": IDX_TRANSLOG, "INTERGLOBE": IDX_TRANSLOG,
    "TIINDIA": IDX_TRANSLOG,
}

def _pick_sector_index(info, symbol=""):
    # 1) explicit symbol override wins (most reliable for known names)
    sym = (symbol or info.get("symbol") or "").upper().replace(".NS", "").replace(".BO", "")
    if sym in SYMBOL_SECTOR_OVERRIDE:
        return SYMBOL_SECTOR_OVERRIDE[sym]
    # 2) industry-keyword hints (thematic first)
    industry = (info.get("industry") or "").lower()
    for kw, idx in INDUSTRY_HINTS:
        if kw in industry:
            return idx
    # 3) coarse sector map, else NIFTY 50
    sector = (info.get("sector") or "")
    return SECTOR_INDEX.get(sector, ("^NSEI", "NIFTY 50"))

# Yahoo Finance is inconsistent about which symbol serves a given NSE index —
# ^CNXAUTO / ^CNXIT etc. frequently return empty while an alias works. For each
# index we keep an ordered list of symbols to try; the first that returns a
# usable price series wins. This is the main fix for NIFTY AUTO showing blank.
INDEX_ALIASES = {
    "^NSEI":      ["^NSEI", "^CNX100", "NIFTY_50.NS"],
    "^NSEBANK":   ["^NSEBANK", "NIFTY_BANK.NS", "^CNXBANK"],
    "^CNXIT":     ["^CNXIT", "NIFTY_IT.NS", "^CNXINFRA"],
    "^CNXAUTO":   ["^CNXAUTO", "NIFTY_AUTO.NS", "^NSEAUTO"],
    "^CNXPHARMA": ["^CNXPHARMA", "NIFTY_PHARMA.NS", "^CNXHEALTH"],
    "^CNXFMCG":   ["^CNXFMCG", "NIFTY_FMCG.NS"],
    "^CNXENERGY": ["^CNXENERGY", "NIFTY_ENERGY.NS"],
    "^CNXMETAL":  ["^CNXMETAL", "NIFTY_METAL.NS"],
    "^CNXREALTY": ["^CNXREALTY", "NIFTY_REALTY.NS"],
    # thematic indices — Yahoo symbols are unreliable, so stooq is the real
    # source for their return series (see YF_TO_STOOQ); P/E comes from NSE.
    "^NIFTYDEF":      ["NIFTY_IND_DEFENCE.NS", "^NIFTYDEF"],
    "^NIFTYTRANSLOG": ["NIFTY_TRANSPORTATION_LOGISTICS.NS", "^NIFTYTRANSLOG"],
}

def _index_alias_list(yf_ticker):
    return INDEX_ALIASES.get(yf_ticker, [yf_ticker])

# yfinance index ticker → NSE index name (as it appears in NSE's allIndices feed)
YF_TO_NSE_NAME = {
    "^NSEI": "NIFTY 50", "^NSEBANK": "NIFTY BANK", "^CNXIT": "NIFTY IT",
    "^CNXAUTO": "NIFTY AUTO", "^CNXPHARMA": "NIFTY PHARMA", "^CNXFMCG": "NIFTY FMCG",
    "^CNXENERGY": "NIFTY ENERGY", "^CNXMETAL": "NIFTY METAL", "^CNXREALTY": "NIFTY REALTY",
    "^CRSLDX": "NIFTY 500", "^NSMIDCP": "NIFTY MIDCAP 100", "^CNXSC": "NIFTY SMALLCAP 100",
    "^NIFTYDEF": "NIFTY IND DEFENCE",
    "^NIFTYTRANSLOG": "NIFTY TRANSPORTATION & LOGISTICS",
}
# Some NSE feeds spell these slightly differently; we try each spelling in order.
NSE_NAME_ALIASES = {
    "NIFTY IND DEFENCE": ["NIFTY IND DEFENCE", "NIFTY INDIA DEFENCE", "NIFTY DEFENCE"],
    "NIFTY TRANSPORTATION & LOGISTICS": ["NIFTY TRANSPORTATION & LOGISTICS",
        "NIFTY TRANSPORTATION AND LOGISTICS", "NIFTY TRANSPORTATION LOGISTICS"],
}

# NSE publishes P/E, P/B, dividend yield for every index in one JSON. Fetched once, cached 15 min.
_NSE_IDX_CACHE = {"time": None, "map": None}

def _nse_all_indices():
    """Fetch NSE allIndices → {INDEX NAME: {pe, pb, dy}}. Needs a browser-like session."""
    now = dt.datetime.now()
    if _NSE_IDX_CACHE["time"] and (now - _NSE_IDX_CACHE["time"]).total_seconds() < 900 and _NSE_IDX_CACHE["map"]:
        return _NSE_IDX_CACHE["map"]
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.nseindia.com/",
    }
    try:
        s = requests.Session()
        s.headers.update(headers)
        # 1) hit homepage to obtain cookies, then the API
        s.get("https://www.nseindia.com/", timeout=12)
        r = s.get("https://www.nseindia.com/api/allIndices", timeout=12)
        j = r.json()
        m = {}
        for row in j.get("data", []):
            nm = (row.get("index") or row.get("indexSymbol") or "").strip().upper()
            def num(*ks):
                for k in ks:
                    v = row.get(k)
                    try:
                        if v not in (None, "", "-"):
                            return round(float(v), 2)
                    except Exception:
                        pass
                return None
            m[nm] = {"pe": num("pe"), "pb": num("pb"), "dy": num("dy", "dividendYield")}
        if m:
            _NSE_IDX_CACHE.update(time=now, map=m)
            return m
    except Exception:
        pass
    return _NSE_IDX_CACHE.get("map")  # stale cache if available, else None

def _index_stats(yf_ticker):
    """P/E, P/B, dividend yield for an NSE index via the allIndices feed."""
    empty = {"pe": None, "pb": None, "dy": None}
    m = _nse_all_indices()
    if not m:
        return empty
    nse_name = YF_TO_NSE_NAME.get(yf_ticker)
    if not nse_name:
        return empty
    # try the primary name, then any known spelling variants
    candidates = NSE_NAME_ALIASES.get(nse_name, [nse_name])
    rec = None
    for cand in candidates:
        rec = m.get(cand.upper())
        if rec:
            break
    # last resort: fuzzy contains-match on distinctive words (DEFENCE / LOGISTICS)
    if not rec:
        key = "DEFENCE" if "DEFENCE" in nse_name.upper() else ("LOGISTICS" if "LOGISTICS" in nse_name.upper() else None)
        if key:
            for k, v in m.items():
                if key in k and "NIFTY" in k:
                    rec = v; break
    return {"pe": rec.get("pe"), "pb": rec.get("pb"), "dy": rec.get("dy")} if rec else empty

def _index_pe(yf_ticker):
    """P/E for an NSE index via the allIndices feed."""
    return _index_stats(yf_ticker).get("pe")

_RANGE_CFG = {
    "1D": ("2d", "5m"), "7D": ("7d", "30m"), "1M": ("1mo", "1d"),
    "3M": ("3mo", "1d"), "6M": ("6mo", "1d"), "1Y": ("1y", "1d"),
    "3Y": ("3y", "1wk"), "5Y": ("5y", "1wk"), "ALL": ("max", "1mo"),
}

@app.route("/history")
def history():
    """OHLC candles for the chart. /history?symbol=RELIANCE.NS&range=1Y (or from/to dates)."""
    symbol = request.args.get("symbol", "").strip()
    rng = request.args.get("range", "1Y").upper()
    frm = request.args.get("from"); to = request.args.get("to")
    if not symbol:
        return jsonify({"error": "no symbol"}), 400
    yf = _yf()
    try:
        t = yf.Ticker(symbol)
        if frm:  # custom date range
            hist = t.history(start=frm, end=to or None, auto_adjust=False)
        else:
            period, interval = _RANGE_CFG.get(rng, ("1y", "1d"))
            hist = t.history(period=period, interval=interval, auto_adjust=False)
        if hist is None or len(hist) == 0:
            return jsonify({"error": "no data", "symbol": symbol}), 404
        out = []
        for idx, row in hist.iterrows():
            try:
                out.append({
                    "time": idx.strftime("%Y-%m-%d"),
                    "t": int(idx.timestamp()),
                    "open": round(float(row["Open"]), 2), "high": round(float(row["High"]), 2),
                    "low": round(float(row["Low"]), 2), "close": round(float(row["Close"]), 2),
                    "volume": int(row["Volume"]) if row["Volume"] == row["Volume"] else 0,
                })
            except Exception:
                continue
        return jsonify({"symbol": symbol, "range": rng, "candles": out})
    except Exception as e:
        return jsonify({"error": str(e)[:200], "symbol": symbol}), 502


def _cagr(series, years):
    """CAGR from first to last of a series over `years`."""
    try:
        s = [float(x) for x in series if x == x]
        if len(s) < 2 or s[0] <= 0 or years <= 0:
            return None
        return (s[-1] / s[0]) ** (1.0 / years) - 1.0
    except Exception:
        return None

def _alpha_beta(symbol, bench="^NSEI"):
    """Beta and annualized alpha vs benchmark from ~2y daily returns (CAPM, rf≈6.5%)."""
    yf = _yf()
    try:
        data = yf.download([symbol, bench], period="2y", interval="1d", progress=False, auto_adjust=True)
        close = data["Close"].dropna()
        if len(close) < 30:
            return None, None
        import math
        rs = close[symbol].pct_change().dropna()
        rb = close[bench].pct_change().dropna()
        j = rs.index.intersection(rb.index)
        rs, rb = rs.loc[j], rb.loc[j]
        n = len(rs)
        if n < 30:
            return None, None
        mb = sum(rb) / n; ms = sum(rs) / n
        cov = sum((rb.iloc[i] - mb) * (rs.iloc[i] - ms) for i in range(n)) / n
        var = sum((rb.iloc[i] - mb) ** 2 for i in range(n)) / n
        if var == 0:
            return None, None
        beta = cov / var
        rf = 0.065
        # annualize mean daily returns (~252 trading days)
        ann_s = (1 + ms) ** 252 - 1
        ann_b = (1 + mb) ** 252 - 1
        alpha = ann_s - (rf + beta * (ann_b - rf))
        return round(beta, 2), round(alpha * 100, 2)
    except Exception:
        return None, None

def _clamp10(x):
    return max(0, min(10, round(x, 1)))

@app.route("/stock_analysis")
def stock_analysis():
    """Fundamentals + computed 0–10 scores + alpha/beta + NIFTY/sector comparison."""
    symbol = request.args.get("symbol", "").strip()
    if not symbol:
        return jsonify({"error": "no symbol"}), 400
    yf = _yf()
    try:
        t = yf.Ticker(symbol)
        info = t.info or {}
    except Exception as e:
        return jsonify({"error": "fundamentals fetch failed: " + str(e)[:150], "symbol": symbol}), 502

    def g(*keys):
        for k in keys:
            v = info.get(k)
            if v is not None:
                return v
        return None

    pe = g("trailingPE"); fpe = g("forwardPE")
    eps = g("trailingEps"); roe = g("returnOnEquity")
    roa = g("returnOnAssets"); de = g("debtToEquity")
    pm = g("profitMargins", "grossMargins"); dy = g("dividendYield")
    pb = g("priceToBook"); mcap = g("marketCap")
    rev_growth = g("revenueGrowth"); earn_growth = g("earningsGrowth", "earningsQuarterlyGrowth")
    sector = g("sector"); industry = g("industry")
    name = g("longName", "shortName") or symbol
    price = g("currentPrice", "regularMarketPrice", "previousClose")
    bvps = g("bookValue")  # book value per share
    shares = g("sharesOutstanding")

    # ROE/ROA come as fractions (0.20). Normalize display later on client.
    roe_pct = roe * 100 if isinstance(roe, (int, float)) else None
    # Fallback ROE ≈ EPS / book-value-per-share when yfinance omits returnOnEquity
    if roe_pct is None and isinstance(eps, (int, float)) and isinstance(bvps, (int, float)) and bvps > 0:
        roe_pct = round(eps / bvps * 100, 2)
    roa_pct = roa * 100 if isinstance(roa, (int, float)) else None
    # Fallback ROA ≈ (net income) / (total assets) from financial statements
    if roa_pct is None:
        try:
            ni = info.get("netIncomeToCommon")
            bs = t.balance_sheet
            if ni and bs is not None and "Total Assets" in bs.index:
                ta = float(bs.loc["Total Assets"].iloc[0])
                if ta > 0:
                    roa_pct = round(ni / ta * 100, 2)
        except Exception:
            pass
    de_ratio = de / 100.0 if isinstance(de, (int, float)) and de > 5 else de  # yfinance often gives % form

    # ---- computed 0–10 scores (transparent, from real fundamentals) ----
    # Quality: ROE, profit margin, low debt
    q = 5.0
    if isinstance(roe_pct, (int, float)): q += (roe_pct - 15) / 5.0        # 15% ROE = neutral
    if isinstance(pm, (int, float)):      q += (pm * 100 - 10) / 8.0        # 10% margin = neutral
    if isinstance(de_ratio, (int, float)): q += (0.5 - de_ratio) * 2.0      # low debt rewarded
    quality = _clamp10(q)

    # Growth: revenue & earnings growth
    gr = 5.0
    if isinstance(rev_growth, (int, float)):  gr += (rev_growth * 100 - 10) / 5.0
    if isinstance(earn_growth, (int, float)): gr += (earn_growth * 100 - 10) / 6.0
    growth = _clamp10(gr)

    # Valuation: lower P/E and P/B relative to typical = cheaper = higher score
    va = 5.0
    if isinstance(pe, (int, float)) and pe > 0:  va += (25 - pe) / 6.0      # PE 25 = neutral
    if isinstance(pb, (int, float)) and pb > 0:  va += (3 - pb) / 2.0       # PB 3 = neutral
    valuation = _clamp10(va)

    # Momentum: price vs 50/200-day MA and 52w range position
    mo = 5.0
    try:
        h = t.history(period="1y", interval="1d", auto_adjust=True)["Close"].dropna()
        if len(h) > 200:
            last = float(h.iloc[-1]); ma50 = float(h.iloc[-50:].mean()); ma200 = float(h.iloc[-200:].mean())
            hi = float(h.max()); lo = float(h.min())
            if ma50: mo += (last / ma50 - 1) * 12
            if ma200: mo += (last / ma200 - 1) * 8
            if hi > lo: mo += ((last - lo) / (hi - lo) - 0.5) * 4
    except Exception:
        pass
    momentum = _clamp10(mo)

    beta, alpha = _alpha_beta(symbol)

    # ---- comparison: stock vs NIFTY 50 vs sector index ----
    # Each index is resolved against an alias list (Yahoo serves the same NSE
    # index under several symbols, only some of which return data on a given
    # day). We collect every candidate symbol into ONE batched download to keep
    # the yfinance call count low (avoids rate-limit blanks), then pick, for
    # each logical index, the first alias that came back with a usable series.
    sect_ticker, sect_name = _pick_sector_index(info, symbol)
    logical = [(symbol, [symbol]), ("^NSEI", _index_alias_list("^NSEI"))]
    if sect_ticker != "^NSEI":
        logical.append((sect_ticker, _index_alias_list(sect_ticker)))

    # de-duplicated flat list of every symbol we might need
    all_syms = []
    for _key, aliases in logical:
        for a in aliases:
            if a not in all_syms:
                all_syms.append(a)

    raw = {}  # symbol → close series
    try:
        batch = yf.download(all_syms, period="3y", interval="1d", progress=False,
                            auto_adjust=True, group_by="ticker")
        for a in all_syms:
            try:
                sub = batch[a] if len(all_syms) > 1 else batch
                c = sub["Close"].dropna()
                if c is not None and len(c) > 5:
                    raw[a] = c
            except Exception:
                pass
    except Exception:
        pass

    # resolve each logical index to the first alias that produced data; if none
    # did (e.g. the batch missed it), retry those aliases one at a time, and as a
    # final resort pull the series from stooq (independent source that reliably
    # serves the sectoral indices Yahoo drops — the main consistency fix).
    frames = {}
    for key, aliases in logical:
        got = next((raw[a] for a in aliases if a in raw), None)
        if got is None:
            for a in aliases:
                try:
                    c = _close_series(yf.download(a, period="3y", interval="1d",
                                                  progress=False, auto_adjust=True))
                    if c is not None and len(c) > 5:
                        got = c; break
                except Exception:
                    pass
        if got is None and key != symbol:      # stooq only covers indices
            st = _stooq_close(key)
            if st is not None and len(st) > 5:
                got = st
        if got is not None:
            frames[key] = got

    def _returns_from(c):
        out = {"r1m": None, "r3m": None, "r6m": None, "r1y": None, "r3y": None}
        if c is None or len(c) <= 5: return out
        last = float(c.iloc[-1])
        def rd(nd):
            if len(c) <= nd: return None
            base = float(c.iloc[-nd]); return round((last/base-1)*100, 2) if base > 0 else None
        out["r1m"]=rd(21); out["r3m"]=rd(63); out["r6m"]=rd(126); out["r1y"]=rd(252)
        if len(c) > 700:
            base=float(c.iloc[0]); yrs=len(c)/252.0
            if base>0: out["r3y"]=round(((last/base)**(1/yrs)-1)*100, 2)
        return out

    stock_dy = (dy*100 if isinstance(dy,(int,float)) and dy<1 else dy)
    nifty_st = _index_stats("^NSEI")
    cmp = {
        "stock":  {"name": name, **_returns_from(frames.get(symbol)),
                   "pe": pe, "pb": pb, "dy": stock_dy, "roe": roe_pct},
        "nifty":  {"name": "NIFTY 50", **_returns_from(frames.get("^NSEI")),
                   "pe": nifty_st["pe"], "pb": nifty_st["pb"], "dy": nifty_st["dy"]},
    }
    if sect_ticker != "^NSEI":
        sect_st = _index_stats(sect_ticker)
        cmp["sector"] = {"name": sect_name, **_returns_from(frames.get(sect_ticker)),
                         "pe": sect_st["pe"], "pb": sect_st["pb"], "dy": sect_st["dy"]}

    return jsonify({
        "symbol": symbol, "name": name, "price": price, "sector": sector, "industry": industry,
        "metrics": {
            "pe": pe, "forwardPE": fpe, "eps": eps, "roe": roe_pct, "roa": roa_pct,
            "debtToEquity": de_ratio, "profitMargin": (pm*100 if isinstance(pm,(int,float)) else None),
            "dividendYield": (dy*100 if isinstance(dy,(int,float)) and dy<1 else dy),
            "priceToBook": pb, "marketCap": mcap, "revenueGrowth": (rev_growth*100 if isinstance(rev_growth,(int,float)) else None),
            "earningsGrowth": (earn_growth*100 if isinstance(earn_growth,(int,float)) else None),
        },
        "scores": {"quality": quality, "growth": growth, "valuation": valuation, "momentum": momentum},
        "alpha": alpha, "beta": beta,
        "comparison": cmp,
        "as_of": dt.date.today().isoformat(),
    })


# =====================================================================
#  ANNUAL REPORT — audited multi-year statements + NSE report link
# ---------------------------------------------------------------------
#  Rather than trying to parse a 300-page PDF locally (fragile, slow),
#  we read the *audited annual financial statements* that yfinance
#  exposes — these ARE the headline numbers from the annual report,
#  going back up to four years — and distil the genuinely valuable
#  trends from them: revenue & profit trajectory, margin direction,
#  balance-sheet strength, cash generation, and dividend history.
#  We also fetch NSE's annual-reports listing to surface a direct link
#  to the actual PDF and the year it covers.
# =====================================================================

_AR_CACHE = {}  # symbol -> (time, payload)

def _row(df, *names):
    """First matching row of a yfinance statement DataFrame as a list (newest→oldest)."""
    if df is None:
        return None
    try:
        for nm in names:
            if nm in df.index:
                vals = [float(x) if x == x else None for x in df.loc[nm].tolist()]
                return vals
    except Exception:
        pass
    return None

def _yoy(vals):
    """Year-over-year % changes from a newest→oldest list."""
    out = []
    if not vals:
        return out
    for i in range(len(vals) - 1):
        a, b = vals[i], vals[i + 1]
        if a is not None and b is not None and b != 0:
            out.append(round((a / b - 1) * 100, 1))
        else:
            out.append(None)
    return out

def _cagr_list(vals):
    """CAGR across a newest→oldest list of yearly values."""
    try:
        v = [x for x in vals if x is not None]
        if len(v) < 2:
            return None
        newest, oldest = v[0], v[-1]
        yrs = len(v) - 1
        if oldest <= 0 or yrs <= 0:
            return None
        return round(((newest / oldest) ** (1.0 / yrs) - 1) * 100, 1)
    except Exception:
        return None

def _nse_session(sym):
    """A requests.Session primed with NSE cookies for a given symbol."""
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.nseindia.com/get-quotes/equity?symbol=" + sym,
    }
    s = requests.Session(); s.headers.update(headers)
    try:
        s.get("https://www.nseindia.com/", timeout=10)
        s.get("https://www.nseindia.com/get-quotes/equity?symbol=" + sym, timeout=10)
    except Exception:
        pass
    return s

def _nse_annual_report_link(symbol, session=None):
    """Best-effort: NSE's annual-reports feed → newest report {year, url}.
    Returns (best, session) so the caller can reuse cookies to download the PDF."""
    sym = symbol.upper().replace(".NS", "").replace(".BO", "")
    s = session or _nse_session(sym)
    try:
        r = s.get("https://www.nseindia.com/api/annual-reports?index=equities&symbol=" + sym, timeout=12)
        j = r.json()
        rows = j.get("data") or []
        best = None
        for row in rows:
            yr = row.get("toYr") or row.get("year") or row.get("fromYr") or ""
            url = row.get("fileName") or row.get("file") or row.get("attachmentFile") or ""
            if url:
                if best is None or str(yr) > str(best.get("year") or ""):
                    best = {"year": str(yr), "url": url}
        return best, s
    except Exception:
        return None, s

# ---------------------------------------------------------------------
#  Annual-report PDF: download it and mine the narrative sections
#  (chairman's letter, MD&A, outlook) for genuinely valuable qualitative
#  information — the stuff the raw financial numbers don't tell you:
#  strategy, guidance, capex/expansion plans, risks, segment commentary.
# ---------------------------------------------------------------------
_ARPDF_CACHE = {}  # url -> (time, list_of_categorised_insights)

# Themes we want to surface, each with its own trigger words. A sentence is
# tagged with the theme whose words it hits most, and scored by total hits.
# This is what turns "generic strategy lines" into the specific business
# decisions the user asked for: expansion, capex, products, competition,
# differentiation, shareholder returns, outlook and risks.
_AR_THEMES = [
    ("Growth & expansion", [
        "expansion", "expand", "new plant", "new facility", "greenfield",
        "brownfield", "capacity", "commissioned", "ramp up", "ramp-up",
        "scale up", "footprint", "network", "hubs", "fulfilment", "fulfillment",
        "distribution", "new market", "entered", "foray", "acquisition",
        "acquired", "merger", "joint venture", "subsidiary", "geograph"]),
    ("Capital & investment", [
        "capex", "capital expenditure", "invest", "investment of", "outlay",
        "we will invest", "committed", "allocated", "funding", "deploy",
        "crore towards", "crore in", "billion in", "capital allocation"]),
    ("Products & innovation", [
        "launch", "launched", "new product", "new model", "unveiled",
        "introduced", "pipeline", "r&d", "research and development",
        "innovation", "patent", "technology", "platform", "portfolio",
        "electric", " ev ", "ev.", "premium", "flagship", "next-generation",
        "indigenous", "indigenisation", "make in india", "localis"]),
    ("Market & competition", [
        "market share", "market leader", "leadership", "leading player",
        "largest", "number one", "no. 1", "competition", "competitive",
        "peers", "industry", "demand", "order book", "order backlog",
        "orders worth", "wins", "won", "contract", "mandate", "tender",
        "customers", "clients", "penetration"]),
    ("What sets it apart", [
        "unique", "differentiat", "moat", "competitive advantage", "edge",
        "only company", "first to", "pioneer", "proprietary", "exclusive",
        "best-in-class", "world-class", "unmatched", "distinctive",
        "integrated", "end-to-end", "vertically integrated", "ecosystem"]),
    ("Shareholders & returns", [
        "dividend", "buyback", "bonus", "return on capital", "roce", "roe",
        "shareholder", "payout", "rewarding", "value creation", "wealth",
        "deleverage", "debt reduction", "debt-free", "net cash", "balance sheet"]),
    ("Outlook & guidance", [
        "we expect", "we anticipate", "going forward", "outlook", "guidance",
        "in the coming year", "next year", "over the next", "medium term",
        "long term", "target", "aim to", "aspire", "we plan", "we intend",
        "roadmap", "vision", "confident", "poised", "well positioned",
        "opportunit", "tailwind"]),
    ("Risks & challenges", [
        "risk", "headwind", "challenge", "uncertain", "inflation", "commodity",
        "supply chain", "regulation", "regulatory", "geopolitical",
        "volatility", "currency", "slowdown", "pressure", "disruption"]),
]
_AR_BAD = ["notes to", "pursuant to", "in accordance with", "companies act",
           "sub-section", "regulation ", "click here", "www.", "http",
           "annexure", "cin:", "registrar", "e-voting", "postal ballot",
           "auditor", "sitting fees", "board meeting", "quorum",
           "isin", "folio", "depository", "rta ", "scrip code"]

def _score_sentence(s):
    """Return (total_score, best_theme) for a sentence, or (0, None) to drop it."""
    low = s.lower()
    if any(b in low for b in _AR_BAD):
        return 0, None
    total = 0; best = None; best_hits = 0
    for theme, words in _AR_THEMES:
        hits = sum(1 for kw in words if kw in low)
        if hits:
            total += hits
            if hits > best_hits:
                best_hits = hits; best = theme
    # a concrete number in the sentence makes it more substantive
    import re as _re
    if _re.search(r"(₹|rs\.?\s?|inr\s)?\d[\d,]*\s?(crore|cr\b|billion|lakh|%|units|mw|mt\b)", low):
        total += 1
    return total, best

def _mine_ar_pdf(url, session, max_pages=60):
    """Download the annual-report PDF and return a list of categorised, high-value
    narrative insights: [{"cat": theme, "text": sentence}, ...] or None."""
    cached = _ARPDF_CACHE.get(url)
    if cached and (dt.datetime.now() - cached[0]).total_seconds() < 24 * 3600:
        return cached[1]
    try:
        import pdfplumber, io, re
        hdr = {"Referer": "https://www.nseindia.com/",
               "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122 Safari/537.36"}
        r = (session or requests).get(url, timeout=40, headers=hdr)
        if r.status_code != 200 or not r.content or len(r.content) < 2000:
            return None
        if not r.content[:5].startswith(b"%PDF"):
            return None
        text_parts = []
        with pdfplumber.open(io.BytesIO(r.content)) as pdf:
            n = min(len(pdf.pages), max_pages)
            for i in range(n):
                try:
                    txt = pdf.pages[i].extract_text() or ""
                    if txt:
                        text_parts.append(txt)
                except Exception:
                    continue
        full = "\n".join(text_parts)
        if len(full) < 500:   # likely a scanned/image PDF with no extractable text
            return None
        full = re.sub(r"[ \t]+", " ", full)
        full = re.sub(r"\n+", " ", full)
        raw_sents = re.split(r"(?<=[.!?])\s+", full)

        scored = []          # (score, theme, cleaned_sentence)
        seen = set()
        for s in raw_sents:
            s = s.strip()
            wc = len(s.split())
            if wc < 9 or wc > 50:
                continue
            if not s[0].isalpha() or not s[0].isupper():
                continue
            key = s[:55].lower()
            if key in seen:
                continue
            sc, theme = _score_sentence(s)
            if sc >= 2 and theme:
                seen.add(key)
                s = re.sub(r"^[\d\W]+", "", s).strip()
                s = re.sub(r"^(Dear\s+(Share\s?holders|Members|Stakeholders)\s*,?\s*)", "",
                           s, flags=re.I).strip()
                if s and s[0].islower():
                    s = s[0].upper() + s[1:]
                if len(s.split()) >= 9:
                    scored.append((sc, theme, s))

        if not scored:
            return None
        scored.sort(key=lambda x: -x[0])

        # Diversify: take the best sentence from as many distinct themes as
        # possible first, then fill remaining slots with the next-best overall.
        picked = []; used_cat = set(); used_txt = set()
        for sc, theme, s in scored:
            if theme not in used_cat:
                picked.append({"cat": theme, "text": s})
                used_cat.add(theme); used_txt.add(s)
            if len(picked) >= 7:
                break
        if len(picked) < 7:
            for sc, theme, s in scored:
                if s not in used_txt:
                    picked.append({"cat": theme, "text": s}); used_txt.add(s)
                if len(picked) >= 8:
                    break
        # order the final list by a sensible theme priority for reading flow
        order = {t: i for i, (t, _) in enumerate(_AR_THEMES)}
        picked.sort(key=lambda x: order.get(x["cat"], 99))
        if picked:
            _ARPDF_CACHE[url] = (dt.datetime.now(), picked)
        return picked or None
    except Exception:
        return None

@app.route("/annual_report")
def annual_report():
    """Audited multi-year financials distilled into annual-report highlights."""
    symbol = request.args.get("symbol", "").strip()
    if not symbol:
        return jsonify({"error": "no symbol"}), 400

    cached = _AR_CACHE.get(symbol)
    if cached and (dt.datetime.now() - cached[0]).total_seconds() < 6 * 3600:
        return jsonify(cached[1])

    yf = _yf()
    try:
        t = yf.Ticker(symbol)
        info = t.info or {}
    except Exception as e:
        return jsonify({"error": "fetch failed: " + str(e)[:150], "symbol": symbol}), 502

    name = info.get("longName") or info.get("shortName") or symbol

    # Annual (not quarterly) statements — these mirror the annual report.
    fin = getattr(t, "financials", None)          # income statement
    bs = getattr(t, "balance_sheet", None)
    cf = getattr(t, "cashflow", None)

    revenue = _row(fin, "Total Revenue", "Operating Revenue")
    net_income = _row(fin, "Net Income", "Net Income Common Stockholders")
    op_income = _row(fin, "Operating Income", "EBIT")
    gross = _row(fin, "Gross Profit")

    total_assets = _row(bs, "Total Assets")
    total_debt = _row(bs, "Total Debt", "Long Term Debt")
    equity = _row(bs, "Stockholders Equity", "Total Stockholder Equity", "Common Stock Equity")
    cash = _row(bs, "Cash And Cash Equivalents", "Cash Cash Equivalents And Short Term Investments")

    ocf = _row(cf, "Operating Cash Flow", "Total Cash From Operating Activities")
    fcf = _row(cf, "Free Cash Flow")
    capex = _row(cf, "Capital Expenditure")

    # ---- distil the valuable takeaways ----
    highlights = []   # {t: 'good'|'watch'|'neutral', text}
    facts = {}

    def fmt_cr(v):
        if v is None: return "—"
        return "₹{:,.0f} Cr".format(v / 1e7) if abs(v) >= 1e7 else "₹{:,.0f}".format(v)

    # Revenue trajectory
    if revenue and len([x for x in revenue if x]) >= 2:
        rev_cagr = _cagr_list(revenue)
        facts["revenue_latest"] = fmt_cr(revenue[0])
        facts["revenue_cagr"] = rev_cagr
        n = len([x for x in revenue if x is not None])
        if rev_cagr is not None:
            highlights.append({
                "t": "good" if rev_cagr >= 10 else ("watch" if rev_cagr < 0 else "neutral"),
                "text": "Revenue {} at a {}%/yr pace over the last {} years, reaching {} in the latest year.".format(
                    "grew" if rev_cagr >= 0 else "declined", abs(rev_cagr), n - 1, fmt_cr(revenue[0]))
            })

    # Profit trajectory + margin trend
    if net_income and len([x for x in net_income if x]) >= 2:
        pcagr = _cagr_list(net_income)
        facts["net_income_latest"] = fmt_cr(net_income[0])
        facts["profit_cagr"] = pcagr
        if pcagr is not None:
            highlights.append({
                "t": "good" if pcagr >= 12 else ("watch" if pcagr < 0 else "neutral"),
                "text": "Net profit {} {}%/yr, ending at {}.".format(
                    "compounded" if pcagr >= 0 else "shrank", abs(pcagr), fmt_cr(net_income[0]))
            })
        # margin trend
        if revenue and revenue[0] and net_income[0] is not None:
            m_now = net_income[0] / revenue[0] * 100
            facts["net_margin_now"] = round(m_now, 1)
            if len(revenue) > 1 and revenue[-1] and net_income[-1] is not None and revenue[-1] != 0:
                m_then = net_income[-1] / revenue[-1] * 100
                dchg = m_now - m_then
                highlights.append({
                    "t": "good" if dchg > 1 else ("watch" if dchg < -1 else "neutral"),
                    "text": "Net margin {} from {}% to {}% over the period — {}.".format(
                        "widened" if dchg >= 0 else "narrowed", round(m_then, 1), round(m_now, 1),
                        "the business is getting more profitable per rupee of sales" if dchg > 0.5
                        else "margins are under pressure" if dchg < -0.5 else "broadly steady")
                })

    # Balance-sheet strength: debt vs equity trend
    if total_debt and equity and total_debt[0] is not None and equity[0]:
        de_now = total_debt[0] / equity[0]
        facts["debt_equity_now"] = round(de_now, 2)
        msg = "Debt-to-equity stands at {} on the latest balance sheet".format(round(de_now, 2))
        if len(total_debt) > 1 and total_debt[-1] is not None and equity[-1]:
            de_then = total_debt[-1] / equity[-1]
            trend = "fallen" if de_now < de_then - 0.05 else ("risen" if de_now > de_then + 0.05 else "held steady")
            msg += ", having {} from {}".format(trend, round(de_then, 2))
        msg += "."
        highlights.append({"t": "good" if de_now < 0.5 else ("watch" if de_now > 1.2 else "neutral"), "text": msg})

    # Cash generation
    if ocf and ocf[0] is not None:
        facts["ocf_latest"] = fmt_cr(ocf[0])
        txt = "Operations generated {} of cash in the latest year".format(fmt_cr(ocf[0]))
        if net_income and net_income[0]:
            conv = ocf[0] / net_income[0]
            txt += " — {} of reported profit converted to cash".format(
                "more than 100%" if conv >= 1 else "about {}%".format(int(conv * 100)))
            highlights.append({
                "t": "good" if conv >= 0.8 else "watch",
                "text": txt + (" (high-quality, cash-backed earnings)." if conv >= 0.9
                               else " (a chunk of profit isn't turning into cash — worth checking receivables/inventory).")
            })
        else:
            highlights.append({"t": "neutral", "text": txt + "."})

    if fcf and fcf[0] is not None:
        facts["fcf_latest"] = fmt_cr(fcf[0])
        highlights.append({
            "t": "good" if fcf[0] > 0 else "watch",
            "text": "Free cash flow was {} after capex — {}.".format(
                fmt_cr(fcf[0]),
                "the company self-funds its growth and can return cash to shareholders" if fcf[0] > 0
                else "it spent more than it generated, so growth is being funded by cash reserves or borrowing")
        })

    # Dividend history from yfinance — trailing ~12 months of payouts
    try:
        divs = t.dividends
        if divs is not None and len(divs) > 0:
            import pandas as _pd
            cutoff = _pd.Timestamp(dt.date.today() - dt.timedelta(days=370))
            idx = divs.index
            try:
                if getattr(idx, "tz", None) is not None:
                    cutoff = cutoff.tz_localize(idx.tz)
            except Exception:
                pass
            recent = float(divs[idx >= cutoff].sum())
            if recent > 0:
                facts["dividend_ttm"] = round(recent, 2)
                highlights.append({"t": "neutral",
                    "text": "Paid roughly ₹{:.2f}/share in dividends over the past year.".format(recent)})
    except Exception:
        pass

    # NSE annual-report PDF link (reuse the session's cookies for the download)
    link, nse_sess = _nse_annual_report_link(symbol)

    # Read the actual PDF and mine its narrative for valuable qualitative info.
    ar_insights = None
    if link and link.get("url"):
        ar_insights = _mine_ar_pdf(link["url"], nse_sess)

    # Business summary straight from the filing profile
    biz = (info.get("longBusinessSummary") or "").strip()
    if biz and len(biz) > 400:
        biz = biz[:400].rsplit(" ", 1)[0] + "…"

    years_covered = None
    try:
        if fin is not None and hasattr(fin, "columns"):
            cols = [c.year if hasattr(c, "year") else str(c) for c in fin.columns]
            if cols:
                years_covered = "{}–{}".format(min(cols), max(cols))
    except Exception:
        pass

    payload = {
        "symbol": symbol, "name": name,
        "business": biz or None,
        "years_covered": years_covered,
        "highlights": highlights,
        "facts": facts,
        "report_link": link,   # {year, url} or None
        "report_insights": ar_insights,  # mined from the actual PDF narrative, or None
        "as_of": dt.date.today().isoformat(),
        "note": "Distilled from audited annual statements (the annual report's own numbers). "
                "The linked PDF is the full report from NSE.",
    }
    if highlights or facts:
        _AR_CACHE[symbol] = (dt.datetime.now(), payload)
    return jsonify(payload)


if __name__ == "__main__":
    print("=" * 56)
    print("  Portfolio Compass data server")
    print("  Open your dashboard — tab 2 will detect this automatically.")
    print("  Serving on http://127.0.0.1:5057   (Ctrl+C to stop)")
    print("=" * 56)
    app.run(host="127.0.0.1", port=5057, debug=False)
