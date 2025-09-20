# fun cmds and airdrop

# cogs/funmeters.py
import asyncio
import logging
import random
import re
import string
import time
from typing import Optional

import aiohttp
import discord
from discord.ext import commands

# ---------- Project database helpers (edit paths/names if needed) ----------
# Already in your original snippet:
from database import (
    can_claim_reward,  # (uid) -> bool
    record_reward_claim,  # (uid) -> None
    update_balance,  # (uid, amount) -> None
    record_transaction,  # (uid, type, source, amount, note) -> None
)

# Additional helpers this module relies on (ensure these exist in your project)
# - get_conn(): returns a sqlite3.Connection (row_factory set to Row/dict-like)
# - _transaction(): context manager yielding a cursor for atomic DB ops
# - fetch_user(uid): returns dict with at least {"balance": float}
# - update_stats(uid, net_profit_loss=...): update stats (used on payouts)
# - fetch_sol_price(session, vs_currencies_list): returns dict like {"usd": 123.45}
from database import get_conn, _transaction, fetch_user, update_stats, increment_fun_usage


# Simple live price fetcher for SOL -> USD using alternating providers
async def _fetch_sol_price_usd(session: aiohttp.ClientSession) -> float:
    try:
        from price_providers import fetch_price_async as _fetch_price_async
    except Exception:
        _fetch_price_async = None
    if _fetch_price_async is None:
        return 0.0
    val = await _fetch_price_async("solana", "usd", session=session)
    return float(val or 0.0)


log = logging.getLogger(__name__)

# ---------- Faucet config ----------
FAUCET_AMOUNT = 0.001
ONE_DAY_SECONDS = 24 * 60 * 60

# ---------- Airdrop config ----------
QC_PER_SOL = 1000.0  # 1 SOL = 1000 QC
AIR_MIN_SECONDS = 1
AIR_MAX_SECONDS = 90 * 24 * 3600  # ~3 months
AIR_ID_LEN = 10


# ---------------- Faucet per-command cache ----------------
class PerCommandFaucetCache:
    """
    In-memory per-process cache to enforce once-per-day per-command rewards.
    Key: (uid, command_key) -> last_claim_ts (epoch seconds)
    """

    def __init__(self):
        self._last_claim = {}  # dict[(int, str), float]

    def can_claim(self,
                  uid: int,
                  command_key: str,
                  now: Optional[float] = None) -> bool:
        now = now or time.time()
        key = (uid, command_key)
        last = self._last_claim.get(key)
        if last is None:
            return True
        return (now - last) >= ONE_DAY_SECONDS

    def record_claim(self,
                     uid: int,
                     command_key: str,
                     now: Optional[float] = None):
        now = now or time.time()
        key = (uid, command_key)
        self._last_claim[key] = now


# ---------------- Airdrop helpers ----------------
def _air_ts() -> int:
    return int(time.time())


def _air_fmt_seconds(secs: int) -> str:
    secs = max(0, int(secs))
    units = [("w", 604800), ("d", 86400), ("h", 3600), ("m", 60), ("s", 1)]
    parts = []
    for label, s in units:
        if secs >= s:
            v = secs // s
            secs -= v * s
            parts.append(f"{v}{label}")
    return " ".join(parts) if parts else "0s"


def _air_human_time(ts: int) -> str:
    return f"<t:{int(ts)}:f> (in {_air_fmt_seconds(max(0, ts - _air_ts()))})"


def _air_unique_id() -> str:
    alphabet = string.ascii_uppercase + string.digits
    return "".join(random.choice(alphabet) for _ in range(AIR_ID_LEN))


_TIME_UNITS = {
    "s": 1,
    "sec": 1,
    "secs": 1,
    "second": 1,
    "seconds": 1,
    "m": 60,
    "min": 60,
    "mins": 60,
    "minute": 60,
    "minutes": 60,
    "h": 3600,
    "hr": 3600,
    "hrs": 3600,
    "hour": 3600,
    "hours": 3600,
    "d": 86400,
    "day": 86400,
    "days": 86400,
    "w": 604800,
    "week": 604800,
    "weeks": 604800,
    "mon": 2592000,
    "month": 2592000,
    "months": 2592000,
}


def _air_parse_duration(s: str) -> int:
    s = (s or "").strip().lower()
    parts = re.findall(r"(\d+(?:\.\d+)?)\s*([a-z]+)", s)
    if not parts:
        raise ValueError("Invalid duration.")
    total = 0
    for num, unit in parts:
        if unit not in _TIME_UNITS:
            raise ValueError(f"Unknown time unit '{unit}'")
        total += int(float(num) * _TIME_UNITS[unit])
    if total <= 0:
        raise ValueError("Duration must be positive.")
    return total


async def _usd_to_qc(usd_amount: float) -> float:
    async with aiohttp.ClientSession() as session:
        usd_per_sol = await _fetch_sol_price_usd(session)
    if usd_per_sol <= 0:
        raise RuntimeError("Live SOL price unavailable.")
    sol = usd_amount / usd_per_sol
    return sol * QC_PER_SOL


