import asyncio
import json
import random
import string
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import discord
from discord.ext import commands

# Local DB helpers
from database import get_conn, _transaction, update_balance

# ============================
# Constants & Utilities
# ============================

MAX_PARTY_SIZE = 4
MOVE_COOLDOWN_SECONDS = 2
RICKLE_NAME = "Rickle"
HEALER_FULL_HEAL_COST = 20
SELL_RETURN_RATE = 0.5


def _now() -> int:
    return int(time.time())


def _rand_id(length: int = 6) -> str:
    alphabet = string.ascii_uppercase + string.digits
    return "".join(random.choice(alphabet) for _ in range(length))


def _clean_paragraph(text: str, max_len: int = 500) -> str:
    t = (text or "").replace("\n", " ").strip()
    if len(t) > max_len:
        t = t[:max_len]
    return t


# ============================
# DB Schema (initialized on load)
# ============================


def _multi_init_schema() -> None:
    with _transaction() as cur:
        # Parties
        cur.execute("""
            CREATE TABLE IF NOT EXISTS multi_parties (
                party_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                password TEXT,
                created_at INTEGER NOT NULL,
                created_by INTEGER NOT NULL,
                instance_seed INTEGER NOT NULL,
                never_expires INTEGER NOT NULL DEFAULT 1
            )
            """)

        # Party members
        cur.execute("""
            CREATE TABLE IF NOT EXISTS multi_party_members (
                party_id TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                role TEXT NOT NULL DEFAULT 'member',
                joined_at INTEGER NOT NULL,
                last_active_at INTEGER NOT NULL,
                PRIMARY KEY (party_id, user_id),
                FOREIGN KEY (party_id) REFERENCES multi_parties(party_id) ON DELETE CASCADE
            )
            """)

        # Party state (grid positioning, scene, channels)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS multi_party_state (
                party_id TEXT PRIMARY KEY,
                version INTEGER NOT NULL,
                last_embed_msg_id INTEGER,
                last_channel_id INTEGER,
                last_update INTEGER NOT NULL
            )
            """)

        # Per-user state in party (position, currency, cooldowns)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS multi_party_player_state (
                party_id TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                x INTEGER NOT NULL DEFAULT 0,
                y INTEGER NOT NULL DEFAULT 0,
                zone TEXT NOT NULL DEFAULT 'village',
                next_move_at INTEGER NOT NULL DEFAULT 0,
                rickle INTEGER NOT NULL DEFAULT 100,
                hp INTEGER NOT NULL DEFAULT 30,
                hp_max INTEGER NOT NULL DEFAULT 30,
                level INTEGER NOT NULL DEFAULT 1,
                xp INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (party_id, user_id),
                FOREIGN KEY (party_id) REFERENCES multi_parties(party_id) ON DELETE CASCADE
            )
            """)

        # Chat log (metadata only)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS multi_chat (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                party_id TEXT NOT NULL,
                sender_id INTEGER NOT NULL,
                recipient_id INTEGER, -- null means broadcast to all party
                content TEXT NOT NULL,
                created_at INTEGER NOT NULL
            )
            """)

        # Combat instances per party (realtime GCD simplified)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS multi_combat (
                party_id TEXT PRIMARY KEY,
                enemy_key TEXT NOT NULL,
                enemy_name TEXT NOT NULL,
                enemy_hp INTEGER NOT NULL,
                enemy_hp_max INTEGER NOT NULL,
                started_at INTEGER NOT NULL,
                last_tick INTEGER NOT NULL
            )
            """)

        # Optional: add participants column to multi_combat for deterministic quest credit
        try:
            cur.execute(
                "ALTER TABLE multi_combat ADD COLUMN participants TEXT")
        except Exception:
            pass

        # Inventory (simple stackable for v1)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS multi_inventory (
                party_id TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                item_key TEXT NOT NULL,
                qty INTEGER NOT NULL,
                PRIMARY KEY (party_id, user_id, item_key)
            )
            """)

        # Equipment (one weapon and one armor slot for simplicity)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS multi_equipment (
                party_id TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                weapon_key TEXT,
                weapon_tier INTEGER NOT NULL DEFAULT 0,
                armor_key TEXT,
                armor_tier INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (party_id, user_id)
            )
            """)

        # Party-level bans
        cur.execute("""
            CREATE TABLE IF NOT EXISTS multi_party_bans (
                party_id TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                banned_at INTEGER NOT NULL,
                reason TEXT,
                PRIMARY KEY(party_id, user_id)
            )
            """)

        # Simple quest tracking per user per party
        cur.execute("""
            CREATE TABLE IF NOT EXISTS multi_quests (
                party_id TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                quest_key TEXT NOT NULL,
                status TEXT NOT NULL,         -- accepted, completed, turned_in
                progress INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                PRIMARY KEY (party_id, user_id, quest_key)
            )
            """)

        # Indexes
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_multi_members_user ON multi_party_members(user_id)"
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_multi_player_pos ON multi_party_player_state(party_id, zone, x, y)"
        )


try:
    _multi_init_schema()
except Exception:
    pass

# ============================
# World & Content (v1)
# ============================

ZONES: Dict[str, Dict[str, Any]] = {
    "village": {
        "name":
        "Village",
        "poi": [
            {
                "key": "hall",
                "name": "Town Hall",
                "x": 0,
                "y": 0
            },
            {
                "key": "market",
                "name": "Market",
                "x": 2,
                "y": 0
            },
            {
                "key": "tavern",
                "name": "Tavern",
                "x": -2,
                "y": 0
            },
            {
                "key": "forge",
                "name": "Blacksmith Forge",
                "x": 1,
                "y": -1
            },
        ],
    },
    "forest": {
        "name":
        "Forest",
        "poi": [
            {
                "key": "tracks",
                "name": "Wolf Tracks",
                "x": 5,
                "y": 1
            },
            {
                "key": "river",
                "name": "Riverbank",
                "x": 6,
                "y": -1
            },
        ],
    },
}

ITEMS: Dict[str, Dict[str, Any]] = {
    "potion_minor": {
        "name": "Minor Potion",
        "heal": 10,
        "type": "consumable"
    },
    "speed_boots": {
        "name": "Speed Boots",
        "type": "gear",
        "speed": 1
    },
    "respawner": {
        "name": "Respawner",
        "type": "consumable",
        "revive": True
    },
    "bomb": {
        "name": "Fire Bomb",
        "type": "combat",
        "damage": [10, 18]
    },
    "rope": {
        "name": "Rope",
        "type": "utility"
    },
    "torch": {
        "name": "Torch",
        "type": "utility"
    },
    # Materials for upgrades
    "ore_chunk": {
        "name": "Iron Ore",
        "type": "material"
    },
    "herb_bundle": {
        "name": "Healing Herb",
        "type": "material"
    },
    # Basic equipment keys (logical; not directly inventory-consumed)
    "sword": {
        "name": "Sword",
        "type": "weapon"
    },
    "leather": {
        "name": "Leather Armor",
        "type": "armor"
    },
}

ENEMIES: Dict[str, Dict[str, Any]] = {
    "wolf_pack": {
        "name": "Wolf Pack",
        "hp": 50,
        "atk": 5
    },
    "bandit": {
        "name": "Highway Bandit",
        "hp": 70,
        "atk": 6
    },
    "goblin": {
        "name": "Goblin Scout",
        "hp": 40,
        "atk": 4
    },
}

