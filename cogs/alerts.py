# cogs/alerts.py
import discord
from discord.ext import commands, tasks
import aiohttp, asyncio, time, re

from database import ensure_alerts_table_now, alert_add, alert_list, alert_delete, alert_all

# Use coinlib.io API (already configured in main.py)
COINLIB_BASE = "https://coinlib.io/api/v1"
COINLIB_KEY = "3b02ee2f949b0228"  # your key
CACHE_TTL = 120
ALERT_CHECK_INTERVAL = 30
MAX_ALERTS_PER_USER = 5


def parse_amount(s: str) -> float:
    """Parse amounts like 11.1k, 2m, 500 -> 11100.0, 2000000.0, 500.0"""
    s = s.lower().replace(",", "").strip()
    match = re.match(r"^(\d+(\.\d+)?)([km]?)$", s)
    if not match:
        raise ValueError("Invalid amount format")
    num = float(match.group(1))
    suffix = match.group(3)
    if suffix == "k":
        num *= 1_000
    elif suffix == "m":
        num *= 1_000_000
    return num


class Alerts(commands.Cog):

    def __init__(self, bot):
        self.bot = bot
        self._price_cache = {}
        self.session = aiohttp.ClientSession()
        ensure_alerts_table_now()
        self.alert_loop.start()

    def cog_unload(self):
        self.alert_loop.cancel()
        asyncio.create_task(self.session.close())

    async def fetch_price(self, coin: str, currency: str = "usd") -> float:
        """Fetch coin price with cache using coinlib.io API."""
        key = f"{coin.lower()}-{currency.lower()}"
        now = time.time()

        if key in self._price_cache:
            ts, val = self._price_cache[key]
            if now - ts < CACHE_TTL:
                return val

        try:
            # Use coinlib.io API
            params = {
                "key": COINLIB_KEY,
                "symbol": coin.upper(),
                "pref": currency.upper()
            }
            async with self.session.get(f"{COINLIB_BASE}/coin",
                                        params=params,
                                        timeout=15) as resp:
                resp.raise_for_status()
                data = await resp.json()

                # coinlib returns either a single object or {"coins":[...]}
                coin_data = None
                if isinstance(data, dict) and data.get("symbol"):
                    coin_data = data
                elif isinstance(data, dict) and isinstance(
                        data.get("coins"), list) and data["coins"]:
                    coin_data = data["coins"][0]

                if coin_data and coin_data.get("price"):
                    val = float(coin_data["price"])
                else:
                    raise ValueError(f"Price not found for {coin.upper()}")

        except Exception as e:
            # Fallback to old method if coinlib fails
            try:
                params = {
                    "ids": coin.lower(),
                    "vs_currencies": currency.lower()
                }
                async with self.session.get(
                        "https://api.coingecko.com/api/v3/simple/price",
                        params=params,
                        timeout=15) as resp:
                    resp.raise_for_status()
                    data = await resp.json()
                    val = float(
                        data.get(coin.lower(), {}).get(currency.lower(), 0.0))
            except Exception:
                raise ValueError(
                    f"Could not fetch price for {coin.upper()} from any source"
                )

        self._price_cache[key] = (now, val)
        return val

    async def fetch_json(self, url, **params):
        async with self.session.get(url, params=params, timeout=15) as resp:
            resp.raise_for_status()
            return await resp.json()

    # ========== Main Command Group ==========

    @commands.group(name="alert", invoke_without_command=True)
    async def alert_group(self, ctx, coin: str = None, amount: str = None):
        """
        Crypto Trader Assistant

        📌 Usage:
          !alert <coin> <amount>  → set price alert
          !alert list             → list alerts
          !alert remove <id>      → remove alert
          !alert clear            → clear all alerts
          !alert price <coin>     → current price
          !alert chart <coin>     → mini price chart
          !alert trend <coin>     → 24h % change, high/low
          !alert volume <coin>    → 24h volume
          !alert top              → top 10 coins by market cap
          !alert gas              → ETH gas fees
          !alert btcdom           → Bitcoin dominance
          !alert fear             → Fear & Greed index
          !alert convert <amt> <coin1> <coin2> → coin conversion
          !alert news             → crypto news
          !alert help             → show all commands
        """
        if coin is None:
            return await ctx.send(str(self.alert_group.help))

        # user typed: !alert <coin> <amount>
        try:
            target = parse_amount(amount)
        except Exception:
            return await ctx.send(
                "❌ Invalid amount. Example: `120`, `11.1k`, `2m`")

        # enforce max 5 alerts per user
        current = alert_list(ctx.author.id)
        if len(current) >= MAX_ALERTS_PER_USER:
            return await ctx.send(
                f"⚠️ Max {MAX_ALERTS_PER_USER} alerts. Use `!alert remove <id>` or `!alert clear`."
            )

        # decide direction (above or below current price)
        try:
            price = await self.fetch_price(coin, "usd")
        except Exception:
            return await ctx.send(
                f"❌ Could not fetch price for {coin.upper()}.")

        above = target > price
        alert_id = alert_add(ctx.author.id, coin, "usd", target, above)
        await ctx.send(
            f"✅ Alert #{alert_id} set: {coin.upper()} {('≥' if above else '≤')} {target:.2f} USD "
            f"(current: {price:.2f})")

    # ========== Alert Management ==========

    @alert_group.command(name="list")
    async def list_alerts(self, ctx):
        alerts = alert_list(ctx.author.id)
        if not alerts:
            return await ctx.send("ℹ️ You have no active alerts.")
        lines = [
            f"#{a['id']} — {a['coin'].upper()} {('≥' if a['above'] else '≤')} {a['target']} USD"
            for a in alerts
        ]
        await ctx.send("📋 Your alerts:\n" + "\n".join(lines))

    @alert_group.command(name="remove")
    async def remove_alert(self, ctx, alert_id: int):
        ok = alert_delete(ctx.author.id, alert_id)
        if ok:
            await ctx.send(f"🗑️ Removed alert #{alert_id}.")
        else:
            await ctx.send(f"❌ No alert found with ID {alert_id}.")

    @alert_group.command(name="clear")
    async def clear_alerts(self, ctx):
        alerts = alert_list(ctx.author.id)
        if not alerts:
            return await ctx.send("ℹ️ You have no alerts to clear.")
        for a in alerts:
            alert_delete(ctx.author.id, a["id"])
        await ctx.send(f"🗑️ Cleared all {len(alerts)} alerts.")

    # ========== Trader Utilities ==========

    @alert_group.command(name="price")
    async def price_cmd(self, ctx, coin: str):
        price = await self.fetch_price(coin, "usd")
        await ctx.send(f"💰 {coin.upper()} = {price:.2f} USD")

    @alert_group.command(name="trend")
    async def trend_cmd(self, ctx, coin: str):
        try:
            # Try coinlib.io first
            params = {
                "key": COINLIB_KEY,
                "symbol": coin.upper(),
                "pref": "USD"
            }
            async with self.session.get(f"{COINLIB_BASE}/coin",
                                        params=params,
                                        timeout=15) as resp:
                resp.raise_for_status()
                data = await resp.json()

                coin_data = None
                if isinstance(data, dict) and data.get("symbol"):
                    coin_data = data
                elif isinstance(data, dict) and isinstance(
                        data.get("coins"), list) and data["coins"]:
                    coin_data = data["coins"][0]

                if coin_data:
                    price = float(coin_data.get("price", 0))
                    change_24h = coin_data.get("delta_24h", 0)
                    high_24h = coin_data.get("high_24h", 0)
                    low_24h = coin_data.get("low_24h", 0)

                    msg = (f"📊 {coin.upper()} 24h Stats:\n"
                           f"Price: {price:.2f} USD\n"
                           f"Change: {change_24h:+.2f}%\n"
                           f"High: {high_24h:.2f}, Low: {low_24h:.2f}")
                    await ctx.send(msg)
                    return
        except Exception:
            pass

        # Fallback to CoinGecko
        try:
            data = await self.fetch_json(
                f"https://api.coingecko.com/api/v3/coins/{coin.lower()}")
            market = data["market_data"]
            msg = (
                f"📊 {coin.upper()} 24h Stats:\n"
                f"Price: {market['current_price']['usd']:.2f} USD\n"
                f"Change: {market['price_change_percentage_24h']:.2f}%\n"
                f"High: {market['high_24h']['usd']:.2f}, Low: {market['low_24h']['usd']:.2f}"
            )
            await ctx.send(msg)
        except Exception:
            await ctx.send(f"❌ Could not fetch trend data for {coin.upper()}")

    @alert_group.command(name="volume")
    async def volume_cmd(self, ctx, coin: str):
        try:
            # Try coinlib.io first
            params = {
                "key": COINLIB_KEY,
                "symbol": coin.upper(),
                "pref": "USD"
            }
            async with self.session.get(f"{COINLIB_BASE}/coin",
                                        params=params,
                                        timeout=15) as resp:
                resp.raise_for_status()
                data = await resp.json()

                coin_data = None
                if isinstance(data, dict) and data.get("symbol"):
                    coin_data = data
                elif isinstance(data, dict) and isinstance(
                        data.get("coins"), list) and data["coins"]:
                    coin_data = data["coins"][0]

                if coin_data and coin_data.get("total_volume_24h"):
                    vol = float(coin_data["total_volume_24h"])
                    await ctx.send(f"📈 {coin.upper()} 24h Volume: ${vol:,.0f}")
                    return
        except Exception:
            pass

        # Fallback to CoinGecko
        try:
            data = await self.fetch_json(
                f"https://api.coingecko.com/api/v3/coins/{coin.lower()}")
            vol = data["market_data"]["total_volume"]["usd"]
            await ctx.send(f"📈 {coin.upper()} 24h Volume: ${vol:,.0f}")
        except Exception:
            await ctx.send(f"❌ Could not fetch volume data for {coin.upper()}")

    @alert_group.command(name="top")
    async def top_cmd(self, ctx):
        data = await self.fetch_json(f"{COINGECKO_URL}/coins/markets",
                                     vs_currency="usd",
                                     per_page=10,
                                     page=1)
        lines = [
            f"{i+1}. {c['symbol'].upper()} - ${c['current_price']}"
            for i, c in enumerate(data)
        ]
        await ctx.send("🏆 Top 10 by Market Cap:\n" + "\n".join(lines))

    @alert_group.command(name="gas")
    async def gas_cmd(self, ctx):
        # Using EthGasStation-like API (simplified mock)
        data = await self.fetch_json(
            "https://ethgasstation.info/api/ethgasAPI.json")
        await ctx.send(
            f"⛽ Gas: Fast {data['fast']/10} gwei | Avg {data['average']/10} gwei | Safe {data['safeLow']/10} gwei"
        )

    @alert_group.command(name="btcdom")
    async def btcdom_cmd(self, ctx):
        data = await self.fetch_json(f"{COINGECKO_URL}/global")
        dom = data["data"]["market_cap_percentage"]["btc"]
        await ctx.send(f"📈 Bitcoin Dominance: {dom:.2f}%")

    @alert_group.command(name="fear")
    async def fear_cmd(self, ctx):
        data = await self.fetch_json("https://api.alternative.me/fng/")
        value = data["data"][0]["value"]
        label = data["data"][0]["value_classification"]
        await ctx.send(f"😨 Fear & Greed Index: {value} ({label})")

    @alert_group.command(name="convert")
    async def convert_cmd(self, ctx, amount: float, coin1: str, coin2: str):
        p1 = await self.fetch_price(coin1)
        p2 = await self.fetch_price(coin2)
        result = (amount * p1) / p2
        await ctx.send(
            f"💱 {amount} {coin1.upper()} ≈ {result:.4f} {coin2.upper()}")

    @alert_group.command(name="news")
    async def news_cmd(self, ctx):
        data = await self.fetch_json(
            "https://cryptopanic.com/api/v1/posts/?auth_token=demo&public=true"
        )
        headlines = [f"• {n['title']}" for n in data["results"][:5]]
        await ctx.send("📰 Latest Crypto News:\n" + "\n".join(headlines))

    @alert_group.command(name="help")
    async def help_cmd(self, ctx):
        await ctx.send(str(self.alert_group.help))

    # ========== Background Loop ==========

    @tasks.loop(seconds=ALERT_CHECK_INTERVAL)
    async def alert_loop(self):
        for alert in alert_all():
            user = self.bot.get_user(alert["user_id"])
            if not user:
                continue
            try:
                price = await self.fetch_price(alert["coin"],
                                               alert["currency"])
            except Exception:
                continue

            hit = (price >= alert["target"]) if alert["above"] else (
                price <= alert["target"])
            if hit:
                try:
                    await user.send(
                        f"📢 Price Alert!\n"
                        f"{alert['coin'].upper()} is now {price:.2f} {alert['currency'].upper()} "
                        f"({'above' if alert['above'] else 'below'} {alert['target']})."
                    )
                except Exception:
                    pass
                alert_delete(alert["user_id"], alert["id"])

    @alert_loop.before_loop
    async def before_alert_loop(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(Alerts(bot))