async def _air_parse_amount_to_qc(amount_token, unit_token) -> float:
    # Normalize tokens
    if isinstance(amount_token, (list, tuple)):
        amount_token = " ".join(map(str, amount_token))
    else:
        amount_token = str(amount_token)
    if isinstance(unit_token, (list, tuple)):
        unit_token = " ".join(map(str, unit_token))
    elif unit_token is not None:
        unit_token = str(unit_token)

    raw = amount_token.strip().lower()
    has_dollar = "$" in raw
    amt_str = raw.replace("$", "").strip()
    if not amt_str:
        raise ValueError("Invalid amount.")
    amt = float(amt_str)
    unit = (unit_token or "").strip().lower()

    if unit in ("qc", "quanta", "quantacoin", "quanta-coin"):
        return amt
    if unit == "sol":
        return amt * QC_PER_SOL
    if has_dollar or unit == "$":
        return await _usd_to_qc(amt)
    return amt


# ---------------- Airdrop DB ops ----------------
def _airdrop_init_schema():
    with _transaction() as cur:
        cur.execute("""
        CREATE TABLE IF NOT EXISTS airdrop(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            unique_id TEXT UNIQUE,
            status TEXT,
            amount_qc REAL,
            created_at INTEGER,
            ends_at INTEGER,
            created_by INTEGER,
            channel_id INTEGER,
            guild_id INTEGER,
            scope TEXT,
            message_id INTEGER
        )""")
        cur.execute("""
        CREATE TABLE IF NOT EXISTS airdrop_claims(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            airdrop_id INTEGER,
            user_id INTEGER,
            joined_at INTEGER,
            UNIQUE(airdrop_id,user_id)
        )""")


def _airdrop_create(unique_id,
                    amount_qc,
                    duration,
                    created_by,
                    channel_id,
                    guild_id,
                    scope="local"):
    now = _air_ts()
    ends = now + int(duration)
    with _transaction() as cur:
        cur.execute(
            """
            INSERT INTO airdrop (unique_id,status,amount_qc,created_at,ends_at,created_by,channel_id,guild_id,scope,message_id)
            VALUES (?,?,?,?,?,?,?,?,?,?)
        """,
            (
                unique_id,
                "open",
                float(amount_qc),
                now,
                ends,
                int(created_by),
                int(channel_id) if channel_id else None,
                int(guild_id) if guild_id else None,
                scope,
                None,
            ),
        )
        return cur.lastrowid


def _airdrop_save_message_id(airdrop_pk: int, message_id: int):
    with _transaction() as cur:
        cur.execute("UPDATE airdrop SET message_id=? WHERE id=?",
                    (int(message_id), int(airdrop_pk)))


def _airdrop_get_by_unique(uid: str):
    row = get_conn().execute("SELECT * FROM airdrop WHERE unique_id=?",
                             (uid, )).fetchone()
    return dict(row) if row else None


def _airdrop_list_open():
    rows = get_conn().execute(
        "SELECT * FROM airdrop WHERE status='open' ORDER BY ends_at").fetchall(
        )
    return [dict(r) for r in rows] if rows else []


def _airdrop_recent(limit: int = 5):
    rows = get_conn().execute("SELECT * FROM airdrop ORDER BY id DESC LIMIT ?",
                              (int(limit), )).fetchall()
    return [dict(r) for r in rows] if rows else []


def _airdrop_add_claim(airdrop_pk: int, user_id: int):
    with _transaction() as cur:
        cur.execute(
            "INSERT OR IGNORE INTO airdrop_claims (airdrop_id,user_id,joined_at) VALUES (?,?,?)",
            (int(airdrop_pk), int(user_id), _air_ts()),
        )


def _airdrop_user_already_joined(airdrop_pk: int, user_id: int) -> bool:
    """Check if a user has already joined an airdrop."""
    row = get_conn().execute(
        "SELECT 1 FROM airdrop_claims WHERE airdrop_id=? AND user_id=?",
        (int(airdrop_pk), int(user_id))).fetchone()
    return bool(row)


def _airdrop_fetch_claimants(airdrop_pk: int):
    rows = get_conn().execute(
        "SELECT user_id FROM airdrop_claims WHERE airdrop_id=?",
        (int(airdrop_pk), )).fetchall()
    out = []
    for r in rows:
        try:
            out.append(int(r["user_id"]))
        except Exception:
            out.append(int(r[0]))
    return out


def _airdrop_set_status(airdrop_pk: int, status: str):
    with _transaction() as cur:
        cur.execute("UPDATE airdrop SET status=? WHERE id=?",
                    (str(status), int(airdrop_pk)))


