#!/usr/bin/env python3
"""
Standalone Morning Market Dashboard Generator (v5 — yfinance Primary + FRED/Finnhub/SGX/FX Backups)
- Left column:  US Macro (10 cards) + Top 10 High-Impact US Investment News
- Right column: Singapore (STI, SGD/USD, SGD/MYR + Top 10 SG News)
                Malaysia  (FBM KLCI + Top 10 MY News)
- Uses yfinance (via yf.download) for actual index, futures, and FX levels, with
  automatic fallback to FRED, Finnhub, SGX, and Frankfurter + stale cache.json protection.
"""

from __future__ import annotations

import html
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import feedparser
import requests

try:
    import pandas as pd
    import yfinance as yf

    HAS_YFINANCE = True
except ImportError:
    pd = None
    yf = None
    HAS_YFINANCE = False

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

try:
    from zoneinfo import ZoneInfo

    SGT = ZoneInfo("Asia/Singapore")
except Exception:
    SGT = timezone(timedelta(hours=8))


# ==============================================================================
# USER CONFIG SECTION (EDIT SYMBOLS, FEEDS, AND KEYWORDS HERE)
# ==============================================================================

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_HTML = BASE_DIR / "dashboard.html"
CACHE_FILE = BASE_DIR / "cache.json"

HTTP_TIMEOUT_SEC = 15
FINNHUB_DELAY_SEC = 1.15   # Safe margin under Finnhub's 60 calls/min free limit
FRED_DELAY_SEC = 0.25      # Safe margin under FRED's 120 calls/min limit
RSS_DELAY_SEC = 0.30

SGX_STI_ETF_CODE = "ES3"
SGX_FINNHUB_PROXY = "EWS"
BURSA_FINNHUB_PROXY = "EWM"

# US Macro Cards (in exact display order)
# Each card checks yfinance first, then falls back to FRED and/or Finnhub.
US_MACRO_SPEC = [
    {
        "key": "sp500", "label": "S&P 500",
        "yf_symbols": ["^GSPC"], "fred_id": "SP500", "finnhub_fallback": "SPY",
        "unit": "", "decimals": 2,
    },
    {
        "key": "nasdaq", "label": "Nasdaq Composite",
        "yf_symbols": ["^IXIC"], "fred_id": "NASDAQCOM", "finnhub_fallback": "QQQ",
        "unit": "", "decimals": 2,
    },
    {
        "key": "dji", "label": "Dow Jones (DJI)",
        "yf_symbols": ["^DJI"], "fred_id": "DJIA", "finnhub_fallback": "DIA",
        "unit": "", "decimals": 2,
    },
    {
        "key": "gold", "label": "Gold (XAU/USD)",
        "yf_symbols": ["GC=F"], "fred_id": None, "finnhub_fallback": "GLD",
        "unit": "USD/oz", "decimals": 2,
    },
    {
        "key": "dxy", "label": "DXY Index",
        "yf_symbols": ["DX=F", "DX-Y.NYB"], "fred_id": None, "finnhub_fallback": "UUP",
        "unit": "", "decimals": 2,
    },
    {
        "key": "vix", "label": "VIX Volatility",
        "yf_symbols": ["^VIX"], "fred_id": "VIXCLS", "finnhub_fallback": None,
        "unit": "", "decimals": 2, "is_vix": True,
    },
    {
        "key": "cocoa", "label": "Cocoa Price",
        "yf_symbols": ["CC=F"], "fred_id": "PCOCOUSDM", "finnhub_fallback": None,
        "unit": "USD/MT", "decimals": 0, "fred_is_monthly": True,
    },
    {
        "key": "fcpo", "label": "FCPO (Palm Oil)",
        "yf_symbols": ["CPO=F"], "fred_id": "PPOILUSDM", "finnhub_fallback": None,
        "unit": "USD/MT", "decimals": 0, "fred_is_monthly": True, "show_myr": True,
    },
    {
        "key": "wti", "label": "WTI Crude Oil",
        "yf_symbols": ["CL=F"], "fred_id": "DCOILWTICO", "finnhub_fallback": "USO",
        "unit": "USD/bbl", "decimals": 2,
    },
    {
        "key": "us10y", "label": "US 10Y Bond Yield",
        "yf_symbols": ["^TNX"], "fred_id": "DGS10", "finnhub_fallback": None,
        "unit": "%", "decimals": 2, "is_yield": True,
    },
]

# All yfinance tickers downloaded in one batch call to minimize rate-limit risk
YFINANCE_BATCH_TICKERS = [
    "^GSPC", "^IXIC", "^DJI", "GC=F", "DX=F", "DX-Y.NYB", "^VIX",
    "CC=F", "CPO=F", "CL=F", "^TNX",
    "^STI", "SGDUSD=X", "SGDMYR=X", "MYR=X", "^KLSE",
]