# ============================
# Helpers
# ============================


def party_exists(party_id: str) -> bool:
    row = get_conn().execute("SELECT 1 FROM multi_parties WHERE party_id=?",
                             (party_id, )).fetchone()
    return bool(row)


def user_parties(user_id: int) -> List[Dict[str, Any]]:
    rows = get_conn().execute(
        """
        SELECT p.party_id, p.name, p.created_at, m.role
        FROM multi_parties p
        JOIN multi_party_members m USING(party_id)
        WHERE m.user_id=?
        ORDER BY p.created_at DESC
        """,
        (int(user_id), ),
    ).fetchall()
    return [dict(r) for r in rows] if rows else []


def party_member_count(party_id: str) -> int:
    row = get_conn().execute(
        "SELECT COUNT(*) AS c FROM multi_party_members WHERE party_id=?",
        (party_id, ),
    ).fetchone()
    return int(row["c"]) if row else 0


def ensure_player_state(party_id: str, user_id: int) -> None:
    with _transaction() as cur:
        cur.execute(
            """
            INSERT OR IGNORE INTO multi_party_player_state
            (party_id, user_id, x, y, zone, next_move_at, rickle, hp, hp_max, level, xp)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)
            """,
            (party_id, int(user_id), 0, 0, "village", 0, 100, 30, 30, 1, 0),
        )


def get_colocated(party_id: str, zone: str, x: int, y: int) -> List[int]:
    rows = get_conn().execute(
        """
        SELECT user_id FROM multi_party_player_state
        WHERE party_id=? AND zone=? AND x=? AND y=?
        """,
        (party_id, zone, int(x), int(y)),
    ).fetchall()
    return [int(r[0]) for r in rows] if rows else []


# ============================
# Vendors & POI helpers
# ============================


def poi_key_for(zone: str, x: int, y: int) -> Optional[str]:
    try:
        for poi in ZONES[zone]["poi"]:
            if int(poi.get("x", 0)) == int(x) and int(poi.get("y",
                                                              0)) == int(y):
                return str(poi.get("key"))
    except Exception:
        pass
    return None


VENDOR_BY_POI: Dict[str, str] = {
    "village:market": "trader",
    "village:tavern": "healer",
    "village:hall": "elder",
    "village:forge": "blacksmith",
    "forest:river": "trader",
}

VENDOR_STOCK: Dict[str, List[Tuple[str, str, int]]] = {
    # (item_key, display_name, price)
    "trader": [
        ("potion_minor", "Minor Potion", 12),
        ("speed_boots", "Speed Boots", 150),
        ("respawner", "Respawner", 100),
        ("bomb", "Fire Bomb", 45),
        ("torch", "Torch", 8),
        ("rope", "Rope", 14),
    ],
    "elder": [
        ("respawner", "Respawner", 90),
    ],
    # healer uses special service + also sells potions
    "healer": [
        ("potion_minor", "Minor Potion", 12),
    ],
    "blacksmith": [
        ("ore_chunk", "Iron Ore", 20),
        ("sword", "Sword Craft (Tier 0)", 50),
        ("leather", "Leather Armor (Tier 0)", 40),
    ],
}