# ---------------- UI ----------------
class AirdropJoinView(discord.ui.View):

    def __init__(self, unique_id: str, timeout: float | None = 3600):
        super().__init__(timeout=timeout)
        self.unique_id = unique_id

    @discord.ui.button(label="Join Airdrop", style=discord.ButtonStyle.success)
    async def join(self, interaction: discord.Interaction,
                   button: discord.ui.Button):
        uid = (self.unique_id or "").strip().upper()
        d = _airdrop_get_by_unique(uid)
        if not d:
            return await interaction.response.send_message(
                "❌ This airdrop no longer exists.", ephemeral=True)
        if d["status"] != "open":
            return await interaction.response.send_message(
                "ℹ️ This airdrop has ended.", ephemeral=True)
        # Scope enforcement
        if (d.get("scope") or "local") != "public":
            if not interaction.guild or (int(d.get("guild_id") or 0)
                                         != interaction.guild.id):
                return await interaction.response.send_message(
                    "🚫 This airdrop is local to another server.",
                    ephemeral=True)
        # Check if user already joined
        if _airdrop_user_already_joined(d["id"], interaction.user.id):
            return await interaction.response.send_message(
                "ℹ️ You are already a part of this airdrop!", ephemeral=True)

        try:
            _airdrop_add_claim(d["id"], interaction.user.id)
        except Exception as e:
            return await interaction.response.send_message(
                f"❌ Failed to join: {e}", ephemeral=True)
        tl = _air_fmt_seconds(max(0, int(d["ends_at"]) - _air_ts()))
        await interaction.response.send_message(
            f"✅ {interaction.user.mention} joined `{d['unique_id']}` • Ends in {tl}",
            ephemeral=True)


def make_airdrop_join_view(unique_id: str,
                           live_seconds: int = 3600) -> AirdropJoinView:
    return AirdropJoinView(unique_id=unique_id, timeout=live_seconds)


def _air_result_embed(d: dict, claimants: list[int]) -> discord.Embed:
    total_qc = float(d["amount_qc"] or 0.0)
    cc = len(claimants)
    desc = (f"• ID: `{d['unique_id']}`\n"
            f"• Amount: `{total_qc:.3f} QC`\n"
            f"• Created: <t:{int(d['created_at'])}:f>\n"
            f"• Ended: <t:{int(d['ends_at'])}:f>\n"
            f"• Status: Settled ✅\n"
            f"• Claimants: {cc}")
    e = discord.Embed(title="🎁 Airdrop Result",
                      description=desc,
                      color=discord.Color.green())
    if cc:
        names = ", ".join(f"<@{u}>" for u in claimants[:25])
        if cc > 25:
            names += f" … (+{cc-25} more)"
        e.add_field(name="Joined Users", value=names, inline=False)
        e.set_footer(text="Payout split equally among claimants.")
    else:
        e.set_footer(text="No claimants. Funds returned to treasury.")
    return e


