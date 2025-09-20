import os
import asyncio
import logging
from typing import Optional, Dict

import requests

try:
    import aiohttp  # type: ignore
except Exception:  # pragma: no cover
    aiohttp = None


log = logging.getLogger("prices")

COINGECKO_SIMPLE_PRICE = "https://api.coingecko.com/api/v3/simple/price"
COINMARKETCAP_QUOTES = "https://pro-api.coinmarketcap.com/v1/cryptocurrency/quotes/latest"

# Map common coin slugs -> symbols for CMC
SLUG_TO_SYMBOL: Dict[str, str] = {
    "solana": "SOL",
    "litecoin": "LTC",
    "bitcoin": "BTC",
    "ethereum": "ETH",
}

_provider_toggle = 0  # 0 => try Gecko first, 1 => try CMC first


def _next_provider_order() -> tuple[str, str]:
    global _provider_toggle
    _provider_toggle = 1 - _provider_toggle
    return ("gecko", "cmc") if _provider_toggle == 0 else ("cmc", "gecko")


def _get_cmc_key() -> Optional[str]:
    return os.getenv("COIN_MARKET_CAP_API") or os.getenv("COINMARKETCAP_API_KEY")


def _fetch_from_gecko_sync(coin_slug: str, vs_currency: str) -> Optional[float]:
    try:
        resp = requests.get(
            COINGECKO_SIMPLE_PRICE,
            params={"ids": coin_slug.lower(), "vs_currencies": vs_currency.lower()},
            timeout=10,
        )
        if resp.status_code == 429:
            log.warning("CoinGecko 429 rate limit for %s", coin_slug)
        resp.raise_for_status()
        data = resp.json() or {}
        val = data.get(coin_slug.lower(), {}).get(vs_currency.lower())
        return float(val) if val is not None else None
    except Exception as e:
        log.debug("Gecko sync fetch failed for %s: %s", coin_slug, e)
        return None


def _fetch_from_cmc_sync(coin_slug: str, vs_currency: str) -> Optional[float]:
    try:
        api_key = _get_cmc_key()
        if not api_key:
            return None
        symbol = SLUG_TO_SYMBOL.get(coin_slug.lower())
        if not symbol:
            return None
        headers = {"X-CMC_PRO_API_KEY": api_key}
        resp = requests.get(
            COINMARKETCAP_QUOTES,
            params={"symbol": symbol, "convert": vs_currency.upper()},
            headers=headers,
            timeout=10,
        )
        if resp.status_code == 429:
            log.warning("CoinMarketCap 429 rate limit for %s", symbol)
        resp.raise_for_status()
        data = resp.json() or {}
        d = (data.get("data") or {}).get(symbol) or {}
        q = (d.get("quote") or {}).get(vs_currency.upper()) or {}
        price = q.get("price")
        return float(price) if price is not None else None
    except Exception as e:
        log.debug("CMC sync fetch failed for %s: %s", coin_slug, e)
        return None


def fetch_price_sync(coin_slug: str, vs_currency: str = "usd") -> Optional[float]:
    primary, secondary = _next_provider_order()
    for provider in (primary, secondary):
        val = (
            _fetch_from_gecko_sync(coin_slug, vs_currency)
            if provider == "gecko"
            else _fetch_from_cmc_sync(coin_slug, vs_currency)
        )
        if val is not None and val > 0:
            log.info("price_sync provider=%s coin=%s %s=%.6f", provider, coin_slug, vs_currency.lower(), val)
            return val
    return None


async def _fetch_from_gecko_async(session: "aiohttp.ClientSession", coin_slug: str, vs_currency: str) -> Optional[float]:
    try:
        async with session.get(
            COINGECKO_SIMPLE_PRICE,
            params={"ids": coin_slug.lower(), "vs_currencies": vs_currency.lower()},
            timeout=15,
        ) as resp:
            if resp.status == 429:
                log.warning("CoinGecko 429 rate limit for %s", coin_slug)
            resp.raise_for_status()
            data = await resp.json()
        val = (data or {}).get(coin_slug.lower(), {}).get(vs_currency.lower())
        return float(val) if val is not None else None
    except Exception as e:
        log.debug("Gecko async fetch failed for %s: %s", coin_slug, e)
        return None


async def _fetch_from_cmc_async(session: "aiohttp.ClientSession", coin_slug: str, vs_currency: str) -> Optional[float]:
    try:
        api_key = _get_cmc_key()
        if not api_key:
            return None
        symbol = SLUG_TO_SYMBOL.get(coin_slug.lower())
        if not symbol:
            return None
        headers = {"X-CMC_PRO_API_KEY": api_key}
        async with session.get(
            COINMARKETCAP_QUOTES,
            params={"symbol": symbol, "convert": vs_currency.upper()},
            headers=headers,
            timeout=15,
        ) as resp:
            if resp.status == 429:
                log.warning("CoinMarketCap 429 rate limit for %s", symbol)
            resp.raise_for_status()
            data = await resp.json()
        d = (data.get("data") or {}).get(symbol) or {}
        q = (d.get("quote") or {}).get(vs_currency.upper()) or {}
        price = q.get("price")
        return float(price) if price is not None else None
    except Exception as e:
        log.debug("CMC async fetch failed for %s: %s", coin_slug, e)
        return None


async def fetch_price_async(coin_slug: str, vs_currency: str = "usd", session: Optional["aiohttp.ClientSession"] = None) -> Optional[float]:
    if aiohttp is None:
        # Fallback to sync in thread if aiohttp unavailable
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, fetch_price_sync, coin_slug, vs_currency)

    owns = False
    if session is None:
        session = aiohttp.ClientSession()
        owns = True
    try:
        primary, secondary = _next_provider_order()
        for provider in (primary, secondary):
            val = (
                await _fetch_from_gecko_async(session, coin_slug, vs_currency)
                if provider == "gecko"
                else await _fetch_from_cmc_async(session, coin_slug, vs_currency)
            )
            if val is not None and val > 0:
                log.info("price_async provider=%s coin=%s %s=%.6f", provider, coin_slug, vs_currency.lower(), val)
                return val
        return None
    finally:
        if owns:
            try:
                await session.close()
            except Exception:
                pass