# Price variation schedule (simple hourly rotation)
def _vendor_price_variation(now_ts: Optional[int] = None) -> float:
    t = int((now_ts or _now()) // 3600)  # hour bucket
    # Cycle through small multipliers to create movement
    cycle = [0.9, 1.0, 1.1, 0.95, 1.05]
    return cycle[t % len(cycle)]


# Daily restock (deterministic subset per vendor)
def _vendor_today_stock(
        vendor_key: str,
        now_ts: Optional[int] = None) -> List[Tuple[str, str, int]]:
    base = VENDOR_STOCK.get(vendor_key, [])[:]
    if not base:
        return []
    day = int((now_ts or _now()) // 86400)
    rnd = random.Random(f"{vendor_key}:{day}")
    # Always ensure first item (usually potion) is present
    fixed = base[:1]
    pool = base[1:]
    rnd.shuffle(pool)
    # Pick up to 3 additional items for variety
    pick = pool[:min(3, len(pool))]
    stock = fixed + pick
    # Small chance to add an extra item if vendor has more
    if len(pool) > len(pick) and rnd.random() < 0.35:
        stock.append(pool[len(pick)])
    return stock


# ============================
# Cog
# ============================


class MultiCog(commands.Cog, name="Multi"):

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._locks: Dict[str, asyncio.Lock] = {}
        self._speak_pending: Dict[Tuple[str, int], Dict[str, Any]] = {}

    def _lock(self, party_id: str) -> asyncio.Lock:
        if party_id not in self._locks:
            self._locks[party_id] = asyncio.Lock()
        return self._locks[party_id]

    # ---------- Party Commands ----------

    @commands.group(name="party", invoke_without_command=True)
    async def party_group(self, ctx: commands.Context):
        await ctx.send("Use `!party help` to view commands.")

    @party_group.command(name="help")
    async def party_help(self, ctx: commands.Context):
        tip = "Tip: For best experience, use DMs with the bot while in a party."
        await ctx.send(
            f"Commands:\n"
            f"- !party create <name> [password]\n"
            f"- !party join <party_id> [password]\n"
            f"- !party my  (list your parties)\n"
            f"- !party leave [party_id]\n"
            f"- !party members [party_id]\n"
            f"- !party start [party_id]\n"
            f"- !party where [party_id]\n"
            f"- !speak <@user|all>  (send a paragraph to a co-located user or all)\n"
            f"- !item give @user <item|rickle> [amount]\n\n{tip}")

    @party_group.command(name="create")
    async def party_create(self,
                           ctx: commands.Context,
                           name: str,
                           password: Optional[str] = None):
        # Ensure unique name within system for UX (not enforced, but suggested)
        existing = get_conn().execute(
            "SELECT 1 FROM multi_parties WHERE name=?", (name, )).fetchone()
        if existing:
            return await ctx.send("❌ Name is taken, choose another.")

        party_id = _rand_id()
        now = _now()
        with _transaction() as cur:
            cur.execute(
                """
                INSERT INTO multi_parties(party_id, name, password, created_at, created_by, instance_seed, never_expires)
                VALUES(?,?,?,?,?,?,1)
                """,
                (party_id, name, password, now, int(
                    ctx.author.id), random.randint(1, 1_000_000)),
            )
            cur.execute(
                """
                INSERT OR REPLACE INTO multi_party_state(party_id, version, last_update)
                VALUES(?, 1, ?)
                """,
                (party_id, now),
            )
            cur.execute(
                """
                INSERT OR IGNORE INTO multi_party_members(party_id, user_id, role, joined_at, last_active_at)
                VALUES(?,?,?,?,?)
                """,
                (party_id, int(ctx.author.id), "leader", now, now),
            )
        ensure_player_state(party_id, ctx.author.id)
        await ctx.send(
            f"✅ Party created: `{party_id}` (name: {name})\nAdd a password when creating to restrict joins."
        )

    @party_group.command(name="join")
    async def party_join(self,
                         ctx: commands.Context,
                         party_id: str,
                         password: Optional[str] = None):
        row = get_conn().execute(
            "SELECT name, password FROM multi_parties WHERE party_id=?",
            (party_id, ),
        ).fetchone()
        if not row:
            return await ctx.send("❌ Unknown party id.")
        banned = get_conn().execute(
            "SELECT 1 FROM multi_party_bans WHERE party_id=? AND user_id=?",
            (party_id, int(ctx.author.id)),
        ).fetchone()
        if banned:
            return await ctx.send("❌ You are banned from this party.")
        if row["password"] and row["password"] != password:
            return await ctx.send("❌ Incorrect password.")
        if party_member_count(party_id) >= MAX_PARTY_SIZE:
            return await ctx.send("❌ Party is full.")
        with _transaction() as cur:
            cur.execute(
                """
                INSERT OR IGNORE INTO multi_party_members(party_id, user_id, role, joined_at, last_active_at)
                VALUES(?,?,?,?,?)
                """,
                (party_id, int(ctx.author.id), "member", _now(), _now()),
            )
        ensure_player_state(party_id, ctx.author.id)
        await ctx.send(f"✅ Joined party `{party_id}` (name: {row['name']}).")

    @party_group.command(name="my")
    async def party_my(self, ctx: commands.Context):
        rows = user_parties(ctx.author.id)
        if not rows:
            return await ctx.send("You are not in any parties.")
        lines = [
            f"`{r['party_id']}` — {r['name']} ({r['role']})" for r in rows
        ]
        await ctx.send("Your parties:\n" + "\n".join(lines))

    @party_group.command(name="members")
    async def party_members(self,
                            ctx: commands.Context,
                            party_id: Optional[str] = None):
        if not party_id:
            parts = user_parties(ctx.author.id)
            party_id = parts[0]["party_id"] if parts else None
        if not party_id:
            return await ctx.send("❌ No party specified and none found.")
        rows = get_conn().execute(
            "SELECT user_id, role FROM multi_party_members WHERE party_id=?",
            (party_id, ),
        ).fetchall()
        if not rows:
            return await ctx.send("No members.")
        names = []
        for r in rows:
            try:
                m = ctx.guild.get_member(int(
                    r["user_id"])) if ctx.guild else None
                tag = m.mention if m else str(r["user_id"])
            except Exception:
                tag = str(r["user_id"])
            names.append(f"{tag} ({r['role']})")
        await ctx.send(f"Members of `{party_id}`:\n" + ", ".join(names))

    @party_group.command(name="kick")
    async def party_kick(self,
                         ctx: commands.Context,
                         member: discord.Member,
                         party_id: Optional[str] = None):
        parts = user_parties(ctx.author.id)
        if not party_id:
            party_id = parts[0]["party_id"] if parts else None
        if not party_id:
            return await ctx.send("❌ Join a party first.")
        role_row = get_conn().execute(
            "SELECT role FROM multi_party_members WHERE party_id=? AND user_id=?",
            (party_id, int(ctx.author.id)),
        ).fetchone()
        if not role_row or role_row["role"] not in ("leader", "moderator"):
            return await ctx.send("❌ Only leader or moderator can kick.")
        with _transaction() as cur:
            cur.execute(
                "DELETE FROM multi_party_members WHERE party_id=? AND user_id=?",
                (party_id, int(member.id)))
        await ctx.send(f"🚪 Removed {member.mention} from `{party_id}`.")

    @party_group.command(name="ban")
    async def party_ban(self,
                        ctx: commands.Context,
                        member: discord.Member,
                        party_id: Optional[str] = None,
                        *,
                        reason: str = None):
        parts = user_parties(ctx.author.id)
        if not party_id:
            party_id = parts[0]["party_id"] if parts else None
        if not party_id:
            return await ctx.send("❌ Join a party first.")
        role_row = get_conn().execute(
            "SELECT role FROM multi_party_members WHERE party_id=? AND user_id=?",
            (party_id, int(ctx.author.id)),
        ).fetchone()
        if not role_row or role_row["role"] not in ("leader", "moderator"):
            return await ctx.send("❌ Only leader or moderator can ban.")
        with _transaction() as cur:
            cur.execute(
                "DELETE FROM multi_party_members WHERE party_id=? AND user_id=?",
                (party_id, int(member.id)))
            cur.execute(
                "INSERT OR REPLACE INTO multi_party_bans(party_id, user_id, banned_at, reason) VALUES(?,?,?,?)",
                (party_id, int(member.id), _now(), reason),
            )
        await ctx.send(f"⛔ Banned {member.mention} from `{party_id}`.")

    @party_group.command(name="promote")
    async def party_promote(self,
                            ctx: commands.Context,
                            member: discord.Member,
                            role: str = "moderator",
                            party_id: Optional[str] = None):
        parts = user_parties(ctx.author.id)
        if not party_id:
            party_id = parts[0]["party_id"] if parts else None
        if not party_id:
            return await ctx.send("❌ Join a party first.")
        if role not in ("moderator", "leader"):
            return await ctx.send("❌ Role must be 'moderator' or 'leader'.")
        # Only leader may promote
        role_row = get_conn().execute(
            "SELECT role FROM multi_party_members WHERE party_id=? AND user_id=?",
            (party_id, int(ctx.author.id)),
        ).fetchone()
        if not role_row or role_row["role"] != "leader":
            return await ctx.send("❌ Only leader can promote.")
        with _transaction() as cur:
            if role == "leader":
                # Transfer leadership
                cur.execute(
                    "UPDATE multi_party_members SET role='member' WHERE party_id=? AND user_id=?",
                    (party_id, int(ctx.author.id)),
                )
                cur.execute(
                    "UPDATE multi_party_members SET role='leader' WHERE party_id=? AND user_id=?",
                    (party_id, int(member.id)),
                )
            else:
                cur.execute(
                    "UPDATE multi_party_members SET role='moderator' WHERE party_id=? AND user_id=?",
                    (party_id, int(member.id)),
                )
        await ctx.send(f"⭐ Promoted {member.mention} to {role}.")

    @party_group.command(name="leave")
    async def party_leave(self,
                          ctx: commands.Context,
                          party_id: Optional[str] = None):
        parts = user_parties(ctx.author.id)
        if not party_id:
            party_id = parts[0]["party_id"] if parts else None
        if not party_id:
            return await ctx.send("❌ You are not in any party.")
        with _transaction() as cur:
            cur.execute(
                "DELETE FROM multi_party_members WHERE party_id=? AND user_id=?",
                (party_id, int(ctx.author.id)),
            )
        await ctx.send(f"Left party `{party_id}`.")

    # ---------- Gameplay: Start / Where / Movement ----------

    @party_group.command(name="start")
    async def party_start(self,
                          ctx: commands.Context,
                          party_id: Optional[str] = None):
        parts = user_parties(ctx.author.id)
        if not party_id:
            party_id = parts[0]["party_id"] if parts else None
        if not party_id:
            return await ctx.send("❌ Join or create a party first.")
        await self._render_status(ctx, party_id)

    @party_group.command(name="where")
    async def party_where(self,
                          ctx: commands.Context,
                          party_id: Optional[str] = None):
        parts = user_parties(ctx.author.id)
        if not party_id:
            party_id = parts[0]["party_id"] if parts else None
        if not party_id:
            return await ctx.send("❌ Join or create a party first.")
        await self._render_status(ctx, party_id)

    async def _render_status(self, ctx: commands.Context, party_id: str):
        # Build a simple status embed showing each member and location
        rows = get_conn().execute(
            """
            SELECT m.user_id, ps.zone, ps.x, ps.y, ps.rickle, ps.hp, ps.hp_max
            FROM multi_party_members m
            LEFT JOIN multi_party_player_state ps ON (ps.party_id=m.party_id AND ps.user_id=m.user_id)
            WHERE m.party_id=?
            ORDER BY m.joined_at ASC
            """,
            (party_id, ),
        ).fetchall()
        if not rows:
            return await ctx.send("Party has no members.")
        lines = []
        for r in rows:
            uid = int(r["user_id"]) if r["user_id"] is not None else 0
            try:
                m = ctx.guild.get_member(uid) if ctx.guild else None
                name = m.display_name if m else str(uid)
            except Exception:
                name = str(uid)
            lines.append(
                f"{name}: {r['zone']} ({r['x']},{r['y']}) | HP {r['hp']}/{r['hp_max']} | {RICKLE_NAME} {r['rickle']}"
            )
        tip = "Tip: For best experience, play in DMs with the bot."
        e = discord.Embed(title=f"Party {party_id} — Status",
                          description="\n".join(lines))
        e.set_footer(text=tip)
        view = await self._build_status_view(ctx, party_id)
        msg = await ctx.send(embed=e, view=view)
        with _transaction() as cur:
            cur.execute(
                "UPDATE multi_party_state SET last_embed_msg_id=?, last_channel_id=?, last_update=? WHERE party_id=?",
                (int(msg.id), int(msg.channel.id), _now(), party_id),
            )

    async def _build_status_view(self, ctx: commands.Context,
                                 party_id: str) -> discord.ui.View:
        me = get_conn().execute(
            "SELECT zone,x,y FROM multi_party_player_state WHERE party_id=? AND user_id=?",
            (party_id, int(ctx.author.id)),
        ).fetchone()
        zone = me["zone"] if me else "village"
        x = int(me["x"]) if me else 0
        y = int(me["y"]) if me else 0

        colocated_ids = get_colocated(party_id, zone, x, y)
        colocated_ids = [
            uid for uid in colocated_ids if uid != int(ctx.author.id)
        ]

        view = discord.ui.View(timeout=120)

        def add_move_button(label: str, z: str, tx: int, ty: int):

            async def _callback(inter: discord.Interaction):
                await inter.response.defer()
                await self._handle_move(inter, party_id, int(inter.user.id), z,
                                        tx, ty)

            b = discord.ui.Button(style=discord.ButtonStyle.primary,
                                  label=label)
            b.callback = _callback
            view.add_item(b)

        for poi in ZONES["village"]["poi"]:
            add_move_button(f"Go: {poi['name']}", "village", poi["x"],
                            poi["y"])
        add_move_button("Go: Forest", "forest", 5, 0)

        for uid in colocated_ids[:5]:
            member = None
            try:
                member = ctx.guild.get_member(uid) if ctx.guild else None
            except Exception:
                member = None
            label = f"Speak: {member.display_name if member else uid}"

            async def _spk_cb(inter: discord.Interaction, target_id=uid):
                await inter.response.defer(ephemeral=True)
                await self._begin_speak(inter, party_id, int(inter.user.id),
                                        target_id)

            btn = discord.ui.Button(style=discord.ButtonStyle.secondary,
                                    label=label)
            btn.callback = _spk_cb
            view.add_item(btn)

        async def _spk_all_cb(inter: discord.Interaction):
            await inter.response.defer(ephemeral=True)
            await self._begin_speak(inter, party_id, int(inter.user.id), None)

        btn_spk_all = discord.ui.Button(style=discord.ButtonStyle.secondary,
                                        label="Speak: All")
        btn_spk_all.callback = _spk_all_cb
        view.add_item(btn_spk_all)

        async def _fight_cb(inter: discord.Interaction):
            await inter.response.defer()
            await self._start_fight_if_possible(inter, party_id,
                                                int(inter.user.id))

        btn_fight = discord.ui.Button(style=discord.ButtonStyle.danger,
                                      label="Fight here")
        btn_fight.callback = _fight_cb
        view.add_item(btn_fight)

        async def _attack_cb(inter: discord.Interaction):
            await inter.response.defer()
            await self._attack_enemy(inter, party_id, int(inter.user.id))

        btn_attack = discord.ui.Button(style=discord.ButtonStyle.danger,
                                       label="Attack")
        btn_attack.callback = _attack_cb
        view.add_item(btn_attack)

        # Use item (bomb, potion) quick actions
        async def _use_potion_cb(inter: discord.Interaction):
            await inter.response.defer(ephemeral=True)
            await self._use_item(inter, party_id, int(inter.user.id),
                                 "potion_minor")

        btn_potion = discord.ui.Button(style=discord.ButtonStyle.secondary,
                                       label="Use Potion")
        btn_potion.callback = _use_potion_cb
        view.add_item(btn_potion)

        async def _use_bomb_cb(inter: discord.Interaction):
            await inter.response.defer()
            await self._use_item(inter, party_id, int(inter.user.id), "bomb")

        btn_bomb = discord.ui.Button(style=discord.ButtonStyle.danger,
                                     label="Throw Bomb")
        btn_bomb.callback = _use_bomb_cb
        view.add_item(btn_bomb)

        # Vendor button if at a POI with vendor
        pk = poi_key_for(zone, x, y)
        vendor = VENDOR_BY_POI.get(f"{zone}:{pk}") if pk else None
        if vendor:

            async def _vendor_cb(inter: discord.Interaction, v=vendor):
                await inter.response.defer(ephemeral=True)
                await self._open_vendor(inter, party_id, int(inter.user.id), v)

            btn_vendor = discord.ui.Button(style=discord.ButtonStyle.success,
                                           label="Open Vendor")
            btn_vendor.callback = _vendor_cb
            view.add_item(btn_vendor)

        # Quest: Elder at Town Hall
        if zone == "village" and pk == "hall":

            async def _quest_cb(inter: discord.Interaction):
                await inter.response.defer(ephemeral=True)
                await self._open_elder_quest(inter, party_id,
                                             int(inter.user.id))

            btn_quest = discord.ui.Button(style=discord.ButtonStyle.primary,
                                          label="Speak: Elder (Quest)")
            btn_quest.callback = _quest_cb
            view.add_item(btn_quest)

        # Blacksmith: upgrade menu
        if zone == "village" and pk == "forge":

            async def _forge_cb(inter: discord.Interaction):
                await inter.response.defer(ephemeral=True)
                await self._open_blacksmith(inter, party_id,
                                            int(inter.user.id))

            btn_forge = discord.ui.Button(style=discord.ButtonStyle.primary,
                                          label="Blacksmith (Upgrade)")
            btn_forge.callback = _forge_cb
            view.add_item(btn_forge)

        return view

    async def _handle_move(self, inter: discord.Interaction, party_id: str,
                           user_id: int, zone: str, tx: int, ty: int) -> None:
        row = get_conn().execute(
            "SELECT next_move_at FROM multi_party_player_state WHERE party_id=? AND user_id=?",
            (party_id, int(user_id)),
        ).fetchone()
        now = _now()
        if row and int(row["next_move_at"]) > now:
            return
        bonus = 0
        inv = get_conn().execute(
            "SELECT qty FROM multi_inventory WHERE party_id=? AND user_id=? AND item_key=?",
            (party_id, int(user_id), "speed_boots"),
        ).fetchone()
        if inv and int(inv["qty"]) > 0:
            bonus = 1
        cd = max(1, MOVE_COOLDOWN_SECONDS - bonus)
        with _transaction() as cur:
            cur.execute(
                "UPDATE multi_party_player_state SET zone=?, x=?, y=?, next_move_at=? WHERE party_id=? AND user_id=?",
                (zone, int(tx), int(ty), now + cd, party_id, int(user_id)),
            )
        # Healer passive: if at healer, optionally restore small HP for free
        pk = poi_key_for(zone, tx, ty)
        if VENDOR_BY_POI.get(f"{zone}:{pk}") == "healer":
            try:
                with _transaction() as cur:
                    cur.execute(
                        "UPDATE multi_party_player_state SET hp=MIN(hp_max, hp+5) WHERE party_id=? AND user_id=?",
                        (party_id, int(user_id)),
                    )
            except Exception:
                pass
        coloc = get_colocated(party_id, zone, tx, ty)
        coloc = [uid for uid in coloc if uid != user_id]
        if coloc:
            names = []
            try:
                for uid in coloc:
                    m = inter.guild.get_member(uid) if inter.guild else None
                    names.append(m.mention if m else f"<@{uid}>")
            except Exception:
                names = [f"<@{uid}>" for uid in coloc]
            await inter.followup.send(f"👥 You see {', '.join(names)} here.",
                                      ephemeral=True)
        await self._refresh_panel(inter.client, party_id)

    async def _refresh_panel(self, bot: commands.Bot, party_id: str) -> None:
        st = get_conn().execute(
            "SELECT last_embed_msg_id,last_channel_id FROM multi_party_state WHERE party_id=?",
            (party_id, ),
        ).fetchone()
        if not st or not st["last_embed_msg_id"] or not st["last_channel_id"]:
            return
        try:
            chan = bot.get_channel(int(st["last_channel_id"]))
            if not chan:
                return
            msg = await chan.fetch_message(int(st["last_embed_msg_id"]))
            rows = get_conn().execute(
                """
                SELECT m.user_id, ps.zone, ps.x, ps.y, ps.rickle, ps.hp, ps.hp_max
                FROM multi_party_members m
                LEFT JOIN multi_party_player_state ps ON (ps.party_id=m.party_id AND ps.user_id=m.user_id)
                WHERE m.party_id=?
                ORDER BY m.joined_at ASC
                """,
                (party_id, ),
            ).fetchall()
            lines = []
            for r in rows:
                uid = int(r["user_id"]) if r["user_id"] is not None else 0
                try:
                    m = chan.guild.get_member(uid) if chan.guild else None
                    name = m.display_name if m else str(uid)
                except Exception:
                    name = str(uid)
                lines.append(
                    f"{name}: {r['zone']} ({r['x']},{r['y']}) | HP {r['hp']}/{r['hp_max']} | {RICKLE_NAME} {r['rickle']}"
                )
            tip = "Tip: For best experience, play in DMs with the bot."
            e = discord.Embed(title=f"Party {party_id} — Status",
                              description="\n".join(lines))
            e.set_footer(text=tip)
            # Build simple pseudo-context from first member to render view
            any_member = int(rows[0]["user_id"]) if rows else 0

            class _Pctx:

                def __init__(self, guild, author_id):
                    self.guild = guild

                    class _A:

                        def __init__(self, id):
                            self.id = id

                    self.author = _A(author_id)

            pctx = _Pctx(chan.guild, any_member)
            view = await self._build_status_view(pctx, party_id)
            await msg.edit(embed=e, view=view)
        except Exception:
            return

    async def _begin_speak(self, inter: discord.Interaction, party_id: str,
                           user_id: int, recipient_id: Optional[int]) -> None:
        self._speak_pending[(party_id, user_id)] = {
            "recipient_id": recipient_id,
            "expires_at": time.time() + 60,
        }
        if recipient_id is None:
            await inter.followup.send(
                "Type your paragraph now to speak to the whole party.",
                ephemeral=True)
        else:
            await inter.followup.send(
                "Type your paragraph now to message that user privately.",
                ephemeral=True)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot:
            return
        parts = user_parties(message.author.id)
        if not parts:
            return
        party_id = parts[0]["party_id"]
        key = (party_id, int(message.author.id))
        p = self._speak_pending.get(key)
        if not p:
            return
        if p["expires_at"] < time.time():
            del self._speak_pending[key]
            return
        content = _clean_paragraph(message.content)
        recipient_id = p["recipient_id"]
        with _transaction() as cur:
            cur.execute(
                "INSERT INTO multi_chat(party_id, sender_id, recipient_id, content, created_at) VALUES(?,?,?,?,?)",
                (party_id, int(
                    message.author.id), recipient_id, content, _now()),
            )
        del self._speak_pending[key]
        if recipient_id is None:
            try:
                await message.channel.send(
                    f"🗣️ {message.author.mention} to party: {content}")
            except Exception:
                pass
        else:
            delivered = False
            try:
                user = await self.bot.fetch_user(recipient_id)
                await user.send(
                    f"✉️ From {message.author.display_name}: {content}")
                delivered = True
            except Exception:
                pass
            if not delivered:
                try:
                    await message.channel.send(
                        f"✉️ Private to <@{recipient_id}> from {message.author.mention}: {content}"
                    )
                except Exception:
                    pass

    def _combat_active(self, party_id: str) -> Optional[Dict[str, Any]]:
        row = get_conn().execute(
            "SELECT * FROM multi_combat WHERE party_id=?",
            (party_id, ),
        ).fetchone()
        return dict(row) if row else None

    async def _start_fight_if_possible(self, inter: discord.Interaction,
                                       party_id: str, user_id: int) -> None:
        me = get_conn().execute(
            "SELECT zone,x,y FROM multi_party_player_state WHERE party_id=? AND user_id=?",
            (party_id, int(user_id)),
        ).fetchone()
        if not me:
            return
        coloc = get_colocated(party_id, me["zone"], me["x"], me["y"]) or []
        if len(coloc) == 0:
            coloc = [user_id]
        count = len(coloc)
        if self._combat_active(party_id):
            await inter.followup.send("⚔️ A fight is already in progress.",
                                      ephemeral=True)
            return
        enemy_key = "wolf_pack" if me["zone"] == "forest" else random.choice(
            list(ENEMIES.keys()))
        base = ENEMIES[enemy_key]
        hp = int(base["hp"]) + max(0, count - 1) * int(
            base["hp"])  # scale linearly by participants
        with _transaction() as cur:
            cur.execute(
                "INSERT OR REPLACE INTO multi_combat(party_id, enemy_key, enemy_name, enemy_hp, enemy_hp_max, started_at, last_tick, participants) VALUES(?,?,?,?,?,?,?,?)",
                (party_id, enemy_key, base["name"], hp, hp, _now(), _now(),
                 json.dumps(coloc)),
            )
        await inter.followup.send(
            f"⚔️ Encounter! {base['name']} appears with {hp} HP. Use Attack!",
            ephemeral=True)
        await self._refresh_panel(inter.client, party_id)

    async def _attack_enemy(self, inter: discord.Interaction, party_id: str,
                            user_id: int) -> None:
        cmb = self._combat_active(party_id)
        if not cmb:
            await inter.followup.send("No enemy here.", ephemeral=True)
            return
        # Base damage plus weapon tier bonus
        base_dmg = random.randint(4, 8)
        w_bonus = 0
        try:
            row_eq = get_conn().execute(
                "SELECT weapon_tier FROM multi_equipment WHERE party_id=? AND user_id=?",
                (party_id, int(user_id)),
            ).fetchone()
            w_bonus = int(row_eq["weapon_tier"]) if row_eq else 0
        except Exception:
            w_bonus = 0
        dmg = base_dmg + w_bonus
        # Simple enemy counterattack chance
        retaliate = random.random() < 0.35
        new_hp = max(0, int(cmb["enemy_hp"]) - dmg)
        with _transaction() as cur:
            cur.execute(
                "UPDATE multi_combat SET enemy_hp=?, last_tick=? WHERE party_id=?",
                (new_hp, _now(), party_id),
            )
        # Apply retaliation to attacker
        if retaliate:
            try:
                dmg_back = random.randint(2, 6)
                with _transaction() as cur:
                    cur.execute(
                        "UPDATE multi_party_player_state SET hp=MAX(0, hp-?) WHERE party_id=? AND user_id=?",
                        (dmg_back, party_id, int(user_id)),
                    )
                # Check for downed player and auto-respawn if item exists
                rowhp = get_conn().execute(
                    "SELECT hp,hp_max FROM multi_party_player_state WHERE party_id=? AND user_id=?",
                    (party_id, int(user_id)),
                ).fetchone()
                if rowhp and int(rowhp["hp"]) <= 0:
                    await self._handle_respawn(inter, party_id, int(user_id))
            except Exception:
                pass
        if new_hp <= 0:
            members = get_conn().execute(
                "SELECT user_id FROM multi_party_members WHERE party_id=?",
                (party_id, ),
            ).fetchall()
            reward_r = 10
            reward_xp = 5
            # Optional: bonus for participants if stored
            try:
                parts = json.loads(cmb.get("participants") or "[]")
                if isinstance(parts, list) and len(parts) > 1:
                    reward_r += 3
                    reward_xp += 2
            except Exception:
                pass
            with _transaction() as cur:
                for r in members:
                    cur.execute(
                        "UPDATE multi_party_player_state SET rickle=rickle+?, xp=xp+? WHERE party_id=? AND user_id=?",
                        (reward_r, reward_xp, party_id, int(r["user_id"])),
                    )
                cur.execute("DELETE FROM multi_combat WHERE party_id=?",
                            (party_id, ))
            await inter.followup.send(
                f"🏆 Enemy defeated! Everyone gains {reward_r} {RICKLE_NAME} and {reward_xp} XP.",
                ephemeral=False)
            # Quest completion check: wolves_tracks at forest:tracks
            try:
                me = get_conn().execute(
                    "SELECT zone,x,y FROM multi_party_player_state WHERE party_id=? AND user_id=?",
                    (party_id, int(user_id)),
                ).fetchone()
                if me and me["zone"] == "forest":
                    pk = poi_key_for(me["zone"], int(me["x"]), int(me["y"]))
                    if pk == "tracks":
                        now = _now()
                        with _transaction() as cur:
                            cur.execute(
                                "UPDATE multi_quests SET status='completed', progress=1, updated_at=? WHERE party_id=? AND user_id=? AND quest_key=? AND status='accepted'",
                                (now, party_id, int(user_id), "wolves_tracks"),
                            )
            except Exception:
                pass
        else:
            await inter.followup.send(
                f"You hit for {dmg}. Enemy HP now {new_hp}.", ephemeral=True)
        await self._refresh_panel(inter.client, party_id)

    async def _handle_respawn(self, inter: discord.Interaction, party_id: str,
                              user_id: int) -> None:
        # Try consume respawner; else send to village hall with partial HP
        have = get_conn().execute(
            "SELECT qty FROM multi_inventory WHERE party_id=? AND user_id=? AND item_key=?",
            (party_id, int(user_id), "respawner"),
        ).fetchone()
        if have and int(have["qty"]) > 0:
            with _transaction() as cur:
                cur.execute(
                    "UPDATE multi_inventory SET qty=qty-1 WHERE party_id=? AND user_id=? AND item_key=?",
                    (party_id, int(user_id), "respawner"),
                )
                cur.execute(
                    "UPDATE multi_party_player_state SET hp=GREATEST(1, hp_max//2) WHERE party_id=? AND user_id=?",
                    (party_id, int(user_id)),
                )
            try:
                await inter.followup.send(
                    "❤️ Respawner activated! You are revived at half HP.",
                    ephemeral=True)
            except Exception:
                pass
            return
        # Fallback: move to village hall at 1 HP
        with _transaction() as cur:
            cur.execute(
                "UPDATE multi_party_player_state SET zone='village', x=0, y=0, hp=1 WHERE party_id=? AND user_id=?",
                (party_id, int(user_id)),
            )
        try:
            await inter.followup.send(
                "💀 You were downed. You respawned at Village Hall with 1 HP.",
                ephemeral=True)
        except Exception:
            pass

    async def _use_item(self, inter: discord.Interaction, party_id: str,
                        user_id: int, item_key: str) -> None:
        # Check inventory
        have = get_conn().execute(
            "SELECT qty FROM multi_inventory WHERE party_id=? AND user_id=? AND item_key=?",
            (party_id, int(user_id), item_key),
        ).fetchone()
        if not have or int(have["qty"]) <= 0:
            return await inter.followup.send("❌ You don't have that item.",
                                             ephemeral=True)
        item = ITEMS.get(item_key) or {}
        t = item.get("type")
        # Potion: heal self
        if item_key == "potion_minor":
            with _transaction() as cur:
                cur.execute(
                    "UPDATE multi_party_player_state SET hp=MIN(hp_max, hp+?) WHERE party_id=? AND user_id=?",
                    (int(item.get("heal", 10)), party_id, int(user_id)),
                )
                cur.execute(
                    "UPDATE multi_inventory SET qty=qty-1 WHERE party_id=? AND user_id=? AND item_key=?",
                    (party_id, int(user_id), item_key),
                )
            await inter.followup.send("🧪 Drank a potion.", ephemeral=True)
        elif item_key == "bomb":
            cmb = self._combat_active(party_id)
            if not cmb:
                return await inter.followup.send("No enemy to bomb.",
                                                 ephemeral=True)
            rng = item.get("damage", [10, 18])
            dmg = random.randint(int(rng[0]), int(rng[1]))
            new_hp = max(0, int(cmb["enemy_hp"]) - dmg)
            with _transaction() as cur:
                cur.execute(
                    "UPDATE multi_combat SET enemy_hp=?, last_tick=? WHERE party_id=?",
                    (new_hp, _now(), party_id),
                )
                cur.execute(
                    "UPDATE multi_inventory SET qty=qty-1 WHERE party_id=? AND user_id=? AND item_key=?",
                    (party_id, int(user_id), item_key),
                )
            if new_hp <= 0:
                with _transaction() as cur:
                    cur.execute("DELETE FROM multi_combat WHERE party_id=?",
                                (party_id, ))
                await inter.followup.send(
                    f"💣 Bomb dealt {dmg}. Enemy defeated!", ephemeral=False)
            else:
                await inter.followup.send(
                    f"💣 Bomb dealt {dmg}. Enemy HP now {new_hp}.",
                    ephemeral=False)
        else:
            return await inter.followup.send("Item can't be used here.",
                                             ephemeral=True)
        await self._refresh_panel(inter.client, party_id)

    async def _open_blacksmith(self, inter: discord.Interaction, party_id: str,
                               user_id: int) -> None:
        # Show current equipment and allow upgrades with ore + Rickle
        row = get_conn().execute(
            "SELECT weapon_key,weapon_tier,armor_key,armor_tier FROM multi_equipment WHERE party_id=? AND user_id=?",
            (party_id, int(user_id)),
        ).fetchone()
        w_key = row["weapon_key"] if row else None
        w_tier = int(row["weapon_tier"]) if row else 0
        a_key = row["armor_key"] if row else None
        a_tier = int(row["armor_tier"]) if row else 0

        e = discord.Embed(
            title="Blacksmith",
            description=(f"Weapon: {w_key or 'None'} (Tier {w_tier})\n"
                         f"Armor: {a_key or 'None'} (Tier {a_tier})\n\n"
                         "Upgrades require Iron Ore and Rickle."),
        )
        view = discord.ui.View(timeout=60)

        async def _craft_weapon(inner: discord.Interaction):
            await inner.response.defer(ephemeral=True)
            # Cost formula: 1 + tier ore, price 30 + 20*tier
            rowp = get_conn().execute(
                "SELECT rickle FROM multi_party_player_state WHERE party_id=? AND user_id=?",
                (party_id, int(user_id)),
            ).fetchone()
            have_ore = get_conn().execute(
                "SELECT qty FROM multi_inventory WHERE party_id=? AND user_id=? AND item_key='ore_chunk'",
                (party_id, int(user_id)),
            ).fetchone()
            price = 30 + 20 * w_tier
            need_ore = 1 + w_tier
            if not rowp or int(rowp["rickle"]) < price:
                return await inner.followup.send(
                    f"❌ Need {price} {RICKLE_NAME}.", ephemeral=True)
            if not have_ore or int(have_ore["qty"]) < need_ore:
                return await inner.followup.send(
                    f"❌ Need {need_ore}× Iron Ore.", ephemeral=True)
            with _transaction() as cur:
                cur.execute(
                    "UPDATE multi_party_player_state SET rickle=rickle-? WHERE party_id=? AND user_id=?",
                    (price, party_id, int(user_id)),
                )
                cur.execute(
                    "UPDATE multi_inventory SET qty=qty-? WHERE party_id=? AND user_id=? AND item_key='ore_chunk'",
                    (need_ore, party_id, int(user_id)),
                )
                cur.execute(
                    "INSERT INTO multi_equipment(party_id, user_id, weapon_key, weapon_tier) VALUES(?,?, 'sword', 0)\n                     ON CONFLICT(party_id, user_id) DO UPDATE SET weapon_key='sword', weapon_tier=multi_equipment.weapon_tier+1",
                    (party_id, int(user_id)),
                )
            await inner.followup.send("⚒️ Weapon upgraded!", ephemeral=True)
            await self._refresh_panel(inner.client, party_id)

        async def _craft_armor(inner: discord.Interaction):
            await inner.response.defer(ephemeral=True)
            rowp = get_conn().execute(
                "SELECT rickle FROM multi_party_player_state WHERE party_id=? AND user_id=?",
                (party_id, int(user_id)),
            ).fetchone()
            have_ore = get_conn().execute(
                "SELECT qty FROM multi_inventory WHERE party_id=? AND user_id=? AND item_key='ore_chunk'",
                (party_id, int(user_id)),
            ).fetchone()
            price = 25 + 15 * a_tier
            need_ore = 1 + max(0, a_tier - 1)
            if not rowp or int(rowp["rickle"]) < price:
                return await inner.followup.send(
                    f"❌ Need {price} {RICKLE_NAME}.", ephemeral=True)
            if not have_ore or int(have_ore["qty"]) < need_ore:
                return await inner.followup.send(
                    f"❌ Need {need_ore}× Iron Ore.", ephemeral=True)
            with _transaction() as cur:
                cur.execute(
                    "UPDATE multi_party_player_state SET rickle=rickle-? WHERE party_id=? AND user_id=?",
                    (price, party_id, int(user_id)),
                )
                cur.execute(
                    "UPDATE multi_inventory SET qty=qty-? WHERE party_id=? AND user_id=? AND item_key='ore_chunk'",
                    (need_ore, party_id, int(user_id)),
                )
                cur.execute(
                    "INSERT INTO multi_equipment(party_id, user_id, armor_key, armor_tier) VALUES(?,?, 'leather', 0)\n                     ON CONFLICT(party_id, user_id) DO UPDATE SET armor_key='leather', armor_tier=multi_equipment.armor_tier+1",
                    (party_id, int(user_id)),
                )
            await inner.followup.send("🛡️ Armor upgraded!", ephemeral=True)
            await self._refresh_panel(inner.client, party_id)

        view.add_item(
            discord.ui.Button(style=discord.ButtonStyle.secondary,
                              label="Upgrade Weapon",
                              callback=_craft_weapon))
        view.add_item(
            discord.ui.Button(style=discord.ButtonStyle.secondary,
                              label="Upgrade Armor",
                              callback=_craft_armor))
        await inter.followup.send(embed=e, view=view, ephemeral=True)

    # ---------- Vendor (Buy/Sell/Heal) ----------

    async def _open_vendor(self, inter: discord.Interaction, party_id: str,
                           user_id: int, vendor_key: str) -> None:
        stock = _vendor_today_stock(vendor_key)
        if not stock:
            await inter.followup.send("Vendor has nothing right now.",
                                      ephemeral=True)
            return
        row = get_conn().execute(
            "SELECT rickle FROM multi_party_player_state WHERE party_id=? AND user_id=?",
            (party_id, int(user_id)),
        ).fetchone()
        rickle = int(row["rickle"]) if row else 0
        mult = _vendor_price_variation()
        desc = [f"Your {RICKLE_NAME}: {rickle}", f"Prices today: ×{mult:.2f}"]
        for ik, name, price in stock:
            p_show = int(round(price * mult))
            desc.append(f"• {name} — {p_show} {RICKLE_NAME}")
        e = discord.Embed(title=f"{vendor_key.title()} — Shop",
                          description="\n".join(desc))
        view = discord.ui.View(timeout=60)

        for ik, name, price in stock:

            async def _buy_cb(inner: discord.Interaction,
                              item_key=ik,
                              base_price=price,
                              name_i=name):
                await inner.response.defer(ephemeral=True)
                rowi = get_conn().execute(
                    "SELECT rickle FROM multi_party_player_state WHERE party_id=? AND user_id=?",
                    (party_id, int(user_id)),
                ).fetchone()
                bal = int(rowi["rickle"]) if rowi else 0
                price_i = int(round(base_price * _vendor_price_variation()))
                if bal < price_i:
                    return await inner.followup.send(
                        f"❌ Need {price_i} {RICKLE_NAME}.", ephemeral=True)
                with _transaction() as cur:
                    cur.execute(
                        "UPDATE multi_party_player_state SET rickle=rickle-? WHERE party_id=? AND user_id=?",
                        (price_i, party_id, int(user_id)),
                    )
                    cur.execute(
                        "INSERT INTO multi_inventory(party_id, user_id, item_key, qty) VALUES(?,?,?,1)\n                         ON CONFLICT(party_id, user_id, item_key) DO UPDATE SET qty=qty+1",
                        (party_id, int(user_id), item_key),
                    )
                await inner.followup.send(f"✅ Bought {name_i}.",
                                          ephemeral=True)
                await self._refresh_panel(inner.client, party_id)

            p_show = int(round(price * mult))
            b_buy = discord.ui.Button(style=discord.ButtonStyle.success,
                                      label=f"Buy: {name} ({p_show})")
            b_buy.callback = _buy_cb
            view.add_item(b_buy)

        # Sell items back (buyback)
        async def _sell_cb(inner: discord.Interaction):
            await inner.response.defer(ephemeral=True)
            inv = get_conn().execute(
                "SELECT item_key, qty FROM multi_inventory WHERE party_id=? AND user_id=? AND qty>0",
                (party_id, int(user_id)),
            ).fetchall()
            if not inv:
                return await inner.followup.send("You have nothing to sell.",
                                                 ephemeral=True)
            e2 = discord.Embed(title="Sell Items",
                               description="Select an item to sell back.")
            view2 = discord.ui.View(timeout=60)
            for r in inv[:10]:
                ik = r["item_key"]
                qty = int(r["qty"]) or 0
                meta = next(((n, pr)
                             for k, n, pr in VENDOR_STOCK.get(vendor_key, [])
                             if k == ik), None)
                if not meta:
                    continue
                name_i, base_price = meta
                sell_price = int(round(base_price * SELL_RETURN_RATE))

                async def _sell_item(inner2: discord.Interaction,
                                     item_key=ik,
                                     name_i=name_i,
                                     price_i=sell_price):
                    await inner2.response.defer(ephemeral=True)
                    have = get_conn().execute(
                        "SELECT qty FROM multi_inventory WHERE party_id=? AND user_id=? AND item_key=?",
                        (party_id, int(user_id), item_key),
                    ).fetchone()
                    if not have or int(have["qty"]) <= 0:
                        return await inner2.followup.send(
                            "No more of that item.", ephemeral=True)
                    with _transaction() as cur:
                        cur.execute(
                            "UPDATE multi_inventory SET qty=qty-1 WHERE party_id=? AND user_id=? AND item_key=?",
                            (party_id, int(user_id), item_key),
                        )
                        cur.execute(
                            "UPDATE multi_party_player_state SET rickle=rickle+? WHERE party_id=? AND user_id=?",
                            (price_i, party_id, int(user_id)),
                        )
                    await inner2.followup.send(
                        f"💰 Sold {name_i} for {price_i} {RICKLE_NAME}.",
                        ephemeral=True)
                    await self._refresh_panel(inner2.client, party_id)

                b_sell = discord.ui.Button(
                    style=discord.ButtonStyle.secondary,
                    label=f"Sell {name_i} ({qty}) for {sell_price}")
                b_sell.callback = _sell_item
                view2.add_item(b_sell)
            await inner.followup.send(embed=e2, view=view2, ephemeral=True)

        b_sell_menu = discord.ui.Button(style=discord.ButtonStyle.secondary,
                                        label="Sell items")
        b_sell_menu.callback = _sell_cb
        view.add_item(b_sell_menu)

        # Healer: offer paid full heal
        if vendor_key == "healer":

            async def _full_heal(inner: discord.Interaction):
                await inner.response.defer(ephemeral=True)
                rowi = get_conn().execute(
                    "SELECT rickle,hp,hp_max FROM multi_party_player_state WHERE party_id=? AND user_id=?",
                    (party_id, int(user_id)),
                ).fetchone()
                if not rowi:
                    return
                if int(rowi["hp"]) >= int(rowi["hp_max"]):
                    return await inner.followup.send(
                        "You're already at full HP.", ephemeral=True)
                if int(rowi["rickle"]) < HEALER_FULL_HEAL_COST:
                    return await inner.followup.send(
                        f"❌ Need {HEALER_FULL_HEAL_COST} {RICKLE_NAME}.",
                        ephemeral=True)
                with _transaction() as cur:
                    cur.execute(
                        "UPDATE multi_party_player_state SET rickle=rickle-?, hp=hp_max WHERE party_id=? AND user_id=?",
                        (HEALER_FULL_HEAL_COST, party_id, int(user_id)),
                    )
                await inner.followup.send("✨ Healer restored you to full HP.",
                                          ephemeral=True)
                await self._refresh_panel(inner.client, party_id)

            b_heal = discord.ui.Button(
                style=discord.ButtonStyle.primary,
                label=f"Full Heal ({HEALER_FULL_HEAL_COST})")
            b_heal.callback = _full_heal
            view.add_item(b_heal)

        await inter.followup.send(embed=e, view=view, ephemeral=True)

    # ---------- Elder Quest ----------

    async def _open_elder_quest(self, inter: discord.Interaction,
                                party_id: str, user_id: int) -> None:
        # Simple quest: "Wolves at the tracks" — accept, then defeat one enemy at forest tracks
        now = _now()
        row = get_conn().execute(
            "SELECT status,progress FROM multi_quests WHERE party_id=? AND user_id=? AND quest_key=?",
            (party_id, int(user_id), "wolves_tracks"),
        ).fetchone()
        status = row["status"] if row else None
        progress = int(row["progress"]) if row else 0
        if not status:
            # Offer quest
            e = discord.Embed(
                title="Village Elder",
                description=
                "Wolves trouble our hunters at the tracks. Will you drive them off?"
            )
            view = discord.ui.View(timeout=60)

            async def _accept(inner: discord.Interaction):
                await inner.response.defer(ephemeral=True)
                with _transaction() as cur:
                    cur.execute(
                        "INSERT OR REPLACE INTO multi_quests(party_id, user_id, quest_key, status, progress, created_at, updated_at) VALUES(?,?,?,?,?,?,?)",
                        (party_id, int(user_id), "wolves_tracks", "accepted",
                         0, now, now),
                    )
                await inner.followup.send(
                    "✅ Quest accepted: Wolves at the Tracks.", ephemeral=True)

            b_accept = discord.ui.Button(style=discord.ButtonStyle.primary,
                                         label="Accept")
            b_accept.callback = _accept
            view.add_item(b_accept)
            return await inter.followup.send(embed=e,
                                             view=view,
                                             ephemeral=True)
        if status == "accepted":
            e = discord.Embed(
                title="Village Elder",
                description=
                "Drive off the wolves at the forest tracks. Return after victory."
            )
            return await inter.followup.send(embed=e, ephemeral=True)
        if status == "completed":
            # Turn-in
            reward_r = 20
            reward_xp = 10
            with _transaction() as cur:
                cur.execute(
                    "UPDATE multi_quests SET status='turned_in', updated_at=? WHERE party_id=? AND user_id=? AND quest_key=?",
                    (now, party_id, int(user_id), "wolves_tracks"),
                )
                cur.execute(
                    "UPDATE multi_party_player_state SET rickle=rickle+?, xp=xp+? WHERE party_id=? AND user_id=?",
                    (reward_r, reward_xp, party_id, int(user_id)),
                )
            return await inter.followup.send(
                f"🎖️ Quest complete! +{reward_r} {RICKLE_NAME}, +{reward_xp} XP.",
                ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(MultiCog(bot))