# ---------------- The Cog with faucet + fun meters ----------------
class FunMeters(commands.Cog):

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._pc_cache = PerCommandFaucetCache()
        self._airdrop_loop_task: Optional[asyncio.Task] = None
        self._airdrop_loop_started = False
        self._tournaments: dict[str, dict] = {}

    # ---------- Tournament helpers ----------
    def _parse_time_to_seconds(self, token: str) -> int:
        t = token.strip().lower()
        if t.endswith("sec"):
            t = t[:-3] + "s"
        units = {"s": 1, "sec": 1, "m": 60, "min": 60, "h": 3600, "hour": 3600}
        import re
        m = re.match(r"^(\d+)([a-z]+)$", t)
        if not m:
            raise ValueError("Invalid time. Use 30s, 5m, 2h")
        v = int(m.group(1))
        u = m.group(2)
        if u not in units: raise ValueError("Invalid unit. Use s/m/h")
        return v * units[u]

    def _score_update(self, key: str, user_id: int, delta: int) -> None:
        t = self._tournaments.get(key)
        if not t: return
        scores = t.setdefault("scores", {})
        scores[user_id] = int(scores.get(user_id, 0)) + int(delta)

    async def _ensure_payout(self, ctx: commands.Context, unit: str,
                             amount: float, user_id: int) -> None:
        try:
            if unit.upper() == "QC":
                update_balance(user_id, float(amount))
                await ctx.send(
                    f"🏆 Prize: `{amount:.3f} QC` credited to <@{user_id}>.")
            else:
                await ctx.send(
                    f"🏆 Prize in SOL pending manual processing: `{amount}` to <@{user_id}>."
                )
        except Exception:
            pass

    async def _maybe_finish(self, ctx: commands.Context, key: str) -> None:
        t = self._tournaments.get(key)
        if not t: return
        if time.time() < float(t.get("ends_at", 0)): return
        scores = t.get("scores", {})
        if not scores:
            await ctx.send(f"⏱️ `{key}` tournament ended with no participants."
                           )
        else:
            winner_id, best = max(scores.items(), key=lambda kv: kv[1])
            lines = [
                f"<@{uid}>: {pts:+d} pts" for uid, pts in sorted(
                    scores.items(), key=lambda kv: kv[1], reverse=True)
            ]
            await ctx.send(f"🏁 `{key}` tournament finished!\n" +
                           "\n".join(lines))
            await self._ensure_payout(ctx, t.get("unit", "QC"),
                                      float(t.get("amount", 0.0)),
                                      int(winner_id))
        self._tournaments.pop(key, None)

    def _points_pp(self, length: int) -> int:
        if length == 0: return -10
        if length >= 12: return 20
        return 1

    def _points_generic(self,
                        raw: int,
                        legendary_at: int,
                        microscopic_at: int = 0) -> int:
        if raw <= microscopic_at: return -10
        if raw >= legendary_at: return 20
        return 1

    # ---------- !tpp ----------
    @commands.command(name="tpp")
    async def tpp(self, ctx: commands.Context, duration: str, amount: float,
                  unit: str):
        try:
            secs = self._parse_time_to_seconds(duration)
        except Exception as e:
            return await ctx.send(f"❌ {e}")
        key = "pp"
        self._tournaments[key] = {
            "ends_at": time.time() + secs,
            "unit": unit.upper(),
            "amount": float(amount),
            "scores": {},
            "channel_id": ctx.channel.id,
        }
        await ctx.send(
            f"🎯 PP Tournament started for {duration}! Prize: `{amount} {unit.upper()}`\nUse `!pp` to earn points. Legendary +20, Microscopic −10, others +1."
        )

    # ----- Internal faucet helper -----
    def _award_faucet(
        self,
        ctx: commands.Context,
        embed: discord.Embed,
        command_key: str,
        success_text: str,
        claimed_text: str,
    ):
        uid = ctx.author.id
        try:
            global_ok = can_claim_reward(uid)
        except Exception as e:
            log.exception("can_claim_reward(uid) failed: %s", e)
            embed.add_field(
                name="🎁 Reward",
                value=
                "Reward system is temporarily unavailable. Please try again later.",
                inline=False,
            )
            return

        if not global_ok:
            embed.add_field(name="🎁 Reward", value=claimed_text, inline=False)
            return

        if not self._pc_cache.can_claim(uid, command_key):
            embed.add_field(name="🎁 Reward", value=claimed_text, inline=False)
            return

        try:
            update_balance(uid, FAUCET_AMOUNT)
            record_reward_claim(uid)
            try:
                record_transaction(uid, "credit", "faucet", FAUCET_AMOUNT,
                                   f"Extreme reward from !{command_key}")
            except Exception as log_err:
                log.warning("record_transaction failed (non-critical): %s",
                            log_err)

            self._pc_cache.record_claim(uid, command_key)
            embed.add_field(name="🎁 Reward", value=success_text, inline=False)
        except Exception as e:
            log.exception("Granting faucet failed: %s", e)
            embed.add_field(
                name="🎁 Reward",
                value=
                "Could not deliver reward due to a system error. No balance was changed.",
                inline=False,
            )

    # ---------- !help_fun ----------
    @commands.command(name="help_fun",
                      aliases=["help fun", "fun help", "fun", "funny"])
    async def help_fun(self, ctx: commands.Context):
        embed = discord.Embed(
            title="🎉 Fun Commands Help",
            description=
            "Here’s a list of all fun meter commands you can play with!",
            color=discord.Color.gold(),
        )
        embed.add_field(
            name="🍆 !pp [@user]",
            value=
            (f"Measures someone’s... personality. Get LEGENDARY on yourself to earn "
             f"{FAUCET_AMOUNT} qc (once per day per command)."),
            inline=False,
        )
        embed.add_field(
            name="🏳️‍🌈 !gay [@user]",
            value=
            (f"Calculates someone's Gay‑o‑Meter. Extreme: ULTIMATE GAY (101%) awards "
             f"{FAUCET_AMOUNT} qc (self only, daily)."),
            inline=False,
        )
        embed.add_field(
            name="💘 !simp [@user]",
            value=(
                f"Shows how much of a simp someone is. Extreme: 100% awards "
                f"{FAUCET_AMOUNT} qc (self only, daily)."),
            inline=False,
        )
        embed.add_field(
            name="🕵️ !sus [@user]",
            value=
            (f"Detects suspicious levels. Extreme: IMPOSTOR FOUND (101%) awards "
             f"{FAUCET_AMOUNT} qc (self only, daily)."),
            inline=False,
        )
        embed.add_field(
            name="🍀 !luck [@user]",
            value=(f"Tests luck percentage. Extreme: MAX LUCK (100%) awards "
                   f"{FAUCET_AMOUNT} qc (self only, daily)."),
            inline=False,
        )
        embed.add_field(
            name="🧠 !brain [@user]",
            value=(f"Generates a random IQ. Extreme: ≥140 awards "
                   f"{FAUCET_AMOUNT} qc (self only, daily)."),
            inline=False,
        )
        embed.set_footer(
            text=
            "Tip: Mention someone or leave empty to test yourself. Rewards only when testing yourself."
        )
        await ctx.send(embed=embed)

    # ---------- !pp ----------
    @commands.command()
    async def pp(self,
                 ctx: commands.Context,
                 member: Optional[discord.Member] = None):
        member = member or ctx.author
        length = random.randint(0, 15)
        pp_str = "8" + "=" * length + "D"

        embed = discord.Embed(
            title="🍆 Personality Measurement",
            description=f"{member.mention}'s personality size:",
            color=discord.Color.magenta(),
        )
        embed.add_field(name="Result", value=f"`{pp_str}`", inline=False)

        if length == 0:
            rating = "Microscopic! 🔬"
        elif length < 3:
            rating = "Tiny! 🤏"
        elif length < 7:
            rating = "Average! 👍"
        elif length < 12:
            rating = "Impressive! 😎"
        else:
            rating = "LEGENDARY! 🏆"
        embed.add_field(name="Rating", value=rating, inline=False)

        if length >= 12 and member.id == ctx.author.id:
            self._award_faucet(
                ctx,
                embed,
                "pp",
                success_text=
                f"You earned {FAUCET_AMOUNT} qc for being LEGENDARY! Come back tomorrow.",
                claimed_text=
                "You already claimed your LEGENDARY reward today. 🍀",
            )

        # Tournament scoring
        try:
            self._score_update("pp", ctx.author.id, self._points_pp(length))
            await self._maybe_finish(ctx, "pp")
        except Exception:
            pass
        await ctx.send(embed=embed)
        try:
            increment_fun_usage(ctx.author.id, "pp", 1)
        except Exception:
            pass

    # ---------- !gay ----------
    @commands.command()
    async def gay(self,
                  ctx: commands.Context,
                  member: Optional[discord.Member] = None):
        member = member or ctx.author
        percentage = random.randint(0, 101)
        filled = percentage // 10
        bar = "█" * filled + "░" * (10 - filled)

        embed = discord.Embed(
            title="🏳️‍🌈 Gay-o-Meter",
            description=f"Analyzing {member.mention}...",
            color=discord.Color.from_rgb(255, 0, 255),
        )
        embed.add_field(name="Result",
                        value=f"`{bar}` {percentage}%",
                        inline=False)

        statuses = [
            (0, "Straight as an arrow! 🏹"),
            (25, "Mostly straight! 👫"),
            (50, "Bi-curious! 🤔"),
            (75, "Pretty gay! 🌈"),
            (100, "Very gay! 💅"),
            (101, "ULTIMATE GAY! 🏳️‍🌈✨"),
        ]
        for limit, status in statuses:
            if percentage <= limit:
                embed.add_field(name="Status", value=status, inline=False)
                break

        if percentage == 101 and member.id == ctx.author.id:
            self._award_faucet(
                ctx,
                embed,
                "gay",
                success_text=
                f"You earned {FAUCET_AMOUNT} qc for hitting ULTIMATE GAY! Come back tomorrow.",
                claimed_text=
                "You already claimed your reward for ULTIMATE GAY today. 🌈",
            )

        try:
            self._score_update(
                "gay", ctx.author.id,
                self._points_generic(percentage,
                                     legendary_at=101,
                                     microscopic_at=0))
            await self._maybe_finish(ctx, "gay")
        except Exception:
            pass
        await ctx.send(embed=embed)
        try:
            increment_fun_usage(ctx.author.id, "gay", 1)
        except Exception:
            pass

    # ---------- !simp ----------
    @commands.command()
    async def simp(self,
                   ctx: commands.Context,
                   member: Optional[discord.Member] = None):
        member = member or ctx.author
        percentage = random.randint(0, 101)
        filled = percentage // 10
        bar = "💗" * filled + "▫" * (10 - filled)

        embed = discord.Embed(
            title="💘 Simp-o-Meter",
            description=f"Analyzing {member.mention}...",
            color=discord.Color.pink(),
        )
        embed.add_field(name="Result",
                        value=f"`{bar}` {percentage}%",
                        inline=False)

        if percentage == 0:
            status = "Stone cold heart! 🧊"
        elif percentage < 25:
            status = "Not really a simp. 😎"
        elif percentage < 50:
            status = "Mildly simpy 😏"
        elif percentage < 75:
            status = "Full-time simp 🥰"
        elif percentage < 100:
            status = "Hopeless romantic 💖"
        else:
            status = "CERTIFIED SIMP 🎓💘"
        embed.add_field(name="Status", value=status, inline=False)

        if percentage == 100 and member.id == ctx.author.id:
            self._award_faucet(
                ctx,
                embed,
                "simp",
                success_text=
                f"You earned {FAUCET_AMOUNT} qc for being a CERTIFIED SIMP! Come back tomorrow.",
                claimed_text=
                "You already claimed your CERTIFIED SIMP reward today. 💘",
            )

        try:
            self._score_update(
                "simp", ctx.author.id,
                self._points_generic(percentage,
                                     legendary_at=100,
                                     microscopic_at=0))
            await self._maybe_finish(ctx, "simp")
        except Exception:
            pass
        await ctx.send(embed=embed)
        try:
            increment_fun_usage(ctx.author.id, "simp", 1)
        except Exception:
            pass

    # ---------- !sus ----------
    @commands.command()
    async def sus(self,
                  ctx: commands.Context,
                  member: Optional[discord.Member] = None):
        member = member or ctx.author
        percentage = random.randint(0, 101)
        filled = percentage // 10
        bar = "🔴" * filled + "⚪" * (10 - filled)

        embed = discord.Embed(
            title="🕵️ Sus Detector",
            description=f"Scanning {member.mention}...",
            color=discord.Color.red(),
        )
        embed.add_field(name="Result",
                        value=f"`{bar}` {percentage}%",
                        inline=False)

        if percentage == 0:
            status = "Clean crewmate ✅"
        elif percentage < 50:
            status = "Kind of sus 🤨"
        elif percentage < 75:
            status = "Suspicious 😳"
        elif percentage < 100:
            status = "Super sus 😬"
        else:
            status = "🚨 IMPOSTOR FOUND 🚨"
        embed.add_field(name="Status", value=status, inline=False)

        if percentage == 101 and member.id == ctx.author.id:
            self._award_faucet(
                ctx,
                embed,
                "sus",
                success_text=
                f"You earned {FAUCET_AMOUNT} qc for IMPOSTOR FOUND! Come back tomorrow.",
                claimed_text=
                "You already claimed your IMPOSTOR reward today. 🚨",
            )

        try:
            self._score_update(
                "sus", ctx.author.id,
                self._points_generic(percentage,
                                     legendary_at=101,
                                     microscopic_at=0))
            await self._maybe_finish(ctx, "sus")
        except Exception:
            pass
        await ctx.send(embed=embed)
        try:
            increment_fun_usage(ctx.author.id, "sus", 1)
        except Exception:
            pass

    # ---------- !luck ----------
    @commands.command()
    async def luck(self,
                   ctx: commands.Context,
                   member: Optional[discord.Member] = None):
        member = member or ctx.author
        percentage = random.randint(0, 101)
        filled = percentage // 10
        bar = "🍀" * filled + "▫" * (10 - filled)

        embed = discord.Embed(
            title="🍀 Luck Meter",
            description=f"Testing {member.mention}'s luck...",
            color=discord.Color.green(),
        )
        embed.add_field(name="Result",
                        value=f"`{bar}` {percentage}%",
                        inline=False)

        if percentage == 0:
            status = "Unlucky as hell 😢"
        elif percentage < 25:
            status = "Needs a four-leaf clover 🍀"
        elif percentage < 50:
            status = "Not bad 😉"
        elif percentage < 75:
            status = "Pretty lucky 😎"
        elif percentage < 100:
            status = "Luck is on your side 😏"
        else:
            status = "☘️ MAX LUCK LEVEL ☘️"
        embed.add_field(name="Status", value=status, inline=False)

        if percentage == 100 and member.id == ctx.author.id:
            self._award_faucet(
                ctx,
                embed,
                "luck",
                success_text=
                f"You earned {FAUCET_AMOUNT} qc for MAX LUCK! Come back tomorrow.",
                claimed_text=
                "You already claimed your MAX LUCK reward today. ☘️",
            )

        await ctx.send(embed=embed)
        try:
            increment_fun_usage(ctx.author.id, "luck", 1)
        except Exception:
            pass

    # ---------- !brain ----------
    @commands.command()
    async def brain(self,
                    ctx: commands.Context,
                    member: Optional[discord.Member] = None):
        member = member or ctx.author
        iq = random.randint(20, 180)

        embed = discord.Embed(
            title="🧠 IQ Test",
            description=f"Calculating {member.mention}'s IQ...",
            color=discord.Color.blue(),
        )
        embed.add_field(name="IQ Score", value=f"`{iq}`", inline=False)

        if iq < 60:
            status = "Potato brain 🥔"
        elif iq < 90:
            status = "Below average 🤷"
        elif iq < 110:
            status = "Average thinker 🙂"
        elif iq < 140:
            status = "Smart cookie 🍪"
        else:
            status = "Certified Genius 🏆"
        embed.add_field(name="Status", value=status, inline=False)

        if iq >= 140 and member.id == ctx.author.id:
            self._award_faucet(
                ctx,
                embed,
                "brain",
                success_text=
                f"You earned {FAUCET_AMOUNT} qc for being a Certified Genius! Come back tomorrow.",
                claimed_text="You already claimed your Genius reward today. 🧠",
            )

        await ctx.send(embed=embed)
        try:
            increment_fun_usage(ctx.author.id, "brain", 1)
        except Exception:
            pass

    # ---------- Background airdrop settlement loop ----------
    async def _airdrop_loop(self):
        _airdrop_init_schema()
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            try:
                now = _air_ts()
                for d in _airdrop_list_open():
                    if now >= int(d["ends_at"]):
                        total_qc = float(d["amount_qc"] or 0.0)
                        claimants = _airdrop_fetch_claimants(d["id"])
                        paid = 0.0

                        if claimants and total_qc > 0:
                            share = total_qc / len(claimants)
                            for uid in claimants:
                                try:
                                    update_balance(uid, share)
                                    update_stats(uid, net_profit_loss=share)
                                    paid += share
                                except Exception:
                                    # Continue paying others even if one credit fails
                                    pass
                            dust = max(0.0, total_qc - paid)
                            if dust > 0:
                                # Return dust to treasury (bot user)
                                try:
                                    update_balance(self.bot.user.id, dust)
                                except Exception:
                                    pass
                        else:
                            # No claimants or zero total: return all to treasury
                            if total_qc > 0:
                                try:
                                    update_balance(self.bot.user.id, total_qc)
                                except Exception:
                                    pass

                        _airdrop_set_status(d["id"], "settled")
                        await self._edit_to_result(d, claimants)

                await asyncio.sleep(3)
            except asyncio.CancelledError:
                # Task is being cancelled (e.g., cog unload / shutdown) — exit gracefully
                raise
            except Exception as e:
                log.exception("Airdrop loop error: %s", e)
                await asyncio.sleep(5)

    async def cog_load(self):
        # Start background task when cog is loaded
        if getattr(self, "_airdrop_loop_started", False):
            return
        self._airdrop_loop_task = asyncio.create_task(self._airdrop_loop())
        self._airdrop_loop_started = True

    async def cog_unload(self):
        # Cancel background task on unload
        t = getattr(self, "_airdrop_loop_task", None)
        if t and not t.done():
            t.cancel()
            try:
                await t
            except asyncio.CancelledError:
                pass
            except Exception:
                pass

    # Helper: edit result message
    async def _edit_to_result(self, d: dict, claimants: list[int]):
        embed = _air_result_embed(d, claimants)
        ch_id, msg_id = d.get("channel_id"), d.get("message_id")
        if not ch_id:
            return
        ch = self.bot.get_channel(int(ch_id))
        if not ch:
            return
        if not msg_id:
            try:
                await ch.send(embed=embed)
            except Exception:
                pass
            return
        try:
            original = await ch.fetch_message(int(msg_id))
            await original.edit(embed=embed, view=None)
        except Exception:
            try:
                await ch.send(embed=embed)
            except Exception:
                pass


