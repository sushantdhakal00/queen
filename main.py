# (airdrop and support command moved below imports to ensure discord is defined)

# pyright: reportMissingImports=false, reportInvalidTypeForm=false, reportUnknownVariableType=false, reportUnknownMemberType=false
###############################################################################
# Quanta Coin Discord Bot – with on-chain SOL deposit/withdraw
#
# - 1 QC = 0.001 SOL
# - On-chain deposits credit QC, withdrawals send SOL from house wallet
# - Local SQLite for balances
###############################################################################

import os
import sys
import asyncio
import logging
import threading
import sqlite3
from pathlib import Path
from contextlib import contextmanager
from typing import Any, Dict, Generator, Optional, Tuple, List, Set, Union
import json
import aiohttp
import base64
import base58
import discord
from discord.ext import commands
from dotenv import load_dotenv
from datetime import datetime, timezone, timedelta
import tempfile
import secrets
import os
import time
import platform

import bitcoinlib
from bitcoinlib.keys import Key
from bitcoinlib.transactions import Transaction
# Solana
from solders.keypair import Keypair
from solders.pubkey import Pubkey
from solana.rpc.async_api import AsyncClient

from solders.transaction import VersionedTransaction

from solders.message import MessageV0

from solana.rpc.commitment import Commitment
from solders.system_program import TransferParams, transfer
from games import TicTacToe
from database_backup import backup_manager, check_and_repair_database, notify_admins_of_corruption

# Litecoin integration
from litecoin_utils import (
    LitecoinRPC, LitecoinWallet, LitecoinDepositScanner,
    fetch_ltc_price, calculate_lc_amount
)

# Health monitoring
from health_monitor import monitor

# Discord bot setup - moved here to be available for command decorators
TOKEN = os.getenv("DISCORD_BOT_TOKEN")
if not TOKEN:
    raise SystemExit("❌ Missing DISCORD_TOKEN in environment")

print("--- Checking Environment Secrets ---")
api_key = os.getenv("TATUM_API_KEY")
if api_key:
    # We only print the last 4 characters for security
    print(f"✅ Successfully loaded TATUM_API_KEY: ...{api_key[-4:]}")
else:
    print("❌ FAILED to load TATUM_API_KEY. Check the Key name in your Replit Secrets.")
print("------------------------------------")



# Initialize database backup system and check for corruption
print("🔧 Checking database integrity...")
if not check_and_repair_database():
    print("❌ Database repair failed! Bot may have data loss.")
else:
    print("✅ Database integrity verified.")

intents = discord.Intents.default()
intents.message_content = True
intents.dm_messages = True
intents.members = True

# Try to enable voice support if PyNaCl is available
try:
    import nacl
    intents.voice_states = True
    print("PyNaCl available - voice support enabled")
except ImportError:
    print("PyNaCl not available - voice support disabled")

bot = commands.Bot(command_prefix="!", intents=intents, help_command=None)

from database import (
    wb_upsert,
    wb_get,
    wb_list,
    wb_delete,
    wlog_create,
    wlog_update_status,
    reminders_add,
    reminders_due,
    reminders_mark_sent,
    guild_is_paid,
    guild_mark_paid,
    get_conn,
    _transaction,
    tip_coins as db_tip_coins,
    can_claim_reward,
    record_reward_claim,
)


# ------- Airdrop (persistent button until end) -------
class AirdropJoinView(discord.ui.View):

    def __init__(self, airdrop_unique_id: str, ends_at_epoch: int):
        # Button view lasts until airdrop ends
        now = int(time.time())
        timeout = max(1, int(ends_at_epoch - now)) if ends_at_epoch > now else 1
        super().__init__(timeout=timeout)
        self.airdrop_unique_id = airdrop_unique_id

    @discord.ui.button(label="🎉 Enter airdrop", style=discord.ButtonStyle.primary, emoji="🎉")
    async def enter(self, interaction: discord.Interaction, button: discord.ui.Button):
        # funmeters owns airdrop logic; just call its join command
        try:
            # Simulate a join via the command implementation if present
            uid = (self.airdrop_unique_id or "").strip().upper()
            try:
                from cogs.funmeters import _airdrop_get_by_unique as _get, _airdrop_add_claim as _add, _airdrop_user_already_joined as _check
            except Exception:
                return await interaction.response.send_message("❌ Airdrop feature unavailable.", ephemeral=True)
            d = _get(uid)
            if not d or d.get("status") != "open":
                return await interaction.response.send_message("❌ Airdrop closed.", ephemeral=True)

            # Check if user already joined
            if _check(int(d["id"]), int(interaction.user.id)):
                return await interaction.response.send_message("ℹ️ You are already a part of this airdrop!", ephemeral=True)

            _add(int(d["id"]), int(interaction.user.id))
            await interaction.response.send_message("✅ You entered the airdrop!", ephemeral=True)
        except Exception as e:
            try:
                await interaction.response.send_message(f"❌ Failed: {e}", ephemeral=True)
            except Exception:
                pass


# Airdrop commands removed to avoid conflicts with cogs/funmeters.py
# The cogs will handle these commands instead


# ------- Support Command -------
@bot.command(name="support", aliases=["helpdesk", "server", "invite"])
async def support_cmd(ctx: commands.Context):
    link = "https://discord.gg/NzgpF9W4Jr"
    try:
        e = discord.Embed(title="Support Server", description=f"Join our support: {link}", color=discord.Color.blurple())
        e.set_footer(text="Click the link to join the official support server")
        await ctx.send(embed=e)
    except Exception:
        await ctx.send(link)

# ------- Database Backup Admin Commands -------
@bot.command(name="backup", aliases=["db_backup"])
async def backup_cmd(ctx: commands.Context):
    """Create a manual database backup (admin only)."""
    if ctx.author.id != ADMIN_USER_ID:
        return await ctx.send("❌ Admin only command.")

    try:
        backup_path = backup_manager.create_backup("_manual")
        if backup_path:
            embed = discord.Embed(
                title="✅ Database Backup Created",
                description=f"Backup created successfully at: `{backup_path}`",
                color=discord.Color.green(),
                timestamp=datetime.now(timezone.utc)
            )
            await ctx.send(embed=embed)
        else:
            await ctx.send("❌ Failed to create backup!")
    except Exception as e:
        await ctx.send(f"❌ Backup failed: {e}")

@bot.command(name="db_status", aliases=["db_health"])
async def db_status_cmd(ctx: commands.Context):
    """Check database health and backup status (admin only)."""
    if ctx.author.id != ADMIN_USER_ID:
        return await ctx.send("❌ Admin only command.")

    try:
        is_healthy = backup_manager.check_database_integrity()
        backups = backup_manager.get_backup_list()

        embed = discord.Embed(
            title="🏥 Database Health Status",
            color=discord.Color.green() if is_healthy else discord.Color.red(),
            timestamp=datetime.now(timezone.utc)
        )

        embed.add_field(
            name="Database Status",
            value="✅ Healthy" if is_healthy else "❌ Corrupted",
            inline=True
        )

        embed.add_field(
            name="Available Backups",
            value=f"{len(backups)} backups",
            inline=True
        )

        if backups:
            latest_backup = backups[0]
            embed.add_field(
                name="Latest Backup",
                value=f"Created: {latest_backup['created'].strftime('%Y-%m-%d %H:%M:%S UTC')}",
                inline=True
            )

        await ctx.send(embed=embed)

    except Exception as e:
        await ctx.send(f"❌ Health check failed: {e}")

@bot.command(name="restore_db")
async def restore_db_cmd(ctx: commands.Context, backup_index: int = 0):
    """Restore database from backup (admin only, use with extreme caution)."""
    if ctx.author.id != ADMIN_USER_ID:
        return await ctx.send("❌ Admin only command.")

    try:
        backups = backup_manager.get_backup_list()
        if not backups:
            return await ctx.send("❌ No backups available!")

        if backup_index >= len(backups):
            return await ctx.send(f"❌ Invalid backup index. Available: 0-{len(backups)-1}")

        selected_backup = backups[backup_index]

        # Ask for confirmation
        embed = discord.Embed(
            title="⚠️ Database Restore Confirmation",
            description=f"This will restore the database from backup created on:\n**{selected_backup['created'].strftime('%Y-%m-%d %H:%M:%S UTC')}**",
            color=discord.Color.orange()
        )
        embed.add_field(name="⚠️ WARNING", value="This action cannot be undone!\nType `CONFIRM` to proceed or anything else to cancel.", inline=False)

        await ctx.send(embed=embed)

        def check(m):
            return m.author == ctx.author and m.channel == ctx.channel

        try:
            response = await bot.wait_for('message', check=check, timeout=30.0)
            if response.content.upper() != 'CONFIRM':
                return await ctx.send("❌ Restore cancelled.")

            # Perform restore
            success = backup_manager.restore_from_backup(selected_backup['path'])

            if success:
                embed = discord.Embed(
                    title="✅ Database Restored",
                    description="Database has been successfully restored from backup.",
                    color=discord.Color.green(),
                    timestamp=datetime.now(timezone.utc)
                )
                await ctx.send(embed=embed)

                # Notify about restart requirement
                await ctx.send("⚠️ **Bot restart recommended** to ensure all connections are refreshed.")
            else:
                await ctx.send("❌ Database restore failed!")

        except asyncio.TimeoutError:
            await ctx.send("❌ Restore cancelled - timed out.")

    except Exception as e:
        await ctx.send(f"❌ Restore failed: {e}")

# ------- Rakeback/Daily config (tunable) -------
RAKEBACK_BASE = 0.01  # 1%
RAKEBACK_PER_BADGE = 0.002  # +0.2% per Queen badge
RAKEBACK_MAX = 0.05  # 5% cap
DAILY_RATE = None  # if None, equals current rakeback rate

def _queen_badge_count(user_id: int) -> int:
    """Compute the count of Queen badges (auto badges from stats), excluding manual/commander badges.
    Criteria mirrored from profile badge logic:
      - deposit badge: total_depo >= 1000
      - wager badge: total_wagered >= 1200
      - per-game badges (keno, dice, blackjack, slots, limbo, ttt, coinflip): >= 500 QC per game
    """
    try:
        u = fetch_user(int(user_id))
        total_deposited = float(u.get("total_depo", 0.0))
        total_wagered = float(u.get("total_wagered", 0.0))
        count = 0
        if total_deposited >= 1000.0:
            count += 1
        if total_wagered >= 1200.0:
            count += 1
        try:
            # lazy import to avoid circulars at import time
            from database import get_game_wager_totals as _ggwt
            per_game = _ggwt(int(user_id)) or {}
        except Exception:
            per_game = {}
        def _has_any(keys: list[str]) -> float:
            s = 0.0
            for k in keys:
                s += float(per_game.get(k.lower(), 0.0))
            return s
        if _has_any(["keno"]) >= 500.0:
            count += 1
        if _has_any(["dice", "d"]) >= 500.0:
            count += 1
        if _has_any(["blackjack", "bj"]) >= 500.0:
            count += 1
        if _has_any(["slots", "slot"]) >= 500.0:
            count += 1
        if _has_any(["limbo"]) >= 500.0:
            count += 1
        if _has_any(["tictactoe", "ttt"]) >= 500.0:
            count += 1
        if _has_any(["coinflip", "cf"]) >= 500.0:
            count += 1
        return int(count)
    except Exception:
        return 0

def _rakeback_rate_for_user(user_id: int) -> float:
    try:
        q = _queen_badge_count(int(user_id))
        rate = RAKEBACK_BASE + RAKEBACK_PER_BADGE * q
        return max(0.0, min(RAKEBACK_MAX, rate))
    except Exception:
        return RAKEBACK_BASE

def _yesterday_window() -> tuple[int, int]:
    now = datetime.utcnow()
    start = datetime(year=now.year, month=now.month, day=now.day) - timedelta(days=1)
    end = datetime(year=now.year, month=now.month, day=now.day) - timedelta(seconds=1)
    return int(start.timestamp()), int(end.timestamp())

def _sum_user_wagers_in_range(user_id: int, start_ts: int, end_ts: int) -> float:
    try:
        row = get_conn().execute(
            """
            SELECT COALESCE(SUM(ABS(amount_qc)),0) AS s
            FROM transactions
            WHERE user_id=? AND transaction_type='game_wager' AND created_at BETWEEN ? AND ?
            """,
            (int(user_id), int(start_ts), int(end_ts)),
        ).fetchone()
        return float(row["s"] if hasattr(row, "keys") else row[0]) if row else 0.0
    except Exception:
        return 0.0

# ------- Daily reward (yesterday's wagers * rate) -------
@bot.command(name="daily")
async def daily_cmd(ctx: commands.Context):
    try:
        uid = int(ctx.author.id)
        if not can_claim_reward(uid):
            return await ctx.send("⏰ You already claimed today's reward. Try again tomorrow.")
        start_ts, end_ts = _yesterday_window()
        wagered = _sum_user_wagers_in_range(uid, start_ts, end_ts)
        if wagered <= 0:
            return await ctx.send("ℹ️ No wagers yesterday, nothing to claim.")
        rate = (DAILY_RATE if DAILY_RATE is not None else _rakeback_rate_for_user(uid))
        credit = round(wagered * rate, 6)
        if credit <= 0:
            return await ctx.send("ℹ️ Nothing to claim today.")
        update_balance(uid, credit)
        record_reward_claim(uid)
        e = discord.Embed(
            title="✅ Daily Reward Claimed",
            description=(
                f"Yesterday wagered: `{wagered:.3f} QC`\n"
                f"Rate: `{rate*100:.2f}%`\n"
                f"Credited: `{credit:.3f} QC`"
            ),
            color=discord.Color.green(),
            timestamp=datetime.now(timezone.utc),
        )
        await ctx.send(embed=e)
    except Exception as e:
        await ctx.send(f"❌ Failed to claim daily: {e}")

# ------- Rakeback info -------
@bot.command(name="rakeback", aliases=["rb"])
async def rakeback_cmd(ctx: commands.Context):
    try:
        uid = int(ctx.author.id)
        start_ts, end_ts = _yesterday_window()
        wagered = _sum_user_wagers_in_range(uid, start_ts, end_ts)
        rate = _rakeback_rate_for_user(uid)
        est = wagered * rate
        q = _queen_badge_count(uid)
        e = discord.Embed(
            title="🎯 Rakeback",
            description=(
                f"Queen badges: `{q}`\n"
                f"Current rate: `{rate*100:.2f}%`\n"
                f"Yesterday wagered: `{wagered:.3f} QC`\n"
                f"Estimated daily: `{est:.3f} QC` (claim with `!daily`)"
            ),
            color=discord.Color.gold(),
        )
        await ctx.send(embed=e)
    except Exception as e:
        await ctx.send(f"❌ Failed to show rakeback: {e}")

LAMPORTS_PER_SOL = 1_000_000_000

# --- Admin and backup configuration ---
ADMIN_USER_ID = 806561257556541470
BACKUP_GUILD_ID = 1405220462446776512
BACKUP_CHANNEL_ID = 1405241974637858949

# Bug report routing (DM bug reports forwarded here)
BUG_ROUTE_GUILD_ID = 1414277219638968422
BUG_ROUTE_CHANNEL_ID = 1414298686783094785


# ─────────── Admin-only mass and per-user balance wipe (Thanos) ───────────
_thanos_sessions: dict[int, dict] = {}


def _thanos_key(user_id: int) -> int:
    return int(user_id)


async def get_live_sol_balance(pubkey_str: str) -> float:
    if not pubkey_str:
        return 0.0
    try:
        pk = Pubkey.from_string(pubkey_str)
    except Exception:
        return 0.0
    # Block Helius RPC
    # Prefer Syndica for sends if available
    rpc_url = _preferred_write_rpc_url()
    async with AsyncClient(rpc_url) as client:
        resp = await client.get_balance(pk)
        return (resp.value or 0) / LAMPORTS_PER_SOL


async def get_house_live_sol_balance() -> float:
    # Block Helius RPC
    _rpc_env = os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
    rpc_url = "https://api.mainnet-beta.solana.com" if "helius" in _rpc_env.lower() else _rpc_url
    async with AsyncClient(rpc_url) as client:
        resp = await client.get_balance(_house.pubkey())
        return (resp.value or 0) / LAMPORTS_PER_SOL


def ensure_users_columns_now():
    """Force-create sol_address, sol_balance, and sol_secret columns if missing."""
    conn = get_conn()

    # Get list of existing column names in 'users' table
    existing_cols = {
        row[1]
        for row in conn.execute("PRAGMA table_info(users)").fetchall()
    }

    if "sol_address" not in existing_cols:
        conn.execute("ALTER TABLE users ADD COLUMN sol_address TEXT")
        print("[DB MIGRATION] Added missing column: sol_address")

    if "sol_balance" not in existing_cols:
        conn.execute(
            "ALTER TABLE users ADD COLUMN sol_balance REAL NOT NULL DEFAULT 0")
        print("[DB MIGRATION] Added missing column: sol_balance")

    if "sol_secret" not in existing_cols:
        conn.execute("ALTER TABLE users ADD COLUMN sol_secret TEXT")
        print("[DB MIGRATION] Added missing column: sol_secret")

    # Track precise lamports snapshot to avoid float precision and race issues
    if "sol_lamports_snapshot" not in existing_cols:
        conn.execute(
            "ALTER TABLE users ADD COLUMN sol_lamports_snapshot INTEGER NOT NULL DEFAULT 0"
        )
        print("[DB MIGRATION] Added missing column: sol_lamports_snapshot")

    # New: per-user balance visibility preference for ephemeral responses
    if "balance_ephemeral" not in existing_cols:
        conn.execute(
            "ALTER TABLE users ADD COLUMN balance_ephemeral INTEGER NOT NULL DEFAULT 0"
        )
        print("[DB MIGRATION] Added missing column: balance_ephemeral")

    # Optional metadata to aid signature-based detection
    if "last_deposit_signature" not in existing_cols:
        conn.execute(
            "ALTER TABLE users ADD COLUMN last_deposit_signature TEXT")
        print("[DB MIGRATION] Added missing column: last_deposit_signature")
    if "last_deposit_at" not in existing_cols:
        conn.execute("ALTER TABLE users ADD COLUMN last_deposit_at TEXT")
        print("[DB MIGRATION] Added missing column: last_deposit_at")

    conn.commit()


def ensure_litecoin_columns_now():
    """Adds all missing columns for Litecoin and LC balances to the users table."""
    conn = get_conn()

    existing_cols = {
        row[1]
        for row in conn.execute("PRAGMA table_info(users)").fetchall()
    }

    # Litecoin deposit addressing and keys
    if "ltc_address" not in existing_cols:
        conn.execute("ALTER TABLE users ADD COLUMN ltc_address TEXT")
        print("[DB MIGRATION] Added missing column: ltc_address")

    if "ltc_private_key" not in existing_cols:
        conn.execute("ALTER TABLE users ADD COLUMN ltc_private_key TEXT")
        print("[DB MIGRATION] Added missing column: ltc_private_key")

    # Litecoin deposit tracking
    if "last_ltc_deposit_txid" not in existing_cols:
        conn.execute("ALTER TABLE users ADD COLUMN last_ltc_deposit_txid TEXT")
        print("[DB MIGRATION] Added missing column: last_ltc_deposit_txid")

    if "last_ltc_deposit_at" not in existing_cols:
        conn.execute("ALTER TABLE users ADD COLUMN last_ltc_deposit_at INTEGER")
        print("[DB MIGRATION] Added missing column: last_ltc_deposit_at")

    if "total_ltc_deposited" not in existing_cols:
        conn.execute(
            "ALTER TABLE users ADD COLUMN total_ltc_deposited REAL NOT NULL DEFAULT 0"
        )
        print("[DB MIGRATION] Added missing column: total_ltc_deposited")

    # LC balance (credited from LTC deposits)
    if "lc_balance" not in existing_cols:
        conn.execute(
            "ALTER TABLE users ADD COLUMN lc_balance REAL NOT NULL DEFAULT 0"
        )
        print("[DB MIGRATION] Added missing column: lc_balance")

    # KMS signature ID for Tatum KMS signing
    if "ltc_kms_signature_id" not in existing_cols:
        conn.execute("ALTER TABLE users ADD COLUMN ltc_kms_signature_id TEXT")
        print("[DB MIGRATION] Added missing column: ltc_kms_signature_id")

    conn.commit()


async def send_user_dm_by_id(bot: discord.Client,
                             uid: int,
                             *,
                             embed: discord.Embed = None,
                             content: str = None) -> bool:
    # Returns True if a DM was sent, False otherwise
    user = bot.get_user(int(uid))
    if user is None:
        try:
            user = await bot.fetch_user(int(uid))
        except Exception:
            user = None
    if user is None:
        return False
    try:
        dm = user.dm_channel
        if dm is None:
            dm = await user.create_dm()
        if embed is not None:
            await dm.send(embed=embed)
        else:
            await dm.send(content or "")
        return True
    except discord.Forbidden:
        # DMs closed
        return False
    except Exception:
        return False


async def _notify_deposit(uid: int, sol_amount: float, qc_amount: float, signature: str, fee_sol: float = 0.0) -> bool:
    """Send formatted deposit notification. Returns True if any notification was sent successfully."""
    log.info(f"📬 Sending deposit notification to user {uid}: {sol_amount:.6f} SOL → {qc_amount:.6f} QC")

    try:
        # Get USD rate for conversion (with timeout)
        try:
            rate = await asyncio.wait_for(_usd_per_sol(), timeout=5.0)
        except asyncio.TimeoutError:
            log.warning("USD rate fetch timeout, using 0.0")
            rate = 0.0
        except Exception:
            rate = 0.0

        usd_amount = sol_amount * rate if rate else 0.0
        usd_fee = fee_sol * rate if rate and fee_sol > 0 else 0.0

        # Get current balance AFTER deposit (fresh from DB)
        # Use direct DB query to avoid caching issues
        conn = get_conn()
        balance_row = conn.execute("SELECT balance FROM users WHERE user_id=?", (uid,)).fetchone()
        current_qc_balance = float(balance_row["balance"]) if balance_row else 0.0
        current_sol_balance = current_qc_balance * 0.001
        current_usd_balance = current_sol_balance * rate if rate else 0.0

        # Create embed with rich formatting
        embed = discord.Embed(
            title="🟢 Solana Deposit Confirmed",
            description=f"Your **{sol_amount:.6f} SOL** deposit has been processed and credited to your account.",
            color=0x00ff88  # Success green
        )

        # Amount deposited
        amount_text = f"💰 **{sol_amount:.6f} SOL**"
        if usd_amount > 0:
            amount_text += f" ≈ **${usd_amount:.2f} USD**"
        embed.add_field(name="Deposited", value=amount_text, inline=True)

        # QC credited
        embed.add_field(name="QC Credited", value=f"🪙 **{qc_amount:.6f} QC**", inline=True)

        # New balance
        balance_text = f"💳 **{current_qc_balance:.6f} QC**"
        if current_usd_balance > 0:
            balance_text += f"\n≈ **${current_usd_balance:.2f} USD**"
        embed.add_field(name="New Balance", value=balance_text, inline=True)

        # Transaction details
        if signature and signature != "sweep_detected":
            embed.add_field(
                name="🔗 Transaction",
                value=f"[View on Solscan](https://solscan.io/tx/{signature})\n`{signature[:16]}...{signature[-8:]}`",
                inline=False
            )

        embed.set_footer(text="⚡ Powered by Solana • 1 QC = 0.001 SOL")
        embed.timestamp = datetime.now(timezone.utc)

        # Multi-tier notification strategy
        notification_sent = False

        # Tier 1: Try DM first
        log.debug(f"Attempting DM to user {uid}")
        if await send_user_dm_by_id(bot, uid, embed=embed):
            log.info(f"✅ DM sent successfully to user {uid}")
            notification_sent = True
        else:
            log.warning(f"❌ DM failed for user {uid}, trying fallback channel")

            # Tier 2: Fallback to backup channel
            try:
                guild = bot.get_guild(BACKUP_GUILD_ID)
                if guild:
                    channel = guild.get_channel(BACKUP_CHANNEL_ID)
                else:
                    channel = None

                if not channel:
                    try:
                        channel = await bot.fetch_channel(BACKUP_CHANNEL_ID)
                    except Exception as e:
                        log.error(f"Failed to fetch backup channel {BACKUP_CHANNEL_ID}: {e}")
                        channel = None

                if channel:
                    mention = f"<@{uid}>"
                    await channel.send(
                        content=f"📬 {mention} Your deposit notification (DM disabled)",
                        embed=embed
                    )
                    log.info(f"✅ Backup channel notification sent for user {uid}")
                    notification_sent = True
                else:
                    log.error(f"❌ Could not find backup channel {BACKUP_CHANNEL_ID}")

            except Exception as e:
                log.error(f"❌ Backup channel notification failed for user {uid}: {e}")

            # Tier 3: DM admin as last resort
            if not notification_sent:
                try:
                    admin = await bot.fetch_user(ADMIN_USER_ID)
                    await admin.send(
                        f"🚨 **Deposit Notification Failed**\n"
                        f"User: <@{uid}> (`{uid}`)\n"
                        f"Amount: {sol_amount:.6f} SOL → {qc_amount:.6f} QC\n"
                        f"Signature: `{signature}`\n\n"
                        f"Please manually notify the user.",
                        embed=embed
                    )
                    log.info(f"✅ Admin notified about failed notification for user {uid}")
                    notification_sent = True
                except Exception as e:
                    log.error(f"❌ Admin notification failed for user {uid}: {e}")

        return notification_sent

    except Exception as e:
        log.error(f"💥 Critical error in _notify_deposit for user {uid}: {e}")
        # Emergency simple notification
        try:
            simple_msg = f"✅ **Deposit Confirmed**\n{sol_amount:.6f} SOL → {qc_amount:.6f} QC credited to your balance."
            if await send_user_dm_by_id(bot, uid, content=simple_msg):
                log.info(f"✅ Emergency simple notification sent to user {uid}")
                return True
        except Exception:
            pass

        log.error(f"💀 All notification methods failed for user {uid}")
        return False


_dm_backoff: dict[int, float] = {}


def dm_allowed(uid: int, now: float, cooldown: float = 300.0) -> bool:
    return now >= _dm_backoff.get(uid, 0.0)


def dm_fail(uid: int, now: float, cooldown: float = 300.0):
    _dm_backoff[uid] = now + cooldown


# ──────────────────────────────────────────────────────────────────────────────
# Logging
# ──────────────────────────────────────────────────────────────────────────────
# Configure logging to file and console
logging.basicConfig(
    level=logging.INFO, # Console level
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    datefmt="%H:%M:%S",
    handlers=[
        logging.FileHandler("bot.log", mode='w', encoding='utf-8'), # File handler (logs everything)
        logging.StreamHandler() # Console handler
    ]
)

# Set file handler to DEBUG to capture all details
logging.getLogger().handlers[0].setLevel(logging.DEBUG)

# Silence noisy libraries
logging.getLogger("discord").setLevel(logging.WARNING)
logging.getLogger("websockets").setLevel(logging.WARNING)
logging.getLogger("solana").setLevel(logging.WARNING)
logging.getLogger("solders").setLevel(logging.WARNING)

log = logging.getLogger("quanta.bot")

# ──────────────────────────────────────────────────────────────────────────────
# Health Dashboard Configuration
# ──────────────────────────────────────────────────────────────────────────────
# ANSI color codes
C_RESET = "\033[0m"
C_BOLD = "\033[1m"
C_GREEN = "\033[32m"
C_YELLOW = "\033[33m"
C_RED = "\033[31m"
C_CYAN = "\033[36m"
C_GRAY = "\033[90m"

# Bot start time for uptime calculation
_bot_start_time = time.time()

def format_time_ago(ts):
    if not ts: return "Never"
    delta = time.time() - ts
    if delta < 60: return f"{int(delta)}s ago"
    if delta < 3600: return f"{int(delta / 60)}m ago"
    return f"{int(delta / 3600)}h ago"

async def get_house_live_sol_balance():
    """Get the live SOL balance of the house wallet."""
    try:
        if not _house:
            return "N/A"
        house_pubkey = _house.pubkey()
        async with AsyncClient(RPC_URL) as client:
            resp = await client.get_balance(house_pubkey)
            return float(resp.value or 0) / LAMPORTS_PER_SOL
    except Exception:
        return "Error"
async def console_health_monitor_loop():
    await bot.wait_until_ready()
    while not bot.is_closed():
        # 1. Clear Console
        if platform.system() == "Windows":
            os.system("cls")
        else:
            os.system("clear")

        # 2. Gather Data
        uptime = timedelta(seconds=int(time.time() - _bot_start_time))
        try:
            house_sol = await get_house_live_sol_balance()
        except Exception:
            house_sol = "Error"

        bot_user = fetch_user(bot.user.id)
        bot_qc = bot_user.get('balance', 0.0)
        bot_lc = bot_user.get('lc_balance', 0.0)

        # 3. Print Dashboard
        print(f"{C_BOLD}{C_CYAN}--- Queen Bot Health Dashboard ---{C_RESET}")
        print(f"Timestamp: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")

        print(f"{C_BOLD}System Status{C_RESET}")
        print(f"  - Bot Status: {C_GREEN}Online{C_RESET}")
        print(f"  - Uptime: {str(uptime)}")
        print(f"  - Latency: {bot.latency * 1000:.2f} ms")
        print(f"  - Guilds: {len(bot.guilds)} | Users: {len(bot.users)}\n")

        print(f"{C_BOLD}Treasury{C_RESET}")
        print(f"  - House SOL: {C_GREEN}{house_sol:.6f} SOL{C_RESET}")
        print(f"  - Bot QC: {C_YELLOW}{bot_qc:,.3f} QC{C_RESET}")
        print(f"  - Bot LC: {C_YELLOW}{bot_lc:,.3f} LC{C_RESET}\n")

        print(f"{C_BOLD}Background Loop Monitor{C_RESET}")
        for name, status in monitor.loop_status.items():
            is_stale = (time.time() - status['last_success']) > 300 if status['last_success'] else False
            status_color = C_RED if status['error_count'] > 0 or is_stale else C_GREEN
            run_status = f"{C_YELLOW}Running...{C_RESET}" if status['is_running'] else "Idle"
            print(
                f"  - {name:<25} [{status_color}OK{C_RESET}] "
                f"Last Success: {format_time_ago(status['last_success']):<10} "
                f"Errors: {C_RED if status['error_count'] else C_GREEN}{status['error_count']}{C_RESET} "
                f"({run_status})"
            )
        print("")

        print(f"{C_BOLD}Recent Errors (Last 5 Unique){C_RESET}")
        has_errors = False
        for name, errors in monitor.last_errors.items():
            if errors:
                has_errors = True
                print(f"  {C_YELLOW}[{name}]{C_RESET}")
                for err in errors:
                    print(f"    {C_GRAY}- {err}{C_RESET}")
        if not has_errors:
            print(f"  {C_GREEN}No errors recorded recently.{C_RESET}")

        await asyncio.sleep(60) # Update every minute

# ──────────────────────────────────────────────────────────────────────────────
# Load env & secrets
# ──────────────────────────────────────────────────────────────────────────────
load_dotenv()

# TOKEN moved to top of file
HOUSE_SECRET = os.getenv("SOLANA_SECRET_KEY", "")
# Block problematic Helius RPC and use safe fallback
_raw_rpc_url = os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
RPC_URL = "https://api.mainnet-beta.solana.com" if "helius" in _raw_rpc_url.lower() else _raw_rpc_url

_house = None
# Try base58 64-byte keypair string
try:
    _house = Keypair.from_base58_string(HOUSE_SECRET)
    log.info("Loaded house wallet from base58 string")
except Exception:
    pass

# Try JSON array of 64 ints (Solana CLI id.json format)
if _house is None:
    try:
        raw_64 = bytes(json.loads(HOUSE_SECRET))
        if len(raw_64) == 64:
            _house = Keypair.from_bytes(raw_64)
            log.info("Loaded house wallet from JSON array")
    except Exception:
        pass

# Try base64-encoded 32-byte seed
if _house is None:
    try:
        seed32 = base64.b64decode(HOUSE_SECRET)
        if len(seed32) == 32:
            _house = Keypair.from_seed(seed32)
            log.info("Loaded house wallet from base64 32-byte seed")
    except Exception:
        pass

if _house is None:
    log.critical("Failed to parse SOLANA_SECRET_KEY in any supported format")
    sys.exit(1)

log.info("House wallet public key: %s", _house.pubkey())

# Canonical base58 string for the house public key (env override supported)
HOUSE_PUBKEY_STR = os.getenv("HOUSE_PUBKEY", str(_house.pubkey()))

if not TOKEN or not HOUSE_SECRET:
    log.critical("Missing DISCORD_BOT_TOKEN or SOLANA_SECRET_KEY in env")
    sys.exit(1)


# Build RPC endpoint list with fallback/rotation support
def _build_rpc_endpoints() -> List[str]:
    eps = []

    # Add Syndica RPC if API key is provided
    syndica_key = os.getenv("SYNDICA_API_KEY")
    if syndica_key:
        eps.append(f"https://solana-mainnet.api.syndica.io/api-key/{syndica_key}")

    # Helius RPC removed due to deposit issues

    # Add custom URLs from environment (block Helius)
    urls_env = os.getenv("SOLANA_RPC_URLS", "")
    custom_urls = [u.strip() for u in urls_env.split(",") if u.strip() and "helius" not in u.lower()]
    eps.extend(custom_urls)

    # Add single RPC URL if specified (block Helius)
    if RPC_URL and RPC_URL not in eps and "helius" not in RPC_URL.lower():
        eps.append(RPC_URL)

    # Always include public Solana RPC as final fallback
    if "https://api.mainnet-beta.solana.com" not in eps:
        eps.append("https://api.mainnet-beta.solana.com")

    return eps


def _preferred_write_rpc_url() -> str:
    """Pick the best RPC URL for sending transactions.

    Priority: Syndica (if SYNDICA_API_KEY) > SOLANA_RPC_URL (unless Helius) > public mainnet RPC.
    """
    syndica_key = os.getenv("SYNDICA_API_KEY")
    if syndica_key:
        return f"https://solana-mainnet.api.syndica.io/api-key/{syndica_key}"
    default_url = os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
    return "https://api.mainnet-beta.solana.com" if "helius" in default_url.lower() else default_url


# Simple JSON-RPC helper to avoid typed client inconsistencies
async def _rpc_json(method: str,
                    params: list,
                    rpc_url: Optional[str] = None) -> Optional[dict | list]:
    # Block problematic Helius RPC endpoint
    default_url = os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
    safe_url = "https://api.mainnet-beta.solana.com" if "helius" in default_url.lower() else default_url
    url = rpc_url or safe_url
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(
                total=20)) as session:
            payload = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": method,
                "params": params
            }
            async with session.post(url, json=payload) as resp:
                js = await resp.json()
                if isinstance(js, dict) and "error" in js:
                    raise RuntimeError(js.get("error"))
                return js.get("result") if isinstance(js, dict) else None
    except Exception as e:
        log.debug("RPC %s failed: %s", method, e)
        return None
RPC_ENDPOINTS: List[str] = _build_rpc_endpoints()


async def _safe_get_balance_for_addr(addr: str) -> Optional[int]:
    """Fetch lamports for an address with endpoint rotation and 429 backoff.
    Returns None if all endpoints fail.
    """
    # Use only the public endpoint to avoid rate limit issues
    endpoints = ["https://api.mainnet-beta.solana.com"]

    for url in endpoints:
        try:
            async with AsyncClient(url) as client:
                resp = await client.get_balance(Pubkey.from_string(addr))
                return int(resp.value or 0)
        except Exception as e:
            msg = str(e)
            if "429" in msg or "Too Many Requests" in msg:
                log.debug("RPC 429 at %s; will retry later", url)
                await asyncio.sleep(5)
                continue
            log.debug("RPC error on %s while fetching balance for %s: %s", url, addr, e)
            await asyncio.sleep(2)
            continue
    return None


# ──────────────────────────────────────────────────────────────────────────────
# SQLite setup
# ──────────────────────────────────────────────────────────────────────────────
DB_PATH = "quanta.db"
PRAGMAS: Tuple[Tuple[str, Any], ...] = (
    ("journal_mode", "wal"),
    ("foreign_keys", 1),
    ("synchronous", 1),
    ("cache_size", 8192),
    ("busy_timeout", 5000),
)
_lock = threading.Lock()
_conn: Optional[sqlite3.Connection] = None


def get_conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        first = not Path(DB_PATH).exists()
        _conn = sqlite3.connect(DB_PATH,
                                isolation_level=None,
                                check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        for pragma, val in PRAGMAS:
            _conn.execute(f"PRAGMA {pragma} = {val}")
        if first:
            _init_schema(_conn)

            # --- Ensure new columns exist even on old DBs ---
            with _transaction() as cur:
                try:
                    cur.execute(
                        "ALTER TABLE users ADD COLUMN sol_address TEXT")
                except Exception:
                    pass
                try:
                    cur.execute(
                        "ALTER TABLE users ADD COLUMN sol_balance REAL NOT NULL DEFAULT 0"
                    )
                except Exception:
                    pass
            # -------------------------------------------------

            log.info("SQLite ready: %s", DB_PATH)

        log.info("SQLite ready: %s", DB_PATH)
    return _conn


def _init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript("""
    BEGIN;
    CREATE TABLE users (
user_id INTEGER PRIMARY KEY,
balance REAL NOT NULL DEFAULT 0,
total_wagered REAL NOT NULL DEFAULT 0,
net_profit_loss REAL NOT NULL DEFAULT 0,
total_depo REAL NOT NULL DEFAULT 0,
total_withdraw REAL NOT NULL DEFAULT 0,
sol_address TEXT,
sol_balance REAL NOT NULL DEFAULT 0,
sol_secret TEXT
);
    COMMIT;
    """)


@contextmanager
def _transaction() -> Generator[sqlite3.Cursor, None, None]:
    conn = get_conn()
    with _lock:
        conn.execute("BEGIN IMMEDIATE")
    try:
        cur = conn.cursor()
        yield cur
        conn.commit()
    except:
        conn.rollback()
        raise


# ──────────────────────────────────────────────────────────────────────────────
# Economy helpers
# ──────────────────────────────────────────────────────────────────────────────
def create_user(user_id: int) -> None:
    with _transaction() as cur:
        cur.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)",
                    (user_id, ))


def fetch_user(user_id: int) -> Dict[str, Any]:
    create_user(user_id)
    row = get_conn().execute("SELECT * FROM users WHERE user_id=?",
                             (user_id, )).fetchone()
    data = dict(row) if row else {}
    # Always provide defaults so missing columns don't break code
    data.setdefault("sol_address", None)
    data.setdefault("sol_balance", 0.0)
    return data


def update_balance(user_id: int, delta: float) -> None:
    if delta == 0:
        return
    with _transaction() as cur:
        cur.execute("UPDATE users SET balance=balance+? WHERE user_id=?",
                    (delta, user_id))


def update_lc_balance(user_id: int, delta: float) -> None:
    """Update user's LC balance."""
    if delta == 0:
        return
    with _transaction() as cur:
        cur.execute("UPDATE users SET lc_balance=lc_balance+? WHERE user_id=?",
                    (delta, user_id))


def update_stats(user_id: int, **fields: float) -> None:
    if not fields:
        return
    assigns = ", ".join(f"{k}={k}+?" for k in fields)
    params = list(fields.values()) + [user_id]
    with _transaction() as cur:
        cur.execute(f"UPDATE users SET {assigns} WHERE user_id=?", params)


def tip_coins(sender: int, recipient: int, amount: float, currency: str = "qc") -> bool:
    """Tip coins between users, supporting both QC and LC."""
    if amount <= 0 or sender == recipient:
        return False
    conn = get_conn()

    if currency == "lc":
        bal = conn.execute("SELECT lc_balance FROM users WHERE user_id=?",
                          (sender, )).fetchone().get("lc_balance", 0)
        if bal < amount:
            return False
        with _transaction() as cur:
            cur.execute("UPDATE users SET lc_balance=lc_balance-? WHERE user_id=?",
                       (amount, sender))
            cur.execute("UPDATE users SET lc_balance=lc_balance+? WHERE user_id=?",
                       (amount, recipient))
    else:  # QC
        bal = conn.execute("SELECT balance FROM users WHERE user_id=?",
                          (sender, )).fetchone()["balance"]
        if bal < amount:
            return False
        with _transaction() as cur:
            cur.execute("UPDATE users SET balance=balance-? WHERE user_id=?",
                       (amount, sender))
            cur.execute("UPDATE users SET balance=balance+? WHERE user_id=?",
                       (amount, recipient))
    return True


SUPPORTED_FIATS = [
    "usd",
    "eur",
    "gbp",
    "inr",
    "aud",
    "cad",
    "nzd",
    "sgd",
    "jpy",
    "krw",
    "chf",
    "hkd",
    "cny",
    "brl",
    "zar",
    "mxn",
    "try",
    "rub",
    "sek",
    "dkk",
]


async def fetch_sol_price(session, vs_currencies):
    # Alternate between CoinGecko and CoinMarketCap; fallback to the other on failure
    try:
        from price_providers import fetch_price_async as _fetch_price_async
    except Exception:
        _fetch_price_async = None

    out = {}
    if _fetch_price_async is None:
        return out
    for cur in vs_currencies:
        try:
            val = await _fetch_price_async("solana", cur, session=session)
            if val is not None:
                out[cur] = val
        except Exception:
            continue
    return out


def deposit(user_id: int, amount: float) -> bool:
    # Delegate to database module to ensure a single source of truth
    try:
        from database import deposit as _db_deposit
    except Exception:
        return False
    return _db_deposit(user_id, amount)


def withdraw(user_id: int, amount: float) -> bool:
    # FIXED: Use the safe database.py withdraw function to avoid crashes and inconsistencies
    try:
        from database import withdraw as _db_withdraw
        return _db_withdraw(user_id, amount)
    except Exception:
        return False


# ──────────────────────────────────────────────────────────────────────────────
# Solana helpers
# ──────────────────────────────────────────────────────────────────────────────
async def sweep_deposits():
    """Sweep all user deposit addresses into the house wallet safely (rent-aware)."""
    conn = get_conn()
    rows = conn.execute(
        "SELECT user_id, sol_address, sol_secret FROM users "
        "WHERE sol_address IS NOT NULL AND sol_secret IS NOT NULL").fetchall()

    for uid, addr, secret_b58 in rows:
        try:
            from_pub = Pubkey.from_string(addr)
        except Exception:
            continue
        try:
            lamports_val = await _safe_get_balance_for_addr(addr)
            lamports = int(lamports_val or 0)
            if lamports <= 0:
                continue

            # REMOVED: QC crediting logic moved to sigscan_deposits_loop for single source of truth
            # Only update SOL balance snapshot here to avoid duplicate crediting
            sol_now = lamports / 1_000_000_000
            try:
                with _transaction() as cur:
                        cur.execute(
                        "UPDATE users SET sol_balance=?, sol_lamports_snapshot=? WHERE user_id=?",
                        (sol_now, lamports, uid),
                    )
                log.debug(f"[sweep] Updated SOL snapshot for user {uid}: {sol_now:.6f} SOL")
            except Exception as e:
                log.error(f"[sweep] Failed to update SOL snapshot for user {uid}: {e}")

            # Use a primary endpoint for estimation and send; it can be the public RPC as fallback
            async with AsyncClient(RPC_ENDPOINTS[-1]) as client_send:
                # Rent-exempt minimum for system account
                rent_min_info = await client_send.get_minimum_balance_for_rent_exemption(
                    0)
                rent_min = int(rent_min_info.value or 0)

                provisional = max(lamports - (rent_min + 20_000), 0)
                if provisional == 0:
                    continue

                kp = Keypair.from_base58_string(secret_b58)
                ix_dummy = transfer(
                    TransferParams(from_pubkey=kp.pubkey(),
                                   to_pubkey=_house.pubkey(),
                                   lamports=provisional))
                latest = await client_send.get_latest_blockhash(
                    commitment=Commitment("finalized"))
                msg_dummy = MessageV0.try_compile(
                    payer=kp.pubkey(),
                    instructions=[ix_dummy],
                    address_lookup_table_accounts=[],
                    recent_blockhash=latest.value.blockhash)
                fee_info = await client_send.get_fee_for_message(msg_dummy)
                est_fee = int(fee_info.value or 5_000)

                safety = 20_000
                send_lamports = lamports - (rent_min + est_fee + safety)
                if send_lamports <= 0:
                    continue

                def _build_final_msg(amount: int):
                    ix = transfer(
                        TransferParams(from_pubkey=kp.pubkey(),
                                       to_pubkey=_house.pubkey(),
                                       lamports=amount))
                    return MessageV0.try_compile(
                        payer=kp.pubkey(),
                        instructions=[ix],
                        address_lookup_table_accounts=[],
                        recent_blockhash=latest.value.blockhash)

                try:
                    msg = _build_final_msg(send_lamports)
                    tx = VersionedTransaction(msg, [kp])
                    sig = (await
                           client_send.send_raw_transaction(bytes(tx))).value
                except Exception as e:
                    if "InsufficientFundsForRent" in str(
                            e) or "insufficient funds for rent" in str(e):
                        extra = 500_000
                        send2 = lamports - (rent_min + est_fee + safety +
                                            extra)
                        if send2 > 0:
                            try:
                                msg2 = _build_final_msg(send2)
                                tx2 = VersionedTransaction(msg2, [kp])
                                sig = (await client_send.send_raw_transaction(
                                    bytes(tx2))).value
                            except Exception as e2:
                                log.error("Sweep failed for %s (retry): %s",
                                          addr, e2)
                                continue
                        else:
                            continue
                    else:
                        # Try alternate endpoint once on RPC errors (e.g., 429)
                        try:
                            alt = RPC_ENDPOINTS[0]
                            async with AsyncClient(alt) as client_alt:
                                msg_alt = _build_final_msg(send_lamports)
                                tx_alt = VersionedTransaction(msg_alt, [kp])
                                sig = (await client_alt.send_raw_transaction(
                                    bytes(tx_alt))).value
                        except Exception as e3:
                            log.error("Sweep failed for %s: %s", addr, e3)
                            continue

                log.debug("Swept %.9f SOL from %s to house wallet (sig: %s)",
                         (send_lamports / 1_000_000_000), addr, sig)

            # Update sol_balance snapshot after sweep (only if not already updated during credit)
            try:
                post = await _safe_get_balance_for_addr(addr)
                remaining_lamports = int(post or 0)
                remaining_sol = float(remaining_lamports) / 1_000_000_000
            except Exception:
                # Fallback derive; snapshot lamports to max(derived,0)
                remaining_sol = (lamports - send_lamports) / 1_000_000_000
                remaining_lamports = max(lamports - send_lamports, 0)
                if remaining_sol < 0:
                    remaining_sol = 0.0

            # Only update snapshot if we didn't already credit (snapshot was already updated during credit)
            if not credited:
                with _transaction() as cur:
                    cur.execute(
                        "UPDATE users SET sol_balance=?, sol_lamports_snapshot=? WHERE user_id=?",
                        (remaining_sol, remaining_lamports, uid))
            else:
                # For credited deposits, just update the post-sweep balance (not snapshot)
                with _transaction() as cur:
                    cur.execute(
                        "UPDATE users SET sol_balance=? WHERE user_id=?",
                        (remaining_sol, uid))

        except Exception as e:
            log.error("Sweep failed for %s: %s", addr, e)


async def get_or_create_sol_account(user_id: int) -> str:
    u = fetch_user(user_id)
    if u.get("sol_address") and u.get("sol_secret"):
        return u["sol_address"]

    # Create new keypair
    acct = Keypair()
    addr = str(acct.pubkey())

    # Build 64-byte secret key: 32-byte secret seed + 32-byte public key
    sk_32 = acct.secret()  # bytes, 32
    pk_32 = bytes(acct.pubkey())  # bytes, 32
    kp_64 = sk_32 + pk_32  # bytes, 64

    # Base58-encode the 64-byte keypair (compatible with Solana CLI id.json format if decoded)
    secret_b58 = base58.b58encode(kp_64).decode("utf-8")

    with _transaction() as cur:
        cur.execute(
            "UPDATE users SET sol_address=?, sol_secret=?, sol_balance=0 WHERE user_id=?",
            (addr, secret_b58, user_id),
        )

    return addr


async def get_or_create_ltc_account(user_id: int) -> str:
    """Get or create a Litecoin deposit address for a user."""
    u = fetch_user(user_id)
    if u.get("ltc_address") and u.get("ltc_private_key"):
        return u["ltc_address"]

    # Create new Litecoin address
    address, wif = LitecoinWallet.generate_address()

    with _transaction() as cur:
        cur.execute(
            "UPDATE users SET ltc_address=?, ltc_private_key=?, ltc_balance=0 WHERE user_id=?",
            (address, wif, user_id),
        )
    return address


async def poll_deposits():
    """Poll Solana for new deposits and update snapshots (QC credit handled by sigscan_deposits_loop)."""
    tried_fix = False
    while True:
        conn = get_conn()

        try:
            rows = conn.execute(
                "SELECT user_id, sol_address, sol_balance "
                "FROM users WHERE sol_address IS NOT NULL").fetchall()
        except sqlite3.OperationalError as e:
            if "no such column: sol_address" in str(e):
                if not tried_fix:
                    log.warning(
                        "users table missing sol_address/sol_balance — attempting migration..."
                    )
                    ensure_users_columns_now()
                    tried_fix = True
                    await asyncio.sleep(2)
                    continue
                else:
                    log.error("Schema still missing after migration attempt.")
                    await asyncio.sleep(10)
                    continue
            else:
                raise

        if not rows:
            await asyncio.sleep(30)  # Longer wait if no users
            continue

        # Process users in very small batches with conservative delays
        batch_size = 2  # Very small batch size to avoid rate limits
        for i in range(0, len(rows), batch_size):
            batch = rows[i:i + batch_size]

            for uid, addr, old_balance in batch:
                try:
                    # Conservative delay between balance checks
                    await asyncio.sleep(8)

                    lamports = await _safe_get_balance_for_addr(addr)
                    if lamports is None:
                        log.debug("🚫 Could not fetch balance for %s (likely rate limited)", addr)
                        continue

                    # Use precise lamports snapshot to compute delta
                    sol = lamports / 1_000_000_000
                    row_snap = get_conn().execute(
                        "SELECT sol_lamports_snapshot FROM users WHERE user_id=?",
                        (uid, ),
                    ).fetchone()
                    old_lamports = int(
                        row_snap["sol_lamports_snapshot"]
                    ) if row_snap and row_snap[
                        "sol_lamports_snapshot"] is not None else int(
                            old_balance * 1_000_000_000)

                    # Only update snapshot if there's a significant change
                    if abs(lamports - old_lamports) >= 5000:
                        with _transaction() as cur:
                            cur.execute(
                                "UPDATE users SET sol_balance=?, sol_lamports_snapshot=? WHERE user_id=?",
                                (sol, lamports, uid),
                            )

                        if lamports > old_lamports:
                            delta_lamports = lamports - old_lamports
                            log.info(
                                "📈 Balance increase detected for user %s (Δ %.9f SOL); signature scanner will handle QC credit",
                                uid, delta_lamports / 1_000_000_000,
                            )
                        else:
                            log.debug(f"📉 Balance decrease for user {uid} (withdrawal or sweep)")

                except Exception as e:
                    log.debug("⚠️ Error polling %s: %s", addr, e)

            # Add delay between batches
        await asyncio.sleep(5)

        # Longer sleep between full cycles
        await asyncio.sleep(30)


# ──────────────────────────────────────────────────────────────────────────────
# Deposit helpers (verification + atomic crediting)
# ──────────────────────────────────────────────────────────────────────────────

def _ensure_processed_table() -> None:
    try:
        conn = get_conn()
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS processed_deposit_sigs (
                signature TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                amount_lamports INTEGER NOT NULL,
                processed_at INTEGER NOT NULL
            )
            """
        )
    except Exception:
        pass


def _qc_from_lamports(lamports: int) -> float:
    try:
        return (int(lamports) / LAMPORTS_PER_SOL) / 0.001
    except Exception:
        return 0.0


def _compute_credit_lamports_from_tx(tx_json: dict, dest_addr: str) -> int:
    """
    Given Solana getTransaction jsonParsed result and a destination address,
    compute the number of lamports that should be credited as a deposit.
    Logic:
    1) Prefer parsed SystemProgram transfer instructions to dest
    2) Fallback to pre/post balance delta for dest account
    Returns 0 if cannot determine a positive credit.
    """
    try:
        if not isinstance(tx_json, dict):
            return 0
        # Skip failed txs
        if tx_json.get("meta", {}).get("err"):
            return 0

        tx_obj = tx_json.get("transaction", {}) or {}
        msg = tx_obj.get("message", {}) or {}

        # 1) Parsed instructions path - Look for transfers INTO user's deposit address
        ix_list = (tx_obj.get("message", {}) or {}).get("instructions", [])
        credit_lamports = 0

        for ix in ix_list:
            try:
                program_id_str = ix.get("programId")
                program_str = ix.get("program")
                parsed = ix.get("parsed", {})
                is_system = (
                    program_id_str == "11111111111111111111111111111111"
                    or str(program_str).lower() == "system"
                )

                if is_system and parsed.get("type") == "transfer":
                    info = parsed.get("info", {})
                    source = info.get("source")
                    destination = info.get("destination")
                    lamports = int(info.get("lamports", 0))

                    # Credit inbound transfers to the user's deposit address
                    if destination == dest_addr and lamports > 0:
                        credit_lamports += lamports
            except Exception:
                continue

        # 2) Fallback to pre/post balances - look for user balance INCREASE
        if credit_lamports <= 0:
            try:
                keys_raw = msg.get("accountKeys", [])
                keys = [(k.get("pubkey") if isinstance(k, dict) else k)
                        for k in keys_raw]
                pre = tx_json.get("meta", {}).get("preBalances", [])
                post = tx_json.get("meta", {}).get("postBalances", [])

                user_idx = keys.index(dest_addr) if dest_addr in keys else -1
                if user_idx >= 0 and user_idx < len(pre):
                    user_delta = int(post[user_idx]) - int(pre[user_idx])
                    # Credit the increase in user's deposit address balance
                    if user_delta > 0:
                        credit_lamports = user_delta
            except Exception:
                pass

        return int(credit_lamports) if credit_lamports and credit_lamports > 0 else 0
    except Exception:
        return 0
async def _fetch_tx_json(signature: str, rpc_url: str, *, commitment: str = "finalized") -> dict | None:
    try:
        v = await _rpc_json(
            "getTransaction",
            [
                str(signature),
                {
                    "encoding": "jsonParsed",
                    "maxSupportedTransactionVersion": 0,
                    "commitment": str(commitment),
                },
            ],
            rpc_url,
        )
        return v if isinstance(v, dict) else None
    except Exception:
        return None


def _credit_deposit_atomic(user_id: int, signature: str, credit_lamports: int, *, ts_iso: str | None = None) -> tuple[bool, float]:
    """
    Atomically credit a deposit if the signature has not been processed yet.
    - Ensures user row exists
    - Updates balance and total_depo (QC)
    - Inserts processed signature row
    - Updates last_deposit_signature and last_deposit_at
    - Updates total_sol_deposited
    Returns (success, qc_amount)
    """
    if credit_lamports <= 0:
        return (False, 0.0)
    qc_amount = _qc_from_lamports(credit_lamports)
    if qc_amount <= 0:
        return (False, 0.0)
    try:
        with _transaction() as cur:
            # Idempotency inside the txn
            existing = cur.execute(
                "SELECT 1 FROM processed_deposit_sigs WHERE signature=?",
                (signature, ),
            ).fetchone()
            if existing:
                return (False, 0.0)

            # Ensure user row exists
            cur.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (int(user_id), ))

            # Credit QC
            cur.execute(
                "UPDATE users SET balance=balance+?, total_depo=total_depo+? WHERE user_id=?",
                (qc_amount, qc_amount, int(user_id)),
            )

            # Mark processed
            cur.execute(
                "INSERT INTO processed_deposit_sigs(signature, user_id, amount_lamports, processed_at) VALUES(?,?,?,strftime('%s','now'))",
                (str(signature), int(user_id), int(credit_lamports)),
            )

            # Update last deposit markers
            try:
                from datetime import datetime, timezone
                ts = ts_iso or datetime.now(timezone.utc).isoformat()
            except Exception:
                ts = None
            if ts:
                cur.execute(
                    "UPDATE users SET last_deposit_signature=?, last_deposit_at=? WHERE user_id=?",
                    (str(signature), ts, int(user_id)),
                )

        # Update total SOL deposited best-effort in a separate call (DB helper)
        try:
            from database import record_user_deposit
            record_user_deposit(int(user_id), int(credit_lamports), str(signature), ts or "")
        except Exception:
            pass

        return (True, qc_amount)
    except Exception as e:
        log.error("Atomic credit failed for %s (user %s): %s", signature[:16], user_id, e)
        return (False, 0.0)


# ──────────────────────────────────────────────────────────────────────────────
# Signature-based deposit scanner (bulletproof against sweep races)
# ──────────────────────────────────────────────────────────────────────────────


async def scan_ltc_deposits_loop():
    """Scan for Litecoin deposits and credit LC to users."""
    await bot.wait_until_ready()
    LOOP_NAME = "LTC Deposit Scanner"

    tatum_api_key = os.getenv("TATUM_API_KEY")
    rpc_url = os.getenv("LITECOIN_RPC_URL") # Required by LitecoinRPC
    if not tatum_api_key or not rpc_url:
        log.warning("TATUM_API_KEY or LITECOIN_RPC_URL not configured - LTC deposits disabled")
        return

    from decimal import Decimal

    # Use the correct LitecoinRPC class
    rpc = LitecoinRPC(api_key=tatum_api_key, rpc_url=rpc_url)
    scanner = LitecoinDepositScanner(rpc)

    log.info("Starting LTC deposit scanner...")

    while not bot.is_closed():
        monitor.loop_start(LOOP_NAME)
        try:
            conn = get_conn()
            users = conn.execute(
                "SELECT user_id, ltc_address, last_ltc_deposit_txid FROM users WHERE ltc_address IS NOT NULL"
            ).fetchall()

            if not users:
                await asyncio.sleep(30)
                continue

            ltc_price = await asyncio.to_thread(fetch_ltc_price)
            sol_price = None
            try:
                async with aiohttp.ClientSession() as session:
                    prices = await fetch_sol_price(session, ["usd"])
                    sol_price = Decimal(str(prices.get("usd", 0)))
            except Exception:
                sol_price = None

            if not ltc_price or not sol_price:
                log.warning(f"Price data unavailable - holding LTC deposit checks.")
                await asyncio.sleep(60)
                continue

            for user in users:
                user_id = user["user_id"]
                ltc_address = user["ltc_address"]
                # CORRECTED: Access sqlite3.Row using keys() check and bracket notation
                last_txid = user["last_ltc_deposit_txid"] if "last_ltc_deposit_txid" in user.keys() else None

                try:
                    new_deposits = await asyncio.to_thread(scanner.scan_address, ltc_address, last_txid)
                    if new_deposits:
                        for deposit in new_deposits:
                            ltc_amount = deposit["amount"]
                            txid = deposit["txid"]
                            lc_amount = calculate_lc_amount(ltc_amount, ltc_price, sol_price)

                            with _transaction() as cur:
                                cur.execute(
                                    """UPDATE users
                                    SET lc_balance = lc_balance + ?,
                                        total_ltc_deposited = total_ltc_deposited + ?,
                                        last_ltc_deposit_txid = ?,
                                        last_ltc_deposit_at = ?
                                    WHERE user_id = ?""",
                                    (float(lc_amount), float(ltc_amount), txid,
                                     int(time.time()), user_id)
                                )

                            log.info(f"💰 Credited {lc_amount:.3f} LC to user {user_id} for {ltc_amount:.6f} LTC deposit")

                            try:
                                user_obj = await bot.fetch_user(user_id)
                                if user_obj:
                                    embed = discord.Embed(title="✅ Litecoin Deposit Credited", description=(f"• Received: `{ltc_amount:.6f} LTC`\n• Credited: `{lc_amount:.3f} LC`"), color=discord.Color.green())
                                    embed.add_field(name="Transaction", value=f"`{txid[:16]}...`", inline=False)
                                    embed.set_footer(text="Funds are now available in your LC balance.")
                                    await user_obj.send(embed=embed)
                            except Exception as e:
                                log.warning(f"Failed to notify user {user_id} of LTC deposit: {e}")
                except Exception as e:
                    log.error(f"Error scanning LTC deposits for user {user_id}: {e}")
                await asyncio.sleep(1)
            await asyncio.sleep(45)
        except Exception as e:
            error_str = str(e).split('\n')[0][:100]
            monitor.loop_error(LOOP_NAME, error_str)
            log.error(f"Critical error in {LOOP_NAME}: {e}", exc_info=True)
            await asyncio.sleep(60)
        finally:
            monitor.loop_success(LOOP_NAME)
# main.py

# main.py

# ... (rest of your file is correct)

async def ltc_sweeper_loop():
    await bot.wait_until_ready()
    LOOP_NAME = "LTC Sweeper"
    log.info(f"{LOOP_NAME} is starting (Pure API Method)...")

    house_address = os.getenv("LTC_HOUSE_ADDRESS")
    tatum_api_key = os.getenv("TATUM_API_KEY")
    rpc_url = os.getenv("LITECOIN_RPC_URL")

    if not all([house_address, tatum_api_key, rpc_url]):
        log.error(f"{LOOP_NAME} disabled: Missing required LTC secrets.")
        monitor.loop_error(LOOP_NAME, "Configuration missing")
        return

    rpc = LitecoinRPC(api_key=tatum_api_key, rpc_url=rpc_url)

    while not bot.is_closed():
        monitor.loop_start(LOOP_NAME)
        try:
            conn = get_conn()
            users = conn.execute(
                "SELECT user_id, ltc_private_key FROM users WHERE ltc_address IS NOT NULL AND ltc_private_key IS NOT NULL"
            ).fetchall()

            for user in users:
                user_id = user["user_id"]
                user_wif = user["ltc_private_key"]

                try:
                    txid = await asyncio.to_thread(
                        LitecoinWallet.create_and_send_sweep,
                        rpc,
                        user_wif,
                        house_address
                    )

                    if txid:
                        log.info(f"✅ Successfully swept LTC from user {user_id}. TXID: {txid}")

                except Exception as e:
                    log.error(f"Critical error during LTC sweep for user {user_id}: {e}", exc_info=True)

                await asyncio.sleep(5)

            monitor.loop_success(LOOP_NAME)

        except Exception as e:
            error_str = str(e).split('\n')[0][:100]
            monitor.loop_error(LOOP_NAME, error_str)
            log.error(f"Critical error in {LOOP_NAME}: {e}", exc_info=True)

        await asyncio.sleep(180) 

async def sigscan_deposits_loop():
    await bot.wait_until_ready()
    LOOP_NAME = "SOL Deposit Scanner"
    ensure_users_columns_now()

    # Use fallback RPC to avoid rate limits
    RPC = "https://api.mainnet-beta.solana.com"
    _ensure_processed_table()

    while not bot.is_closed():
        monitor.loop_start(LOOP_NAME)
        try:
            conn = get_conn()
            # Ensure processed signatures table exists (idempotent)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS processed_deposit_sigs (
                    signature TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    amount_lamports INTEGER NOT NULL,
                    processed_at INTEGER NOT NULL
                )
                """)

            rows = conn.execute(
                "SELECT user_id, sol_address, last_deposit_signature FROM users WHERE sol_address IS NOT NULL"
            ).fetchall()
            if not rows:
                await asyncio.sleep(15)  # Longer wait if no users
                continue

            # Process users in much smaller batches with longer delays
            batch_size = 2  # Even smaller batches
            for i in range(0, len(rows), batch_size):
                batch = rows[i:i + batch_size]

                async with AsyncClient(RPC) as client:
                    for r in batch:
                        try:
                            uid = int(r["user_id"]) if hasattr(r, "keys") else int(r[0])
                            addr = str(r["sol_address"]) if hasattr(r, "keys") else str(r[1])
                            last_sig = (r["last_deposit_signature"] if hasattr(r, "keys") else r[2])

                            pub = Pubkey.from_string(addr)
                            cursor = None
                            newest_processed_sig = None
                            bootstrap = not bool(last_sig)
                            scanned = 0
                            MAX_SCAN = 25  # Further reduced to avoid rate limits

                            log.debug(f"🔍 Scanning signatures for user {uid} (address: {addr[:8]}...)")

                            while scanned < MAX_SCAN:
                                # Longer delay between RPC calls
                                await asyncio.sleep(4)

                                # Use raw RPC for signatures with commitment finalized and pagination
                                params = [str(pub), {"limit": 15, "commitment": "finalized"}]  # Further reduced limit
                                if cursor:
                                    params[1]["before"] = cursor

                                sigs_js = await _rpc_json("getSignaturesForAddress", params, RPC)
                                entries = list(sigs_js or [])
                                if not entries:
                                    break

                                # If bootstrapping (no last_sig yet), still attempt to credit inbound transfers
                                # processed_deposit_sigs ensures idempotency, so no double-credits

                                for e in entries:
                                    scanned += 1
                                    sig_str = None
                                    try:
                                        sig_str = str(e.get("signature")) if isinstance(e, dict) else None
                                    except Exception:
                                        sig_str = None
                                    if not sig_str:
                                        continue
                                    if last_sig and sig_str == last_sig:
                                        scanned = MAX_SCAN  # stop outer loop
                                        break
                                    # Skip if already processed
                                    rowx = conn.execute(
                                        "SELECT 1 FROM processed_deposit_sigs WHERE signature=?",
                                        (sig_str, ),
                                    ).fetchone()
                                    if rowx:
                                        continue

                                    # Even longer delay before transaction fetch
                                    await asyncio.sleep(3)

                                    # Fetch tx via helper (finalized)
                                    v = await _fetch_tx_json(sig_str, RPC, commitment="finalized")
                                    if not v:
                                        continue

                                    # Compute creditable lamports for this user's address
                                    credit_lamports = _compute_credit_lamports_from_tx(v, addr)
                                    if credit_lamports <= 0:
                                        continue

                                    # Credit atomically (idempotent)
                                    success, qc_amount = _credit_deposit_atomic(uid, sig_str, int(credit_lamports),
                                                                                ts_iso=(datetime.fromtimestamp(v.get("blockTime"), tz=timezone.utc).isoformat() if v.get("blockTime") else None))
                                    sol_amount = int(credit_lamports) / LAMPORTS_PER_SOL
                                    if not success:
                                        continue
                                    log.info(f"💰 Credited {qc_amount:.6f} QC to user {uid} for {sol_amount:.6f} SOL deposit (tx: {sig_str[:16]}...)")

                                    # Only proceed with logging and notification if crediting succeeded
                                    # Log transaction
                                    try:
                                        from database import log_transaction
                                        log_transaction(
                                            user_id=uid,
                                            transaction_type="deposit",
                                            amount_qc=qc_amount,
                                            amount_sol=sol_amount,
                                        )
                                    except Exception as e:
                                        log.warning(f"⚠️ Failed to log transaction for user {uid}: {e}")

                                    # Send deposit notification with enhanced logging
                                    try:
                                        notification_sent = await _notify_deposit(uid, sol_amount, qc_amount, sig_str)
                                        if notification_sent:
                                            log.info(f"📧 Deposit notification sent to user {uid}")
                                        else:
                                            log.warning(f"📧 Failed to send deposit notification to user {uid}")
                                    except Exception as e:
                                        log.error(f"💥 Error in notification system for user {uid}: {e}")

                                    # Update live snapshot best-effort
                                    try:
                                        live = await _safe_get_balance_for_addr(addr)
                                        if live is not None:
                                            with _transaction() as cur:
                                                cur.execute(
                                                    "UPDATE users SET sol_balance=?, sol_lamports_snapshot=? WHERE user_id=?",
                                                    (float(live) / LAMPORTS_PER_SOL, int(live), uid))
                                    except Exception:
                                        pass

                                    # Record signature/time
                                    # already updated within _credit_deposit_atomic

                                    newest_processed_sig = sig_str

                                # Prepare for next page
                                try:
                                    cursor = entries[-1].get("signature") if entries else None
                                except Exception:
                                    cursor = None
                                if not cursor:
                                    break

                            # Record newest processed signature if found during this cycle
                            if newest_processed_sig:
                                with _transaction() as cur:
                                    cur.execute(
                                        "UPDATE users SET last_deposit_signature=? WHERE user_id=?",
                                        (newest_processed_sig, uid))

                        except Exception as e:
                            log.debug("Sig-scan error for %s: %s", addr, e)

                            # Longer delay between users to avoid rate limits
                            await asyncio.sleep(8)

                # Much longer delay between batches
                await asyncio.sleep(15)

        except Exception as e:
            error_str = str(e).split('\n')[0][:100] # Get concise error message
            monitor.loop_error(LOOP_NAME, error_str)
            log.error(f"Critical error in {LOOP_NAME}: {e}", exc_info=True) # Log the full error once
        finally:
            monitor.loop_success(LOOP_NAME)
            await asyncio.sleep(20)  # Longer sleep between cycles


# ──────────────────────────────────────────────────────────────────────────────
# Discord bot setup (moved to top of file)
# ──────────────────────────────────────────────────────────────────────────────


@bot.event
async def on_ready():
    # Force DB init and migration before starting polling loop
    _ = get_conn()
    ensure_users_columns_now()
    _ensure_battle_schema() # From battle royale cog
    ensure_litecoin_columns_now()  
    _lottery_init_schema()  # From lottery cog

    log.info("Bot online as %s", bot.user)

    # --- Start all background tasks here ---
    bot.loop.create_task(poll_deposits())
    bot.loop.create_task(_lottery_settlement_loop())
    bot.loop.create_task(_loans_overdue_loop())
    bot.loop.create_task(aggressive_sweeper_loop())
    bot.loop.create_task(sigscan_deposits_loop())

    bot.loop.create_task(scan_ltc_deposits_loop())
    bot.loop.create_task(ltc_sweeper_loop())
    bot.loop.create_task(_reminders_dispatch_loop())
    bot.loop.create_task(_db_backup_loop())

    # Start the health dashboard
    bot.loop.create_task(console_health_monitor_loop())

    await bot.change_presence(activity=discord.Game("!help | Quanta Coin"))


# ──────────────────────────────────────────────────────────────────────────────
# DB BACKUP LOOP: send SQLite file to configured channel every 5 minutes
# ──────────────────────────────────────────────────────────────────────────────
async def _db_backup_loop():
    await bot.wait_until_ready()
    while not bot.is_closed():
        try:
            guild = bot.get_guild(BACKUP_GUILD_ID)
            channel = None
            # Prefer cached lookup; fallback to fetch if missing
            if guild:
                channel = guild.get_channel(BACKUP_CHANNEL_ID)
            if channel is None:
                try:
                    channel = await bot.fetch_channel(BACKUP_CHANNEL_ID)
                except Exception:
                    channel = None

            if channel is not None:
                # Create a safe backup copy first
                with tempfile.NamedTemporaryFile(prefix="quanta_backup_", suffix=".db", delete=False) as tmp:
                    tmp_path = tmp.name
                try:
                    create_safe_db_backup(tmp_path)
                    try:
                        await channel.send(
                            content=f"🗄️ DB backup {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}",
                            file=discord.File(tmp_path, filename="quanta.db.backup"),
                        )
                    finally:
                        try:
                            os.remove(tmp_path)
                        except Exception:
                            pass
                except Exception as e:
                    log.warning(f"DB backup failed: {e}")
            else:
                log.warning("Backup channel not found; skipping this cycle.")
        except Exception as e:
            log.exception(f"Backup loop error: {e}")
        # Sleep 5 minutes
        await asyncio.sleep(1000)


# -------- Manual deposit rescan & sweep --------
@bot.command(name="rescan_deposits",
             aliases=["rescan", "scan_deposits", "scan"])
async def rescan_deposits_cmd(ctx: commands.Context):
    """
    Force-check your SOL deposit address on-chain, credit any missing QC,
    and trigger an immediate sweep to the house wallet.
    """
    try:
        # Use the same signature-based idempotent logic as the background scanner
        u = fetch_user(ctx.author.id)
        addr = u.get("sol_address")
        if not addr:
            addr = await get_or_create_sol_account(ctx.author.id)

        RPC = os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
        _ensure_processed_table()
        row = get_conn().execute(
            "SELECT last_deposit_signature FROM users WHERE user_id=?",
            (ctx.author.id, ),
        ).fetchone()
        last_sig = row["last_deposit_signature"] if row and row["last_deposit_signature"] else None

        credited = 0.0
        newest_processed_sig = None

        async with AsyncClient(RPC) as client:
            pub = Pubkey.from_string(addr)
            cursor = None
            scanned = 0
            MAX_SCAN = 25
            while scanned < MAX_SCAN:
                params = [str(pub), {"limit": 15, "commitment": "finalized"}]
                if cursor:
                    params[1]["before"] = cursor
                sigs_js = await _rpc_json("getSignaturesForAddress", params, RPC)
                entries = list(sigs_js or [])
                if not entries:
                    break
                # If first-time (no last_sig), do not break; allow crediting inbound transfers
                # We'll set newest_processed_sig after processing
                for e in entries:
                    scanned += 1
                    sig_str = str(e.get("signature")) if isinstance(e, dict) else None
                    if not sig_str:
                        continue
                    if last_sig and sig_str == last_sig:
                        scanned = MAX_SCAN
                        break
                    rowp = get_conn().execute(
                        "SELECT 1 FROM processed_deposit_sigs WHERE signature=?",
                        (sig_str, ),
                    ).fetchone()
                    if rowp:
                        continue
                    v = await _fetch_tx_json(sig_str, RPC, commitment="finalized")
                    if not v:
                        continue
                    credit_lamports = _compute_credit_lamports_from_tx(v, addr)
                    if credit_lamports <= 0:
                        continue
                    success, qc_amount = _credit_deposit_atomic(ctx.author.id, sig_str, int(credit_lamports),
                                                                ts_iso=(datetime.fromtimestamp(v.get("blockTime"), tz=timezone.utc).isoformat() if v.get("blockTime") else None))
                    if not success:
                        continue
                    credited += qc_amount
                    try:
                        from database import log_transaction
                        log_transaction(
                            user_id=ctx.author.id,
                            transaction_type="deposit",
                            amount_qc=qc_amount,
                            amount_sol=(int(credit_lamports) / LAMPORTS_PER_SOL),
                        )
                    except Exception:
                        pass
                    newest_processed_sig = sig_str
                try:
                    cursor = entries[-1].get("signature") if entries else None
                except Exception:
                    cursor = None
                if not cursor:
                    break

        if not last_sig and newest_processed_sig:
            with _transaction() as cur:
                cur.execute(
                    "UPDATE users SET last_deposit_signature=? WHERE user_id=?",
                    (newest_processed_sig, ctx.author.id),
                )

        if credited > 0:
            await ctx.send(f"✅ Credited {credited:.6f} QC from unprocessed deposit(s).")
        else:
            await ctx.send("ℹ️ No new unprocessed deposit signatures found.")

        try:
            await sweep_deposits()
        except Exception:
            pass
    except Exception as e:
        await ctx.send(f"❌ Rescan failed: {e}")


@bot.command(name="test_notification")
async def test_notification_cmd(ctx: commands.Context, user_id: int):
    """Admin command to test the deposit notification system."""
    if ctx.author.id != ADMIN_USER_ID:
        return await ctx.send("❌ Admin only.")

    try:
        # Test notification with dummy data
        test_sol_amount = 0.001
        test_qc_amount = 1.0
        test_signature = "test_notification_" + str(int(time.time()))

        await ctx.send(f"🧪 Testing notification system for user {user_id}...")

        notification_sent = await _notify_deposit(user_id, test_sol_amount, test_qc_amount, test_signature)

        if notification_sent:
            await ctx.send(f"✅ Test notification sent successfully to user {user_id}")
        else:
            await ctx.send(f"❌ Test notification failed for user {user_id}")

    except Exception as e:
        await ctx.send(f"💥 Error testing notification: {e}")


@bot.command(name="database_rollback")
async def database_rollback_cmd(ctx: commands.Context):
    """Admin-only: restore the SQLite DB from quanta.db.backup (overwrites current DB)."""
    # Restrict to the specified user ID only
    if ctx.author.id != 806561257556541470:
        return await ctx.send("❌ Admin only.")

    try:
        import os, shutil, time

        # Resolve paths
        try:
            db_path = DB_PATH  # from this module
        except Exception:
            db_path = os.getenv("QUANTA_DB_PATH", "quanta.db")
        backup_path = "quanta.db.backup"

        # Verify backup exists
        if not os.path.exists(backup_path):
            return await ctx.send("❌ Backup file 'quanta.db.backup' not found in working directory.")

        # Close connections in this module
        try:
            global _conn
            if _conn is not None:
                try:
                    _conn.close()
                except Exception:
                    pass
                _conn = None
        except Exception:
            pass

        # Close connections in database module (if imported)
        try:
            import database as _dbmod
            try:
                dbc = _dbmod.get_conn()
                try:
                    dbc.close()
                except Exception:
                    pass
            except Exception:
                pass
            try:
                # Best effort reset of database module connection
                setattr(_dbmod, "_conn", None)
            except Exception:
                pass
        except Exception:
            pass

        # Optional: backup current DB before overwrite
        try:
            if os.path.exists(db_path):
                ts = int(time.time())
                shutil.copyfile(db_path, f"{db_path}.pre_rollback.{ts}")
        except Exception:
            pass

        # Overwrite DB from backup
        shutil.copyfile(backup_path, db_path)

        await ctx.send("✅ Database rollback complete. The bot will reopen the database on next access.")
    except Exception as e:
        await ctx.send(f"❌ Rollback failed: {e}")


@bot.command(name="debug_hilo")
async def debug_hilo_cmd(ctx: commands.Context):
    """Debug command to check hilo game state."""
    if ctx.author.id != ADMIN_USER_ID:
        return await ctx.send("❌ Admin only.")

    try:
        # Check if _hilo_pf_state exists
        state_info = f"_hilo_pf_state exists: {bool('_hilo_pf_state' in globals())}"
        if '_hilo_pf_state' in globals():
            state_info += f"\nState count: {len(_hilo_pf_state)}"

        # Check _pf_get_or_create function
        try:
            test_state = _pf_get_or_create(_hilo_pf_state, ctx.author.id)
            state_info += f"\nTest state created: {bool(test_state)}"
            state_info += f"\nState keys: {list(test_state.keys()) if test_state else 'None'}"
        except Exception as e:
            state_info += f"\nState creation error: {e}"

        await ctx.send(f"🐛 Hilo Debug Info:\n```{state_info}```")

    except Exception as e:
        await ctx.send(f"💥 Debug error: {e}")


@bot.command(name="debug_detective")
async def debug_detective_cmd(ctx: commands.Context):
    """Debug command to check detective items/stamina."""
    if ctx.author.id != ADMIN_USER_ID:
        return await ctx.send("❌ Admin only.")

    try:
        from database import detective_inventory_get, detective_character_get

        # Get user's detective inventory
        inv = detective_inventory_get(ctx.author.id)
        inv_info = f"Inventory: {inv}" if inv else "No inventory found"

        # Get character stats
        char = detective_character_get(ctx.author.id)
        char_info = ""
        if char:
            char_info = f"HP: {char.hp}/{char.hp_max}, Mana: {char.mana}/{char.mana_max}, Stamina: {char.stamina}/{char.stamina_max}"
        else:
            char_info = "No character found"

        # Check usable items
        usable_items = []
        if inv:
            try:
                from cogs.detective import ITEMS
                for item_key, count in inv.items():
                    if count > 0:
                        item = ITEMS.get(item_key, {})
                        if item.get("type") in ("consumable", "combat"):
                            usable_items.append(f"{item.get('name', item_key)} ({item.get('type', 'unknown')})")
            except Exception as e:
                usable_items = [f"Error loading ITEMS: {e}"]

        # Check if detective module is loaded
        detective_loaded = False
        try:
            detective_cog = ctx.bot.get_cog('Detective')
            detective_loaded = bool(detective_cog)
        except:
            pass

        debug_info = f"""Detective cog loaded: {detective_loaded}
Character: {char_info}
{inv_info}
Usable items: {usable_items if usable_items else 'None'}"""

        await ctx.send(f"🐛 Detective Debug Info:\n```{debug_info}```")

    except Exception as e:
        await ctx.send(f"💥 Debug error: {e}")
@bot.command(name="debug_give_items")
async def debug_give_items_cmd(ctx: commands.Context):
    """Give test items for debugging detective system."""
    if ctx.author.id != ADMIN_USER_ID:
        return await ctx.send("❌ Admin only.")

    try:
        from database import detective_inventory_add

        # Give some test items
        test_items = [
            ("health_potion", 3),  # Health potion
            ("jerky", 2),          # Stamina item
            ("mana_crystal", 2),   # Mana item
            ("fire_bomb", 1)       # Combat item
        ]

        for item_key, count in test_items:
            detective_inventory_add(ctx.author.id, item_key, count)

        await ctx.send("✅ Added test items to your detective inventory! Use `!debug_detective` to check them.")

    except Exception as e:
        await ctx.send(f"💥 Error giving items: {e}")


@bot.command(name="deposit_verify")
async def deposit_verify_cmd(ctx: commands.Context, user_id: int, signature: str):
    """
    Admin tool: force-verify and credit a specific deposit signature for a user.
    Usage: !deposit_verify <user_id> <signature>
    """
    if ctx.author.id != ADMIN_USER_ID:
        return await ctx.send("❌ Admin only.")
    try:
        RPC = os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
        _ensure_processed_table()
        # Pull the tx (finalized)
        v = await _fetch_tx_json(signature, RPC, commitment="finalized")
        if not v:
            return await ctx.send("❌ Transaction not found.")

        # Resolve user's address
        rowu = get_conn().execute("SELECT sol_address FROM users WHERE user_id=?",
                                  (int(user_id), )).fetchone()
        if not rowu or not rowu["sol_address"]:
            return await ctx.send("❌ User has no SOL address on file.")
        addr = str(rowu["sol_address"])

        # Compute credited lamports using shared helper
        credit_lamports = _compute_credit_lamports_from_tx(v, addr)
        if credit_lamports <= 0:
            return await ctx.send("❌ Could not determine deposit amount for that signature.")

        # Attempt atomic credit (idempotent)
        success, qc_amount = _credit_deposit_atomic(int(user_id), str(signature), int(credit_lamports))
        if not success:
            return await ctx.send("ℹ️ That signature was already processed or could not be credited.")

        # DM user best-effort
        try:
            rate = await _usd_per_sol()
            e = discord.Embed(
                title="💰 Deposit credited (manual)",
                description="An admin verified your deposit signature and credited your balance.",
                color=discord.Color.green(),
            )
            e.add_field(name="Amount",
                        value=f"💳 {credit_lamports/LAMPORTS_PER_SOL:.6f} SOL (≈ ${(credit_lamports/LAMPORTS_PER_SOL*rate) if rate else 0.0:,.2f})",
                        inline=True)
            e.add_field(name="QC Credited",
                        value=f"🪙 {qc_amount:.6f} QC",
                        inline=True)
            e.add_field(name="Transaction ID",
                        value=f"`{signature}`",
                        inline=False)
            await send_user_dm_by_id(bot, int(user_id), embed=e)
        except Exception:
            pass

        await ctx.send("✅ Deposit credited.")
    except Exception as e:
        await ctx.send(f"❌ {e}")


@bot.group(name="withdraw", invoke_without_command=True)
async def withdraw_group(ctx, amount: str = None, unit_or_dest: Optional[str] = None, maybe_nick_or_addr: Optional[str] = None):
    # If invoked without subcommand, run the main withdraw flow or show usage
    if amount is None:
        return await ctx.send(
            "Usage: !withdraw <amount> <lc/qc/sol/ltc> <address> | !withdraw pending | !withdraw verify <id>")
    await _withdraw_request(ctx, amount, unit_or_dest, maybe_nick_or_addr)


@withdraw_group.command(name="pending")
async def withdraw_pending(ctx):
    if ctx.author.id != ADMIN_USER_ID:
        return await ctx.send("❌ Admin only.")
    rows = wlog_list_by_status("pending", limit=50)
    if not rows:
        return await ctx.send("No pending withdrawals.")
    lines = [
        f"#{r['id']} • user {r['user_id']} • {r['amount_qc']:.3f} QC → {r['dest_address']}"
        for r in rows
    ]
    await ctx.send("Pending withdrawals:\n" + "\n".join(lines))
@withdraw_group.command(name="verify")
async def withdraw_verify(ctx, wid: int):
    if ctx.author.id != ADMIN_USER_ID:
        return await ctx.send("❌ Admin only.")
    # Mark confirmed (best-effort), then execute as admin
    try:
        w = wlog_get(int(wid))
        if not w or w.get("status") not in ("pending", "confirmed"):
            return await ctx.send("❌ Invalid or non-pending ID.")
        # Execute as admin (bypass manual lock restriction)
        ok = await _execute_withdraw(int(wid), int(w["user_id"]), ctx)
        if ok:
            await ctx.send(f"✅ Withdrawal #{wid} sent.")
            try:
                # Notify user
                user = await bot.fetch_user(int(w["user_id"]))
                await user.send(
                    f"✅ Your withdrawal #{wid} has been verified and sent.")
            except Exception:
                pass
        else:
            try:
                w = wlog_get(int(wid))
                reason = w.get("error") if isinstance(w, dict) else None
            except Exception:
                reason = None
            await ctx.send("❌ Execution failed." + (f" Reason: {reason}" if reason else ""))
    except Exception as e:
        await ctx.send(f"❌ {e}")


# ─────────── Admin: withdraw lock toggle and review tools ───────────
@bot.command(name="lock")
async def lock_cmd(ctx: commands.Context, what: str = None):
    if ctx.author.id != ADMIN_USER_ID:
        return await ctx.send("❌ Admin only.")
    if (what or "").lower() == "withdraw":
        # Toggle manual verification mode
        current = withdraw_manual_lock_get()
        new_state = not current
        withdraw_manual_lock_set(new_state)
        if new_state:
            return await ctx.send("🔒 Withdrawals now require manual verification.")
        else:
            return await ctx.send("🔓 Withdrawals are now automatic.")
    return await ctx.send("❌ Usage: !lock withdraw")


@bot.command(name="thanos")
async def thanos_cmd(ctx: commands.Context, target: discord.Member | None = None):
    """
    Admin-only. Without mention: wipe ALL user balances to 0 with 3-step confirmation.
    With mention: wipe that user's balance only, with 3-step confirmation.
    Usage:
      !thanos
      !thanos @user
    """
    if ctx.author.id != ADMIN_USER_ID:
        return await ctx.send("❌ Admin only.")

    key = _thanos_key(ctx.author.id)
    sess = _thanos_sessions.get(key)

    # Initialize new session
    if not sess or sess.get("expires_at", 0) < time.time():
        _thanos_sessions[key] = {
            "step": 0,
            "target_id": int(target.id) if target else None,
            "created_at": time.time(),
            "expires_at": time.time() + 120,  # 2 minutes to complete
        }
        who = f"ALL USERS" if target is None else f"{target} ({target.id})"
        return await ctx.send(
            f"⚠️ DANGER ZONE: This will WIPE balances for {who}.\n"
            f"Type `!thanos` again to confirm (1/3)."
        )

    # Existing session
    step = int(sess.get("step", 0))
    target_id = sess.get("target_id")
    if step == 0:
        sess["step"] = 1
        return await ctx.send("Are you ABSOLUTELY sure? Type `!thanos` again (2/3).")
    if step == 1:
        sess["step"] = 2
        return await ctx.send("Final confirmation. Type `!thanos` again (3/3).")
    if step >= 2:
        # Execute
        try:
            if target_id is None:
                n = wipe_all_balances()
                await ctx.send(f"💥 Thanos snapped. Wiped balances for {n} rows.")
            else:
                ok = wipe_user_balance(int(target_id))
                await ctx.send(
                    "💥 Thanos snapped. Wiped balance for the specified user." if ok else "No change (user not found)."
                )
        except Exception as e:
            await ctx.send(f"❌ Failed: {e}")
        finally:
            _thanos_sessions.pop(key, None)


def safe_send(ctx, msg):
    return ctx.send(msg, delete_after=30)


# ──────────────────────────────────────────────────────────────────────────────
# Reminders: time parsing, scheduler, and commands
# ──────────────────────────────────────────────────────────────────────────────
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
    "hour": 3600,
    "hours": 3600,
    "d": 86400,
    "day": 86400,
    "days": 86400,
    "w": 604800,
    "wk": 604800,
    "week": 604800,
    "weeks": 604800,
    "mo": 2592000,  # approx 30d
    "mon": 2592000,
    "month": 2592000,
    "months": 2592000,
}


def _parse_duration_to_seconds(token: str) -> int:
    tok = token.strip().lower().replace(" ", "")
    # allow formats like 10s, 5d, 3weeks, 2 months
    # first try simple number+unit
    num = ""
    unit = ""
    for ch in tok:
        if ch.isdigit():
            num += ch
        else:
            unit += ch
    if num and unit in _TIME_UNITS:
        return int(num) * _TIME_UNITS[unit]
    # try spaced form like "5 weeks" (handled by caller prior to join)
    raise ValueError("Invalid time format. Examples: 10s, 5d, 2w, 3 months")


async def _reminders_dispatch_loop():
    await bot.wait_until_ready()
    while not bot.is_closed():
        try:
            now = int(time.time())
            due = reminders_due(now)
            for r in due:
                user = bot.get_user(int(r["user_id"]))
                if user is None:
                    try:
                        user = await bot.fetch_user(int(r["user_id"]))
                    except Exception:
                        user = None
                if user is not None:
                    try:
                        await user.send(f"⏰ Reminder: {r['text']}")
                    except Exception:
                        pass
                reminders_mark_sent(int(r["id"]))
        except Exception:
            pass
        await asyncio.sleep(10)


@bot.command(name="remind")
async def remind_cmd(ctx: commands.Context, time_spec: str, *, text: str):
    try:
        seconds = _parse_duration_to_seconds(time_spec)
    except Exception:
        return await ctx.send("❌ Invalid time. Examples: 10s, 5d, 2w, 3 months"
                              )
    remind_at = int(time.time()) + int(seconds)
    reminders_add(ctx.author.id, remind_at, text)
    try:
        await ctx.author.send(
            f"✅ Reminder set for {time_spec} from now: {text}")
    except Exception:
        pass
    await ctx.reply("✅ Reminder saved. I'll DM you at the specified time.")


# ──────────────────────────────────────────────────────────────────────────────
# Commands – Economy
# ──────────────────────────────────────────────────────────────────────────────


@bot.command(name="debit",
             aliases=[
                 "debits", "Debit", "DEBIT", "Debits", "DEBITS", "out", "Out",
                 "OUT"
             ])
async def debit_cmd(ctx):
    """
    Show all outgoing transactions (debits) for the user.
    Displays QC, USD, description, and date for each transaction.
    """
    try:
        from database import get_user_transactions, get_transaction_summary

        # Get all debit transactions (negative amounts)
        transactions = get_user_transactions(ctx.author.id, limit=100)
        debit_transactions = [
            t for t in transactions if t.get('amount_qc', 0) < 0
        ]

        if not debit_transactions:
            await ctx.send(
                "📊 **No debit transactions found.**\nYou haven't spent any QC yet."
            )
            return

        # Get summary for net debit
        summary = get_transaction_summary(ctx.author.id)
        net_debit = 0.0
        for t_type, data in summary.items():
            if data.get('total_qc', 0) < 0:
                net_debit += abs(data.get('total_qc', 0))

        # Build the display
        lines = ["**QC** | **USD** | **DESCRIPTION** | **DATE**"]
        lines.append("─" * 60)

        for tx in debit_transactions[:20]:  # Limit to 20 most recent
            amount_qc = abs(tx.get('amount_qc', 0))
            amount_usd = tx.get('amount_usd', 0)
            tx_type = tx.get('transaction_type', 'unknown')

            # Format description based on transaction type
            if tx_type == 'tip_sent':
                desc = f"TIP to <@{tx.get('recipient_id', 'unknown')}>"
            elif tx_type == 'tip_received':
                desc = f"TIP from <@{tx.get('sender_id', 'unknown')}>"
            elif tx_type == 'withdraw':
                desc = "WITHDRAWAL"
            elif tx_type == 'deposit':
                desc = "DEPOSIT"
            elif tx_type == 'game_wager':
                game_name = tx.get('game_name', 'GAME')
                desc = f"{game_name.upper()} WAGER"
            elif tx_type == 'game_win':
                game_name = tx.get('game_name', 'GAME')
                desc = f"{game_name.upper()} WIN"
            elif tx_type == 'game_loss':
                game_name = tx.get('game_name', 'GAME')
                desc = f"{game_name.upper()} LOSS"
            elif tx_type == 'faucet':
                desc = "FAUCET REWARD"
            elif tx_type == 'airdrop':
                desc = "AIRDROP CREATION"
            elif tx_type == 'lottery':
                desc = "LOTTERY ENTRY"
            elif tx_type == 'battle_escrow':
                desc = "BATTLE ESCROW"
            elif tx_type == 'battle_prize':
                desc = "BATTLE PRIZE"
            elif tx_type == 'battle_refund':
                desc = "BATTLE REFUND"
            else:
                # Convert transaction type to readable format
                desc = tx_type.replace('_', ' ').title()

            # Format date
            created_at = tx.get('created_at', 0)
            if created_at:
                from datetime import datetime
                dt = datetime.fromtimestamp(created_at)
                date_str = dt.strftime("%Y-%m-%d")
            else:
                date_str = "Unknown"

            # Format USD
            usd_str = f"${amount_usd:.2f}" if amount_usd else "N/A"

            lines.append(
                f"**{amount_qc:.3f}** | {usd_str} | {desc} | {date_str}")

        if len(debit_transactions) > 20:
            lines.append(
                f"... and {len(debit_transactions) - 20} more transactions")

        lines.append("─" * 60)
        lines.append(f"**Net Debit: -{net_debit:.3f} QC**")

        embed = discord.Embed(
            title=f"💸 {ctx.author.display_name}'s Debit Transactions",
            description="\n".join(lines),
            color=discord.Color.red(),
            timestamp=datetime.now(timezone.utc))
        embed.set_footer(text="Showing most recent transactions")

        await ctx.send(embed=embed)

    except Exception as e:
        await ctx.send(f"❌ Error fetching debit transactions: {e}")


@bot.command(name="credit",
             aliases=[
                 "credits", "Credit", "CREDIT", "Credits", "CREDITS", "in",
                 "In", "IN"
             ])
async def credit_cmd(ctx):
    """
    Show all incoming transactions (credits) for the user.
    Displays QC, USD, description, and date for each transaction.
    """
    try:
        from database import get_user_transactions, get_transaction_summary

        # Get all credit transactions (positive amounts)
        transactions = get_user_transactions(ctx.author.id, limit=100)
        credit_transactions = [
            t for t in transactions if t.get('amount_qc', 0) > 0
        ]

        if not credit_transactions:
            await ctx.send(
                "📊 **No credit transactions found.**\nYou haven't received any QC yet."
            )
            return

        # Get summary for net credit
        summary = get_transaction_summary(ctx.author.id)
        net_credit = 0.0
        for t_type, data in summary.items():
            if data.get('total_qc', 0) > 0:
                net_credit += data.get('total_qc', 0)

        # Build the display
        lines = ["**QC** | **USD** | **DESCRIPTION** | **DATE**"]
        lines.append("─" * 60)

        for tx in credit_transactions[:20]:  # Limit to 20 most recent
            amount_qc = tx.get('amount_qc', 0)
            amount_usd = tx.get('amount_usd', 0)
            tx_type = tx.get('transaction_type', 'unknown')

            # Format description based on transaction type
            if tx_type == 'tip_received':
                desc = f"TIP from <@{tx.get('sender_id', 'unknown')}>"
            elif tx_type == 'deposit':
                desc = "DEPOSIT"
            elif tx_type == 'game_win':
                game_name = tx.get('game_name', 'GAME')
                desc = f"{game_name.upper()} WIN"
            elif tx_type == 'faucet':
                desc = "FAUCET REWARD"
            elif tx_type == 'airdrop':
                desc = "AIRDROP CLAIM"
            elif tx_type == 'lottery':
                desc = "LOTTERY WIN"
            elif tx_type == 'battle_prize':
                desc = "BATTLE PRIZE"
            else:
                # Convert transaction type to readable format
                desc = tx_type.replace('_', ' ').title()

            # Format date
            created_at = tx.get('created_at', 0)
            if created_at:
                from datetime import datetime
                dt = datetime.fromtimestamp(created_at)
                date_str = dt.strftime("%Y-%m-%d")
            else:
                date_str = "Unknown"

            # Format USD
            usd_str = f"${amount_usd:.2f}" if amount_usd else "N/A"

            lines.append(
                f"**{amount_qc:.3f}** | {usd_str} | {desc} | {date_str}")

        if len(credit_transactions) > 20:
            lines.append(
                f"... and {len(credit_transactions) - 20} more transactions")

        lines.append("─" * 60)
        lines.append(f"**Net Credit: +{net_credit:.3f} QC**")

        embed = discord.Embed(
            title=f"💰 {ctx.author.display_name}'s Credit Transactions",
            description="\n".join(lines),
            color=discord.Color.green(),
            timestamp=datetime.now(timezone.utc))
        embed.set_footer(text="Showing most recent transactions")

        await ctx.send(embed=embed)

    except Exception as e:
        await ctx.send(f"❌ Error fetching credit transactions: {e}")


@bot.command(name="transaction",
             aliases=[
                 "transactions", "tx", "txs", "Transaction", "TRANSACTION",
                 "Transactions", "TRANSACTIONS", "TX", "TXS", "history",
                 "History", "HISTORY"
             ])
async def transaction_cmd(ctx, limit: int = 20):
    """
    Show all transactions (both credits and debits) for the user.
    Usage: !transaction [limit]
    """
    try:
        from database import get_user_transactions, get_transaction_summary

        # Limit the number of transactions to display
        if limit > 50:
            limit = 50
        elif limit < 1:
            limit = 20

        # Get all transactions
        transactions = get_user_transactions(ctx.author.id, limit=limit)

        if not transactions:
            await ctx.send(
                "📊 **No transactions found.**\nYou haven't made any transactions yet."
            )
            return

        # Get summary for totals
        summary = get_transaction_summary(ctx.author.id)
        net_credit = 0.0
        net_debit = 0.0
        total_transactions = 0

        for t_type, data in summary.items():
            total_qc = data.get('total_qc', 0)
            if total_qc > 0:
                net_credit += total_qc
            else:
                net_debit += abs(total_qc)
            total_transactions += data.get('count', 0)

        # Build the display
        lines = ["**QC** | **USD** | **DESCRIPTION** | **DATE**"]
        lines.append("─" * 60)

        for tx in transactions:
            amount_qc = tx.get('amount_qc', 0)
            amount_usd = tx.get('amount_usd', 0)
            tx_type = tx.get('transaction_type', 'unknown')

            # Format description based on transaction type
            if tx_type == 'tip_sent':
                desc = f"TIP to <@{tx.get('recipient_id', 'unknown')}>"
            elif tx_type == 'tip_received':
                desc = f"TIP from <@{tx.get('sender_id', 'unknown')}>"
            elif tx_type == 'withdraw':
                desc = "WITHDRAWAL"
            elif tx_type == 'deposit':
                desc = "DEPOSIT"
            elif tx_type == 'game_wager':
                game_name = tx.get('game_name', 'GAME')
                desc = f"{game_name.upper()} WAGER"
            elif tx_type == 'game_win':
                game_name = tx.get('game_name', 'GAME')
                desc = f"{game_name.upper()} WIN"
            elif tx_type == 'game_loss':
                game_name = tx.get('game_name', 'GAME')
                desc = f"{game_name.upper()} LOSS"
            elif tx_type == 'faucet':
                desc = "FAUCET REWARD"
            elif tx_type == 'airdrop':
                desc = "AIRDROP"
            elif tx_type == 'lottery':
                desc = "LOTTERY"
            elif tx_type == 'battle_escrow':
                desc = "BATTLE ESCROW"
            elif tx_type == 'battle_prize':
                desc = "BATTLE PRIZE"
            elif tx_type == 'battle_refund':
                desc = "BATTLE REFUND"
            else:
                # Convert transaction type to readable format
                desc = tx_type.replace('_', ' ').title()

            # Format date
            created_at = tx.get('created_at', 0)
            if created_at:
                from datetime import datetime
                dt = datetime.fromtimestamp(created_at)
                date_str = dt.strftime("%Y-%m-%d")
            else:
                date_str = "Unknown"

            # Format USD
            usd_str = f"${amount_usd:.2f}" if amount_usd else "N/A"

            # Add + or - prefix for clarity
            qc_prefix = "+" if amount_qc > 0 else ""
            lines.append(
                f"**{qc_prefix}{amount_qc:.3f}** | {usd_str} | {desc} | {date_str}"
            )

        lines.append("─" * 60)
        lines.append(f"**Net Credit: +{net_credit:.3f} QC**")
        lines.append(f"**Net Debit: -{net_debit:.3f} QC**")
        lines.append(f"**Total: {net_credit - net_debit:.3f} QC**")
        lines.append(f"**Total Transactions: {total_transactions}**")

        embed = discord.Embed(
            title=f"📊 {ctx.author.display_name}'s Transaction History",
            description="\n".join(lines),
            color=discord.Color.blue(),
            timestamp=datetime.now(timezone.utc))
        embed.set_footer(text=f"Showing last {len(transactions)} transactions")

        await ctx.send(embed=embed)

    except Exception as e:
        await ctx.send(f"❌ Error fetching transactions: {e}")


class BalancePrivateView(discord.ui.View):

    def __init__(self, author_id: int, embed: discord.Embed):
        super().__init__(timeout=60)
        self.author_id = author_id
        self.embed = embed

    @discord.ui.button(label="View privately",
                       style=discord.ButtonStyle.primary,
                       emoji="🔒")
    async def view_priv(self, interaction: discord.Interaction,
                        button: discord.ui.Button):
        if interaction.user.id != self.author_id:
            return await interaction.response.send_message(
                "❌ Only the requester can view this.", ephemeral=True)
        try:
            if not interaction.response.is_done():
                await interaction.response.send_message(embed=self.embed,
                                                        ephemeral=True)
            else:
                await interaction.followup.send(embed=self.embed,
                                                ephemeral=True)
        except Exception:
            pass
        # Remove the public prompt after delivering the private view
        try:
            await interaction.message.delete()
        except Exception:
            pass


@bot.command(name="fund")
async def fund_cmd(ctx, amount: str, currency: str = "qc"):
    """
    Transfer funds from your balance to the bot's treasury.
    Usage: !fund <amount> <qc|lc>  (e.g., !fund 10 lc, !fund all qc)
    """
    user_id = ctx.author.id
    user = fetch_user(user_id)
    currency = (currency or "qc").lower()
    # Parse amount with unit using wager parser for consistency
    try:
        amt_val, currency = _parse_amount_and_currency(f"{amount} {currency}", user_id)
    except ValueError as e:
        return await ctx.send(f"❌ {e}")
    if amt_val <= 0:
        return await ctx.send("❌ Amount must be greater than 0.")

    from database import get_user_balance_by_currency, update_balance_by_currency
    user_balance = float(get_user_balance_by_currency(user_id, currency))
    if amt_val > user_balance:
        return await ctx.send(
            f"❌ Insufficient {currency.upper()}. You have {user_balance:.3f} {currency.upper()}.")

    # Transfer funds: deduct from user, add to bot in chosen currency
    update_balance_by_currency(user_id, currency, -amt_val)
    update_balance_by_currency(bot.user.id, currency, amt_val)

    # Log transaction
    try:
        from database import log_transaction
        # Log with dynamic currency key
        if currency == "qc":
            log_transaction(user_id=user_id,
                            transaction_type="fund_bot",
                            amount_qc=-amt_val,
                            game_name="fund",
                            game_details={"amount_funded": amt_val,
                                          "currency": currency})
        elif currency == "lc":
            log_transaction(user_id=user_id,
                            transaction_type="fund_bot",
                            amount_lc=-amt_val,
                            game_name="fund",
                            game_details={"amount_funded": amt_val,
                                          "currency": currency})
    except Exception:
        pass  # Continue even if logging fails

    # Confirmation message
    new_balance = user_balance - amt_val
    if currency == "qc":
        bot_balance = get_bot_qc_balance()
    else:
        try:
            bot_row = fetch_user(bot.user.id)
            bot_balance = float(bot_row.get("lc_balance", 0.0))
        except Exception:
            bot_balance = 0.0

    embed = discord.Embed(
        title="💰 Funds Transferred",
        description=f"Successfully transferred {amt_val:.3f} {currency.upper()} to bot treasury!",
        color=discord.Color.green()
    )
    embed.add_field(name="Your New Balance", value=f"{new_balance:.3f} {currency.upper()}", inline=True)
    embed.add_field(name="Bot Treasury", value=f"{bot_balance:.3f} {currency.upper()}", inline=True)
    embed.set_footer(text="Thank you for supporting the bot!")

    await ctx.send(embed=embed)


@bot.command(name="balance",
             aliases=[
                 "bal", "bals", "wallet", "qc", "Bal", "BAL", "Balance",
                 "BALANCE"
             ])
async def balance_cmd(ctx):
    """
    Show the user's QC and LC balances with SOL, LTC and USD equivalents.
    """
    u = fetch_user(ctx.author.id)
    qc_balance = float(u.get("balance", 0.0))
    lc_balance = float(u.get("lc_balance", 0.0))
    sol_equiv = qc_balance * 0.001  # 1 QC = 0.001 SOL

    # Fetch USD prices
    qc_usd_value = None
    lc_usd_value = None
    ltc_equiv = None

    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            # Get SOL price for QC conversion
            sol_prices = await fetch_sol_price(session, ["usd"])
            usd_per_sol = float(sol_prices.get("usd") or 0.0)

            if usd_per_sol > 0:
                qc_usd_value = sol_equiv * usd_per_sol

                # Get LTC price for LC conversion
                ltc_price = fetch_ltc_price()
                if ltc_price:
                    # LC has same USD value as QC
                    lc_usd_value = lc_balance * (qc_usd_value / qc_balance if qc_balance > 0 else 0.001 * usd_per_sol)
                    ltc_equiv = lc_usd_value / float(ltc_price) if ltc_price > 0 else 0
    except Exception:
        pass

    # Build a polished embed
    embed = discord.Embed(
        title=f"💎 {ctx.author.display_name}'s Wallet",
        description="Your cryptocurrency balances",
        color=discord.Color.gold())

    # QC Balance section
    qc_text = f"**{qc_balance:,.3f} QC**\n"
    qc_text += f"≈ `{sol_equiv:.6f} SOL`"
    if qc_usd_value is not None:
        qc_text += f" ≈ `${qc_usd_value:,.2f}`"
    embed.add_field(name="🟣 Quanta Coin (QC)", value=qc_text, inline=False)

    # LC Balance section
    lc_text = f"**{lc_balance:,.3f} LC**"
    if ltc_equiv is not None:
        lc_text += f"\n≈ `{ltc_equiv:.6f} LTC`"
    if lc_usd_value is not None:
        lc_text += f" ≈ `${lc_usd_value:,.2f}`"
    embed.add_field(name="🟠 Litecoin Credits (LC)", value=lc_text, inline=False)

    # Total USD value
    if qc_usd_value is not None and lc_usd_value is not None:
        total_usd = qc_usd_value + lc_usd_value
        embed.add_field(name="💵 Total USD Value", 
                       value=f"**≈ ${total_usd:,.2f}**", 
                       inline=False)

    embed.set_footer(
        text="1 QC = 0.001 SOL • 1 LC = USD value of 1 QC • !bal_setting emp for privacy")

    # Check user's preference for ephemeral balance responses
    try:
        row = get_conn().execute(
            "SELECT balance_ephemeral FROM users WHERE user_id=?",
            (ctx.author.id, ),
        ).fetchone()
        wants_ephemeral = bool(
            int(row["balance_ephemeral"]
                ) if row and row["balance_ephemeral"] is not None else 0)
    except Exception:
        wants_ephemeral = False

    # If invoked via slash (interaction present), honor ephemeral preference
    inter = getattr(ctx, "interaction", None)
    if inter and wants_ephemeral:
        try:
            if not inter.response.is_done():
                return await inter.response.send_message(embed=embed,
                                                         ephemeral=True)
            return await inter.followup.send(embed=embed, ephemeral=True)
        except Exception:
            pass

    # For prefix commands with privacy ON, show a button to reveal privately
    if wants_ephemeral and ctx.guild is not None:
        view = BalancePrivateView(ctx.author.id, embed)
        return await ctx.send(
            "🔒 Privacy: Click 'View privately' to see your balance.",
            view=view)

    # Otherwise, send normal message in place
    return await ctx.send(embed=embed)


# -------- Balance settings (ephemeral toggle) --------
@bot.command(name="bal_setting", aliases=["balance_setting", "balsettings"])
async def bal_setting_cmd(ctx: commands.Context,
                          key: str = None,
                          value: str = None):
    """
    Toggle balance visibility preferences.
    Usage:
      !bal_setting emp            → turn ON ephemeral balance for slash
      !bal_setting emp on|off     → explicit on/off
    """
    if not key:
        return await ctx.send("Usage: `!bal_setting emp [on|off]`")

    k = key.strip().lower()
    if k not in ("emp", "ephemeral", "privacy"):
        return await ctx.send("Unknown setting. Try: `!bal_setting emp`.")

    # Ensure user row exists
    try:
        create_user(ctx.author.id)
    except Exception:
        pass

    # Load current preference
    try:
        row = get_conn().execute(
            "SELECT balance_ephemeral FROM users WHERE user_id=?",
            (ctx.author.id, ),
        ).fetchone()
        current = bool(
            int(row["balance_ephemeral"]
                ) if row and row["balance_ephemeral"] is not None else 0)
    except Exception:
        current = False

    # Determine new flag
    if value is None:
        # Toggle behavior when no explicit value is provided
        flag = 0 if current else 1
    else:
        v = value.strip().lower()
        flag = 0 if v in ("off", "0", "false", "no") else 1

    with _transaction() as cur:
        cur.execute(
            "UPDATE users SET balance_ephemeral=? WHERE user_id=?",
            (flag, ctx.author.id),
        )

    if flag:
        await ctx.send(
            "✅ Balance will be shown ephemerally (Only you can see this) when using slash commands in channels."
        )
    else:
        await ctx.send("✅ Balance display reset to normal (public) replies.")


# ===== Pretty Tip Command (no message field, big $ emphasis) =====
import random

TIP_FOOTERS = [
    "Tip: Try !airdrop 1 qc 10s to share some QC!",
    "Tip: Save withdraw nicknames with !withdraw_book add tip.cc <address>.",
    "Tip: Convert values live with !convert 10 QC.",
    "Tip: Start a lottery with !lottery 1 5m and invite friends with !join.",
    "Tip: View your profile and SOL equivalents with !profile.",
]
def _fmt_usd_simple(v) -> str:
    try:
        return f"${float(v):,.2f}"
    except Exception:
        return "$0.00"


async def _usd_per_sol() -> float:
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(
                total=15)) as session:
            prices = await fetch_sol_price(session, ["usd"])
        return float(prices.get("usd") or 0.0)
    except Exception:
        return 0.0


async def _qc_from_any_amount(author_id: int, amount_token: str) -> float:
    """
    Resolve user-entered amount into QC.
    Supports: 'all', plain number (QC), '<n>qc', '<n>sol', '$<n>' or '<n>$'
    """
    tok = (amount_token or "").strip().lower()
    if tok == "all":
        u = fetch_user(author_id)
        return max(0.0, float(u.get("balance", 0.0)))

    if tok.startswith("$") or tok.endswith("$"):
        try:
            usd = float(tok.replace("$", "").strip())
        except Exception:
            raise ValueError("Invalid $ amount.")
        rate = await _usd_per_sol()
        if rate <= 0:
            raise RuntimeError("Live SOL price unavailable.")
        sol = usd / rate
        return sol / 0.001  # 1 QC = 0.001 SOL

    if tok.endswith("qc"):
        return float(tok[:-2].strip())
    if tok.endswith("sol"):
        sol = float(tok[:-3].strip())
        return sol / 0.001

    return float(tok)


from typing import Tuple as _TupleAlias


def _normalize_tip_args(args: List[str]) -> _TupleAlias[str, Optional[str]]:
    if not args:
        raise ValueError(
            "Missing amount. Examples: 2$ sol | 1$ | all | 10 qc | 0.05 sol")
    amount_token = args[0]
    unit_hint = None
    if len(args) >= 2:
        u = (args[1] or "").strip().lower()
        if u in {"qc", "sol"}:
            unit_hint = u
    return amount_token, unit_hint


async def _usd_estimate_from_qc(qc_amount: float) -> Optional[float]:
    try:
        rate = await _usd_per_sol()
        if rate <= 0:
            return None
        return (qc_amount * 0.001) * rate
    except Exception:
        return None


from typing import Union as _UnionAlias


def _build_tip_embed(sender: _UnionAlias[discord.Member, discord.User],
                     recipient: _UnionAlias[discord.Member,
                                            discord.User], qc_amount: float,
                     usd_est: Optional[float]) -> discord.Embed:
    sol_amount = qc_amount * 0.001
    # Big, bold $ amount on its own title line
    if usd_est is not None:
        title = f"🎁 {_fmt_usd_simple(usd_est)}"
        desc = f"{sol_amount:.6f} SOL • {qc_amount:.3f} QC"
    else:
        title = "🎁 Tip Sent"
        desc = f"{sol_amount:.6f} SOL • {qc_amount:.3f} QC"

    e = discord.Embed(title=title,
                      description=desc,
                      color=discord.Color.gold())
    e.add_field(name="From", value=sender.mention, inline=True)
    e.add_field(name="To", value=recipient.mention, inline=True)
    e.set_thumbnail(url="https://cryptologos.cc/logos/solana-sol-logo.png")
    e.set_footer(text=random.choice(TIP_FOOTERS))
    return e


@bot.command(
    name="tip",
    aliases=["Tip", "TIP", "send", "Send", "SEND", "give", "Give", "GIVE"])
async def tip_cmd(ctx: commands.Context, *tokens):
    """
    Versatile tipping with support for:
      - Single/multiple mentions: !tip @A @B 0.1 qc each
      - Active users:            !tip active 0.1 lc each
      - Random user:             !tip random 0.1 qc
      - Everyone in server:      !tip everyone 10 lc  (divided among all)
      - Amount formats:          10 | 10 qc | 10 lc | 0.01 sol | $5 | all
    """
    try:
        author_id = ctx.author.id

        # Collect recipients -------------------------------------------------
        raw_tokens = list(tokens)
        recipients: list[int] = []
        token_strs: list[str] = []
        for t in raw_tokens:
            # Support slash passing actual Member objects
            if isinstance(t, (discord.Member, discord.User)):
                if int(t.id) != author_id and not getattr(t, "bot", False):
                    recipients.append(int(t.id))
            else:
                token_strs.append(str(t))

        # Also parse mentions from message content (prefix command)
        try:
            if getattr(ctx, "message", None) and ctx.message.mentions:
                for m in ctx.message.mentions:
                    if int(m.id) != author_id and not m.bot:
                        if int(m.id) not in recipients:
                            recipients.append(int(m.id))
        except Exception:
            pass

        mode = None
        lower_tokens = [s.strip().lower().replace(",", "") for s in token_strs]
        if lower_tokens:
            if lower_tokens[0] in {"active", "random", "everyone"}:
                mode = lower_tokens.pop(0)

        # Determine 'each' flag (amount per user) ---------------------------
        each_flag = False
        if "each" in lower_tokens:
            each_flag = True
            # remove it from consideration for amount parsing
            lower_tokens = [x for x in lower_tokens if x != "each"]

        # Resolve amount and currency (supports 'all <qc|lc>') --------------
        def _extract_amount_and_currency(tokens_lc: list[str]) -> tuple[str, str]:
            if not tokens_lc:
                raise ValueError("Missing amount. Try e.g. '0.1 qc' or 'all lc'.")
            cur = None
            for u in ("qc", "lc", "sol", "ltc"):
                if u in tokens_lc:
                    cur = u
                    idx = tokens_lc.index(u)
                    tokens_lc = tokens_lc[:idx] + tokens_lc[idx+1:]
                    break
            amt = None
            for t in tokens_lc:
                s = t.strip()
                if s == "all":
                    amt = s
                    break
                try:
                    float(s.replace("$", ""))
                    amt = s
                    break
                except Exception:
                    continue
            if amt is None:
                raise ValueError("Could not parse amount.")
            return amt, (cur or "qc")

        amt_token, input_currency = _extract_amount_and_currency(lower_tokens.copy())
        # Normalize: tips are accounted in QC or LC only. If user enters SOL, convert to QC.
        # Keep display unit to echo user intent in messages.
        from database import get_user_balance_by_currency
        storage_currency = "lc" if input_currency == "ltc" or input_currency == "lc" else "qc"
        display_currency = input_currency  # for messaging

        # Resolve base amount in the storage currency's unit
        if amt_token == "all":
            if storage_currency == "lc":
                base_amount = float(get_user_balance_by_currency(author_id, "lc"))
            else:
                # QC path. If user asked for 'all sol', convert SOL balance snapshot to QC
                if input_currency == "sol":
                    sol_bal = float(get_user_balance_by_currency(author_id, "sol"))
                    base_amount = sol_bal / 0.001  # 1 QC = 0.001 SOL
                else:
                    base_amount = float(get_user_balance_by_currency(author_id, "qc"))
        else:
            try:
                raw_amount = float(amt_token.replace("$", ""))
            except Exception:
                return await ctx.send("❌ Invalid amount.")
            if storage_currency == "lc":
                base_amount = raw_amount
            else:
                # QC path: convert SOL to QC if requested in SOL
                base_amount = (raw_amount / 0.001) if input_currency == "sol" else raw_amount
        if base_amount <= 0:
            return await ctx.send("❌ Amount must be positive.")

        # Resolve recipients by mode ----------------------------------------
        guild = ctx.guild
        channel = ctx.channel

        async def _recent_active_users(max_scan: int = 200) -> list[int]:
            ids: list[int] = []
            try:
                async for msg in channel.history(limit=max_scan):
                    if msg.author and not msg.author.bot and msg.author.id != author_id:
                        mid = int(msg.author.id)
                        if mid not in ids:
                            ids.append(mid)
                return ids
            except Exception:
                return ids

        if mode == "active":
            recipients = (await _recent_active_users())[:100]
        elif mode == "random":
            pool = await _recent_active_users()
            if not pool and guild:
                try:
                    pool = [m.id for m in guild.members if not m.bot and m.id != author_id]
                except Exception:
                    pool = []
            if not pool:
                return await ctx.send("❌ No eligible users found for random tip.")
            import random as _rnd
            recipients = [_rnd.choice(pool)]
        elif mode == "everyone":
            if not guild:
                return await ctx.send("❌ This can only be used in a server.")
            try:
                recipients = [m.id for m in guild.members if not m.bot and m.id != author_id]
            except Exception:
                recipients = []

        # If still no recipients, require at least one mention --------------
        recipients = [rid for rid in recipients if rid != author_id]
        recipients = list(dict.fromkeys(recipients))  # de-dupe
        if mode in {"active", "everyone"}:
            recipients = recipients[:100]  # cap as requested
        if not recipients:
            return await ctx.send("❌ No recipients specified or found.")

        # Compute per-user amount and total spend ---------------------------
        if mode == "everyone" and not each_flag:
            # Divide among all
            per_amount = base_amount / max(1, len(recipients))
            total_spend = base_amount
        else:
            # Per user (default for mentions/active/random or when 'each')
            per_amount = base_amount
            total_spend = per_amount * len(recipients)

        # Prevent self-tip and tiny dust
        if per_amount <= 0:
            return await ctx.send("❌ Amount per user must be positive.")

        # Balance check ------------------------------------------------------
        # Balance check in the storage currency
        cur_balance = float(get_user_balance_by_currency(author_id, storage_currency))
        # Small epsilon to avoid floating rounding issues
        if cur_balance + 1e-9 < float(total_spend):
            # If user entered SOL, show both units for clarity
            if input_currency == "sol" and storage_currency == "qc":
                need_sol = total_spend * 0.001
                bal_sol = cur_balance * 0.001
                return await ctx.send(
                    f"❌ Insufficient SOL-equivalent. Need `{need_sol:.6f} SOL` (=`{total_spend:.3f} QC`), "
                    f"Balance: `{bal_sol:.6f} SOL` (=`{cur_balance:.3f} QC`).")
            return await ctx.send(
                f"❌ Insufficient {('QC' if storage_currency=='qc' else storage_currency.upper())}. "
                f"Need `{total_spend:.3f} {('QC' if storage_currency=='qc' else storage_currency.upper())}`, "
                f"Balance: `{cur_balance:.3f} {('QC' if storage_currency=='qc' else storage_currency.upper())}`.")

        # Execute tips -------------------------------------------------------
        sent_to: list[int] = []
        for rid in recipients:
            if rid == author_id:
                continue
            if storage_currency == "qc":
                ok = db_tip_coins(int(author_id), int(rid), float(per_amount))
                if ok:
                    sent_to.append(int(rid))
            else:
                from database import update_balance_by_currency
                try:
                    update_balance_by_currency(author_id, storage_currency, -float(per_amount))
                    update_balance_by_currency(int(rid), storage_currency, float(per_amount))
                    sent_to.append(int(rid))
                except Exception:
                    pass

        if not sent_to:
            return await ctx.send("❌ Failed to execute any tips.")

        # Build confirmation embed ------------------------------------------
        if len(sent_to) == 1:
            try:
                member = ctx.guild.get_member(sent_to[0]) if ctx.guild else None
            except Exception:
                member = None
            if storage_currency == "qc":
                usd_est = await _usd_estimate_from_qc(per_amount)
                embed = _build_tip_embed(ctx.author, member or ctx.author, per_amount, usd_est) if member else discord.Embed(
                    title="🎁 Tip Sent",
                    description=f"{per_amount:.3f} QC sent.",
                    color=discord.Color.gold(),
                )
            else:
                embed = discord.Embed(
                    title="🎁 Tip Sent",
                    description=f"{per_amount:.3f} {display_currency.upper()} sent.",
                    color=discord.Color.gold(),
                )
            if member is None:
                embed.add_field(name="To", value=f"<@{sent_to[0]}>", inline=True)
            await ctx.send(embed=embed)
        else:
            # Summary for multiple recipients, chunk mentions in groups of 20
            total_spend_fmt = f"{per_amount * len(sent_to):.3f} {display_currency.upper()}"
            base = discord.Embed(title="🎁 Tips Sent",
                                 description=(
                                     f"Sent `{per_amount:.3f} {display_currency.upper()}` each to `{len(sent_to)}` users\n"
                                     f"Total debited: `{total_spend_fmt}`"
                                 ),
                                 color=discord.Color.gold())
            await ctx.send(embed=base)
            def _chunks(arr, n):
                for i in range(0, len(arr), n):
                    yield arr[i:i + n]
            for chunk in _chunks(sent_to, 20):
                names: list[str] = []
                for uid in chunk:
                    try:
                        m = ctx.guild.get_member(uid) if ctx.guild else None
                        names.append(m.mention if m else f"<@{uid}>")
                    except Exception:
                        names.append(f"<@{uid}>")
                await ctx.send("Recipients: " + ", ".join(names))

    except ValueError as ve:
        await ctx.send(f"❌ {ve}")
    except Exception as e:
        await ctx.send(f"❌ Failed to tip: {e}")


# ===== Chain Tip Command (!ctip) - Sends SOL to user's wallet =====
class ChainTipConfirmView(discord.ui.View):

    def __init__(self,
                 ctx,
                 amount_qc,
                 amount_sol,
                 amount_usd,
                 recipient_address,
                 recipient_nickname=None):
        super().__init__(timeout=60)
        self.ctx = ctx
        self.amount_qc = amount_qc
        self.amount_sol = amount_sol
        self.amount_usd = amount_usd
        self.recipient_address = recipient_address
        self.recipient_nickname = recipient_nickname
        self.net_sol = amount_sol  # Will be updated after fee calculation

    @discord.ui.button(label="✅ Confirm & Send",
                       style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction,
                      button: discord.ui.Button):
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.send_message(
                "❌ Only the tip sender can confirm this transaction.",
                ephemeral=True)
            return

        await interaction.response.defer(thinking=True)

        try:
            # Execute the chain tip
            success, tx_signature, fee_lamports = await _execute_chain_tip(
                self.ctx.author.id, self.amount_qc, self.amount_sol,
                self.recipient_address)

            if success:
                # Calculate net amount sent (after fees)
                net_sol = self.amount_sol - (fee_lamports / LAMPORTS_PER_SOL)

                # Update the embed to show completion
                embed = discord.Embed(
                    title="🎉 Chain Tip Sent Successfully!",
                    description=
                    "Your SOL has been sent on-chain and QC deducted from your wallet.",
                    color=discord.Color.green(),
                    timestamp=datetime.now(timezone.utc))

                embed.add_field(
                    name="💰 Tip Details",
                    value=
                    (f"• Requested: `{self.amount_qc:.3f} QC` ≈ `{self.amount_sol:.6f} SOL`\n"
                     f"• Net Sent: `{net_sol:.6f} SOL` (fees deducted)\n"
                     f"• ≈ ${self.amount_usd:.2f}" if self.amount_usd else
                     f"• Net Sent: `{net_sol:.6f} SOL` (fees deducted)"),
                    inline=False)

                embed.add_field(name="📤 Recipient",
                                value=f"`{self.recipient_address}`",
                                inline=True)
                embed.add_field(
                    name="💸 Fee",
                    value=f"`{fee_lamports / LAMPORTS_PER_SOL:.6f} SOL`",
                    inline=True)
                embed.add_field(
                    name="🔗 Transaction",
                    value=
                    f"[View on Solscan](https://solscan.io/tx/{tx_signature}?cluster=mainnet)",
                    inline=True)

                embed.set_footer(text="✅ Transaction completed successfully")

                # Disable the buttons
                for child in self.children:
                    child.disabled = True

                await interaction.edit_original_response(embed=embed,
                                                         view=self)
            else:
                await interaction.followup.send(
                    "❌ Failed to send chain tip. Please try again or contact support.",
                    ephemeral=True)

        except Exception as e:
            await interaction.followup.send(
                f"❌ Error executing chain tip: {e}", ephemeral=True)

    @discord.ui.button(label="❌ Cancel", style=discord.ButtonStyle.danger)
    async def cancel(self, interaction: discord.Interaction,
                     button: discord.ui.Button):
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.send_message(
                "❌ Only the tip sender can cancel this transaction.",
                ephemeral=True)
            return

        embed = discord.Embed(title="❌ Chain Tip Cancelled",
                              description="The chain tip has been cancelled.",
                              color=discord.Color.red(),
                              timestamp=datetime.now(timezone.utc))

        # Disable the buttons
        for child in self.children:
            child.disabled = True

        await interaction.response.edit_message(embed=embed, view=self)


async def _execute_chain_tip(user_id: int, amount_qc: float, amount_sol: float,
                             recipient_address: str) -> Tuple[bool, str, int]:
    """
    Execute the chain tip by sending SOL from house wallet and deducting QC from user.
    Returns (success, transaction_signature, fee_lamports)
    """
    try:
        # Validate recipient address
        try:
            to_pubkey = Pubkey.from_string(recipient_address)
        except Exception:
            return False, "", 0

        # Convert SOL to lamports
        requested_lamports = int(amount_sol * LAMPORTS_PER_SOL)

        # Block Helius RPC
        _rpc_env = os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
        rpc_url = "https://api.mainnet-beta.solana.com" if "helius" in _rpc_env.lower() else _rpc_env
        async with AsyncClient(rpc_url) as client:
            # Get fee estimate first
            latest = await client.get_latest_blockhash(
                commitment=Commitment("finalized"))
            blockhash = latest.value.blockhash

            # Build initial instruction to estimate fees
            ix = transfer(
                TransferParams(from_pubkey=_house.pubkey(),
                               to_pubkey=to_pubkey,
                               lamports=requested_lamports))

            msg = MessageV0.try_compile(payer=_house.pubkey(),
                                        instructions=[ix],
                                        address_lookup_table_accounts=[],
                                        recent_blockhash=blockhash)

            # Get fee estimate
            fee_info = await client.get_fee_for_message(msg)
            est_fee = int(fee_info.value or 5_000)

            # Calculate net amount (amount minus fees)
            net_lamports = max(requested_lamports - est_fee, 0)

            # Check house wallet balance (needs to cover net amount + fees)
            hb = await client.get_balance(_house.pubkey())
            house_bal = int(hb.value or 0)
            required_total = net_lamports + est_fee

            if house_bal < required_total:
                log.error(
                    f"Insufficient house balance: {house_bal} < {required_total}"
                )
                return False, "", 0

            # Build final instruction with net amount
            final_ix = transfer(
                TransferParams(from_pubkey=_house.pubkey(),
                               to_pubkey=to_pubkey,
                               lamports=net_lamports))

            final_msg = MessageV0.try_compile(payer=_house.pubkey(),
                                              instructions=[final_ix],
                                              address_lookup_table_accounts=[],
                                              recent_blockhash=blockhash)

            # Send transaction
            tx = VersionedTransaction(final_msg, [_house])
            resp = await client.send_raw_transaction(bytes(tx))
            signature = str(resp.value)

            # Deduct only the original amount QC from user's balance
            # (fees are covered by house wallet, but amount sent is reduced by fees)
            update_balance(user_id, -amount_qc)
            update_stats(user_id, total_withdraw=amount_qc)

            # Record successful operation for rate limiting
            rate_limiter.record_operation(user_id, "ctip")

            return True, signature, est_fee

    except Exception as e:
        log.error(f"Chain tip execution failed for user {user_id}: {e}")

        # Provide specific error details for debugging
        if "insufficient funds" in str(e).lower():
            log.error(f"House wallet balance issue: {e}")
        elif "network" in str(e).lower() or "rpc" in str(e).lower():
            log.error(f"Network/RPC error: {e}")
        elif "invalid address" in str(e).lower():
            log.error(f"Address validation error: {e}")
        elif "timeout" in str(e).lower():
            log.error(f"Transaction timeout: {e}")

        return False, "", 0


async def _parse_chain_tip_amount(
        amount_token: str,
        unit_token: str) -> Tuple[float, float, Optional[float]]:
    """
    Parse amount and unit into (qc_amount, sol_amount, usd_amount).
    Supports: '10 qc', '0.01 sol', '$5', '5$', etc.
    """
    amount_token = amount_token.strip().lower()
    unit_token = unit_token.strip().lower()

    # Handle $ amounts
    if unit_token == "$" or amount_token.startswith(
            "$") or amount_token.endswith("$"):
        try:
            if unit_token == "$":
                usd = float(amount_token)
            elif amount_token.startswith("$"):
                usd = float(amount_token.replace("$", "").strip())
            else:  # amount_token.endswith("$")
                usd = float(amount_token.replace("$", "").strip())

            rate = await _usd_per_sol()
            if rate <= 0:
                raise RuntimeError("Live SOL price unavailable.")
            sol = usd / rate
            qc = sol / 0.001
            return qc, sol, usd
        except Exception:
            raise ValueError("Invalid $ amount format.")

    # Handle unit-based amounts
    if unit_token == "qc":
        try:
            qc = float(amount_token)
            sol = qc * 0.001
            return qc, sol, None
        except Exception:
            raise ValueError("Invalid QC amount format.")
    elif unit_token == "sol":
        try:
            sol = float(amount_token)
            qc = sol / 0.001
            return qc, sol, None
        except Exception:
            raise ValueError("Invalid SOL amount format.")
    elif unit_token == "lc":
        try:
            lc = float(amount_token)
            qc = lc  # LC = QC in value (1:1)
            sol = qc * 0.001
            return qc, sol, None
        except Exception:
            raise ValueError("Invalid LC amount format.")
    elif unit_token == "ltc":
        try:
            from litecoin_utils import fetch_ltc_price
            ltc_amount = float(amount_token)
            ltc_price = fetch_ltc_price()
            if not ltc_price:
                raise ValueError("LTC price unavailable.")
            # Convert LTC to QC via USD
            usd_value = ltc_amount * float(ltc_price)
            sol_price = 100.0  # Placeholder SOL price
            qc = usd_value / (0.001 * sol_price)
            sol = qc * 0.001
            return qc, sol, None
        except Exception as e:
            raise ValueError(f"Invalid LTC amount format: {e}")

    # Default: treat as QC (no unit specified)
    try:
        qc = float(amount_token)
        sol = qc * 0.001
        return qc, sol, None
    except Exception:
        raise ValueError(
            "Invalid amount format. Use: 10 qc, 0.01 sol, $5, etc.")


@bot.command(
    name="ctip",
    aliases=["chaintip", "onchaintip", "Ctip", "CHAINtip", "ONCHAINtip"])
async def chain_tip_cmd(ctx: commands.Context, *args):
    """
    Send SOL directly to a user's wallet address (on-chain tip).
    Deducts equivalent QC from your balance.

    Usage:
      !ctip <amount> <unit> <sol_address>
      !ctip <amount> <unit> @user <nickname>
      !ctip $<amount> <sol_address>
      !ctip $<amount> @user <nickname>

    Examples:
      !ctip 0.8 qc 7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU
      !ctip 10 qc @username tip.cc
      !ctip 0.01 sol @username binance
      !ctip $5 @username tip.cc
      !ctip $10 7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU
    """
    try:
        # Rate limiting check
        can_operate, seconds_remaining = rate_limiter.can_operate(
            ctx.author.id, "ctip")
        if not can_operate:
            await ctx.send(
                f"⏰ Rate limit active. Please wait {seconds_remaining} seconds before sending another chain tip."
            )
            return

        # Parse arguments manually since Discord.py doesn't handle space-separated values well
        if len(args) < 2:
            return await ctx.send(
                "❌ Invalid command format.\n"
                "Usage:\n"
                "• `!ctip <amount> <unit> <recipient> [nickname]`\n"
                "• `!ctip $<amount> <recipient> [nickname]`\n"
                "Examples:\n"
                "• `!ctip 0.8 qc @username tip.cc`\n"
                "• `!ctip 10 qc 7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU`\n"
                "• `!ctip $5 @username tip.cc`")

        # Extract amount and unit from first two arguments
        amount_str = args[0]
        unit_str = args[1]

        # Special handling for $ amounts
        if amount_str.startswith("$") or amount_str.endswith("$"):
            # For $ amounts, the second argument should be the recipient, not a unit
            if len(args) < 3:
                return await ctx.send(
                    "❌ Invalid command format for $ amounts.\n"
                    "Usage: `!ctip $<amount> <recipient> [nickname]`\n"
                    "Examples:\n"
                    "• `!ctip $5 @username tip.cc`\n"
                    "• `!ctip $10 7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU`"
                )

            # Parse $ amount (treating it as amount+unit combined)
            amount_qc, amount_sol, amount_usd = await _parse_chain_tip_amount(
                amount_str, "$")

            # Shift recipient and nickname
            recipient = args[1]  # Second argument is recipient for $ amounts
            nickname = args[2] if len(args) > 2 else None
        else:
            # Regular amount + unit format
            amount_qc, amount_sol, amount_usd = await _parse_chain_tip_amount(
                amount_str, unit_str)
            recipient = args[2] if len(args) > 2 else None
            nickname = args[3] if len(args) > 3 else None

        if amount_qc <= 0:
            return await ctx.send("❌ Amount must be positive.")

        # Check user's QC balance
        u = fetch_user(ctx.author.id)
        if u["balance"] < amount_qc:
            return await ctx.send(
                f"❌ Insufficient QC. Balance: {u['balance']:.3f} QC. Need: {amount_qc:.3f} QC."
            )

        # 2FA check for chain tips (same as withdraw)
        if u.get("twofa_enabled") and u.get("twofa_active_secret"):
            attempts = 0
            while attempts < MAX_ATTEMPTS:
                try:
                    code = await prompt_code_dm_first(
                        bot, ctx,
                        "Chain tip verification — enter your 2FA code.")
                except asyncio.TimeoutError:
                    return await ctx.send("⏰ Timed out waiting for 2FA code.")

                ok, err, used_counter = verify_totp_with_replay_guard(
                    ctx.author.id, code, u["twofa_active_secret"])
                if ok and used_counter is not None:
                    twofa_add_recent_counter(ctx.author.id, used_counter)
                    break
                attempts += 1
                if attempts < MAX_ATTEMPTS:
                    await ctx.send(
                        f"❌ {err} Try again ({MAX_ATTEMPTS - attempts} left).")
                else:
                    return await ctx.send(
                        f"❌ {err} Attempts exceeded. Chain tip cancelled.")

        # Handle recipient (address, @user, or @user + nickname)
        recipient_address = None
        recipient_nickname = None

        # Get recipient from args[2]
        if len(args) < 3:
            return await ctx.send(
                "❌ Missing recipient.\n"
                "Usage: `!ctip <amount> <unit> <recipient> [nickname]`")

        recipient = args[2]

        if recipient.startswith("<@") and recipient.endswith(">"):
            # It's a user mention - we need a nickname parameter
            try:
                inner = recipient[2:-1]
                if inner.startswith("!"):
                    inner = inner[1:]
                user_id = int(inner)

                member = None
                display_name = None

                if ctx.guild is not None:
                    member = ctx.guild.get_member(user_id)
                    if member is None:
                        try:
                            member = await ctx.guild.fetch_member(user_id)
                        except Exception:
                            member = None
                if member is not None:
                    display_name = member.display_name
                else:
                    user_obj = bot.get_user(user_id)
                    if user_obj is None:
                        try:
                            user_obj = await bot.fetch_user(user_id)
                        except Exception:
                            user_obj = None
                    if user_obj is None:
                        return await ctx.send(
                            "❌ Could not resolve the mentioned user.")
                    display_name = user_obj.name

                # Check if nickname was provided
                if len(args) < 4:
                    await ctx.send(
                        f"❌ When using `@username`, you must specify a nickname from their withdraw book.\n"
                        f"Usage: `!ctip 100 qc @{display_name} <nickname>`\n"
                        f"Example: `!ctip 100 qc @{display_name} binance`")
                    return

                nickname = args[3]

                # Look up the nickname in the user's withdraw book
                try:
                    from database import wb_get
                    saved_address = wb_get(user_id, nickname)
                    if not saved_address:
                        await ctx.send(
                            f"❌ User {display_name} doesn't have a saved address with nickname `{nickname}`.\n"
                            f"They need to save it first with `!withdraw_book add {nickname} <address>`"
                        )
                        return

                    recipient_address = saved_address
                    recipient_nickname = f"{display_name}'s {nickname}"

                except ImportError:
                    await ctx.send(
                        "❌ Withdraw book system not available. Please contact support."
                    )
                    return

            except ValueError:
                return await ctx.send("❌ Invalid user mention format.")
        else:
            # It's a direct address - only validate if it looks like a long address
            recipient_address = recipient.strip()

            # Only validate as Solana address if it's long enough to be one
            if len(recipient_address
                   ) > 20:  # Solana addresses are typically 32-44 characters
                try:
                    _ = Pubkey.from_string(recipient_address)
                except Exception:
                    return await ctx.send("❌ Invalid Solana address format.")
            # If it's short text, treat it as a nickname (user probably forgot @ symbol)
            else:
                await ctx.send(
                    f"❌ `{recipient_address}` looks like a nickname, not a Solana address.\n"
                    f"Did you mean: `!ctip {amount_str} {unit_str} @username {recipient_address}`?\n"
                    f"Or provide a full Solana address if sending directly.")
                return

        # Build confirmation embed
        usd_line = f"\n• ≈ ${amount_usd:,.2f}" if amount_usd is not None else ""

        embed = discord.Embed(
            title="🔗 Chain Tip Confirmation",
            description=
            (f"**Tip Requested:**\n"
             f"• Amount: `{amount_qc:.3f} QC` ≈ `{amount_sol:.6f} SOL`{usd_line}\n"
             f"• Recipient: `{recipient_address}`" +
             (f"\n• Nickname: `{recipient_nickname}`"
              if recipient_nickname else "")),
            color=discord.Color.blurple(),
            timestamp=datetime.now(timezone.utc))

        embed.add_field(
            name="💸 Fee Information",
            value=
            "Network fees will be deducted from the amount sent.\nRecipient will receive less than the requested amount.",
            inline=False)

        embed.add_field(
            name="⚠️ Important",
            value=
            "This will:\n• Send SOL from house wallet to recipient (fees deducted from amount)\n• Deduct equivalent QC from your balance\n• Cannot be undone once confirmed",
            inline=False)

        embed.set_footer(text="Click Confirm to send, or Cancel to abort")

        # Show confirmation view
        view = ChainTipConfirmView(ctx, amount_qc, amount_sol, amount_usd,
                                   recipient_address, recipient_nickname)
        await ctx.send(embed=embed, view=view)

    except ValueError as ve:
        await ctx.send(f"❌ {ve}")
    except Exception as e:
        error_msg = f"❌ Failed to process chain tip: {e}"
        log.error(f"Chain tip error for user {ctx.author.id}: {e}")

        # Provide more helpful error messages for common issues
        if "insufficient funds" in str(e).lower():
            error_msg = "❌ House wallet has insufficient funds for this transaction. Please try a smaller amount or contact support."
        elif "network" in str(e).lower() or "rpc" in str(e).lower():
            error_msg = "❌ Network error occurred. Please try again in a few minutes."
        elif "invalid address" in str(e).lower():
            error_msg = "❌ Invalid recipient address. Please check the address format."
        elif "timeout" in str(e).lower():
            error_msg = "❌ Transaction timed out. Please try again."

        await ctx.send(error_msg)


# ===== Transaction Status Tracking =====
class TransactionStatus:
    PENDING = "pending"
    CONFIRMED = "confirmed"
    FAILED = "failed"
    EXPIRED = "expired"


# Global transaction tracker
transaction_tracker = {}


def add_transaction(tx_hash: str,
                    user_id: int,
                    amount: float,
                    recipient: str,
                    status: str = TransactionStatus.PENDING):
    """Add a transaction to the tracker"""
    transaction_tracker[tx_hash] = {
        "user_id": user_id,
        "amount": amount,
        "recipient": recipient,
        "status": status,
        "timestamp": datetime.now(timezone.utc),
        "confirmations": 0
    }


def update_transaction_status(tx_hash: str,
                              status: str,
                              confirmations: int = None):
    """Update transaction status"""
    if tx_hash in transaction_tracker:
        transaction_tracker[tx_hash]["status"] = status
        if confirmations is not None:
            transaction_tracker[tx_hash]["confirmations"] = confirmations


def get_transaction(tx_hash: str):
    """Get transaction details"""
    return transaction_tracker.get(tx_hash)


# ===== End of Transaction Status Tracking =====


# ===== Rate Limiting & Anti-Spam =====
class RateLimiter:

    def __init__(self):
        self.user_operations = {}  # user_id -> {operation: timestamp}
        self.operation_limits = {
            "ctip": 60,  # 1 minute between chain tips
            "withdraw": 300,  # 5 minutes between withdrawals
            "tip": 2,  # 2 seconds between regular tips
            "airdrop": 5  # 5 seconds between airdrops
        }

    def can_operate(self, user_id: int, operation: str) -> tuple[bool, int]:
        """Check if user can perform operation. Returns (can_operate, seconds_remaining)"""
        if operation not in self.operation_limits:
            return True, 0

        now = datetime.now(timezone.utc)
        user_ops = self.user_operations.get(user_id, {})
        last_op = user_ops.get(operation)

        if not last_op:
            return True, 0

        time_diff = (now - last_op).total_seconds()
        limit = self.operation_limits[operation]

        if time_diff >= limit:
            return True, 0
        else:
            return False, int(limit - time_diff)

    def record_operation(self, user_id: int, operation: str):
        """Record that user performed an operation"""
        if user_id not in self.user_operations:
            self.user_operations[user_id] = {}

        self.user_operations[user_id][operation] = datetime.now(timezone.utc)


# Global rate limiter instance
rate_limiter = RateLimiter()


# Background task to update transaction statuses
async def update_transaction_statuses():
    """Background task to check and update transaction confirmations"""
    while True:
        try:
            for tx_hash, tx_info in transaction_tracker.items():
                if tx_info["status"] == TransactionStatus.PENDING:
                    # Check if transaction is confirmed
                    try:
                        rpc_url = os.getenv(
                            "SOLANA_RPC_URL",
                            "https://api.mainnet-beta.solana.com")
                        async with AsyncClient(rpc_url) as client:
                            resp = await client.get_signature_statuses(
                                [tx_hash])
                            if resp.value and resp.value[0]:
                                status = resp.value[0]
                                if status.confirmation_status == "finalized":
                                    update_transaction_status(
                                        tx_hash, TransactionStatus.CONFIRMED,
                                        status.confirmations or 0)
                                elif status.confirmation_status == "confirmed":
                                    update_transaction_status(
                                        tx_hash, TransactionStatus.CONFIRMED,
                                        status.confirmations or 0)
                    except Exception as e:
                        log.error(f"Error checking transaction {tx_hash}: {e}")

            # Clean up old transactions (older than 24 hours)
            now = datetime.now(timezone.utc)
            expired_txs = [
                tx_hash for tx_hash, tx_info in transaction_tracker.items()
                if (now - tx_info["timestamp"]).total_seconds() > 86400
            ]
            for tx_hash in expired_txs:
                del transaction_tracker[tx_hash]

        except Exception as e:
            log.error(f"Error in transaction status update task: {e}")

        # Wait 30 seconds before next check
        await asyncio.sleep(30)


# ===== End of Rate Limiting & Anti-Spam =====

# ===== Premium System =====
PREMIUM_COST_QC = 10.0
PREMIUM_ADMIN_ID = 806561257556541470

# Premium cache with 5-minute expiry
premium_cache = {}
PREMIUM_CACHE_DURATION = 300  # 5 minutes


def is_premium_server(guild_id: int) -> bool:
    """Check if server has premium access (with caching)"""
    now = time.time()

    # Check cache first
    if guild_id in premium_cache:
        cache_time, is_premium = premium_cache[guild_id]
        if now - cache_time < PREMIUM_CACHE_DURATION:
            return is_premium

    # Check database
    is_premium = guild_is_paid(guild_id)

    # Update cache
    premium_cache[guild_id] = (now, is_premium)

    return is_premium


def clear_premium_cache(guild_id: int = None):
    """Clear premium cache for a specific guild or all guilds"""
    if guild_id:
        premium_cache.pop(guild_id, None)
    else:
        premium_cache.clear()


@bot.command(name="premium", aliases=["prem"])
async def premium_cmd(ctx: commands.Context, action: str = None, *args):
    """Premium server management commands"""
    if not action:
        # Show premium status
        if ctx.guild is None:
            return await ctx.send(
                "❌ This command can only be used in a server.")

        is_premium = is_premium_server(ctx.guild.id)
        embed = discord.Embed(
            title="🌟 Premium Status",
            description=f"Server: **{ctx.guild.name}**",
            color=discord.Color.gold() if is_premium else discord.Color.red(),
            timestamp=datetime.now(timezone.utc))

        if is_premium:
            embed.add_field(name="Status",
                            value="✅ **PREMIUM ACTIVATED**",
                            inline=False)
            embed.add_field(
                name="Features",
                value=
                "🎰 All gambling games unlocked\n🎮 Premium commands available",
                inline=False)
        else:
            embed.add_field(name="Status",
                            value="❌ **PREMIUM REQUIRED**",
                            inline=False)
            embed.add_field(name="Cost",
                            value=f"💰 **{PREMIUM_COST_QC} QC** to activate",
                            inline=False)
            embed.add_field(
                name="Features",
                value="🎰 Unlock all gambling games\n🎮 Access premium commands",
                inline=False)
            embed.add_field(name="Activate",
                            value=f"Use `!premium buy` to purchase premium",
                            inline=False)

        await ctx.send(embed=embed)
        return

    if action.lower() == "buy":
        if ctx.guild is None:
            return await ctx.send(
                "❌ This command can only be used in a server.")

        if is_premium_server(ctx.guild.id):
            return await ctx.send("✅ This server already has premium access!")

        # Check if user has Manage Server permission
        if not ctx.author.guild_permissions.manage_guild:
            return await ctx.send(
                "❌ You need 'Manage Server' permission to purchase premium for this server."
            )

        # Check user balance
        u = fetch_user(ctx.author.id)
        if u["balance"] < PREMIUM_COST_QC:
            return await ctx.send(
                f"❌ Insufficient QC. You need {PREMIUM_COST_QC} QC, but you have {u['balance']:.3f} QC."
            )

        # Create confirmation view
        view = PremiumBuyView(ctx.author.id, ctx.guild.id)
        embed = discord.Embed(
            title="🌟 Premium Server Activation",
            description=
            f"**Server:** {ctx.guild.name}\n**Cost:** {PREMIUM_COST_QC} QC\n**Activated by:** {ctx.author.mention}",
            color=discord.Color.gold())
        embed.add_field(
            name="What you get:",
            value=
            "🎰 **All Gambling Games**\n🎮 **Premium Commands**\n🌟 **Enhanced Features**",
            inline=False)
        embed.add_field(
            name="Note:",
            value="Premium activation may take up to 5 minutes to take effect.",
            inline=False)

        await ctx.send(embed=embed, view=view)

    elif action.lower() == "give":
        # Admin command to give premium to any server
        if ctx.author.id != PREMIUM_ADMIN_ID:
            return await ctx.send(
                "❌ Only authorized administrators can use this command.")

        if not args:
            return await ctx.send("❌ Usage: `!premium give <server_id>`")

        try:
            server_id = int(args[0])
            guild_mark_paid(server_id, ctx.author.id, 0)  # Free premium
            clear_premium_cache(server_id)

            embed = discord.Embed(
                title="🌟 Premium Granted",
                description=
                f"Premium access granted to server ID: `{server_id}`",
                color=discord.Color.green(),
                timestamp=datetime.now(timezone.utc))
            await ctx.send(embed=embed)

        except ValueError:
            await ctx.send(
                "❌ Invalid server ID. Please provide a valid numeric server ID."
            )

    elif action.lower() == "revoke":
        # Admin command to revoke premium from any server
        if ctx.author.id != PREMIUM_ADMIN_ID:
            return await ctx.send(
                "❌ Only authorized administrators can use this command.")

        if not args:
            return await ctx.send("❌ Usage: `!premium revoke <server_id>`")

        try:
            server_id = int(args[0])
            # Remove premium status (set to None or mark as expired)
            conn = get_conn()
            with _transaction() as cur:
                cur.execute("DELETE FROM guild_access WHERE guild_id=?",
                            (server_id, ))

            clear_premium_cache(server_id)

            embed = discord.Embed(
                title="🚫 Premium Revoked",
                description=
                f"Premium access revoked from server ID: `{server_id}`",
                color=discord.Color.red(),
                timestamp=datetime.now(timezone.utc))
            await ctx.send(embed=embed)

        except ValueError:
            await ctx.send(
                "❌ Invalid server ID. Please provide a valid numeric server ID."
            )

    elif action.lower() == "transfer":
        # Transfer premium to another server
        if ctx.guild is None:
            return await ctx.send(
                "❌ This command can only be used in a server.")

        if not args:
            return await ctx.send("❌ Usage: `!premium transfer <server_id>`")

        if not is_premium_server(ctx.guild.id):
            return await ctx.send(
                "❌ This server doesn't have premium access to transfer.")

        if not ctx.author.guild_permissions.manage_guild:
            return await ctx.send(
                "❌ You need 'Manage Server' permission to transfer premium.")

        try:
            target_server_id = int(args[0])

            # Remove premium from current server
            conn = get_conn()
            with _transaction() as cur:
                cur.execute("DELETE FROM guild_access WHERE guild_id=?",
                            (ctx.guild.id, ))

            # Give premium to target server
            guild_mark_paid(target_server_id, ctx.author.id,
                            0)  # Free transfer

            # Clear caches
            clear_premium_cache(ctx.guild.id)
            clear_premium_cache(target_server_id)

            embed = discord.Embed(
                title="🔄 Premium Transferred",
                description=
                f"Premium access transferred from **{ctx.guild.name}** to server ID: `{target_server_id}`",
                color=discord.Color.blue(),
                timestamp=datetime.now(timezone.utc))
            await ctx.send(embed=embed)

        except ValueError:
            await ctx.send(
                "❌ Invalid server ID. Please provide a valid numeric server ID."
            )

    elif action.lower() == "list":
        # Admin command to list all premium servers
        if ctx.author.id != PREMIUM_ADMIN_ID:
            return await ctx.send(
                "❌ Only authorized administrators can use this command.")

        try:
            conn = get_conn()
            rows = conn.execute(
                "SELECT guild_id, status, paid_by, amount_qc, created_at FROM guild_access WHERE status='paid'"
            ).fetchall()

            if not rows:
                embed = discord.Embed(title="📋 Premium Servers",
                                      description="No premium servers found.",
                                      color=discord.Color.blue())
                await ctx.send(embed=embed)
                return

            embed = discord.Embed(
                title="📋 Premium Servers",
                description=f"Found {len(rows)} premium server(s):",
                color=discord.Color.blue(),
                timestamp=datetime.now(timezone.utc))

            for i, row in enumerate(rows[:25], 1):  # Limit to 25 servers
                guild_id, status, paid_by, amount_qc, created_at = row
                created_time = datetime.fromtimestamp(created_at, timezone.utc)
                embed.add_field(
                    name=f"Server {i}",
                    value=
                    f"**ID:** `{guild_id}`\n**Status:** {status}\n**Paid by:** {paid_by}\n**Amount:** {amount_qc} QC\n**Created:** <t:{created_at}:R>",
                    inline=True)

            if len(rows) > 25:
                embed.set_footer(text=f"And {len(rows) - 25} more servers...")

            await ctx.send(embed=embed)

        except Exception as e:
            await ctx.send(f"❌ Error listing premium servers: {e}")

    else:
        await ctx.send(
            f"❌ Unknown action: `{action}`\nUse: `!premium buy`, `!premium give <server_id>`, `!premium revoke <server_id>`, `!premium transfer <server_id>`, or `!premium list`"
        )


class PremiumBuyView(discord.ui.View):

    def __init__(self, user_id: int, guild_id: int):
        super().__init__(timeout=None)  # persistent until message is deleted
        self.user_id = user_id
        self.guild_id = guild_id

    @discord.ui.button(label="✅ Confirm Purchase",
                       style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction,
                      button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "❌ Only the purchaser can confirm this transaction.",
                ephemeral=True)
            return

        # Check balance again
        u = fetch_user(self.user_id)
        if u["balance"] < PREMIUM_COST_QC:
            await interaction.response.send_message(
                f"❌ Insufficient QC. You need {PREMIUM_COST_QC} QC, but you have {u['balance']:.3f} QC.",
                ephemeral=True)
            return

        # Deduct QC and activate premium
        update_balance(self.user_id, -PREMIUM_COST_QC)
        guild_mark_paid(self.guild_id, self.user_id, PREMIUM_COST_QC)

        # Clear cache to force refresh
        clear_premium_cache(self.guild_id)

        # Update embed
        embed = discord.Embed(
            title="🎉 Premium Activated!",
            description=
            f"**Server:** {interaction.guild.name}\n**Activated by:** {interaction.user.mention}\n**Cost:** {PREMIUM_COST_QC} QC",
            color=discord.Color.green(),
            timestamp=datetime.now(timezone.utc))
        embed.add_field(
            name="✅ What's Now Available:",
            value=
            "🎰 **All Gambling Games**\n🎮 **Premium Commands**\n🌟 **Enhanced Features**",
            inline=False)
        embed.add_field(
            name="⏰ Note:",
            value=
            "Premium features may take up to 5 minutes to activate. If they don't work immediately, please wait and try again.",
            inline=False)

        # Disable buttons
        for child in self.children:
            child.disabled = True

        await interaction.response.edit_message(embed=embed, view=self)

        # Send success message
        await interaction.followup.send(
            "🎉 Premium activated successfully! You can now use all gambling commands.",
            ephemeral=True)

    @discord.ui.button(label="❌ Cancel", style=discord.ButtonStyle.danger)
    async def cancel(self, interaction: discord.Interaction,
                     button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "❌ Only the purchaser can cancel this transaction.",
                ephemeral=True)
            return

        embed = discord.Embed(
            title="❌ Premium Purchase Cancelled",
            description="Premium purchase has been cancelled.",
            color=discord.Color.red(),
            timestamp=datetime.now(timezone.utc))

        # Disable buttons
        for child in self.children:
            child.disabled = True

        await interaction.response.edit_message(embed=embed, view=self)
# ===== End of Premium System =====
# ===== End of Chain Tip Command =====


@bot.command(name="txstatus", aliases=["transaction_status", "txstatus_check"])
async def transaction_status_cmd(ctx: commands.Context, tx_hash: str):
    """Check the status of a transaction"""
    try:
        tx_info = get_transaction(tx_hash)
        if not tx_info:
            await ctx.send(
                "❌ Transaction not found in tracker. Only recent transactions are tracked."
            )
            return

        embed = discord.Embed(
            title="📊 Transaction Status",
            description=f"Transaction: `{tx_hash[:8]}...{tx_hash[-8:]}`",
            color=discord.Color.blue(),
            timestamp=tx_info["timestamp"])

        status_colors = {
            TransactionStatus.PENDING: discord.Color.yellow(),
            TransactionStatus.CONFIRMED: discord.Color.green(),
            TransactionStatus.FAILED: discord.Color.red(),
            TransactionStatus.EXPIRED: discord.Color.red()
        }

        embed.color = status_colors.get(tx_info["status"],
                                        discord.Color.blue())

        embed.add_field(name="Status",
                        value=f"`{tx_info['status'].upper()}`",
                        inline=True)
        embed.add_field(name="Amount",
                        value=f"`{tx_info['amount']:.6f} SOL`",
                        inline=True)
        embed.add_field(name="Recipient",
                        value=f"`{tx_info['recipient'][:20]}...`",
                        inline=True)
        embed.add_field(name="Confirmations",
                        value=f"`{tx_info['confirmations']}`",
                        inline=True)
        embed.add_field(name="Time",
                        value=f"<t:{int(tx_info['timestamp'].timestamp())}:R>",
                        inline=True)

        if tx_info["status"] == TransactionStatus.CONFIRMED:
            embed.add_field(
                name="🔗 Solscan",
                value=
                f"[View Transaction](https://solscan.io/tx/{tx_hash}?cluster=mainnet)",
                inline=False)

        await ctx.send(embed=embed)

    except Exception as e:
        await ctx.send(f"❌ Error checking transaction status: {e}")


@bot.command(name="ratelimit", aliases=["rl", "cooldown"])
async def rate_limit_cmd(ctx):
    """Show your current rate limit status for various operations"""
    try:
        user_id = ctx.author.id
        embed = discord.Embed(
            title="⏰ Rate Limit Status",
            description=f"Rate limits for {ctx.author.display_name}",
            color=discord.Color.blue(),
            timestamp=datetime.now(timezone.utc))

        for operation, limit in rate_limiter.operation_limits.items():
            can_operate, seconds_remaining = rate_limiter.can_operate(
                user_id, operation)
            if can_operate:
                status = "✅ Ready"
                color = discord.Color.green()
            else:
                status = f"⏰ {seconds_remaining}s remaining"
                color = discord.Color.red()

            embed.add_field(name=f"{operation.upper()} ({limit}s cooldown)",
                            value=status,
                            inline=True)

        embed.set_footer(text="Use commands to see current cooldowns")
        await ctx.send(embed=embed)

    except Exception as e:
        await ctx.send(f"❌ Error checking rate limits: {e}")


class InfoMenu(discord.ui.View):

    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(InfoSelect())


class InfoSelect(discord.ui.Select):

    def __init__(self):
        options = [
            discord.SelectOption(label="Wallet & On‑Chain",
                                 value="wallet",
                                 emoji="💰"),
            discord.SelectOption(label="Airdrop", value="airdrop", emoji="🎁"),
            discord.SelectOption(label="Games Catalog",
                                 value="games",
                                 emoji="🎮"),
            discord.SelectOption(label="Lottery", value="lottery", emoji="🎟️"),
            discord.SelectOption(label="Fun", value="fun", emoji="🎉"),
            discord.SelectOption(label="System", value="system", emoji="📊"),
        ]
        super().__init__(placeholder="Browse help sections…",
                         min_values=1,
                         max_values=1,
                         options=options)

    async def callback(self, interaction: discord.Interaction):
        val = self.values[0]
        e = None
        if val == "wallet":
            e = discord.Embed(
                title="💰 Wallet & On‑Chain",
                color=discord.Color.gold(),
                description=
                ("`!deposit` — DM your SOL deposit address\n"
                 "`!balance` — Show QC balance and SOL equivalent\n"
                 "`!withdraw <amount> <address>` — Withdraw QC → SOL on‑chain\n"
                 "`!tip @user <amount>` — Send QC to another user\n"
                 "`!ctip <amount> <unit> <address>` — Send SOL directly to wallet\n"
                 "`!ctip <amount> <unit> @user <nickname>` — Send to user's saved address\n"
                 "`!ctip $<amount> <address>` — Send SOL directly to wallet (USD amount)\n"
                 "`!ctip $<amount> @user <nickname>` — Send to user's saved address (USD amount)\n"
                 "`!txstatus <hash>` — Check transaction status\n"
                 "`!ratelimit` — Check your rate limit status\n"
                 "`!premium buy` — Buy premium for this server (10 QC)\n"
                 "`!premium` — Check premium status\n"
                 "`!convert <amount> <QC|SOL>` — Live QC/SOL to many fiats\n"
                 "`!profile [@user]` — View a QC profile\n"
                 "`!profile_restrict` — Toggle profile privacy\n"
                 "`!debit` — Show outgoing transactions\n"
                 "`!credit` — Show incoming transactions\n"
                 "`!transaction [limit]` — Show all transactions"))
        elif val == "airdrop":
            e = discord.Embed(
                title="🎁 Airdrop",
                color=discord.Color.gold(),
                description=
                ("`!airdrop <amount> [unit] <duration> [public]` — Create an airdrop\n"
                 "`!join_airdrop <ID>` • `!airdrop_status` • `!airdrop_verify <ID>`"
                 ))
        elif val == "games":
            # Check if server has premium access
            guild_id = interaction.guild.id if interaction.guild else None
            is_premium = is_premium_server(guild_id) if guild_id else False

            if is_premium:
                e = discord.Embed(
                    title="🎮 Casino & Games - PREMIUM",
                    color=discord.Color.gold(),
                    description=
                    ("🎰 **Slots** — `!slots <amount>`\n"
                     "🎲 **Dice** — `!dice <amount> <target>`\n"
                     "🎯 **Keno** — `!keno`\n"
                     "💣 **Mines** — `!mines <amount> [bombs]`\n"
                     "🃏 **Blackjack** — `!blackjack <amount>`\n"
                     "🚀 **Limbo** — `!limbo <amount> <qc/lc/sol/ltc>`\n"
                     "Use `!games` to browse all games with rules and PF details."
                     ))
            else:
                e = discord.Embed(
                    title="🎮 Casino & Games - PREMIUM REQUIRED",
                    color=discord.Color.red(),
                    description=
                    ("🚫 **Premium Required** - All gambling games are locked\n"
                     f"💰 **Cost:** {PREMIUM_COST_QC} QC per server\n"
                     "🌟 **Unlock:** Use `!premium buy` to activate\n"
                     "🎰 **Games:** Slots, Dice, Keno, Mines, Blackjack, Limbo"
                     ))
        elif val == "lottery":
            e = discord.Embed(
                title="🎟️ Lottery",
                color=discord.Color.gold(),
                description=
                ("`!lottery [entry_cost] [duration]` • `!join` • `!lottery_status`"
                 ))
        elif val == "fun":
            e = discord.Embed(
                title="🎉 Fun",
                color=discord.Color.gold(),
                description=(
                    "`!help_fun` / `!fun` — Fun meters with occasional faucets"
                ))
        else:
            e = discord.Embed(
                title="📊 System",
                color=discord.Color.gold(),
                description=
                ("`!about` • `!bot_stats` (admin) • `!help <command>` for details"
                 ))
        await interaction.response.edit_message(embed=e, view=self.view)


@bot.command(name="help")
async def help_command(ctx, *, query: Optional[str] = None):
    """
    Show general help, or details for a specific command: !help <command>
    """
    # If user asked for a specific command, try to show focused help
    if query:
        cmd = bot.get_command(query.strip())
        if not cmd:
            # Try fuzzy match over available command names
            names = [c.qualified_name for c in bot.commands]
            try:
                import difflib
                suggestion = difflib.get_close_matches(query.strip(),
                                                       names,
                                                       n=1,
                                                       cutoff=0.6)
            except Exception:
                suggestion = []
            hint = f" Did you mean `!{suggestion[0]}`?" if suggestion else ""
            return await ctx.send(f"❌ Unknown command `{query}`.{hint}")

        title = f"ℹ️ Help — !{cmd.qualified_name}"
        usage = f"!{cmd.qualified_name} {cmd.signature}".rstrip()
        desc = (cmd.help or cmd.brief or "No description provided.").strip()
        aliases = ", ".join(cmd.aliases) if getattr(cmd, "aliases",
                                                    None) else "—"
        cog_name = getattr(getattr(cmd, "cog", None), "qualified_name", None)

        e = discord.Embed(title=title,
                          description=desc,
                          color=discord.Color.gold())
        e.add_field(name="Usage", value=f"`{usage}`", inline=False)
        e.add_field(name="Aliases", value=aliases or "—", inline=False)
        if cog_name:
            e.set_footer(text=f"Category: {cog_name}")

        # Post help in the same place the command was used
        await ctx.send(embed=e)
        return

    # General help menu (concise, curated to match available features)
    embed = discord.Embed(
        title="👑 Queen Bot — Command Guide",
        description=
        ("🎉 **Welcome to Quanta Coin (QC)** - The Ultimate Solana Experience! 🎉\n"
         "⚡ **Lightning-fast** SOL deposits, **provably-fair** games, and **epic** airdrops!\n"
         "💎 **Rate:** 1 QC = 0.001 SOL • **Network:** Solana Mainnet"),
        color=discord.Color.gold(),
    )
    embed.set_thumbnail(url="https://cryptologos.cc/logos/solana-sol-logo.png")
    embed.set_footer(
        text="🚀 Quanta Coin • Powered by Solana • Premium Features Available! ⚡"
    )

    embed.add_field(
        name="🚀 **Getting Started**",
        value=("🎯 `!quickstart` — **New user guide** (Essential reading!)\n"
               "📚 `!commands` — **Complete command list**\n"
               "📊 `!status` — **Bot status & performance**"),
        inline=False,
    )

    embed.add_field(
        name="💰 **Wallet & On‑Chain Magic**",
        value=
        ("💳 `!deposit` — **Get your SOL deposit address** (DM)\n"
         "💎 `!balance` — **Show QC balance & SOL equivalent**\n"
         "🚀 `!withdraw <amount> <address>` — **Withdraw QC → SOL on‑chain**\n"
         "🎁 `!tip @user <amount>` — **Send QC to another user**\n"
         "⚡ `!ctip <amount> <unit> <address>` — **Send SOL directly to wallet**\n"
         "🎯 `!ctip <amount> <unit> @user <nickname>` — **Send to user's saved address**\n"
         "💵 `!ctip $<amount> <address>` — **Send SOL directly (USD amount)**\n"
         "🎯 `!ctip $<amount> @user <nickname>` — **Send to user's saved address (USD)**\n"
         "🔍 `!txstatus <hash>` — **Check transaction status**\n"
         "⏱️ `!ratelimit` — **Check your rate limit status**\n"
         "🌟 `!premium buy` — **Buy premium for this server** (10 QC)\n"
         "✨ `!premium` — **Check premium status**\n"
         "💱 `!convert <amount> <QC|SOL>` — **Live QC/SOL to many fiats**\n"
         "👤 `!profile [@user]` — **View a QC profile**\n"
         "🔒 `!profile_restrict` — **Toggle profile privacy**\n"
         "📤 `!debit` — **Show outgoing transactions**\n"
         "📥 `!credit` — **Show incoming transactions**\n"
         "📋 `!transaction [limit]` — **Show all transactions**"),
        inline=False,
    )

    embed.add_field(
        name="🎁 **Airdrop System**",
        value=
        ("🎯 `!airdrop <amount> [unit] <duration> [public]` — **Create an epic airdrop**\n"
         "🚀 `!join_airdrop <ID>` • `!airdrop_status` • `!airdrop_verify <ID>`"
         ),
        inline=False,
    )

    # Check if server has premium access
    is_premium = is_premium_server(ctx.guild.id) if ctx.guild else False

    if is_premium:
        embed.add_field(
            name="🎮 **Casino & Games (Provably Fair) - PREMIUM UNLOCKED** 🎉",
            value=
            ("🎰 **Slots** — `!slots <amount>` - **Spin to win!**\n"
             "🎲 **Dice** — `!dice <amount> <target>` - **Roll the dice!**\n"
             "🎯 **Keno** — `!keno` - **Pick your numbers!**\n"
             "💣 **Mines** — `!mines <amount> [bombs]` - **Navigate the minefield!**\n"
             "🃏 **Blackjack** — `!blackjack <amount>` - **Beat the dealer!**\n"
             "🚀 **Limbo** — `!limbo <amount> <qc/lc/sol/ltc>` - **Go for the multiplier!**\n"
             "🎮 `!games` — **Browse the full games catalog**"),
            inline=False,
        )
    else:
        embed.add_field(
            name="🎮 **Casino & Games - PREMIUM REQUIRED** 🔒",
            value=
            ("🚫 **Premium Required** - All gambling games are locked\n"
             f"💰 **Cost:** {PREMIUM_COST_QC} QC per server\n"
             "🌟 **Unlock:** Use `!premium buy` to activate\n"
             "🎰 **Games:** Slots, Dice, Keno, Mines, Blackjack, Limbo\n"
             "💡 **Tip:** Premium unlocks **ALL** games for the entire server!"
             ),
            inline=False,
        )

    embed.add_field(
        name="🎟️ Lottery",
        value=(
            "`!lottery [entry_cost] [duration]` • `!join` • `!lottery_status`"
        ),
        inline=False,
    )

    embed.add_field(
        name="🎉 Fun",
        value=("`!help_fun` / `!fun` — Fun meters with occasional faucets"),
        inline=False,
    )

    embed.add_field(
        name="📊 System",
        value=
        ("`!about` • `!bot_stats` (admin) • `!help <command>` for details\n"
         "`!bug <message>` • `!feedback <message>` — Report issues or send feedback"
         ),
        inline=False,
    )

    # Show help with interactive menu
    await ctx.send(embed=embed, view=InfoMenu())


class AboutView(discord.ui.View):

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Quick Start", style=discord.ButtonStyle.primary)
    async def btn_quick(self, interaction: discord.Interaction,
                        button: discord.ui.Button):
        await interaction.response.edit_message(
            embed=_about_quickstart_embed(), view=self)

    @discord.ui.button(label="Features", style=discord.ButtonStyle.secondary)
    async def btn_features(self, interaction: discord.Interaction,
                           button: discord.ui.Button):
        await interaction.response.edit_message(embed=_about_features_embed(),
                                                view=self)

    @discord.ui.button(label="Contact", style=discord.ButtonStyle.success)
    async def btn_contact(self, interaction: discord.Interaction,
                          button: discord.ui.Button):
        e = discord.Embed(
            title="📨 Contact & Support",
            color=discord.Color.purple(),
            description=("• Use `/bug` or `/feedback` if available\n"
                         "• DM the server admins"))
        await interaction.response.edit_message(embed=e, view=self)


def _about_base_embed() -> discord.Embed:
    e = discord.Embed(
        title="👑 About Queen Bot",
        description=
        ("Queen Bot is the all‑in‑one wallet and casino companion for **Quanta Coin (QC)**."
         ),
        color=discord.Color.purple(),
    )
    e.set_footer(text="Welcome to Quanta Coin • Powered by Solana ⚡")
    return e


def _about_quickstart_embed() -> discord.Embed:
    e = _about_base_embed()
    e.title = "🚀 Quick Start"
    e.description = (
        "1) `!deposit` to get your SOL address\n"
        "2) Send SOL → QC is auto‑credited\n"
        "3) `!balance` to view QC and SOL equivalent\n"
        "4) Try games: `!games` or e.g. `!keno`, `!limbo 1`, `!dice 1 50`")
    return e


def _about_features_embed() -> discord.Embed:
    e = _about_base_embed()
    e.title = "🧰 Features"
    e.add_field(name="On‑Chain Wallet",
                value="Deposits, on‑chain withdrawals, tips, conversions",
                inline=False)
    e.add_field(
        name="Provably Fair Games",
        value="Keno, Limbo, Dice, Blackjack, Roulette, Slots, Wheel, Mines",
        inline=False)
    e.add_field(
        name="Airdrops & Lottery",
        value="Create/join airdrops; flexible lotteries with auto‑settlement",
        inline=False)
    return e


@bot.command(name="about")
async def about_cmd(ctx):
    # Check if server has premium access
    is_premium = is_premium_server(ctx.guild.id) if ctx.guild else False

    if is_premium:
        description = (
            "Queen Bot is the all‑in‑one wallet and casino companion for **Quanta Coin (QC)**.\n\n"
            "With Queen Bot you can:\n"
            "• Deposit SOL and receive QC automatically (1 QC = 0.001 SOL)\n"
            "• Check balances, tip friends, and withdraw SOL on‑chain\n"
            "• Play provably‑fair games (Keno, Limbo, Dice, Blackjack, Roulette, Slots, Wheel, Mines, TicTacToe)\n"
            "• Join flexible lotteries with auto‑settlement and DM notices\n"
            "• Enjoy fun meters that sometimes award small QC faucet bonuses")
        quick_start = (
            "1) `!deposit` to get your SOL address\n"
            "2) Send SOL → QC is auto‑credited\n"
            "3) `!balance` to view QC and SOL equivalent\n"
            "4) Try games: `!games` or e.g. `!keno`, `!limbo 1`, `!dice 1 50`")
    else:
        description = (
            "Queen Bot is the all‑in‑one wallet companion for **Quanta Coin (QC)**.\n\n"
            "With Queen Bot you can:\n"
            "• Deposit SOL and receive QC automatically (1 QC = 0.001 SOL)\n"
            "• Check balances, tip friends, and withdraw SOL on‑chain\n"
            "• Join flexible lotteries with auto‑settlement and DM notices\n"
            "• Enjoy fun meters that sometimes award small QC faucet bonuses\n"
            "• **Premium games available** - Use `!premium buy` to unlock!")
        quick_start = ("1) `!deposit` to get your SOL address\n"
                       "2) Send SOL → QC is auto‑credited\n"
                       "3) `!balance` to view QC and SOL equivalent\n"
                       "4) Unlock premium games: `!premium buy`")

    e = discord.Embed(title="👑 About Queen Bot",
                      description=description,
                      color=discord.Color.purple())
    e.add_field(name="Quick Start", value=quick_start, inline=False)
    e.add_field(
        name="Popular Commands",
        value=
        ("`!help` • `!convert <amount> <QC|SOL>` • `!tip @user <amount>` • `!ctip <amount> <unit> <address>` • `!ctip <amount> <unit> @user <nickname>` • `!ctip $<amount> <address>` • `!ctip $<amount> @user <nickname>`\n"
         "`!profile` • `!debit` • `!credit` • `!transaction` • `!lottery` • `!join` • `!lottery_status` • `!help_fun`\n"
         "`!bug <message>` • `!feedback <message>` — Report issues or send feedback\n"
         "`!quickstart` • `!commands` • `!status` — New user helpers"),
        inline=False)

    if not is_premium:
        e.add_field(
            name="🌟 **Premium Features Available**",
            value=f"💰 **Cost:** {PREMIUM_COST_QC} QC per server\n"
            "🎮 **Unlock:** All gambling games (Slots, Dice, Keno, Mines, Blackjack, Limbo)\n"
            "🚀 **Activate:** Use `!premium buy` to unlock premium features!",
            inline=False)

    e.set_footer(text="Welcome to Quanta Coin • Powered by Solana ⚡")
    await ctx.send(embed=e, view=AboutView())


# Admin: force-sync slash commands to a guild or globally
@bot.command(name="slash_sync")
@commands.is_owner()
async def slash_sync_cmd(ctx, guild_id: int = None):
    try:
        gid_env = os.getenv("SLASH_GUILD_ID")
        gid = guild_id or (int(gid_env) if gid_env else None)
        if gid:
            guild = discord.Object(id=int(gid))
            synced = await bot.tree.sync(guild=guild)
            names = ", ".join(c.name for c in synced) if synced else "<none>"
            await ctx.send(f"✅ Slash synced to guild {gid}: {names}")
        else:
            synced = await bot.tree.sync()
            names = ", ".join(c.name for c in synced) if synced else "<none>"
            await ctx.send(f"✅ Global slash sync complete: {names}")
    except Exception as e:
        await ctx.send(f"❌ Slash sync error: {e}")


@bot.event
async def on_guild_join(guild: discord.Guild):
    # Pick a channel the bot can speak in (system channel preferred)
    target = None
    try:
        if guild.system_channel and guild.system_channel.permissions_for(
                guild.me).send_messages:
            target = guild.system_channel
        else:
            for ch in guild.text_channels:
                if ch.permissions_for(guild.me).send_messages:
                    target = ch
                    break
    except Exception:
        target = None

    if target:
        try:
            e = discord.Embed(
                title=f"👑 Hello {guild.name} — I'm Queen Bot!",
                description=
                ("Thanks for inviting me! I manage **Quanta Coin (QC)** and provide wallet services.\n\n"
                 "• `!deposit` to get your SOL address (1 QC = 0.001 SOL)\n"
                 "• `!balance`, `!withdraw <amount> <address>`, `!tip @user <amount>`, `!ctip <amount> <unit> <address>`, `!ctip <amount> <unit> @user <nickname>`, `!ctip $<amount> <address>`, `!ctip $<amount> @user <nickname>`\n"
                 "• `!convert <amount> <QC|SOL>` for live fiat values\n"
                 "• `!debit`, `!credit`, `!transaction` for transaction history\n"
                 "• `!lottery` to start a lottery; `!join` to enter\n"
                 "• `!help_fun` for faucets via fun meters\n"
                 "• `!bug <message>` or `!feedback <message>` to report issues\n"
                 "• `!quickstart` for new user guide • `!commands` for all commands"
                 ),
                color=discord.Color.gold())

            e.add_field(
                name="🌟 **Premium Features Available**",
                value=f"💰 **Cost:** {PREMIUM_COST_QC} QC per server\n"
                "🎮 **Unlock:** All gambling games (Slots, Dice, Keno, Mines, Blackjack, Limbo)\n"
                "🚀 **Activate:** Use `!premium buy` to unlock premium features!",
                inline=False)

            e.set_footer(
                text=
                "Use !help to see everything • Premium features available for purchase! ⚡"
            )
            await target.send(embed=e)
        except Exception:
            pass


# ──────────────────────────────────────────────────────────────────────────────
# Commands – On-chain SOL
# ──────────────────────────────────────────────────────────────────────────────

from solana.rpc.async_api import AsyncClient
from solana.rpc.commitment import Commitment  # from solana-py, not solders
from solders.pubkey import Pubkey
from solders.system_program import transfer, TransferParams
from solders.message import MessageV0
from solders.transaction import VersionedTransaction

LAMPORTS_PER_SOL = 1_000_000_000


# ----------- DEPOSIT COMMAND -----------
@bot.command(name="sol_deposit",
             aliases=[
                 "deposit",
                 "depo",
                 "dep",
                 "Depo",
                 "Dep",
                 "Deposit",
             ])
async def sol_deposit_cmd(ctx):
    """
    Sends the user's deposit addresses for both SOL and LTC.
    If missing, creates them in DB, associated with their Discord ID.
    """
    try:
        sol_addr = await get_or_create_sol_account(ctx.author.id)
        ltc_addr = await get_or_create_ltc_account(ctx.author.id)

        # DM a rich embed with both addresses
        embed = discord.Embed(
            title="💰 Deposit Cryptocurrency",
            color=discord.Color.blurple(),
            description="Send SOL or LTC to your unique addresses below to receive QC or LC credits.",
        )

        # SOL deposit info
        embed.add_field(
            name="🟣 Solana (SOL) → QC",
            value=f"```{sol_addr}```\n1 QC = 0.001 SOL",
            inline=False
        )

        # LTC deposit info
        embed.add_field(
            name="🟠 Litecoin (LTC) → LC",
            value=f"```{ltc_addr}```\n1 LC = USD value of 1 QC",
            inline=False
        )

        embed.set_footer(
            text="Funds credit automatically after confirmations • Wait up to 5 min • Contact admin if issues persist"
        )

        try:
            await ctx.author.send(embed=embed)
        except Exception:
            # Fallback to plain text
            await ctx.author.send(
                f"📬 **Your Deposit Addresses:**\n\n"
                f"**SOL → QC:**\n`{sol_addr}`\n1 QC = 0.001 SOL\n\n"
                f"**LTC → LC:**\n`{ltc_addr}`\n1 LC = USD value of 1 QC\n\n"
                f"📞 Contact admin if deposits don't come through."
            )
        await ctx.send(
            f"📩 {ctx.author.mention}, I sent your deposit addresses in DM.")
    except Exception as e:
        await ctx.send(f"❌ Failed to get deposit addresses: {e}")


# ===== Enhanced Withdraw System (parsing $/QC/SOL, withdraw book, confirmations, logging) =====
import re
import time
import asyncio
from typing import Optional, Tuple
from decimal import Decimal
from solana.rpc.async_api import AsyncClient
from solana.rpc.commitment import Commitment
from solders.pubkey import Pubkey
from solders.system_program import transfer, TransferParams
from solders.message import MessageV0
from solders.transaction import VersionedTransaction

LAMPORTS_PER_SOL = 1_000_000_000
SYSTEM_PROGRAM_ID = "11111111111111111111111111111111"
TOKEN_PROGRAM_ID = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"


# Make sure database helpers are imported/available:
# wb_upsert, wb_get, wb_list, wb_delete, wlog_create, wlog_update_status

# ---------- Destination validation ----------
async def validate_sol_destination(rpc_url: str,
                                   dest_str: str) -> _TupleAlias[bool, str]:
    try:
        to_pubkey = Pubkey.from_string(dest_str.strip())
    except Exception:
        return False, "❌ Invalid destination address (not a base58 pubkey)."
    async with AsyncClient(rpc_url) as client:
        info = await client.get_account_info(to_pubkey)
        if info.value is None:
            # Unfunded system account is fine for native SOL transfers
            return True, ""
        if info.value.executable:
            return False, "❌ Destination is a program account."
        owner = str(info.value.owner)
        if owner == TOKEN_PROGRAM_ID:
            return False, ("❌ Destination is an SPL token account.\n"
                           "➡ Provide a native SOL deposit address.")
        if owner != SYSTEM_PROGRAM_ID:
            return False, "❌ Destination is not a standard SOL (system) wallet."
        return True, ""


# ---------- Amount parsing ----------
AMOUNT_RE = re.compile(
    r"""
    ^\s*
    (?P<symbol>\$)?\s*
    (?P<value>\d+(?:\.\d+)?)
    \s*(?P<unit>qc|lc|ltc|sol|\$)?\s*
    $
""", re.IGNORECASE | re.VERBOSE)


async def parse_withdraw_amount(
        amount_token: str,
        unit_token: Optional[str]) -> Tuple[float, float, Optional[float]]:
    """
    Returns (amount_qc, amount_sol, amount_usd_or_none).
    Accepts:
      - "$10", "10$", "$ 10", "10 $"
      - "10 qc", "10 lc", "10 sol", "10 ltc"
      - with unit_token overriding parsed unit when provided (e.g., '!withdraw 10 lc ...')
    Uses 1 QC = 0.001 SOL. For $ amounts, fetches live SOL-USD via fetch_sol_price.
    LC = QC in value (1:1). LTC converted via current prices.
    """
    raw = (amount_token or "").strip()
    unit = (unit_token or "").strip().lower() if unit_token else ""
    m = AMOUNT_RE.match(raw)
    if not m:
        # Try separated variants like "10" with unit passed separately
        if not unit:
            raise ValueError(
                "Invalid amount format. Examples: $10, 10$, 10 qc, 10 sol")
        try:
            val = float(raw)
        except Exception:
            raise ValueError("Invalid number.")
        parsed_unit = unit
        symbol = "$" if unit == "$" else ""
    else:
        symbol = "$" if (m.group("symbol") or "").strip() == "$" or (
            m.group("unit") or "").strip() == "$" else ""
        try:
            val = float(m.group("value"))
        except Exception:
            raise ValueError("Invalid number.")
        parsed_unit = (unit or (m.group("unit") or "")).lower()
        if parsed_unit == "ltc":
            parsed_unit = "lc"

    if val <= 0:
        raise ValueError("Amount must be positive.")

    if symbol == "$" or parsed_unit == "$":
        # USD -> SOL -> QC
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(
                total=15)) as session:
            prices = await fetch_sol_price(session, ["usd"])
        usd_per_sol = float(prices.get("usd") or 0.0)
        if usd_per_sol <= 0:
            raise RuntimeError("Live SOL price unavailable.")
        sol = val / usd_per_sol
        qc = sol / 0.001
        return float(qc), float(sol), float(val)

    if parsed_unit in ("qc", "quanta", "quantacoin"):
        qc = val
        sol = qc * 0.001
        return float(qc), float(sol), None

    # explicit LC
    if parsed_unit == "lc":
        qc = val  # LC = QC value
        sol = qc * 0.001
        return float(qc), float(sol), None

    # default to SOL if unit is 'sol' or empty and no $ symbol
    if parsed_unit in ("sol", ""):
        sol = val
        qc = sol / 0.001
        return float(qc), float(sol), None

    raise ValueError("Unsupported unit. Use $, QC, LC, or SOL.")


# ---------- Withdraw Book Commands ----------
@bot.group(name="withdraw_book", aliases=["wb"], invoke_without_command=True)
async def withdraw_book_group(ctx):
    await ctx.send(
        "Use: !withdraw_book add <nick> <sol_address> • !withdraw_book list • !withdraw_book del <nick>"
    )


@withdraw_book_group.command(name="add")
async def withdraw_book_add(ctx, nickname: str, sol_address: str):
    ok, err = await validate_sol_destination(RPC_URL, sol_address)
    if not ok:
        return await ctx.send(err)
    wb_upsert(ctx.author.id, nickname, sol_address)
    await ctx.send(f"✅ Saved {nickname} → `{sol_address}`")


@withdraw_book_group.command(name="list")
async def withdraw_book_list(ctx):
    rows = wb_list(ctx.author.id)
    if not rows:
        return await ctx.send(
            "No saved addresses. Add one with `!withdraw_book add <nick> <address>`"
        )
    lines = [f"• {n}: `{a}`" for n, a in rows]
    await ctx.send("Your withdraw book:\n" + "\n".join(lines))


@withdraw_book_group.command(name="del")
async def withdraw_book_del(ctx, nickname: str):
    if wb_delete(ctx.author.id, nickname):
        await ctx.send(f"🧹 Deleted `{nickname}` from your withdraw book.")
    else:
        await ctx.send(f"❌ No entry `{nickname}` found.")
# ---------- Confirmation UI ----------
class WithdrawConfirmView(discord.ui.View):

    def __init__(self, wid: int, timeout: float = 60):
        super().__init__(timeout=timeout)
        self.wid = wid

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction,
                      button: discord.ui.Button):
        # Execute the withdrawal that was staged in DB
        try:
            await interaction.response.defer(ephemeral=True)
        except Exception:
            pass
        # If manual lock enabled, block self-execution and notify
        if withdraw_manual_lock_get() and interaction.user.id != ADMIN_USER_ID:
            try:
                admin = await bot.fetch_user(ADMIN_USER_ID)
                await admin.send(
                    f"🔒 User attempted confirm while manual lock is enabled. ID: {self.wid}, User: {interaction.user} ({interaction.user.id})"
                )
            except Exception:
                pass
            return await interaction.followup.send(
                "🔒 Manual review is enabled. Please wait for admin verification.",
                ephemeral=True,
            )
        ok = await _execute_withdraw(self.wid, interaction.user.id,
                                     interaction)
        if ok:
            await interaction.followup.send("✅ Withdrawal sent.",
                                            ephemeral=True)
        else:
            try:
                w = wlog_get(int(self.wid))
                reason = w.get("error") if isinstance(w, dict) else None
            except Exception:
                reason = None
            await interaction.followup.send(
                "❌ Withdrawal failed." + (f" Reason: {reason}" if reason else ""),
                ephemeral=True)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.danger)
    async def cancel(self, interaction: discord.Interaction,
                     button: discord.ui.Button):
        wlog_update_status(self.wid, "cancelled")
        await interaction.response.send_message("❌ Withdrawal cancelled.",
                                                ephemeral=True)
        # Optionally disable buttons on original message
        try:
            msg = await interaction.channel.fetch_message(
                interaction.message.id)
            for c in self.children:
                c.disabled = True
            await msg.edit(view=self)
        except Exception:
            pass


# ---------- Core execution ----------
async def _execute_withdraw(wid: int, user_id: int, ctx_or_inter) -> bool:
    # Load log row
    row = get_conn().execute(
        "SELECT * FROM withdrawals WHERE id=? AND user_id=?",
        (wid, user_id)).fetchone()
    if not row or row["status"] not in ("pending", "confirmed"):
        return False

    # If manual lock is enabled, only admin can trigger execution via verification command
    if withdraw_manual_lock_get() and getattr(ctx_or_inter, "user", None):
        # Allow if the invoker is admin (used by verify/pending commands), block otherwise
        invoker_id = getattr(getattr(ctx_or_inter, "user", None), "id", None)
        if invoker_id != ADMIN_USER_ID:
            return False

    # Mark confirmed timestamp (if not already)
    try:
        wlog_update_status(wid, "confirmed", confirmed=int(time.time()))
    except Exception:
        pass

    amount_qc = float(row["amount_qc"])
    amount_sol = float(row["amount_sol"])
    dest_address = row["dest_address"]
    if not dest_address:
        return False

    # Balance check and convert to lamports
    u = fetch_user(user_id)
    if u["balance"] < amount_qc or amount_qc <= 0:
        wlog_update_status(wid, "failed", error="Insufficient QC balance")
        return False

    to_pubkey = None
    try:
        to_pubkey = Pubkey.from_string(dest_address)
    except Exception:
        wlog_update_status(wid, "failed", error="Invalid destination address")
        return False

    requested_lamports = int(amount_sol * LAMPORTS_PER_SOL)

    # Block Helius RPC
    _rpc_env = os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
    rpc_url = "https://api.mainnet-beta.solana.com" if "helius" in _rpc_env.lower() else _rpc_env
    async with AsyncClient(rpc_url) as client:
        # Destination rent requirement guard: ensure destination will be rent-exempt
        try:
            dest_info = await client.get_account_info(to_pubkey)
            rent_min_info = await client.get_minimum_balance_for_rent_exemption(0)
            dest_rent_min = int(rent_min_info.value or 0)
            dest_current = int(dest_info.value.lamports) if dest_info.value else 0
            need_for_dest = max(dest_rent_min - dest_current, 0)
            if requested_lamports < need_for_dest:
                needed_sol = need_for_dest / LAMPORTS_PER_SOL
                requested_sol = requested_lamports / LAMPORTS_PER_SOL
                wlog_update_status(
                    wid,
                    "failed",
                    error=(
                        f"Destination appears unfunded or rent-poor. It needs at least {needed_sol:.9f} SOL to initialize/be rent-exempt, "
                        f"but requested {requested_sol:.9f} SOL. Please withdraw ≥ {needed_sol:.9f} SOL or use an already-funded address."
                    ),
                )
                return False
        except Exception:
            pass

        # Build instruction for exact requested lamports
        ix = transfer(
            TransferParams(from_pubkey=_house.pubkey(),
                           to_pubkey=to_pubkey,
                           lamports=requested_lamports))
        latest = await client.get_latest_blockhash(
            commitment=Commitment("finalized"))
        blockhash = latest.value.blockhash

        # Compile once and estimate fee for this exact message
        msg = MessageV0.try_compile(payer=_house.pubkey(),
                                    instructions=[ix],
                                    address_lookup_table_accounts=[],
                                    recent_blockhash=blockhash)

        fee_info = await client.get_fee_for_message(msg)
        est_fee = int(fee_info.value or 5_000)
        # Net amount to recipient = requested minus fee; user pays exactly requested QC
        net_lamports = max(requested_lamports - est_fee, 0)

        # Ensure house can pay amount + fees and still keep rent-exempt minimum to avoid rent errors
        hb = await client.get_balance(_house.pubkey())
        house_bal = int(hb.value or 0)
        # Leave a conservative reserve: rent-exempt for 0 bytes and for typical nonce account size (~80 bytes)
        rent_min_0_info = await client.get_minimum_balance_for_rent_exemption(0)
        rent_min_0 = int(rent_min_0_info.value or 0)
        rent_min_80_info = await client.get_minimum_balance_for_rent_exemption(80)
        rent_min_80 = int(rent_min_80_info.value or 0)
        safety = 100_000  # 0.0001 SOL buffer
        reserve = max(rent_min_0, rent_min_80) + safety
        max_sendable = max(house_bal - est_fee - reserve, 0)
        # Total outflow equals requested amount (net + fee)
        required_total = net_lamports + est_fee
        if max_sendable <= 0:
            wlog_update_status(
                wid,
                "failed",
                error=(
                    "House wallet cannot cover fees + rent reserve. Please fund the house wallet."
                ),
                fee_lamports=est_fee,
                net_lamports=0,
            )
            return False
        if net_lamports + est_fee > max_sendable:
            # Not enough headroom for requested amount; ask user to lower amount or fund house
            requested_qc = requested_lamports / LAMPORTS_PER_SOL * 1000.0
            wlog_update_status(
                wid,
                "failed",
                error=(
                    f"House wallet insufficient right now to process {requested_qc:.3f} QC after fees. "
                    f"Please lower the amount or try again later."
                ),
                fee_lamports=est_fee,
                net_lamports=0,
            )
            return False

        # Sign and send (with one retry if rent-related)
        tx = VersionedTransaction(msg, [_house])

        # Send
        try:
            resp = await client.send_raw_transaction(bytes(tx))
            sig = str(resp.value)
        except Exception as e:
            # Retry once with a slightly reduced send amount if rent-related
            err_str = str(e)
            if ("InsufficientFundsForRent" in err_str
                    or "insufficient funds for rent" in err_str):
                # Reduce by at least the conservative reserve we used for house rent (excluding safety)
                reduce_extra = max(rent_min_80, 500_000)
                adj = max(net_lamports - reduce_extra, 0)
                if adj <= 0:
                    wlog_update_status(wid, "failed", error=str(e))
                    return False
                # Rebuild message with adjusted lamports
                ix2 = transfer(
                    TransferParams(from_pubkey=_house.pubkey(),
                                   to_pubkey=to_pubkey,
                                   lamports=adj))
                msg2 = MessageV0.try_compile(payer=_house.pubkey(),
                                             instructions=[ix2],
                                             address_lookup_table_accounts=[],
                                             recent_blockhash=blockhash)
                tx2 = VersionedTransaction(msg2, [_house])
                try:
                    resp2 = await client.send_raw_transaction(bytes(tx2))
                    sig = str(resp2.value)
                    net_lamports = adj  # reflect actual sent amount
                except Exception as e2:
                    wlog_update_status(wid, "failed", error=str(e2))
                    return False
            else:
                wlog_update_status(wid, "failed", error=str(e))
                return False

    # Deduct user QC only after successful chain send
    try:
        # Charge exactly what user requested (QC = requested SOL * 1000)
        update_balance(user_id, -amount_qc)
        update_stats(user_id, total_withdraw=amount_qc)
    except Exception:
        # Still mark sent; admin can adjust later if needed
        pass

    wlog_update_status(wid,
                       "sent",
                       signature=sig,
                       fee_lamports=est_fee,
                       net_lamports=net_lamports,
                       sent=int(time.time()))
    # Build unified "withdraw sent" embed
    try:
        sent_embed = discord.Embed(
            title="↗ Solana sent",
            color=discord.Color.gold(),
            description=
            "Your withdrawal has been sent. It may take a minute to be reflected on-chain.",
        )
        sent_embed.add_field(name="To address",
                             value=f"`{dest_address}`",
                             inline=False)
        actual_sent_sol = net_lamports / LAMPORTS_PER_SOL
        fee_sol = est_fee / LAMPORTS_PER_SOL
        fee_qc = (est_fee / 1_000_000_000) * 1000.0
        recv_qc = max(amount_qc - fee_qc, 0.0)
        sent_embed.add_field(
            name="Amount sent",
            value=f"{actual_sent_sol:.9f} SOL (≈ {recv_qc:.3f} QC received)",
            inline=True)
        sent_embed.add_field(
            name="Network fee",
            value=f"{fee_sol:.6f} SOL (≈ {fee_qc:.3f} QC)",
            inline=True)
        sent_embed.add_field(
            name="User charged",
            value=f"{amount_qc:.3f} QC",
            inline=False)
        sent_embed.add_field(
            name="Transaction ID",
            value=f"`{sig}`\nhttps://solscan.io/tx/{sig}?cluster=mainnet",
            inline=False)

        # DM user best-effort
    except Exception:
        # If embed creation fails, create a simple fallback
        sent_embed = discord.Embed(
            title="↗ Solana sent",
            color=discord.Color.gold(),
            description=
            f"Withdrawal sent: {amount_sol:.9f} SOL\nTransaction: {sig}")


# DM user best-effort
    try:
        if hasattr(ctx_or_inter, "author"):
            target = ctx_or_inter.author
        else:
            target = ctx_or_inter.user
        await target.send(embed=sent_embed)
    except Exception:
        pass

    # If this was a button confirmation, also try to edit the original confirmation message
    try:
        if isinstance(ctx_or_inter, discord.Interaction):
            # Replace components with none and update text
            await ctx_or_inter.message.edit(content="✅ Withdrawal successful.",
                                            embed=sent_embed,
                                            view=None)
    except Exception:
        pass

    return True

import asyncio
import io
import time
from typing import Optional

import discord
import pyotp
import qrcode

from database import (
    fetch_user,
    twofa_stage_secret,
    twofa_promote_staged_to_active,
    twofa_set_enabled,
    twofa_disable,
    twofa_get_active_secret,
    twofa_get_staged_secret,
    twofa_get_enabled,
    twofa_get_recent_counters,
    twofa_add_recent_counter,
    twofa_clear_recent_counters,
    wb_get,
    wb_upsert,
    wlog_create,
    wlog_get,
    wlog_list_by_status,
    withdraw_manual_lock_get,
    withdraw_manual_lock_set,
    create_safe_db_backup,
    wipe_user_balance,
    wipe_all_balances,
    get_game_wager_totals,
    set_special_title,
    badges_add,
    badges_add_many,
)


# ----- Admin: set special profile title -----
@bot.command(name="title_give")
async def title_give_cmd(ctx, member: discord.Member, *, title: str):
    if ctx.author.id != 806561257556541470:
        return await ctx.send("❌ You do not have permission to set titles.")
    title = (title or "").strip()
    if not title:
        return await ctx.send("❌ Provide a title text.")
    if len(title) > 32:
        return await ctx.send("❌ Title too long (max 32 chars).")
    try:
        set_special_title(member.id, title)
    except Exception as e:
        return await ctx.send(f"❌ Failed to set title: {e}")
    await ctx.send(f"✅ Set title for {member.mention} → `{title}`")


# -----------------------------
# 2FA config
# -----------------------------
DISABLE_COOLDOWN_SEC = 30  # optional: prevent rapid toggling
TOTP_VALID_WINDOW = 1  # verify within +/- 1 step
MAX_ATTEMPTS = 3  # how many tries per op
CODE_TIMEOUT = 45  # seconds to wait for user input
ISSUER_NAME = "YourBotWallet"  # shows in authenticator apps


# -----------------------------
# Utility: prompt for code (DM-first)
# -----------------------------
async def prompt_code_dm_first(bot, ctx, prompt: str) -> str:
    """Ask user for a 6-digit TOTP via DM; fallback to channel if DM fails."""

    def check_dm(m: discord.Message):
        return m.author.id == ctx.author.id and isinstance(
            m.channel, discord.DMChannel)

    def check_chan(m: discord.Message):
        return m.author.id == ctx.author.id and m.channel.id == ctx.channel.id

    # Try DM
    try:
        dm = await ctx.author.create_dm()
        await dm.send(
            f"{prompt}\n(Enter your 6-digit code. Expires in {CODE_TIMEOUT}s.)"
        )
        msg = await bot.wait_for("message",
                                 check=check_dm,
                                 timeout=CODE_TIMEOUT)
        return msg.content.strip()
    except Exception:
        # Fallback to channel with minimal leakage
        await ctx.send(
            f"🔐 {prompt} (Enter your 6-digit code. Expires in {CODE_TIMEOUT}s.)"
        )
        msg = await bot.wait_for("message",
                                 check=check_chan,
                                 timeout=CODE_TIMEOUT)
        return msg.content.strip()


def verify_totp_with_replay_guard(
        user_id: int, code: str,
        secret: str) -> tuple[bool, Optional[str], Optional[int]]:
    """
    Verify a TOTP code against secret with small window and replay guard.
    Returns: (ok, error_message, used_counter)
    On success, used_counter is the time-step counter to store for replay prevention.
    """
    if not code or not code.isdigit() or len(code) not in (6, 7, 8):
        return False, "Invalid code format.", None

    totp = pyotp.TOTP(secret)
    current_counter = int(time.time() // 30)
    recent = set(twofa_get_recent_counters(user_id))

    # Scan across the window and verify using fixed for_time to get the counter
    for drift in range(-TOTP_VALID_WINDOW, TOTP_VALID_WINDOW + 1):
        c = current_counter + drift
        if c in recent:
            # Code for this counter already used
            # Keep scanning other possible windows in case the user provided a code for a different step
            continue
        if totp.verify(code, for_time=(c * 30), valid_window=0):
            return True, None, c

    return False, "Incorrect 2FA code.", None


# -----------------------------
# Commands
# -----------------------------


@bot.command(name="generate", aliases=["gen"])
async def generate_2fa(ctx, arg: str = None):
    """
    !generate 2FA or !gen 2FA
    Stages a new TOTP secret. Does not change active 2FA until enabled.
    """
    if arg is None or arg.lower() != "2fa":
        return await ctx.send("❌ Usage: `!generate 2FA` or `!gen 2FA`")

    # Create staged secret
    staged = pyotp.random_base32()
    twofa_stage_secret(ctx.author.id, staged)

    # Build provisioning URI and QR
    uri = pyotp.TOTP(staged).provisioning_uri(name=str(ctx.author),
                                              issuer_name=ISSUER_NAME)
    qr = qrcode.make(uri)
    buf = io.BytesIO()
    qr.save(buf, format="PNG")
    buf.seek(0)

    # DM the user with QR and manual secret
    try:
        await ctx.author.send("🔐 Scan this QR with your authenticator app.",
                              file=discord.File(buf, "2fa.png"))
        await ctx.author.send(
            f"Manual secret: `{staged}`\nThen run: `!enable 2FA <code>` to activate."
        )
        await ctx.send("✅ 2FA setup info sent via DM.")
    except Exception:
        await ctx.send(
            "⚠️ Couldn't DM you. Please enable DMs and rerun `!generate 2FA`.")


@bot.command(name="enable")
async def enable_2fa(ctx, arg: str = None, code: Optional[str] = None):
    """
    !enable 2FA <code>
    Verifies code against staged secret and promotes it to active on success.
    """
    if arg is None or arg.lower() != "2fa":
        return await ctx.send("❌ Usage: `!enable 2FA <6-digit-code>`")

    staged = twofa_get_staged_secret(ctx.author.id)
    if not staged:
        return await ctx.send(
            "❌ No 2FA setup found. Run `!generate 2FA` first.")

    attempts = 0
    while attempts < MAX_ATTEMPTS:
        try:
            if not code:
                code = await prompt_code_dm_first(
                    bot, ctx,
                    "Enable 2FA — please enter your authenticator code.")
        except asyncio.TimeoutError:
            return await ctx.send("⏰ Timed out waiting for 2FA code.")

        ok, err, used_counter = verify_totp_with_replay_guard(
            ctx.author.id, code, staged)
        if ok and used_counter is not None:
            # Promote staged → active and enable
            twofa_promote_staged_to_active(ctx.author.id)
            twofa_set_enabled(ctx.author.id, True)
            # Clear replay cache because counter namespace changes with new secret
            twofa_clear_recent_counters(ctx.author.id)
            return await ctx.send("✅ 2FA enabled successfully.")
        attempts += 1
        if attempts < MAX_ATTEMPTS:
            await ctx.send(
                f"❌ {err} Try again ({MAX_ATTEMPTS - attempts} left).")
            code = None
        else:
            return await ctx.send(
                f"❌ {err} Attempts exceeded. Please try again later.")


@bot.command(name="disable")
async def disable_2fa(ctx, arg: str = None, code: Optional[str] = None):
    """
    !disable 2FA <code>
    Verifies code against ACTIVE secret and disables 2FA. Includes cooldown and replay guard.
    """
    if arg is None or arg.lower() != "2fa":
        return await ctx.send("❌ Usage: `!disable 2FA <6-digit-code>`")

    u = fetch_user(ctx.author.id)
    if not u["twofa_enabled"] or not u["twofa_active_secret"]:
        return await ctx.send("❌ 2FA is not enabled.")

    # Optional cooldown enforcement
    if u.get("twofa_last_disable_ts"):
        elapsed = time.time() - float(u["twofa_last_disable_ts"])
        if elapsed < DISABLE_COOLDOWN_SEC:
            return await ctx.send(
                f"⏳ Please wait {int(DISABLE_COOLDOWN_SEC - elapsed)}s before trying to disable again."
            )

    if u.get("twofa_enabled") and u.get("twofa_active_secret"):
        attempts = 0
        while attempts < MAX_ATTEMPTS:
            try:
                code = await prompt_code_dm_first(
                    bot, ctx,
                    "Disable 2FA — please enter your current authenticator code."
                )
            except asyncio.TimeoutError:
                return await ctx.send("⏰ Timed out waiting for 2FA code.")

            ok, err, used_counter = verify_totp_with_replay_guard(
                ctx.author.id, code, u["twofa_active_secret"])
            if ok and used_counter is not None:
                # Record used counter to block replay; then disable
                twofa_add_recent_counter(ctx.author.id, used_counter)
                twofa_disable(
                    ctx.author.id
                )  # keeps active_secret so user can re-enable quickly
                return await ctx.send("✅ 2FA has been disabled.")
            attempts += 1
            if attempts < MAX_ATTEMPTS:
                await ctx.send(
                    f"❌ {err} Try again ({MAX_ATTEMPTS - attempts} left).")
            else:
                return await ctx.send(f"❌ {err} Attempts exceeded. Aborting.")
# ---------- Withdraw command (parsing + book + confirmation) ----------
async def _withdraw_request(ctx,
                       amount: str,
                       unit_or_dest: Optional[str] = None,
                       maybe_nick_or_addr: Optional[str] = None):
    """
    Usage examples:
      !withdraw 5 lc <address>
      !withdraw 10 qc <address>
      !withdraw 0.1 sol <address>
      !withdraw 0.01 ltc <address>
      !withdraw 5 lc tip.cc
      !withdraw 3 sol binance
      !withdraw 100 qc tip.cc
    If a nickname is used and not found, bot will ask to save its address, then proceed.
    Requires active 2FA; prompts privately for code with attempts and anti-replay.
    """
    try:
        # --- 2FA gate: prompt only if user has 2FA enabled
        u = fetch_user(ctx.author.id)
        if u.get("twofa_enabled") and u.get("twofa_active_secret"):
            attempts = 0
            while attempts < MAX_ATTEMPTS:
                try:
                    code = await prompt_code_dm_first(
                        bot, ctx,
                        "Withdrawal verification — enter your 2FA code.")
                except asyncio.TimeoutError:
                    return await ctx.send("⏰ Timed out waiting for 2FA code.")

                ok, err, used_counter = verify_totp_with_replay_guard(
                    ctx.author.id, code, u["twofa_active_secret"])
                if ok and used_counter is not None:
                    twofa_add_recent_counter(ctx.author.id, used_counter)
                    break
                attempts += 1
                if attempts < MAX_ATTEMPTS:
                    await ctx.send(
                        f"❌ {err} Try again ({MAX_ATTEMPTS - attempts} left).")
                else:
                    return await ctx.send(
                        f"❌ {err} Attempts exceeded. Withdrawal cancelled.")

        # Parse amount and unit
        unit_token = None
        dest_token = None

        if unit_or_dest and unit_or_dest.lower() in {"qc", "lc", "sol", "ltc", "$"}:
            unit_token = unit_or_dest
            dest_token = (maybe_nick_or_addr or "").strip()
        else:
            # unit_or_dest is actually the destination (address or nickname)
            dest_token = (unit_or_dest or "").strip()

        amount_qc, amount_sol, amount_usd = await parse_withdraw_amount(
            amount, unit_token)

        # Handle LC/LTC withdraws separately (Litecoin network)
        if unit_token and unit_token.lower() in {"lc", "ltc"}:
            try:
                from litecoin_utils import LitecoinWallet, LitecoinRPC, fetch_ltc_price
            except Exception:
                return await ctx.send("❌ LTC support module unavailable.")

            ltc_address = dest_token
            if not LitecoinWallet.validate_address(ltc_address):
                return await ctx.send("❌ Invalid LTC address.")

            # For LC unit: QC == LC numerically
            amount_lc = float(amount_qc)

            # Balance check (LC)
            u = fetch_user(ctx.author.id)
            if float(u.get("lc_balance", 0.0)) < amount_lc or amount_lc <= 0:
                return await ctx.send("❌ Insufficient LC balance or invalid amount.")

            # Convert LC (QC value) -> USD -> LTC for on-chain send
            try:
                ltc_price = fetch_ltc_price()
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
                    prices = await fetch_sol_price(session, ["usd"])
                usd_per_sol = float(prices.get("usd") or 0.0)
                if not ltc_price or usd_per_sol <= 0:
                    raise RuntimeError("Price data unavailable")
                usd_value = amount_lc * 0.001 * usd_per_sol
                ltc_amount = float(usd_value) / float(ltc_price)
                ltc_amount = max(0.0, round(ltc_amount, 8))
                if ltc_amount <= 0:
                    raise RuntimeError("Calculated LTC amount is zero")
            except Exception:
                return await ctx.send("❌ Live price unavailable. Try again in a moment.")

            # Attempt on-chain send via proper transaction building
            rpc_url = os.getenv("LITECOIN_RPC_URL")
            tatum_api_key = os.getenv("TATUM_API_KEY")
            if not rpc_url or not tatum_api_key:
                return await ctx.send("❌ LTC RPC not configured. Contact admin.")

            # Get house wallet credentials from environment (validate raw first)
            house_wif_raw = os.getenv("LTC_HOUSE_PRIVATE_KEY")
            house_address_env = os.getenv("LTC_HOUSE_ADDRESS")
            if not house_wif_raw:
                return await ctx.send("❌ House LTC private key missing. Set LTC_HOUSE_PRIVATE_KEY.")

            try:
                from decimal import Decimal
                from litecoin_utils import (
                    get_balance_ltc,
                    normalize_wif,
                    derive_address_from_wif,
                    wif_variants_for_address,
    blockcypher_sweep_legacy_to_compressed,
                )
                # Pre-flight: ensure house has balance >= amount + rough fee
                house_wif = normalize_wif(house_wif_raw or "")
                if not house_wif:
                    return await ctx.send("❌ LTC house private key invalid format. Check env.")
                # Prefer deriving address from WIF if env address missing or mismatched
                # Pick the correct WIF variant (compressed/uncompressed) that matches the configured address.
                selected_wif, addr_u, addr_c = wif_variants_for_address(house_wif, house_address_env)
                if house_address_env:
                    env_addr = house_address_env.strip()
                    prefer_utxo = False
                    # If env points to legacy/uncompressed address, prefer UTXO route (fromAddress will fail)
                    if env_addr == addr_u:
                        prefer_utxo = True
                    if env_addr == addr_c and selected_wif is None:
                        return await ctx.send("❌ Provided house address implies compressed key, but conversion failed.")
                    house_address = env_addr
                    house_wif = selected_wif or house_wif
                else:
                    # Default to compressed form + address
                    house_address = addr_c or addr_u
                    house_wif = selected_wif or house_wif

                house_bal = get_balance_ltc(house_address)
                if house_bal is not None and house_bal < Decimal(str(ltc_amount)):
                    return await ctx.send("❌ LTC treasury lacks funds for this withdrawal. Please try later.")

                # One-time legacy -> compressed sweep if env has both addresses configured
                legacy_addr = os.getenv("LTC_HOUSE_LEGACY_ADDR")
                bc_token = os.getenv("BLOCKCYPHER_TOKEN")
                if legacy_addr and bc_token and house_address == (addr_c or house_address):
                    # Sweep all from legacy to compressed twin once
                    try:
                        txs = fetch_utxos = None
                    except Exception:
                        pass
                    sweep_tx = blockcypher_sweep_legacy_to_compressed(
                        token=bc_token,
                        from_wif_uncompressed_or_hex=house_wif_raw,
                        to_address=house_address,
                    )
                    if sweep_tx:
                        log.info("[MIGRATE] Swept legacy house to compressed (%s)", sweep_tx)

                ltc_rpc = LitecoinRPC(api_key=tatum_api_key, rpc_url=rpc_url)
                amount_dec = Decimal(str(ltc_amount))
                # Try standard fromAddress (requires 52-char compressed WIF)
                txid = None if ('prefer_utxo' in locals() and prefer_utxo) else LitecoinWallet.create_and_send_withdrawal(
                    rpc=ltc_rpc,
                    house_wif=house_wif,
                    house_address=house_address,
                    recipient_address=ltc_address,
                    amount_ltc=amount_dec
                )
                # If fromAddress fails due to 52-char requirement or legacy address, try UTXO route
                if not txid:
                    txid = LitecoinWallet.send_amount_via_utxo(
                        rpc=ltc_rpc,
                        from_wif=house_wif,
                        from_address=house_address,
                        to_address=ltc_address,
                        amount_ltc=amount_dec
                    )
                if not txid:
                    return await ctx.send(
                        "❌ LTC network send failed (no txid). I’ve enabled full error bubbling for the UTXO path; please retry once more to capture the specific cause."
                    )
            except Exception as e:
                log.error("LTC send failed for user %s: %s", ctx.author.id, e, exc_info=True)
                return await ctx.send(f"❌ LTC network send failed: {e}")

            # Deduct LC after successful send and log with txid
            from database import update_balance_by_currency, log_transaction
            try:
                update_balance_by_currency(ctx.author.id, "lc", -amount_lc)
            except Exception:
                return await ctx.send("❌ Deduction failed; no funds sent.")
            try:
                log_transaction(
                    user_id=ctx.author.id,
                    transaction_type="withdraw_lc",
                    amount_lc=float(amount_lc),
                    game_details={"ltc_address": ltc_address, "ltc_amount": ltc_amount, "txid": txid},
                )
            except Exception:
                pass

            exp_url = f"https://blockchair.com/litecoin/transaction/{txid}"
            e = discord.Embed(
                title="✅ Withdrawal Sent",
                description=(
                    f"• Deducted: `{amount_lc:.3f} LC`\n"
                    f"• Sent: `{ltc_amount:.8f} LTC`\n"
                    f"• To: `{ltc_address}`\n"
                    f"• TX: [`{txid[:16]}...`]({exp_url})"
                ),
                color=discord.Color.green(),
            )
            return await ctx.send(embed=e)

        # Resolve destination: nickname → address or direct address
        nickname_used = None
        dest_address = None

        if not dest_token:
            return await ctx.send(
                "❌ Please provide a destination address or a saved nickname (e.g., tip.cc, binance)."
            )

        # Try nickname first
        candidate = wb_get(ctx.author.id, dest_token)
        if candidate:
            nickname_used = dest_token.strip().lower()
            dest_address = candidate
        else:
            # If not a saved nickname, check if it's a pubkey; if not, treat as nickname and capture address
            try:
                _ = Pubkey.from_string(dest_token)
                dest_address = dest_token
            except Exception:
                await ctx.send(
                    f"🔎 No SOL address saved for `{dest_token}`. Please reply with the SOL address for `{dest_token}` within 60s to save it forever:"
                )

                def check(m: discord.Message):
                    return m.author.id == ctx.author.id and m.channel.id == ctx.channel.id

                try:
                    msg = await bot.wait_for("message",
                                             check=check,
                                             timeout=60)
                except asyncio.TimeoutError:
                    return await ctx.send("⏰ Timed out waiting for address.")

                addr_input = msg.content.strip()
                ok, err = await validate_sol_destination(RPC_URL, addr_input)
                if not ok:
                    return await ctx.send(err)
                wb_upsert(ctx.author.id, dest_token, addr_input)
                nickname_used = dest_token.strip().lower()
                dest_address = addr_input
                await ctx.send(f"✅ Saved `{nickname_used}` → `{dest_address}`")

        # Validate destination once more
        ok, err = await validate_sol_destination(RPC_URL, dest_address)
        if not ok:
            return await ctx.send(err)

        # Balance check
        if amount_qc <= 0:
            return await ctx.send("❌ Amount must be positive.")
        if u["balance"] < amount_qc:
            return await ctx.send(
                f"❌ Insufficient QC.\nBalance: {u['balance']:.3f} QC\nRequested: {amount_qc:.3f} QC"
            )

        # Stage a withdraw log as "pending"
        wid = wlog_create(
            ctx.author.id,
            amount_qc=amount_qc,
            amount_sol=amount_sol,
            amount_usd=amount_usd,
            dest_nickname=nickname_used,
            dest_address=dest_address,
            status="pending",
        )

        # Build confirmation embed
        usd_line = f"\n• ≈ ${amount_usd:,.2f}" if amount_usd is not None else ""
        confirm_embed = discord.Embed(
            title="Confirm Withdrawal",
            description=
            (f"• Amount: `{amount_qc:.3f} QC` ≈ `{amount_sol:.9f} SOL`{usd_line}\n"
             f"• Destination: `{dest_address}`" +
             (f"\n• Nick: `{nickname_used}`" if nickname_used else "")),
            color=discord.Color.blurple(),
        )
        confirm_embed.set_footer(
            text=f"ID: {wid} • QC will be deducted after send")

        # If manual lock is enabled, do NOT show confirm buttons. DM admin with request and notify user.
        if withdraw_manual_lock_get():
            try:
                admin = await bot.fetch_user(ADMIN_USER_ID)
                await admin.send(
                    f"🔒 Withdraw review requested\nID: {wid}\nUser: {ctx.author} ({ctx.author.id})\nAmount: {amount_qc:.3f} QC (~{amount_sol:.9f} SOL)\nDest: {dest_address}"
                )
            except Exception:
                pass
            await ctx.send(
                embed=confirm_embed,
                content=(
                    f"✅ Withdrawal request created with ID `{wid}`. "
                    f"Manual review is enabled. Please wait for admin verification."
                ),
            )
        else:
            view = WithdrawConfirmView(wid)
            await ctx.send(embed=confirm_embed, view=view)

    except Exception as e:
        await ctx.send(f"❌ {e}")


from datetime import datetime, timezone
import aiohttp
import discord

# 20 supported fiats (request these from your price source)
SUPPORTED_FIATS = [
    "usd",
    "eur",
    "gbp",
    "inr",
    "aud",
    "cad",
    "nzd",
    "sgd",
    "jpy",
    "krw",
    "chf",
    "hkd",
    "cny",
    "brl",
    "zar",
    "mxn",
    "try",
    "rub",
    "sek",
    "dkk",
]

# Symbols for display (fallback to code if not found)
FIAT_SYMBOLS = {
    "usd": "$",
    "eur": "€",
    "gbp": "£",
    "inr": "₹",
    "aud": "A$",
    "cad": "C$",
    "nzd": "NZ$",
    "sgd": "S$",
    "jpy": "¥",
    "krw": "₩",
    "chf": "CHF ",
    "hkd": "HK$",
    "cny": "¥",
    "brl": "R$",
    "zar": "R",
    "mxn": "MX$",
    "try": "₺",
    "rub": "₽",
    "sek": "kr",
    "dkk": "kr",
    # NPR is derived from INR below; symbol here for rendering:
    "npr": "रु",
}
# Choose an on-brand color for the embed
EMBED_COLOR = discord.Color.blue()


@bot.command(name="convert")
async def convert_cmd(ctx, amount: float, unit: str):
    """
    Convert QC or SOL to 20 real-world currencies using live SOL price.
    NPR is derived from INR by multiplier 1.6.
    Usage: !convert <amount> <QC|SOL>
    """
    unit_norm = unit.strip().upper()
    if amount <= 0 or unit_norm not in {"QC", "SOL"}:
        return await ctx.send(
            "❌ Usage: `!convert <amount> <QC|SOL>` (example: `!convert 25 QC`)"
        )

    # Convert input to SOL (1 QC = 0.001 SOL)
    sol_amount = amount * 0.001 if unit_norm == "QC" else amount

    # Fetch live prices (expects a mapping like {"usd": 123.45, "inr": 9999.0, ...})
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(
                total=15)) as session:
            prices = await fetch_sol_price(session, SUPPORTED_FIATS)
    except Exception as e:
        return await ctx.send(f"❌ Failed to fetch SOL price: {e}")

    if not prices:
        return await ctx.send("❌ Price lookup returned no data.")

    # Prepare values
    lines = []
    missing = []
    for fiat in SUPPORTED_FIATS:
        p = prices.get(fiat)
        if p is None:
            missing.append(fiat.upper())
            continue
        value = sol_amount * float(p)
        symbol = FIAT_SYMBOLS.get(fiat, "")
        lines.append((fiat.upper(), f"{symbol}{value:,.2f}"))

    # NPR derived from INR × 1.6
    inr_price = prices.get("inr")
    if inr_price is not None:
        inr_value = sol_amount * float(inr_price)
        npr_value = inr_value * 1.6
        lines.append(("NPR", f"{FIAT_SYMBOLS['npr']}{npr_value:,.2f}"))
    else:
        lines.append(("NPR", "Unavailable (INR missing)"))

    # Build a polished embed
    qc_equiv = sol_amount / 0.001
    title = f"🔁 Conversion for {amount:g} {unit_norm}"
    description = (
        f"• Equivalent: `{sol_amount:.6f} SOL` ≈ `{qc_equiv:.3f} QC`\n"
        "• Based on live SOL price")

    embed = discord.Embed(
        title=title,
        description=description,
        color=EMBED_COLOR,
        timestamp=datetime.now(timezone.utc),
    )
    embed.set_author(name="Currency Converter")
    embed.set_thumbnail(
        url="https://cryptologos.cc/logos/solana-sol-logo.png")  # optional

    # Format into 2 columns for readability
    half = (len(lines) + 1) // 2
    left_block = "\n".join(f"• {code}: {val}" for code, val in lines[:half])
    right_block = "\n".join(f"• {code}: {val}" for code, val in lines[half:])

    embed.add_field(name="Fiat Values (A)",
                    value=left_block or "—",
                    inline=True)
    embed.add_field(name="Fiat Values (B)",
                    value=right_block or "—",
                    inline=True)

    if missing:
        embed.add_field(name="Missing prices",
                        value=", ".join(missing),
                        inline=False)

    embed.set_footer(text="Rates fetched live • ")

    await ctx.send(embed=embed)


#======PREMIUM

#====ticker
# === !ticker — CoinGecko Pro v3.0.1 (pure-Python sparkline, robust) ==========
# Dependencies: aiohttp, pillow

# === !ticker — Coinlib.io (no charts, robust) =================================
from typing import Optional, Dict, Any

COINLIB_BASE = "https://coinlib.io/api/v1"
COINLIB_KEY = "3b02ee2f949b0228"  # your key

# Default and selectable quote currencies (Coinlib uses symbols like USD/EUR/INR)
DEFAULT_PREF = "USD"
SUPPORTED_PREFS = ["USD", "EUR", "INR"]

# ---------------- Shared HTTP session ----------------
_coinlib_session: Optional[aiohttp.ClientSession] = None


async def _get_session() -> aiohttp.ClientSession:
    global _coinlib_session
    if _coinlib_session is None or _coinlib_session.closed:
        _coinlib_session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=20),
            headers={
                "Accept": "application/json",
                "User-Agent": "QueenBot/1.0 (+discord.py)"
            })
    return _coinlib_session


async def _coinlib_get(path: str, params: Dict[str, Any]) -> Dict[str, Any]:
    sess = await _get_session()
    url = f"{COINLIB_BASE}{path}"
    q = {k: str(v) for k, v in params.items() if v is not None}
    async with sess.get(url, params=q) as resp:
        text = await resp.text()
        if resp.status >= 400:
            raise RuntimeError(f"Coinlib {resp.status}: {text[:200]}")
        try:
            return await resp.json()
        except Exception:
            return {}


# ---------------- Formatting helpers ----------------
def _fmt_money(v: str | float | int, pref: str) -> str:
    sym = {"USD": "$", "EUR": "€", "INR": "₹"}.get(pref.upper(), "")
    try:
        f = float(v)
    except Exception:
        return f"{sym}0.00"
    a = abs(f)
    if a >= 100_000: return f"{sym}{f:,.0f}"
    if a >= 1: return f"{sym}{f:,.2f}"
    if a >= 0.01: return f"{sym}{f:,.4f}"
    return f"{sym}{f:,.6f}"


def _pct(v: Union[str, float, int, None]) -> str:
    try:
        if v is None:
            return "—"
        f = float(v)
        return f"{f:+.2f}%"
    except Exception:
        return "—"


def _clean_symbol(s: str) -> str:
    return (s or "").strip().upper()


# ---------------- UI Views ----------------
class CLTickerView(discord.ui.View):

    def __init__(self, symbol: str, pref: str):
        super().__init__(timeout=None)
        self.symbol = symbol
        self.pref = pref
        self.add_item(CLPrefSelect(self))
        self.add_item(CLRefreshButton(self))


class CLPrefSelect(discord.ui.Select):

    def __init__(self, parent: CLTickerView):
        opts = [
            discord.SelectOption(label=p, value=p, default=(p == parent.pref))
            for p in SUPPORTED_PREFS
        ]
        super().__init__(placeholder="Currency",
                         min_values=1,
                         max_values=1,
                         options=opts)
        self._parent = parent

    async def callback(self, interaction: discord.Interaction):
        self._parent.pref = self.values[0]
        await _send_coinlib_ticker(interaction,
                                   self._parent.symbol,
                                   self._parent.pref,
                                   edit=True)


class CLRefreshButton(discord.ui.Button):

    def __init__(self, parent: CLTickerView):
        super().__init__(label="Refresh",
                         style=discord.ButtonStyle.primary,
                         emoji="🔄")
        self._parent = parent

    async def callback(self, interaction: discord.Interaction):
        await _send_coinlib_ticker(interaction,
                                   self._parent.symbol,
                                   self._parent.pref,
                                   edit=True)


# ---------------- Core sender ----------------
async def _send_coinlib_ticker(ctx_or_inter: commands.Context
                               | discord.Interaction,
                               symbol: str,
                               pref: str,
                               edit: bool = False):
    is_inter = isinstance(ctx_or_inter, discord.Interaction)
    try:
        sym = _clean_symbol(symbol)
        prf = (pref or DEFAULT_PREF).upper()

        data = await _coinlib_get(
            "/coin",
            {
                "key": COINLIB_KEY,
                "symbol":
                sym,  # single symbol; Coinlib can accept comma list but we use one
                "pref": prf
            })

        if "error" in data:
            msg = f"❌ Coinlib error: {data.get('error')}"
            if is_inter:
                if not ctx_or_inter.response.is_done():
                    return await ctx_or_inter.response.send_message(
                        msg, ephemeral=True)
                return await ctx_or_inter.followup.send(msg, ephemeral=True)
            return await ctx_or_inter.send(msg)

        # Normalize: /coin returns either a single object or {"coins":[...]}
        coin = None
        if isinstance(data, dict) and data.get("symbol"):
            coin = data
        elif isinstance(data, dict) and isinstance(data.get("coins"),
                                                   list) and data["coins"]:
            coin = data["coins"][0]

        if not coin:
            msg = f"❌ Symbol not found on Coinlib: {sym}"
            if is_inter:
                if not ctx_or_inter.response.is_done():
                    return await ctx_or_inter.response.send_message(
                        msg, ephemeral=True)
                return await ctx_or_inter.followup.send(msg, ephemeral=True)
            return await ctx_or_inter.send(msg)

        # Fields (decimals are strings)
        name = coin.get("name") or sym
        show = coin.get("show_symbol") or sym
        rank = coin.get("rank", "—")
        price = coin.get("price", "0")
        mcap = coin.get("market_cap") or coin.get("marketcap") or coin.get(
            "market_capitalization")
        vol = coin.get("total_volume_24h") or coin.get(
            "volume_24h") or coin.get("volume")
        low = coin.get("low_24h")
        high = coin.get("high_24h")
        d1h = coin.get("delta_1h")
        d24h = coin.get("delta_24h")
        d7d = coin.get("delta_7d")
        d30d = coin.get("delta_30d")
        remaining = data.get("remaining") or coin.get("remaining")

        e = discord.Embed(
            title=f"{name} ({show}) • {prf}",
            description=f"Price: {_fmt_money(price, prf)}",
            color=discord.Color.blurple(),
            timestamp=datetime.now(timezone.utc),
        )
        e.add_field(
            name="Change",
            value=
            f"• 1h {_pct(d1h)}  • 24h {_pct(d24h)}  • 7d {_pct(d7d)}  • 30d {_pct(d30d)}",
            inline=False)
        if rank not in (None, "—"):
            e.add_field(name="Rank", value=str(rank), inline=True)
        if mcap is not None:
            e.add_field(name="Market Cap",
                        value=_fmt_money(mcap, prf),
                        inline=True)
        if vol is not None:
            e.add_field(name="24h Volume",
                        value=_fmt_money(vol, prf),
                        inline=True)
        if low is not None and high is not None:
            e.add_field(
                name="24h Low / High",
                value=f"{_fmt_money(low, prf)} / {_fmt_money(high, prf)}",
                inline=False)

        footer = f"Coinlib • Remaining quota: {remaining}" if remaining is not None else "Coinlib"
        e.set_footer(text=footer)

        view = CLTickerView(sym, prf)

        if is_inter:
            if edit:
                if not ctx_or_inter.response.is_done():
                    await ctx_or_inter.response.edit_message(embed=e,
                                                             view=view)
                else:
                    await ctx_or_inter.edit_original_response(embed=e,
                                                              view=view)
            else:
                await ctx_or_inter.response.send_message(embed=e, view=view)
        else:
            await ctx_or_inter.send(embed=e, view=view)

    except asyncio.TimeoutError:
        msg = "⏱️ Coinlib timed out. Please try again."
        if is_inter:
            if not ctx_or_inter.response.is_done():
                await ctx_or_inter.response.send_message(msg, ephemeral=True)
            else:
                await ctx_or_inter.followup.send(msg, ephemeral=True)
        else:
            await ctx_or_inter.send(msg)
    except Exception as e:
        msg = f"❌ {e}"
        if is_inter:
            if not ctx_or_inter.response.is_done():
                await ctx_or_inter.response.send_message(msg, ephemeral=True)
            else:
                await ctx_or_inter.followup.send(msg, ephemeral=True)
        else:
            await ctx_or_inter.send(msg)


# ---------------- Public command ----------------
@bot.command(name="ticker")
async def ticker_cmd(ctx: commands.Context, *, symbol: str):
    """
    Live price and stats from Coinlib (no charts).
    Usage:
      !ticker BTC
      !ticker eth
      !ticker pepe
    Default currency: USD. Use the menu to switch.
    """
    await _send_coinlib_ticker(ctx, symbol, DEFAULT_PREF, edit=False)


# ---------------- Optional cleanup ----------------
async def _close_coinlib_session():
    global _coinlib_session
    try:
        if _coinlib_session and not _coinlib_session.closed:
            await _coinlib_session.close()
    except Exception:
        pass


# Admin-only compensate command
@bot.command(name="compensate")
async def compensate_cmd(ctx, target_user: discord.Member = None, amount: float = 0, currency: str = "QC"):
    """
    Admin-only command to compensate users with QC/LC or SOL/LTC equivalent.
    Usage: !compensate @username <amount> <QC/LC/SOL/LTC>
    """
    # Check if user is the specific admin
    if ctx.author.id != 806561257556541470:
        await ctx.send("❌ This command is restricted to admin only.")
        return

    if not target_user or amount <= 0 or currency.upper() not in ["QC", "LC", "SOL", "LTC"]:
        await ctx.send("❌ Usage: `!compensate @username <amount> <QC/LC/SOL/LTC>`")
        return

    try:
        currency = currency.upper()

        # Convert and handle different currencies
        if currency == "SOL":
            qc_amount = amount * 1000
            display_amount = f"{amount} SOL ({qc_amount} QC)"
            # Add to QC balance
            if deposit(target_user.id, qc_amount):
                success = True
            else:
                success = False
        elif currency == "LTC":
            # Get LTC price for conversion
            from litecoin_utils import fetch_ltc_price
            ltc_price = fetch_ltc_price()
            if not ltc_price:
                await ctx.send("❌ Unable to fetch LTC price. Try again later.")
                return
            # Get SOL price for QC/LC parity  
            async with aiohttp.ClientSession() as session:
                prices = await fetch_sol_price(session, ["usd"])
                sol_price = float(prices.get("usd", 0))
            if not sol_price:
                await ctx.send("❌ Unable to fetch SOL price. Try again later.")
                return
            # Calculate LC equivalent
            usd_value = amount * float(ltc_price)
            qc_usd_value = 0.001 * sol_price  # 1 QC = 0.001 SOL
            lc_amount = usd_value / qc_usd_value
            display_amount = f"{amount} LTC ({lc_amount:.3f} LC)"
            # Add to LC balance
            update_lc_balance(target_user.id, lc_amount)
            success = True
        elif currency == "LC":
            display_amount = f"{amount} LC"
            # Add to LC balance
            update_lc_balance(target_user.id, amount)
            success = True
        else:  # QC
            qc_amount = amount
            display_amount = f"{qc_amount} QC"
            # Add to QC balance
            if deposit(target_user.id, qc_amount):
                success = True
            else:
                success = False

        if success:
            # Log the compensation (match log_transaction signature)
            from database import log_transaction
            if currency in ["QC", "SOL"]:
                log_transaction(
                    user_id=target_user.id,
                    transaction_type="compensation",
                    amount_qc=float(qc_amount) if currency in ["QC", "SOL"] else 0,
                    amount_sol=float(qc_amount) / 1000.0 if currency in ["QC", "SOL"] else 0,
                    amount_lc=0,
                    amount_usd=None,
                    game_name=None,
                    game_details=None,
                    recipient_id=None,
                    sender_id=ctx.author.id,
                    reference_id=None,
                )
            else:  # LC or LTC
                log_transaction(
                    user_id=target_user.id,
                    transaction_type="compensation",
                    amount_qc=0,
                    amount_sol=0,
                    amount_lc=float(lc_amount if currency == "LTC" else amount),
                    amount_usd=None,
                    game_name=None,
                    game_details=None,
                    recipient_id=None,
                    sender_id=ctx.author.id,
                    reference_id=None,
                )

            # Send confirmation to admin
            await ctx.send(f"✅ Successfully compensated {target_user.mention} with {display_amount}")

            # Send notification to the user
            try:
                await target_user.send(f"🎁 You have been compensated with {display_amount} by an admin!")
            except:
                pass  # User might have DMs disabled
        else:
            await ctx.send("❌ Failed to process compensation.")

    except Exception as e:
        await ctx.send(f"❌ Error processing compensation: {e}")


# Optional owner-only shutdown command:
@bot.command(name="shutdown")
@commands.is_owner()
async def shutdown_cmd(ctx):
    await ctx.reply("Shutting down…")
    await _close_coinlib_session()
    await bot.close()
# ===========================end of ticker

# ======= AGGRESSIVE 2s SWEEPER (house drain) =======
import asyncio
import time
from typing import Dict
from solders.pubkey import Pubkey
from solders.system_program import transfer, TransferParams
from solders.message import MessageV0
from solders.transaction import VersionedTransaction
from solana.rpc.async_api import AsyncClient
from solana.rpc.commitment import Commitment

LAMPORTS_PER_SOL = 1_000_000_000

# Per-address backoff memory to avoid spamming failing accounts
_sweep_backoff: Dict[str,
                     float] = {}  # addr -> next_allowed_time (epoch seconds)
_sweep_errors: Dict[str, int] = {}  # addr -> consecutive error count
# Tuning knobs
SWEEP_INTERVAL_SEC = 60  # run cycle every 60s
MIN_BALANCE_LAMPORTS = 2_000  # skip if <= this (avoid pointless dust)
BASE_FEE_BUFFER = 20_000  # extra safety margin atop est fee
MAX_BACKOFF_SEC = 120  # cap backoff to 2 minutes
MAX_PARALLEL_SENDS = 8  # throttle concurrency so you don't rate-limit


async def _drain_one(client: AsyncClient, addr: str) -> bool:
    """
    Drain an individual user deposit address into the house wallet,
    leaving the rent-exempt minimum + estimated fee + safety buffer.
    Returns True on success, False on failure.
    """
    try:
        from_pub = Pubkey.from_string(addr)
    except Exception:
        return False

    # Backoff gate
    now = time.time()
    nxt = _sweep_backoff.get(addr, 0)
    if now < nxt:
        return False

    try:
        # 1) Live balance
        bal_resp = await client.get_balance(from_pub)
        lamports = int(bal_resp.value or 0)
        if lamports <= MIN_BALANCE_LAMPORTS:
            return False

        # 1.5) DO NOT credit here; only signature-based scanner credits deposits.
        #      Update live SOL snapshot best-effort to reflect current balance.
        try:
            with _transaction() as cur:
                cur.execute(
                    "UPDATE users SET sol_balance=?, sol_lamports_snapshot=? WHERE sol_address=?",
                    (lamports / LAMPORTS_PER_SOL, lamports, addr),
                )
        except Exception:
            pass

        # 2) Rent-exempt minimum for a zero-data system account
        rent_info = await client.get_minimum_balance_for_rent_exemption(0)
        rent_min = int(rent_info.value or 0)

        # 3) Build dummy message to estimate fee for a near-max transfer
        #    Provisional amount: everything except rent+buffer
        provisional = max(lamports - (rent_min + BASE_FEE_BUFFER), 0)
        if provisional == 0:
            return False

        ix_dummy = transfer(
            TransferParams(from_pubkey=from_pub,
                           to_pubkey=_house.pubkey(),
                           lamports=provisional))
        latest = await client.get_latest_blockhash(
            commitment=Commitment("finalized"))
        recent_blockhash = latest.value.blockhash

        msg_dummy = MessageV0.try_compile(payer=from_pub,
                                          instructions=[ix_dummy],
                                          address_lookup_table_accounts=[],
                                          recent_blockhash=recent_blockhash)

        # 4) Fee estimate
        fee_info = await client.get_fee_for_message(msg_dummy)
        est_fee = int(fee_info.value or 5_000)
        safety = BASE_FEE_BUFFER

        # 5) Final sendable = balance - (rent_min + est_fee + safety)
        send_lamports = lamports - (rent_min + est_fee + safety)
        if send_lamports <= 0:
            # Not enough headroom after reserving rent and fees
            return False

        # 6) Load signer (base58-encoded 64-byte keypair) and build final tx
        row = get_conn().execute(
            "SELECT sol_secret, user_id FROM users WHERE sol_address=?",
            (addr, )).fetchone()
        if not row or not row["sol_secret"]:
            return False

        user_kp = Keypair.from_base58_string(row["sol_secret"]) 

        ix = transfer(
            TransferParams(from_pubkey=user_kp.pubkey(),
                           to_pubkey=_house.pubkey(),
                           lamports=send_lamports))

        latest2 = await client.get_latest_blockhash(
            commitment=Commitment("finalized"))
        blockhash2 = latest2.value.blockhash

        msg = MessageV0.try_compile(payer=user_kp.pubkey(),
                                    instructions=[ix],
                                    address_lookup_table_accounts=[],
                                    recent_blockhash=blockhash2)
        tx = VersionedTransaction(msg, [user_kp])

        # 7) Send
        sig = (await client.send_raw_transaction(bytes(tx))).value
        log.debug("Swept %.9f SOL from %s to house (sig %s)",
                 send_lamports / LAMPORTS_PER_SOL, addr, sig)

        # 8) Snapshot on-chain balance after sweep (leave rent_min etc.)
        try:
            post_bal_resp = await client.get_balance(from_pub)
            post_lamports = int(post_bal_resp.value or 0)
            post_sol = post_lamports / LAMPORTS_PER_SOL
            with _transaction() as cur:
                cur.execute(
                    "UPDATE users SET sol_balance=?, sol_lamports_snapshot=? WHERE sol_address=?",
                    (post_sol, post_lamports, addr))
        except Exception as e:
            log.warning("Post-sweep DB update failed for %s: %s", addr, e)

        # Reset backoff
        _sweep_errors.pop(addr, None)
        _sweep_backoff.pop(addr, None)
        return True

    except Exception as e:
        # Exponential backoff on failure
        cnt = _sweep_errors.get(addr, 0) + 1
        _sweep_errors[addr] = cnt
        backoff = min((2**min(cnt, 6)),
                      MAX_BACKOFF_SEC)  # 2,4,8,16,32,64 capped
        _sweep_backoff[addr] = time.time() + backoff
        log.debug("Sweep fail (%s) err=%s; backoff %ss", addr, e, backoff)
        return False


async def aggressive_sweeper_loop():
    """
    Every 2s:
      - Find all user deposit addresses with non-null secrets
      - For each, try to drain to house
      - Concurrency-limited with simple semaphore
    Safe to run alongside your poll_deposits; it will pick up funds quickly.
    """
    await bot.wait_until_ready()
    LOOP_NAME = "SOL Sweeper"
    ensure_users_columns_now()
    sem = asyncio.Semaphore(MAX_PARALLEL_SENDS)

    while not bot.is_closed():
        monitor.loop_start(LOOP_NAME)
        try:
            rows = get_conn().execute(
                "SELECT sol_address FROM users WHERE sol_address IS NOT NULL AND sol_secret IS NOT NULL"
            ).fetchall()
            addrs = [
                str(r["sol_address"]) for r in rows if r and r["sol_address"]
            ]

            if not addrs:
                await asyncio.sleep(SWEEP_INTERVAL_SEC)
                continue

            # Block Helius RPC
            _rpc_env = os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
            rpc_url = "https://api.mainnet-beta.solana.com" if "helius" in _rpc_env.lower() else _rpc_env
            async with AsyncClient(rpc_url) as client:
                # Run sweeps with concurrency control
                async def run_one(a):
                    async with sem:
                        await _drain_one(client, a)

                await asyncio.gather(*(run_one(a) for a in addrs))

        except Exception as e:
            error_str = str(e).split('\n')[0][:100] # Get concise error message
            monitor.loop_error(LOOP_NAME, error_str)
            log.error(f"Critical error in {LOOP_NAME}: {e}", exc_info=True) # Log the full error once
        finally:
            monitor.loop_success(LOOP_NAME)
            await asyncio.sleep(SWEEP_INTERVAL_SEC)


# Start the loop in on_ready (add this line if not already present)
# bot.loop.create_task(aggressive_sweeper_loop())

import sqlite3
import time
from datetime import datetime, timezone, timedelta
from typing import List
import discord

try:
    import psutil
except Exception:
    psutil = None

if not hasattr(__builtins__, "_bot_start_time"):
    __builtins__._bot_start_time = time.time()


def _humanize_seconds(seconds: int) -> str:
    if seconds < 0:
        seconds = 0
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    parts = []
    if d: parts.append(f"{d}d")
    if h: parts.append(f"{h}h")
    if m: parts.append(f"{m}m")
    parts.append(f"{s}s")
    return " ".join(parts)


def _gini(values: List[float]) -> float:
    n = len(values)
    if n == 0:
        return 0.0
    vals = sorted(v for v in values if v >= 0.0)
    if not vals:
        return 0.0
    total = sum(vals)
    if total <= 0:
        return 0.0
    cum = 0.0
    cum_sum = 0.0
    for i, v in enumerate(vals, 1):
        cum += v
        cum_sum += cum
    return max(0.0, min(1.0, 1.0 + 1.0 / n - 2.0 * (cum_sum / (n * total))))


def _fetch_pragma_scalar(conn: sqlite3.Connection, name: str):
    try:
        row = conn.execute(f"PRAGMA {name}").fetchone()
        if row is None:
            return "?"
        return row[0]
    except Exception:
        return "?"
@bot.command(name="bot_stats")
async def bot_stats_cmd(ctx):
    if ctx.author.id != 806561257556541470:
        return await ctx.send(
            "❌ You do not have permission to use this command.")

    conn = get_conn()

    # Core aggregates
    bot_row = fetch_user(bot.user.id)
    bot_balance = float(bot_row["balance"])
    bot_lc_balance = float(bot_row.get("lc_balance", 0.0))

    row = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()
    total_users = int(row["c"] if row and row["c"] is not None else 0)

    row = conn.execute("SELECT SUM(balance) AS s FROM users").fetchone()
    total_qc_circ = float(row["s"] if row and row["s"] is not None else 0.0)

    row = conn.execute("SELECT SUM(lc_balance) AS s FROM users").fetchone()
    total_lc_circ = float(row["s"] if row and row["s"] is not None else 0.0)

    totals = conn.execute(
        "SELECT SUM(total_depo) AS depo, SUM(total_withdraw) AS withd FROM users"
    ).fetchone()
    total_depo = float(
        totals["depo"] if totals and totals["depo"] is not None else 0.0)
    total_withdraw = float(
        totals["withd"] if totals and totals["withd"] is not None else 0.0)

    # Users (excluding bot)
    row = conn.execute(
        "SELECT AVG(balance) AS avg_bal FROM users WHERE user_id != ?",
        (bot.user.id, )).fetchone()
    avg_user_balance = float(
        row["avg_bal"] if row and row["avg_bal"] is not None else 0.0)

    # Median (excluding bot)
    try:
        rows = conn.execute(
            "SELECT balance FROM users WHERE user_id != ? ORDER BY balance",
            (bot.user.id, )).fetchall()
        balances = [float(r["balance"]) for r in rows]
        n = len(balances)
        if n == 0:
            median_balance = 0.0
        elif n % 2 == 1:
            median_balance = balances[n // 2]
        else:
            median_balance = (balances[n // 2 - 1] + balances[n // 2]) / 2.0
    except Exception:
        balances = []
        median_balance = 0.0

    row = conn.execute(
        "SELECT COUNT(*) AS c FROM users WHERE user_id != ? AND balance > 0",
        (bot.user.id, )).fetchone()
    nonzero_users = int(row["c"] if row and row["c"] is not None else 0)

    # Gini and concentration metrics (exclude bot)
    if not balances:
        try:
            bal_rows = conn.execute(
                "SELECT balance FROM users WHERE user_id != ?",
                (bot.user.id, )).fetchall()
            balances = [float(r["balance"]) for r in bal_rows]
        except Exception:
            balances = []
    gini = _gini([b for b in balances if b > 0])

    try:
        top_rows = conn.execute(
            "SELECT user_id, balance FROM users WHERE user_id != ? ORDER BY balance DESC LIMIT 10",
            (bot.user.id, )).fetchall()
    except Exception:
        top_rows = []

    top10_conc = 0.0
    largest_share_pct = 0.0
    if total_qc_circ > 0 and top_rows:
        top_sum = sum(float(r["balance"]) for r in top_rows)
        top10_conc = (top_sum / total_qc_circ) * 100.0
        largest_share_pct = (float(top_rows[0]["balance"]) /
                             total_qc_circ) * 100.0

    # Net P/L totals and wagering
    pl_totals = conn.execute(
        "SELECT SUM(net_profit_loss) AS pl_sum, SUM(total_wagered) AS wager_sum FROM users"
    ).fetchone()
    net_pl_sum = float(pl_totals["pl_sum"] if pl_totals
                       and pl_totals["pl_sum"] is not None else 0.0)
    total_wagered = float(pl_totals["wager_sum"] if pl_totals
                          and pl_totals["wager_sum"] is not None else 0.0)

    # SOL tracking — always show section; add robust recent list
    row = conn.execute(
        "SELECT SUM(total_sol_deposited) AS sol_sum FROM users").fetchone()
    try:
        total_sol_deposited = float(
            row["sol_sum"]) if row and row["sol_sum"] is not None else 0.0
    except Exception:
        total_sol_deposited = 0.0

    last_dep = conn.execute("""
        SELECT user_id, last_deposit_at, last_deposit_signature
        FROM users
        WHERE last_deposit_at IS NOT NULL
        ORDER BY last_deposit_at DESC
        LIMIT 1
    """).fetchone()

    # Also fetch a small recent list to prove activity
    recent_rows = conn.execute("""
        SELECT user_id, last_deposit_at
        FROM users
        WHERE last_deposit_at IS NOT NULL
        ORDER BY last_deposit_at DESC
        LIMIT 3
    """).fetchall()

    # Rewards stats
    try:
        today = datetime.utcnow().date().isoformat()
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM user_rewards WHERE last_reward = ?",
            (today, )).fetchone()
        rewards_today = int(row["c"] if row and row["c"] is not None else 0)
    except Exception:
        rewards_today = 0

    # Lottery stats
    try:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM lottery WHERE status='active'"
        ).fetchone()
        lot_active = int(row["c"] if row and row["c"] is not None else 0)
        row = conn.execute("SELECT SUM(pot) AS s FROM lottery").fetchone()
        lot_pot_total = float(
            row["s"] if row and row["s"] is not None else 0.0)
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM lottery_entries").fetchone()
        lot_entries = int(row["c"] if row and row["c"] is not None else 0)
        last_winner_row = conn.execute(
            "SELECT winner_id, pot FROM lottery WHERE winner_id IS NOT NULL ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if last_winner_row:
            last_winner = int(last_winner_row["winner_id"])
            last_winner_pot = float(last_winner_row["pot"] or 0.0)
            last_winner_str = f"<@{last_winner}> won `{last_winner_pot:,.3f} QC`"
        else:
            last_winner_str = "—"
    except Exception:
        lot_active = 0
        lot_pot_total = 0.0
        lot_entries = 0
        last_winner_str = "—"

    # Derived metrics
    user_circ = float(total_qc_circ) - bot_balance
    bot_share_pct = (bot_balance / total_qc_circ *
                     100.0) if total_qc_circ else 0.0
    depo_withdraw_ratio = (total_depo /
                           total_withdraw) if total_withdraw else None
    ratio_str = f"{depo_withdraw_ratio:.2f}x" if depo_withdraw_ratio else "—"

    # Activity from last_deposit_at as proxy
    try:
        now = datetime.utcnow()
        today_start = datetime(now.year, now.month, now.day)
        week_ago = now - timedelta(days=7)

        row = conn.execute(
            "SELECT COUNT(*) AS c FROM users WHERE last_deposit_at >= ?",
            (week_ago.isoformat(), )).fetchone()
        new_users_7d = int(row["c"] if row and row["c"] is not None else 0)

        row = conn.execute(
            "SELECT COUNT(*) AS c FROM users WHERE last_deposit_at >= ?",
            (today_start.isoformat(), )).fetchone()
        new_users_today = int(row["c"] if row and row["c"] is not None else 0)

        active_7d = new_users_7d
        active_today = new_users_today
    except Exception:
        new_users_7d = 0
        new_users_today = 0
        active_7d = 0
        active_today = 0

    # Whale/minnow segmentation
    row = conn.execute(
        "SELECT COUNT(*) AS c FROM users WHERE user_id != ? AND balance >= 1000",
        (bot.user.id, )).fetchone()
    whales = int(row["c"] if row and row["c"] is not None else 0)

    row = conn.execute(
        "SELECT COUNT(*) AS c FROM users WHERE user_id != ? AND balance > 0 AND balance <= 1",
        (bot.user.id, )).fetchone()
    minnows = int(row["c"] if row and row["c"] is not None else 0)

    # Uptime and process metrics
    uptime_seconds = int(time.time() -
                         getattr(__builtins__, "_bot_start_time", time.time()))
    uptime_human = _humanize_seconds(uptime_seconds)

    mem_used_str = cpu_used_str = "—"
    try:
        if psutil:
            p = psutil.Process()
            mem_info = p.memory_info()
            mem_used_str = f"{mem_info.rss / (1024*1024):.1f} MB"
            p.cpu_percent(interval=None)
            cpu_pct = p.cpu_percent(interval=0.1)
            cpu_used_str = f"{cpu_pct:.1f}%"
    except Exception:
        pass

    # DB PRAGMAs
    journal_mode = _fetch_pragma_scalar(conn, "journal_mode")
    foreign_keys = _fetch_pragma_scalar(conn, "foreign_keys")
    synchronous = _fetch_pragma_scalar(conn, "synchronous")
    cache_size = _fetch_pragma_scalar(conn, "cache_size")
    busy_timeout = _fetch_pragma_scalar(conn, "busy_timeout")

    row = conn.execute(
        "SELECT value FROM meta WHERE key='schema_version'").fetchone()
    schema_ver = (row["value"] if row else "unknown")

    # Pretty bars helpers
    def bar(pct: float, length: int = 12) -> str:
        try:
            p = max(0.0, min(100.0, float(pct)))
        except Exception:
            p = 0.0
        filled = int(round((p / 100.0) * length))
        return "▰" * filled + "▱" * (length - filled) + f" {p:.1f}%"

    # Health score (rough composite)
    # Start 100, penalize high gini, high top10 concentration, high treasury share
    health = 100.0
    health -= min(40.0, gini * 40.0)
    health -= min(30.0, max(0.0, top10_conc - 40.0) * 0.6)
    health -= min(20.0, max(0.0, bot_share_pct - 25.0) * 0.8)
    health = max(0.0, min(100.0, health))
    health_badge = "🟢 Excellent" if health >= 80 else (
        "🟡 Fair" if health >= 60 else (
        "🟠 Caution" if health >= 40 else "🔴 Risky"))

    # Build embed (revamped)
    embed = discord.Embed(
        title="📊 Quanta — Live Dashboard (QC & LC)",
        description=f"Overall Health: **{health_badge}** ({health:.0f}/100)",
        color=discord.Color.gold(),
        timestamp=datetime.now(timezone.utc))
    embed.set_thumbnail(url="https://cryptologos.cc/logos/solana-sol-logo.png")

    # ⚡ Highlights
    highlights = [
        f"Users `{total_users:,}` • Active Today `{active_today:,}` • 7d `{active_7d:,}`",
        f"QC Circulation `{total_qc_circ:,.3f} QC` • Bot `{bot_balance:,.3f} QC`",
        f"LC Circulation `{total_lc_circ:,.3f} LC` • Bot `{bot_lc_balance:,.3f} LC`",
        f"Wagered `{total_wagered:,.3f} QC` • Net P/L `{net_pl_sum:,.3f} QC`",
        f"Depo/Withd `{ratio_str}` • Whales `{whales:,}` • Minnows `{minnows:,}`",
    ]
    embed.add_field(name="⚡ Highlights",
                    value="\n".join(f"• {l}" for l in highlights),
                    inline=False)

    # 🏦 Treasury & Concentration (bars)
    t_lines = [
        f"Treasury Share\n{bar(bot_share_pct)}",
        f"Top‑10 Concentration\n{bar(top10_conc)}",
        f"Inequality (Gini)\n{bar(gini*100)}",
    ]
    embed.add_field(name="🏦 Treasury & Distribution",
                    value="\n\n".join(t_lines),
                    inline=False)

    # 🔗 SOL Activity (unchanged core, but condensed)
    last_dep_str = "—"
    if last_dep:
        try:
            last_dep_str = f"<@{last_dep['user_id']}> at `{last_dep['last_deposit_at']}`"
        except Exception:
            last_dep_str = "—"
    embed.add_field(
        name="🔗 SOL Activity",
        value=(f"Total Deposited `{total_sol_deposited:,.6f} SOL`\n"
               f"Last: {last_dep_str}\n"
               f"Recent:\n" + ("\n".join([
                   f"• <@{r['user_id']}> — `{r['last_deposit_at']}`"
                   for r in recent_rows
               ]) if recent_rows else "No recent depositors.")),
        inline=False)

    # 🏅 Top Holders (Top 5)
    if top_rows:
        medals = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣"]
        lb_lines = []
        for i, r in enumerate(top_rows[:5], 0):
            uid = r["user_id"]
            bal = float(r["balance"])
            m = medals[i] if i < len(medals) else f"{i+1}."
            lb_lines.append(f"{m} <@{uid}> — `{bal:,.3f} QC`")
        embed.add_field(name="🏅 Top Holders",
                        value="\n".join(lb_lines),
                        inline=False)
    else:
        embed.add_field(name="🏅 Top Holders",
                        value="No users found.",
                        inline=False)

    # 🧠 System
    mem_cpu = f"Memory `{mem_used_str}` • CPU `{cpu_used_str}`"
    fk_flag = "ON" if str(_fetch_pragma_scalar(
        conn, "foreign_keys")).lower() in ("1", "on", "true") else "OFF"
    sys_lines = [
        f"Uptime `{uptime_human}`",
        mem_cpu,
        f"DB: FK `{fk_flag}` • Mode `{journal_mode}` • Sync `{synchronous}`",
    ]
    embed.add_field(name="🧠 System", value="\n".join(sys_lines), inline=False)

    # SOL Activity — always visible, plus recent depositors list
    last_dep_str = "—"
    if last_dep:
        try:
            last_dep_str = f"<@{last_dep['user_id']}> at `{last_dep['last_deposit_at']}`\n• Sig: `{last_dep['last_deposit_signature'] or '—'}`"
        except Exception:
            last_dep_str = "—"

    recent_lines = []
    if recent_rows:
        for r in recent_rows:
            try:
                recent_lines.append(
                    f"• <@{r['user_id']}> — `{r['last_deposit_at']}`")
            except Exception:
                continue
    recent_block = "\n".join(
        recent_lines) if recent_lines else "No recent depositors."

    embed.add_field(
        name="🔗 SOL Activity",
        value=(f"• Total SOL Deposited: `{total_sol_deposited:,.6f} SOL`\n"
               f"• Last Deposit: {last_dep_str}\n"
               f"• Recent Depositors:\n{recent_block}"),
        inline=False)

    # Lottery
    embed.add_field(
        name="🎟️ Lottery",
        value=(f"• Active Lotteries: `{lot_active}`\n"
               f"• Total Pot (all time): `{lot_pot_total:,.3f} QC`\n"
               f"• Total Entries (all time): `{lot_entries:,}`\n"
               f"• Last Winner: {last_winner_str}"),
        inline=False)

    # Leaderboard (Top 10)
    if top_rows:
        medals = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]
        lb_lines = []
        for i, r in enumerate(top_rows, 0):
            uid = r["user_id"]
            bal = float(r["balance"])
            m = medals[i] if i < len(medals) else f"{i+1}."
            lb_lines.append(f"{m} <@{uid}> — `{bal:,.3f} QC`")
        embed.add_field(name="🏅 Top Holders",
                        value="\n".join(lb_lines),
                        inline=False)
    else:
        embed.add_field(name="🏅 Top Holders",
                        value="No users found.",
                        inline=False)

    # System / Uptime / Process
    fk_flag = "ON" if str(_fetch_pragma_scalar(
        conn, "foreign_keys")).lower() in ("1", "on", "true") else "OFF"
    embed.add_field(name="🕒 Uptime", value=f"`{uptime_human}`", inline=True)

    mem_cpu = f"• Memory: `{mem_used_str}`\n• CPU: `{cpu_used_str}`"
    embed.add_field(name="🧠 Process", value=mem_cpu, inline=True)

    embed.add_field(name="🧰 Database",
                    value=(f"• Path: `{DB_PATH}`\n"
                           f"• Schema Version: `{schema_ver}`\n"
                           f"• Journal Mode: `{journal_mode}`\n"
                           f"• Foreign Keys: `{fk_flag}`\n"
                           f"• Synchronous: `{synchronous}`\n"
                           f"• Cache Size: `{cache_size}`\n"
                           f"• Busy Timeout: `{busy_timeout} ms`"),
                    inline=False)

    # Risk flags
    risk_msgs = []
    if bot_share_pct := (bot_balance / total_qc_circ *
                         100.0) if total_qc_circ else 0.0:
        if bot_share_pct >= 50:
            risk_msgs.append("High treasury dominance (≥50%).")
    if top10_conc >= 70:
        risk_msgs.append("High top-10 concentration (≥70%).")
    if gini >= 0.9:
        risk_msgs.append("Extreme inequality (Gini ≥0.90).")
    if risk_msgs:
        embed.add_field(name="⚠️ Risk Flags",
                        value="• " + "\n• ".join(risk_msgs),
                        inline=False)

    embed.set_footer(text="Snapshot • Local DB + live activity")
    await ctx.send(embed=embed)


@bot.command(name="analytics")
async def analytics_cmd(ctx, hours: int = 24):
    if ctx.author.id != 806561257556541470:
        return await ctx.send("❌ You do not have permission to use this command.")

    try:
        from database import analytics_recent_summary
        summary = analytics_recent_summary(hours)
    except Exception:
        summary = {"total_wagered_qc": 0.0, "total_paid_qc": 0.0, "house_ev_qc": 0.0, "top_users": []}

    bot_row = fetch_user(bot.user.id)
    bot_balance = float(bot_row.get("balance", 0.0))

    e = discord.Embed(title=f"📈 Analytics (last {int(hours)}h)", color=discord.Color.gold())
    e.add_field(name="Treasury (QC)", value=f"{bot_balance:.3f}", inline=True)
    e.add_field(name="Total Wagered", value=f"{summary['total_wagered_qc']:.3f}", inline=True)
    e.add_field(name="Total Paid", value=f"{summary['total_paid_qc']:.3f}", inline=True)
    e.add_field(name="House EV", value=f"{summary['house_ev_qc']:.3f}", inline=True)

    if summary.get("top_users"):
        lines = []
        for i, row in enumerate(summary["top_users"], start=1):
            uid = int(row["user_id"]) if isinstance(row, dict) else int(row[0])
            net = float(row["net_qc"]) if isinstance(row, dict) else float(row[1])
            lines.append(f"{i}. <@{uid}> — `{net:+.3f} QC`")
        e.add_field(name="Top Winners (Net)", value="\n".join(lines) or "—", inline=False)

    await ctx.send(embed=e)


@bot.command(name="rig")
@commands.is_owner()
async def rig_toggle_cmd(ctx, action: str = None, sub: str = None, user: str = None):
    """
    Toggle rigging.
    - !rig on | !rig off | !rig status
    - !rig max on [@user] | !rig max off [@user]  (≈80% lose bias)
    When off, all games use fixed 1% edge; when max-bias is on, targeted user loses ~80%.
    """
    global RIG_ENABLED
    act = (action or "status").strip().lower()
    if act == "max":
        mode = (sub or "").strip().lower()
        # Resolve target user id: prefer mention; else numeric id; else self
        target_id = None
        if ctx.message.mentions:
            target_id = int(ctx.message.mentions[0].id)
        elif user:
            token = "".join(ch for ch in str(user) if ch.isdigit())
            if token:
                try:
                    target_id = int(token)
                except Exception:
                    target_id = None
        if not target_id:
            target_id = int(ctx.author.id)
        target_mention = None
        try:
            m = ctx.guild.get_member(target_id) if ctx.guild else None
            target_mention = m.mention if m else f"<@{target_id}>"
        except Exception:
            target_mention = f"<@{target_id}>"
        if mode == "on":
            RIG_MAX_LOSE.add(int(target_id))
            return await ctx.send(f"🔧 Max-lose bias ENABLED for {target_mention} (≈80% lose rate).")
        if mode == "off":
            RIG_MAX_LOSE.discard(int(target_id))
            return await ctx.send(f"🔧 Max-lose bias DISABLED for {target_mention}.")
        return await ctx.send("Usage: !rig max on [@user|user_id] | !rig max off [@user|user_id]")
    if act == "on":
        RIG_ENABLED = True
        return await ctx.send("✅ Rigging enabled (dynamic edge active).")
    if act == "off":
        RIG_ENABLED = False
        return await ctx.send("✅ Rigging disabled (fixed 1% edge).")
    return await ctx.send(f"ℹ️ Rigging is currently: {'ON' if RIG_ENABLED else 'OFF'}")


@bot.group(name="rigmax", invoke_without_command=True)
@commands.is_owner()
async def rigmax_group(ctx):
    """Owner: control max-lose bias per-user. Usage: !rigmax on @user | !rigmax off @user | !rigmax list"""
    await ctx.send("Usage: !rigmax on @user | off @user | list")


@rigmax_group.command(name="on")
@commands.is_owner()
async def rigmax_on(ctx, member: discord.Member):
    global RIG_MAX_LOSE
    RIG_MAX_LOSE.add(int(member.id))
    await ctx.send(f"🔧 Max-lose bias ENABLED for {member.mention} (≈80% lose rate).")


@rigmax_group.command(name="off")
@commands.is_owner()
async def rigmax_off(ctx, member: discord.Member):
    global RIG_MAX_LOSE
    RIG_MAX_LOSE.discard(int(member.id))
    await ctx.send(f"🔧 Max-lose bias DISABLED for {member.mention}.")


@rigmax_group.command(name="list")
@commands.is_owner()
async def rigmax_list(ctx):
    if not RIG_MAX_LOSE:
        return await ctx.send("No users have max-lose bias.")
    lines = []
    for uid in list(RIG_MAX_LOSE)[:20]:
        try:
            m = ctx.guild.get_member(uid)
            lines.append(m.mention if m else f"<@{uid}>")
        except Exception:
            lines.append(f"<@{uid}>")
    await ctx.send("Max-lose users: " + ", ".join(lines))
# ===== PROFILE PRIVACY FEATURE =====
_profile_privacy = set()  # store user IDs who have privacy enabled


@bot.command(name="profile_restrict")
async def profile_restrict_cmd(ctx):
    """Toggle profile view restriction for yourself."""
    uid = ctx.author.id
    if uid in _profile_privacy:
        _profile_privacy.remove(uid)
        await ctx.send(
            "🔓 Your profile is now **public**. Others can view it with `!profile @you`."
        )
    else:
        _profile_privacy.add(uid)
        await ctx.send(
            "🔒 Your profile is now **private**. Others cannot view it with `!profile @you`."
        )


@bot.command(name="profile",
             aliases=[
                 "me", "Profile", "PROFILE", "Me", "ME", "stats", "Stats",
                 "STATS"
             ])
async def profile_cmd(ctx, member: discord.Member = None):
    """
    Show a QC user profile (self or mentioned user) with balance, wagers,
    profit/loss, SOL info, ranking, and more. Respects profile privacy settings.
    """
    target = member or ctx.author

    # After you've retrieved the profile target (example variable name "target_user")

    # Privacy check: block viewing others if they've set profile to private
    if target.id != ctx.author.id and target.id in _profile_privacy:
        return await ctx.send(
            f"🔒 {target.display_name} has set their profile to private.")

    try:
        u = fetch_user(target.id)
        if not u:
            return await ctx.send(f"❌ No profile found for {target.mention}.")

        # Main QC stats
        qc_bal = float(u.get("balance", 0.0))
        sol_equiv = qc_bal * 0.001  # 1 QC = 0.001 SOL (adjust if needed)
        total_deposited = float(u.get("total_depo", 0.0))
        total_withdrawn = float(u.get("total_withdraw", 0.0))
        total_wagered = float(u.get("total_wagered", 0.0))
        net_pnl = float(u.get("net_profit_loss", 0.0))
        sol_address = u.get("sol_address")

        # Display server join date if present; fallback to account creation date
        if getattr(target, "joined_at", None):
            join_or_created_label = "📅 This Server Join Date"
            join_or_created_value = discord.utils.format_dt(
                target.joined_at, style="R")  # relative time
        else:
            join_or_created_label = "🆔 Account Created"
            join_or_created_value = discord.utils.format_dt(
                target.created_at, style="R")  # relative time

        # Fetch live SOL balance for deposit address (best-effort)
        live_sol_balance = 0.0
        if sol_address:
            try:
                live_sol_balance = await get_live_sol_balance(sol_address)
            except Exception:
                pass

        # Rank by QC balance
        rank = None
        try:
            conn = get_conn()
            row = conn.execute(
                "SELECT COUNT(*) + 1 AS rank FROM users WHERE balance > ?",
                (qc_bal, )).fetchone()
            if row:
                # sqlite3.Row or dict-like; handle both
                rank = row["rank"] if isinstance(row, dict) or hasattr(
                    row, "keys") else row[0]
        except Exception:
            rank = "—"

        # Live SOL price to fiat conversions (best-effort)
        fiat_lines = []
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(
                    total=15)) as session:
                prices = await fetch_sol_price(session, SUPPORTED_FIATS)
                symbols = {
                    "usd": "$",
                    "eur": "€",
                    "gbp": "£",
                    "aud": "A$",
                    "inr": "₹"
                }
                for fiat, symbol in symbols.items():
                    p = prices.get(fiat)
                    if p:
                        fiat_lines.append(
                            f"{fiat.upper()}: {symbol}{sol_equiv * p:,.2f}")
        except Exception:
            pass

        # Build card-like embed without level system, with optional special title
        embed = discord.Embed(title=f"{target.display_name}",
                              colour=discord.Colour.gold(),
                              description=None)
        if target.display_avatar:
            embed.set_thumbnail(url=target.display_avatar.url)

        # Special title (if set)
        try:
            special_title = fetch_user(target.id).get("special_title")
        except Exception:
            special_title = None
        if special_title:
            embed.add_field(name="Title",
                            value=f"{special_title}",
                            inline=False)

        # Columns (Balance first, then join date, then Rank moved here)
        col_a = [f"Balance: `{qc_bal:.3f} QC`"]
        # Server join date if available
        if getattr(target, "joined_at", None):
            col_a.append(
                f"Joined: {discord.utils.format_dt(target.joined_at, style='R')}"
            )
        else:
            col_a.append(
                f"Account: {discord.utils.format_dt(target.created_at, style='R')}"
            )
        col_a.append(
            f"Rank: `{('#'+str(rank)) if isinstance(rank, int) else (rank or '—')}`"
        )

        col_b = [
            f"Deposited: `{total_deposited:.3f} QC`",
            f"Withdrawn: `{total_withdrawn:.3f} QC`",
        ]
        sign = "+" if net_pnl >= 0 else ""
        # Favorite game detection (most QC wagered)
        friendly = {
            "keno": "Keno",
            "dice": "Dice",
            "blackjack": "Blackjack",
            "bj": "Blackjack",
            "slots": "Slots",
            "slot": "Slots",
            "limbo": "Limbo",
            "tictactoe": "TicTacToe",
            "ttt": "TicTacToe",
            "coinflip": "Coinflip",
            "cf": "Coinflip",
        }
        fav_game = None
        fav_amt = 0.0
        try:
            for k, v in (per_game or {}).items():
                try:
                    val = float(v or 0.0)
                except Exception:
                    val = 0.0
                if val > fav_amt:
                    fav_amt = val
                    fav_game = friendly.get(str(k).lower(), str(k).title())
        except Exception:
            fav_game = None

        col_c = [
            f"Wagered: `{total_wagered:.3f} QC`",
            f"Net P/L: `{sign}{net_pnl:.3f} QC`",
        ]
        # Favorite command (most-used fun cmd) + current command count
        import json as _json
        fun_usage_map = {}
        try:
            raw_fun = u.get("fun_usage")
            if raw_fun:
                fun_usage_map = _json.loads(str(raw_fun)) or {}
        except Exception:
            fun_usage_map = {}
        fav_cmd = None
        fav_cmd_count = 0
        for k, v in fun_usage_map.items():
            try:
                c = int(v)
            except Exception:
                c = 0
            if c > fav_cmd_count:
                fav_cmd_count = c
                fav_cmd = k
        if fav_game:
            col_c.append(f"Fav game: `{fav_game}`")
        if fav_cmd:
            col_c.append(f"Fav command: `!{fav_cmd}` (`{fav_cmd_count}` uses)")

        embed.add_field(name="Profile", value="\n".join(col_a), inline=True)
        embed.add_field(name="Balance", value="\n".join(col_b), inline=True)
        embed.add_field(name="Details", value="\n".join(col_c), inline=True)

        # ------- Badges section (small emoji-like) -------
        # Criteria:
        # - deposit >= 1000 QC → deposit badge
        # - total_wagered >= 1200 QC → wager badge
        # - per-game (keno, dice, blackjack, slots, limbo, ttt, coinflip) >= 500 QC → game badge
        # Badges are fetched by emoji names from guild 1405220462446776512 if available

        def _resolve_guild_emoji(name: str) -> str:
            try:
                g = bot.get_guild(1405220462446776512)
                if g:
                    for e in g.emojis:
                        if str(e.name).lower() == name.lower():
                            return str(e)
            except Exception:
                pass
            # fallback to a unicode symbol
            fallback = {
                "deposit": "💳",
                "wager": "🎲",
                "keno": "🔢",
                "dice": "🎲",
                "blackjack": "🃏",
                "slots": "🎰",
                "limbo": "🚀",
                "ttt": "❎",
                "coinflip": "🪙",
                # fun badges
                "pp": "🍆",
                "gay": "🏳️‍🌈",
                "simp": "💘",
                "sus": "🕵️",
                "luck": "🍀",
                "brain": "🧠",
                "fun": "🎉",
            }
            return fallback.get(name.lower(), "🏅")

        badges: list[str] = []
        if total_deposited >= 1000:
            badges.append(_resolve_guild_emoji("deposit"))
        if total_wagered >= 1200:
            badges.append(_resolve_guild_emoji("wager"))

        try:
            per_game = get_game_wager_totals(target.id)
        except Exception:
            per_game = {}

        # Parse fun usage map once
        import json as _json
        fun_map: dict = {}
        try:
            raw_fun = u.get("fun_usage")
            if raw_fun:
                fun_map = _json.loads(str(raw_fun)) or {}
        except Exception:
            fun_map = {}

        def _total_for(keys: list[str]) -> float:
            total = 0.0
            for k, v in per_game.items():
                lk = str(k).lower()
                for key in keys:
                    if lk == key or lk.startswith(key + "_"):
                        try:
                            total += float(v)
                        except Exception:
                            pass
            return total

        def _has_any(keys: list[str]) -> bool:
            return _total_for(keys) >= 500.0

        if _has_any(["keno"]):
            badges.append(_resolve_guild_emoji("keno"))
        if _has_any(["dice", "d"]):
            badges.append(_resolve_guild_emoji("dice"))
        if _has_any(["blackjack", "bj"]):
            badges.append(_resolve_guild_emoji("blackjack"))
        if _has_any(["slots", "slot"]):
            badges.append(_resolve_guild_emoji("slots"))
        if _has_any(["limbo"]):
            badges.append(_resolve_guild_emoji("limbo"))
        if _has_any(["tictactoe", "ttt"]):
            badges.append(_resolve_guild_emoji("ttt"))
        if _has_any(["coinflip", "cf"]):
            badges.append(_resolve_guild_emoji("coinflip"))

        # Fun badges (threshold: 1000 uses)
        for fk in ["pp", "gay", "simp", "sus", "luck", "brain"]:
            try:
                if int(fun_map.get(fk, 0)) >= 1000:
                    badges.append(_resolve_guild_emoji(fk))
            except Exception:
                pass

        if badges:
            embed.add_field(name="Badges from Queen",
                            value=" ".join(badges),
                            inline=False)

        # Append manual badges (admin-awarded)
        try:
            from database import badges_get
            man = badges_get(target.id)
            manual_list = []
            for key in sorted(man):
                manual_list.append(_resolve_guild_emoji(key))
            if manual_list:
                embed.add_field(name="Badges awarded from Commandar General",
                                value=" ".join(manual_list),
                                inline=False)
        except Exception:
            pass

        embed.add_field(name="Deposit Address",
                        value=f"`{sol_address}`",
                        inline=False)

        embed.set_footer(
            text=
            "Use !profile_restrict to toggle privacy. Or use !help to know more about the commands. "
        )
        # Build additional pages for dropdown
        embeds = {
            "main profile": embed,
        }

        # Badges page: show each badge with progress
        if True:
            badge_details = []
            targets = [
                ("deposit", total_deposited, 1000.0),
                ("wager", total_wagered, 1200.0),
                ("keno", _total_for(["keno"]), 500.0),
                ("dice", _total_for(["dice", "d"]), 500.0),
                ("blackjack", _total_for(["blackjack", "bj"]), 500.0),
                ("slots", _total_for(["slots", "slot"]), 500.0),
                ("limbo", _total_for(["limbo"]), 500.0),
                ("ttt", _total_for(["tictactoe", "ttt"]), 500.0),
                ("coinflip", _total_for(["coinflip", "cf"]), 500.0),
            ]
            # Add fun usage targets (1000 each)
            for fk in ["pp", "gay", "simp", "sus", "luck", "brain"]:
                have = int(fun_map.get(fk, 0))
                targets.append((fk, float(have), 1000.0))
            for name, have, need in targets:
                emoji = _resolve_guild_emoji(name)
                if name in {
                        "deposit", "wager", "keno", "dice", "blackjack",
                        "slots", "limbo", "ttt", "coinflip"
                }:
                    badge_details.append(
                        f"{emoji} `{name}` — `{have:.3f} / {need:.3f} QC`")
                else:
                    # fun usage badges (uses, not QC)
                    badge_details.append(
                        f"{emoji} `{name}` — `{int(have)} / {int(need)}` uses")
            b = discord.Embed(title=f"{target.display_name} — Badges",
                              color=discord.Color.blurple())
            b.description = "\n".join(badge_details) if badge_details else "—"
            embeds["badges"] = b

        # Fun stats page: show fun command usage with thresholds (e.g., pp 1000)
        # fun_map prepared earlier
        fs_lines = []
        for key in ["pp", "gay", "simp", "sus", "luck", "brain"]:
            c = int(fun_map.get(key, 0))
            need = 1000
            emoji = _resolve_guild_emoji(key)
            fs_lines.append(f"{emoji} `{key}` — `{c} / {need}` uses")
        fse = discord.Embed(
            title=f"{target.display_name} — Fun command stats",
            color=discord.Color.green(),
            description="\n".join(fs_lines) if fs_lines else "—")
        embeds["fun command stats"] = fse

        # Debit/Credit shortcuts (render simple tips to use commands)
        de = discord.Embed(
            title="Debits",
            description="Use `!debit` to view outgoing transactions.",
            color=discord.Color.red())
        ce = discord.Embed(
            title="Credits",
            description="Use `!credit` to view incoming transactions.",
            color=discord.Color.green())
        embeds["debit"] = de
        embeds["credit"] = ce

        # Send with dropdown
        # Cache embeds per message id for the select callback
        view = discord.ui.View(timeout=120)
        options = [
            discord.SelectOption(label=k.title()) for k in embeds.keys()
        ]
        select = discord.ui.Select(placeholder="Main Profile", options=options)

        async def on_select(interaction: discord.Interaction):
            if interaction.user.id != ctx.author.id:
                return await interaction.response.send_message(
                    "❌ Not your profile.", ephemeral=True)
            label = select.values[0]
            key = label.lower()
            await interaction.response.edit_message(embed=embeds.get(
                key, embed),
                                                    view=view)

        select.callback = on_select
        view.add_item(select)
        await ctx.send(embed=embed, view=view)

        # (Removed extra messages to keep profile clean)

    except Exception as e:
        await ctx.send(f"❌ Failed to load profile: `{e}`")


#======lottery

# ========= FLEXIBLE LOTTERY (persistent, variable cost/duration, auto-payout with DM) =========
import asyncio
import random
import sqlite3
import time
from datetime import datetime, timezone


# ---------------- Schema ----------------
def _lottery_init_schema():
    conn = get_conn()
    with _transaction() as cur:
        cur.execute("""
        CREATE TABLE IF NOT EXISTS lottery (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            status TEXT NOT NULL,                  -- 'open', 'settled', 'cancelled'
            entry_cost REAL NOT NULL,              -- QC per entry (e.g., 0.001, 1, etc.)
            pot REAL NOT NULL DEFAULT 0,           -- QC collected
            created_at INTEGER NOT NULL,           -- epoch seconds
            ends_at INTEGER NOT NULL,              -- epoch seconds
            winner_id INTEGER,                     -- after settlement
            channel_id INTEGER                     -- channel used to start/announce
        )
        """)
        cur.execute("""
        CREATE TABLE IF NOT EXISTS lottery_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lottery_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            created_at INTEGER NOT NULL,
            FOREIGN KEY(lottery_id) REFERENCES lottery(id)
        )
        """)


# Try to initialize immediately (safe if DB not yet ready; will retry later)
try:
    _lottery_init_schema()
except Exception as e:
    log.warning(f"[LOTTERY] Schema init at import deferred: {e}")


def _utc_now() -> int:
    return int(time.time())


# ---------------- Helpers ----------------
def _parse_duration_to_seconds(s: str) -> int:
    """
    Accepts:
      - '30s', '10m', '1h', '2d', '1w' (case-insensitive)
      - plain seconds, e.g., '600'
    Returns seconds (int).
    """
    s = s.strip().lower()
    if not s:
        raise ValueError("Duration is required.")
    if s.isdigit():
        val = int(s)
        if val <= 0:
            raise ValueError("Duration must be positive.")
        return val
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
    try:
        num = float(s[:-1])
        suffix = s[-1]
        if suffix not in units or num <= 0:
            raise ValueError
        return int(num * units[suffix])
    except Exception:
        raise ValueError(
            "Invalid duration. Use 30s, 10m, 1h, 2d, 1w, or seconds.")


def _lottery_get_open() -> Optional[dict]:
    row = get_conn().execute(
        "SELECT * FROM lottery WHERE status='open' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return dict(row) if row else None


def _lottery_get_by_id(lottery_id: int) -> Optional[dict]:
    row = get_conn().execute("SELECT * FROM lottery WHERE id=?",
                             (lottery_id, )).fetchone()
    return dict(row) if row else None


def _lottery_create(entry_cost: float, duration_seconds: int,
                    channel_id: Optional[int]) -> int:
    now = _utc_now()
    ends = now + duration_seconds
    with _transaction() as cur:
        cur.execute(
            "INSERT INTO lottery (status, entry_cost, pot, created_at, ends_at, channel_id) "
            "VALUES (?,?,?,?,?,?)",
            ("open", float(entry_cost), 0.0, now, ends, channel_id))
        return cur.lastrowid


def _lottery_add_entry(lottery_id: int, user_id: int):
    with _transaction() as cur:
        cur.execute(
            "INSERT INTO lottery_entries (lottery_id, user_id, created_at) VALUES (?,?,?)",
            (lottery_id, user_id, _utc_now()))


def _lottery_fetch_entries(lottery_id: int) -> List[int]:
    rows = get_conn().execute(
        "SELECT user_id FROM lottery_entries WHERE lottery_id=?",
        (lottery_id, )).fetchall()
    return [r["user_id"] if hasattr(r, "keys") else r[0] for r in rows]


def _lottery_increment_pot(lottery_id: int, delta_qc: float):
    with _transaction() as cur:
        cur.execute("UPDATE lottery SET pot = pot + ? WHERE id=?",
                    (float(delta_qc), lottery_id))


def _lottery_mark_settled(lottery_id: int, winner_id: Optional[int]):
    with _transaction() as cur:
        cur.execute(
            "UPDATE lottery SET status='settled', winner_id=? WHERE id=?",
            (winner_id, lottery_id))


def _lottery_time_left(ends_at_epoch: int) -> str:
    remaining = max(0, ends_at_epoch - _utc_now())
    units = [("w", 604800), ("d", 86400), ("h", 3600), ("m", 60), ("s", 1)]
    parts = []
    for label, secs in units:
        if remaining >= secs:
            v = remaining // secs
            remaining -= v * secs
            parts.append(f"{v}{label}")
    return " ".join(parts) if parts else "0s"


# ---------------- Settlement Loop ----------------
async def _lottery_settlement_loop():
    await bot.wait_until_ready()
    # Ensure schema again when bot is fully ready
    try:
        _lottery_init_schema()
    except Exception as e:
        log.error(f"[LOTTERY] Schema init in on_ready failed: {e}")

    while not bot.is_closed():
        try:
            lot = _lottery_get_open()
            if lot and _utc_now() >= int(lot["ends_at"]):
                entries = _lottery_fetch_entries(lot["id"])
                winner_id = None
                pot = float(lot["pot"] or 0.0)

                if entries:
                    winner_id = random.choice(entries)

                    # Pay the pot from bot balance to winner
                    if pot > 0:
                        bot_bal = fetch_user(bot.user.id)["balance"]
                        pay = min(pot, bot_bal)
                        if pay > 0:
                            update_balance(bot.user.id, -pay)
                            update_balance(winner_id, pay)
                            update_stats(winner_id, net_profit_loss=pay)

                    # DM winner best-effort
                    try:
                        if winner_id:
                            user = bot.get_user(winner_id)
                            if user:
                                await user.send(
                                    f"🎉 You won the lottery! Prize: {pot:.6f} QC\n"
                                    f"Congratulations!")
                    except Exception as dm_err:
                        log.warning(f"[LOTTERY] DM to winner failed: {dm_err}")

                _lottery_mark_settled(lot["id"], winner_id)

                # Announce settlement in the channel (best-effort)
                try:
                    ch_id = lot.get("channel_id")
                    if ch_id:
                        ch = bot.get_channel(int(ch_id))
                        if ch:
                            mention = f"<@{winner_id}>" if winner_id else "—"
                            await ch.send(
                                f"🏁 Lottery ended. Pot: {pot:.6f} QC • Winner: {mention}"
                            )
                except Exception as e:
                    log.warning(f"[LOTTERY] Channel announce failed: {e}")

            await asyncio.sleep(5)
        except Exception as e:
            log.error(f"[LOTTERY] Settlement loop error: {e}")
            await asyncio.sleep(5)


# ---------------- Commands ----------------
@bot.command(name="lottery")
async def lottery_cmd(ctx, entry_cost: float = 1.0, duration: str = "10m"):
    """
    Start a lottery with <entry_cost> QC per entry, lasting <duration>.
    Examples:
      !lottery                 -> 1.0 QC each, 10 minutes
      !lottery 0.001 1h        -> 0.001 QC each, 1 hour
      !lottery 5 30s           -> 5 QC each, 30 seconds
      !lottery 2 1d            -> 2 QC each, 1 day
      !lottery 0.5 1w          -> 0.5 QC each, 1 week
      !lottery 3 600           -> 3 QC each, 600 seconds
    """
    _lottery_init_schema()

    if entry_cost <= 0:
        return await ctx.send("❌ Entry cost must be positive.")

    open_lot = _lottery_get_open()
    if open_lot:
        tl = _lottery_time_left(int(open_lot["ends_at"]))
        return await ctx.send(
            f"🎟️ A lottery is already open | Entry: {float(open_lot['entry_cost']):.6f} QC | "
            f"Time left: {tl}\nJoin with `!join`.")

    try:
        secs = _parse_duration_to_seconds(duration)
    except ValueError as ve:
        return await ctx.send(f"❌ {ve}")

    lot_id = _lottery_create(entry_cost=float(entry_cost),
                             duration_seconds=secs,
                             channel_id=ctx.channel.id)
    lot = _lottery_get_by_id(lot_id)
    ends_at = int(lot["ends_at"])
    await ctx.send(f"🎉 Lottery started!\n"
                   f"• Entry: {float(lot['entry_cost']):.6f} QC each\n"
                   f"• Ends: <t:{ends_at}:R> • <t:{ends_at}:f>\n"
                   f"Join with `!join`")


@bot.command(name="join", aliases=["join_lottery"])
async def join_cmd(ctx):
    """Enter the open lottery by paying exactly the configured entry cost."""
    _lottery_init_schema()
    lot = _lottery_get_open()
    if not lot:
        return await ctx.send(
            "❌ No open lottery. Start one with `!lottery <entry_cost> <duration>`."
        )

    cost = float(lot["entry_cost"])
    uid = ctx.author.id
    u = fetch_user(uid)

    if u["balance"] < cost:
        return await ctx.send(f"❌ Insufficient QC. Need {cost:.6f} QC.")

    try:
        update_balance(uid, -cost)
        update_balance(bot.user.id, cost)
        update_stats(uid, total_wagered=cost)
        _lottery_add_entry(lot["id"], uid)
        _lottery_increment_pot(lot["id"], cost)
    except Exception as e:
        return await ctx.send(f"❌ Failed to join lottery: {e}")
    ends_at = int(lot["ends_at"])

    tl = _lottery_time_left(int(lot["ends_at"]))
    await ctx.send(
        f"✅ {ctx.author.mention} entered for {cost:.6f} QC. Result in: <t:{ends_at}:R>"
    )


@bot.command(name="lottery_status", aliases=["lottery_info"])
async def lottery_status_cmd(ctx):
    """Show the current lottery or last settled one."""
    _lottery_init_schema()
    lot = _lottery_get_open()
    if lot:
        entries = _lottery_fetch_entries(lot["id"])
        ends_at = int(lot["ends_at"])
        return await ctx.send(f"🎟️ Lottery is OPEN\n"
                              f"• Entry: {float(lot['entry_cost']):.6f} QC\n"
                              f"• Pot: {float(lot['pot']):.6f} QC\n"
                              f"• Entries: {len(entries)}\n"
                              f"• Ends: <t:{ends_at}:R> • <t:{ends_at}:f>\n"
                              f"Join with `!join`")

    row = get_conn().execute(
        "SELECT * FROM lottery WHERE status='settled' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if not row:
        return await ctx.send(
            "ℹ️ No lottery is open and no history yet. Start one with `!lottery`."
        )
    d = dict(row)
    ended = datetime.fromtimestamp(int(
        d["ends_at"]), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    win_txt = f"<@{d['winner_id']}>" if d.get("winner_id") else "—"
    await ctx.send(
        f"ℹ️ No lottery open.\nLast result: Winner {win_txt} • Pot {float(d['pot']):.6f} QC • Ended: {ended}"
    )


# Ensure the settlement loop is running (safe retry if bot.loop not yet available)
try:
    bot.loop.create_task(_lottery_settlement_loop())
except Exception as e:
    log.warning(f"[LOTTERY] Deferred settlement loop start: {e}")
#=====END OF AIRDROP

#--------GAMES


# ─GAMESSSS
class TicTacToeView(discord.ui.View):

    def __init__(self, game, wager, ctx, opponent):
        super().__init__(timeout=None)  # No auto-timeout
        self.game = game
        self.wager = wager
        self.ctx = ctx
        self.opponent = opponent
        self.update_buttons()

    def update_buttons(self):
        self.clear_items()
        for i in range(9):
            label = self.game.board[i] if self.game.board[i] != " " else "⬛"
            style = (discord.ButtonStyle.secondary
                     if label == "⬛" else discord.ButtonStyle.success
                     if label == "X" else discord.ButtonStyle.danger)
            button = discord.ui.Button(label=label,
                                       style=style,
                                       row=i // 3,
                                       custom_id=str(i))
            button.callback = self.make_callback(i)
            self.add_item(button)

    def make_callback(self, pos):

        async def callback(interaction: discord.Interaction):
            if interaction.user.id != self.game.turn:
                await interaction.response.send_message("❌ Not your turn!",
                                                        ephemeral=True)
                return

            valid, result = self.game.make_move(interaction.user.id, pos)
            if not valid:
                await interaction.response.send_message(f"❌ {result}",
                                                        ephemeral=True)
                return

            self.update_buttons()
            content = f"{self.ctx.author.mention} (X) vs {self.opponent.mention} (O)"

            if self.game.game_over:
                # Disable all buttons after game ends
                for child in self.children:
                    child.disabled = True

                if self.game.winner is None:
                    # Draw → refund wagers
                    if self.wager > 0:
                        update_balance(self.game.player1_id, self.wager)
                        update_balance(self.game.player2_id, self.wager)
                    content += "\n🤝 It's a draw!"
                else:
                    # Someone won
                    winner_id = self.game.winner
                    winner_mention = interaction.guild.get_member(
                        winner_id).mention
                    if self.wager > 0:
                        update_balance(winner_id, self.wager * 2)
                        content += f"\n💰 {winner_mention} won {self.wager:.3f} QuantaCoin and has been credited!"
                    else:
                        content += f"\n🏆 {winner_mention} wins!"

            await interaction.response.edit_message(content=content, view=self)

        return callback
@bot.command(name="tictactoe", aliases=["ttt"])
async def tictactoe_cmd(ctx, opponent: discord.Member, wager: float = 0):
    """
    Start a button-based TicTacToe game with an opponent.
    Optional QC wager (only deducted once at match start).
    """
    # Can't challenge yourself
    if opponent.id == ctx.author.id:
        return await ctx.send("❌ You cannot challenge yourself.")

    # Reject negative wagers
    if wager < 0:
        return await ctx.send("❌ Wager must be a positive number.")

    # QC balance check (pre-flight) if wager > 0 (do NOT deduct yet)
    if wager > 0:
        p1 = fetch_user(ctx.author.id)
        p2 = fetch_user(opponent.id)
        if p1["balance"] < wager:
            return await ctx.send(
                f"❌ {ctx.author.mention} doesn't have enough QC for a {wager:.3f} wager.")
        if p2["balance"] < wager:
            return await ctx.send(
                f"❌ {opponent.mention} doesn't have enough QC for a {wager:.3f} wager.")

    # Ask opponent to confirm before starting
    class _ConfirmView(discord.ui.View):
        def __init__(self):
            super().__init__(timeout=60)
            self.accepted = False
            self.finished = asyncio.Event()

        async def _guard(self, interaction: discord.Interaction) -> bool:
            if interaction.user.id != opponent.id:
                try:
                    await interaction.response.send_message(
                        f"Only {opponent.mention} can respond to this challenge.",
                        ephemeral=True)
                except Exception:
                    pass
                return False
            return True

        @discord.ui.button(label="Accept", style=discord.ButtonStyle.success)
        async def accept(self, interaction: discord.Interaction, button: discord.ui.Button):
            if not await self._guard(interaction):
                return
            self.accepted = True
            for child in self.children:
                if isinstance(child, discord.ui.Button):
                    child.disabled = True
            try:
                await interaction.response.edit_message(content=f"✅ {opponent.mention} accepted the TicTacToe challenge!", view=self)
            except Exception:
                pass
            self.finished.set()
            self.stop()

        @discord.ui.button(label="Decline", style=discord.ButtonStyle.danger)
        async def decline(self, interaction: discord.Interaction, button: discord.ui.Button):
            if not await self._guard(interaction):
                return
            self.accepted = False
            for child in self.children:
                if isinstance(child, discord.ui.Button):
                    child.disabled = True
            try:
                await interaction.response.edit_message(content=f"❌ {opponent.mention} declined the TicTacToe challenge.", view=self)
            except Exception:
                pass
            self.finished.set()
            self.stop()

    e = discord.Embed(title="TicTacToe Challenge",
                      description=(f"{ctx.author.mention} challenges {opponent.mention} to a game of TicTacToe!\n"
                                   f"Wager: {wager:.3f} QC" if wager > 0 else f"{ctx.author.mention} challenges {opponent.mention}!"),
                      color=discord.Color.blurple())
    e.set_footer(text="Opponent must accept within 60 seconds")
    view_confirm = _ConfirmView()
    msg_confirm = await ctx.send(embed=e, view=view_confirm)

    try:
        await asyncio.wait_for(view_confirm.finished.wait(), timeout=65)
    except asyncio.TimeoutError:
        # Timed out; disable buttons and cancel
        try:
            for child in view_confirm.children:
                if isinstance(child, discord.ui.Button):
                    child.disabled = True
            await msg_confirm.edit(content=f"⌛ Challenge to {opponent.mention} timed out.", view=view_confirm)
        except Exception:
            pass
        return

    if not view_confirm.accepted:
        return

    # Final balance check and deduction if wager > 0
    if wager > 0:
        p1 = fetch_user(ctx.author.id)
        p2 = fetch_user(opponent.id)
        if p1["balance"] < wager:
            return await ctx.send(
                f"❌ {ctx.author.mention} no longer has enough QC for {wager:.3f}.")
        if p2["balance"] < wager:
            return await ctx.send(
                f"❌ {opponent.mention} no longer has enough QC for {wager:.3f}.")
        update_balance(ctx.author.id, -wager)
        update_balance(opponent.id, -wager)

    # Create game instance
    import random
    game = TicTacToe(ctx.author.id, opponent.id)

    # Randomize first turn
    game.turn = random.choice([ctx.author.id, opponent.id])

    # Create and attach view
    view = TicTacToeView(game, wager, ctx, opponent)
    starter_mention = ctx.guild.get_member(game.turn).mention

    await ctx.send(
        f"🎮 **TicTacToe Started!**\n"
        f"{ctx.author.mention} (X) vs {opponent.mention} (O)\n"
        f"{starter_mention} goes first!",
        view=view)


# === KENO (Provably Fair with 1% House Edge, supports 'auto' picks) ===
import hmac
import hashlib
import secrets
import time
import re
import asyncio
import discord
from discord.ext import commands

_last_keno_play: Dict[int, dict] = {}

# === Config ===
KENO_ALLOWED_PICKS = 6
KENO_POOL_MIN = 1
KENO_POOL_MAX = 40
KENO_DRAWS = 8
KENO_MIN_WAGER = 0.005
KENO_MAX_WAGER = 100_000
KENO_TIMEOUT = 60
KENO_HOUSE_EDGE = 0.01  # 1% house edge (applied on wins)

# Multipliers for exactly 6 picks (base multipliers; house edge applied afterwards)
KENO_PAYOUTS_6 = {
    0: 0,
    1: 0,
    2: 1.2,
    3: 2.5,
    4: 10,
    5: 100,
    6: 800,
}

# ===== Provably Fair (PF) state for Keno =====
_keno_pf_state: Dict[int, dict] = {
}  # user_id -> {server_seed, server_hash, client_seed, nonce}


def keno_pf_new_commitment(user_id: int) -> dict:
    """
    Create a fresh PF commitment (server_seed, server_hash, client_seed, nonce=0) for this user.
    """
    server_seed = secrets.token_hex(32)
    server_hash = hashlib.sha256(server_seed.encode()).hexdigest()
    client_seed = f"{user_id}-{int(time.time())}-{secrets.token_hex(4)}"
    _keno_pf_state[user_id] = {
        "server_seed": server_seed,
        "server_hash": server_hash,
        "client_seed": client_seed,
        "nonce": 0
    }
    return _keno_pf_state[user_id]


def keno_pf_get_or_create(user_id: int) -> dict:
    return _keno_pf_state.get(user_id) or keno_pf_new_commitment(user_id)


def keno_pf_set_client_seed(user_id: int, client_seed: str):
    st = keno_pf_get_or_create(user_id)
    st["client_seed"] = client_seed
    st["nonce"] = 0  # reset nonce when changing client seed


def _keno_pf_hmac_hex(server_seed: str, message: str) -> str:
    return hmac.new(server_seed.encode(),
                    msg=message.encode(),
                    digestmod=hashlib.sha256).hexdigest()


def keno_generate_draw(user_id: int) -> _TupleAlias[Set[int], int]:
    """
    Deterministic draw of KENO_DRAWS unique numbers within KENO_POOL_MIN..KENO_POOL_MAX
    using HMAC(server_seed, f"{client_seed}:{nonce}:{chunk_index}") to produce a byte stream.
    Returns (draw_set, nonce_used). Increments nonce after use.
    """
    st = keno_pf_get_or_create(user_id)
    server_seed = st["server_seed"]
    client_seed = st["client_seed"]
    nonce = st["nonce"]

    draw = set()
    chunk_index = 0
    while len(draw) < KENO_DRAWS:
        digest_hex = _keno_pf_hmac_hex(server_seed,
                                       f"{client_seed}:{nonce}:{chunk_index}")
        # Consume digest in 4-hex-byte chunks (2 bytes) to map into pool range
        for i in range(0, len(digest_hex), 8):
            part = digest_hex[i:i + 8]
            if len(part) < 8:
                continue
            val = int(part, 16)
            rng_num = (val %
                       (KENO_POOL_MAX - KENO_POOL_MIN + 1)) + KENO_POOL_MIN
            draw.add(rng_num)
            if len(draw) >= KENO_DRAWS:
                break
        chunk_index += 1

    st["nonce"] += 1
    return draw, nonce


# === Utility funcs ===
def _format_number_list(nums):
    return ", ".join(str(n) for n in sorted(nums)) if nums else "—"


def _render_draw_with_highlight(draw_set, picks_set):
    return " ".join(
        (f"✅{n}" if n in picks_set else f"🔲{n}") for n in sorted(draw_set))


def _parse_amount_str(s: str, user_balance: float) -> float:
    s = s.strip().lower()
    if s == "all":
        return user_balance
    return float(s)


def _parse_picks_str(s: str):
    s = s.strip().rstrip(")")
    raw = re.split(r"[, \s]+", s)
    nums = []
    for token in raw:
        if token:
            nums.append(int(token))
    return nums


def _validate_picks(nums):
    if len(nums) != KENO_ALLOWED_PICKS:
        return False, f"❌ Exactly {KENO_ALLOWED_PICKS} numbers are required."
    if len(set(nums)) != len(nums):
        return False, "❌ Invalid numbers (numbers repeated)."
    for n in nums:
        if not (KENO_POOL_MIN <= n <= KENO_POOL_MAX):
            return False, f"❌ Numbers must be between {KENO_POOL_MIN} and {KENO_POOL_MAX}."
    return True, ""


def _calc_multiplier(matches: int) -> float:
    return float(KENO_PAYOUTS_6.get(matches, 0))


def get_bot_qc_balance() -> float:
    BOT_USER_ID = bot.user.id
    return fetch_user(BOT_USER_ID)["balance"]


# === Commands ===
@bot.command(name="keno_payout")
async def keno_payout_cmd(ctx):
    embed = discord.Embed(title=f"🎯 Keno Payouts ({KENO_ALLOWED_PICKS} picks)",
                          color=discord.Color.gold(),
                          description="Payout = wager × multiplier × (1−1%)")
    lines = []
    for hits in sorted(KENO_PAYOUTS_6.keys()):
        lines.append(f"- {hits} hits → x{KENO_PAYOUTS_6[hits]:g}")
    embed.add_field(name="Table", value="\n".join(lines), inline=False)
    await ctx.send(embed=embed)


@bot.command(name="keno_seed")
async def keno_seed_cmd(ctx, *, client_seed: str):
    """Set your Keno client seed for provable fairness."""
    if not client_seed or len(client_seed) > 64:
        return await ctx.send("❌ Invalid seed. Max length 64.")
    keno_pf_set_client_seed(ctx.author.id, client_seed.strip())
    st = keno_pf_get_or_create(ctx.author.id)
    await ctx.send(f"✅ Keno client seed set.\n"
                   f"PF Server Hash: `{st['server_hash']}`\n"
                   f"Nonce reset to 0.")


@bot.command(name="keno", aliases=["Keno", "KENO"])
async def keno_cmd(ctx):
    """
    Conversational Keno (Provably Fair, 1% house edge):
    1) Ask QC amount
    2) Ask for exactly 6 unique numbers between 1–40 (type 'auto' to let the bot pick)
    3) PF draw using HMAC(server_seed, f"{client_seed}:{nonce}:{chunk}")
    4) Payout from bot balance; refund if bot can't cover
    5) Reveal seeds for verification
    """
    # Premium check
    if not is_premium_server(ctx.guild.id):
        embed = discord.Embed(
            title="🚫 Premium Required",
            description="🎯 **Keno** is a premium feature!\n\n"
            f"💰 **Cost:** {PREMIUM_COST_QC} QC per server\n"
            "🌟 **Unlock:** All gambling games\n\n"
            "Use `!premium buy` to activate premium for this server.",
            color=discord.Color.red())
        return await ctx.send(embed=embed)

    user_id = ctx.author.id
    u = fetch_user(user_id)
    st = keno_pf_get_or_create(user_id)  # ensure PF commitment exists

    # STEP 1 — Ask wager and currency
    await ctx.send(f"{ctx.author.mention} Amount and currency? (e.g., `0.01 qc`, `0.01 lc`, `all qc`, `all lc`)")

    def amt_check(m: discord.Message):
        return m.author.id == user_id and m.channel.id == ctx.channel.id

    try:
        amt_msg = await bot.wait_for("message",
                                     check=amt_check,
                                     timeout=KENO_TIMEOUT)
    except asyncio.TimeoutError:
        return await ctx.send("⏰ Timed out waiting for amount.")

    # Parse amount + currency (default qc)
    raw_amt = amt_msg.content.strip()
    parts = raw_amt.split()
    if len(parts) == 1:
        amt_tok = parts[0]
        cur_tok = "qc"
    else:
        amt_tok = " ".join(parts[:-1])
        cur_tok = parts[-1].lower()
        if cur_tok not in ("qc", "lc"):
            return await ctx.send("❌ Currency must be 'qc' or 'lc'.")
    if cur_tok == "qc":
        try:
            wager = _parse_amount_str(amt_tok, u["balance"])
        except Exception:
            return await ctx.send("❌ Invalid amount. Use a number or 'all qc'.")
    else:
        try:
            wager = _parse_amount_str(amt_tok, float(u.get("lc_balance", 0.0)))
        except Exception:
            return await ctx.send("❌ Invalid amount. Use a number or 'all lc'.")

    if wager < KENO_MIN_WAGER:
        return await ctx.send(f"❌ Minimum wager is {KENO_MIN_WAGER:.3f} {cur_tok.upper()}.")
    if wager > KENO_MAX_WAGER:
        return await ctx.send(f"❌ Maximum wager is {KENO_MAX_WAGER:.3f} {cur_tok.upper()}.")
    # Deduct now (wager goes to bot) in chosen currency
    from database import check_balance_by_currency, update_balance_by_currency, update_lc_stats
    if not check_balance_by_currency(user_id, cur_tok, wager):
        return await ctx.send(f"❌ Insufficient {cur_tok.upper()}.")
    update_balance_by_currency(user_id, cur_tok, -wager)
    update_balance_by_currency(bot.user.id, cur_tok, wager)
    if cur_tok == "qc":
        update_stats(user_id, total_wagered=wager)
    else:
        update_lc_stats(user_id, total_lc_wagered=wager)

    # Log the wager transaction
    try:
        from database import log_transaction
        log_transaction(user_id=user_id,
                        transaction_type="game_wager",
                        amount_qc=-wager,
                        game_name="keno",
                        game_details={
                            "wager": wager,
                            "picks": list(picks)
                        })
    except Exception as e:
        log.warning("Failed to log keno wager transaction: %s", e)

    # STEP 2 — Ask picks (supports 'auto')
    await ctx.send(
        f"Pick {KENO_ALLOWED_PICKS} numbers between {KENO_POOL_MIN} and {KENO_POOL_MAX} (comma-separated), or type `auto`."
    )

    def picks_check(m: discord.Message):
        return m.author.id == user_id and m.channel.id == ctx.channel.id

    while True:
        try:
            picks_msg = await bot.wait_for("message",
                                           check=picks_check,
                                           timeout=KENO_TIMEOUT)
        except asyncio.TimeoutError:
            # Refund wager if user doesn't finish
            update_balance_by_currency(user_id, cur_tok, wager)
            update_balance_by_currency(bot.user.id, cur_tok, -wager)
            return await ctx.send(
                "⏰ Timed out waiting for numbers. Wager refunded.")

        content = picks_msg.content.strip().lower()
        if content == "auto":
            # Bot generates a valid random set of picks
            import random as _r
            auto_nums = sorted(
                _r.sample(range(KENO_POOL_MIN, KENO_POOL_MAX + 1),
                          KENO_ALLOWED_PICKS))
            await ctx.send(
                f"🤖 Auto picks selected: `{_format_number_list(auto_nums)}`")
            nums = auto_nums
        else:
            try:
                nums = _parse_picks_str(picks_msg.content)
            except Exception:
                await ctx.send(
                    "❌ Invalid format. Example: 2, 1, 3, 4, 5, 6 (or type `auto`)"
                )
                continue

        ok, err = _validate_picks(nums)
        if not ok:
            await ctx.send(err)
            await ctx.send("↩️ Choose again or type `auto`:")
            continue

        picks = set(nums)
        break

    # STEP 3 — PF Draw
    draw, nonce_used = keno_generate_draw(user_id)
    matches = len(draw & picks)
    mult = _calc_multiplier(matches)
    # Apply dynamic house edge on wins
    dyn_edge = _dynamic_house_edge_for(user_id)
    payout = wager * mult * (1.0 - dyn_edge)

    # STEP 4 — Payout logic
    prize_paid = False
    if payout > 0:
        # Check bot balance for the correct currency
        if not can_bot_cover_payout(payout, cur_tok):
            await ctx.send(f"❌ Bot can't cover payout of {payout:.3f} {cur_tok.upper()}. Wager refunded.")
            # Refund wager (cancel round)
            update_balance_by_currency(user_id, cur_tok, wager)
            update_balance_by_currency(bot.user.id, cur_tok, -wager)

            # Notify developers about underfunded bot
            try:
                if BUG_ROUTE_CHANNEL_ID:
                    chan = bot.get_channel(int(BUG_ROUTE_CHANNEL_ID))
                    if not chan:
                        try:
                            chan = await bot.fetch_channel(int(BUG_ROUTE_CHANNEL_ID))
                        except Exception:
                            chan = None
                    if chan:
                        embed = discord.Embed(
                            title="🚨 Bot Underfunded Alert",
                            description=f"Bot could not complete a keno payout due to insufficient funds.",
                            color=discord.Color.red(),
                            timestamp=discord.utils.utcnow()
                        )
                        embed.add_field(name="Game", value="Keno", inline=True)
                        embed.add_field(name="Required Payout", value=f"{payout:.3f} {cur_tok.upper()}", inline=True)
                        embed.add_field(name="Bot Balance", value=f"{bot_balance:.3f} {cur_tok.upper()}", inline=True)
                        embed.add_field(name="User", value=f"<@{user_id}>", inline=True)
                        embed.add_field(name="Wager Refunded", value=f"{wager:.3f} QC", inline=True)
                        embed.add_field(name="Shortage", value=f"{payout - bot_balance:.3f} QC", inline=True)
                        embed.add_field(name="Matches", value=f"{matches}/{KENO_ALLOWED_PICKS}", inline=True)
                        embed.add_field(name="Multiplier", value=f"x{mult:.3f}", inline=True)
                        await chan.send(embed=embed)
            except Exception:
                pass  # Fail silently if dev notification fails

            return
        else:
            update_balance_by_currency(user_id, cur_tok, payout)
            update_balance_by_currency(bot.user.id, cur_tok, -payout)
            if cur_tok == "qc":
                update_stats(user_id, net_profit_loss=(payout - wager))
            else:
                update_lc_stats(user_id, net_lc_profit_loss=(payout - wager))
            prize_paid = True

            # Log the win transaction
            try:
                from database import log_transaction
                log_transaction(user_id=user_id,
                                transaction_type="game_win",
                                amount_qc=payout,
                                game_name="keno",
                                game_details={
                                    "wager": wager,
                                    "payout": payout,
                                    "matches": matches,
                                    "multiplier": mult
                                })
            except Exception as e:
                log.warning("Failed to log keno win transaction: %s", e)
    else:
        if cur_tok == "qc":
            update_stats(user_id, net_profit_loss=(-wager))
        else:
            update_lc_stats(user_id, total_lc_wagered=wager)

        # Log the loss transaction
        try:
            from database import log_transaction
            log_transaction(
                user_id=user_id,
                transaction_type="game_loss",
                amount_qc=0,  # No payout on loss
                game_name="keno",
                game_details={
                    "wager": wager,
                    "matches": matches,
                    "multiplier": mult
                })
        except Exception as e:
            log.warning("Failed to log keno loss transaction: %s", e)

    # Rigging session tracking (best effort)
    try:
        from database import rigging_record_result
        rigging_record_result(user_id, "win" if prize_paid and payout > 0 else "loss", float(wager), float(payout))
    except Exception:
        pass

    _last_keno_play[user_id] = {"wager": wager, "picks": picks, "currency": cur_tok}

    # STEP 5 — Results (embed + PF reveal)
    draw_display = _render_draw_with_highlight(draw, picks)
    embed = discord.Embed(
        title="🎰 Keno Result (Provably Fair)",
        color=discord.Color.green() if prize_paid else discord.Color.red(),
        description=
        (f"- Wager: `{wager:.3f}` {cur_tok.upper()}\n"
         f"- Your picks: {_format_number_list(picks)}\n"
         f"- Drawn ({KENO_DRAWS}): {draw_display}\n"
         f"- Matches: `{matches}`  •  Multiplier: `x{mult:g}`\n"
         f"- {'🏆 Won: ' + f'`{payout:.3f}` {cur_tok.upper()}' if prize_paid else '❌ Lost'}\n"
         f"• House edge: 1%"))
    embed.add_field(
        name="🔒 PF Commitment (before roll)",
        value=
        f"server_hash: `{st['server_hash']}`\nclient_seed: `{st['client_seed']}`\nnonce_used: `{nonce_used}`",
        inline=False)
    embed.add_field(
        name="🔓 PF Reveal (after roll)",
        value=
        f"server_seed: `{st['server_seed']}`\nUse `!keno_verify` to check.",
        inline=False)
    embed.set_footer(
        text=
        "Fairness: draw = HMAC(server_seed, f'{client_seed}:{nonce}:{chunk}')")
    await ctx.send(embed=embed)


@bot.command(name="keno_reroll")
async def keno_reroll_cmd(ctx):
    """
    Reuse last wager and picks; performs a fresh PF draw using the next nonce (1% house edge).
    """
    user_id = ctx.author.id
    u = fetch_user(user_id)

    if user_id not in _last_keno_play:
        return await ctx.send(
            "❌ No previous Keno game found. Play one with `!keno` first.")

    wager = _last_keno_play[user_id]["wager"]
    picks = _last_keno_play[user_id]["picks"]

    if u["balance"] < wager:
        return await ctx.send(
            f"❌ Insufficient QC. Balance: {u['balance']:.3f} QC.")

    # Deduct again (new round)
    update_balance(user_id, -wager)
    update_balance(bot.user.id, wager)
    update_stats(user_id, total_wagered=wager)

    # Log the wager transaction
    try:
        from database import log_transaction
        log_transaction(user_id=user_id,
                        transaction_type="game_wager",
                        amount_qc=-wager,
                        game_name="keno_reroll",
                        game_details={
                            "wager": wager,
                            "picks": list(picks)
                        })
    except Exception as e:
        log.warning("Failed to log keno reroll wager transaction: %s", e)

    # PF state exists
    st = keno_pf_get_or_create(user_id)

    # Fresh PF draw
    draw, nonce_used = keno_generate_draw(user_id)
    matches = len(draw & picks)
    mult = _calc_multiplier(matches)
    payout = wager * mult * (1.0 - KENO_HOUSE_EDGE)

    prize_paid = False
    if payout > 0:
        bot_balance = get_bot_qc_balance()
        if payout > bot_balance:
            await ctx.send(
                "❌ Not enough bot balance to payout, please contact admin.")
            # Refund
            update_balance(user_id, wager)
            update_balance(bot.user.id, -wager)

            # Notify developers about underfunded bot
            try:
                if BUG_ROUTE_CHANNEL_ID:
                    chan = bot.get_channel(int(BUG_ROUTE_CHANNEL_ID))
                    if not chan:
                        try:
                            chan = await bot.fetch_channel(int(BUG_ROUTE_CHANNEL_ID))
                        except Exception:
                            chan = None
                    if chan:
                        embed = discord.Embed(
                            title="🚨 Bot Underfunded Alert",
                            description=f"Bot could not complete a keno reroll payout due to insufficient funds.",
                            color=discord.Color.red(),
                            timestamp=discord.utils.utcnow()
                        )
                        embed.add_field(name="Game", value="Keno Reroll", inline=True)
                        embed.add_field(name="Required Payout", value=f"{payout:.3f} QC", inline=True)
                        embed.add_field(name="Bot Balance", value=f"{bot_balance:.3f} QC", inline=True)
                        embed.add_field(name="User", value=f"<@{user_id}>", inline=True)
                        embed.add_field(name="Wager Refunded", value=f"{wager:.3f} QC", inline=True)
                        embed.add_field(name="Shortage", value=f"{payout - bot_balance:.3f} QC", inline=True)
                        embed.add_field(name="Matches", value=f"{matches}/{KENO_ALLOWED_PICKS}", inline=True)
                        embed.add_field(name="Multiplier", value=f"x{mult:.3f}", inline=True)
                        await chan.send(embed=embed)
            except Exception:
                pass  # Fail silently if dev notification fails

            return
        else:
            update_balance(user_id, payout)
            update_balance(bot.user.id, -payout)
            update_stats(user_id, net_profit_loss=(payout - wager))
            prize_paid = True

            # Log the win transaction
            try:
                from database import log_transaction
                log_transaction(user_id=user_id,
                                transaction_type="game_win",
                                amount_qc=payout,
                                game_name="keno_reroll",
                                game_details={
                                    "wager": wager,
                                    "payout": payout,
                                    "matches": matches,
                                    "multiplier": mult
                                })
            except Exception as e:
                log.warning("Failed to log keno reroll win transaction: %s", e)
    else:
        update_stats(user_id, net_profit_loss=(-wager))

        # Log the loss transaction
        try:
            from database import log_transaction
            log_transaction(
                user_id=user_id,
                transaction_type="game_loss",
                amount_qc=0,  # No payout on loss
                game_name="keno_reroll",
                game_details={
                    "wager": wager,
                    "matches": matches,
                    "multiplier": mult
                })
        except Exception as e:
            log.warning("Failed to log keno reroll loss transaction: %s", e)

    draw_display = _render_draw_with_highlight(draw, picks)
    embed = discord.Embed(
        title="🎰 Keno Reroll (Provably Fair, 1% HE)",
        color=discord.Color.green() if prize_paid else discord.Color.red(),
        description=
        (f"- Wager: `{wager:.3f}` QC\n"
         f"- Your picks: {_format_number_list(picks)}\n"
         f"- Drawn ({KENO_DRAWS}): {draw_display}\n"
         f"- Matches: `{matches}`  •  Multiplier: `x{mult:g}`\n"
         f"- {'🏆 Won: ' + f'`{payout:.3f}` QC' if prize_paid else '❌ Lost'}\n"
         f"• Payout formula: wager × multiplier × (1−1%)"))
    embed.add_field(
        name="🔒 PF Commitment (before roll)",
        value=
        f"server_hash: `{st['server_hash']}`\nclient_seed: `{st['client_seed']}`\nnonce_used: `{nonce_used}`",
        inline=False)
    embed.add_field(
        name="🔓 PF Reveal (after roll)",
        value=
        f"server_seed: `{st['server_seed']}`\nUse `!keno_verify` to check.",
        inline=False)
    embed.set_footer(
        text=
        "Fairness: draw = HMAC(server_seed, f'{client_seed}:{nonce}:{chunk}')")
    await ctx.send(embed=embed)
@bot.command(name="keno_verify")
async def keno_verify_cmd(ctx,
                          server_seed: str = None,
                          client_seed: str = None,
                          nonce: int = None):
    """
    Verify Keno fairness:
    Usage:
      - Without args, uses your last PF state (current nonce-1).
      - Or provide: !keno_verify <server_seed> <client_seed> <nonce>
    Recomputes the deterministic draw for comparison.
    """
    user_id = ctx.author.id
    st = _keno_pf_state.get(user_id)

    if server_seed is not None and client_seed is not None and nonce is not None:
        use_server_seed = server_seed.strip()
        use_client_seed = client_seed.strip()
        try:
            use_nonce = int(nonce)
        except Exception:
            return await ctx.send("❌ Nonce must be an integer.")
    else:
        if not st:
            return await ctx.send(
                "❌ No PF state found. Run `!keno` first or provide seeds and nonce."
            )
        use_server_seed = st["server_seed"]
        use_client_seed = st["client_seed"]
        use_nonce = max(0, st["nonce"] - 1)

    # Recompute draw deterministically
    draw = set()
    chunk_index = 0
    while len(draw) < KENO_DRAWS:
        digest_hex = _keno_pf_hmac_hex(
            use_server_seed, f"{use_client_seed}:{use_nonce}:{chunk_index}")
        for i in range(0, len(digest_hex), 8):
            part = digest_hex[i:i + 8]
            if len(part) < 8:
                continue
            val = int(part, 16)
            rng_num = (val %
                       (KENO_POOL_MAX - KENO_POOL_MIN + 1)) + KENO_POOL_MIN
            draw.add(rng_num)
            if len(draw) >= KENO_DRAWS:
                break
        chunk_index += 1

    embed = discord.Embed(
        title="🔎 Keno Fairness Verification",
        color=discord.Color.blurple(),
        description=
        ("Recomputed draw for the given seeds and nonce.\n"
         "Compare with your result embed: if it matches, the round was provably fair."
         ))
    embed.add_field(name="server_seed",
                    value=f"`{use_server_seed}`",
                    inline=False)
    embed.add_field(name="client_seed",
                    value=f"`{use_client_seed}`",
                    inline=False)
    embed.add_field(name="nonce", value=f"`{use_nonce}`", inline=False)
    embed.add_field(name=f"Drawn ({KENO_DRAWS})",
                    value=" ".join(str(n) for n in sorted(draw)),
                    inline=False)
    embed.set_footer(
        text=
        "Fairness rule: draw = HMAC(server_seed, f'{client_seed}:{nonce}:{chunk}')"
    )
    await ctx.send(embed=embed)


# ===== LIMBO GAME (Corrected, ~50% Win Chance for mid targets) =====
import hmac
import hashlib
import time
import secrets
import discord
from typing import Optional

# ---- Config ----
LIMBO_HOUSE_EDGE = 0.01
LIMBO_VIEW_TIMEOUT = 120
LIMBO_IDLE_GIF = "https://media4.giphy.com/media/v1.Y2lkPTc5MGI3NjExZTZlODVqNmlpZnVvOHR6b2J4cGlpNHl5ZmlyY3A3dXdtNzJiZWt5cCZlcD12MV9pbnRlcm5hbF9naWZfYnlfaWQmY3Q9Zw/gwZoQmiNyymp12vukB/giphy.gif"
LIMBO_TAKEOFF_GIF = "https://media3.giphy.com/media/v1.Y2lkPTc5MGI3NjExYmFobGx5ZnV1M3h1c204amtpYm9oZXhoOTJkcmY4YzN0N25tenh0aCZlcD12MV9pbnRlcm5hbF9naWZfYnlfaWQmY3Q9Zw/KxHaSWSpTlEGc/giphy.gif"
LIMBO_BOOM_GIF = "https://media3.giphy.com/media/v1.Y2lkPTc5MGI3NjExem80dXg4NDFqZTJ5YTB5N3VybXdtYmtua2R0aDM4bnNlendxYjgxdCZlcD12MV9pbnRlcm5hbF9naWZfYnlfaWQmY3Q9Zw/Uk0qiMZ1yGkoPABua5/giphy.gif"
LIMBO_DEFAULT_TARGETS = [1.10, 1.50, 2.00, 3.00, 5.00, -1.0]
_limbo_active_sessions: Set[int] = set()

# ---- PF State (in-memory for example) ----
_pf_state: Dict[int, dict] = {}


def limbo_pf_new_commitment(user_id: int) -> dict:
    server_seed = secrets.token_hex(32)
    server_hash = hashlib.sha256(server_seed.encode()).hexdigest()
    client_seed = f"{user_id}-{int(time.time())}-{secrets.token_hex(4)}"
    _pf_state[user_id] = {
        "server_seed": server_seed,
        "server_hash": server_hash,
        "client_seed": client_seed,
        "nonce": 0
    }
    return _pf_state[user_id]


def limbo_pf_get_or_create(user_id: int) -> dict:
    return _pf_state.get(user_id) or limbo_pf_new_commitment(user_id)


def limbo_pf_set_client_seed(user_id: int, client_seed: str):
    st = limbo_pf_get_or_create(user_id)
    st["client_seed"] = client_seed
    st["nonce"] = 0


def _limbo_pf_hmac_hex(server_seed: str, message: str) -> str:
    return hmac.new(server_seed.encode(),
                    msg=message.encode(),
                    digestmod=hashlib.sha256).hexdigest()


# ---- Game Math ----
def limbo_generate_rng(user_id: int) -> float:
    """Return a PF RNG in [0,1) based on seeds."""
    st = limbo_pf_get_or_create(user_id)
    digest = _limbo_pf_hmac_hex(st["server_seed"],
                                f"{st['client_seed']}:{st['nonce']}")
    n = int(digest[:13], 16)
    return n / float(1 << 52)


def limbo_payout_amount(wager: float, target: float, win: bool) -> float:
    return (wager * target * (1.0 - LIMBO_HOUSE_EDGE)) if win else 0.0


# ---- UI ----
class LimboMultiplierSelect(discord.ui.Select):

    def __init__(self, owner_id: int):
        opts = [
            discord.SelectOption(label=f"{t:.2f}×", value=str(t))
            for t in LIMBO_DEFAULT_TARGETS if t > 0
        ]
        opts.append(discord.SelectOption(label="Custom…", value="custom"))
        super().__init__(placeholder="Pick multiplier", options=opts)
        self.owner_id = owner_id
        self.selected_target: Optional[float] = None

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.owner_id:
            return await interaction.response.send_message("❌ Not your game.",
                                                           ephemeral=True)
        if self.values[0] == "custom":
            await interaction.response.send_modal(
                LimboCustomMultiplierModal(self))
        else:
            self.selected_target = float(self.values[0])
            await interaction.response.send_message(
                f"🎯 Target set: {self.selected_target:.2f}×", ephemeral=True)


class LimboCustomMultiplierModal(discord.ui.Modal, title="Custom Multiplier"):

    def __init__(self, select_ref: LimboMultiplierSelect):
        super().__init__()
        self.select_ref = select_ref
        self.multiplier_input = discord.ui.TextInput(label="Multiplier",
                                                     placeholder="1.50",
                                                     required=True)
        self.add_item(self.multiplier_input)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            val = float(self.multiplier_input.value)
            if not (1.02 <= val <= 100):
                raise ValueError
            self.select_ref.selected_target = round(val, 2)
            await interaction.response.send_message(
                f"🎯 Target set: {self.select_ref.selected_target:.2f}×",
                ephemeral=True)
        except:
            await interaction.response.send_message("❌ Invalid multiplier.",
                                                    ephemeral=True)


class LimboRollButton(discord.ui.Button):

    def __init__(self, owner_id: int, wager: float, currency: str,
                 select: LimboMultiplierSelect):
        super().__init__(label="Roll", style=discord.ButtonStyle.primary)
        self.owner_id = owner_id
        self.wager = wager
        self.currency = currency.lower().strip()
        self.select = select

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.owner_id:
            return await interaction.response.send_message("❌ Not your game.",
                                                           ephemeral=True)
        if not self.select.selected_target:
            return await interaction.response.send_message(
                "⚠️ Pick a target first.", ephemeral=True)
        if self.owner_id in _limbo_active_sessions:
            return await interaction.response.send_message(
                "⏳ Already playing.", ephemeral=True)
        _limbo_active_sessions.add(self.owner_id)
        try:
            target = self.select.selected_target
            from database import (
                fetch_user, check_balance_by_currency,
                update_balance_by_currency, update_stats, update_lc_stats,
            )
            if not check_balance_by_currency(self.owner_id, self.currency, self.wager):
                return await interaction.response.send_message(
                    f"❌ Not enough {self.currency.upper()}.", ephemeral=True)
            # Deduct wager
            update_balance_by_currency(self.owner_id, self.currency, -self.wager)
            update_balance_by_currency(interaction.client.user.id, self.currency, self.wager)
            if self.currency == "qc":
                update_stats(self.owner_id, total_wagered=self.wager)
            elif self.currency == "lc":
                update_lc_stats(self.owner_id, total_lc_wagered=self.wager)
            try:
                from database import log_transaction
                if self.currency == "qc":
                    log_transaction(
                        user_id=self.owner_id,
                        transaction_type="game_wager",
                        amount_qc=-float(self.wager),
                        game_name="limbo",
                        game_details={"target": self.select.selected_target, "currency": self.currency})
                elif self.currency == "lc":
                    log_transaction(
                        user_id=self.owner_id,
                        transaction_type="game_wager",
                        amount_qc=0.0,  # Ensure qc amount is present
                        amount_lc=-float(self.wager),
                        game_name="limbo",
                        game_details={"target": self.select.selected_target, "currency": self.currency})
            except Exception:
                pass
            # Check bot balance for the correct currency
            payout = self.wager * target * (1 - LIMBO_HOUSE_EDGE)
            if not can_bot_cover_payout(payout, self.currency):
                # Refund wager in the correct currency
                if self.currency == "lc":
                    update_lc_balance(self.owner_id, self.wager)
                    update_lc_balance(interaction.client.user.id, -self.wager)
                else: # qc
                    update_balance(self.owner_id, self.wager)
                    update_balance(interaction.client.user.id, -self.wager)
                return await interaction.response.send_message(
                    f"❌ Bot can't cover payout of {payout:.3f} {self.currency.upper()}. Wager refunded.",
                    ephemeral=True)

            # PF RNG for win/loss
            st = limbo_pf_get_or_create(self.owner_id)
            rng = limbo_generate_rng(self.owner_id)

            # Target p(win) ~ (0.99 / target) for ~50% win near 2×
            p_win = (0.99 / target)
            win = rng <= p_win

            # Visual crash point (for fun only)
            crash = round(target + rng * target * 2, 2) if win else round(
                max(1.00, rng * target), 2)

            # Dynamic house edge for Limbo by adjusting effective edge in payout
            dyn_edge = _dynamic_house_edge_for(self.owner_id)
            payout = (self.wager * target * (1.0 - dyn_edge)) if win else 0.0
            if win and payout > 0:
                update_balance_by_currency(self.owner_id, self.currency, payout)
                update_balance_by_currency(interaction.client.user.id, self.currency, -payout)
                if self.currency == "qc":
                    update_stats(self.owner_id, net_profit_loss=payout - self.wager)
                elif self.currency == "lc":
                    update_lc_stats(self.owner_id, total_lc_wagered=self.wager)
            else:
                if self.currency == "qc":
                    update_stats(self.owner_id, net_profit_loss=-self.wager)
                elif self.currency == "lc":
                    update_lc_stats(self.owner_id, total_lc_wagered=self.wager)

            # Build result embed
            embed = discord.Embed(
                title="🚀 Limbo Result",
                colour=discord.Colour.green() if win else discord.Colour.red(),
                description=
                f"Wager: `{self.wager:.3f}` {self.currency.upper()} | Target: `{target:.2f}×` | Crash: `{crash:.2f}×`"
            )
            embed.set_image(url=LIMBO_TAKEOFF_GIF if win else LIMBO_BOOM_GIF)
            embed.add_field(name="Outcome",
                            value=(f"🏆 Won {payout:.3f} {self.currency.upper()}"
                                   if win else f"💥 Lost {self.wager:.3f} {self.currency.upper()}"),
                            inline=False)
            embed.add_field(
                name="PF Reveal",
                value=
                f"server_seed: `{st['server_seed']}`\nserver_hash: `{st['server_hash']}`\nclient_seed: `{st['client_seed']}`\nnonce: `{st['nonce']}`",
                inline=False)
            embed.set_footer(text=f"House edge: 1% | Win chance ≈ {p_win*100:.1f}%")
            st["nonce"] += 1  # increment after use

            # Rigging session tracking (best effort)
            try:
                from database import rigging_record_result
                rigging_record_result(self.owner_id, "win" if win else "loss", float(self.wager), float(payout))
            except Exception:
                pass

            for c in self.view.children:
                c.disabled = True
            await interaction.response.edit_message(embed=embed,
                                                    view=self.view)
        finally:
            _limbo_active_sessions.discard(self.owner_id)


class LimboView(discord.ui.View):

    def __init__(self, owner_id: int, wager: float, currency: str):
        super().__init__(timeout=LIMBO_VIEW_TIMEOUT)
        select = LimboMultiplierSelect(owner_id)
        self.add_item(select)
        self.add_item(LimboRollButton(owner_id, wager, currency, select))

    async def on_timeout(self):
        for c in self.children:
            c.disabled = True


# ---- Commands ----
@bot.command(name="limbo")
async def limbo_cmd(ctx, amount: str, currency: str = "qc"):
    # Premium check
    if ctx.guild is None or not is_premium_server(ctx.guild.id):
        embed = discord.Embed(
            title="🚫 Premium Required",
            description="🚀 **Limbo** is a premium feature!\n\n"
            f"💰 **Cost:** {PREMIUM_COST_QC} QC per server\n"
            "🌟 **Unlock:** All gambling games\n\n"
            "Use `!premium buy` to activate premium for this server.",
            color=discord.Color.red())
        # If used in DMs, clarify
        if ctx.guild is None:
            embed.description = "This command must be used in a server."
        return await ctx.send(embed=embed)

    # Parse amount and currency
    try:
        amount_val, currency = _parse_amount_and_currency(f"{amount} {currency}", ctx.author.id)
    except ValueError as e:
        return await ctx.send(f"❌ {e}")

    if amount_val <= 0:
        return await ctx.send("❌ Wager must be positive.")

    # Check balance for the specified currency
    from database import check_balance_by_currency
    if not check_balance_by_currency(ctx.author.id, currency, amount_val):
        return await ctx.send(f"❌ Not enough {currency.upper()}.")

    st = limbo_pf_get_or_create(ctx.author.id)
    embed = discord.Embed(
        title="🚀 Limbo",
        colour=discord.Colour.gold(),
        description=
        f"Wager: `{amount_val:.3f}` {currency.upper()}\nPick multiplier, press Roll.\nPayout: wager × target × (1-{int(LIMBO_HOUSE_EDGE*100)}%)"
    )
    embed.set_image(url=LIMBO_IDLE_GIF)
    embed.add_field(name="PF Server Hash",
                    value=f"`{st['server_hash']}`",
                    inline=False)
    embed.add_field(name="Client Seed",
                    value=f"`{st['client_seed']}` (change with !limbo_seed)",
                    inline=False)
    await ctx.send(embed=embed, view=LimboView(ctx.author.id, amount_val, currency))


@bot.command(name="limbo_seed")
async def limbo_seed_cmd(ctx, *, client_seed: str):
    if not client_seed or len(client_seed) > 64:
        return await ctx.send("❌ Invalid seed.")
    limbo_pf_set_client_seed(ctx.author.id, client_seed.strip())
    st = limbo_pf_get_or_create(ctx.author.id)
    await ctx.send(f"✅ Seed set. Server hash: `{st['server_hash']}`")


@bot.command(name="limbo_verify")
async def limbo_verify_cmd(ctx):
    """
    Interactive verifier:
    Asks for server_seed, client_seed, and nonce step-by-step.
    """

    def check_author(m):
        return m.author.id == ctx.author.id and m.channel.id == ctx.channel.id

    # Step 1 — Ask for server_seed
    await ctx.send("🔍 Please input **server seed** (from PF Reveal):")
    try:
        msg = await bot.wait_for("message", check=check_author, timeout=60)
        server_seed = msg.content.strip()
    except asyncio.TimeoutError:
        return await ctx.send("⏰ Timed out waiting for server seed.")

    # Step 2 — Ask for client_seed
    await ctx.send("📥 Please input **client seed** (from PF Reveal):")
    try:
        msg = await bot.wait_for("message", check=check_author, timeout=60)
        client_seed = msg.content.strip()
    except asyncio.TimeoutError:
        return await ctx.send("⏰ Timed out waiting for client seed.")

    # Step 3 — Ask for nonce
    await ctx.send("🔢 Please input **nonce** (number from PF Reveal):")
    try:
        msg = await bot.wait_for("message", check=check_author, timeout=60)
        nonce = int(msg.content.strip())
    except asyncio.TimeoutError:
        return await ctx.send("⏰ Timed out waiting for nonce.")
    except ValueError:
        return await ctx.send("❌ Nonce must be an integer.")

    # --- Verification ---
    try:
        digest = _limbo_pf_hmac_hex(server_seed, f"{client_seed}:{nonce}")
        n = int(digest[:13], 16)
        rng = n / float(1 << 52)
        await ctx.send(
            f"✅ Verification complete!\n"
            f"**RNG:** `{rng:.10f}`\n"
            f"**Rule:** Win if `RNG <= (0.98 / target)` for that round.\n"
            f"Compare this RNG with your bet's target multiplier to confirm fairness."
        )
    except Exception as e:
        await ctx.send(f"❌ Verification failed: {e}")


#==========================================
# ========= UNIVERSAL PROVABLY-FAIR CASINO GAMES (1% House Edge baseline) =========
# Uses existing helpers from your bot:
# - fetch_user(user_id), update_balance(user_id, delta), update_stats(user_id, **fields)
# - get_bot_qc_balance(), bot (discord.py)
# Wagers are in QC; house edge applied to wins only.
# PF: HMAC-SHA256(server_seed, f"{client_seed}:{nonce}"), first 13 hex → int.

import hmac, hashlib, secrets, time
import io
from PIL import Image, ImageDraw, ImageFont
import PIL
from pathlib import Path
from typing import Dict, Any, List, Optional
import discord
from discord.ext import commands

HOUSE_EDGE = 0.01
RIG_ENABLED: bool = False  # Owner toggle for dynamic rigging
RIG_MAX_LOSE: set[int] = set()  # Per-user forced-lose bias (≈80%)


# -------- Shared PF helpers --------
def _pf_new_commitment(state_dict: dict, user_id: int) -> dict:
    server_seed = secrets.token_hex(32)
    server_hash = hashlib.sha256(server_seed.encode()).hexdigest()
    client_seed = f"{user_id}-{int(time.time())}-{secrets.token_hex(4)}"
    state_dict[user_id] = {
        "server_seed": server_seed,
        "server_hash": server_hash,
        "client_seed": client_seed,
        "nonce": 0,
    }
    return state_dict[user_id]


def _pf_get_or_create(state_dict: dict, user_id: int) -> dict:
    return state_dict.get(user_id) or _pf_new_commitment(state_dict, user_id)


def _pf_hmac_int(server_seed: str, msg: str) -> int:
    h = hmac.new(server_seed.encode(), msg.encode(),
                 hashlib.sha256).hexdigest()
    return int(h[:13], 16)


def _dynamic_house_edge_for(user_id: int, base: float = HOUSE_EDGE) -> float:
    """
    Compute a dynamic house edge based on user's profitability and current streak.
    Softly increases edge on hot streaks; capped to avoid extreme values.
    """
    # If rigging disabled, always return base
    try:
        if not RIG_ENABLED:
            return float(base)
    except Exception:
        return float(base)
    try:
        u = fetch_user(int(user_id))
        net = float(u.get("net_profit_loss", 0.0))
        wagered = float(u.get("total_wagered", 0.0))
    except Exception:
        net, wagered = 0.0, 0.0

    # Profit ratio over lifetime (positive only)
    profit_ratio = 0.0
    if wagered > 0 and net > 0:
        profit_ratio = min(net / max(wagered, 1e-9), 1.0)

    # Session streaks and profit
    consec_wins = 0
    sess_profit = 0.0
    try:
        from database import rigging_get_session  # lazy import to avoid cycles
        s = rigging_get_session(int(user_id))
        consec_wins = int(s.get("consecutive_wins", 0) or 0)
        sess_profit = float(s.get("session_profit", 0.0) or 0.0)
    except Exception:
        pass

    # Increment edge based on streak and profitability
    edge = float(base)
    # Each win above 3 adds 0.15% (soft)
    if consec_wins > 3:
        edge += 0.0015 * min(consec_wins - 3, 10)
    # Session profit adds 0.05% per QC up to +3%
    if sess_profit > 0:
        edge += min(sess_profit * 0.0005, 0.03)
    # Lifetime profit ratio adds up to +2%
    if profit_ratio > 0:
        edge += min(profit_ratio * 0.02, 0.02)

    # Clamp between 1% and 15%
    edge = max(0.01, min(edge, 0.15))
    return edge


def _ensure_funds_or_refund(ctx, user_id: int, wager: float,
                            needed: float) -> bool:
    if get_bot_qc_balance() < needed:
        # Refund wager
        update_balance(user_id, wager)
        update_balance(bot.user.id, -wager)
        return False
    return True


def can_bot_cover_payout(payout_amount: float, currency: str) -> bool:
    """Checks if the bot's treasury has enough funds for a specific currency."""
    currency = currency.lower()
    bot_user = fetch_user(bot.user.id)
    if currency == 'lc':
        bot_balance = bot_user.get('lc_balance', 0.0)
    else: # Default to qc
        bot_balance = bot_user.get('balance', 0.0)

    return float(bot_balance) >= float(payout_amount)


def _format_win_embed(title: str, win: bool, push: bool, wager: float,
                      payout: float, net: float, currency: str = "QC") -> str:
    cu = (currency or "QC").upper()
    if push:
        return f"↔ Outcome: **Push** — refunded `{wager:.3f} {cu}` (Net 0.000 {cu})"
    if win:
        return f"🏆 Outcome: **YOU WON** `{payout:.3f} {cu}` (Net {net:.3f} {cu})"
    else:
        return f"💥 Outcome: **You lost** `{wager:.3f} {cu}` (Net -{wager:.3f} {cu})"


def _resolve_amount_or_all(amount_token: str, user_id: int) -> float:
    tok = str(amount_token).strip().lower()
    if tok == "all":
        u = fetch_user(user_id)
        try:
            bal = float(u.get("balance", 0.0))
        except Exception:
            bal = 0.0
        return max(0.0, bal)
    # Normalize common separators and allow simple suffixes
    s = tok.replace(",", ".").replace(":", ".")
    s = s.replace("_", "").replace(" ", "")
    mult = 1.0
    if s.endswith("k"):
        mult = 1_000.0
        s = s[:-1]
    elif s.endswith("m"):
        mult = 1_000_000.0
        s = s[:-1]
    try:
        val = float(s)
        return max(0.0, val * mult)
    except Exception:
        raise ValueError("Invalid amount. Use a number (e.g., 2.0) or 'all'.")


def _resolve_amount_or_all_lc(amount_token: str, user_id: int) -> float:
    """Resolve amount for LC currency."""
    tok = str(amount_token).strip().lower()
    if tok == "all":
        u = fetch_user(user_id)
        try:
            bal = float(u.get("lc_balance", 0.0))
        except Exception:
            bal = 0.0
        return max(0.0, bal)
    # Normalize common separators and allow simple suffixes
    s = tok.replace(",", ".").replace(":", ".")
    s = s.replace("_", "").replace(" ", "")
    mult = 1.0
    if s.endswith("k"):
        mult = 1_000.0
        s = s[:-1]
    elif s.endswith("m"):
        mult = 1_000_000.0
        s = s[:-1]
    try:
        val = float(s)
        return max(0.0, val * mult)
    except Exception:
        raise ValueError("Invalid amount. Use a number (e.g., 2.0) or 'all'.")


def _resolve_amount_with_currency(amount_token: str, user_id: int, currency: str) -> float:
    """Resolve amount for any supported currency."""
    currency = currency.lower().strip()
    # Validate locally to avoid cross-module import errors
    if currency not in {"qc", "lc", "sol", "ltc"}:
        raise ValueError(f"Unsupported currency: {currency}")

    tok = str(amount_token).strip().lower()
    if tok == "all":
        from database import get_user_balance_by_currency
        return get_user_balance_by_currency(user_id, currency)

    # Normalize common separators and allow simple suffixes
    s = tok.replace(",", ".").replace(":", ".")
    s = s.replace("_", "").replace(" ", "")
    mult = 1.0
    if s.endswith("k"):
        mult = 1_000.0
        s = s[:-1]
    elif s.endswith("m"):
        mult = 1_000_000.0
        s = s[:-1]

    try:
        val = float(s) * mult
        return max(0.0, val)
    except Exception:
        raise ValueError("Invalid amount. Use a number (e.g., 2.0) or 'all'.")


def _parse_amount_and_currency(amount_str: str, user_id: int) -> tuple[float, str]:
    """Parse amount string that may include currency suffix (e.g., '10 lc', '5 qc')."""
    parts = amount_str.strip().split()

    if len(parts) == 1:
        # No currency specified, default to QC
        amount = _resolve_amount_with_currency(parts[0], user_id, "qc")
        return amount, "qc"
    elif len(parts) == 2:
        # Amount and currency specified
        amount_token, currency = parts
        currency = currency.lower().strip()

        if currency not in ["qc", "lc", "sol", "ltc"]:
            raise ValueError("Currency must be 'qc', 'lc', 'sol', or 'ltc'")

        amount = _resolve_amount_with_currency(amount_token, user_id, currency)
        return amount, currency
    else:
        raise ValueError("Invalid format. Use: <amount> [currency] or <amount> <currency>")


# -------- Game registry for !games --------
_GAME_DESCRIPTIONS: Dict[str, Dict[str, Any]] = {}


def _register_game(key: str,
                   name: str,
                   aliases: List[str],
                   desc: str,
                   usage: str,
                   emoji: str = "🎮",
                   group: str = "Games"):
    _GAME_DESCRIPTIONS[key] = {
        "name": name,
        "aliases": aliases,
        "desc": desc,
        "usage": usage,
        "emoji": emoji,
        "group": group,
    }
@bot.command(name="coinflip", aliases=["cf"])
async def coinflip_cmd(ctx, amount: str, currency: str, choice: str):
    choice = choice.lower().strip()
    if choice not in ("heads", "tails"):
        return await ctx.send("❌ Choice must be heads/tails.")

    # Normalize currency
    currency = currency.lower().strip()
    if currency not in ("qc", "lc", "sol", "ltc"):
        return await ctx.send("❌ Currency must be 'qc', 'lc', 'sol' or 'ltc'. Usage: !coinflip <amount> <qc/lc/sol/ltc> <heads/tails>")

    # Convert SOL/LTC to QC/LC if needed
    if currency == "sol":
        # Convert SOL to QC (1 SOL = 1000 QC)
        sol_amount = float(amount) if amount.lower() != "all" else _resolve_amount_or_all(amount, ctx.author.id) / 1000
        amount_val = sol_amount * 1000
        currency = "qc"  # Use QC internally
    elif currency == "ltc":
        # Convert LTC to LC based on current price
        if amount.lower() == "all":
            amount_val = _resolve_amount_or_all_lc(amount, ctx.author.id)
        else:
            # Get LTC price for conversion
            from litecoin_utils import fetch_ltc_price
            ltc_price = fetch_ltc_price()
            if not ltc_price:
                return await ctx.send("❌ Unable to fetch LTC price. Try again later.")
            # Get SOL price for QC/LC parity
            async with aiohttp.ClientSession() as session:
                prices = await fetch_sol_price(session, ["usd"])
                sol_price = float(prices.get("usd", 0))
            if not sol_price:
                return await ctx.send("❌ Unable to fetch SOL price. Try again later.")
            ltc_amount = float(amount)
            # Calculate LC equivalent
            usd_value = ltc_amount * float(ltc_price)
            qc_usd_value = 0.001 * sol_price  # 1 QC = 0.001 SOL
            amount_val = usd_value / qc_usd_value
        currency = "lc"  # Use LC internally
    else:
        # QC or LC directly
        if currency == "qc":
            amount_val = _resolve_amount_or_all(amount, ctx.author.id)
        else:  # LC
            amount_val = _resolve_amount_or_all_lc(amount, ctx.author.id)

    # Get balance for the currency
    u = fetch_user(ctx.author.id)
    if currency == "qc":
        balance = u["balance"]
    else:  # LC
        balance = u.get("lc_balance", 0.0)

    if balance < amount_val or amount_val <= 0:
        return await ctx.send(f"❌ Insufficient {currency.upper()} or invalid amount.")

    # Update balance based on currency
    if currency == "qc":
        update_balance(ctx.author.id, -amount_val)
        update_balance(bot.user.id, amount_val)
        update_stats(ctx.author.id, total_wagered=amount_val)
    else:  # LC
        update_lc_balance(ctx.author.id, -amount_val)
        update_lc_balance(bot.user.id, amount_val)
        # Update LC wager stats
        with _transaction() as cur:
            cur.execute("UPDATE users SET total_lc_wagered=total_lc_wagered+? WHERE user_id=?",
                       (amount_val, ctx.author.id))
    try:
        from database import log_transaction
        log_transaction(user_id=ctx.author.id,
                        transaction_type="game_wager",
                        amount_qc=-amount_val,
                        game_name="coinflip",
                        game_details={"choice": choice})
    except Exception:
        pass

    st = _pf_get_or_create(_coin_pf_state, ctx.author.id)
    used_nonce = st["nonce"]
    rng = _pf_hmac_int(st["server_seed"], f"{st['client_seed']}:{used_nonce}")
    st["nonce"] += 1

    result = "heads" if (rng % 2 == 0) else "tails"
    # Rig outcome: when rig is ON, bias toward the opposite of the user's choice
    try:
        # Max-lose override (~80% lose chance)
        if int(ctx.author.id) in RIG_MAX_LOSE:
            import random as _r
            if _r.random() < 0.8:
                result = "tails" if choice == "heads" else "heads"
        elif RIG_ENABLED:
            dyn_edge = _dynamic_house_edge_for(ctx.author.id)
            bias_prob = max(0.0, min(0.6, (dyn_edge - HOUSE_EDGE) * 5.0))
            try:
                from database import rigging_get_session
                s = rigging_get_session(ctx.author.id)
                cw = int(s.get("consecutive_wins", 0) or 0)
                bias_prob = min(0.9, bias_prob + min(cw * 0.05, 0.25))
            except Exception:
                pass
            # Only flip if the RNG would have favored the user
            import random as _r
            if choice == result and _r.random() < bias_prob:
                result = "tails" if choice == "heads" else "heads"
    except Exception:
        pass
    win = (choice == result)
    dyn_edge = _dynamic_house_edge_for(ctx.author.id)
    payout = amount_val * 2 * (1 - dyn_edge) if win else 0.0
    net = payout - amount_val

    if win and payout > 0:
        # Check bot balance for the correct currency
        if not can_bot_cover_payout(payout, currency):
            # Refund wager in the correct currency
            if currency == "lc":
                update_lc_balance(ctx.author.id, amount_val)
                update_lc_balance(bot.user.id, -amount_val)
            else: # qc
                update_balance(ctx.author.id, amount_val)
                update_balance(bot.user.id, -amount_val)
            return await ctx.send(f"❌ Bot can't cover payout of {payout:.3f} {currency.upper()}. Wager refunded.")

        if currency == "lc":
            update_lc_balance(ctx.author.id, payout)
            update_lc_balance(bot.user.id, -payout)
            # Track LC profit/loss
            with _transaction() as cur:
                cur.execute("UPDATE users SET net_profit_loss=net_profit_loss+? WHERE user_id=?",
                           (net, ctx.author.id))
        else: # qc
            update_balance(ctx.author.id, payout)
            update_balance(bot.user.id, -payout)
            update_stats(ctx.author.id, net_profit_loss=net)
    else:
        if currency == "qc":
            update_stats(ctx.author.id, net_profit_loss=-amount_val)
        else:  # LC
            with _transaction() as cur:
                cur.execute("UPDATE users SET net_profit_loss=net_profit_loss-? WHERE user_id=?",
                           (amount_val, ctx.author.id))

    _last_coinflip[ctx.author.id] = {"amount": amount, "choice": choice, "currency": currency}

    embed = discord.Embed(
        title=f"🪙 Coinflip ({currency.upper()})",
        description=f"You chose `{choice}`, result: `{result}`",
        color=discord.Color.green() if win else discord.Color.red())

    # Format outcome message with correct currency
    if win:
        outcome_text = f"🏆 Outcome: **YOU WON** `{payout:.3f} {currency.upper()}` (Net {net:.3f} {currency.upper()})"
    else:
        outcome_text = f"💥 Outcome: **You lost** `{amount_val:.3f} {currency.upper()}` (Net -{amount_val:.3f} {currency.upper()})"

    embed.add_field(name="Result", value=outcome_text, inline=False)
    embed.add_field(
        name="PF Proof",
        value=
        f"server_hash: `{st['server_hash']}`\nclient_seed: `{st['client_seed']}`\nnonce: `{used_nonce}`",
        inline=False)
    embed.set_footer(
        text=(
            "Verify with !coinflip_verify <server_seed> <client_seed> <nonce> | "
            "Reroll with !coinflip_reroll • House edge: 1%"
        )
    )
    await ctx.send(embed=embed)


@bot.command(name="coinflip_reroll", aliases=["cf_reroll"])
async def coinflip_reroll_cmd(ctx):
    last = _last_coinflip.get(ctx.author.id)
    if not last:
        return await ctx.send("❌ No previous coinflip found for reroll.")
    currency = last.get("currency", "qc")
    await coinflip_cmd(ctx, last["amount"], last["choice"], currency)


@bot.command(name="coinflip_verify", aliases=["cf_verify"])
async def coinflip_verify_cmd(ctx, server_seed: str, client_seed: str,
                              nonce: int):
    rng = _pf_hmac_int(server_seed.strip(),
                       f"{client_seed.strip()}:{int(nonce)}")
    result = "heads" if (rng % 2 == 0) else "tails"
    await ctx.send(f"✅ Coinflip verify: nonce {nonce} → `{result}`")


_register_game(
    key="coinflip",
    name="Coinflip",
    aliases=["cf"],
    desc="50/50 coin toss; win pays 2× minus 1%.",
    usage="!coinflip <amount> <heads|tails>",
    emoji="🪙",
    group="Quick bets",
)

# ==============================================================================
# 2) DICE (roll-under; aliases: d)
_dice_pf_state: Dict[int, dict] = {}
_last_dice: Dict[int, dict] = {}


@bot.command(name="dice", aliases=["d", "Dice", "DICE", "D"])
async def dice_cmd(ctx, amount: str, currency: str, target: int):
    # Premium check
    if ctx.guild is None or not is_premium_server(ctx.guild.id):
        embed = discord.Embed(
            title="🚫 Premium Required",
            description="🎲 **Dice** is a premium feature!\n\n"
            f"💰 **Cost:** {PREMIUM_COST_QC} QC per server\n"
            "🌟 **Unlock:** All gambling games\n\n"
            "Use `!premium buy` to activate premium for this server.",
            color=discord.Color.red())
        if ctx.guild is None:
            embed.description = "This command must be used in a server."
        return await ctx.send(embed=embed)

    if not (2 <= target <= 100):
        return await ctx.send("❌ Target must be 2–100.")

    # Normalize currency
    currency = currency.lower().strip()
    if currency not in ("qc", "lc", "sol", "ltc"):
        return await ctx.send("❌ Currency must be 'qc', 'lc', 'sol' or 'ltc'. Usage: !dice <amount> <qc/lc/sol/ltc> <target>")

    # Convert SOL/LTC to QC/LC if needed (similar to coinflip)
    if currency == "sol":
        sol_amount = float(amount) if amount.lower() != "all" else _resolve_amount_or_all(amount, ctx.author.id) / 1000
        amount_val = sol_amount * 1000
        currency = "qc"
    elif currency == "ltc":
        if amount.lower() == "all":
            amount_val = _resolve_amount_or_all_lc(amount, ctx.author.id)
        else:
            from litecoin_utils import fetch_ltc_price
            ltc_price = fetch_ltc_price()
            if not ltc_price:
                return await ctx.send("❌ Unable to fetch LTC price. Try again later.")
            async with aiohttp.ClientSession() as session:
                prices = await fetch_sol_price(session, ["usd"])
                sol_price = float(prices.get("usd", 0))
            if not sol_price:
                return await ctx.send("❌ Unable to fetch SOL price. Try again later.")
            ltc_amount = float(amount)
            usd_value = ltc_amount * float(ltc_price)
            qc_usd_value = 0.001 * sol_price
            amount_val = usd_value / qc_usd_value
        currency = "lc"
    else:
        if currency == "qc":
            amount_val = _resolve_amount_or_all(amount, ctx.author.id)
        else:  # LC
            amount_val = _resolve_amount_or_all_lc(amount, ctx.author.id)

    # Get balance for the currency
    u = fetch_user(ctx.author.id)
    if currency == "qc":
        balance = u["balance"]
    else:  # LC
        balance = u.get("lc_balance", 0.0)

    if balance < amount_val or amount_val <= 0:
        return await ctx.send(f"❌ Insufficient {currency.upper()} or invalid amount.")

    # Update balances based on currency
    if currency == "qc":
        update_balance(ctx.author.id, -amount_val)
        update_balance(bot.user.id, amount_val)
    else:  # LC
        update_lc_balance(ctx.author.id, -amount_val)
        update_lc_balance(bot.user.id, amount_val)

    update_stats(ctx.author.id, total_wagered=amount_val)

    # Log the wager transaction
    try:
        from database import log_transaction
        log_transaction(user_id=ctx.author.id,
                        transaction_type="game_wager",
                        amount_qc=-amount_val,
                        game_name="dice",
                        game_details={
                            "wager": amount_val,
                            "target": target
                        })
    except Exception as e:
        log.warning("Failed to log dice wager transaction: %s", e)

    st = _pf_get_or_create(_dice_pf_state, ctx.author.id)
    used_nonce = st["nonce"]
    rng = _pf_hmac_int(st["server_seed"], f"{st['client_seed']}:{used_nonce}")
    st["nonce"] += 1

    roll = (rng % 100) + 1
    # Max-lose override (~80% lose chance)
    try:
        if int(ctx.author.id) in RIG_MAX_LOSE:
            import random as _r
            if _r.random() < 0.8:
                # Force a losing roll just above target, within 1..100
                roll = min(100, max(1, target + 1))
    except Exception:
        pass
    win = (roll <= target)
    odds = target / 100.0
    dyn_edge = _dynamic_house_edge_for(ctx.author.id)
    payout_mult = (1 / odds) * (1 - dyn_edge)
    payout = amount_val * payout_mult if win else 0.0
    net = payout - amount_val

    if win and payout > 0:
        # --- MODIFIED PART ---
        if not can_bot_cover_payout(payout, currency):
            # Refund wager in the correct currency
            if currency == "lc":
                update_lc_balance(ctx.author.id, amount_val)
                update_lc_balance(bot.user.id, -amount_val)
            else: # qc
                update_balance(ctx.author.id, amount_val)
                update_balance(bot.user.id, -amount_val)
            return await ctx.send(f"❌ Bot can't cover payout of {payout:.3f} {currency.upper()}. Wager refunded.")

        if currency == "lc":
            update_lc_balance(ctx.author.id, payout)
            update_lc_balance(bot.user.id, -payout)
        else: # qc
            update_balance(ctx.author.id, payout)
            update_balance(bot.user.id, -payout)
        # --- END MODIFIED PART ---
        update_stats(ctx.author.id, net_profit_loss=net)

        # Log the win transaction
        try:
            from database import log_transaction
            log_transaction(user_id=ctx.author.id,
                            transaction_type="game_win",
                            amount_qc=payout if currency == "qc" else 0,
                            amount_lc=payout if currency == "lc" else 0,
                            game_name="dice",
                            game_details={
                                "wager": amount_val,
                                "payout": payout,
                                "roll": roll,
                                "target": target,
                                "win": True
                            })
        except Exception as e:
            log.warning("Failed to log dice win transaction: %s", e)
    else:
        update_stats(ctx.author.id, net_profit_loss=-amount_val)

        # Log the loss transaction
        try:
            from database import log_transaction
            log_transaction(
                user_id=ctx.author.id,
                transaction_type="game_loss",
                amount_qc=0,  # No payout on loss
                game_name="dice",
                game_details={
                    "wager": amount_val,
                    "roll": roll,
                    "target": target,
                    "win": False
                })
        except Exception as e:
            log.warning("Failed to log dice loss transaction: %s", e)

    # Rigging session tracking (best effort)
    try:
        from database import rigging_record_result
        rigging_record_result(ctx.author.id, "win" if win else "loss", amount_val, float(payout))
    except Exception:
        pass

    _last_dice[ctx.author.id] = {"amount": amount, "currency": currency, "target": target}

    embed = discord.Embed(
        title=f"🎲 Dice (Roll-under) - {currency.upper()}",
        description=f"Roll: `{roll}` vs Target: `{target}`",
        color=discord.Color.green() if win else discord.Color.red())
    embed.add_field(name="Result",
                    value=_format_win_embed("Dice", win, False, amount_val,
                                            payout, net),
                    inline=False)
    embed.add_field(
        name="PF Proof",
        value=
        f"server_hash: `{st['server_hash']}`\nclient_seed: `{st['client_seed']}`\nnonce: `{used_nonce}`",
        inline=False)
    embed.set_footer(
        text=(
            "Verify with !dice_verify <server_seed> <client_seed> <nonce> <target> | "
            "Reroll with !d_reroll • House edge: 1%"
        )
    )
    await ctx.send(embed=embed)


@bot.command(name="d_reroll", aliases=["dice_reroll"])
async def dice_reroll_cmd(ctx):
    last = _last_dice.get(ctx.author.id)
    if not last:
        return await ctx.send("❌ No previous dice roll found for reroll.")
    await dice_cmd(ctx, str(last["amount"]), last.get("currency", "qc"), last["target"])


@bot.command(name="dice_verify", aliases=["d_verify"])
async def dice_verify_cmd(ctx, server_seed: str, client_seed: str, nonce: int,
                          target: int):
    rng = _pf_hmac_int(server_seed.strip(),
                       f"{client_seed.strip()}:{int(nonce)}")
    roll = (rng % 100) + 1
    win = (roll <= target)
    await ctx.send(
        f"✅ Dice verify: nonce {nonce} → roll `{roll}` • Win vs {target}: {win}"
    )


_register_game(
    key="dice",
    name="Dice (Roll-under)",
    aliases=["d"],
    desc=
    "Pick target 2–100; win if roll ≤ target. Payout scales by odds, minus 1%.",
    usage="!dice <amount> <target>",
    emoji="🎲",
    group="Quick bets",
)

# ==============================================================================
# 3) BLACKJACK (interactive; aliases: bj)
_blackjack_pf_state: Dict[int, dict] = {}
_last_blackjack: Dict[int, dict] = {}
_blackjack_sessions: Dict[int, dict] = {}

# Global font magnification for blackjack board rendering
BJ_FONT_MULT: float = 13.0
BJ_CARD_BASE_W = 110
BJ_CARD_BASE_H = 200


def _bj_draw_value(server_seed: str, client_seed: str, nonce: int) -> int:
    return (_pf_hmac_int(server_seed, f"{client_seed}:{nonce}") % 13) + 1


def _bj_score(vals: List[int]) -> int:
    """Blackjack hand score with proper Ace handling (1 or 11)."""
    if not vals:
        return 0
    total = 0
    aces = 0
    for v in vals:
        if v == 1:
            aces += 1
            total += 1
        else:
            total += min(v, 10)
    # Promote aces to 11 where possible
    while aces > 0 and total + 10 <= 21:
        total += 10
        aces -= 1
    return total


def _bj_draw_card(state: dict) -> tuple[int, int]:
    """Return (rank, suit_idx) where rank is 1..13 and suit_idx in 0..3.
    suit is derived deterministically from seeds and the current nonce."""
    rank = _bj_draw_value(state["server_seed"], state["client_seed"],
                          state["nonce"])
    # derive suit from a separate HMAC using same nonce with a suffix
    suit_int = _pf_hmac_int(state["server_seed"],
                            f"{state['client_seed']}:{state['nonce']}:s") % 4
    state["nonce"] += 1
    return rank, suit_int


def _bj_render_embed(user_id: int, reveal: bool = False) -> discord.Embed:
    s = _blackjack_sessions[user_id]
    e = discord.Embed(title="BlackJack", colour=discord.Colour.dark_green())
    # Build readable card strings
    def hand_to_str(vals: List[int], suits: List[int], *, hide_second: bool) -> str:
        out = []
        for i, v in enumerate(vals):
            if hide_second and i == 1 and not reveal:
                out.append("🂠 Hidden")
                continue
            lbl = _bj_rank_label(v)
            suit_sym, _ = _bj_suit(suits[i] if i < len(suits) else 0)
            out.append(f"{suit_sym} {lbl}")
        return "\n".join(out) if out else "—"

    dealer_total = _bj_score(s["dealer_vals"]) if reveal else 0
    player_total = _bj_score(s["player_vals"]) if s["player_vals"] else 0

    dealer_cards = hand_to_str(s["dealer_vals"], s.get("dealer_suits", []), hide_second=True)
    player_cards = hand_to_str(s["player_vals"], s.get("player_suits", []), hide_second=False)

    e.add_field(name="Dealer's Cards",
                value=f"{dealer_cards}\n\nTotal: {dealer_total if reveal else '?'}",
                inline=True)
    try:
        author = bot.get_user(user_id)
        pname = f"{author.display_name}'s Cards" if author else "Your Cards"
    except Exception:
        pname = "Your Cards"
    e.add_field(name=pname,
                value=f"{player_cards}\n\nTotal: {player_total}",
                inline=True)
    e.set_footer(text=f"Wager: {s['wager']:.3f} QC • House edge: 1%" + (" • DOUBLE" if s.get("doubled") else ""))
    return e


def _bj_rank_label(v: int) -> str:
    v = int(v)
    if v == 1:
        return "A"
    if v == 11:
        return "J"
    if v == 12:
        return "Q"
    if v == 13:
        return "K"
    return str(v)


def _bj_suit(v: int) -> tuple[str, tuple[int, int, int]]:
    # 0 ♥, 1 ♦, 2 ♣, 3 ♠
    if v == 0:
        return "♥", (200, 32, 32)
    if v == 1:
        return "♦", (200, 32, 32)
    if v == 2:
        return "♣", (20, 20, 20)
    return "♠", (20, 20, 20)


def _bj_font_path(bold: bool) -> str | None:
    try:
        fonts_dir = Path(PIL.__file__).resolve().parent / "fonts"
        fname = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
        p = fonts_dir / fname
        if p.exists():
            return str(p)
    except Exception:
        pass
    return None


def _bj_load_font(
        size: int,
        bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load a scalable font from PIL's bundled fonts; fallback to default."""
    path = _bj_font_path(bold)
    if path:
        try:
            return ImageFont.truetype(path, max(1, int(size)))
        except Exception:
            pass
    return ImageFont.load_default()


def _bj_draw_card_img(draw: ImageDraw.ImageDraw,
                      x: int,
                      y: int,
                      rank: int,
                      suit_idx: int,
                      hidden: bool = False,
                      scale: float = 1.0):
    """Draw a casino-style card with drop shadow and corner rank/suit."""
    # Card size scaled by multiplier
    base_scale = max(0.5, float(BJ_FONT_MULT) / 13.0)
    s = max(0.5, scale * base_scale)
    w, h = int(BJ_CARD_BASE_W * s), int(BJ_CARD_BASE_H * s)
    radius = int(12 * s)
    shadow_offset = int(4 * s)
    if hidden:
        # face-down: blue deck back similar to reference
        draw.rounded_rectangle([
            x + shadow_offset, y + shadow_offset, x + w + shadow_offset,
            y + h + shadow_offset
        ],
                               radius,
                               fill=(0, 0, 0))
        draw.rounded_rectangle([x, y, x + w, y + h],
                               radius,
                               fill=(12, 45, 120),
                               outline=(24, 70, 170),
                               width=max(4, int(4 * s)))
        # inner rounded inset
        inset = int(0.12 * w)
        draw.rounded_rectangle(
            [x + inset, y + inset, x + w - inset, y + h - inset],
            int(radius * 0.6),
            fill=(25, 70, 170),
            outline=(70, 110, 210),
            width=max(3, int(3 * s)))
        # small white rounded rectangle symbol at center
        sym_w = int(w * 0.26)
        sym_h = int(h * 0.36)
        sx1 = x + w // 2 - sym_w // 2
        sy1 = y + h // 2 - sym_h // 2
        sx2 = sx1 + sym_w
        sy2 = sy1 + sym_h
        draw.rounded_rectangle([sx1, sy1, sx2, sy2],
                               int(radius * 0.2),
                               fill=(10, 30, 90),
                               outline=(255, 255, 255),
                               width=max(4, int(4 * s)))
        # inner white pip to mimic card back emblem
        pip_inset = max(6, int(6 * s))
        draw.rounded_rectangle([
            sx1 + pip_inset, sy1 + pip_inset, sx2 - pip_inset, sy2 - pip_inset
        ],
                               int(radius * 0.15),
                               outline=(255, 255, 255),
                               width=max(3, int(3 * s)))
        return
    # shadow
    draw.rounded_rectangle([
        x + shadow_offset, y + shadow_offset, x + w + shadow_offset,
        y + h + shadow_offset
    ],
                           radius,
                           fill=(0, 0, 0))
    # card
    draw.rounded_rectangle([x, y, x + w, y + h],
                           radius,
                           fill=(255, 255, 255),
                           outline=(80, 80, 80),
                           width=max(2, int(2 * s)))

    # Fonts sized to card
    rank_size = int(h * 0.30)
    suit_size = int(h * 0.22)
    font = _bj_load_font(rank_size, bold=True)
    suit_font = _bj_load_font(suit_size, bold=True)

    label = _bj_rank_label(
        min(rank, 10) if rank not in (11, 12, 13, 1) else rank)
    glyph, color = _bj_suit(suit_idx)

    # Top-left corner
    draw.text((x + int(0.10 * w), y + int(0.06 * h)),
              label,
              fill=color,
              font=font)
    draw.text((x + int(0.12 * w), y + int(0.32 * h)),
              glyph,
              fill=color,
              font=suit_font)

    # Bottom-right corner (right-aligned)
    try:
        rw = draw.textlength(label, font=font)
    except Exception:
        rw = rank_size // 2
    draw.text((x + w - int(0.10 * w) - rw, y + h - int(0.36 * h)),
              label,
              fill=color,
              font=font)
    draw.text((x + w - int(0.12 * w) - suit_size // 2, y + h - int(0.18 * h)),
              glyph,
              fill=color,
              font=suit_font)
    # draw suit under rank in top-left; actual suit char/color added by caller layer
    # this function will be called by a wrapper that sets the suit glyph


def _bj_render_board_image(user_id: int, headline: str,
                           reveal: bool) -> io.BytesIO:
    s = _blackjack_sessions[user_id]
    # Canvas adapts to card size/spacing
    base_scale = max(0.5, float(BJ_FONT_MULT) / 13.0)
    w_card, h_card = int(BJ_CARD_BASE_W * base_scale), int(BJ_CARD_BASE_H *
                                                           base_scale)
    spacing = int(w_card * 1.35)
    W = max(560, 40 + 3 * spacing)
    H = max(720, int(260 + 2 * h_card + 220 * base_scale))
    # Deep casino green felt background
    img = Image.new("RGB", (W, H), (8, 85, 24))
    d = ImageDraw.Draw(img)
    # Scale board fonts
    title_sz = int(30 * base_scale * 6)
    small_sz = int(22 * base_scale * 6)
    font_title = _bj_load_font(title_sz, bold=True)
    font_small = _bj_load_font(small_sz, bold=True)

    # Top title bar styled like the reference
    bar_h = 70
    d.rounded_rectangle([10, 10, W - 10, 10 + bar_h],
                        14,
                        fill=(35, 122, 255),
                        outline=(10, 40, 120))
    title_text = "Blackjack"
    try:
        tlen = d.textlength(title_text, font=font_title)
    except Exception:
        tlen = len(title_text) * 12
    d.text((W / 2 - tlen / 2, 10 + (bar_h - title_sz) // 2),
           title_text,
           fill=(255, 255, 255),
           font=font_title)

    # Labels
    ps = _bj_score(s["player_vals"])
    ds = _bj_score(s["dealer_vals"]) if reveal else None
    d.text((20, 90), f"Your Hand: {ps}", fill=(255, 255, 255), font=font_small)
    d.text((20, 125),
           f"Dealer's Hand: {ds if ds is not None else '?'}",
           fill=(255, 255, 255),
           font=font_small)

    # Player cards
    d.text((20, 160), "Your cards:", fill=(230, 255, 230), font=font_small)
    x = 20
    for idx, v in enumerate(s["player_vals"]):
        _bj_draw_card_img(d,
                          x,
                          200,
                          v,
                          s["player_suits"][idx],
                          hidden=False,
                          scale=1.0)
        x += spacing

    # Dealer cards
    d.text((20, 420), "Dealer cards:", fill=(230, 255, 230), font=font_small)
    x = 20
    for i, v in enumerate(s["dealer_vals"]):
        hidden = (i == 1 and not reveal)
        _bj_draw_card_img(d,
                          x,
                          460,
                          v,
                          s["dealer_suits"][i] if not hidden else 0,
                          hidden=hidden,
                          scale=1.0)
        x += spacing

    # Bottom summary panel styled like reference
    panel_y = H - int(140 * base_scale)
    panel_r = int(12 * base_scale)
    d.rounded_rectangle([20, panel_y, W - 20, panel_y + int(110 * base_scale)],
                        panel_r,
                        fill=(38, 39, 46),
                        outline=(22, 23, 28))
    summary = [
        f"Your cards: {ps}",
        f"Dealer cards: {ds if ds is not None else '?'}",
        f"Bet Amount: {s['wager']:.2f} QC",
    ]
    d.text((30, panel_y + int(14 * base_scale)),
           "\n".join(summary),
           fill=(220, 220, 225),
           font=font_small)
    # small website mark (bottom-right) like the sample, optional aesthetic
    site_font = _bj_load_font(max(14, int(14 * base_scale)), bold=False)
    site_text = "rushgold.bet"
    try:
        slen = d.textlength(site_text, font=site_font)
    except Exception:
        slen = len(site_text) * 6
    d.text((W - slen - 20, panel_y + int(100 * base_scale)),
           site_text,
           fill=(80, 140, 240),
           font=site_font)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf
async def _bj_edit_message(i_or_ctx, user_id: int, title: str, reveal: bool,
                           view):
    embed = _bj_render_embed(user_id, reveal)
    try:
        if isinstance(i_or_ctx, discord.Interaction):
            if not i_or_ctx.response.is_done():
                await i_or_ctx.response.edit_message(embed=embed, view=view)
            else:
                await i_or_ctx.edit_original_response(embed=embed, view=view)
        else:
            await i_or_ctx.edit_original_response(embed=embed, view=view)
    except Exception:
        try:
            if isinstance(i_or_ctx, discord.Interaction):
                await i_or_ctx.followup.send(embed=embed, view=view)
            else:
                await i_or_ctx.channel.send(embed=embed, view=view)
        except Exception:
            pass
async def _bj_edit_message_with_image(i_or_ctx, user_id: int, title: str,
                                       reveal: bool, view):
    """
    Compatibility wrapper. Currently renders the textual embed update.
    Can be extended to attach the rendered board image if desired.
    """
    await _bj_edit_message(i_or_ctx, user_id, title, reveal, view)


class BlackjackView(discord.ui.View):

    def __init__(self, owner_id: int):
        super().__init__(timeout=90)
        self.owner_id = owner_id
        self.first_action = True

    async def interaction_check(self,
                               interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("❌ Not your game.",
                                                    ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Hit", style=discord.ButtonStyle.primary)
    async def bj_hit(self, interaction: discord.Interaction,
                     button: discord.ui.Button):
        try:
            if not interaction.response.is_done():
                await interaction.response.defer()
        except Exception:
            pass
        s = _blackjack_sessions.get(self.owner_id)
        if not s:
            return await interaction.response.send_message("❌ Session ended.",
                                                           ephemeral=True)
        r, sidx = _bj_draw_card(s)
        s["player_vals"].append(r)
        s.setdefault("player_suits", []).append(sidx)
        self.first_action = False
        player_score = _bj_score(s["player_vals"])
        if player_score > 21:
            # Bust
            await self._settle(interaction, result="lose")
        else:
            await _bj_edit_message_with_image(interaction, self.owner_id,
                                              "Your move…", False, self)

    @discord.ui.button(label="Stand", style=discord.ButtonStyle.secondary)
    async def bj_stand(self, interaction: discord.Interaction,
                       button: discord.ui.Button):
        try:
            if not interaction.response.is_done():
                await interaction.response.defer()
        except Exception:
            pass
        await self._dealer_and_settle(interaction)

    @discord.ui.button(label="Double", style=discord.ButtonStyle.success)
    async def bj_double(self, interaction: discord.Interaction,
                        button: discord.ui.Button):
        try:
            if not interaction.response.is_done():
                await interaction.response.defer()
        except Exception:
            pass
        s = _blackjack_sessions.get(self.owner_id)
        if not s:
            return await interaction.response.send_message("❌ Session ended.",
                                                          ephemeral=True)
        if not self.first_action:
            return await interaction.response.send_message(
                "❌ You can only double on first decision.", ephemeral=True)
        u = fetch_user(self.owner_id)
        if u["balance"] < s["wager"]:
            return await interaction.response.send_message(
                "❌ Not enough QC to double.", ephemeral=True)
        # take additional wager
        update_balance(self.owner_id, -s["wager"])
        update_balance(interaction.client.user.id, s["wager"])
        update_stats(self.owner_id, total_wagered=s["wager"])
        s["wager"] *= 2
        s["doubled"] = True
        # draw one card and stand
        r, sidx = _bj_draw_card(s)
        s["player_vals"].append(r)
        s.setdefault("player_suits", []).append(sidx)
        await self._dealer_and_settle(interaction)

    async def _dealer_and_settle(self, interaction: discord.Interaction):
        try:
            if not interaction.response.is_done():
                await interaction.response.defer()
        except Exception:
            pass
        s = _blackjack_sessions.get(self.owner_id)
        if not s:
            return await interaction.response.send_message("❌ Session ended.",
                                                           ephemeral=True)
        # dealer draws to 17+
        while _bj_score(s["dealer_vals"]) < 17:
            r, sidx = _bj_draw_card(s)
            s["dealer_vals"].append(r)
            s.setdefault("dealer_suits", []).append(sidx)
        # settle
        player = _bj_score(s["player_vals"])
        dealer = _bj_score(s["dealer_vals"])
        if player > 21:
            result = "lose"
        elif dealer > 21 or player > dealer:
            result = "win"
        elif player == dealer:
            result = "push"
        else:
            result = "lose"
        await self._settle(interaction, result=result, reveal=True)

    async def _settle(self,
                      interaction: discord.Interaction,
                      result: str,
                      reveal: bool = True):
        s = _blackjack_sessions.get(self.owner_id)
        if not s:
            try:
                await interaction.response.defer()
            except Exception:
                pass
            return
        wager = s["wager"]
        currency = s.get("currency", "qc").lower()
        if result == "push":
            payout, net = wager, 0.0
            from database import update_balance_by_currency, update_lc_stats
            update_balance_by_currency(self.owner_id, currency, payout)
            update_balance_by_currency(interaction.client.user.id, currency, -payout)
            if currency == "qc":
                update_stats(self.owner_id, net_profit_loss=0.0)
            else:
                update_lc_stats(self.owner_id, net_lc_profit_loss=0.0)
        elif result == "win":
            dyn_edge = _dynamic_house_edge_for(self.owner_id)
            payout = wager * 2 * (1 - dyn_edge)
            net = payout - wager

            # Check bot balance for the correct currency
            if not can_bot_cover_payout(payout, currency):
                # Refund wager in the correct currency
                update_balance_by_currency(self.owner_id, currency, wager)
                update_balance_by_currency(interaction.client.user.id, currency, -wager)
                await interaction.followup.send(f"❌ Bot can't cover payout of {payout:.3f} {currency.upper()}. Wager refunded.")
                return

            update_balance_by_currency(self.owner_id, currency, payout)
            update_balance_by_currency(interaction.client.user.id, currency, -payout)
            if currency == "qc":
                update_stats(self.owner_id, net_profit_loss=net)
            else:
                update_lc_stats(self.owner_id, net_lc_profit_loss=net)
        else:
            payout, net = 0.0, -wager
            if currency == "qc":
                update_stats(self.owner_id, net_profit_loss=-wager)
            else:
                from database import update_lc_stats
                update_lc_stats(self.owner_id, total_lc_wagered=wager)

        e = _bj_render_embed(self.owner_id, reveal=reveal)
        outcome_text = _format_win_embed("Blackjack", result == "win",
                                         result == "push", wager, payout, net, currency.upper())
        e.add_field(name="Result", value=outcome_text, inline=False)
        for c in self.children:
            c.disabled = True
        headline = "Bust!" if result == "lose" and _bj_score(
            s["player_vals"]) > 21 else ("You Win!" if result == "win" else (
                "Push" if result == "push" else "Result"))
        await _bj_edit_message(interaction, self.owner_id, headline, True,
                               self)
        # Also send a clear textual summary below the image
        try:
            await interaction.followup.send(outcome_text)
        except Exception:
            pass
        # Rigging session tracking (best effort)
        try:
            from database import rigging_record_result
            rigging_record_result(self.owner_id, "win" if result == "win" else ("push" if result == "push" else "loss"), float(wager), float(payout))
        except Exception:
            pass

        _blackjack_sessions.pop(self.owner_id, None)


@bot.command(name="blackjack", aliases=["bj"])
async def blackjack_cmd(ctx, amount: str, currency: str = "qc"):
    # Premium check
    if ctx.guild is None or not is_premium_server(ctx.guild.id):
        embed = discord.Embed(
            title="🚫 Premium Required",
            description="🃏 **Blackjack** is a premium feature!\n\n"
            f"💰 **Cost:** {PREMIUM_COST_QC} QC per server\n"
            "🌟 **Unlock:** All gambling games\n\n"
            "Use `!premium buy` to activate premium for this server.",
            color=discord.Color.red())
        if ctx.guild is None:
            embed.description = "This command must be used in a server."
        return await ctx.send(embed=embed)

    try:
        amount_val, currency = _parse_amount_and_currency(f"{amount} {currency}", ctx.author.id)
    except ValueError as e:
        return await ctx.send(f"❌ {e}")
    from database import check_balance_by_currency, update_balance_by_currency, update_lc_stats
    if not check_balance_by_currency(ctx.author.id, currency, amount_val) or amount_val <= 0:
        return await ctx.send(f"❌ Insufficient {currency.upper()} or invalid amount.")

    # take wager up-front
    update_balance_by_currency(ctx.author.id, currency, -amount_val)
    update_balance_by_currency(bot.user.id, currency, amount_val)
    if currency == "qc":
        update_stats(ctx.author.id, total_wagered=amount_val)
    elif currency == "lc":
        update_lc_stats(ctx.author.id, total_lc_wagered=amount_val)

    st = _pf_get_or_create(_blackjack_pf_state, ctx.author.id)
    state = {
        "server_seed": st["server_seed"],
        "client_seed": st["client_seed"],
        "nonce": st["nonce"],
        "wager": float(amount_val),
        "player_vals": [],
        "dealer_vals": [],
        "player_suits": [],
        "dealer_suits": [],
        "doubled": False,
        "currency": currency,
    }
    # initial deal: player, dealer, player, dealer
    r, sidx = _bj_draw_card(state)
    state["player_vals"].append(r)
    state["player_suits"].append(sidx)
    r, sidx = _bj_draw_card(state)
    state["dealer_vals"].append(r)
    state["dealer_suits"].append(sidx)
    r, sidx = _bj_draw_card(state)
    state["player_vals"].append(r)
    state["player_suits"].append(sidx)
    r, sidx = _bj_draw_card(state)
    state["dealer_vals"].append(r)
    state["dealer_suits"].append(sidx)

    # persist nonce back to PF state
    st["nonce"] = state["nonce"]
    _blackjack_sessions[ctx.author.id] = state
    _last_blackjack[ctx.author.id] = {"amount": amount_val, "currency": currency}

    view = BlackjackView(ctx.author.id)
    embed = _bj_render_embed(ctx.author.id, reveal=False)
    try:
        await ctx.send(embed=embed, view=view)
    except discord.Forbidden:
        try:
            await ctx.send("Blackjack started.", view=view)
        except Exception:
            try:
                await ctx.author.send("Blackjack started.", embed=embed)
            except Exception:
                pass


@bot.command(name="bj_reroll", aliases=["blackjack_reroll"])
async def blackjack_reroll_cmd(ctx):
    last = _last_blackjack.get(ctx.author.id)
    if not last:
        return await ctx.send("❌ No previous blackjack found for reroll.")
    await blackjack_cmd(ctx, last["amount"])


@bot.command(name="blackjack_verify", aliases=["bj_verify"])
async def blackjack_verify_cmd(ctx, server_seed: str, client_seed: str,
                               start_nonce: int):
    n = int(start_nonce)
    player_vals: List[int] = []
    while sum(min(c, 10) for c in player_vals) < 17:
        player_vals.append(
            (_pf_hmac_int(server_seed.strip(), f"{client_seed.strip()}:{n}") %
             13) + 1)
        n += 1
    dealer_vals: List[int] = []
    while sum(min(c, 10) for c in dealer_vals) < 17:
        dealer_vals.append(
            (_pf_hmac_int(server_seed.strip(), f"{client_seed.strip()}:{n}") %
             13) + 1)
        n += 1
    end_nonce = n - 1
    p = min(sum(min(c,10) for c in player_vals), 21)
    d = min(sum(min(c,10) for c in dealer_vals), 21)
    push = (p == d and p <= 21)
    win = (p <= 21) and (d > 21 or p > d)
    await ctx.send("✅ Blackjack verify:\n"
                   f"- Player: {[min(c,10) for c in player_vals]} → {p}\n"
                   f"- Dealer: {[min(c,10) for c in dealer_vals]} → {d}\n"
                   f"- Win: {win} • Push: {push}\n"
                   f"- Nonce range: {start_nonce}..{end_nonce}")


_register_game(
    key="blackjack",
    name="Blackjack",
    aliases=["bj"],
    desc="Auto-draw to 17+ vs dealer. Push refunds. 1% cut on wins.",
    usage="!blackjack <amount>",
    emoji="🂡",
    group="Table",
)

# ==============================================================================
# 4) MINES (interactive, PF, 1% house edge)
MINES_HOUSE_EDGE = 0.01
_mines_sessions: Dict[int, dict] = {}
_mines_pf_state: Dict[int, dict] = {}


def mines_pf_new_commitment(user_id: int) -> dict:
    server_seed = secrets.token_hex(32)
    server_hash = hashlib.sha256(server_seed.encode()).hexdigest()
    client_seed = f"{user_id}-{int(time.time())}-{secrets.token_hex(4)}"
    _mines_pf_state[user_id] = {
        "server_seed": server_seed,
        "server_hash": server_hash,
        "client_seed": client_seed,
        "nonce": 0,
    }
    return _mines_pf_state[user_id]


def mines_pf_get_or_create(user_id: int) -> dict:
    return _mines_pf_state.get(user_id) or mines_pf_new_commitment(user_id)


def _mines_place_bombs(user_id: int,
                       bombs: int,
                       total: int = 25) -> tuple[set[int], int]:
    st = mines_pf_get_or_create(user_id)
    used_nonce = st["nonce"]
    picks = set()
    idx = 0
    while len(picks) < bombs:
        h = hmac.new(st["server_seed"].encode(),
                     f"{st['client_seed']}:{used_nonce}:{idx}".encode(),
                     hashlib.sha256).hexdigest()
        for j in range(0, len(h), 8):
            part = h[j:j + 8]
            if len(part) < 8:
                continue
            v = int(part, 16) % total
            picks.add(v)
            if len(picks) >= bombs:
                break
        idx += 1
    st["nonce"] = used_nonce + 1
    return picks, used_nonce


def _mines_probability_safe(k: int, bombs: int, total: int = 25) -> float:
    # Probability of revealing k safe tiles in sequence (without replacement)
    prob = 1.0
    for i in range(k):
        prob *= (total - bombs - i) / (total - i)
    return max(1e-12, prob)


def _mines_multiplier(k: int, bombs: int, total: int = 25) -> float:
    # Fair multiplier = 1 / P(safe k)
    return 1.0 / _mines_probability_safe(k, bombs, total)


class MinesTile(discord.ui.Button):

    def __init__(self, owner_id: int, index: int):
        super().__init__(label="?",
                         style=discord.ButtonStyle.secondary,
                         row=(index // 5))
        self.owner_id = owner_id
        self.index = index

    async def callback(self, interaction: discord.Interaction):
        # Acknowledge quickly to avoid interaction timeout
        try:
            if not interaction.response.is_done():
                await interaction.response.defer()
        except Exception:
            pass
        if interaction.user.id != self.owner_id:
            return await interaction.followup.send("❌ Not your game.", ephemeral=True)
        s = _mines_sessions.get(self.owner_id)
        if not s or s.get("ended"):
            return await interaction.followup.send("❌ Session closed.", ephemeral=True)
        if self.index in s["revealed"]:
            return await interaction.followup.send("ℹ️ Already revealed.", ephemeral=True)

        is_bomb = self.index in s["bombs"]
        s["revealed"].add(self.index)
        if is_bomb:
            s["ended"] = True
            # Loss — update result embed and disable
            await _mines_update_message(interaction,
                                        self.owner_id,
                                        busted=True)
            # record net P/L
            update_stats(self.owner_id, net_profit_loss=-s["wager"])
            # Inform user
            return await interaction.followup.send("💥 Boom! You lost. Session closed.", ephemeral=True)

        # Safe reveal; refresh grid
        await _mines_update_message(interaction, self.owner_id, busted=False)


class MinesCashOut(discord.ui.Button):

    def __init__(self, owner_id: int):
        super().__init__(label="💰 Cash Out",
                         style=discord.ButtonStyle.success,
                         row=2)
        self.owner_id = owner_id

    async def callback(self, interaction: discord.Interaction):
        # Acknowledge quickly; we will follow up with a message/edit
        try:
            if not interaction.response.is_done():
                await interaction.response.defer()
        except Exception:
            pass
        if interaction.user.id != self.owner_id:
            return await interaction.followup.send("❌ Not your game.", ephemeral=True)
        s = _mines_sessions.get(self.owner_id)
        if not s or s.get("ended"):
            return await interaction.followup.send("❌ Session closed.", ephemeral=True)

        safe_count = len([i for i in s["revealed"] if i not in s["bombs"]])
        if safe_count <= 0:
            return await interaction.followup.send(
                "Reveal at least one safe tile first.", ephemeral=True)

        # Guard against duplicate clicks
        if s.get("cashed_out"):
            return await interaction.followup.send("ℹ️ Already cashed out.", ephemeral=True)

        dyn_edge = _dynamic_house_edge_for(self.owner_id)
        mult = _mines_multiplier(safe_count, s["bombs_count"]) * (1.0 - dyn_edge)
        payout = s["wager"] * mult
        currency = s.get("currency", "qc").lower()

        # Check if bot can pay the payout
        if currency == "lc":
            # Bot LC balance is stored on bot user
            bot_row = fetch_user(interaction.client.user.id)
            bot_balance = float(bot_row.get("lc_balance", 0.0))
        else:
            bot_balance = get_bot_qc_balance()
        if bot_balance < payout:
            # Bot can't cover payout - end game and refund ONLY if not already refunded
            if not s.get("refunded", False):
                s["ended"] = True
                s["refunded"] = True

                # EXPLICIT REFUND: User wagered s["wager"] in this currency at start of game
                # We need to give them back exactly that amount
                original_wager = float(s["wager"])

                # Give user back their original wager
                if currency == "lc":
                    from database import update_balance_by_currency
                    update_balance_by_currency(self.owner_id, "lc", original_wager)
                    update_balance_by_currency(interaction.client.user.id, "lc", -original_wager)
                else:
                    update_balance(self.owner_id, original_wager)
                    update_balance(interaction.client.user.id, -original_wager)

                await interaction.followup.send(
                    f"❌ Bot cannot payout {payout:.3f} {currency.upper()} (bot balance: {bot_balance:.3f} {currency.upper()}). "
                    f"Session closed. Your wager of {original_wager:.3f} {currency.upper()} was refunded.",
                    ephemeral=True
                )

                # Notify developers about underfunded bot
                try:
                    if BUG_ROUTE_CHANNEL_ID:
                        chan = bot.get_channel(int(BUG_ROUTE_CHANNEL_ID))
                        if not chan:
                            try:
                                chan = await bot.fetch_channel(int(BUG_ROUTE_CHANNEL_ID))
                            except Exception:
                                chan = None
                        if chan:
                            embed = discord.Embed(
                                title="🚨 Bot Underfunded Alert",
                                description=f"Bot could not complete a mines payout due to insufficient funds.",
                                color=discord.Color.red(),
                                timestamp=discord.utils.utcnow()
                            )
                            embed.add_field(name="Game", value="Mines", inline=True)
                            embed.add_field(name="Required Payout", value=f"{payout:.3f} QC", inline=True)
                            embed.add_field(name="Bot Balance", value=f"{bot_balance:.3f} QC", inline=True)
                            embed.add_field(name="User", value=f"<@{self.owner_id}>", inline=True)
                            embed.add_field(name="Wager Refunded", value=f"{original_wager:.3f} QC", inline=True)
                            embed.add_field(name="Shortage", value=f"{payout - bot_balance:.3f} QC", inline=True)
                            await chan.send(embed=embed)
                except Exception:
                    pass  # Fail silently if dev notification fails
            else:
                await interaction.followup.send("❌ This game has already ended and been refunded.", ephemeral=True)

            # Update the message to show game ended
            await _mines_update_message(interaction,
                                        self.owner_id,
                                        busted=False,
                                        cashed_out=None)
            return

        # Bot can pay - process normal payout in the right currency
        # Mark as ended/cashed out BEFORE moving funds to prevent double payout from rapid clicks
        s["ended"] = True
        s["cashed_out"] = True
        if currency == "lc":
            from database import update_balance_by_currency, update_lc_stats
            update_balance_by_currency(self.owner_id, "lc", payout)
            update_balance_by_currency(interaction.client.user.id, "lc", -payout)
            update_lc_stats(self.owner_id, net_lc_profit_loss=(payout - s["wager"]))
        else:
            update_balance(self.owner_id, payout)
            update_balance(interaction.client.user.id, -payout)
            update_stats(self.owner_id, net_profit_loss=(payout - s["wager"]))
        # s["ended"] already set
        # Always respond to interaction to avoid "interaction failed"
        await interaction.followup.send(
            f"💰 You cashed out `{payout:.3f}` {currency.upper()} (x{mult:.3f}). Session closed.",
            ephemeral=True
        )
        # Then update the original game message best-effort
        try:
            await _mines_update_message(interaction,
                                        self.owner_id,
                                        busted=False,
                                        cashed_out=payout)
        except Exception:
            pass


class MinesView(discord.ui.View):

    def __init__(self, owner_id: int):
        super().__init__(timeout=120)
        self.owner_id = owner_id
        # grid
        for i in range(25):
            self.add_item(MinesTile(owner_id, i))

    async def on_timeout(self):
        for c in self.children:
            c.disabled = True


async def _mines_update_message(i_or_inter,
                                user_id: int,
                                busted: bool,
                                cashed_out: float | None = None):
    s = _mines_sessions.get(user_id)
    if not s:
        return
    # rebuild view reflecting current state
    view = MinesView(user_id)
    for item in view.children:
        if isinstance(item, MinesTile):
            idx = item.index
            if idx in s["revealed"]:
                if idx in s["bombs"]:
                    item.style = discord.ButtonStyle.danger
                    item.label = "💣"
                else:
                    item.style = discord.ButtonStyle.success
                    item.label = "💎"
                item.disabled = True
            else:
                if s.get("ended") and idx in s["bombs"]:
                    item.style = discord.ButtonStyle.danger
                    item.label = "💣"
                    item.disabled = True
                else:
                    item.label = "?"
    if s.get("ended"):
        for item in view.children:
            item.disabled = True  # Disable ALL buttons when game ends

    # Build status embed
    safe_count = len([i for i in s["revealed"] if i not in s["bombs"]])
    dyn_edge = _dynamic_house_edge_for(user_id)
    mult = _mines_multiplier(safe_count, s["bombs_count"]) * (
        1.0 - dyn_edge) if safe_count > 0 else 0.0
    title = "💥 Boom! You lost." if busted else (
        "💰 Cashed Out!" if cashed_out else "💣 Mines")
    if s.get("ended"):
        if cashed_out is not None:
            desc = (f"Wager: `{s['wager']:.3f}` {s.get('currency','qc').upper()}\n"
                    f"Bombs: `{s['bombs_count']}`\n"
                    f"Safe found: `{safe_count}`\n"
                    f"Final payout: `{cashed_out:.3f}` {s.get('currency','qc').upper()} (x{mult:.3f})\n")
        else:
            desc = (f"Wager: `{s['wager']:.3f}` {s.get('currency','qc').upper()}\n"
                    f"Bombs: `{s['bombs_count']}`\n"
                    f"Safe found: `{safe_count}`\n"
                    f"Final multiplier: `x{mult:.3f}` • Payout: `0.000` {s.get('currency','qc').upper()}\n")
    else:
        desc = (f"Wager: `{s['wager']:.3f}` {s.get('currency','qc').upper()}\n"
                f"Bombs: `{s['bombs_count']}`\n"
                f"Safe found: `{safe_count}`\n" +
                (f"Payout now: `{(s['wager']*mult):.3f}` {s.get('currency','qc').upper()} (x{mult:.3f})\n"
                 if safe_count > 0 else ""))
    e = discord.Embed(
        title=title,
        description=desc,
        color=discord.Color.green() if cashed_out else
        (discord.Color.red() if busted else discord.Color.blurple()))
    e.add_field(name="PF Server Hash",
                value=f"`{s['server_hash']}`",
                inline=False)
    e.set_footer(
        text=
        "Provably Fair • HMAC(server_seed, f'{client_seed}:{nonce}') • 1% house edge on wins"
    )

    # Prefer editing the original grid message by stored IDs
    ch_id = s.get("channel_id")
    msg_id = s.get("message_id")
    if ch_id and msg_id:
        try:
            ch = bot.get_channel(int(ch_id))
            if ch is None and isinstance(i_or_inter, discord.Interaction):
                try:
                    ch = await bot.fetch_channel(int(ch_id))
                except Exception:
                    ch = None
            if ch is not None:
                try:
                    msg = await ch.fetch_message(int(msg_id))
                    await msg.edit(embed=e, view=view)
                    return
                except Exception:
                    pass
        except Exception:
            pass
    # Fallback: try to edit via the interaction/message context
    try:
        if isinstance(i_or_inter, discord.Interaction):
            if not i_or_inter.response.is_done():
                await i_or_inter.response.edit_message(embed=e, view=view)
            else:
                await i_or_inter.edit_original_response(embed=e, view=view)
        else:
            await i_or_inter.edit(embed=e, view=view)
    except Exception:
        if isinstance(i_or_inter, discord.Interaction):
            try:
                await i_or_inter.followup.send(embed=e, view=view)
            except Exception:
                pass


class MinesCashOutView(discord.ui.View):

    def __init__(self, owner_id: int):
        super().__init__(timeout=120)
        self.add_item(MinesCashOut(owner_id))


@bot.command(name="mines",
             aliases=["mn", "Mines", "MINES", "Mine", "MINE", "MN"])
async def mines_cmd(ctx, amount: str, currency: str = "qc", bombs: int = 5):
    # Premium check
    if ctx.guild is None or not is_premium_server(ctx.guild.id):
        embed = discord.Embed(
            title="🚫 Premium Required",
            description="💣 **Mines** is a premium feature!\n\n"
            f"💰 **Cost:** {PREMIUM_COST_QC} QC per server\n"
            "🌟 **Unlock:** All gambling games\n\n"
            "Use `!premium buy` to activate premium for this server.",
            color=discord.Color.red())
        if ctx.guild is None:
            embed.description = "This command must be used in a server."
        return await ctx.send(embed=embed)

    # Parse amount and currency
    try:
        amount_val, currency = _parse_amount_and_currency(f"{amount} {currency}", ctx.author.id)
    except ValueError as e:
        return await ctx.send(f"❌ {e}")

    min_bombs = 5 if RIG_ENABLED else 1
    if bombs < min_bombs or bombs >= 25:
        return await ctx.send("❌ Bombs must be between 1 and 24.")

    # Check balance for the specified currency
    from database import check_balance_by_currency
    if not check_balance_by_currency(ctx.author.id, currency, amount_val) or amount_val <= 0:
        return await ctx.send(f"❌ Insufficient {currency.upper()} or invalid amount.")

    # Deduct wager up-front
    from database import update_balance_by_currency, update_lc_stats
    update_balance_by_currency(ctx.author.id, currency, -amount_val)
    update_balance_by_currency(bot.user.id, currency, amount_val)

    # Update stats based on currency
    if currency == "qc":
        update_stats(ctx.author.id, total_wagered=amount_val)
    elif currency == "lc":
        update_lc_stats(ctx.author.id, total_lc_wagered=amount_val)

    # PF bombs placement
    bombs_set, used_nonce = _mines_place_bombs(ctx.author.id, bombs)
    st = mines_pf_get_or_create(ctx.author.id)

    # Create session
    _mines_sessions[ctx.author.id] = {
        "wager": float(amount_val),
        "currency": currency,
        "bombs_count": bombs,
        "bombs": set(bombs_set),
        "revealed": set(),
        "ended": False,
        "server_seed": st["server_seed"],
        "server_hash": st["server_hash"],
        "client_seed": st["client_seed"],
        "nonce_used": used_nonce,
    }

    view = MinesView(ctx.author.id)
    e = discord.Embed(
        title="💣 Mines",
        description=
        (f"Wager: `{amount_val:.3f}` {currency.upper()}\nBombs: `{bombs}`\nClick tiles to reveal. Use the Cash Out button below any time. House edge: 1%."
         ),
        color=discord.Color.blurple())
    e.add_field(name="PF Server Hash",
                value=f"`{st['server_hash']}`",
                inline=False)
    msg = await ctx.send(embed=e, view=view)
    # separate cash-out control to avoid 25-item limit on the grid view
    await ctx.send(view=MinesCashOutView(ctx.author.id))
    # store message/channel to allow reliable edits after interactions
    try:
        sref = _mines_sessions.get(ctx.author.id)
        if sref is not None:
            sref["channel_id"] = ctx.channel.id
            sref["message_id"] = msg.id
    except Exception:
        pass


@bot.command(name="mines_verify", aliases=["mn_verify"])
async def mines_verify_cmd(ctx, server_seed: str, client_seed: str, nonce: int,
                           bombs: int):
    # Recompute bombs indices
    picks = set()
    idx = 0
    total = 25
    while len(picks) < int(bombs):
        h = hmac.new(server_seed.encode(),
                     f"{client_seed}:{int(nonce)}:{idx}".encode(),
                     hashlib.sha256).hexdigest()
        for j in range(0, len(h), 8):
            part = h[j:j + 8]
            if len(part) < 8:
                continue
            v = int(part, 16) % total
            picks.add(v)
            if len(picks) >= int(bombs):
                break
        idx += 1
    await ctx.send(f"✅ Mines verify: bombs at indexes {sorted(list(picks))}")
_register_game(
    key="mines",
    name="Mines",
    aliases=["mn"],
    desc="Reveal safe tiles and cash out anytime. Bomb ends game. 1% edge.",
    usage="!mines <amount> <qc/lc/sol/ltc> [bombs=5]",
    emoji="💣",
    group="Machines",
)
@bot.command(name="mines_payout", aliases=["mp"])
async def mines_payout_cmd(ctx, bombs: int = 5):
    """
    Show Mines multipliers for a given bombs count (1% house edge included).
    Usage: !mines_payout [bombs]
    """
    if bombs < 1 or bombs >= 25:
        return await ctx.send("❌ Bombs must be between 1 and 24.")
    total = 25
    max_safe = total - bombs
    lines = []
    for k in range(1, max_safe + 1):
        fair = _mines_multiplier(k, bombs, total)
        edge = fair * (1.0 - MINES_HOUSE_EDGE)
        lines.append((k, edge))

    # split into two columns for readability
    mid = (len(lines) + 1) // 2
    left = "\n".join([f"{k:>2} safe → x{m:.3f}" for k, m in lines[:mid]])
    right = "\n".join([f"{k:>2} safe → x{m:.3f}" for k, m in lines[mid:]])

    e = discord.Embed(
        title="💣 Mines Payouts",
        description=f"Bombs: `{bombs}` • Cells: `{total}` • House edge: `1%`",
        color=discord.Color.gold())
    e.add_field(name="Steps (A)", value=left or "—", inline=True)
    e.add_field(name="Steps (B)", value=right or "—", inline=True)
    e.set_footer(text="Multiplier at cash out = fair × (1−1%)")
    await ctx.send(embed=e)


# Hi-Lo game provably fair state
_hilo_pf_state: Dict[int, dict] = {}
_last_hilo: Dict[int, dict] = {}

@bot.command(name="hilo", aliases=["hl"])
async def hilo_cmd(ctx, amount: str, guess: str, currency: str = "qc"):
    guess = guess.lower().strip()
    if guess not in ("higher", "lower"):
        return await ctx.send("❌ Guess must be 'higher' or 'lower'.")
    try:
        amount_val, currency = _parse_amount_and_currency(f"{amount} {currency}", ctx.author.id)
    except ValueError as e:
        return await ctx.send(f"❌ {e}")
    from database import check_balance_by_currency, update_balance_by_currency, update_lc_stats
    if not check_balance_by_currency(ctx.author.id, currency, amount_val) or amount_val <= 0:
        return await ctx.send(f"❌ Insufficient {currency.upper()} or invalid amount.")

    update_balance_by_currency(ctx.author.id, currency, -amount_val)
    update_balance_by_currency(bot.user.id, currency, amount_val)
    if currency == "qc":
        update_stats(ctx.author.id, total_wagered=amount_val)
    else:
        update_lc_stats(ctx.author.id, total_lc_wagered=amount_val)

    st = _pf_get_or_create(_hilo_pf_state, ctx.author.id)
    used_nonce = st["nonce"]
    draw = (_pf_hmac_int(st["server_seed"],
                         f"{st['client_seed']}:{used_nonce}") % 13) + 1
    st["nonce"] += 1

    win = False if draw == 7 else ((guess == "higher" and draw > 7) or
                                   (guess == "lower" and draw < 7))
    dyn_edge = _dynamic_house_edge_for(ctx.author.id)
    payout = amount_val * 2 * (1 - dyn_edge) if win else 0.0
    net = payout - amount_val

    if win and payout > 0:
        if not _ensure_funds_or_refund(ctx, ctx.author.id, amount_val, payout):
            return await ctx.send("❌ Bot can't cover payout. Wager refunded.")
        update_balance_by_currency(ctx.author.id, currency, payout)
        update_balance_by_currency(bot.user.id, currency, -payout)
        if currency == "qc":
            update_stats(ctx.author.id, net_profit_loss=net)
        else:
            update_lc_stats(ctx.author.id, net_lc_profit_loss=net)
    else:
        if currency == "qc":
            update_stats(ctx.author.id, net_profit_loss=-amount_val)
        else:
            update_lc_stats(ctx.author.id, total_lc_wagered=amount_val)

    # Rigging session tracking (best effort)
    try:
        from database import rigging_record_result
        rigging_record_result(ctx.author.id, "win" if win else "loss", amount_val, float(payout))
    except Exception:
        pass

    _last_hilo[ctx.author.id] = {"amount": amount_val, "guess": guess, "currency": currency}

    embed = discord.Embed(
        title="⬆⬇ Hi-Lo",
        description=f"Card: `{min(draw,10)}` (raw {draw}) vs guess `{guess}`",
        color=discord.Color.green() if win else discord.Color.red())
    embed.add_field(name="Result",
                    value=_format_win_embed("Hi-Lo", win, False, amount_val,
                                            payout, net, currency),
                    inline=False)
    embed.add_field(
        name="PF Proof",
        value=
        f"server_hash: `{st['server_hash']}`\nclient_seed: `{st['client_seed']}`\nnonce: `{used_nonce}`",
        inline=False)
    embed.set_footer(
        text=
        "Verify with !hilo_verify <server_seed> <client_seed> <nonce> | Reroll with !hl_reroll • House edge: 1%"
    )
    await ctx.send(embed=embed)


@bot.command(name="hl_reroll", aliases=["hilo_reroll"])
async def hilo_reroll_cmd(ctx):
    last = _last_hilo.get(ctx.author.id)
    if not last:
        return await ctx.send("❌ No previous Hi-Lo found for reroll.")
    await hilo_cmd(ctx, last["amount"], last["guess"])


@bot.command(name="hilo_verify", aliases=["hl_verify"])
async def hilo_verify_cmd(ctx, server_seed: str, client_seed: str, nonce: int):
    draw = (_pf_hmac_int(server_seed.strip(),
                         f"{client_seed.strip()}:{int(nonce)}") % 13) + 1
    await ctx.send(
        f"✅ Hi-Lo verify: nonce {nonce} → raw card {draw} (score {min(draw,10)})"
    )


_register_game(
    key="hilo",
    name="Hi‑Lo",
    aliases=["hl"],
    desc="Guess higher/lower than 7 (7 loses). Win pays 2× minus 1%.",
    usage="!hilo <amount> <higher|lower>",
    emoji="🔼",
    group="Quick bets",
)
# ==============================================================================
# 5) ROULETTE (aliases: roulette, r)
_roulette_pf_state: Dict[int, dict] = {}
_last_roulette: Dict[int, dict] = {}

_ROUGE = {1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36}


@bot.command(name="roulette", aliases=["r"])
async def roulette_cmd(ctx, amount: str, bet: str, currency: str = "qc"):
    # Premium check
    if ctx.guild is None or not is_premium_server(ctx.guild.id):
        embed = discord.Embed(
            title="🚫 Premium Required",
            description="🎡 **Roulette** is a premium feature!\n\n"
            f"💰 **Cost:** {PREMIUM_COST_QC} QC per server\n"
            "🌟 **Unlock:** All gambling games\n\n"
            "Use `!premium buy` to activate premium for this server.",
            color=discord.Color.red())
        if ctx.guild is None:
            embed.description = "This command must be used in a server."
        return await ctx.send(embed=embed)
    bet = bet.lower().strip()
    currency = (currency or "qc").lower().strip()
    # Allow flexible argument order: !r 0.01 lc red
    valid_currencies = {"qc", "lc", "sol", "ltc"}
    valid_simple = {"red", "black", "even", "odd"}
    # If user put currency in bet and bet in currency position, swap
    if bet in valid_currencies and (currency in valid_simple or currency.isdigit()):
        bet, currency = currency, bet
    try:
        amount_val, currency = _parse_amount_and_currency(f"{amount} {currency}", ctx.author.id)
    except ValueError as e:
        return await ctx.send(f"❌ {e}")
    from database import check_balance_by_currency
    if not check_balance_by_currency(ctx.author.id, currency, amount_val) or amount_val <= 0:
        return await ctx.send(f"❌ Insufficient {currency.upper()} or invalid amount.")

    valid_simple = {"red", "black", "even", "odd"}
    num_bet: Optional[int] = None
    if bet not in valid_simple:
        try:
            nb = int(bet)
            if 0 <= nb <= 36:
                num_bet = nb
            else:
                return await ctx.send("❌ Number bet must be 0–36.")
        except:
            return await ctx.send(
                "❌ Bet must be red/black/even/odd or a number 0–36.")

    from database import update_balance_by_currency, update_lc_stats
    update_balance_by_currency(ctx.author.id, currency, -amount_val)
    update_balance_by_currency(bot.user.id, currency, amount_val)
    if currency == "qc":
        update_stats(ctx.author.id, total_wagered=amount_val)
    elif currency == "lc":
        update_lc_stats(ctx.author.id, total_lc_wagered=amount_val)

    st = _pf_get_or_create(_roulette_pf_state, ctx.author.id)
    used_nonce = st["nonce"]
    raw = _pf_hmac_int(st["server_seed"], f"{st['client_seed']}:{used_nonce}")
    st["nonce"] += 1

    result_num = raw % 37
    # Max-lose override (~80% lose chance) by forcing a losing color/evenodd or wrong number
    try:
        if int(ctx.author.id) in RIG_MAX_LOSE:
            import random as _r
            if _r.random() < 0.8:
                if num_bet is not None:
                    # Force a number that is not the bet
                    result_num = (num_bet + 1) % 37
                else:
                    # Flip to a losing simple outcome by adjusting parity/color via small delta
                    if bet in ("red", "black"):
                        # Move to any of the opposite color set
                        pool = list(_ROUGE) if bet == "black" else [n for n in range(0,37) if n not in _ROUGE]
                        result_num = pool[_r.randint(0, len(pool)-1)]
                    elif bet in ("even", "odd"):
                        if bet == "even":
                            pool = [n for n in range(1,37) if n % 2 == 1]
                        else:
                            pool = [n for n in range(2,37) if n % 2 == 0]
                        result_num = pool[_r.randint(0, len(pool)-1)]
    except Exception:
        pass
    color = "red" if result_num in _ROUGE else (
        "black" if result_num != 0 else "green")
    evenodd = ("even" if result_num != 0 and result_num % 2 == 0 else
               ("odd" if result_num % 2 == 1 else "zero"))

    if num_bet is not None:
        win = (result_num == num_bet)
        dyn_edge = _dynamic_house_edge_for(ctx.author.id)
        payout = amount_val * 36 * (1 - dyn_edge) if win else 0.0
    else:
        win = (bet == color) if bet in ("red", "black") else (bet == evenodd)
        dyn_edge = _dynamic_house_edge_for(ctx.author.id)
        payout = amount_val * 2 * (1 - dyn_edge) if win else 0.0

    net = payout - amount_val

    if win and payout > 0:
        # Check bot balance for the correct currency
        if not can_bot_cover_payout(payout, currency):
            # Refund wager in the correct currency
            update_balance_by_currency(ctx.author.id, currency, amount_val)
            update_balance_by_currency(bot.user.id, currency, -amount_val)
            return await ctx.send(f"❌ Bot can't cover payout of {payout:.3f} {currency.upper()}. Wager refunded.")

        update_balance_by_currency(ctx.author.id, currency, payout)
        update_balance_by_currency(bot.user.id, currency, -payout)
        if currency == "qc":
            update_stats(ctx.author.id, net_profit_loss=net)
        elif currency == "lc":
            update_lc_stats(ctx.author.id, net_lc_profit_loss=net)
    else:
        if currency == "qc":
            update_stats(ctx.author.id, net_profit_loss=-amount_val)
        elif currency == "lc":
            update_lc_stats(ctx.author.id, total_lc_wagered=amount_val)

    _last_roulette[ctx.author.id] = {"amount": amount_val, "bet": bet, "currency": currency}

    embed = discord.Embed(
        title="🎡 Roulette",
        description=
        f"Result: `{result_num}` ({color}, {evenodd}) • Your bet: `{bet}`",
        color=discord.Color.green() if win else discord.Color.red())
    embed.add_field(name="Result",
                    value=_format_win_embed("Roulette", win, False, amount_val,
                                            payout, net, currency),
                    inline=False)
    embed.add_field(
        name="PF Proof",
        value=
        f"server_hash: `{st['server_hash']}`\nclient_seed: `{st['client_seed']}`\nnonce: `{used_nonce}`",
        inline=False)
    embed.set_footer(
        text=
        "Verify with !roulette_verify <server_seed> <client_seed> <nonce> <bet> | Reroll with !r_reroll • House edge: 1%"
    )
    await ctx.send(embed=embed)


@bot.command(name="r_reroll", aliases=["roulette_reroll"])
async def roulette_reroll_cmd(ctx):
    last = _last_roulette.get(ctx.author.id)
    if not last:
        return await ctx.send("❌ No previous roulette found for reroll.")
    await roulette_cmd(ctx, last["amount"], last["bet"])


@bot.command(name="roulette_verify", aliases=["r_verify"])
async def roulette_verify_cmd(ctx, server_seed: str, client_seed: str,
                              nonce: int, bet: str):
    raw = _pf_hmac_int(server_seed.strip(),
                       f"{client_seed.strip()}:{int(nonce)}")
    result_num = raw % 37
    color = "red" if result_num in _ROUGE else (
        "black" if result_num != 0 else "green")
    evenodd = ("even" if result_num != 0 and result_num % 2 == 0 else
               ("odd" if result_num % 2 == 1 else "zero"))
    await ctx.send(
        f"✅ Roulette verify: nonce {nonce} → `{result_num}` ({color}, {evenodd})"
    )


_register_game(
    key="roulette",
    name="Roulette",
    aliases=["r"],
    desc=
    "Bet red/black/even/odd or a single number. Wins pay standard odds minus 1%.",
    usage="!roulette <amount> <red|black|even|odd|0-36>",
    emoji="🎡",
    group="Table",
)

# ==============================================================================
# 7) WHEEL (aliases: wheel, wh) — tuned for ~1% edge
_wheel_pf_state: Dict[int, dict] = {}
_last_wheel: Dict[int, dict] = {}

# Uniform segments sum to 6.0 → mean=1.0 → net EV≈0.99 after 1% cut
_WHEEL_SEGMENTS = [0.2, 0.4, 0.7, 1.0, 1.6, 2.1]


@bot.command(name="wheel", aliases=["wh"])
async def wheel_cmd(ctx, amount: str, currency: str = "qc"):
    # Parse amount and currency
    try:
        amount_val, currency = _parse_amount_and_currency(f"{amount} {currency}", ctx.author.id)
    except ValueError as e:
        return await ctx.send(f"❌ {e}")

    # Check balance for the specified currency
    from database import check_balance_by_currency
    if not check_balance_by_currency(ctx.author.id, currency, amount_val) or amount_val <= 0:
        return await ctx.send(f"❌ Insufficient {currency.upper()} or invalid amount.")

    # Deduct wager and update stats
    from database import update_balance_by_currency, update_lc_stats
    update_balance_by_currency(ctx.author.id, currency, -amount_val)
    update_balance_by_currency(bot.user.id, currency, amount_val)

    # Update stats based on currency
    if currency == "qc":
        update_stats(ctx.author.id, total_wagered=amount_val)
    elif currency == "lc":
        update_lc_stats(ctx.author.id, total_lc_wagered=amount_val)

    st = _pf_get_or_create(_wheel_pf_state, ctx.author.id)
    used_nonce = st["nonce"]
    idx = _pf_hmac_int(
        st["server_seed"],
        f"{st['client_seed']}:{used_nonce}") % len(_WHEEL_SEGMENTS)
    st["nonce"] += 1

    seg = _WHEEL_SEGMENTS[idx]
    # Max-lose override (~80% lose chance): force lowest segment
    try:
        if int(ctx.author.id) in RIG_MAX_LOSE:
            import random as _r
            if _r.random() < 0.8:
                seg = min(_WHEEL_SEGMENTS)
    except Exception:
        pass
    dyn_edge = _dynamic_house_edge_for(ctx.author.id)
    payout = amount_val * seg * (1 - dyn_edge)
    net = payout - amount_val
    win = payout > 0

    if win:
        # Check bot balance for the correct currency
        if not can_bot_cover_payout(payout, currency):
            # Refund wager in the correct currency
            update_balance_by_currency(ctx.author.id, currency, amount_val)
            update_balance_by_currency(bot.user.id, currency, -amount_val)
            return await ctx.send(f"❌ Bot can't cover payout of {payout:.3f} {currency.upper()}. Wager refunded.")

        update_balance_by_currency(ctx.author.id, currency, payout)
        update_balance_by_currency(bot.user.id, currency, -payout)

        # Update stats based on currency
        if currency == "qc":
            update_stats(ctx.author.id, net_profit_loss=net)
        elif currency == "lc":
            update_lc_stats(ctx.author.id, total_lc_wagered=amount_val)
    else:
        if currency == "qc":
            update_stats(ctx.author.id, net_profit_loss=-amount_val)
        elif currency == "lc":
            update_lc_stats(ctx.author.id, total_lc_wagered=amount_val)

    _last_wheel[ctx.author.id] = {"amount": amount_val, "currency": currency}

    embed = discord.Embed(title="🛞 Wheel",
                          description=f"Multiplier landed: `{seg:.2f}×`",
                          color=discord.Color.green())
    embed.add_field(name="Result",
                    value=_format_win_embed("Wheel", win, False, amount_val,
                                            payout, net, currency),
                    inline=False)
    embed.add_field(
        name="PF Proof",
        value=
        f"server_hash: `{st['server_hash']}`\nclient_seed: `{st['client_seed']}`\nnonce: `{used_nonce}`",
        inline=False)
    embed.set_footer(
        text=
        "Verify with !wheel_verify <server_seed> <client_seed> <nonce> | Reroll with !wh_reroll • House edge: 1%"
    )
    await ctx.send(embed=embed)


@bot.command(name="wh_reroll", aliases=["wheel_reroll"])
async def wheel_reroll_cmd(ctx):
    last = _last_wheel.get(ctx.author.id)
    if not last:
        return await ctx.send("❌ No previous wheel found for reroll.")
    await wheel_cmd(ctx, last["amount"], last.get("currency", "qc"))


@bot.command(name="wheel_verify", aliases=["wh_verify"])
async def wheel_verify_cmd(ctx, server_seed: str, client_seed: str,
                           nonce: int):
    idx = _pf_hmac_int(
        server_seed.strip(),
        f"{client_seed.strip()}:{int(nonce)}") % len(_WHEEL_SEGMENTS)
    seg = _WHEEL_SEGMENTS[idx]
    await ctx.send(f"✅ Wheel verify: nonce {nonce} → `{seg:.2f}×`")


_register_game(
    key="wheel",
    name="Wheel",
    aliases=["wh"],
    desc="Spin and land a multiplier. Uniform segments tuned for ~1% edge.",
    usage="!wheel <amount> <qc/lc/sol/ltc>",
    emoji="🛞",
    group="Machines",
)

# (Legacy static mines removed and replaced with interactive version above)


# ==============================================================================
# GAMES CATALOG (Compact, Pretty, Includes KENO and LIMBO)
@bot.command(name="games",
             aliases=[
                 "Games", "GAMES", "game", "Game", "GAME", "casino", "Casino",
                 "CASINO"
             ])
async def games_cmd(ctx):
    # Check if server has premium access
    if not is_premium_server(ctx.guild.id):
        embed = discord.Embed(
            title="🎮 Casino & Games - PREMIUM REQUIRED 🔒",
            description=
            "🚫 **Premium Required** - All gambling games are locked",
            color=discord.Color.red())
        embed.add_field(
            name="💰 **Cost & Activation**",
            value=f"💰 **Cost:** {PREMIUM_COST_QC} QC per server\n"
            "🌟 **Unlock:** Use `!premium buy` to activate\n"
            "🎰 **Games:** Slots, Dice, Keno, Mines, Blackjack, Limbo\n"
            "💡 **Tip:** Premium unlocks **ALL** games for the entire server!",
            inline=False)
        embed.set_footer(text="🚀 Premium features available for purchase!")
        return await ctx.send(embed=embed)

    # Group by category for readability
    groups = {}
    for key, info in _GAME_DESCRIPTIONS.items():
        groups.setdefault(info["group"], []).append(
            (info["emoji"], info["name"], info["aliases"], info["desc"],
             info["usage"]))

    embed = discord.Embed(
        title="🎮 Quanta Casino — Games Catalog",
        description=
        "Provably Fair • 1% baseline edge (some games slightly house-favored)",
        color=discord.Color.gold())

    # Order groups
    order = ["Quick bets", "Table", "Machines", "Special"]
    # Add Keno and Limbo callouts at top
    embed.add_field(
        name="🎯 Keno (1% edge)",
        value=
        "Command: `!keno` — Pick 6 numbers (1–40), 8 drawn, payouts up to 800× minus 1%.",
        inline=False)
    embed.add_field(
        name="🚀 Limbo (1% edge)",
        value=
        "Command: `!limbo <amount> <qc/lc/sol/ltc>` — Set target (e.g., 2.00×). Win chance scales, wins pay target× minus 1%.",
        inline=False)

    for grp in order:
        if grp not in groups:
            continue
        lines = []
        for emoji, name, aliases, desc, usage in groups[grp]:
            alias_str = ", ".join(aliases) if aliases else "—"
            lines.append(
                f"{emoji} {name} ({alias_str}) — {desc}\nUsage: `{usage}`")
        if lines:
            embed.add_field(name=f"{grp}",
                            value="\n\n".join(lines),
                            inline=False)

    embed.set_footer(
        text=
        "Use !help for wallet & on-chain commands • Set client seeds where supported for PF."
    )

    # Add interactive filters
    class GamesFilter(discord.ui.Select):

        def __init__(self):
            opts = [discord.SelectOption(label="All", value="all", emoji="📚")]
            for g in order:
                if g in groups:
                    opts.append(discord.SelectOption(label=g, value=g))
            super().__init__(placeholder="Filter by group…",
                             options=opts,
                             min_values=1,
                             max_values=1)

        async def callback(self, interaction: discord.Interaction):
            choice = self.values[0]
            e = discord.Embed(title="🎮 Quanta Casino — Games Catalog",
                              color=discord.Color.gold())
            if choice == "all":
                e.description = embed.description
                for f in embed.fields:
                    e.add_field(name=f.name, value=f.value, inline=False)
            else:
                if choice in groups:
                    lines = []
                    for emoji, name, aliases, desc, usage in groups[choice]:
                        alias_str = ", ".join(aliases) if aliases else "—"
                        lines.append(
                            f"{emoji} {name} ({alias_str}) — {desc}\nUsage: `{usage}`"
                        )
                    e.add_field(name=choice,
                                value="\n\n".join(lines),
                                inline=False)
            await interaction.response.edit_message(embed=e, view=self.view)

    class PFInfo(discord.ui.Button):

        def __init__(self):
            super().__init__(label="Provably Fair",
                             style=discord.ButtonStyle.secondary)

        async def callback(self, interaction: discord.Interaction):
            e = discord.Embed(
                title="🔐 Provably Fair",
                color=discord.Color.green(),
                description=
                ("All games derive outcomes from HMAC‑SHA256(server_seed, client_seed:nonce).\n"
                 "• Server seed hash is shown before play; reveal later to verify.\n"
                 "• You can set client seeds where supported and verify outcomes."
                 ))
            await interaction.response.edit_message(embed=e, view=self.view)

    view = discord.ui.View(timeout=120)
    view.add_item(GamesFilter())
    view.add_item(PFInfo())
    await ctx.send(embed=embed, view=view)
import difflib
import discord
from discord.ext import commands


# ─────────── HANDLER: Casual & Rude Chat ───────────
@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return  # Ignore other bots completely

    # Check if user mentioned the bot OR replied directly to bot
    is_mention = bot.user.mentioned_in(message)
    is_reply_to_bot = (message.reference
                       and message.reference.resolved and isinstance(
                           message.reference.resolved, discord.Message)
                       and message.reference.resolved.author.id == bot.user.id)

    if not (is_mention or is_reply_to_bot):
        # Not directed at the bot → skip, only process commands
        await bot.process_commands(message)
        return

    # Convert to lowercase for easy matching
    content = message.content.lower().strip()

    # Greetings / Normal interactions
    greetings = [
        "hi", "hello", "hey", "yo", "sup", "gm", "good morning", "good night",
        "bye"
    ]
    if any(content == g or content.startswith(g + " ") for g in greetings):
        await message.channel.send(
            f"✨ {message.author.mention} {content.capitalize()}!")
        return

    # Thanks
    if content in ["thanks", "thank you", "ty", "thx"]:
        await message.channel.send(
            f"🙏 Anytime {message.author.mention}, you're welcome!")
        return

    # Rude triggers
    rude_triggers = {
        "stfu":
        " Shut your worthless mouth before I staple it closed, you pathetic worm.",
        "fuck": " How about i fuck you?",
        "fuck you":
        " Fuck me? Nah, I'd rather watch you choke on your own bile, you disgusting reject.",
        "loser":
        " Loser? You're the human equivalent of a participation trophy that even the trash bin rejects, {mention}.",
        "idiot":
        " Idiot? You're a black hole of stupidity sucking in everyone around you, {mention}.",
        "lmao":
        " LMAO? Your life's a joke so bad even the punchline wants to die of embarrassment.",
        "cry": " Cry me a river, then drown in it, you sniveling failure.",
        "bruh": " Bruh, your existence is the biggest bruh moment in history.",
        "noob":
        " Noob? You're still in diapers while the world laps you, you incompetent fetus.",
        "shut up":
        " Shut up? Or I'll expose every embarrassing secret you've buried, you spineless fraud.",
        "dumbass":
        " Dumbass? Your brain's so fried it's a wonder you remember to breathe, you drooling moron.",
        "moron":
        " Moron? You're the reason evolution's considering a recall, you genetic dead-end.",
        "fuck off":
        " Fuck off? Stay and watch me dismantle your fragile ego piece by humiliating piece.",
        "you're wrong":
        " Wrong? You're always wrong, like a compass that points straight to failure.",
        "asshole":
        " Asshole? You're the gaping void where decency goes to die, {mention}.",
        "stupid":
        " Stupid? If ignorance was bliss, you'd be in eternal orgasm, you brainless husk.",
        "hater":
        " Hater? Jealousy looks ugly on you, but then again, so does everything else.",
        "bitch":
        " Bitch? You're the stray dog nobody wants, scavenging for scraps of attention.",
        "dork":
        " Dork? At least I'm not a walking embarrassment like your sorry ass.",
        "go away":
        " Go away? Nah, stick around so I can keep reminding you of your irrelevance.",
        "ugly":
        " Ugly? Your face could curdle milk from across the room, you grotesque troll.",
        "fat":
        " Fat? You're a bloated sack of regrets and bad decisions, waddling through life.",
        "skinny":
        " Skinny? Starve yourself more, maybe you'll disappear like your personality already has.",
        "old":
        " Old? You're a fossilized relic of failure, crumbling under your own irrelevance.",
        "young":
        " Young? Go back to kindergarten where your opinions might matter, you immature brat.",
        "poor":
        " Poor? Broke in wallet and spirit, begging for scraps while the world laughs.",
        "rich":
        " Rich? Money can't hide the void where your soul should be, you empty shell.",
        "weak":
        " Weak? You couldn't lift your own shattered self-esteem, you fragile snowflake.",
        "strong":
        " Strong? All brawn, no brain—your muscles compensate for your microscopic intellect.",
        "slow":
        " Slow? Your mind's a glacier melting into oblivion, you sluggish idiot.",
        "fast":
        " Fast? Rushing headfirst into stupidity, setting world records in failure.",
        "boring":
        " Boring? Your existence is a coma-inducing nightmare, {mention}. Wake up and end it.",
        "funny":
        " Funny? Your 'humor' is a cry for help disguised as bad jokes.",
        "smart":
        " Smart? Overrated delusions from a certified fool playing pretend.",
        "dumb": " Dumb? Your IQ's so low it's a limbo contest winner.",
        "crazy":
        " Crazy? You're the asylum's star patient, escaped and infecting the world.",
        "sane":
        " Sane? Boringly predictable, like a robot programmed for mediocrity.",
        "lazy":
        " Lazy? You're a parasite leeching off society, too slothful to even decay properly.",
        "hardworking":
        " Hardworking? Grinding away at nothing, like a hamster powering your own cage.",
        "tall":
        " Tall? Compensation for that short fuse and even shorter worth.",
        "short":
        " Short? Napoleon had more height in his ego than you do in reality.",
        "hot":
        " Hot? Delusional fever dream—your 'heat' is just swamp gas from the bog you crawled out of.",
        "cold":
        " Cold? Ice-hearted bitch with the warmth of a serial killer's smile.",
        "loud": " Loud? Yelling to mask the echo in your empty skull.",
        "quiet":
        " Quiet? Silent because even your thoughts are ashamed to be voiced.",
        "weird": " Weird? You're the freak show exhibit nobody pays to see.",
        "normal":
        " Normal? Bland as unsalted oatmeal in a world starving for flavor.",
        "happy":
        " Happy? Fake joy plastered over a pit of despair—keep smiling, clown.",
        "sad":
        " Sad? Wallow in it, you deserve every tear in your pathetic puddle.",
        "angry":
        " Angry? Rage all you want, it's the only fire you'll ever spark.",
        "calm":
        " Calm? Repressed volcano ready to erupt into a mess of failure.",
        "brave": " Brave? Reckless idiot mistaking stupidity for courage.",
        "coward": " Coward? Hiding behind screens while life kicks your ass.",
        "hero":
        " Hero? In your dreams—reality calls you the sidekick nobody remembers.",
        "villain":
        " Villain? Amateur hour—real evil laughs at your weak attempts.",
        "genius":
        " Genius? At failing spectacularly, yes. Otherwise, a drooling fool.",
        "fool":
        " Fool? Court jester in the kingdom of idiots, crowned by your own stupidity.",
        "king": " King? Of a crumbling empire built on delusions and denial.",
        "queen":
        " Queen? Drama diva ruling over a court of clowns and rejects.",
        "boss":
        " Boss? Tyrant of tiny minds, lording over your imaginary domain.",
        "slave": " Slave? To your own vices—break free or rot in chains.",
        "free": " Free? Trapped in the prison of your worthless existence.",
        "trapped":
        " Trapped? Good, the world doesn't need more of your kind loose.",
        "win": " Win? Your 'victories' are pity prizes from a rigged game.",
        "lose": " Lose? It's your default setting, failure factory.",
        "fight":
        " Fight? I'll eviscerate you verbally until you're begging for mercy.",
        "peace": " Peace? Hypocrite preaching calm while seething inside.",
        "love": " Love? Twisted obsession from a heartless void.",
        "hate": " Hate? Fuel for your empty life—keep it coming, fanboy.",
        "friend": " Friend? Backstabber in waiting, loyalty sold cheap.",
        "enemy": " Enemy? Worthless foe not even worth the swing.",
        "family": " Family? Dysfunctional mess you dragged down with you.",
        "alone": " Alone? Deserved isolation for a toxic plague like you.",
        "crowd": " Crowd? Blending in as the forgettable nobody you are.",
        "light": " Light? Dim flicker about to be snuffed out forever.",
        "dark": " Dark? Edgy wannabe hiding in shadows from your own shame.",
        "day": " Day? Exposes every flaw in your rotten core.",
        "night": " Night? When your demons come out to play—and win.",
        "sun": " Sun? Burn away your illusions, leave the ashes.",
        "moon": " Moon? Lunatic howling at irrelevance.",
        "star": " Star? Burned-out has-been falling into oblivion.",
        "planet": " Planet? You're the asteroid headed for extinction.",
        "space": " Space? Vast emptiness matching your soul.",
        "earth": " Earth? Polluted by your presence—time to leave.",
        "fire": " Fire? I'll incinerate your ego to cinders.",
        "water": " Water? Drown in the flood of your own tears.",
        "air": " Air? Hot wind from a bloviating fool.",
        "ground": " Ground? Rock bottom's your permanent address.",
        "sky": " Sky? Limits you can't reach with your clipped wings.",
        "dream": " Dream? Nightmares are more your speed, loser.",
        "reality": " Reality? Slaps you harder than your absent parents.",
        "hope": " Hope? Delusional crutch for the hopelessly inept.",
        "despair": " Despair? Your natural state—embrace it.",
        "success": " Success? Foreign concept to a chronic failure like you.",
        "failure": " Failure? Your autobiography in one word.",
        "power": " Power? Illusion for the powerless pawn you are.",
        "weakness": " Weakness? Your defining trait, etched in stone.",
        "beautiful": " Beautiful? Surface-level lie hiding inner rot.",
        "hideous": " Hideous? Mirror-cracking monstrosity inside and out.",
        "kind": " Kind? Fake niceties from a venomous snake.",
        "mean": " Mean? Petty cruelty from a small-minded thug.",
        "generous":
        " Generous? Giving away what little dignity you have left.",
        "selfish": " Selfish? Hoarding misery like it's treasure.",
        "honest": " Honest? Brutal truths from a liar's mouth.",
        "liar": " Liar? Pathological deceiver weaving webs of bullshit.",
        "trust": " Trust? Shattered by your betrayals, fool.",
        "betray": " Betray? Your specialty—knife in the back expert.",
        "loyal": " Loyal? Dog-like obedience to your own destruction.",
        "traitor": " Traitor? Selling out for scraps, worthless scum.",
        "alive": " Alive? Barely—zombie shuffling through existence.",
        "dead":
        " Dead? Inside already, just waiting for the body to catch up.",
        "birth": " Birth? The world's biggest mistake.",
        "death": " Death? Mercy for someone as wretched as you.",
        "god": " God? Imaginary friend for the godless void you are.",
        "devil": " Devil? Amateur—Satan takes notes from you.",
        "heaven": " Heaven? Barred entry for scum like you.",
        "hell": " Hell? Your future home—pack light.",
        "angel": " Angel? Fallen so low you're underground.",
        "demon": " Demon? Possessed by your own idiocy.",
        "magic": " Magic? Illusion for the gullible fool you are.",
        "science": " Science? Facts that debunk your delusions.",
        "art": " Art? Your life's a scribble on toilet paper.",
        "trash": " Trash? Self-description nailed it."
    }

    for word, reply in rude_triggers.items():
        if word in content:
            await message.channel.send(
                reply.format(mention=message.author.mention))
            return

    # Else, process as normal command or ignore
    await bot.process_commands(message)


# ─────────── HANDLER: Global Command Errors ───────────
@bot.event
async def on_command_error(ctx, error):
    # Maintenance short-circuit
    try:
        if _maintenance_active_now():
            eta = _maintenance_eta_text()
            return await ctx.send(f"🛠️ Bot is under maintenance. ETA: {eta}")
    except Exception:
        pass
    if isinstance(error, commands.CommandNotFound):
        # Fuzzy correction
        available = [cmd.name for cmd in bot.commands]
        suggestion = difflib.get_close_matches(
            ctx.message.content.split()[0].lstrip("!"),
            available,
            n=1,
            cutoff=0.6)
        suggested = f" Did you mean `!{suggestion}`?" if suggestion else " Use `!help` to see commands."

        embed = discord.Embed(
            title="❓ Unknown Command",
            description=
            f"`{ctx.message.content}` is not recognized.{suggested}",
            color=discord.Color.red())
        embed.set_footer(text="Tip: Commands start with ! (example: !balance)")
        await ctx.send(embed=embed, delete_after=20)

    elif isinstance(error, commands.MissingRequiredArgument):
        embed = discord.Embed(
            title="⚠️ Missing Argument",
            description=f"You missed **{error.param.name}**.\n"
            f"✅ Try: `{ctx.command.usage or '!'+ctx.command.name}`",
            color=discord.Color.orange())
        await ctx.send(embed=embed, delete_after=20)

    elif isinstance(error, commands.BadArgument):
        embed = discord.Embed(
            title="⚠️ Invalid Argument",
            description=f"That doesn't look right.\n"
            f"💡 Example: `{ctx.command.usage or '!'+ctx.command.name}`",
            color=discord.Color.orange())
        await ctx.send(embed=embed, delete_after=20)

    elif isinstance(error, commands.CommandOnCooldown):
        embed = discord.Embed(
            title="⏳ Chill out!",
            description=
            f"Cooldown active. Try again in **{error.retry_after:.1f}s**.",
            color=discord.Color.blue())
        await ctx.send(embed=embed, delete_after=10)

    else:
        # Unexpected errors
        embed = discord.Embed(
            title="⚠️ Unexpected Error",
            description="Something broke. Don't cry, blame the devs 🛠️",
            color=discord.Color.red())
        await ctx.send(embed=embed, delete_after=20)
        raise error  # Still raise for logs


#====meme

# === MEME COMMAND (D3vd/Meme_API) ===
import asyncio
from typing import List, Dict, Any, Optional, Union

_MEME_LAST_BY_USER: Dict[int, dict] = {}  # cache last meme per user

MEME_API_BASE = "https://meme-api.com/gimme"


def build_meme_embed(data: dict, requester: discord.Member) -> discord.Embed:
    title = str(data.get("title") or "Meme")
    post_link = str(data.get("postLink") or "")
    subreddit = str(data.get("subreddit") or "memes")
    author = str(data.get("author") or "unknown")
    ups = int(data.get("ups") or 0)
    url = str(data.get("url") or "")
    nsfw = bool(data.get("nsfw") or False)
    is_gif = url.lower().endswith((".gif", ".gifv"))

    color = discord.Color.purple() if is_gif else discord.Color.blurple()
    e = discord.Embed(
        title=title,
        description=f"r/{subreddit} • by u/{author}\n[Post link]({post_link})",
        color=color,
        timestamp=datetime.now(timezone.utc),
    )
    e.set_author(name="Meme Time 🤡")
    e.set_image(url=url)
    footer_left = "NSFW • " if nsfw else ""
    e.set_footer(
        text=f"{footer_left}Requested by {requester.display_name} • 👍 {ups}")
    return e


async def fetch_meme(subreddit: Optional[str] = None) -> dict:
    url = MEME_API_BASE + (f"/{subreddit}" if subreddit else "")
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(
            total=15)) as session:
        async with session.get(url, timeout=15) as resp:
            if resp.status != 200:
                # Meme_API returns JSON error sometimes; try to read it for clarity
                try:
                    err = await resp.json()
                except Exception:
                    err = {"message": f"HTTP {resp.status}"}
                raise RuntimeError(
                    f"Meme API error: {err.get('message','HTTP error')} (status {resp.status})"
                )
            data = await resp.json()
            # Expected keys from Meme_API:
            # postLink, subreddit, title, url, nsfw, spoiler, author, ups, preview[]
            # Optional: num (when hitting /gimme/<n>) — not used here
            return data


class MemeView(discord.ui.View):

    def __init__(self,
                 requester_id: int,
                 initial_payload: dict,
                 *,
                 subreddit: Optional[str],
                 timeout: float = 90):
        super().__init__(timeout=timeout)
        self.requester_id = requester_id
        self.payload = initial_payload
        self.subreddit = subreddit

    def _is_owner(self, interaction: discord.Interaction) -> bool:
        return interaction.user and interaction.user.id == self.requester_id

    async def _fetch_safe_meme(self, interaction: discord.Interaction) -> dict:
        # try up to 3 times to get a SFW meme if channel is SFW and API gives NSFW
        attempts = 0
        while attempts < 3:
            data = await fetch_meme(self.subreddit)
            if not data.get("nsfw"):
                return data
            if hasattr(interaction.channel,
                       "is_nsfw") and interaction.channel.is_nsfw():
                return data
            attempts += 1
        return data  # fallback with last attempt

    @discord.ui.button(label="Next Meme",
                       style=discord.ButtonStyle.primary,
                       emoji="🔁")
    async def next_meme(self, interaction: discord.Interaction,
                        button: discord.ui.Button):
        if not self._is_owner(interaction):
            return await interaction.response.send_message(
                "❌ Only the requester can use these controls.", ephemeral=True)
        try:
            await interaction.response.defer()  # acknowledge quickly
            data = await self._fetch_safe_meme(interaction)
            self.payload = data
            _MEME_LAST_BY_USER[self.requester_id] = data
            embed = build_meme_embed(data, interaction.user)
            await interaction.edit_original_response(embed=embed, view=self)
        except Exception as e:
            await interaction.followup.send(f"⚠️ Failed to fetch a meme: {e}",
                                            ephemeral=True)

    @discord.ui.button(label="Save (DM)",
                       style=discord.ButtonStyle.success,
                       emoji="💾")
    async def save_dm(self, interaction: discord.Interaction,
                      button: discord.ui.Button):
        if not self._is_owner(interaction):
            return await interaction.response.send_message(
                "❌ Only the requester can use these controls.", ephemeral=True)
        try:
            embed = build_meme_embed(self.payload, interaction.user)
            await interaction.user.send(embed=embed)
            await interaction.response.send_message("✅ Sent to your DMs!",
                                                    ephemeral=True)
        except discord.Forbidden:
            await interaction.response.send_message(
                "❌ Can't DM you. Enable DMs or DM me first.", ephemeral=True)
        except Exception as e:
            await interaction.response.send_message(f"⚠️ Failed to save: {e}",
                                                    ephemeral=True)

    @discord.ui.button(label="Share Again",
                       style=discord.ButtonStyle.secondary,
                       emoji="📤")
    async def share_again(self, interaction: discord.Interaction,
                          button: discord.ui.Button):
        if not self._is_owner(interaction):
            return await interaction.response.send_message(
                "❌ Only the requester can use these controls.", ephemeral=True)
        try:
            embed = build_meme_embed(self.payload, interaction.user)
            await interaction.response.send_message("✅ Shared!",
                                                    ephemeral=True)
            await interaction.channel.send(embed=embed)
        except Exception as e:
            await interaction.response.send_message(f"⚠️ Failed to share: {e}",
                                                    ephemeral=True)

    async def on_timeout(self):
        for c in self.children:
            c.disabled = True


@bot.command(name="meme")
@commands.cooldown(1, 5, commands.BucketType.user)
async def meme_cmd(ctx: commands.Context, subreddit: Optional[str] = None):
    """
    Fetch a meme from D3vd/Meme_API.
    Usage:
      !meme
      !meme <subreddit>
    """
    # typing indicator for compatibility across discord.py versions
    async with ctx.typing():
        try:
            data = await fetch_meme(subreddit)
        except asyncio.TimeoutError:
            return await ctx.send("⏱️ Meme API timed out. Try again.")
        except Exception as e:
            return await ctx.send(f"❌ {e}")

    # NSFW gate: block if channel is SFW and meme is NSFW
    if bool(data.get("nsfw")) and hasattr(
            ctx.channel, "is_nsfw") and not ctx.channel.is_nsfw():
        return await ctx.send(
            "🔞 That meme is NSFW and this channel is not marked NSFW. Try again in an NSFW channel or use a different subreddit."
        )

    embed = build_meme_embed(data, ctx.author)
    view = MemeView(requester_id=ctx.author.id,
                    initial_payload=data,
                    subreddit=subreddit)
    _MEME_LAST_BY_USER[ctx.author.id] = data

    await ctx.send(embed=embed, view=view)


# === END MEME COMMAND ===

# === CAT COMMAND (The Cat API) — REWRITE ===
import asyncio
import aiohttp
import discord
from discord.ext import commands
from datetime import datetime, timezone
from typing import List, Dict, Any, Optional, Union

CAT_API_KEY = "live_Z3sPO1Sms6sFq6FCEVJTknHzzSIFOWi9enkwevhnZHObPvKtFJu0Z6PKHgLO7wzH"
CAT_API_BASE = "https://api.thecatapi.com/v1/images/search"


# ---------- Helpers ----------
def _first_breed(breeds: Any) -> Optional[dict]:
    """
    Safely return the first breed dict if present.
    Handles cases:
      - []                         -> None
      - [{...}]                    -> dict
      - [[{...}], {...}] (rare)    -> dict inside first list
      - non-dict entries are ignored
    """
    if not breeds:
        return None
    first = breeds[0]
    if isinstance(first, list):
        if first and isinstance(first, dict):
            return first
        return None
    if isinstance(first, dict):
        return first
    return None


def _cat_title(item: dict) -> str:
    b = _first_breed(item.get("breeds"))
    if b and isinstance(b, dict):
        name = b.get("name")
        if name:
            return str(name)
    return "Random Cat"


def _cat_desc(item: dict) -> str:
    b = _first_breed(item.get("breeds"))
    if not (b and isinstance(b, dict)):
        return "A random kitty for your day."
    temperament = b.get("temperament")
    origin = b.get("origin")
    desc = b.get("description")
    lines = []
    if temperament:
        lines.append(f"Temperament: {temperament}")
    if origin:
        lines.append(f"Origin: {origin}")
    if desc:
        s = str(desc)
        lines.append(s[:220] + ("…" if len(s) > 220 else ""))
    return "\n".join(lines) if lines else "A random kitty for your day."


def build_cat_embed(item: dict, requester: discord.Member, index: int,
                    total: int) -> discord.Embed:
    url = str(item.get("url") or "")
    post_id = str(item.get("id") or "")
    is_gif = url.lower().endswith((".gif", ".gifv"))
    color = discord.Color.purple() if is_gif else discord.Color.teal()
    e = discord.Embed(
        title=_cat_title(item),
        description=_cat_desc(item),
        color=color,
        timestamp=datetime.now(timezone.utc),
    )
    e.set_author(name="The Cat API 🐾")
    if url:
        e.set_image(url=url)
    suffix = f" • ID: {post_id}" if post_id else ""
    e.set_footer(
        text=
        f"Requested by {requester.display_name} • {index+1}/{total}{suffix}")
    return e


async def fetch_cats(
    *,
    breed_id: Optional[str] = None,
    mime_types: Optional[str] = None,  # "jpg,png,gif" or single like "jpg"
    limit: int = 1,
) -> List[dict]:
    params = {
        "limit": max(1, min(int(limit or 1), 5)),
        "order": "RANDOM",
        "size": "med",
    }
    if breed_id:
        params["breed_ids"] = breed_id
    if mime_types:
        params["mime_types"] = mime_types

    headers = {"x-api-key": CAT_API_KEY}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(
            total=15)) as session:
        async with session.get(CAT_API_BASE,
                               params=params,
                               headers=headers,
                               timeout=15) as resp:
            if resp.status != 200:
                try:
                    err = await resp.json()
                except Exception:
                    err = {"message": f"HTTP {resp.status}"}
                raise RuntimeError(
                    f"The Cat API error: {err.get('message','HTTP error')} (status {resp.status})"
                )
            data = await resp.json()
            if not isinstance(data, list):
                raise RuntimeError("Unexpected response from The Cat API.")
            items = [d for d in data if isinstance(d, dict)]
            if not items:
                raise RuntimeError("No cats found (empty response).")
            return items


# ---------- Interactive View ----------
class CatView(discord.ui.View):

    def __init__(
        self,
        requester_id: int,
        items: List[dict],
        *,
        breed_id: Optional[str],
        mime_types: Optional[str],
        timeout: float = 120,
    ):
        super().__init__(timeout=timeout)
        self.requester_id = requester_id
        self.items = items
        self.index = 0
        self.breed_id = breed_id
        self.mime_types = mime_types

    def _is_owner(self, i: discord.Interaction) -> bool:
        return i.user and i.user.id == self.requester_id

    def _current(self) -> dict:
        return self.items[self.index]

    def _total(self) -> int:
        return len(self.items)

    async def _edit_embed(self, interaction: discord.Interaction):
        embed = build_cat_embed(self._current(), interaction.user, self.index,
                                self._total())
        await interaction.edit_original_response(embed=embed, view=self)

    @discord.ui.button(label="New Cats 🔄", style=discord.ButtonStyle.success)
    async def new_btn(self, interaction: discord.Interaction,
                      button: discord.ui.Button):
        if not self._is_owner(interaction):
            return await interaction.response.send_message(
                "❌ Only the requester can use these controls.", ephemeral=True)
        await interaction.response.defer()
        try:
            new_items = await fetch_cats(breed_id=self.breed_id,
                                         mime_types=self.mime_types,
                                         limit=self._total())
            self.items = new_items
            self.index = 0
            await self._edit_embed(interaction)
        except Exception as e:
            await interaction.followup.send(
                f"⚠️ Failed to fetch new cats: {e}", ephemeral=True)

    @discord.ui.button(label="Save (DM) 💾",
                       style=discord.ButtonStyle.secondary)
    async def save_btn(self, interaction: discord.Interaction,
                       button: discord.ui.Button):
        if not self._is_owner(interaction):
            return await interaction.response.send_message(
                "❌ Only the requester can use these controls.", ephemeral=True)
        try:
            embed = build_cat_embed(self._current(), interaction.user,
                                    self.index, self._total())
            await interaction.user.send(embed=embed)
            await interaction.response.send_message("✅ Sent to your DMs!",
                                                    ephemeral=True)
        except discord.Forbidden:
            await interaction.response.send_message(
                "❌ Can't DM you. Enable DMs or DM me first.", ephemeral=True)
        except Exception as e:
            await interaction.response.send_message(f"⚠️ Failed to save: {e}",
                                                    ephemeral=True)

    async def on_timeout(self):
        for c in self.children:
            c.disabled = True


# ---------- Command ----------
@bot.command(name="cat", aliases=["cats", "pussy", "pussies"])
@commands.cooldown(1, 4, commands.BucketType.user)
async def cat_cmd(
    ctx: commands.Context,
    breed: Optional[str] = commands.parameter(
        default=None, description="Breed ID (e.g., abys)"),
    imgtype: Optional[str] = commands.parameter(
        default=None, description="One of: jpg, png, gif"),
    count: Optional[int] = commands.parameter(default=1,
                                              description="How many (1-5)"),
):
    """
    Show a random cat image from The Cat API.
    Usage:
      !cat
      !cat abys
      !cat abys gif 3
      !cat None jpg 2
    Notes:
      - breed is the Cat API breed_id (e.g., 'abys' for Abyssinian).
      - imgtype limits mime types: jpg, png, or gif.
      - count is 1–5 and shows navigation buttons.
    """
    # Normalize params
    mime = None
    if imgtype:
        t = imgtype.strip().lower()
        if t not in {"jpg", "png", "gif"}:
            return await ctx.send("❌ imgtype must be one of: jpg, png, gif.")
        # Cat API expects "gif" or "jpg,png" formats; we pass single type directly
        mime = t

    limit = max(1, min(int(count or 1), 5))

    async with ctx.typing():
        try:
            items = await fetch_cats(
                breed_id=breed,
                mime_types=mime,
                limit=limit,
            )
        except asyncio.TimeoutError:
            return await ctx.send("⏱️ The Cat API timed out. Try again.")
        except Exception as e:
            return await ctx.send(f"❌ {e}")

    embed = build_cat_embed(items[0], ctx.author, 0, len(items))
    view = CatView(
        requester_id=ctx.author.id,
        items=items,
        breed_id=breed,
        mime_types=mime,
    )
    await ctx.send(embed=embed, view=view)


# === END CAT COMMAND (REWRITE) ===

# === DOG COMMAND (Dog CEO API) ===
import asyncio
from typing import List, Dict, Any, Optional
from typing import List, Dict, Any, Optional

DOG_API_BASE = "https://dog.ceo/api"


def _parse_breed_from_url(url: str) -> str:
    # Example URL: https://images.dog.ceo/breeds/hound-afghan/n02088094_1003.jpg
    # or https://images.dog.ceo/breeds/hound/afghan.jpg
    try:
        parts = url.split("/breeds/")[1].split("/")
        breed_part = parts  # e.g., "hound-afghan" or "hound"
        # Replace dashes with spaces; title-case for nice display
        return breed_part.replace("-", " ").title()
    except Exception:
        return "Doggo"


def _dog_title(url: str) -> str:
    return _parse_breed_from_url(url)


def _dog_desc(url: str) -> str:
    return f"Source: {url}"


def build_dog_embed(img_url: str, requester: discord.Member, index: int,
                    total: int) -> discord.Embed:
    is_gif = img_url.lower().endswith((".gif", ".gifv"))
    color = discord.Color.purple() if is_gif else discord.Color.green()
    title = _dog_title(img_url)
    desc = _dog_desc(img_url)

    e = discord.Embed(
        title=title,
        description=desc,
        color=color,
        timestamp=datetime.now(timezone.utc),
    )
    e.set_author(name="Dog CEO API 🐶")
    e.set_image(url=img_url)
    e.set_footer(
        text=f"Requested by {requester.display_name} • {index+1}/{total}")
    return e
async def fetch_random_dogs(
        *,
        breed: Optional[str] = None,  # e.g. "hound" or "hound afghan"
        count: int = 1) -> List[str]:
    # Normalize breed/sub-breed
    # Dog CEO supports:
    # - /breeds/image/random
    # - /breeds/image/random/{n}
    # - /breed/{breed}/images/random
    # - /breed/{breed}/{sub}/images/random
    count = max(1, min(int(count or 1), 50))

    # Build endpoint
    endpoint: str
    if breed:
        tokens = [t for t in breed.lower().split() if t]
        if len(tokens) == 1:
            b = tokens[0]
            endpoint = f"/breed/{b}/images/random"
        else:
            b, sub = tokens, tokens[1]
            endpoint = f"/breed/{b}/{sub}/images/random"
        # Dog CEO returns one image per request at breed endpoints; for multiple, call loop
        urls: List[str] = []
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(
                total=15)) as session:
            for _ in range(count):
                async with session.get(DOG_API_BASE + endpoint,
                                       timeout=15) as resp:
                    data = await resp.json()
                    if data.get("status") != "success":
                        raise RuntimeError(
                            f"Dog API error: {data.get('message','unknown error')}"
                        )
                    urls.append(str(data.get("message")))
        return urls
    else:
        endpoint = f"/breeds/image/random/{count}" if count > 1 else "/breeds/image/random"
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(
                total=15)) as session:
            async with session.get(DOG_API_BASE + endpoint,
                                   timeout=15) as resp:
                data = await resp.json()
                if data.get("status") != "success":
                    raise RuntimeError(
                        f"Dog API error: {data.get('message','unknown error')}"
                    )
                # message is either a string (single) or list (multiple)
                msg = data.get("message")
                if isinstance(msg, list):
                    return [str(u) for u in msg]
                else:
                    return [str(msg)]


class DogView(discord.ui.View):

    def __init__(self,
                 requester_id: int,
                 items: List[str],
                 *,
                 breed: Optional[str],
                 timeout: float = 120):
        super().__init__(timeout=timeout)
        self.requester_id = requester_id
        self.items = items
        self.index = 0
        self.breed = breed

    def _is_owner(self, i: discord.Interaction) -> bool:
        return i.user and i.user.id == self.requester_id

    def _current(self) -> str:
        return self.items[self.index]

    def _total(self) -> int:
        return len(self.items)

    async def _send_or_edit(self, interaction: discord.Interaction):
        embed = build_dog_embed(self._current(), interaction.user, self.index,
                                self._total())
        await interaction.edit_original_response(embed=embed, view=self)

    @discord.ui.button(label="New Batch 🔄", style=discord.ButtonStyle.success)
    async def new_btn(self, interaction: discord.Interaction,
                      button: discord.ui.Button):
        if not self._is_owner(interaction):
            return await interaction.response.send_message(
                "❌ Only the requester can use these controls.", ephemeral=True)
        await interaction.response.defer()
        try:
            items = await fetch_random_dogs(breed=self.breed,
                                            count=self._total())
            self.items = items
            self.index = 0
            await self._send_or_edit(interaction)
        except Exception as e:
            await interaction.followup.send(f"⚠️ Failed to fetch: {e}",
                                            ephemeral=True)

    @discord.ui.button(label="Save (DM) 💾",
                       style=discord.ButtonStyle.secondary)
    async def save_btn(self, interaction: discord.Interaction,
                       button: discord.ui.Button):
        if not self._is_owner(interaction):
            return await interaction.response.send_message(
                "❌ Only the requester can use these controls.", ephemeral=True)
        try:
            embed = build_dog_embed(self._current(), interaction.user,
                                    self.index, self._total())
            await interaction.user.send(embed=embed)
            await interaction.response.send_message("✅ Sent to your DMs!",
                                                    ephemeral=True)
        except discord.Forbidden:
            await interaction.response.send_message(
                "❌ Can't DM you. Enable DMs or DM me first.", ephemeral=True)
        except Exception as e:
            await interaction.response.send_message(f"⚠️ Failed to save: {e}",
                                                    ephemeral=True)

    async def on_timeout(self):
        for c in self.children:
            c.disabled = True


@bot.command(name="dog", aliases=["dogs"])
@commands.cooldown(1, 4, commands.BucketType.user)
async def dog_cmd(
    ctx: commands.Context,
    breed: Optional[str] = commands.parameter(
        default=None,
        description="Breed or 'breed subbreed' (e.g., hound or 'hound afghan')"
    ),
    count: Optional[int] = commands.parameter(default=1,
                                              description="How many (1-50)")):
    """
    Show random dog image(s) from Dog CEO API.
    Usage:
      !dog
      !dog 3
      !dog husky
      !dog "hound afghan" 5
    Notes:
      - Max images per request: 50
      - Breed format for sub-breeds: "breed subbreed" (e.g., "hound afghan")
    """
    # If the first arg is numeric, treat it as count when breed omitted
    if breed and isinstance(
            breed, str) and breed.isdigit() and (count is None or count == 1):
        count = int(breed)
        breed = None

    async with ctx.typing():
        try:
            cnt = max(1, min(int(count or 1), 50))
            items = await fetch_random_dogs(breed=breed, count=cnt)
        except asyncio.TimeoutError:
            return await ctx.send("⏱️ Dog API timed out. Try again.")
        except Exception as e:
            return await ctx.send(f"❌ {e}")

    embed = build_dog_embed(items[0], ctx.author, 0, len(items))
    view = DogView(requester_id=ctx.author.id, items=items, breed=breed)
    await ctx.send(embed=embed, view=view)


# === END DOG COMMAND ===

# ==== BATTLE ROYALE (with schema init, button join, status, verify, embed feed) ====
import asyncio, time, random
import discord
from discord.ext import commands
from typing import List

from database import (
    get_conn,
    update_balance,
    record_transaction,
    fetch_user,
    db_create_battle,
    db_add_participant,
    db_update_battle_status,
    db_get_battle,
    db_list_participants,
    db_list_open,
    db_list_recent,
)

BATTLE_MIN_PLAYERS = 2
BATTLE_MAX_PLAYERS = 100
BATTLE_EVENT_DELAY = (1.1, 2.0)
QC_PER_SOL = 1000.0


def _mention(uid: int):
    return f"<@{uid}>"


def _pick_event_template():
    pools = [
        # Killer-victim events: dark, twisted, corny as hell
        "{killer} burst from the bushes and force-fed {victim} a cyanide smoothie—bottoms up!",
        "{killer} lured {victim} with a 'free hugs' sign, then hugged them with a bear trap.",
        "{killer} nailed a 360 no-scope headshot on {victim}, turning their skull into abstract art.",
        "{killer} yeeted {victim} into the lava, yelling 'Hot potato!' as they sizzled like bacon.",
        "{killer} and {victim} clashed in a bloodbath—{killer} walked away, munching on {victim}'s entrails.",
        "{victim} stumbled into {killer}'s trap: a pit of spikes greased with orphan tears.",
        "{killer} out-meme'd {victim} so brutally, they rage-quit life and self-deleted.",
        "{killer} whispered 'ez' while shoving {victim} into a woodchipper—easy mulch.",
        "{killer} booby-trapped {victim}'s loot crate with a clown bomb: honk honk, you're dead.",
        "{killer} and {victim} dueled at dawn—{killer} won by cheating with a poisoned fidget spinner.",
        "{killer} skinned {victim} alive and wore them as a cape—fashionably fatal.",
        "{killer} tricked {victim} into a fake therapy session, then therapized them with an axe.",
        "{killer} turned {victim} into a human piñata and beat the candy out—sweet victory.",
        "{killer} force-choked {victim} like Darth Vader on bath salts—feel the unhinged force.",
        "{killer} baked {victim} into a pie and served it to their squad—cannibalism for the win.",
        # Hazards (killer='The Zone'): even darker, unhinged absurdity
        "The Zone swallowed {victim} whole, burping out their soul as toxic gas.",
        "An airdrop pancaked {victim} flatter than a depressed tortilla—splat goes the weasel.",
        "A rogue slot machine exploded, showering {victim} in coins and their own intestines.",
        "A wild goose chased {victim} off a cliff—honk if you're suicidal!",
        "The Zone's fog whispered dark secrets, driving {victim} to chew their own face off.",
        "A cursed vending machine dispensed {victim}'s doom: exploding soda and existential dread.",
        "Radioactive squirrels gnawed {victim}'s legs off—nature's furry apocalypse.",
        "A glitchy portal sucked {victim} in, spitting them out as minced meat confetti.",
        "Killer clowns from the Zone circus juggled {victim}'s organs—final act: death by laughter.",
        "The Zone's wind howled lullabies, rocking {victim} to sleep... eternal, bloody sleep."
    ]

    return random.choice(pools)


# --------- Ensure schema exists (idempotent) ----------
def _ensure_battle_schema():
    conn = get_conn()
    conn.execute("""
    CREATE TABLE IF NOT EXISTS battles(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        channel_id INTEGER,
        host_id INTEGER,
        pot_qc REAL,
        ratio TEXT,
        max_players INTEGER,
        created_at INTEGER,
        ends_at INTEGER,
        status TEXT,
        winner_id INTEGER
    )
    """)
    conn.execute("""
    CREATE TABLE IF NOT EXISTS battle_participants(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        battle_id INTEGER,
        user_id INTEGER,
        joined_at INTEGER,
        UNIQUE(battle_id,user_id)
    )
    """)




# ================== JOIN BUTTON VIEW ==================
class BattleJoinView(discord.ui.View):

    def __init__(self, battle_id: int, ends_at: int):
        super().__init__(timeout=None)
        self.battle_id = battle_id
        self.ends_at = ends_at

    @discord.ui.button(label="Join Battle",
                       style=discord.ButtonStyle.success,
                       emoji="⚔️")
    async def join_btn(self, interaction: discord.Interaction,
                       button: discord.ui.Button):
        _ensure_battle_schema()
        b = db_get_battle(self.battle_id)
        if not b or b["status"] != "open":
            return await interaction.response.send_message(
                "❌ This battle is closed.", ephemeral=True)

        uid = interaction.user.id
        players = db_list_participants(self.battle_id)
        if uid in players:
            return await interaction.response.send_message(
                "ℹ️ You already joined this battle.", ephemeral=True)
        if len(players) >= int(b["max_players"] or 0):
            return await interaction.response.send_message("❌ Lobby is full.",
                                                           ephemeral=True)

        db_add_participant(self.battle_id, uid)
        # Soft-update the lobby message if present (best effort)
        try:
            await interaction.response.send_message(
                f"✅ {interaction.user.mention} joined battle #{self.battle_id}!",
                ephemeral=True)
        except Exception:
            pass


# ================== COMMANDS ==================
@bot.group(name="battle", invoke_without_command=True)
async def battle_group(ctx):
    await ctx.send(
        "Use `!battle create <pot> <QC|SOL> <time> <ratio>` • `!battle_status` • `!battle_verify <id>`"
    )


@battle_group.command(name="create")
async def battle_create(ctx,
                        amount: float,
                        cur: str,
                        duration: str = "45s",
                        ratio: str = "100",
                        max_players: int = 20):
    _ensure_battle_schema()

    # parse time
    try:
        dur = duration.strip().lower()
        if dur.endswith("s"): secs = int(float(dur[:-1]))
        elif dur.endswith("m"): secs = int(float(dur[:-1]) * 60)
        elif dur.endswith("h"): secs = int(float(dur[:-1]) * 3600)
        else: secs = int(dur)
        secs = max(1, min(secs, 24 * 3600))
    except Exception:
        return await ctx.send(
            "❌ Invalid duration. Use 30s, 2m, 1h, or seconds.")

    # ratio parse
    try:
        ratio_vals = [float(x) for x in ratio.split("-") if x]
        if not ratio_vals or sum(ratio_vals) <= 0:
            return await ctx.send(
                "❌ Ratio must be like 70-30 or 50-30-20 and sum > 0.")
    except Exception:
        return await ctx.send(
            "❌ Invalid ratio format. Example: 70-30 or 50-30-20.")

    # convert QC
    pot_qc = float(amount) if cur.upper() == "QC" else amount * QC_PER_SOL
    if pot_qc <= 0:
        return await ctx.send("❌ Pot must be positive.")

    # escrow properly
    host = fetch_user(ctx.author.id)
    bal = float(host.get("balance", 0))
    if bal < pot_qc:
        return await ctx.send(
            f"❌ Need {pot_qc:.3f} QC but you have {bal:.3f} QC.")
    update_balance(ctx.author.id, -pot_qc)
    try:
        record_transaction(ctx.author.id, "debit", "battle_escrow", pot_qc,
                           "Battle pot funded")
    except Exception:
        pass

    # create battle in DB
    bid = db_create_battle(ctx.channel.id, ctx.author.id, pot_qc, ratio,
                           max_players, secs)
    db_add_participant(bid, ctx.author.id)

    ends_at = int(time.time()) + secs
    lobby_embed = discord.Embed(
        title=f"🛡️ Battle #{bid} Created",
        description=(f"Host: {_mention(ctx.author.id)}\n"
                     f"Pot: {pot_qc:.3f} QC\n"
                     f"Ratio: {ratio}\n"
                     f"Max players: {max_players}\n"
                     f"Ends: <t:{ends_at}:R>\n"
                     f"Click below to join!"),
        color=discord.Color.blurple())
    # Use a reaction-based join so users can join even long after message creation
    lobby_msg = await ctx.send(embed=lobby_embed)
    try:
        await lobby_msg.add_reaction("⚔️")
    except Exception:
        pass

    # Reaction collector: users who react with ⚔️ join the battle while it's open
    def _battle_react_check(payload: discord.RawReactionActionEvent) -> bool:
        if str(payload.emoji) != "⚔️":
            return False
        return payload.message_id == lobby_msg.id

    async def _battle_react_loop():
        while True:
            try:
                payload = await bot.wait_for("raw_reaction_add",
                                             check=_battle_react_check,
                                             timeout=secs)
            except asyncio.TimeoutError:
                break
            # Validate open and capacity
            b = db_get_battle(bid)
            if not b or b["status"] != "open":
                break
            uid = int(payload.user_id)
            if uid == bot.user.id:
                continue
            players = db_list_participants(bid)
            if uid in players:
                continue
            if len(players) >= int(max_players or 0):
                continue
            try:
                db_add_participant(bid, uid)
            except Exception:
                pass

    bot.loop.create_task(_battle_react_loop())

    # finalize after timeout
    async def finalize_after_timeout():
        await asyncio.sleep(secs)
        await finalize_battle(ctx.channel, bid, lobby_msg)

    bot.loop.create_task(finalize_after_timeout())


@battle_group.command(name="start")
async def battle_start(ctx):
    _ensure_battle_schema()
    # Start the most recent open battle in this channel (simple policy)
    opens = [b for b in db_list_open() if b["channel_id"] == ctx.channel.id]
    if not opens:
        return await ctx.send("ℹ️ No open battle here.")
    b = opens[0]
    if ctx.author.id != b["host_id"]:
        return await ctx.send("🚫 Only the host can start early.")
    # Try to find the lobby message? We may not have its ID; finalize without edit
    await finalize_battle(ctx.channel, b["id"], None)


@bot.command(name="battle_status")
async def battle_status(ctx):
    _ensure_battle_schema()
    opens = db_list_open()
    if opens:
        lines = [
            f"#{b['id']} • Pot {b['pot_qc']:.3f} QC • Ends <t:{b['ends_at']}:R>"
            for b in opens if b["channel_id"] == ctx.channel.id
        ]
        if lines:
            emb = discord.Embed(title="⚔️ Open Battles",
                                description="\n".join(lines),
                                color=discord.Color.blue())
            return await ctx.send(embed=emb)
    rec = db_list_recent(5)
    if rec:
        lines = [
            f"#{b['id']} • {b['status']} • Pot {b['pot_qc']:.3f} QC"
            for b in rec if b["channel_id"] == ctx.channel.id
        ]
        if lines:
            emb = discord.Embed(title="Recent Battles",
                                description="\n".join(lines),
                                color=discord.Color.greyple())
            return await ctx.send(embed=emb)
    await ctx.send("No battles found in this channel.")


@bot.command(name="battle_verify")
async def battle_verify(ctx, battle_id: int):
    _ensure_battle_schema()
    b = db_get_battle(battle_id)
    if not b:
        return await ctx.send("❌ Battle not found.")
    parts = db_list_participants(battle_id)
    emb = discord.Embed(
        title=f"🔎 Battle #{battle_id}",
        description=(f"Host: {_mention(b['host_id'])}\n"
                     f"Pot: {b['pot_qc']:.3f} QC\n"
                     f"Ratio: {b['ratio']}\n"
                     f"Status: {b['status']}\n"
                     f"Players: {len(parts)}\n" +
                     (", ".join(_mention(u)
                                for u in parts) if parts else "—")),
        color=discord.Color.orange())
    await ctx.send(embed=emb)


# ================== FINALIZE & RUN ==================
async def finalize_battle(channel: discord.TextChannel, battle_id: int,
                          lobby_msg: Optional[discord.Message]):
    _ensure_battle_schema()
    row = db_get_battle(battle_id)
    if not row or row["status"] != "open":
        return
    players = db_list_participants(battle_id)

    # Lock lobby: edit message to show final participant list and remove button
    if lobby_msg:
        locked = discord.Embed(
            title=f"🔒 Battle #{battle_id} Locked",
            description=(f"Participants ({len(players)}):\n" +
                         (", ".join(_mention(u)
                                    for u in players) if players else "—")),
            color=discord.Color.dark_gold())
        try:
            await lobby_msg.edit(embed=locked, view=None)
        except Exception:
            pass

    if len(players) < BATTLE_MIN_PLAYERS:
        db_update_battle_status(battle_id, "cancelled")
        # Refund pot to host
        try:
            update_balance(row["host_id"], row["pot_qc"])
            record_transaction(row["host_id"], "credit", "battle_refund",
                               row["pot_qc"],
                               "Battle cancelled (not enough players)")
        except Exception:
            pass
        await channel.send(
            f"❌ Battle #{battle_id} cancelled. Not enough players.")
        return

    db_update_battle_status(battle_id, "started")
    # Run simulation
    ratio_vals = [float(x) for x in str(row["ratio"]).split("-") if x]
    await run_battle(channel, battle_id, float(row["pot_qc"]), ratio_vals,
                     players)


async def run_battle(channel, bid: int, pot_qc: float, ratios: List[float],
                     players: List[int]):
    alive = players.copy()
    random.shuffle(alive)
    eliminated = []
    intro = discord.Embed(
        title="⚔️ Battle Royale Begins!",
        description=f"{len(players)} enter, one leaves alive…",
        color=discord.Color.orange())
    await channel.send(embed=intro)
    await asyncio.sleep(4)  # 4 second delay after intro embed

    while len(alive) > 1:
        await asyncio.sleep(random.uniform(*BATTLE_EVENT_DELAY))
        a, b = random.sample(alive, 2)
        killer, victim = (a, b) if random.random() >= 0.3 else (b, a)
        alive.remove(victim)
        eliminated.append(victim)
        desc = _pick_event_template().format(killer=_mention(killer),
                                             victim=_mention(victim))
        embed = discord.Embed(title="💥 Elimination",
                              description=desc,
                              color=discord.Color.red())
        embed.set_footer(
            text=f"Alive: {len(alive)} | Eliminated: {len(eliminated)}")
        await channel.send(embed=embed)
        await asyncio.sleep(4)  # 4 second delay after elimination embed

    winner = alive[0]
    placements = [winner] + list(reversed(eliminated))
    podium = [
        f"{i+1}. {_mention(placements[i])} — {int(ratios[i])}%"
        for i in range(min(len(ratios), len(placements)))
    ]
    result = discord.Embed(title="🏁 Battle Finished",
                           description=f"Winner: {_mention(winner)}\n\n" +
                           "\n".join(podium),
                           color=discord.Color.green())
    await channel.send(embed=result)
    await asyncio.sleep(4)  # 4 second delay after result embed

    # payouts
    top_n = min(len(ratios), len(placements))
    for i in range(top_n):
        uid = placements[i]
        share = round(pot_qc * (ratios[i] / 100.0), 6)
        if share > 0:
            try:
                update_balance(uid, share)
                record_transaction(uid, "credit", "battle_prize", share,
                                   f"Battle placement #{i+1}")
            except Exception:
                pass
    db_update_battle_status(bid, "finished", winner)


#------LOAN
# --- LOANS: constants + helpers + commands (main.py) ---
import asyncio
import time
import discord
from discord.ext import commands

from database import (
    loans_init_schema,
    loans_has_status,
    loans_get_active,
    loans_get_pending,
    loans_get_by_unique,
    loans_list,
    loans_create_pending,
    loans_update_status,
    loans_mark_withdraw_flag,
    loans_paused,
    loans_set_paused,
    loans_total_outstanding_qc,
    loans_outstanding_cap_qc,
    loans_set_outstanding_cap_qc,
    _transaction,
    get_conn,
)

# Reuse existing in your codebase:
# fetch_user(user_id) -> dict
# update_balance(user_id, delta)
# update_stats(user_id, **fields)
# bot
# ---------- CONFIG (single source of truth) ----------
ADMIN_ID = 806561257556541470
BACKUP_GUILD_ID = int(os.getenv("BACKUP_GUILD_ID", "1405220462446776512"))
BACKUP_CHANNEL_ID = int(os.getenv("BACKUP_CHANNEL_ID", "1405241974637858949"))

# ===== Maintenance Mode =====
MAINTENANCE_UNTIL: int | None = None  # epoch seconds


def _maintenance_active_now() -> bool:
    try:
        return MAINTENANCE_UNTIL is not None and time.time() < float(MAINTENANCE_UNTIL)
    except Exception:
        return False


def _maintenance_eta_text() -> str:
    if not _maintenance_active_now():
        return "—"
    secs = max(0, int(MAINTENANCE_UNTIL - time.time()))
    try:
        return _humanize_seconds(secs)
    except Exception:
        m, s = divmod(secs, 60)
        h, m = divmod(m, 60)
        return f"{h}h {m}m {s}s"


@bot.check
async def _maintenance_global_check(ctx: commands.Context) -> bool:
    # Allow owner to run the maintenance command always
    if str(getattr(ctx.command, "qualified_name", "")).lower().startswith("maintenance"):
        return True
    # If active, block all commands for everyone (including owner)
    if _maintenance_active_now():
        try:
            eta = _maintenance_eta_text()
            await ctx.send(f"🛠️ Bot is under maintenance. ETA: {eta}")
        except Exception:
            pass
        return False
    return True


async def _send_db_backup(note: str,
                          *,
                          fallback_channel: discord.abc.Messageable | None = None) -> None:
    """Create and send a DB backup to the configured backup channel.
    Falls back to the invoking channel if BACKUP_CHANNEL_ID is unset/unavailable.
    """
    try:
        import tempfile
        from database import create_safe_db_backup
        tmpdir = tempfile.gettempdir()
        backup_path = os.path.join(tmpdir, f"quanta_backup_{int(time.time())}.sqlite")
        create_safe_db_backup(backup_path)

        # Preferred target: configured backup channel
        ch = None
        if BACKUP_CHANNEL_ID > 0:
            ch = bot.get_channel(BACKUP_CHANNEL_ID)
            if ch is None:
                try:
                    ch = await bot.fetch_channel(BACKUP_CHANNEL_ID)
                except Exception:
                    ch = None
        # Fallback to provided channel
        if ch is None:
            ch = fallback_channel
        if ch is not None:
            try:
                await ch.send(content=f"🗃️ {note}",
                              file=discord.File(backup_path, filename=os.path.basename(backup_path)))
            except Exception:
                pass
    except Exception:
        pass


@bot.command(name="maintenance", aliases=["maint", "mt"])
async def maintenance_cmd(ctx: commands.Context, arg: str = None):
    if ctx.author.id != ADMIN_ID:
        return await ctx.send("🚫 Admin only.")

    global MAINTENANCE_UNTIL

    # Status
    if not arg or arg.lower() in {"status", "st"}:
        if _maintenance_active_now():
            return await ctx.send(
                f"🛠️ Maintenance is ON • ETA: {_maintenance_eta_text()} • Until <t:{int(MAINTENANCE_UNTIL)}:R>")
        return await ctx.send("✅ Maintenance is OFF")

    # Turn off
    if arg.lower() in {"off", "stop", "disable"}:
        MAINTENANCE_UNTIL = None
        # Send backup immediately when maintenance ends
        await _send_db_backup("DB backup at maintenance end (by <@%d>)" % ctx.author.id,
                              fallback_channel=ctx.channel)
        return await ctx.send("✅ Maintenance disabled. Commands re-enabled.")

    # Turn on with duration, e.g., 3h / 45m / 120s
    try:
        secs = _parse_duration_to_seconds(arg)
    except Exception:
        return await ctx.send("❌ Invalid duration. Use e.g. 15m, 2h, 180s, or 'off'.")
    if secs <= 0:
        return await ctx.send("❌ Duration must be positive.")

    MAINTENANCE_UNTIL = int(time.time()) + int(secs)

    # Create and send DB backup (best-effort)
    await _send_db_backup("DB backup at maintenance start (by <@%d>)" % ctx.author.id,
                          fallback_channel=ctx.channel)

    return await ctx.send(
        f"🛠️ Maintenance enabled for {_humanize_seconds(secs)}. ETA: {_maintenance_eta_text()} • Until <t:{int(MAINTENANCE_UNTIL)}:R>\n"
        f"All commands are disabled until maintenance ends.")
# Eligibility thresholds
LOAN_MIN_QC = 1.0
LOAN_MAX_QC = 10.0
LOAN_MIN_DAYS = 1
LOAN_MAX_DAYS = 28
LOAN_BASE_RATE = 0.11  # weekly rate if withdrew during loan
LOAN_LOW_RATE = 0.07  # weekly rate if did not withdraw during loan

REQUIRE_DEPOSIT_MIN = 200.0
# Per request: require heavier wagering and keep net P/L within ±50
REQUIRE_WAGERED_MIN = 500.0
REQUIRE_NETPL_MIN = -50.0
DISABLE_IF_BANNED = True

# ---------- Schema at startup ----------
loans_init_schema()


# ---------- Utilities ----------
def parse_duration_to_seconds(duration: str) -> int:
    s = (duration or "").strip().lower()
    units = {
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
        "weeks": 604800
    }
    try:
        if s.isdigit():
            secs = int(s)
        else:
            import re
            m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*([a-z]+)\s*$", s)
            if not m:
                raise ValueError("Invalid duration.")
            val = float(m.group(1))
            unit = m.group(2)
            if unit not in units: raise ValueError("Invalid duration unit.")
            secs = int(val * units[unit])
    except Exception:
        raise ValueError("Invalid duration. Try '2d', '1w', or seconds.")
    min_s = LOAN_MIN_DAYS * 86400
    max_s = LOAN_MAX_DAYS * 86400
    return max(min_s, min(secs, max_s))
def eligible_max_loan_qc(u: dict) -> float:
    if DISABLE_IF_BANNED and int(u.get("loan_banned", 0)) == 1:
        return 0.0
    depo = float(u.get("total_depo", 0.0))
    wagered = float(u.get("total_wagered", 0.0))
    netpl = float(u.get("net_profit_loss", 0.0))
    if depo < REQUIRE_DEPOSIT_MIN: return 0.0
    if wagered < REQUIRE_WAGERED_MIN: return 0.0
    if netpl < REQUIRE_NETPL_MIN: return 0.0
    # scoring (tunable)
    base = depo * 2.0 + wagered * 1.0
    if netpl > 0: base += min(netpl * 0.3, 500.0)
    cap = max(LOAN_MIN_QC, min(LOAN_MAX_QC, base / 10.0))
    return float(cap)


def calc_interest_qc(principal_qc: float, duration_sec: int,
                     withdraw_flag: int) -> float:
    weeks = float(duration_sec) / (7 * 86400)
    rate = LOAN_LOW_RATE if int(withdraw_flag) == 0 else LOAN_BASE_RATE
    return float(principal_qc) * rate * weeks


def _usd_qc(v: float) -> str:
    try:
        return f"{float(v):,.3f} QC"
    except:
        return "0.000 QC"


def _admin_only(ctx: commands.Context) -> bool:
    return ctx.author.id == ADMIN_ID


# ---------- Background overdue loop (scheduled correctly) ----------


async def _loans_overdue_loop():
    await bot.wait_until_ready()
    while not bot.is_closed():
        try:
            now = int(time.time())
            rows = get_conn().execute(
                "SELECT * FROM loans WHERE status='active' AND due_date < ?",
                (now, )).fetchall()
            for r in rows:
                loans_update_status(r["id"], "defaulted", None)
                with _transaction() as cur:
                    cur.execute(
                        "UPDATE users SET loan_banned=1 WHERE user_id=?",
                        (int(r["user_id"]), ))
                user = bot.get_user(int(r["user_id"]))
                if user:
                    try:
                        await user.send(
                            f"🚨 Loan `{r['unique_id']}` defaulted. You are banned from future loans."
                        )
                    except Exception:
                        pass
        except Exception:
            pass
        await asyncio.sleep(60)

# Safe scheduling: prefer setup_hook if available


# ---------- Commands ----------
@bot.group(name="loan", invoke_without_command=True)
async def loan_group(ctx: commands.Context):
    e = discord.Embed(
        title="💳 Loans — Command Guide",
        description=
        ("Apply for a QC loan based on your activity.\n"
         "Interest per week: 7% (no withdrawals) or 11% (if you withdraw during loan).\n"
         "User: `!loan apply <amount> qc <duration>`, `!loan status`, `!loan repay`, `!loan check_eligibility`\n"
         "Admin: `!loan verify <ID>`, `!loan approve <ID>`, `!loan deny <ID>`, `!loan list [pending|active]`, "
         "`!loan pause [on|off]`, `!loan set_cap <QC>`, `!loan ban <user_id>`, `!loan unban <user_id>`"
         ),
        color=discord.Color.blurple(),
    )
    e.set_footer(
        text="Examples: !loan apply 300 qc 7d • !loan check_eligibility")
    await ctx.send(embed=e)


# Restored: check_eligibility (alias: check)
@loan_group.command(name="check_eligibility", aliases=["check"])
async def loan_check_eligibility(ctx: commands.Context):
    u = fetch_user(ctx.author.id)
    max_loan = eligible_max_loan_qc(u)
    e = discord.Embed(
        title=f"Eligibility — {ctx.author.display_name}",
        color=discord.Color.blue(),
        description="Your current profile vs minimum requirements.")
    e.add_field(name="Deposited",
                value=_usd_qc(u.get("total_depo", 0.0)),
                inline=True)
    e.add_field(name="Required ≥",
                value=_usd_qc(REQUIRE_DEPOSIT_MIN),
                inline=True)
    e.add_field(name="\u200b", value="\u200b", inline=True)
    e.add_field(name="Wagered",
                value=_usd_qc(u.get("total_wagered", 0.0)),
                inline=True)
    e.add_field(name="Required ≥",
                value=_usd_qc(REQUIRE_WAGERED_MIN),
                inline=True)
    e.add_field(name="\u200b", value="\u200b", inline=True)
    e.add_field(name="Net P/L",
                value=_usd_qc(u.get("net_profit_loss", 0.0)),
                inline=True)
    e.add_field(name="Required ≥",
                value=_usd_qc(REQUIRE_NETPL_MIN),
                inline=True)
    e.add_field(name="\u200b", value="\u200b", inline=True)
    e.add_field(name="Loan banned",
                value="Yes" if u.get("loan_banned", 0) else "No",
                inline=True)
    e.add_field(name="Max loan (computed)",
                value=_usd_qc(max_loan),
                inline=True)
    await ctx.send(embed=e)


@loan_group.command(name="apply")
@commands.cooldown(1, 30, commands.BucketType.user)
async def loan_apply_cmd(ctx: commands.Context, amount: float, currency: str,
                         *, duration: str):
    if currency.lower() != "qc":
        return await ctx.send(
            "❌ Only QC is supported (e.g., `!loan apply 300 qc 7d`).")
    if loans_paused():
        return await ctx.send(
            "⏸️ Loan applications are currently paused by admin.")
    if loans_get_pending(ctx.author.id) or loans_get_active(ctx.author.id):
        return await ctx.send("❌ You already have a pending or active loan.")

    u = fetch_user(ctx.author.id)
    max_loan = eligible_max_loan_qc(u)
    if max_loan <= 0:
        msg = ("❌ Ineligible for loans.\n"
               f"- Deposits ≥ {REQUIRE_DEPOSIT_MIN:.3f} QC\n"
               f"- Wagered ≥ {REQUIRE_WAGERED_MIN:.3f} QC\n"
               f"- Net P/L ≥ {REQUIRE_NETPL_MIN:.3f} QC\n"
               f"- Not banned\n"
               "Tip: Use `!loan check_eligibility` for details.")
        return await ctx.send(msg)

    try:
        secs = parse_duration_to_seconds(duration)
    except ValueError as e:
        return await ctx.send(f"❌ {e}")

    principal = float(max(LOAN_MIN_QC, min(amount, max_loan)))
    uid = loans_create_pending(ctx.author.id, principal, secs)

    # Pretty confirmation
    e = discord.Embed(
        title="Loan Application Submitted",
        color=discord.Color.orange(),
        description=(f"ID: `{uid}`\n"
                     f"Amount: `{principal:.3f} QC`\n"
                     f"Duration: `{secs/86400:.1f} days`\n"
                     "Awaiting admin review."),
    )
    await ctx.send(embed=e)


@loan_group.command(name="status")
async def loan_status_cmd(ctx: commands.Context):
    loan = loans_get_active(ctx.author.id) or loans_get_pending(ctx.author.id)
    if not loan:
        return await ctx.send("ℹ️ No active or pending loan found.")
    interest = calc_interest_qc(loan["principal_qc"], loan["duration_sec"],
                                loan["withdraw_during_loan"])
    total_due = float(loan["principal_qc"]) + interest
    e = discord.Embed(
        title=f"Loan #{loan['unique_id']}",
        color=discord.Color.blurple(),
        description=
        (f"Status: `{loan['status']}`\n"
         f"Principal: `{loan['principal_qc']:.3f} QC`\n"
         f"Interest (est): `{interest:.3f} QC`\n"
         f"Total Due (est): `{total_due:.3f} QC`\n"
         f"Due: <t:{int(loan['due_date'])}:R>\n"
         f"Withdraw-during-loan: `{'Yes (11%)' if loan['withdraw_during_loan'] else 'No (7%)'}`"
         ),
    )
    await ctx.send(embed=e)


@loan_group.command(name="repay")
async def loan_repay_cmd(ctx: commands.Context):
    loan = loans_get_active(ctx.author.id)
    if not loan:
        return await ctx.send("ℹ️ No active loan to repay.")
    u = fetch_user(ctx.author.id)
    interest = calc_interest_qc(loan["principal_qc"], loan["duration_sec"],
                                loan["withdraw_during_loan"])
    total_due = float(loan["principal_qc"]) + interest
    if float(u.get("balance", 0.0)) < total_due:
        return await ctx.send(
            f"❌ Need `{total_due:.3f} QC` to repay. Balance: `{float(u.get('balance',0.0)):.3f} QC`"
        )
    update_balance(ctx.author.id, -total_due)
    loans_update_status(loan["id"], "repaid", None)
    update_stats(ctx.author.id, net_profit_loss=-(interest))
    e = discord.Embed(
        title=f"Loan #{loan['unique_id']} Repaid",
        color=discord.Color.green(),
        description=(f"Principal: `{loan['principal_qc']:.3f} QC`\n"
                     f"Interest: `{interest:.3f} QC`\n"
                     f"Total Paid: `{total_due:.3f} QC`"),
    )
    await ctx.send(embed=e)


# ---------- Admin safeguards ----------
@loan_group.command(name="verify")
async def loan_verify_cmd(ctx: commands.Context, unique_id: str):
    if not _admin_only(ctx): return await ctx.send("🚫 Admin only.")
    loan = loans_get_by_unique(unique_id)
    if not loan or loan["status"] != "pending":
        return await ctx.send("❌ Invalid or non-pending loan ID.")
    u = fetch_user(loan["user_id"])
    e = discord.Embed(
        title=f"Verify Loan #{unique_id}",
        color=discord.Color.orange(),
        description=(
            f"User: <@{loan['user_id']}> ({loan['user_id']})\n"
            f"Principal: `{loan['principal_qc']:.3f} QC`\n"
            f"Duration: `{loan['duration_sec']/86400:.1f} days`\n"
            f"Due: <t:{loan['due_date']}:f>\n\n"
            "Profile:\n"
            f"- Deposited: `{float(u.get('total_depo',0.0)):.3f} QC`\n"
            f"- Wagered: `{float(u.get('total_wagered',0.0)):.3f} QC`\n"
            f"- Net P/L: `{float(u.get('net_profit_loss',0.0)):.3f} QC`\n"),
    )
    await ctx.send(embed=e)


@loan_group.command(name="approve")
async def loan_approve_cmd(ctx: commands.Context, unique_id: str):
    if not _admin_only(ctx): return await ctx.send("🚫 Admin only.")
    loan = loans_get_by_unique(unique_id)
    if not loan or loan["status"] != "pending":
        return await ctx.send("❌ Invalid or non-pending loan ID.")

    # Global cap check to avoid treasury overexposure
    total_active = loans_total_outstanding_qc()
    cap = loans_outstanding_cap_qc()
    if total_active + float(loan["principal_qc"]) > cap:
        return await ctx.send(
            f"⛔ Global active loans cap exceeded.\n"
            f"Active: `{total_active:.3f} QC` • Cap: `{cap:.3f} QC`\n"
            f"Increase cap with `!loan set_cap <QC>` or deny.")

    # Optional: ensure treasury can cover principal now (your bot balance)
    bot_balance = fetch_user(bot.user.id)["balance"]
    if float(loan["principal_qc"]) > float(bot_balance):
        return await ctx.send(
            f"⛔ Treasury insufficient to fund: need `{float(loan['principal_qc']):.3f} QC`, "
            f"have `{float(bot_balance):.3f} QC`.")

    loans_update_status(loan["id"], "active", ctx.author.id)
    update_balance(loan["user_id"], float(loan["principal_qc"]))

    # DM user best effort
    user = bot.get_user(int(loan["user_id"]))
    if user:
        try:
            await user.send(
                f"✅ Loan `{unique_id}` approved!\n"
                f"Credited: `{float(loan['principal_qc']):.3f} QC`\n"
                f"Due: <t:{int(loan['due_date'])}:F>\n"
                f"Interest per week: 7% if no withdrawals, 11% if you withdraw."
            )
        except Exception:
            pass

    await ctx.send(f"✅ Approved loan `{unique_id}` and credited funds.")


@loan_group.command(name="deny")
async def loan_deny_cmd(ctx: commands.Context, unique_id: str):
    if not _admin_only(ctx): return await ctx.send("🚫 Admin only.")
    loan = loans_get_by_unique(unique_id)
    if not loan or loan["status"] != "pending":
        return await ctx.send("❌ Invalid or non-pending loan ID.")
    loans_update_status(loan["id"], "denied", ctx.author.id)
    user = bot.get_user(int(loan["user_id"]))
    if user:
        try:
            await user.send(f"❌ Loan `{unique_id}` denied by admin.")
        except Exception:
            pass
    await ctx.send(f"❌ Denied loan `{unique_id}`.")


@loan_group.command(name="list")
async def loan_list_cmd(ctx: commands.Context, status: str = None):
    if not _admin_only(ctx): return await ctx.send("🚫 Admin only.")
    status = status.lower() if status else None
    if status and status not in {
            "pending", "active", "repaid", "denied", "defaulted"
    }:
        return await ctx.send(
            "❌ Invalid status. Use: pending|active|repaid|denied|defaulted")
    rows = loans_list(status=status, limit=20)
    if not rows:
        return await ctx.send("ℹ️ No loans match.")
    lines = []
    for r in rows:
        lines.append(
            f"`{r['unique_id']}` • {r['status']} • user {r['user_id']} • {float(r['principal_qc']):.3f} QC • due <t:{int(r['due_date'])}:R>"
        )
    e = discord.Embed(title="Loans",
                      description="\n".join(lines),
                      color=discord.Color.greyple())
    await ctx.send(embed=e)


@loan_group.command(name="pause")
async def loan_pause_cmd(ctx: commands.Context, toggle: str = None):
    if not _admin_only(ctx): return await ctx.send("🚫 Admin only.")
    if toggle is None:
        return await ctx.send(
            f"Loans paused: {'Yes' if loans_paused() else 'No'}")
    t = toggle.lower()
    if t not in {"on", "off"}:
        return await ctx.send("❌ Use: !loan pause on|off")
    loans_set_paused(t == "on")
    await ctx.send(f"⏸️ Loans paused = {'ON' if t=='on' else 'OFF'}")


@loan_group.command(name="set_cap")
async def loan_set_cap_cmd(ctx: commands.Context, cap_qc: float):
    if not _admin_only(ctx): return await ctx.send("🚫 Admin only.")
    if cap_qc <= 0:
        return await ctx.send("❌ Cap must be positive.")
    loans_set_outstanding_cap_qc(cap_qc)
    await ctx.send(f"✅ Set global active loans cap to `{cap_qc:.3f} QC`.")


@loan_group.command(name="ban")
async def loan_ban_cmd(ctx: commands.Context, user_id: int):
    if not _admin_only(ctx): return await ctx.send("🚫 Admin only.")
    with _transaction() as cur:
        cur.execute("UPDATE users SET loan_banned=1 WHERE user_id=?",
                    (int(user_id), ))
    await ctx.send(f"🚫 User `{user_id}` banned from loans.")


@loan_group.command(name="unban")
async def loan_unban_cmd(ctx: commands.Context, user_id: int):
    if not _admin_only(ctx): return await ctx.send("🚫 Admin only.")
    with _transaction() as cur:
        cur.execute("UPDATE users SET loan_banned=0 WHERE user_id=?",
                    (int(user_id), ))
    await ctx.send(f"✅ User `{user_id}` unbanned from loans.")


@bot.command(name="variation")
async def variation_cmd(ctx: commands.Context):
    # Restrict to a single user
    if ctx.author.id != ADMIN_ID:
        return await ctx.send("🚫 This command is restricted.")

    try:
        conn = get_conn()

        # Total QC in circulation (sum of balances)
        row = conn.execute("SELECT SUM(balance) AS s FROM users").fetchone()
        total_qc_circ = float(
            row["s"] if row and row["s"] is not None else 0.0)

        # Total LC in circulation
        row = conn.execute("SELECT SUM(lc_balance) AS s FROM users").fetchone()
        total_lc_circ = float(
            row["s"] if row and row["s"] is not None else 0.0)

        # Bot QC balance (treasury)
        bot_row = fetch_user(bot.user.id)
        bot_qc = float(bot_row.get("balance", 0.0))
        bot_lc = float(bot_row.get("lc_balance", 0.0))

        # User-held QC and LC
        user_qc = max(0.0, total_qc_circ - bot_qc)
        user_lc = max(0.0, total_lc_circ - bot_lc)

        # Implied SOL for full-reserve at 1 QC = 0.001 SOL
        required_sol_full = total_qc_circ / QC_PER_SOL  # since QC_PER_SOL = 1000 QC per 1 SOL

        # Live SOL in specified house wallet
        house_pk = Pubkey.from_string(HOUSE_PUBKEY_STR)
        # Block Helius RPC
        _rpc_env = os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
        rpc_url = "https://api.mainnet-beta.solana.com" if "helius" in _rpc_env.lower() else _rpc_env
        async with AsyncClient(rpc_url) as client:
            bal_resp = await client.get_balance(house_pk)
            house_sol = (bal_resp.value or 0) / 1_000_000_000

        # Reserve ratio vs full-reserve target
        reserve_ratio = (house_sol /
                         required_sol_full) if required_sol_full > 0 else 0.0
        shortfall_sol = max(0.0, required_sol_full - house_sol)
        surplus_sol = max(0.0, house_sol - required_sol_full)

        # Additional rollups
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT balance FROM users WHERE user_id != ? ORDER BY balance DESC",
            (bot.user.id, ),
        ).fetchall()
        balances = [float(r["balance"]) for r in rows] if rows else []
        top10 = sum(balances[:10]) if balances else 0.0
        top10_pct = (top10 / max(1.0, total_qc_circ - bot_qc) * 100.0
                     if (total_qc_circ - bot_qc) > 0 else 0.0)
        median = 0.0
        n = len(balances)
        if n:
            mb = sorted(balances)
            median = mb[n // 2] if n % 2 == 1 else (mb[n // 2 - 1] + mb[n // 2]) / 2.0

        # Build embed (clean layout)
        e = discord.Embed(
            title="📊 Treasury & Reserve Snapshot",
            color=discord.Color.gold(),
            description=(
                f"• Policy: 1 QC = 0.001 SOL\n"
                f"• House Wallet: `{HOUSE_PUBKEY_STR}`\n"
                f"• Snapshot: <t:{int(time.time())}:R>"
            ),
        )

        # Supply & Treasury
        e.add_field(name="Total QC in Circulation",
                    value=_fmt_qc(total_qc_circ),
                    inline=True)
        e.add_field(name="Treasury (Bot) QC",
                    value=_fmt_qc(bot_qc),
                    inline=True)
        e.add_field(name="User-held QC",
                    value=_fmt_qc(user_qc),
                    inline=True)

        # LC Supply
        e.add_field(name="Total LC in Circulation",
                    value=f"{total_lc_circ:,.3f} LC",
                    inline=True)
        e.add_field(name="Treasury (Bot) LC",
                    value=f"{bot_lc:,.3f} LC",
                    inline=True)
        e.add_field(name="User-held LC",
                    value=f"{user_lc:,.3f} LC",
                    inline=True)

        # Reserve
        e.add_field(name="House Wallet (SOL)",
                    value=_fmt_sol(house_sol),
                    inline=True)
        e.add_field(name="SOL Needed (Full 1:1000)",
                    value=_fmt_sol(required_sol_full),
                    inline=True)
        e.add_field(name="Reserve Ratio",
                    value=(f"{reserve_ratio*100:.2f}%"
                           if required_sol_full > 0 else "—"),
                    inline=True)

        # Variation status
        if shortfall_sol > 0:
            e.add_field(name="Status",
                        value=f"Shortfall: {_fmt_sol(shortfall_sol)}",
                        inline=False)
        elif surplus_sol > 0:
            e.add_field(name="Status",
                        value=f"Surplus: {_fmt_sol(surplus_sol)}",
                        inline=False)
        else:
            e.add_field(name="Status", value="Balanced", inline=False)

        # Distribution (users)
        e.add_field(name="Top‑10 User QC (share)",
                    value=f"{_fmt_qc(top10)} ({top10_pct:.2f}%)",
                    inline=True)
        e.add_field(name="Median User Balance",
                    value=_fmt_qc(median),
                    inline=True)

        # Footer note
        e.set_footer(text="Variation compares implied full‑reserve SOL versus live SOL.")
        await ctx.send(embed=e)

    except Exception as e:
        await ctx.send(f"❌ Failed to compute variation: {e}")


#=======BURN
# --- Admin-only burn command ---
from discord.ext import commands
import discord

ADMIN_ID = 806561257556541470


def _fmt_qc(v: float) -> str:
    try:
        return f"{float(v):,.3f} QC"
    except Exception:
        return "0.000 QC"


def _fmt_sol(v: float) -> str:
    try:
        return f"{float(v):,.6f} SOL"
    except Exception:
        return "0.000000 SOL"


@bot.command(name="burn")
async def burn_cmd(ctx: commands.Context, amount: str, currency: str = "qc"):
    """
    Admin-only.
    Burns QC or LC from the bot's treasury balance to reduce supply.
    Usage:
      !burn 10 qc
      !burn 0.123 lc
      !burn all qc
    """
    # Restrict to admin
    if ctx.author.id != ADMIN_ID:
        return await ctx.send("🚫 This command is restricted.")

    try:
        # Normalize currency
        currency = currency.lower().strip()
        if currency not in ("qc", "lc"):
            return await ctx.send("❌ Currency must be 'qc' or 'lc'.")

        # Fetch bot (treasury) balance for the specified currency
        bot_user_id = bot.user.id
        bot_row = fetch_user(bot_user_id)

        if currency == "qc":
            before = float(bot_row.get("balance", 0.0))
        else:  # LC
            before = float(bot_row.get("lc_balance", 0.0))

        if amount.strip().lower() == "all":
            burn_amount = before
        else:
            burn_amount = float(amount)

        if burn_amount <= 0:
            return await ctx.send("❌ Amount must be positive.")
        if burn_amount > before:
            return await ctx.send(
                f"❌ Insufficient treasury. Available: {before:.3f} {currency.upper()}")

        # Burn = subtract from bot balance
        if currency == "qc":
            update_balance(bot_user_id, -burn_amount)
        else:  # LC
            update_lc_balance(bot_user_id, -burn_amount)

        after = max(0.0, before - burn_amount)
        e = discord.Embed(
            title=f"🔥 {currency.upper()} Burn Executed",
            color=discord.Color.red(),
            description=(f"Burned: {burn_amount:.3f} {currency.upper()}\n"
                         f"Treasury before: {before:.3f} {currency.upper()}\n"
                         f"Treasury after:  {after:.3f} {currency.upper()}"),
        )
        e.set_footer(text="Supply reduced by burn amount.")
        await ctx.send(embed=e)

    except ValueError:
        await ctx.send("❌ Invalid amount. Use a number or 'all'.")
    except Exception as e:
        await ctx.send(f"❌ Burn failed: {e}")


# === Real Slots GIF (emoji-image reels, exact stop, 10s hold) =================
# Requires: Pillow (pip install pillow)
# Assets: place PNGs in ./emoji_assets (or update ASSETS paths below)

import os
import random
import tempfile
from typing import List
from PIL import Image

import discord
from discord.ext import commands

# ---------- Config ----------
SLOT_SYMBOLS = ["🍒", "🍋", "🍉", "⭐", "💎"]
ASSETS = {
    "🍒": "emoji_assets/cherries.png",
    "🍋": "emoji_assets/lemon.png",
    "🍉": "emoji_assets/watermelon.png",
    "⭐": "emoji_assets/star.png",
    "💎": "emoji_assets/diamond.png",
}

REEL_COUNT = 3
TILE = 110  # symbol size (square)
GAP = 20  # gap between reels
MARGIN = 24
BG = (18, 18, 24)
REEL_BG = (28, 28, 36)
BORDER = (70, 70, 90)

FPS = 20  # animation framerate
SPIN_TIME_S = [1.2, 1.6, 2.0]  # each reel's stop time (staggered)
EASE_ROTATIONS = [8, 10,
                  12]  # how many full rotations before stop (visual speed)
FINAL_HOLD_S = 10.0  # <- hold final frame this many seconds

# ------------------------------------------


def _load_symbol(sym: str, size: int) -> Image.Image:
    """Load a PNG for the emoji; fallback to a simple colored tile if missing."""
    path = ASSETS.get(sym)
    if path and os.path.exists(path):
        return Image.open(path).convert("RGBA").resize((size, size),
                                                       Image.LANCZOS)
    # fallback (plain tile w/ no text to avoid ugly fonts)
    img = Image.new("RGBA", (size, size), (80, 80, 100))
    return img


def _rounded_rect(img: Image.Image,
                  box,
                  radius=18,
                  fill=None,
                  outline=None,
                  width=2):
    from PIL import ImageDraw
    d = ImageDraw.Draw(img)
    d.rounded_rectangle(box,
                        radius=radius,
                        fill=fill,
                        outline=outline,
                        width=width)


def _build_strip(base_order_imgs: List[Image.Image],
                 repeats: int = 6) -> Image.Image:
    """Build a vertical strip by repeating the base order several times."""
    h = len(base_order_imgs) * repeats * TILE
    strip = Image.new("RGBA", (TILE, h), (0, 0, 0, 0))
    y = 0
    for _ in range(repeats):
        for im in base_order_imgs:
            strip.paste(im, (0, y), im)
            y += TILE
    return strip


def _ease_out_quart(t: float) -> float:
    # smooth deceleration: t in [0,1]
    return 1 - (1 - t)**4


def _paste_strip_view(canvas: Image.Image, strip: Image.Image, x: int, y: int,
                      offset_px: float):
    """Paste a TILE-high window from strip at (x,y) with vertical offset (wrap-around safe)."""
    offset = int(offset_px) % strip.height
    box = (0, offset, TILE, offset + TILE)
    if box[3] <= strip.height:
        view = strip.crop(box)
    else:
        # wrap
        part1 = strip.crop((0, offset, TILE, strip.height))
        part2 = strip.crop((0, 0, TILE, box[3] - strip.height))
        view = Image.new("RGBA", (TILE, TILE), (0, 0, 0, 0))
        view.paste(part1, (0, 0), part1)
        view.paste(part2, (0, part1.height), part2)
    canvas.paste(view.convert("RGBA"), (x, y), view)
def _generate_slots_gif_exact(final_syms: List[str], out_path: str):
    """
    Generate a clean slots GIF:
      - real reel motion with ease-out
      - stops exactly on final_syms
      - holds final frame for FINAL_HOLD_S seconds
    """
    # Preload images for base order
    base_imgs = [_load_symbol(sym, TILE) for sym in SLOT_SYMBOLS]

    # Build a strip per reel (all same base order)
    repeats = 8  # long enough to scroll smoothly
    strips = [
        _build_strip(base_imgs, repeats=repeats) for _ in range(REEL_COUNT)
    ]
    period_px = len(SLOT_SYMBOLS) * repeats * TILE

    # Canvas
    W = MARGIN * 2 + REEL_COUNT * TILE + (REEL_COUNT - 1) * GAP
    H = MARGIN * 2 + TILE + 40

    # Target offsets for final symbols (align symbol top to window top)
    index_for = {s: i for i, s in enumerate(SLOT_SYMBOLS)}
    target_offsets = [(index_for[sym] * TILE) % period_px
                      for sym in final_syms]

    # Choose a random start offset per reel for variety
    start_offsets = [
        random.randint(0, period_px - 1) for _ in range(REEL_COUNT)
    ]

    # Distance to travel so that at t=1 we land exactly on target, with X full rotations
    distances = []
    for r in range(REEL_COUNT):
        full = EASE_ROTATIONS[r] * len(SLOT_SYMBOLS) * TILE
        delta = (target_offsets[r] - start_offsets[r]) % period_px
        distances.append(full + delta)

    # Frame generation
    total_frames = int(max(SPIN_TIME_S) * FPS)
    frames = []
    durations = []

    for f in range(total_frames):
        t_s = f / FPS
        frame = Image.new("RGBA", (W, H), BG)

        # Frame UI/backplate
        _rounded_rect(frame,
                      (MARGIN - 8, MARGIN - 8, W - MARGIN + 8, H - MARGIN + 8),
                      radius=24,
                      fill=REEL_BG,
                      outline=BORDER,
                      width=3)

        # Each reel
        for r in range(REEL_COUNT):
            stop_t = SPIN_TIME_S[r]
            x = MARGIN + r * (TILE + GAP)
            y = MARGIN + 20

            # Reel window bezel
            _rounded_rect(frame, (x - 6, y - 6, x + TILE + 6, y + TILE + 6),
                          radius=16,
                          fill=(10, 10, 14),
                          outline=BORDER,
                          width=2)

            if t_s >= stop_t:
                # Landed: use exact target offset
                current_off = target_offsets[r]
            else:
                # Progress 0..1
                s = max(0.0, min(1.0, t_s / stop_t))
                eased = _ease_out_quart(s)
                current_off = (start_offsets[r] +
                               distances[r] * eased) % period_px

            _paste_strip_view(frame, strips[r], x, y, current_off)

        frames.append(frame.convert("RGB"))
        durations.append(int(1000 / FPS))  # ~1/FPS seconds per spin frame

    # Final hold frame (exact result)
    final_frame = Image.new("RGBA", (W, H), BG)
    _rounded_rect(final_frame,
                  (MARGIN - 8, MARGIN - 8, W - MARGIN + 8, H - MARGIN + 8),
                  radius=24,
                  fill=REEL_BG,
                  outline=BORDER,
                  width=3)
    for r, sym in enumerate(final_syms):
        x = MARGIN + r * (TILE + GAP)
        y = MARGIN + 20
        _rounded_rect(final_frame, (x - 6, y - 6, x + TILE + 6, y + TILE + 6),
                      radius=16,
                      fill=(10, 10, 14),
                      outline=BORDER,
                      width=2)
        # paste exact final symbol
        img = _load_symbol(sym, TILE)
        final_frame.paste(img, (x, y), img)

    frames.append(final_frame.convert("RGB"))
    durations.append(int(FINAL_HOLD_S * 1000))  # hold 10s on result

    # Save GIF
    frames[0].save(out_path,
                   save_all=True,
                   append_images=frames[1:],
                   duration=durations,
                   loop=0,
                   optimize=True,
                   disposal=2)
import hashlib, asyncio
import secrets

HOUSE_EDGE = 0.01
MULTIPLIER = 3.0 * (1 - HOUSE_EDGE)  # 2.97x

# Global server seed (can rotate periodically for fairness)
SERVER_SEED = secrets.token_hex(32)
NONCE_COUNTER = 0


def generate_spin_result(user_id: int, bet: float):
    """
    Provably Fair spin:
    Uses SHA512(server_seed + user_id + nonce) to shuffle symbols.
    Returns final symbols + game hash.
    """
    global NONCE_COUNTER
    NONCE_COUNTER += 1

    client_seed = str(user_id)
    nonce = NONCE_COUNTER

    # Hash input
    base = f"{SERVER_SEED}:{client_seed}:{nonce}".encode()
    h = hashlib.sha512(base).hexdigest()

    # Fisher-Yates shuffle for reels
    symbols = SLOT_SYMBOLS[:]
    final_syms = []
    for i in range(3):  # 3 reels
        idx = int(h[i * 4:(i + 1) * 4], 16) % len(symbols)
        final_syms.append(symbols[idx])

    # Game hash commitment (player can verify)
    game_hash = hashlib.sha512(base).hexdigest()
    return final_syms, game_hash


# ---------------- Discord command ----------------


@bot.command(name="slots",
             aliases=["slot", "sl", "Slots", "SLOTS", "Slot", "SLOT", "SL"])
async def real_slots(ctx, amount: str, currency: str = "qc"):
    """
    🎰 Provably Fair Real Slots
    Usage: !slots <amount of QC>
    Spins animated reels, stops exactly, applies 1% house edge.
    """
    # Premium check
    if not is_premium_server(ctx.guild.id):
        embed = discord.Embed(
            title="🚫 Premium Required",
            description="🎰 **Slots** is a premium feature!\n\n"
            f"💰 **Cost:** {PREMIUM_COST_QC} QC per server\n"
            "🌟 **Unlock:** All gambling games\n\n"
            "Use `!premium buy` to activate premium for this server.",
            color=discord.Color.red())
        return await ctx.send(embed=embed)

    # Parse amount + currency
    try:
        amount_val, currency = _parse_amount_and_currency(f"{amount} {currency}", ctx.author.id)
    except Exception:
        return await ctx.send("❌ Invalid amount. Example: `!slots 1 lc` or `!slots 1 qc`")

    if amount_val <= 0:
        return await ctx.send("❌ Amount must be positive.")

    # Balance check
    from database import (
        fetch_user, check_balance_by_currency, update_balance_by_currency,
        update_stats, update_lc_stats,
    )
    if not check_balance_by_currency(ctx.author.id, currency, amount_val):
        u = fetch_user(ctx.author.id)
        bal = u.get("lc_balance" if currency == "lc" else "balance", 0.0)
        return await ctx.send(
            f"❌ Not enough {currency.upper()}. Balance: {bal:.3f} {currency.upper()}")

    # Deduct bet
    update_balance_by_currency(ctx.author.id, currency, -amount_val)
    update_balance_by_currency(bot.user.id, currency, amount_val)
    if currency == "qc":
        update_stats(ctx.author.id, total_wagered=amount_val)
    elif currency == "lc":
        update_lc_stats(ctx.author.id, total_lc_wagered=amount_val)

    # Log the wager transaction
    try:
        from database import log_transaction
        if currency == "qc":
            log_transaction(user_id=ctx.author.id,
                            transaction_type="game_wager",
                            amount_qc=-amount_val,
                            game_name="slots",
                            game_details={"wager": amount_val, "currency": currency})

        elif currency == "lc":
            log_transaction(user_id=ctx.author.id,
                            transaction_type="game_win",
                            amount_qc=0.0,  # Ensure qc amount is present
                            amount_lc=payout,

                            game_name="slots",
                            game_details={"wager": amount_val, "currency": currency})
    except Exception as e:
        log.warning("Failed to log slots wager transaction: %s", e)

    # Generate provably fair result
    final_syms, game_hash = generate_spin_result(ctx.author.id, amount_val)

    # Win logic
    win = final_syms[0] == final_syms[1] == final_syms[2]
    dyn_edge = _dynamic_house_edge_for(ctx.author.id)
    effective_mult = 3.0 * (1 - dyn_edge)
    payout = amount_val * effective_mult if win else 0
    if win:
        update_balance_by_currency(ctx.author.id, currency, payout)
        update_balance_by_currency(bot.user.id, currency, -payout)
        if currency == "qc":
            update_stats(ctx.author.id, net_profit_loss=payout - amount_val)
        elif currency == "lc":
            update_lc_stats(ctx.author.id, total_lc_wagered=amount_val)

        # Log the win transaction
        try:
            from database import log_transaction
            if currency == "qc":
                log_transaction(user_id=ctx.author.id,
                                transaction_type="game_win",
                                amount_qc=payout,
                                game_name="slots",
                                game_details={
                                    "wager": amount_val,
                                    "payout": payout,
                                    "multiplier": effective_mult,
                                    "win": True,
                                    "currency": currency,
                                })
            elif currency == "lc":
                log_transaction(user_id=ctx.author.id,
                                transaction_type="game_win",
                                amount_qc=0.0,
                                amount_lc=payout,
                                game_name="slots",
                                game_details={
                                    "wager": amount_val,
                                    "payout": payout,
                                    "multiplier": effective_mult,
                                    "win": True,
                                    "currency": currency,
                                })
        except Exception as e:
            log.warning("Failed to log slots win transaction: %s", e)
    else:
        # Log the loss transaction
        try:
            from database import log_transaction
            if currency == "qc":
                log_transaction(
                    user_id=ctx.author.id,
                    transaction_type="game_loss",
                    amount_qc=0,  # No payout on loss
                    game_name="slots",
                    game_details={
                        "wager": amount_val,
                        "win": False,
                        "currency": currency,
                    })

            elif currency == "lc":
                log_transaction(
                    user_id=ctx.author.id,
                    transaction_type="game_loss",
                    amount_qc=0.0, # Ensure qc amount is present
                    amount_lc=0,
                    #...
                    game_name="slots",
                    game_details={
                        "wager": amount_val,
                        "win": False,
                        "currency": currency,
                    })
        except Exception as e:
            log.warning("Failed to log slots loss transaction: %s", e)

    # Build GIF
    with tempfile.TemporaryDirectory() as td:
        gif_path = os.path.join(td, "spin.gif")
        _generate_slots_gif_exact(final_syms, gif_path)
        file = discord.File(gif_path, filename="spin.gif")

        # Send GIF first
        await ctx.send(file=file)

        # Get emoji for the outcome
        symbol_emoji = {
            "cherries": "🍒",
            "lemon": "🍋",
            "star": "⭐",
            "diamond": "💎",
            "watermelon": "🍉"
        }

        # Show the winning combination with emojis
        outcome_emojis = " ".join(
            [symbol_emoji.get(sym, sym) for sym in final_syms])

        # Immediately announce result (after reels stop visually)
        if win:
            await ctx.send(
                f"✨ **YOU WON: {payout:.3f} {currency.upper()}** (x{effective_mult:.2f})\n"
                f"🎰 **Outcome:** {outcome_emojis}\n"
                f"🔒 **Hash:** `{game_hash}`\n"
                f"• House edge: 1%")
        else:
            await ctx.send(f"❌ **You lost: {amount_val:.3f} {currency.upper()}**\n"
                           f"🎰 **Outcome:** {outcome_emojis}\n"
                           f"🔒 **Hash:** `{game_hash}`\n"
                           f"• House edge: 1%")


# ─────────── UX IMPROVEMENTS ───────────
@bot.command(name="hi", hidden=True)
async def hi_cmd(ctx):
    await ctx.send(f"👋 Hi {ctx.author.mention}!")


@bot.command(name="test_transaction", hidden=True)
async def test_transaction_cmd(ctx):
    """
    Test command to verify transaction logging is working.
    Creates a test transaction for testing purposes.
    """
    try:
        from database import log_transaction
        test_amount = 1.0  # 1 QC

        # Log a test transaction
        log_transaction(
            user_id=ctx.author.id,
            transaction_type="test",
            amount_qc=test_amount,
            game_name="test",
            game_details={"description": "Test transaction for verification"})

        await ctx.send(f"✅ Test transaction logged: +{test_amount} QC (test)")

    except Exception as e:
        await ctx.send(f"❌ Test transaction failed: {e}")


@bot.command(name="bug",
             aliases=[
                 "Bug", "BUG", "report", "Report", "REPORT", "issue", "Issue",
                 "ISSUE"
             ])
async def bug_cmd(ctx, *, message: str):
    """
    Report a bug to the bot administrator.
    Usage: !bug <description of the bug>
    """
    admin_id = 806561257556541470

    try:
        # Get admin user
        admin_user = bot.get_user(admin_id)
        if not admin_user:
            admin_user = await bot.fetch_user(admin_id)

        # Create bug report embed
        embed = discord.Embed(title="🐛 Bug Report",
                              description=message,
                              color=discord.Color.red(),
                              timestamp=datetime.now(timezone.utc))
        embed.add_field(name="Reported by",
                        value=f"{ctx.author.mention} ({ctx.author.id})",
                        inline=True)
        embed.add_field(name="Server",
                        value=f"{ctx.guild.name if ctx.guild else 'DM'}",
                        inline=True)
        embed.add_field(
            name="Channel",
            value=
            f"#{ctx.channel.name if hasattr(ctx.channel, 'name') else 'DM'}",
            inline=True)

        # Route all bug reports to configured guild/channel (regardless of DM or server)
        routed = False
        try:
            if BUG_ROUTE_CHANNEL_ID:
                chan = bot.get_channel(int(BUG_ROUTE_CHANNEL_ID))
                if not chan:
                    try:
                        chan = await bot.fetch_channel(int(BUG_ROUTE_CHANNEL_ID))
                    except Exception:
                        chan = None
                if chan:
                    await chan.send(embed=embed)
                    routed = True
        except Exception:
            routed = False

        if not routed:
            # Fallback to DM admin if routing fails or was not a DM
            await admin_user.send(embed=embed)

        # Confirm to user
        await ctx.send(
            "✅ Bug report sent to administrator. Thank you for your feedback!")

    except Exception as e:
        await ctx.send(f"❌ Failed to send bug report: {e}")


@bot.command(name="feedback",
             aliases=[
                 "Feedback", "FEEDBACK", "suggest", "Suggest", "SUGGEST",
                 "idea", "Idea", "IDEA"
             ])
async def feedback_cmd(ctx, *, message: str):
    """
    Send feedback to the bot administrator.
    Usage: !feedback <your feedback message>
    """
    admin_id = 806561257556541470

    try:
        # Get admin user
        admin_user = bot.get_user(admin_id)
        if not admin_user:
            admin_user = await bot.fetch_user(admin_id)

        # Create feedback embed
        embed = discord.Embed(title="💬 Feedback",
                              description=message,
                              color=discord.Color.blue(),
                              timestamp=datetime.now(timezone.utc))
        embed.add_field(name="From",
                        value=f"{ctx.author.mention} ({ctx.author.id})",
                        inline=True)
        embed.add_field(name="Server",
                        value=f"{ctx.guild.name if ctx.guild else 'DM'}",
                        inline=True)
        embed.add_field(
            name="Channel",
            value=
            f"#{ctx.channel.name if hasattr(ctx.channel, 'name') else 'DM'}",
            inline=True)

        # Route all feedback to configured guild/channel (regardless of DM or server)
        routed = False
        try:
            if BUG_ROUTE_CHANNEL_ID:
                chan = bot.get_channel(int(BUG_ROUTE_CHANNEL_ID))
                if not chan:
                    try:
                        chan = await bot.fetch_channel(int(BUG_ROUTE_CHANNEL_ID))
                    except Exception:
                        chan = None
                if chan:
                    await chan.send(embed=embed)
                    routed = True
        except Exception:
            routed = False

        if not routed:
            await admin_user.send(embed=embed)

        # Confirm to user
        await ctx.send(
            "✅ Feedback sent to administrator. Thank you for your input!")

    except Exception as e:
        await ctx.send(f"❌ Failed to send feedback: {e}")


@bot.command(name="quickstart",
             aliases=[
                 "start", "Start", "START", "begin", "Begin", "BEGIN", "new",
                 "New", "NEW"
             ])
async def quickstart_cmd(ctx):
    """
    Quick start guide for new users.
    Shows the essential first steps to get started with Quanta Coin.
    """
    embed = discord.Embed(
        title="🚀 Quick Start Guide",
        description="Welcome to Quanta Coin! Here's how to get started:",
        color=discord.Color.green())

    embed.add_field(name="1️⃣ Get Your Deposit Address",
                    value="`!deposit` - Get your unique SOL address",
                    inline=False)

    embed.add_field(
        name="2️⃣ Send SOL to Get QC",
        value=
        "Send SOL to your address → automatically get QC\n**Rate: 1 QC = 0.001 SOL**",
        inline=False)

    embed.add_field(
        name="3️⃣ Check Your Balance",
        value="`!balance` - See your QC balance and SOL equivalent",
        inline=False)

    # Check if server has premium access
    is_premium = is_premium_server(ctx.guild.id) if ctx.guild else False

    if is_premium:
        embed.add_field(
            name="4️⃣ Try Some Games",
            value=
            "`!games` - Browse all available games\n`!keno` - Quick Keno game",
            inline=False)
    else:
        embed.add_field(
            name="4️⃣ Unlock Premium Games",
            value=f"🚫 **Premium Required** - Use `!premium buy` to unlock\n"
            f"💰 **Cost:** {PREMIUM_COST_QC} QC per server\n"
            "🌟 **Games:** Slots, Dice, Keno, Mines, Blackjack, Limbo",
            inline=False)

    embed.add_field(
        name="💡 Pro Tips",
        value=
        "• Use `!help` for full command list\n• Use `!about` for detailed info\n• Report issues with `!bug <message>`",
        inline=False)

    embed.set_footer(text="Need help? Use !help or !about for more details")

    await ctx.send(embed=embed)


@bot.command(name="commands",
             aliases=[
                 "cmds", "Cmds", "CMDS", "Commands", "COMMANDS", "list",
                 "List", "LIST"
             ])
async def commands_cmd(ctx):
    """
    Show a categorized list of all available commands.
    """
    embed = discord.Embed(
        title="📋 All Commands",
        description="Here are all the commands organized by category:",
        color=discord.Color.blue())

    embed.add_field(
        name="💰 Wallet Commands",
        value="`!deposit` `!balance` `!withdraw` `!tip` `!convert` `!profile`",
        inline=False)

    embed.add_field(name="📊 Transaction History",
                    value="`!debit` `!credit` `!transaction`",
                    inline=False)

    # Check if server has premium access
    is_premium = is_premium_server(ctx.guild.id) if ctx.guild else False

    if is_premium:
        embed.add_field(
            name="🎮 Game Commands (Premium)",
            value=
            "`!games` `!keno` `!dice` `!slots` `!mines` `!limbo` `!blackjack` `!roulette`",
            inline=False)
    else:
        embed.add_field(
            name="🎮 Game Commands (Premium Required)",
            value=f"🚫 **Premium Required** - Use `!premium buy` to unlock\n"
            f"💰 **Cost:** {PREMIUM_COST_QC} QC per server",
            inline=False)

    embed.add_field(name="🎁 Airdrop & Lottery",
                    value="`!airdrop` `!join_airdrop` `!lottery` `!join`",
                    inline=False)

    embed.add_field(name="🎉 Fun & Utilities",
                    value="`!help_fun` `!bug` `!feedback` `!quickstart`",
                    inline=False)

    embed.add_field(name="ℹ️ Help & Info",
                    value="`!help` `!about` `!commands` `!typos`",
                    inline=False)

    embed.set_footer(
        text="Use !help <command> for detailed help on any command")

    await ctx.send(embed=embed)


# ----- Admin: give badges -----
@bot.command(name="badge_give")
async def badge_give_cmd(ctx, badge: str, member: discord.Member):
    if ctx.author.id != 806561257556541470:
        return await ctx.send("❌ You do not have permission to grant badges.")
    key = str(badge).lower().strip()
    all_keys = [
        "deposit",
        "wager",
        "keno",
        "dice",
        "blackjack",
        "slots",
        "limbo",
        "ttt",
        "coinflip",
        "pp",
        "gay",
        "simp",
        "sus",
        "luck",
        "brain",
    ]
    try:
        if key == "all":
            badges_add_many(member.id, all_keys)
            return await ctx.send(f"✅ Granted ALL badges to {member.mention}.")
        if key not in all_keys:
            return await ctx.send("❌ Unknown badge. Valid: " +
                                  ", ".join(all_keys + ["all"]))
        badges_add(member.id, key)
        await ctx.send(f"✅ Granted `{key}` badge to {member.mention}.")
    except Exception as e:
        await ctx.send(f"❌ Failed to grant badge: {e}")


@bot.command(
    name="status",
    aliases=["Status", "STATUS", "info", "Info", "INFO", "bot", "Bot", "BOT"])
async def status_cmd(ctx):
    """
    Show bot status and basic information.
    """
    embed = discord.Embed(
        title="🤖 Bot Status",
        description="Queen Bot is running and ready to help!",
        color=discord.Color.green())

    # Get basic bot info
    embed.add_field(name="Bot Name", value=bot.user.name, inline=True)

    embed.add_field(name="Servers", value=len(bot.guilds), inline=True)

    embed.add_field(name="Users", value=len(bot.users), inline=True)

    embed.add_field(name="Ping",
                    value=f"{round(bot.latency * 1000)}ms",
                    inline=True)

    embed.add_field(name="Uptime", value="Online and ready", inline=True)

    embed.add_field(name="Version", value="Queen Bot v2.0", inline=True)

    embed.set_footer(text="Use !help for commands or !about for more info")

    await ctx.send(embed=embed)


@bot.command(name="typos",
             aliases=["Typo", "TYPOS", "TYPO", "common", "Common", "COMMON"])
async def typos_cmd(ctx):
    """
    Show common command typos and their corrections.
    Helps users who make typing mistakes.
    """
    embed = discord.Embed(
        title="⌨️ Common Command Typos",
        description="Here are common typos and their corrections:",
        color=discord.Color.orange())

    embed.add_field(name="💰 Wallet Commands",
                    value=("`!bal` → `!balance`\n"
                           "`!depo` → `!deposit`\n"
                           "`!with` → `!withdraw`\n"
                           "`!prof` → `!profile`"),
                    inline=True)

    embed.add_field(name="📊 Transaction Commands",
                    value=("`!deb` → `!debit`\n"
                           "`!cred` → `!credit`\n"
                           "`!tx` → `!transaction`\n"
                           "`!hist` → `!transaction`"),
                    inline=True)

    # Check if server has premium access
    is_premium = is_premium_server(ctx.guild.id) if ctx.guild else False

    if is_premium:
        embed.add_field(name="🎮 Game Commands",
                        value=("`!keno` (any case works)\n"
                               "`!dice` or `!d`\n"
                               "`!slot` or `!slots`\n"
                               "`!mine` or `!mines`"),
                        inline=True)
    else:
        embed.add_field(
            name="🎮 Game Commands (Premium)",
            value=f"🚫 **Premium Required** - Use `!premium buy` to unlock\n"
            f"💰 **Cost:** {PREMIUM_COST_QC} QC per server",
            inline=True)

    embed.add_field(name="💡 Pro Tips",
                    value="• Commands are case-insensitive\n"
                    "• Use `!commands` to see all commands\n"
                    "• Use `!quickstart` if you're new\n"
                    "• Report issues with `!bug <message>`",
                    inline=False)

    embed.set_footer(
        text="Most commands work with common variations and typos!")

    await ctx.send(embed=embed)


@bot.command(name="whatis",
             aliases=[
                 "Whatis", "WHATIS", "what", "What", "WHAT", "quanta",
                 "Quanta", "QUANTA"
             ])
async def whatis_cmd(ctx):
    """
    Explain what Quanta Coin is and how it works.
    """
    embed = discord.Embed(
        title="🪙 What is Quanta Coin (QC)?",
        description=
        "Quanta Coin is a digital currency built on Solana blockchain",
        color=discord.Color.purple())

    embed.add_field(
        name="💎 What is QC?",
        value=
        "Quanta Coin (QC) is a digital currency that runs on the Solana blockchain. It's designed to be fast, secure, and easy to use.",
        inline=False)

    embed.add_field(name="⚡ How does it work?",
                    value="• **Deposit SOL** → Get QC automatically\n"
                    "• **1 QC = 0.001 SOL** (fixed rate)\n"
                    "• **Use QC** for games, tips, and transactions\n"
                    "• **Withdraw** QC back to SOL anytime",
                    inline=False)

    # Check if server has premium access
    is_premium = is_premium_server(ctx.guild.id) if ctx.guild else False

    if is_premium:
        embed.add_field(name="🎮 What can you do with QC?",
                        value="• Play provably fair casino games\n"
                        "• Send tips to other users\n"
                        "• Join lotteries and airdrops\n"
                        "• Trade and convert to other currencies",
                        inline=False)
    else:
        embed.add_field(
            name="🎮 What can you do with QC?",
            value="• Send tips to other users\n"
            "• Join lotteries and airdrops\n"
            "• Trade and convert to other currencies\n"
            f"• **Premium games available** - Use `!premium buy` to unlock!",
            inline=False)

    embed.add_field(name="🚀 Getting Started",
                    value="1. Use `!deposit` to get your SOL address\n"
                    "2. Send SOL to that address\n"
                    "3. QC is automatically credited\n"
                    "4. Use `!balance` to check your QC",
                    inline=False)

    embed.set_footer(text="Quanta Coin • Powered by Solana ⚡")

    await ctx.send(embed=embed)


# Auto-generate usage strings for all commands
for command in bot.commands:
    if not command.usage:
        usage = f"!{command.name} " + " ".join(
            f"<{param}>" for param in command.clean_params)
        command.usage = usage
#======END PART
if __name__ == "__main__":
    import asyncio

    async def start():
        await bot.load_extension("cogs.funmeters")
        await bot.load_extension("cogs.alerts")
        await bot.load_extension("cogs.detective")
        # Load Multiplayer cog
        try:
            await bot.load_extension("cogs.multi")
        except Exception as e:
            log.warning(f"Failed to load multi cog: {e}")
        # Load Voice Detective cog
        try:
            await bot.load_extension("cogs.setective")
        except Exception as e:
            log.warning(f"Failed to load setective cog: {e}")
        # Load slash commands extension
        try:
            await bot.load_extension("slash_commands")
        except Exception as e:
            log.warning(f"Failed to load slash commands: {e}")

        # Start background tasks
        asyncio.create_task(update_transaction_statuses())

        await bot.start(TOKEN)

    asyncio.run(start())