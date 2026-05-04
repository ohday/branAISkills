#!/usr/bin/env python3
"""Stock name resolution with three-layer fallback strategy.

Layer 1: Local cache mapping (stock_map.json) — ~0ms
Layer 2: AKShare full A-share list search — ~9s (cached to stock_list_cache.json)
Layer 3: SearXNG web search — ~2s
"""

import json
import os
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional, Tuple, List

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
CONFIG_DIR = SKILL_DIR / "config"


def load_json(filepath: Path) -> dict:
    try:
        with open(filepath, "r") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def load_defaults() -> dict:
    return load_json(CONFIG_DIR / "defaults.json")


def resolve_stock(user_input: str) -> Tuple[Optional[str], Optional[str], Optional[str], Optional[str]]:
    """Resolve a fuzzy stock name to code, name, market, and source.

    Returns:
        (code, name, market, source) or (None, None, None, error_message)
    """
    user_input = user_input.strip()

    # Detect if input is already a stock code
    if _is_exact_code(user_input):
        return _lookup_by_code(user_input)

    config = load_defaults()

    # Layer 1: Local cache
    code, name, market = _search_cache(user_input)
    if code:
        return code, name, market, "cache"

    # Layer 2: AKShare A-share list
    code, name, market = _search_akshare(user_input, config)
    if code:
        return code, name, market, "akshare"

    # If looks like HK/US stock name, tell user to provide code
    if _looks_hk_us(user_input):
        return None, None, None, "港股和美股暂不支持模糊搜索，请提供精确代码（如 00700、AAPL）"

    # Layer 3: SearXNG
    code, name, market = _search_searxng(user_input, config)
    if code:
        return code, name, market, "searxng"

    return None, None, None, f"未找到与「{user_input}」匹配的股票，请提供精确的股票代码"


def _is_exact_code(text: str) -> bool:
    """Check if input is already a stock code."""
    text = text.strip().upper()
    if re.match(r"^\d{6}$", text):
        return True
    if re.match(r"^\d{5}$", text):
        return True
    if re.match(r"^[A-Z]{1,5}$", text):
        return True
    return False


def _lookup_by_code(code: str) -> Tuple[Optional[str], Optional[str], Optional[str], Optional[str]]:
    """Look up a stock by exact code via AKShare."""
    code = code.strip().upper()
    # First check cache
    stock_map = load_json(CONFIG_DIR / "stock_map.json")
    for k, v in stock_map.items():
        if v.get("code", "").upper() == code:
            return v["code"], v["name"], v.get("market", "A股"), "cache"

    # Try AKShare realtime
    try:
        import akshare as ak
        df = ak.stock_info_a_code_name()
        match = df[df["code"] == code]
        if not match.empty:
            row = match.iloc[0]
            return row["code"], row["name"], "A股", "akshare"
    except Exception:
        pass

    return code, f"股票{code}", "A股", "direct"