# ---------------- Module-level commands (registered in setup) ----------------
# Kept as module-level to match your original call style, but added to bot in setup().
# If you prefer, you can move these into the Cog as methods (recommended), but this works too.


@commands.command(name="airdrop")
async def airdrop_cmd(ctx: commands.Context, amount: str, *rest):
    """
    Create an airdrop from treasury.
    Examples:
    !airdrop 0.1$ 10s
    !airdrop $1 qc 1m
    !airdrop 1$ sol 10 hr
    !airdrop 1$ 2 mon
    !airdrop 0.1 qc 10s
    Add 'public' at the end for cross-server scope.
    """
    tokens = [t for t in rest if isinstance(t, str)]

    scope = "local"
    if tokens and tokens[-1].lower() == "public":
        scope = "public"
        tokens = tokens[:-1]

    unit = None
    if tokens and re.fullmatch(r"[A-Za-z$]+", tokens[0]):
        unit = tokens
        tokens = tokens[1:]

    dur_str = " ".join(tokens).strip()
    if not dur_str:
        return await ctx.send(
            "❌ Missing duration. Example: `!airdrop 0.1$ 10s` or `!airdrop 0.1 qc 10s`"
        )

    try:
        secs = _air_parse_duration(dur_str)
    except Exception:
        return await ctx.send(
            "❌ Invalid duration. Use 10s, 5m, 1h, 2 mon, etc.")

    if not (AIR_MIN_SECONDS <= secs <= AIR_MAX_SECONDS):
        return await ctx.send("❌ Duration must be between 1s and ~3 months.")

    try:
        amount_qc = await _air_parse_amount_to_qc(amount, unit)
    except Exception as e:
        return await ctx.send(f"❌ Amount error: {e}")

    if amount_qc <= 0:
        return await ctx.send("❌ Amount must be positive.")

    # Treasury check
    try:
        bot_qc = fetch_user(ctx.bot.user.id)["balance"]
    except Exception as e:
        return await ctx.send(f"❌ Treasury check failed: {e}")

    if bot_qc < amount_qc:
        return await ctx.send(
            f"❌ Treasury too low. Need {amount_qc:.3f} QC; have {bot_qc:.3f} QC."
        )

    # Reserve funds
    try:
        update_balance(ctx.bot.user.id, -amount_qc)
    except Exception as e:
        return await ctx.send(f"❌ Failed to reserve funds: {e}")

    # Create airdrop record
    uid = _air_unique_id()
    try:
        pk = _airdrop_create(
            unique_id=uid,
            amount_qc=amount_qc,
            duration=secs,
            created_by=ctx.author.id,
            channel_id=(ctx.channel.id if ctx.guild else None),
            guild_id=(ctx.guild.id if ctx.guild else None),
            scope=scope,
        )
    except Exception as e:
        try:
            update_balance(ctx.bot.user.id, amount_qc)
        except Exception:
            pass
        return await ctx.send(f"❌ Failed to create: {e}")

    # Announce with button
    d = _airdrop_get_by_unique(uid)
    ends = int(d["ends_at"])
    scope_str = "Public 🌐" if scope == "public" else "Local 🏠"
    embed = discord.Embed(
        title="🎁 Airdrop Created",
        description=(
            f"ID: `{uid}`\n"
            f"Amount: **{amount_qc:.3f} QC** reserved\n"
            f"Ends: {_air_human_time(ends)}\n"
            f"Scope: {scope_str}\n\n"
            f"▶ Click below (or use `!join_airdrop {uid}`) to participate."),
        color=discord.Color.teal(),
    )
    live_seconds = min(max(30, ends - _air_ts()), 900)
    msg = await ctx.send(embed=embed,
                         view=make_airdrop_join_view(uid, live_seconds))
    try:
        _airdrop_save_message_id(pk, msg.id)
    except Exception:
        pass