# RSS Feeds (Yahoo Finance, Google News Finance, CNBC, MarketWatch, CNA, Straits Times, Malay Mail)
US_RSS_FEEDS = [
    {
        "name": "Yahoo Finance",
        "url": "https://feeds.finance.yahoo.com/rss/2.0/headline?s=%5EGSPC,%5EIXIC,%5EDJI,GC=F,CL=F&region=US&lang=en-US",
    },
    {
        "name": "Google News US Business",
        "url": "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=en-US&gl=US&ceid=US:en",
    },
    {
        "name": "Google News US Macro",
        "url": (
            "https://news.google.com/rss/search?q="
            + quote('(Federal Reserve OR Treasury yield OR CPI OR inflation OR "S&P 500" OR Nasdaq OR crude oil OR gold OR cocoa) when:2d', safe="")
            + "&hl=en-US&gl=US&ceid=US:en"
        ),
    },
    {"name": "CNBC Finance", "url": "https://www.cnbc.com/id/10000664/device/rss/rss.html"},
    {"name": "CNBC Economy", "url": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=20910258"},
    {"name": "MarketWatch", "url": "https://feeds.marketwatch.com/marketwatch/topstories"},
]

SG_RSS_FEEDS = [
    {
        "name": "Yahoo Finance SG",
        "url": "https://feeds.finance.yahoo.com/rss/2.0/headline?s=%5ESTI,D05.SI,O39.SI,U11.SI&region=SG&lang=en-SG",
    },
    {
        "name": "Google News SG Finance",
        "url": (
            "https://news.google.com/rss/search?q="
            + quote('(SGX OR "Straits Times Index" OR STI OR MAS OR "Singapore stocks" OR "Singapore REIT" OR SGD OR DBS OR OCBC OR UOB) when:3d', safe="")
            + "&hl=en-SG&gl=SG&ceid=SG:en"
        ),
    },
    {
        "name": "Google News SG Business",
        "url": "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=en-SG&gl=SG&ceid=SG:en",
    },
    {"name": "CNA Business", "url": "https://www.channelnewsasia.com/api/v1/rss-outbound-feed?_format=xml&category=6936"},
    {"name": "Straits Times Business", "url": "https://www.straitstimes.com/news/business/rss.xml"},
]

MY_RSS_FEEDS = [
    {
        "name": "Yahoo Finance MY",
        "url": "https://feeds.finance.yahoo.com/rss/2.0/headline?s=%5EKLSE,1155.KL,1295.KL,5347.KL&region=MY&lang=en-MY",
    },
    {
        "name": "Google News MY Markets",
        "url": (
            "https://news.google.com/rss/search?q="
            + quote('("Bursa Malaysia" OR KLCI OR "FBM KLCI" OR BNM OR "Bank Negara" OR OPR OR ringgit OR FCPO OR "palm oil" OR Malaysia stocks) when:3d', safe="")
            + "&hl=en-MY&gl=MY&ceid=MY:en"
        ),
    },
    {
        "name": "Google News MY Business",
        "url": "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=en-MY&gl=MY&ceid=MY:en",
    },
    {"name": "Malay Mail Money", "url": "https://www.malaymail.com/feed/rss/money"},
    {"name": "Malay Mail Malaysia", "url": "https://www.malaymail.com/feed/rss/malaysia"},
]

TRUSTED_PUBLISHERS = [
    "reuters", "bloomberg", "yahoo finance", "financial times", "wall street journal",
    "wsj", "cnbc", "marketwatch", "barron", "dow jones", "the business times",
    "business times", "the edge", "the star", "straits times", "cna",
    "channel newsasia", "investing.com", "nikkei", "bernama", "the malaysian reserve",
]

NEWS_POSITIVE_KEYWORDS = {
    "us": [
        "fed", "fomc", "powell", "rate cut", "rate hike", "interest rate", "treasury",
        "10-year", "yield", "cpi", "pce", "inflation", "payroll", "jobs report", "gdp",
        "recession", "tariff", "trade war", "s&p 500", "nasdaq", "dow", "vix",
        "earnings", "guidance", "forecast", "gold", "dollar", "dxy", "wti", "crude",
        "opec", "cocoa", "palm oil", "semiconductor", "ai", "china", "sanction",
        "merger", "acquisition", "ipo", "bank", "credit", "bond",
    ],
    "sg": [
        "sgx", "sti", "straits times index", "mas", "monetary authority", "singapore",
        "sgd", "dbs", "ocbc", "uob", "singtel", "s-reit", "reit", "dividend",
        "earnings", "profit", "guidance", "ipo", "gdp", "inflation", "cpi", "nodx",
        "exports", "trade", "tariff", "interest rate", "sora", "t-bill", "bank",
        "property", "data centre", "data center", "semiconductor", "merger", "buyback",
    ],
    "my": [
        "bursa", "klci", "fbm klci", "bnm", "bank negara", "opr", "ringgit", "myr",
        "malaysia", "fcpo", "palm oil", "cpo", "mpob", "cocoa", "petronas", "tenaga",
        "maybank", "cimb", "public bank", "earnings", "profit", "dividend", "ipo",
        "gdp", "inflation", "exports", "trade", "tariff", "budget", "subsidy",
        "data centre", "data center", "js-sez", "johor", "semiconductor", "foreign inflow",
        "foreign outflow", "plantation", "construction", "banking", "glc",
    ],
}

NEWS_NEGATIVE_KEYWORDS = [
    "horoscope", "celebrity", "k-pop", "taylor swift", "podcast", "quiz", "crossword",
    "recipe", "restaurant review", "travel guide", "best credit cards", "lottery",
    "toto", "4d", "football", "premier league", "badminton", "movie review",
    "lifestyle", "concert", "fashion", "wedding", "crime", "murder", "accident",
]

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
}


# ==============================================================================
# HELPERS: TIME, SECRET REDACTION, CACHE, SAFE FORMATTING
# ==============================================================================

def now_sgt() -> datetime:
    return datetime.now(SGT)


def fmt_sgt(dt: datetime | None = None) -> str:
    dt = dt or now_sgt()
    return dt.astimezone(SGT).strftime("%Y-%m-%d %H:%M SGT")


def get_secret(env_name: str) -> str:
    return os.environ.get(env_name, "").strip()


def redact_secrets(text: str) -> str:
    if not text:
        return ""
    sanitized = str(text)
    for var in ("FINNHUB_API_KEY", "FRED_API_KEY", "ITICK_API_KEY"):
        val = get_secret(var)
        if val:
            sanitized = sanitized.replace(val, "[REDACTED]")
    sanitized = re.sub(r"(api_key|token)=([^&\s]+)", r"\1=[REDACTED]", sanitized, flags=re.I)
    return sanitized