def _search_cache(query: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Search local stock_map.json for fuzzy matches."""
    stock_map = load_json(CONFIG_DIR / "stock_map.json")
    query_lower = query.lower().strip()

    # Exact key match
    if query in stock_map:
        v = stock_map[query]
        return v["code"], v["name"], v.get("market", "A股")

    # Substring match in keys
    for key, v in stock_map.items():
        if query_lower in key.lower() or key.lower() in query_lower:
            return v["code"], v["name"], v.get("market", "A股")

    # Substring match in names
    for key, v in stock_map.items():
        name = v.get("name", "")
        if query_lower in name.lower():
            return v["code"], v["name"], v.get("market", "A股")

    return None, None, None


def _search_akshare(query: str, config: dict) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Search the AKShare A-share stock list with caching."""
    cache_file = SCRIPT_DIR / "stock_list_cache.json"
    cache_ttl = timedelta(hours=config.get("cache", {}).get("stock_list_ttl_hours", 24))
    stocks = None

    # Try cache
    if cache_file.exists():
        try:
            cache_data = load_json(cache_file)
            cache_time = datetime.fromisoformat(cache_data.get("cached_at", "2000-01-01"))
            if datetime.now() - cache_time < cache_ttl:
                stocks = cache_data.get("stocks", [])
        except Exception:
            pass

    # Refresh cache if needed
    if stocks is None:
        try:
            import akshare as ak
            df = ak.stock_info_a_code_name()
            stocks = [{"code": r["code"], "name": r["name"]} for _, r in df.iterrows()]
            with open(cache_file, "w") as f:
                json.dump({"cached_at": datetime.now().isoformat(), "stocks": stocks}, f, ensure_ascii=False)
        except Exception as e:
            if stocks is None:
                return None, None, None

    if not stocks:
        return None, None, None

    # Fuzzy search
    query_lower = query.lower()
    matches = []
    for s in stocks:
        name = s["name"]
        code = s["code"]
        score = 0
        if query in name:
            score = 100
        elif query_lower in name.lower():
            score = 80
        elif all(c in name for c in query if c.strip()):
            score = 50
        elif query in code:
            score = 90
        if score > 0:
            matches.append((score, s))

    matches.sort(key=lambda x: x[0], reverse=True)

    if len(matches) == 1:
        s = matches[0][1]
        return s["code"], s["name"], "A股"

    if len(matches) > 1 and len(matches) <= 5:
        # Return the top match but note there are alternatives
        s = matches[0][1]
        return s["code"], s["name"], "A股"

    return None, None, None


def _looks_hk_us(query: str) -> bool:
    """Heuristic: does the query look like a non-A-share stock name?"""
    hk_us_hints = ["港股", "美股", "纳斯达克", "纽交所", "港交所", "恒生", "道琼斯"]
    query_lower = query.lower()
    return any(hint in query_lower for hint in hk_us_hints)


def _search_searxng(query: str, config: dict) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Search via SearXNG as last resort."""
    searxng_url = config.get("searxng", {}).get("base_url", "http://localhost:8080")
    try:
        import urllib.request
        import urllib.parse
        search_query = f"{query} 股票代码 A股"
        url = f"{searxng_url}/search?q={urllib.parse.quote(search_query)}&format=json&language=zh-CN"
        req = urllib.request.Request(url, headers={"User-Agent": "OpenClaw/1.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode())
        results = data.get("results", [])

        for r in results[:5]:
            title = r.get("title", "")
            snippet = r.get("content", "")
            text = f"{title} {snippet}"
            # Look for stock code patterns (6-digit codes are A-share)
            codes = re.findall(r"\b(\d{6})\b", text)
            if codes:
                code = codes[0]
                # Try AKShare to get the name for this code
                try:
                    import akshare as ak
                    df = ak.stock_info_a_code_name()
                    match = df[df["code"] == code]
                    if not match.empty:
                        row = match.iloc[0]
                        return code, row["name"], "A股"
                except Exception:
                    pass
                return code, f"股票{code}", "A股"
    except Exception:
        pass

    return None, None, None


def get_multi_matches(query: str) -> List[dict]:
    """Return all matching candidates for disambiguation."""
    config = load_defaults()
    stocks = _load_stock_list(config)
    if not stocks:
        return []

    query_lower = query.lower()
    matches = []
    for s in stocks:
        if query_lower in s["name"].lower() or query in s["code"]:
            matches.append({**s, "market": "A股"})

    return matches[:5]


def _load_stock_list(config: dict) -> list:
    """Load stock list with cache support."""
    cache_file = SCRIPT_DIR / "stock_list_cache.json"
    cache_ttl = timedelta(hours=config.get("cache", {}).get("stock_list_ttl_hours", 24))

    if cache_file.exists():
        try:
            cache_data = load_json(cache_file)
            cache_time = datetime.fromisoformat(cache_data.get("cached_at", "2000-01-01"))
            if datetime.now() - cache_time < cache_ttl:
                return cache_data.get("stocks", [])
        except Exception:
            pass

    # Refresh
    try:
        import akshare as ak
        df = ak.stock_info_a_code_name()
        stocks = [{"code": r["code"], "name": r["name"]} for _, r in df.iterrows()]
        with open(cache_file, "w") as f:
            json.dump({"cached_at": datetime.now().isoformat(), "stocks": stocks}, f, ensure_ascii=False)
        return stocks
    except Exception:
        return []


def is_cache_valid(config: dict = None) -> bool:
    """Check if the stock list cache is still valid."""
    if config is None:
        config = load_defaults()
    cache_file = SCRIPT_DIR / "stock_list_cache.json"
    cache_ttl = timedelta(hours=config.get("cache", {}).get("stock_list_ttl_hours", 24))

    if not cache_file.exists():
        return False
    try:
        cache_data = load_json(cache_file)
        cache_time = datetime.fromisoformat(cache_data.get("cached_at", "2000-01-01"))
        return datetime.now() - cache_time < cache_ttl
    except Exception:
        return False


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python stock_resolver.py <stock name or code>")
        sys.exit(1)

    query = " ".join(sys.argv[1:])
    t0 = time.time()
    code, name, market, source = resolve_stock(query)

    if code:
        print(f"✅ {name} ({code}) | 市场: {market} | 来源: {source} | 耗时: {time.time() - t0:.1f}s")
    else:
        print(f"❌ {source} | 耗时: {time.time() - t0:.1f}s")
        sys.exit(1)