@commands.command(name="join_airdrop", aliases=["airdrop_join"])
async def join_airdrop_cmd(ctx: commands.Context, unique_id: str):
    d = _airdrop_get_by_unique((unique_id or "").strip().upper())
    if not d:
        return await ctx.send("❌ No such airdrop.")
    if d["status"] != "open":
        return await ctx.send("ℹ️ That airdrop has already ended.")
    if (d.get("scope") or "local") != "public":
        if not ctx.guild or (int(d.get("guild_id") or 0) != ctx.guild.id):
            return await ctx.send("🚫 This airdrop is local to another server.")
    try:
        _airdrop_add_claim(d["id"], ctx.author.id)
    except Exception as e:
        return await ctx.send(f"❌ Failed to join: {e}")
    tl = _air_fmt_seconds(max(0, int(d["ends_at"]) - _air_ts()))
    await ctx.send(
        f"✅ {ctx.author.mention} joined `{d['unique_id']}` • Ends in {tl}")


@commands.command(name="airdrop_status", aliases=["a_status", "a_info"])
async def airdrop_status_cmd(ctx: commands.Context):
    opens = _airdrop_list_open()
    if opens:
        lines = []
        for d in opens:
            tl = _air_fmt_seconds(max(0, int(d["ends_at"]) - _air_ts()))
            scope_emoji = "🌐" if (d.get("scope")
                                  or "local") == "public" else "🏠"
            lines.append(
                f"• `{d['unique_id']}` • {float(d['amount_qc']):.3f} QC • Ends in {tl} • {scope_emoji} {d.get('scope')}"
            )
        e = discord.Embed(
            title="🎁 Airdrops (OPEN)",
            description="\n".join(lines),
            color=discord.Color.teal(),
        )
        return await ctx.send(embed=e)
    rec = _airdrop_recent(limit=3)
    if rec:
        rows = [
            f"• `{d['unique_id']}` • {d['status']} • {float(d['amount_qc']):.3f} QC • Ended <t:{int(d['ends_at'])}:f>"
            for d in rec
        ]
        e = discord.Embed(
            title="🎁 Airdrops (No open)",
            description="\n".join(rows),
            color=discord.Color.greyple(),
        )
        return await ctx.send(embed=e)
    await ctx.send("ℹ️ No airdrop history yet.")