def load_cache() -> dict[str, Any]:
    if not CACHE_FILE.exists():
        return {}
    try:
        return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_cache(cache: dict[str, Any]) -> None:
    try:
        CACHE_FILE.write_text(json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception as exc:
        print(f"[WARN] Could not write cache file: {exc}", file=sys.stderr)


def safe_float(val: Any) -> float | None:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        if val != val:  # NaN check
            return None
        return float(val)
    s = str(val).strip().replace(",", "").replace("%", "")
    if not s or s in {".", "-", "N/A", "null", "None", "nan"}:
        return None
    try:
        v = float(s)
        return None if v != v else v
    except ValueError:
        return None


def fmt_num(val: float | None, decimals: int = 2) -> str:
    if val is None:
        return "—"
    return f"{val:,.{decimals}f}"


def fmt_signed(val: float | None, decimals: int = 2, suffix: str = "") -> str:
    if val is None:
        return "—"
    sign = "+" if val > 0 else ""
    return f"{sign}{val:,.{decimals}f}{suffix}"


def change_class(val: float | None) -> str:
    if val is None or val == 0:
        return "flat"
    return "up" if val > 0 else "down"


def vix_sentiment(vix_val: float | None) -> tuple[str, str, int]:
    if vix_val is None:
        return ("Unknown", "flat", 50)
    if vix_val < 12:
        return ("Extreme Greed", "up", 12)
    if vix_val < 16:
        return ("Greed", "up", 32)
    if vix_val < 20:
        return ("Neutral", "flat", 52)
    if vix_val < 25:
        return ("Fear", "down", 74)
    return ("Extreme Fear", "down", 92)


# ==============================================================================
# YFINANCE BATCH FETCHER (USES yf.download TO AVOID Ticker.history 404 ISSUES)
# ==============================================================================

def extract_close_series(df: Any, symbol: str):
    if df is None or df.empty:
        return None
    if isinstance(df.columns, pd.MultiIndex):
        lvl0 = df.columns.get_level_values(0)
        if symbol in lvl0:
            sub = df[symbol]
            if hasattr(sub, "columns") and "Close" in sub.columns:
                return sub["Close"].dropna()
        if "Close" in lvl0:
            sub = df["Close"]
            if hasattr(sub, "columns") and symbol in sub.columns:
                return sub[symbol].dropna()
        return None
    if "Close" in df.columns:
        return df["Close"].dropna()
    return None


def fetch_yfinance_batch(tickers: list[str]) -> dict[str, dict[str, Any]]:
    """
    Download 5 trading days of daily closes via yf.download() in one clean batch.
    Returns {symbol: {price, change, pct_change, as_of}} for every symbol with data.
    """
    if not HAS_YFINANCE:
        print("[WARN] yfinance is not installed; using backup sources.", file=sys.stderr)
        return {}

    results: dict[str, dict[str, Any]] = {}
    try:
        df = yf.download(
            tickers=tickers,
            period="5d",
            interval="1d",
            group_by="ticker",
            auto_adjust=False,
            progress=False,
            threads=False,
        )
    except Exception as exc:
        print(f"[WARN] yfinance batch download failed: {redact_secrets(str(exc))}", file=sys.stderr)
        return {}

    for sym in tickers:
        try:
            series = extract_close_series(df, sym)
            if series is None or len(series) == 0:
                continue
            curr = safe_float(series.iloc[-1])
            if curr is None:
                continue
            prev = safe_float(series.iloc[-2]) if len(series) >= 2 else None

            # Guard for ^TNX if ever returned 10x scaled (e.g., 48.6 instead of 4.86)
            if sym == "^TNX" and curr > 25.0:
                curr = curr / 10.0
                if prev is not None and prev > 25.0:
                    prev = prev / 10.0

            chg = (curr - prev) if prev is not None else None
            pct = ((chg / prev) * 100.0) if (chg is not None and prev) else None

            last_idx = series.index[-1]
            as_of = f"Close: {last_idx.strftime('%Y-%m-%d')}" if hasattr(last_idx, "strftime") else "yfinance"

            results[sym] = {
                "symbol": sym,
                "price": curr,
                "change": chg,
                "pct_change": pct,
                "as_of": as_of,
            }
        except Exception:
            continue

    print(f"  - yfinance loaded {len(results)}/{len(tickers)} tickers: {sorted(results.keys())}")
    return results


# ==============================================================================
# BACKUP FETCHERS (FRED, FINNHUB, FRANKFURTER FX, SGX JSON)
# ==============================================================================

def fetch_finnhub_quote(symbol: str, api_key: str) -> dict[str, Any]:
    url = "https://finnhub.io/api/v1/quote"
    resp = requests.get(
        url,
        params={"symbol": symbol},
        headers={"X-Finnhub-Token": api_key},
        timeout=HTTP_TIMEOUT_SEC,
    )
    resp.raise_for_status()
    data = resp.json()

    price = safe_float(data.get("c"))
    if price is None or price == 0:
        raise ValueError(f"Finnhub returned empty/zero quote for '{symbol}': {data}")

    ts = data.get("t")
    as_of = fmt_sgt(datetime.fromtimestamp(ts, tz=timezone.utc)) if isinstance(ts, (int, float)) and ts > 0 else ""

    return {
        "symbol": symbol,
        "price": price,
        "change": safe_float(data.get("d")),
        "pct_change": safe_float(data.get("dp")),
        "as_of": as_of,
    }


def fetch_fred_latest(series_id: str, api_key: str) -> dict[str, Any]:
    url = "https://api.stlouisfed.org/fred/series/observations"
    params = {
        "series_id": series_id,
        "sort_order": "desc",
        "limit": 12,
        "api_key": api_key,
        "file_type": "json",
    }
    resp = requests.get(url, params=params, timeout=HTTP_TIMEOUT_SEC)
    resp.raise_for_status()
    obs = resp.json().get("observations", [])

    valid = [(o.get("date", ""), safe_float(o.get("value"))) for o in obs]
    valid = [(d, v) for d, v in valid if v is not None]
    if not valid:
        raise ValueError(f"FRED series '{series_id}' returned no numeric values")

    curr_date, curr_val = valid[0]
    prev_val = valid[1][1] if len(valid) >= 2 else None
    chg = (curr_val - prev_val) if prev_val is not None else None
    pct = ((chg / prev_val) * 100.0) if (chg is not None and prev_val) else None

    return {
        "price": curr_val,
        "change": chg,
        "pct_change": pct,
        "as_of": f"Obs: {curr_date}",
    }


def fetch_frankfurter_fx(base: str, symbols: list[str]) -> dict[str, dict[str, Any]]:
    start_d = (datetime.now(timezone.utc).date() - timedelta(days=10)).strftime("%Y-%m-%d")
    url = f"https://api.frankfurter.dev/v1/{start_d}.."
    resp = requests.get(
        url,
        params={"base": base, "symbols": ",".join(symbols)},
        timeout=HTTP_TIMEOUT_SEC,
    )
    resp.raise_for_status()
    rates_by_date = resp.json().get("rates", {})
    dates = sorted(rates_by_date.keys())
    if not dates:
        raise ValueError(f"Frankfurter returned no FX dates for base={base}")

    latest_date = dates[-1]
    prev_date = dates[-2] if len(dates) >= 2 else None

    out: dict[str, dict[str, Any]] = {}
    for sym in symbols:
        curr = safe_float(rates_by_date[latest_date].get(sym))
        prev = safe_float(rates_by_date[prev_date].get(sym)) if prev_date else None
        chg = (curr - prev) if (curr is not None and prev is not None) else None
        pct = ((chg / prev) * 100.0) if (chg is not None and prev) else None
        out[sym] = {
            "pair": f"{base}/{sym}",
            "price": curr,
            "change": chg,
            "pct_change": pct,
            "as_of": f"Ref date: {latest_date}",
        }
    return out


def fetch_sgx_es3() -> dict[str, Any] | None:
    sgx_headers = {
        **BROWSER_HEADERS,
        "Referer": "https://www.sgx.com/securities/securities-prices",
        "Origin": "https://www.sgx.com",
    }
    endpoints = [
        ("https://api.sgx.com/securities/v1.1", {"excludetypes": "bonds", "params": "nc,n,lt,c,p,vl"}),
        ("https://api.sgx.com/securities/v1.1/stocks", {}),
    ]
    for url, params in endpoints:
        try:
            resp = requests.get(url, params=params, headers=sgx_headers, timeout=HTTP_TIMEOUT_SEC)
            resp.raise_for_status()
            payload = resp.json()
            raw_list = payload.get("data", [])
            if isinstance(raw_list, dict):
                raw_list = raw_list.get("prices", []) or raw_list.get("items", [])
            if not isinstance(raw_list, list):
                continue
            for entry in raw_list:
                if not isinstance(entry, dict):
                    continue
                code = str(entry.get("nc") or entry.get("code") or "").upper()
                if code == SGX_STI_ETF_CODE:
                    price = safe_float(entry.get("lt") or entry.get("last"))
                    if price is not None:
                        return {
                            "label": "STI Index (ES3 ETF)",
                            "price": price,
                            "change": safe_float(entry.get("c") or entry.get("chg")),
                            "pct_change": safe_float(entry.get("p") or entry.get("pct")),
                            "unit": "SGD",
                            "decimals": 3,
                            "as_of": "SGX Delayed Snapshot",
                            "tag": "BACKUP · SGX (ES3)",
                        }
        except Exception:
            continue
    return None


# ==============================================================================
# PANEL FETCHERS (YFINANCE PRIMARY + AUTOMATIC BACKUP + CACHE FALLBACK)
# ==============================================================================

def run_panel_with_cache(panel_key: str, fetcher_fn, cache: dict[str, Any]) -> dict[str, Any]:
    try:
        result = fetcher_fn()
        result["status"] = "ok"
        result["stale"] = False
        result["error"] = None
        result["fetched_at"] = fmt_sgt()
        cache[panel_key] = result
        return result
    except Exception as exc:
        err_msg = redact_secrets(f"{type(exc).__name__}: {exc}")
        cached = cache.get(panel_key)
        if cached:
            stale_copy = dict(cached)
            stale_copy["status"] = "stale"
            stale_copy["stale"] = True
            stale_copy["error"] = err_msg
            return stale_copy
        return {
            "status": "error",
            "stale": False,
            "error": err_msg,
            "source": "Unavailable",
            "delayed": False,
            "fetched_at": fmt_sgt(),
            "items": [],
        }


def fetch_us_macro_panel(yf_data: dict[str, dict[str, Any]], usd_myr_rate: float | None = None) -> dict[str, Any]:
    fred_key = get_secret("FRED_API_KEY")
    finnhub_key = get_secret("FINNHUB_API_KEY")
    items = []
    errors = []
    sources_used = set()

    for spec in US_MACRO_SPEC:
        label = spec["label"]
        is_yield = bool(spec.get("is_yield"))
        row = None
        err_parts = []

        # 1. Check yfinance batch result first
        for y_sym in spec.get("yf_symbols") or []:
            if y_sym in yf_data:
                q = yf_data[y_sym]
                row = {
                    "key": spec["key"],
                    "label": label,
                    "price": q["price"],
                    "change": q["change"],
                    "pct_change": q["pct_change"],
                    "unit": spec.get("unit", ""),
                    "decimals": spec.get("decimals", 2),
                    "as_of": q["as_of"],
                    "tag": f"yfinance ({y_sym})",
                    "is_vix": bool(spec.get("is_vix")),
                    "is_yield": is_yield,
                }
                sources_used.add("yfinance (Yahoo)")
                break

        # 2. Fallback to FRED if yfinance did not return this symbol
        if row is None and spec.get("fred_id") and fred_key:
            try:
                q = fetch_fred_latest(spec["fred_id"], fred_key)
                time.sleep(FRED_DELAY_SEC)
                tag = "MONTHLY · FRED" if spec.get("fred_is_monthly") else f"BACKUP · FRED ({spec['fred_id']})"
                row = {
                    "key": spec["key"],
                    "label": label,
                    "price": q["price"],
                    "change": q["change"],
                    "pct_change": q["pct_change"],
                    "unit": spec.get("unit", ""),
                    "decimals": spec.get("decimals", 2),
                    "as_of": q["as_of"],
                    "tag": tag,
                    "is_vix": bool(spec.get("is_vix")),
                    "is_yield": is_yield,
                }
                sources_used.add("FRED Backup")
            except Exception as exc:
                err_parts.append(f"FRED: {redact_secrets(str(exc))}")

        # 3. Fallback to Finnhub ETF proxy if both yfinance and FRED failed
        if row is None and spec.get("finnhub_fallback") and finnhub_key:
            fb_sym = spec["finnhub_fallback"]
            try:
                q = fetch_finnhub_quote(fb_sym, finnhub_key)
                time.sleep(FINNHUB_DELAY_SEC)
                row = {
                    "key": spec["key"],
                    "label": label,
                    "price": q["price"],
                    "change": q["change"],
                    "pct_change": q["pct_change"],
                    "unit": "USD",
                    "decimals": 2,
                    "as_of": q["as_of"],
                    "tag": f"BACKUP PROXY ({fb_sym})",
                    "is_vix": False,
                    "is_yield": False,
                }
                sources_used.add("Finnhub Backup")
            except Exception as exc:
                err_parts.append(f"Finnhub: {redact_secrets(str(exc))}")

        if row:
            if spec.get("show_myr") and usd_myr_rate and row.get("price") is not None:
                myr_equiv = row["price"] * usd_myr_rate
                row["extra_note"] = f"≈ MYR {myr_equiv:,.0f}/MT (USD/MYR {usd_myr_rate:.3f})"
            items.append(row)
        else:
            errors.append(f"{label} ({'; '.join(err_parts) or 'No data'})")
            items.append({
                "key": spec["key"],
                "label": label,
                "price": None,
                "change": None,
                "pct_change": None,
                "unit": spec.get("unit", ""),
                "decimals": 2,
                "as_of": "Unavailable",
                "tag": "ERR",
                "is_vix": False,
                "is_yield": False,
            })

    if all(i["price"] is None for i in items):
        raise RuntimeError("All US Macro feeds failed: " + " | ".join(errors[:2]))

    return {
        "source": " + ".join(sorted(sources_used)),
        "delayed": True,
        "items": items,
        "partial_errors": errors,
    }


def fetch_sg_market_panel(yf_data: dict[str, dict[str, Any]]) -> dict[str, Any]:
    items = []
    notes = []
    sources_used = set()

    # 1. STI Index: yfinance ^STI -> SGX ES3 -> Finnhub EWS
    sti_card = None
    if "^STI" in yf_data:
        q = yf_data["^STI"]
        sti_card = {
            "label": "Straits Times Index (STI)",
            "price": q["price"],
            "change": q["change"],
            "pct_change": q["pct_change"],
            "unit": "",
            "decimals": 2,
            "as_of": q["as_of"],
            "tag": "yfinance (^STI)",
        }
        sources_used.add("yfinance (Yahoo)")
    else:
        sti_card = fetch_sgx_es3()
        if sti_card:
            sources_used.add("SGX JSON Backup")
        else:
            finnhub_key = get_secret("FINNHUB_API_KEY")
            if finnhub_key:
                try:
                    q = fetch_finnhub_quote(SGX_FINNHUB_PROXY, finnhub_key)
                    time.sleep(FINNHUB_DELAY_SEC)
                    sti_card = {
                        "label": "STI Proxy (EWS ETF)",
                        "price": q["price"],
                        "change": q["change"],
                        "pct_change": q["pct_change"],
                        "unit": "USD",
                        "decimals": 2,
                        "as_of": q["as_of"],
                        "tag": f"BACKUP PROXY ({SGX_FINNHUB_PROXY})",
                    }
                    sources_used.add("Finnhub Backup")
                except Exception as exc:
                    notes.append(f"STI unavailable: {redact_secrets(str(exc))}")

    if sti_card:
        items.append(sti_card)

    # 2. SGD/USD & SGD/MYR: yfinance first -> Frankfurter backup
    fx_fallback_needed = []
    for pair_label, y_sym, unit in [("SGD/USD", "SGDUSD=X", "USD"), ("SGD/MYR", "SGDMYR=X", "MYR")]:
        if y_sym in yf_data:
            q = yf_data[y_sym]
            items.append({
                "label": pair_label,
                "price": q["price"],
                "change": q["change"],
                "pct_change": q["pct_change"],
                "unit": unit,
                "decimals": 4,
                "as_of": q["as_of"],
                "tag": f"yfinance ({y_sym})",
            })
            sources_used.add("yfinance (Yahoo)")
        else:
            fx_fallback_needed.append(unit)

    if fx_fallback_needed:
        try:
            fx = fetch_frankfurter_fx("SGD", fx_fallback_needed)
            for sym in fx_fallback_needed:
                f = fx[sym]
                items.append({
                    "label": f["pair"],
                    "price": f["price"],
                    "change": f["change"],
                    "pct_change": f["pct_change"],
                    "unit": sym,
                    "decimals": 4,
                    "as_of": f["as_of"],
                    "tag": "BACKUP · FRANKFURTER",
                })
            sources_used.add("Frankfurter FX Backup")
        except Exception as exc:
            notes.append(f"SGD FX backup failed: {redact_secrets(str(exc))}")

    if not items:
        raise RuntimeError(" | ".join(notes) or "SG market data unavailable")

    return {
        "source": " + ".join(sorted(sources_used)),
        "delayed": True,
        "items": items,
        "notes": notes,
    }


def fetch_my_market_panel(yf_data: dict[str, dict[str, Any]]) -> dict[str, Any]:
    # Try yfinance ^KLSE (actual FBM KLCI index points), fall back to Finnhub EWM proxy
    if "^KLSE" in yf_data:
        q = yf_data["^KLSE"]
        return {
            "source": "yfinance (^KLSE)",
            "delayed": True,
            "items": [{
                "label": "FBM KLCI Index",
                "price": q["price"],
                "change": q["change"],
                "pct_change": q["pct_change"],
                "unit": "",
                "decimals": 2,
                "as_of": q["as_of"],
                "tag": "yfinance (^KLSE)",
            }],
            "notes": [],
        }

    finnhub_key = get_secret("FINNHUB_API_KEY")
    if not finnhub_key:
        raise RuntimeError("yfinance ^KLSE returned no data and FINNHUB_API_KEY is not set")

    q = fetch_finnhub_quote(BURSA_FINNHUB_PROXY, finnhub_key)
    time.sleep(FINNHUB_DELAY_SEC)
    return {
        "source": "Finnhub Backup (EWM ETF Proxy)",
        "delayed": False,
        "items": [{
            "label": "FBM KLCI Proxy (EWM ETF)",
            "price": q["price"],
            "change": q["change"],
            "pct_change": q["pct_change"],
            "unit": "USD",
            "decimals": 2,
            "as_of": q["as_of"],
            "tag": f"BACKUP PROXY ({BURSA_FINNHUB_PROXY})",
        }],
        "notes": ["yfinance ^KLSE unavailable on this run; showing EWM ETF proxy."],
    }


# ==============================================================================
# HIGH-IMPACT NEWS FETCHER & RANKER (US, SG, MY SEPARATE PANELS)
# ==============================================================================

def parse_entry_timestamp(entry: Any) -> float:
    for attr in ("published_parsed", "updated_parsed"):
        parsed = getattr(entry, attr, None)
        if parsed:
            try:
                return time.mktime(parsed)
            except Exception:
                pass
    for attr in ("published", "updated"):
        raw = entry.get(attr)
        if raw:
            try:
                return parsedate_to_datetime(raw).timestamp()
            except Exception:
                pass
    return 0.0


def extract_publisher_and_clean_title(title: str, entry: Any, fallback_source: str) -> tuple[str, str]:
    publisher = fallback_source
    src_obj = entry.get("source")
    if isinstance(src_obj, dict) and src_obj.get("title"):
        publisher = str(src_obj["title"]).strip()
    elif " - " in title and "Google News" in fallback_source:
        parts = title.rsplit(" - ", 1)
        if len(parts[1]) <= 45:
            title, publisher = parts[0].strip(), parts[1].strip()
    if title.endswith(f" - {publisher}"):
        title = title[: -(len(publisher) + 3)].strip()
    return title, publisher


def score_article(title: str, summary: str, publisher: str, ts: float, region: str) -> float:
    title_l = title.lower()
    text_l = f"{title_l} {summary.lower()}"
    pub_l = publisher.lower()
    score = 0.0

    for kw in NEWS_POSITIVE_KEYWORDS[region]:
        if kw in title_l:
            score += 3.5
        elif kw in text_l:
            score += 1.5

    if any(tp in pub_l for tp in TRUSTED_PUBLISHERS):
        score += 3.0

    for neg in NEWS_NEGATIVE_KEYWORDS:
        if neg in text_l:
            score -= 8.0

    if ts > 0:
        age_hours = max(0.0, (time.time() - ts) / 3600.0)
        if age_hours <= 8:
            score += 4.5
        elif age_hours <= 24:
            score += 3.0
        elif age_hours <= 48:
            score += 1.5
        else:
            score -= 2.0

    return score


def deduplicate_and_rank(articles: list[dict[str, Any]], region: str, limit: int = 10) -> list[dict[str, Any]]:
    for a in articles:
        a["score"] = score_article(a["title"], a.get("summary", ""), a.get("source", ""), a.get("ts", 0.0), region)

    articles.sort(key=lambda x: (x["score"], x.get("ts", 0.0)), reverse=True)

    selected: list[dict[str, Any]] = []
    seen_token_sets: list[set[str]] = []

    for a in articles:
        tokens = set(re.findall(r"[a-z0-9]{4,}", a["title"].lower()))
        if not tokens:
            continue
        is_dup = False
        for prev in seen_token_sets:
            overlap = len(tokens & prev) / max(1, min(len(tokens), len(prev)))
            if overlap >= 0.60:
                is_dup = True
                break
        if not is_dup:
            seen_token_sets.append(tokens)
            a["impact"] = "HIGH IMPACT" if a["score"] >= 10.0 else ("KEY MOVE" if a["score"] >= 6.5 else "")
            selected.append(a)
        if len(selected) >= limit:
            break

    return selected


def fetch_rss_list(feed_defs: list[dict[str, str]]) -> tuple[list[dict[str, Any]], list[str]]:
    articles = []
    errors = []
    for fdef in feed_defs:
        try:
            resp = requests.get(fdef["url"], headers=BROWSER_HEADERS, timeout=HTTP_TIMEOUT_SEC, allow_redirects=True)
            resp.raise_for_status()
            parsed = feedparser.parse(resp.content)
            for entry in parsed.entries[:30]:
                raw_title = (entry.get("title") or "").strip()
                link = (entry.get("link") or "").strip()
                if not raw_title or not link:
                    continue
                clean_title, publisher = extract_publisher_and_clean_title(raw_title, entry, fdef["name"])
                ts = parse_entry_timestamp(entry)
                pub_str = fmt_sgt(datetime.fromtimestamp(ts, tz=timezone.utc)) if ts > 0 else ""
                articles.append({
                    "title": clean_title,
                    "url": link,
                    "source": publisher,
                    "summary": (entry.get("summary") or "")[:300],
                    "ts": ts,
                    "published_sgt": pub_str,
                })
            time.sleep(RSS_DELAY_SEC)
        except Exception as exc:
            errors.append(f"{fdef['name']}: {redact_secrets(str(exc))}")
    return articles, errors


def fetch_us_news_panel() -> dict[str, Any]:
    articles, errors = fetch_rss_list(US_RSS_FEEDS)
    sources_used = ["Yahoo Finance", "Google News Finance", "CNBC", "MarketWatch"]

    finnhub_key = get_secret("FINNHUB_API_KEY")
    if finnhub_key:
        try:
            resp = requests.get(
                "https://finnhub.io/api/v1/news",
                params={"category": "general"},
                headers={"X-Finnhub-Token": finnhub_key},
                timeout=HTTP_TIMEOUT_SEC,
            )
            resp.raise_for_status()
            data = resp.json()
            if isinstance(data, list):
                for item in data[:40]:
                    title = (item.get("headline") or "").strip()
                    link = (item.get("url") or "").strip()
                    if not title or not link:
                        continue
                    ts = float(item.get("datetime") or 0)
                    pub_str = fmt_sgt(datetime.fromtimestamp(ts, tz=timezone.utc)) if ts > 0 else ""
                    articles.append({
                        "title": title,
                        "url": link,
                        "source": item.get("source") or "Finnhub",
                        "summary": (item.get("summary") or "")[:300],
                        "ts": ts,
                        "published_sgt": pub_str,
                    })
                sources_used.append("Finnhub News")
            time.sleep(FINNHUB_DELAY_SEC)
        except Exception as exc:
            errors.append(f"Finnhub News: {redact_secrets(str(exc))}")

    if not articles:
        raise RuntimeError("No US news fetched: " + "; ".join(errors))

    return {
        "source": " · ".join(sources_used),
        "delayed": False,
        "items": deduplicate_and_rank(articles, region="us", limit=10),
        "notes": errors,
    }


def fetch_region_news_panel(feeds: list[dict[str, str]], region: str, source_label: str) -> dict[str, Any]:
    articles, errors = fetch_rss_list(feeds)
    if not articles:
        raise RuntimeError(f"No {region.upper()} news fetched: " + "; ".join(errors))
    return {
        "source": source_label,
        "delayed": False,
        "items": deduplicate_and_rank(articles, region=region, limit=10),
        "notes": errors,
    }


# ==============================================================================
# HTML RENDERING (2 SECTIONS: US MACRO | SG & MY — LIGHT/DARK, MOBILE-READY)
# ==============================================================================

def render_panel_header(title: str, panel: dict[str, Any]) -> str:
    badges = []
    if panel.get("delayed"):
        badges.append('<span class="badge badge-warn">DELAYED / EOD</span>')
    if panel.get("stale"):
        badges.append('<span class="badge badge-stale">STALE (CACHED)</span>')
    if panel.get("status") == "error":
        badges.append('<span class="badge badge-err">UNAVAILABLE</span>')

    source = html.escape(str(panel.get("source", "Unknown")))
    updated = html.escape(str(panel.get("fetched_at", "—")))

    return f"""
    <div class="panel-head">
      <div class="panel-title-row">
        <h3>{html.escape(title)}</h3>
        <div class="badges">{''.join(badges)}</div>
      </div>
      <div class="panel-meta">
        <span>Source: <strong>{source}</strong></span>
        <span>Updated: {updated}</span>
      </div>
    </div>
    """


def render_error_banner(panel: dict[str, Any]) -> str:
    blocks = []
    if panel.get("status") == "error":
        err = html.escape(str(panel.get("error") or "Unknown error"))
        blocks.append(f'<div class="alert alert-err"><strong>Data unavailable:</strong> {err}</div>')
    elif panel.get("stale"):
        err = html.escape(str(panel.get("error") or "Fetch failed"))
        blocks.append(
            f'<div class="alert alert-warn"><strong>Showing cached (stale) data.</strong> '
            f'Latest refresh failed: {err}</div>'
        )
    for note in (panel.get("notes") or []) + (panel.get("partial_errors") or []):
        blocks.append(f'<div class="alert alert-info">{html.escape(str(note))}</div>')
    return "".join(blocks)


def render_metric_card(it: dict[str, Any]) -> str:
    decimals = int(it.get("decimals", 2))
    unit = it.get("unit", "")
    val_str = fmt_num(it.get("price"), decimals=decimals)
    if unit == "%" and it.get("price") is not None:
        val_str += "%"
    elif unit and it.get("price") is not None:
        val_str = f"{val_str} <span class='unit'>{html.escape(unit)}</span>"

    chg = it.get("change")
    pct = it.get("pct_change")
    cls = change_class(chg)

    if it.get("is_yield") and chg is not None:
        chg_str = f"{fmt_signed(chg * 100.0, decimals=1, suffix=' bps')} ({fmt_signed(pct, suffix='%')})"
    else:
        chg_str = f"{fmt_signed(chg, decimals=decimals)} ({fmt_signed(pct, suffix='%')})"

    extra_html = ""
    if it.get("is_vix"):
        v_lbl, v_cls, v_pct = vix_sentiment(it.get("price"))
        extra_html = f"""
        <div class="vix-wrap">
          <div class="vix-bar"><div class="vix-pin" style="left:{v_pct}%;"></div></div>
          <div class="vix-lbl {v_cls}">Sentiment: <strong>{v_lbl}</strong></div>
        </div>
        """
    elif it.get("extra_note"):
        extra_html = f'<div class="metric-extra">{html.escape(str(it["extra_note"]))}</div>'

    return f"""
    <div class="metric-card">
      <div class="metric-top">
        <span class="metric-label">{html.escape(str(it['label']))}</span>
        <span class="mini-tag">{html.escape(str(it.get('tag') or ''))}</span>
      </div>
      <div class="metric-val">{val_str}</div>
      <div class="metric-chg {cls}">{chg_str}</div>
      {extra_html}
      <div class="metric-sub">{html.escape(str(it.get('as_of') or ''))}</div>
    </div>
    """


def render_cards_panel(title: str, panel: dict[str, Any]) -> str:
    body = render_error_banner(panel)
    if panel.get("status") != "error":
        cards = "".join(render_metric_card(it) for it in panel.get("items", []))
        body += f'<div class="cards-grid">{cards}</div>'
    return f'<section class="panel">{render_panel_header(title, panel)}{body}</section>'


def render_news_panel(title: str, panel: dict[str, Any]) -> str:
    body = render_error_banner(panel)
    if panel.get("status") != "error":
        lis = []
        for idx, it in enumerate(panel.get("items", []), start=1):
            t = html.escape(it["title"])
            u = html.escape(it["url"])
            src = html.escape(it["source"])
            pub = html.escape(it.get("published_sgt") or "")
            imp = it.get("impact") or ""
            imp_badge = f'<span class="imp-tag">{html.escape(imp)}</span>' if imp else ""
            lis.append(f"""
            <li class="news-item">
              <span class="news-rank">{idx:02d}</span>
              <div class="news-body">
                <a href="{u}" target="_blank" rel="noopener noreferrer">{t}</a>
                <div class="news-meta">{imp_badge}<strong>{src}</strong>{(' · ' + pub) if pub else ''}</div>
              </div>
            </li>
            """)
        body += f'<ol class="news-list">{"".join(lis)}</ol>'
    return f'<section class="panel">{render_panel_header(title, panel)}{body}</section>'


def build_html(data: dict[str, Any]) -> str:
    generated_at = html.escape(fmt_sgt())

    us_col = (
        render_cards_panel("US Macro & Commodities", data["us_macro"])
        + render_news_panel("Top 10 High-Impact US Investment News", data["us_news"])
    )
    sgmy_col = (
        render_cards_panel("Singapore — STI & Currencies", data["sg_market"])
        + render_news_panel("Top 10 High-Impact SG Investment News", data["sg_news"])
        + render_cards_panel("Malaysia — FBM KLCI", data["my_market"])
        + render_news_panel("Top 10 High-Impact MY Investment News", data["my_news"])
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Morning Market Brief — {generated_at}</title>
<style>
  :root {{
    --bg: #f4f6f9;
    --surface: #ffffff;
    --surface-2: #f8fafc;
    --border: #e2e8f0;
    --text: #0f172a;
    --muted: #64748b;
    --up: #15803d;
    --down: #b91c1c;
    --warn-bg: #fef3c7;
    --warn-fg: #92400e;
    --err-bg: #fee2e2;
    --err-fg: #991b1b;
    --info-bg: #eff6ff;
    --info-fg: #1e40af;
    --accent: #2563eb;
  }}
  @media (prefers-color-scheme: dark) {{
    :root:not([data-theme="light"]) {{
      --bg: #0b1120;
      --surface: #111827;
      --surface-2: #1e293b;
      --border: #263244;
      --text: #f1f5f9;
      --muted: #94a3b8;
      --up: #4ade80;
      --down: #f87171;
      --warn-bg: #451a03;
      --warn-fg: #fcd34d;
      --err-bg: #450a0a;
      --err-fg: #fca5a5;
      --info-bg: #172554;
      --info-fg: #93c5fd;
      --accent: #60a5fa;
    }}
  }}
  :root[data-theme="dark"] {{
    --bg: #0b1120;
    --surface: #111827;
    --surface-2: #1e293b;
    --border: #263244;
    --text: #f1f5f9;
    --muted: #94a3b8;
    --up: #4ade80;
    --down: #f87171;
    --warn-bg: #451a03;
    --warn-fg: #fcd34d;
    --err-bg: #450a0a;
    --err-fg: #fca5a5;
    --info-bg: #172554;
    --info-fg: #93c5fd;
    --accent: #60a5fa;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.45;
  }}
  header {{
    position: sticky;
    top: 0;
    z-index: 10;
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    padding: 14px 20px;
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 10px;
  }}
  header h1 {{ margin: 0; font-size: 1.2rem; letter-spacing: -0.01em; }}
  .header-right {{ display: flex; align-items: center; gap: 12px; font-size: 0.85rem; color: var(--muted); }}
  .theme-btn {{
    border: 1px solid var(--border);
    background: var(--surface-2);
    color: var(--text);
    padding: 5px 10px;
    border-radius: 6px;
    cursor: pointer;
    font-size: 0.8rem;
  }}
  main {{
    max-width: 1480px;
    margin: 0 auto;
    padding: 18px 16px 40px;
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 20px;
  }}
  @media (max-width: 960px) {{
    main {{ grid-template-columns: 1fr; }}
  }}
  .region-title {{
    margin: 0 0 12px;
    font-size: 0.9rem;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    color: var(--muted);
    border-bottom: 2px solid var(--border);
    padding-bottom: 6px;
  }}
  .panel {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 16px;
    margin-bottom: 18px;
  }}
  .panel-head {{ margin-bottom: 12px; }}
  .panel-title-row {{ display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; }}
  .panel-head h3 {{ margin: 0; font-size: 1.02rem; }}
  .panel-meta {{
    margin-top: 4px;
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    font-size: 0.77rem;
    color: var(--muted);
  }}
  .badges {{ display: flex; gap: 6px; flex-wrap: wrap; }}
  .badge {{
    font-size: 0.68rem;
    font-weight: 700;
    padding: 2px 7px;
    border-radius: 999px;
    letter-spacing: 0.03em;
  }}
  .badge-warn {{ background: var(--warn-bg); color: var(--warn-fg); }}
  .badge-stale {{ background: var(--warn-bg); color: var(--warn-fg); border: 1px solid currentColor; }}
  .badge-err {{ background: var(--err-bg); color: var(--err-fg); }}
  .mini-tag {{
    font-size: 0.66rem;
    padding: 1px 5px;
    border-radius: 4px;
    background: var(--surface);
    border: 1px solid var(--border);
    color: var(--muted);
    font-weight: 600;
    white-space: nowrap;
  }}
  .imp-tag {{
    display: inline-block;
    font-size: 0.65rem;
    font-weight: 700;
    padding: 1px 5px;
    border-radius: 4px;
    margin-right: 6px;
    background: var(--info-bg);
    color: var(--info-fg);
  }}
  .alert {{
    font-size: 0.8rem;
    padding: 8px 11px;
    border-radius: 7px;
    margin-bottom: 10px;
    word-break: break-word;
  }}
  .alert-err {{ background: var(--err-bg); color: var(--err-fg); }}
  .alert-warn {{ background: var(--warn-bg); color: var(--warn-fg); }}
  .alert-info {{ background: var(--info-bg); color: var(--info-fg); }}
  .cards-grid {{
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(190px, 1fr));
    gap: 10px;
  }}
  .metric-card {{
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 11px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
  }}
  .metric-top {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 6px; }}
  .metric-label {{ font-size: 0.8rem; color: var(--muted); font-weight: 600; }}
  .metric-val {{ font-size: 1.24rem; font-weight: 700; margin-top: 6px; font-variant-numeric: tabular-nums; }}
  .unit {{ font-size: 0.72rem; font-weight: 500; color: var(--muted); }}
  .metric-chg {{ font-size: 0.82rem; font-weight: 600; margin-top: 2px; font-variant-numeric: tabular-nums; }}
  .metric-extra {{ font-size: 0.72rem; color: var(--muted); margin-top: 4px; }}
  .metric-sub {{ font-size: 0.71rem; color: var(--muted); margin-top: 5px; }}
  .up {{ color: var(--up); }}
  .down {{ color: var(--down); }}
  .flat {{ color: var(--muted); }}
  .vix-wrap {{ margin-top: 6px; }}
  .vix-bar {{
    position: relative;
    height: 6px;
    border-radius: 999px;
    background: linear-gradient(90deg, #16a34a 0%, #84cc16 25%, #eab308 50%, #f97316 75%, #dc2626 100%);
  }}
  .vix-pin {{
    position: absolute;
    top: -3px;
    width: 4px;
    height: 12px;
    background: var(--text);
    border-radius: 2px;
    transform: translateX(-50%);
  }}
  .vix-lbl {{ font-size: 0.73rem; margin-top: 4px; }}
  .news-list {{ list-style: none; padding: 0; margin: 0; }}
  .news-item {{
    display: flex;
    gap: 10px;
    padding: 9px 0;
    border-bottom: 1px solid var(--border);
  }}
  .news-item:last-child {{ border-bottom: none; }}
  .news-rank {{ font-size: 0.78rem; font-weight: 700; color: var(--muted); min-width: 22px; padding-top: 2px; }}
  .news-body a {{ color: var(--text); text-decoration: none; font-weight: 500; font-size: 0.9rem; }}
  .news-body a:hover {{ color: var(--accent); text-decoration: underline; }}
  .news-meta {{ font-size: 0.74rem; color: var(--muted); margin-top: 3px; }}
  footer {{
    text-align: center;
    font-size: 0.76rem;
    color: var(--muted);
    padding: 12px 16px 28px;
  }}
</style>
</head>
<body>
<header>
  <h1>Morning Market Brief</h1>
  <div class="header-right">
    <span>Generated: <strong>{generated_at}</strong></span>
    <button class="theme-btn" id="themeToggle" type="button">Toggle Light/Dark</button>
  </div>
</header>
<main>
  <div class="region-col">
    <h2 class="region-title">United States — Macro &amp; News</h2>
    {us_col}
  </div>
  <div class="region-col">
    <h2 class="region-title">Singapore &amp; Malaysia</h2>
    {sgmy_col}
  </div>
</main>
<footer>
  Static morning snapshot generated via GitHub Actions. No live API calls or API keys are embedded in this file.
</footer>
<script>
  (function () {{
    var root = document.documentElement;
    var btn = document.getElementById("themeToggle");
    var saved = localStorage.getItem("brief-theme");
    if (saved) root.setAttribute("data-theme", saved);
    btn.addEventListener("click", function () {{
      var dark = root.getAttribute("data-theme") === "dark" ||
        (!root.getAttribute("data-theme") && window.matchMedia("(prefers-color-scheme: dark)").matches);
      var next = dark ? "light" : "dark";
      root.setAttribute("data-theme", next);
      localStorage.setItem("brief-theme", next);
    }});
  }})();
</script>
</body>
</html>
"""


# ==============================================================================
# MAIN ENTRYPOINT
# ==============================================================================

def main() -> None:
    cache = load_cache()
    print(f"[{fmt_sgt()}] Fetching market data (yfinance={HAS_YFINANCE})...")

    # Single batch yfinance download for all indices, futures, and FX
    yf_data = fetch_yfinance_batch(YFINANCE_BATCH_TICKERS)

    # USD/MYR rate for optional MYR/MT conversion on the FCPO card
    usd_myr_rate = yf_data["MYR=X"]["price"] if "MYR=X" in yf_data else None
    if usd_myr_rate is None:
        try:
            usd_myr_rate = fetch_frankfurter_fx("USD", ["MYR"])["MYR"]["price"]
        except Exception:
            usd_myr_rate = None

    data = {
        "us_macro": run_panel_with_cache("us_macro", lambda: fetch_us_macro_panel(yf_data, usd_myr_rate), cache),
        "us_news": run_panel_with_cache("us_news", fetch_us_news_panel, cache),
        "sg_market": run_panel_with_cache("sg_market", lambda: fetch_sg_market_panel(yf_data), cache),
        "sg_news": run_panel_with_cache(
            "sg_news",
            lambda: fetch_region_news_panel(SG_RSS_FEEDS, "sg", "Yahoo Finance SG · Google News SG · CNA · Straits Times"),
            cache,
        ),
        "my_market": run_panel_with_cache("my_market", lambda: fetch_my_market_panel(yf_data), cache),
        "my_news": run_panel_with_cache(
            "my_news",
            lambda: fetch_region_news_panel(MY_RSS_FEEDS, "my", "Yahoo Finance MY · Google News MY · Malay Mail"),
            cache,
        ),
    }

    save_cache(cache)
    html_output = build_html(data)
    OUTPUT_HTML.write_text(html_output, encoding="utf-8")

    for k, v in data.items():
        print(f"  - {k:12s}: {v['status']} ({v.get('source', '')})")
    print(f"\nWrote standalone dashboard to: {OUTPUT_HTML}")


if __name__ == "__main__":
    main()