@commands.command(name="airdrop_verify", aliases=["a_verify"])
async def airdrop_verify_cmd(ctx: commands.Context, unique_id: str):
    d = _airdrop_get_by_unique((unique_id or "").strip().upper())
    if not d:
        return await ctx.send("❌ No airdrop found with that ID.")
    claimants = _airdrop_fetch_claimants(d["id"])
    scope = d.get("scope") or "local"
    e = discord.Embed(
        title="🔎 Airdrop Verification",
        description=(
            f"• ID: `{d['unique_id']}`\n"
            f"• Status: `{d['status']}`\n"
            f"• Amount: `{float(d['amount_qc']):.3f} QC`\n"
            f"• Created: <t:{int(d['created_at'])}:f>\n"
            f"• Ends: <t:{int(d['ends_at'])}:f>\n"
            f"• Creator: <@{int(d['created_by'])}>\n"
            f"• Scope: {'Public 🌐' if scope=='public' else 'Local 🏠'}"),
        color=discord.Color.blurple(),
    )
    if claimants:
        e.add_field(name="Total Claimants",
                    value=str(len(claimants)),
                    inline=True)
        sample = ", ".join(
            f"<@{u}>"
            for u in claimants[:25]) + (" …" if len(claimants) > 25 else "")
        e.add_field(name="Joined Users (sample)",
                    value=sample or "—",
                    inline=False)
    else:
        e.add_field(name="Claimants", value="None", inline=False)
    await ctx.send(embed=e)


# ---------------- Extension entry point ----------------
async def setup(bot: commands.Bot):
    # Add Cog
    await bot.add_cog(FunMeters(bot))

    # Register module-level commands on the bot
    bot.add_command(airdrop_cmd)
    bot.add_command(join_airdrop_cmd)
    bot.add_command(airdrop_status_cmd)
    bot.add_command(airdrop_verify_cmd)
