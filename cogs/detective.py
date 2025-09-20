from __future__ import annotations
import discord
from discord.ext import commands


# ---------------- City Districts: Workshop & Shadows Guild ----------------
async def city_workshop(ctx: commands.Context, user_id: int, char: Character,
                        class_name: str):
    embed, extra_file = mk_rich_embed(
        "⚙️ Artificer's Workshop",
        "Sparks shower from runic anvils. The artificer peers over lenses: 'Socket a rune or craft a trinket?'",
        char,
        C_GOLD,
        "blacksmith_forge.png",
        user_id=user_id)
    choices = [
        ("Socket a rune (free)", "ws.socket"),
        ("Craft trinket (20 Gold)", "ws.craft"),
        ("Return to city", "ws.back"),
    ]
    view = ChoiceView(user_id, choices)
    msg = await send_embed(ctx, embed, view=view, extra_file=extra_file)
    set_story_state(user_id, "chapter4_city", char, class_name)
    try:
        inter = await ctx.bot.wait_for(
            "interaction",
            check=lambda i: getattr(i, "message", None) and getattr(
                i.message, "id", None
            ) == msg.id and i.user and i.user.id == user_id,
            timeout=IDLE_TIMEOUT)
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "ws.socket":
            # Simple socketing: if player has any rune_* item, convert to permanent perk
            inv = detective_inventory_get(user_id)
            socketed = False
            for k in ["rune_power", "rune_focus", "rune_grace"]:
                if inv.get(k, 0) > 0:
                    detective_inventory_consume(user_id, k, 1)
                    perk_map = {
                        "rune_power": "veteran",
                        "rune_focus": "sage_mind",
                        "rune_grace": "shadowdance",
                    }
                    detective_perk_add(user_id, perk_map[k], 1)
                    await ctx.send(embed=mk_embed(
                        "Rune Socketed",
                        f"{ITEMS[k]['name']} set into gear → {PERKS[perk_map[k]]['name']} +1.",
                        C_SUCCESS))
                    socketed = True
                    break
            if not socketed:
                await ctx.send(embed=mk_embed(
                    "No Runes", "Bring a rune to socket.", C_INFO))
            await city_workshop(ctx, user_id, char, class_name)
        elif cid == "ws.craft":
            cost = 20
            if spend_story_gold(user_id, cost):
                key = random.choice(["rune_power", "rune_focus", "rune_grace"])
                detective_inventory_add(user_id, key, 1)
                await ctx.send(embed=mk_embed(
                    "Trinket Forged", f"You crafted {ITEMS[key]['name']}.",
                    C_SUCCESS))
            else:
                await ctx.send(embed=mk_embed(
                    "Short on Gold", "Crafting requires 20 Gold.", C_DANGER))
            await city_workshop(ctx, user_id, char, class_name)
        else:
            await chapter4_city(ctx, user_id, char, class_name)
    except asyncio.TimeoutError:
        await handle_story_timeout(ctx, user_id)


async def city_shadows_guild(ctx: commands.Context, user_id: int,
                             char: Character, class_name: str):
    embed, extra_file = mk_rich_embed(
        "🕸️ Shadows Guild",
        "Cloaked figures trade whispers for favors. A guildmaster taps a dagger hilt: 'Work for us?'",
        char,
        C_SHADOW,
        "market_stalls.png",
        user_id=user_id)
    choices = [
        ("Take a contract (15 Gold)", "sg.contract"),
        ("Fence goods", "sg.fence"),
        ("Return to city", "sg.back"),
    ]
    view = ChoiceView(user_id, choices)
    msg = await send_embed(ctx, embed, view=view, extra_file=extra_file)
    set_story_state(user_id, "chapter4_city", char, class_name)
    try:
        inter = await ctx.bot.wait_for(
            "interaction",
            check=lambda i: getattr(i, "message", None) and getattr(
                i.message, "id", None
            ) == msg.id and i.user and i.user.id == user_id,
            timeout=IDLE_TIMEOUT)
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "sg.contract":
            # Quick stealth job → DEX check for bonus
            base = 15
            bonus = 5 if random.random() < min(0.85, 0.35 +
                                               char.dex / 18) else 0
            add_story_gold(user_id, base + bonus)
            await ctx.send(embed=mk_embed(
                "Dark Errand",
                f"Contract complete. Paid {gold_text(base + bonus)}.",
                C_SUCCESS))
            await city_shadows_guild(ctx, user_id, char, class_name)
        elif cid == "sg.fence":
            # Sell a random non-quest item if available
            inv = detective_inventory_get(user_id)
            sellable = [
                k for k, v in inv.items()
                if v > 0 and ITEMS.get(k, {}).get("type") not in ("quest",
                                                                  None)
            ]
            if not sellable:
                await ctx.send(
                    embed=mk_embed("Nothing to Fence",
                                   "No goods the guild will take.", C_INFO))
            else:
                k = random.choice(sellable)
                value = max(5, ITEMS.get(k, {}).get("price", 10) // 2)
                detective_inventory_consume(user_id, k, 1)
                add_story_gold(user_id, value)
                char.gold += value
                await ctx.send(embed=mk_embed(
                    "Quiet Sale",
                    f"Moved one {ITEMS.get(k, {}).get('name', k)} for {gold_text(value)}.",
                    C_SUCCESS))
            # Chance to recruit a wolf pup companion after successful fence
            if random.random(
            ) < 0.25 and not char.reputation.get("companion_wolf_pup"):
                char.reputation["companion_wolf_pup"] = 1
                await ctx.send(embed=mk_embed(
                    "New Companion",
                    "A wolf pup starts tailing you through the alleys.",
                    C_SUCCESS))
            await city_shadows_guild(ctx, user_id, char, class_name)
        else:
            await chapter4_city(ctx, user_id, char, class_name)
    except asyncio.TimeoutError:
        await handle_story_timeout(ctx, user_id)


async def city_world_events(ctx: commands.Context, user_id: int,
                            char: Character, class_name: str):
    embed, extra_file = mk_rich_embed(
        "🪧 World Events Board",
        "Flyers and notices cover a corkboard: caravans seeking guards, ruins needing surveyors, and a festival of lights soon.",
        char,
        C_INFO,
        "quest_log.png",
        user_id=user_id)
    choices = [
        ("Escort posting (Gold)", "ev.escort"),
        ("Survey ruins (Loot)", "ev.ruins"),
        ("Festival of lights (Rest)", "ev.festival"),
        ("Return to city", "ev.back"),
    ]
    view = ChoiceView(user_id, choices)
    msg = await send_embed(ctx, embed, view=view, extra_file=extra_file)
    set_story_state(user_id, "chapter4_city", char, class_name)
    try:
        inter = await ctx.bot.wait_for(
            "interaction",
            check=lambda i: i.message.id == msg.id and i.user.id == user_id,
            timeout=IDLE_TIMEOUT)
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "ev.escort":
            char, gd, _ = await do_combat(ctx, user_id, char, class_name,
                                          "bandit_highwayman", 1.2)
            add_story_gold(user_id, 18)
            await ctx.send(embed=mk_embed(
                "Contract Paid", "+18 Gold for safe roads.", C_SUCCESS))
            await city_world_events(ctx, user_id, char, class_name)
        elif cid == "ev.ruins":
            key = random.choice(
                ["rune_focus", "rune_power", "rune_grace", "potion_major"])
            detective_inventory_add(user_id, key, 1)
            await ctx.send(embed=mk_embed(
                "Recovered Item",
                f"Found {ITEMS[key]['name']} while surveying.", C_SUCCESS))
            await city_world_events(ctx, user_id, char, class_name)
        elif cid == "ev.festival":
            heal = random.randint(12, 24)
            char.hp = min(char.hp_max, char.hp + heal)
            await ctx.send(embed=mk_embed(
                "Festival Rest",
                f"Lanterns rise, music swells. You recover +{heal} HP.",
                C_INFO))
            await city_world_events(ctx, user_id, char, class_name)
        else:
            await chapter4_city(ctx, user_id, char, class_name)
    except asyncio.TimeoutError:
        await handle_story_timeout(ctx, user_id)


async def city_wardens_outpost(ctx: commands.Context, user_id: int,
                               char: Character, class_name: str):
    embed, extra_file = mk_rich_embed(
        "🛡️ Wardens’ Outpost",
        "Banners hang above polished shields. A captain eyes you appraisingly.",
        char,
        C_INFO,
        "castle_guard.png",
        user_id=user_id)
    choices = [
        ("Volunteer patrol", "wo.patrol"),
        ("Oath and squire", "wo.squire"),
        ("Return to city", "wo.back"),
    ]
    view = ChoiceView(user_id, choices)
    msg = await send_embed(ctx, embed, view=view, extra_file=extra_file)
    set_story_state(user_id, "chapter4_city", char, class_name)
    try:
        inter = await ctx.bot.wait_for(
            "interaction",
            check=lambda i: i.message.id == msg.id and i.user.id == user_id,
            timeout=IDLE_TIMEOUT)
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "wo.patrol":
            # Random encounter during patrol (forest or mountains flavor)
            if random.random() < 0.5:
                char, gd, _ = await do_combat(ctx, user_id, char, class_name,
                                              "bandit_highwayman", 1.25)
            else:
                char, gd, _ = await do_combat(ctx, user_id, char, class_name,
                                              "wolf_pack", 1.25)
            add_story_gold(user_id, 12)
            await ctx.send(embed=mk_embed(
                "Patrol Complete", "You’re paid a modest stipend (+12 Gold).",
                C_SUCCESS))
            await city_wardens_outpost(ctx, user_id, char, class_name)
        elif cid == "wo.squire":
            # If reputation sufficient, recruit squire companion
            rep = char.reputation.get("eldergrove", 0)
            if rep >= 5 and not char.reputation.get("companion_squire"):
                char.reputation["companion_squire"] = 1
                await ctx.send(embed=mk_embed(
                    "Sworn Aid",
                    "A young squire pledges to carry your spare gear.",
                    C_SUCCESS))
            else:
                await ctx.send(embed=mk_embed(
                    "Conditions Not Met",
                    "Aid the villages more before taking a squire.", C_INFO))
            await city_wardens_outpost(ctx, user_id, char, class_name)
        else:
            await chapter4_city(ctx, user_id, char, class_name)
    except asyncio.TimeoutError:
        await handle_story_timeout(ctx, user_id)


# ============================================================================
# 🦇 CHAPTER 5: VAMPIRE COURT
# ============================================================================


async def chapter5_court(ctx: commands.Context, user_id: int, char: Character,
                         class_name: str):
    routes = ("• Audience — court favor\n"
              "• Duel — earn respect\n"
              "• Archives — secret caches\n"
              "• Throne — challenge or fealty\n"
              "• Back — return to city")
    embed, extra_file = mk_rich_embed("🦇 Vampire Court",
                                      "Masks, music, menace.",
                                      char,
                                      C_MYSTIC,
                                      "castle_siege.png",
                                      routes=routes)
    choices = [
        ("Formal audience", "c5c.audience"),
        ("Duel a courtier", "c5c.duel"),
        ("Crypt archives", "c5c.archives"),
        ("Approach the throne", "c5c.throne"),
        ("Return to city", "c5c.back"),
    ]
    view = ChoiceView(user_id, choices)
    msg = await send_embed(ctx,
                           embed,
                           view=view,
                           extra_file=extra_file,
                           image_first=True,
                           image_delay=0.0,
                           embed_delay=2.0)
    set_story_state(user_id, "chapter5_court", char, class_name)
    try:
        inter = await ctx.bot.wait_for(
            "interaction",
            check=lambda i: i.message.id == msg.id and i.user.id == user_id,
            timeout=IDLE_TIMEOUT)
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "c5c.audience":
            # INT check to negotiate a boon
            if random.random() < min(0.85, 0.35 + char.int / 18):
                detective_perk_add(user_id, "lucky_pouch", 1)
                await ctx.send(embed=mk_embed(
                    "Courtly Boon",
                    "You secure a pledge—Fortune smiles upon your purse (Lucky Pouch).",
                    C_SUCCESS))
            else:
                await ctx.send(embed=mk_embed(
                    "Veiled Smiles", "They offer only hollow words.", C_INFO))
            await chapter5_court(ctx, user_id, char, class_name)
        elif cid == "c5c.duel":
            char, gd, vic = await do_combat(ctx, user_id, char, class_name,
                                            "vampire_guard", 1.35)
            if vic:
                detective_inventory_add(user_id, "holy_water", 1)
                await ctx.send(embed=mk_embed(
                    "Duel Won",
                    "A steward presses a crystal vial into your hand: Holy Water.",
                    C_SUCCESS))
            await chapter5_court(ctx, user_id, char, class_name)
        elif cid == "c5c.archives":
            # If holy water in pack, unlock secret
            inv = detective_inventory_get(user_id)
            if inv.get("holy_water", 0) > 0:
                detective_inventory_consume(user_id, "holy_water", 1)
                add_story_gold(user_id, 25)
                await ctx.send(embed=mk_embed(
                    "Sanctified Passage",
                    "Consecrated drops hiss on warded seals—hidden ledgers reveal caches (+25 Gold).",
                    C_SUCCESS))
            else:
                await ctx.send(embed=mk_embed(
                    "Warded Stacks",
                    "You need something hallowed to pass. Holy Water would do.",
                    C_INFO))
            await chapter5_court(ctx, user_id, char, class_name)
        elif cid == "c5c.throne":
            await vampire_throne_room(ctx, user_id, char, class_name)
        else:
            await chapter4_city(ctx, user_id, char, class_name)
    except asyncio.TimeoutError:
        await handle_story_timeout(ctx, user_id)


async def vampire_throne_room(ctx: commands.Context, user_id: int,
                              char: Character, class_name: str):
    embed, extra_file = mk_rich_embed(
        "🩸 Throne of Night",
        "The Vampire Lord reclines upon obsidian steps. Candles gutter as the chamber awaits your move.",
        char, C_SHADOW, "vampire_lord.png")
    choices = [
        ("Challenge the lord", "vt.challenge"),
        ("Offer terms", "vt.parley"),
        ("Swear fealty (alternate ending)", "vt.fealty"),
        ("Withdraw", "vt.back"),
    ]
    view = ChoiceView(user_id, choices)
    msg = await send_embed(ctx,
                           embed,
                           view=view,
                           extra_file=extra_file,
                           image_first=True,
                           image_delay=0.0,
                           embed_delay=2.0)
    set_story_state(user_id, "chapter5_court", char, class_name)
    try:
        inter = await ctx.bot.wait_for(
            "interaction",
            check=lambda i: i.message.id == msg.id and i.user.id == user_id,
            timeout=IDLE_TIMEOUT)
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "vt.challenge":
            # Multi-phase duel: guard → lord
            char, gd, vic = await do_combat(ctx, user_id, char, class_name,
                                            "vampire_guard", 1.35)
            if vic:
                char, gd2, vic2 = await do_combat(ctx, user_id, char,
                                                  class_name, "vampire_lord",
                                                  1.5)
                if vic2:
                    add_story_gold(user_id, 60)
                    detective_perk_add(user_id, "steel_heart", 1)
                    await ctx.send(embed=mk_embed(
                        "Crimson Crown",
                        "You topple the lord. +60 Gold, +15 Max HP (Steel Heart).",
                        C_SUCCESS))
                    await finale_convergence(ctx, user_id)
                    return
            await chapter5_court(ctx, user_id, char, class_name)
        elif cid == "vt.parley":
            # INT check; if success, gain unique companion flag
            if random.random() < min(0.8, 0.35 + char.int / 18):
                char.reputation["companion_spirit_wisp"] = 1
                await ctx.send(embed=mk_embed(
                    "Shadow Pact",
                    "A spirit wisp agrees to follow, drawn to your will.",
                    C_SUCCESS))
                # Political boon: unlock court ending route
                char.reputation["court_favor"] = 1
            else:
                await ctx.send(embed=mk_embed(
                    "Unimpressed", "The lord remains aloof; whispers scatter.",
                    C_INFO))
            await chapter5_court(ctx, user_id, char, class_name)
        elif cid == "vt.fealty":
            if char.reputation.get("court_favor"):
                add_story_gold(user_id, 40)
                await ctx.send(embed=mk_embed(
                    "Crown’s Vassal",
                    "You bend the knee and gain favor and stipend (+40 Gold).",
                    C_SUCCESS))
                await epilogue_and_reset(ctx, user_id, char, class_name,
                                         char.gold)
                return
            else:
                await ctx.send(embed=mk_embed(
                    "Dismissed",
                    "The court sees no reason to accept your oath.", C_INFO))
            await chapter5_court(ctx, user_id, char, class_name)
        else:
            await chapter5_court(ctx, user_id, char, class_name)
    except asyncio.TimeoutError:
        await handle_story_timeout(ctx, user_id)


# cogs/detective.py
# EPIC INTERACTIVE FANTASY RPG STORY
# A comprehensive adventure with deep lore, character development, multiple paths, and rich gameplay

import asyncio
import json
import math
import os
import random
import time
import uuid
import re
from dataclasses import dataclass, field, asdict
from pathlib import Path
from io import BytesIO
import uuid
try:
    from PIL import Image, ImageDraw, ImageFont
    print("✅ Pillow loaded successfully for detective story images")
except ImportError as e:
    print(f"❌ Pillow not installed: {e}")
    print("💡 To fix: Install Pillow with: pip install Pillow")
    Image = None  # Pillow optional; composite layout will be skipped if missing
    ImageDraw = None
    ImageFont = None
except Exception as e:
    print(f"❌ Pillow import failed: {e}")
    Image = None
    ImageDraw = None
    ImageFont = None
from typing import Dict, List, Optional, Tuple, Callable, Any

import discord
from discord.ext import commands

# Import from your project-level database module
from database import (
    detective_init_schema,
    detective_get_session,
    detective_upsert_session,
    detective_delete_session,
    detective_inventory_get,
    detective_inventory_add,
    detective_inventory_consume,
    detective_perk_get_all,
    detective_perk_add,
    detective_achievement_add,
    detective_log_progress,
    detective_spend_gold,
    detective_grant_gold,
    fetch_user,
    GOLD_TO_QC_RATE,
)

ASSET_DIR = Path("emoji_assets")

# ----------------------------------------------------------------------------
# Private story channel helpers
# ----------------------------------------------------------------------------


def _story_channel_name(user_id: int) -> str:
    # Keep deterministic and short for easy matching
    return f"story-{int(user_id)}"


def _story_channel_overwrites(
    guild: discord.Guild, member: discord.Member
) -> Dict[discord.Role
          | discord.Member, discord.PermissionOverwrite]:
    # Deny everyone, allow member and bot
    overwrites: Dict[discord.Role | discord.Member,
                     discord.PermissionOverwrite] = {
                         guild.default_role:
                         discord.PermissionOverwrite(view_channel=False),
                         member:
                         discord.PermissionOverwrite(
                             view_channel=True,
                             send_messages=True,
                             read_message_history=True),
                     }
    me = guild.me
    if me:
        overwrites[me] = discord.PermissionOverwrite(view_channel=True,
                                                     send_messages=True,
                                                     read_message_history=True,
                                                     manage_channels=True,
                                                     manage_messages=True)
    return overwrites


async def _get_or_create_private_story_channel(
        ctx: commands.Context) -> Optional[discord.TextChannel]:
    """Ensure a per-user private text channel exists; return it or None on fallback."""
    guild: Optional[discord.Guild] = ctx.guild
    if guild is None:
        return None

    # Permission check: if bot cannot manage channels, bail
    me = guild.me
    if not me or not guild.me.guild_permissions.manage_channels:
        return None

    # Resolve member
    member = guild.get_member(ctx.author.id)
    if member is None:
        try:
            member = await guild.fetch_member(ctx.author.id)
        except Exception:
            return None

    # Reuse by DB session if possible
    try:
        sess = load_session(ctx.author.id)
    except Exception:
        sess = None
    channel_id = None
    if sess and len(sess) >= 7:
        channel_id = sess[6]

    if channel_id:
        ch = guild.get_channel(int(channel_id))
        if isinstance(ch, discord.TextChannel):
            return ch

    # Try to find by deterministic name if not in DB or missing
    desired_name = _story_channel_name(ctx.author.id)
    for ch in guild.text_channels:
        if ch.name == desired_name:
            return ch

    # Create fresh channel with proper overwrites
    try:
        overwrites = _story_channel_overwrites(guild, member)
        # Place under current category if any
        category = getattr(ctx.channel, "category", None)
        ch = await guild.create_text_channel(
            name=desired_name,
            overwrites=overwrites,
            category=category
            if isinstance(category, discord.CategoryChannel) else None,
            reason="Private story channel")
        try:
            await ch.edit(
                topic=
                f"Private story for {member.display_name} (ID {member.id}). Auto-deletes on end/timeout."
            )
        except Exception:
            pass
        return ch
    except Exception:
        return None


async def _schedule_delete_story_channel(ctx: commands.Context,
                                         user_id: int,
                                         delay_seconds: int = 5) -> None:
    """Delete the user's private story channel after a short delay, if present."""
    guild: Optional[discord.Guild] = ctx.guild
    if guild is None:
        return
    try:
        sess = load_session(user_id)
    except Exception:
        sess = None
    target_channel: Optional[discord.TextChannel] = None
    # Prefer stored channel id if available
    if sess and len(sess) >= 7 and sess[6]:
        ch = guild.get_channel(int(sess[6]))
        if isinstance(ch, discord.TextChannel):
            target_channel = ch
    # Fallback: if invoked within a story-* channel, delete that
    if target_channel is None and isinstance(ctx.channel, discord.TextChannel):
        if ctx.channel.name.startswith("story-"):
            target_channel = ctx.channel
    if target_channel is None:
        return

    async def _do_delete():
        try:
            await asyncio.sleep(max(1, int(delay_seconds)))
            await target_channel.delete(reason="Story end/timeout cleanup")
        except Exception:
            pass

    try:
        asyncio.create_task(_do_delete())
    except Exception:
        pass


# ============================================================================
# 📋 REQUIRED IMAGES LIST FOR emoji_assets/
# ============================================================================
"""
REQUIRED IMAGES - Add these to your emoji_assets folder:

🌟 HERO CLASSES & CHARACTERS:
- warrior_portrait.png (Heroic warrior with sword and shield)
- rogue_portrait.png (Sneaky rogue with daggers)
- mage_portrait.png (Wise mage with staff and robes)
- ranger_portrait.png (Wild ranger with bow)

🌲 ENVIRONMENTS & LOCATIONS:
- village_square.png (Medieval village center)
- forest_path.png (Mystical forest trail)
- deep_forest.png (Dark, mysterious woods)
- mountain_pass.png (Rocky mountain trail)
- fallen_city.png (Ruined cityscape)
- castle_siege.png (Castle under attack)
- dragon_lair.png (Volcanic cave with treasure)
- elder_temple.png (Ancient temple ruins)

⚔️ COMBAT & ENEMIES:
- goblin_scout.png (Sneaky goblin warrior)
- dire_wolf.png (Large ferocious wolf)
- highway_bandit.png (Armored bandit with sword)
- skeleton_warrior.png (Undead soldier)
- bridge_troll.png (Massive green troll)
- dark_wizard.png (Evil mage in black robes)
- forest_dragon.png (Ancient green dragon)
- vampire_lord.png (Elegant vampire noble)

🏪 SHOPS & FACILITIES:
- tavern_interior.png (Cozy tavern with patrons)
- market_stalls.png (Medieval marketplace)
- blacksmith_forge.png (Blacksmith at work)
- mystic_shop.png (Magical shop interior)
- inn_bedroom.png (Cozy inn room)

💰 ITEMS & TREASURES:
- treasure_chest.png (Golden treasure chest)
- ancient_scroll.png (Mysterious glowing scroll)
- magic_crystal.png (Floating magical crystal)
- dragon_scale.png (Large iridescent scale)
- cursed_amulet.png (Glowing amulet with runes)

🔮 MAGIC & EFFECTS:
- arcane_portal.png (Swirling magical portal)
- healing_aura.png (Green healing energy)
- fire_explosion.png (Fiery magical explosion)
- ice_shield.png (Blue protective barrier)
- nature_spirit.png (Floating nature spirit)

📊 UI ELEMENTS:
- status_bars.png (HP/Mana/Stamina bars)
- inventory_grid.png (Item grid layout)
- quest_log.png (Quest parchment)
- character_sheet.png (Character stats page)
- map_compass.png (Compass rose)

🎭 NPCS & CHARACTERS:
- village_elder.png (Wise old man)
- tavern_barkeep.png (Friendly innkeeper)
- merchant_trader.png (Wealthy merchant)
- forest_druid.png (Nature-attuned druid)
- castle_guard.png (Armored castle guard)
- dragon_cultist.png (Robed cult follower)

🎪 EVENTS & ENCOUNTERS:
- bandit_ambush.png (Bandits attacking travelers)
- goblin_arrives.png (Goblin scout appearing)
- wolf_pack.png (Wolves circling prey)
- troll_bridge.png (Troll guarding bridge)
- wizard_casts.png (Mage casting spell)
- dragon_breath.png (Dragon breathing fire)
- vampire_lord.png (Vampire lord portrait)

🏆 ACHIEVEMENTS & REWARDS:
- victory_banner.png (Victory celebration)
- level_up_burst.png (Magical level up effect)
- gold_coins.png (Pile of gold coins)
- experience_orb.png (Floating XP orb)
- legendary_weapon.png (Glowing legendary sword)

🎨 ATMOSPHERIC:
- campfire_glow.png (Warm campfire light)
- moonlight_forest.png (Forest at night)
- storm_clouds.png (Dark storm clouds)
- rainbow_bridge.png (Magical rainbow bridge)
- crystal_cave.png (Glowing crystal cavern)
"""

# Enhanced Colors for Rich UI
C_PRIMARY = 0x9465DC  # Royal Purple
C_DANGER = 0xD9534F  # Crimson Red
C_SUCCESS = 0x5CB85C  # Forest Green
C_INFO = 0x5BC0DE  # Sky Blue
C_GOLD = 0xD4AF37  # Golden Yellow
C_MYSTIC = 0x9B59B6  # Mystic Purple
C_FIRE = 0xE74C3C  # Flame Red
C_ICE = 0x3498DB  # Ice Blue
C_NATURE = 0x27AE60  # Emerald Green
C_SHADOW = 0x34495E  # Dark Slate

# Game Constants
IDLE_TIMEOUT = 20 * 60  # 20 minutes timeout
MAX_SESSION_HOURS = 12  # Extended sessions allowed
GOLD_PER_VICTORY_MIN = 5
GOLD_PER_VICTORY_MAX = 15

# Rendering constants for composite story images
# Scale the text size of the composite image (1.0 = default). Set to 0.5 to make fonts ~2x smaller.
STORY_FONT_SCALE = 4.0

# Enhanced Class System
CLASS_PRESETS = {
    "warrior": {
        "name": "Warrior",
        "desc":
        "A battle-hardened fighter with unmatched strength and resilience",
        "hp": 140,
        "mana": 25,
        "stamina": 100,
        "str": 10,
        "dex": 5,
        "int": 3,
        "special": "berserker_rage",
        "icon": "⚔️"
    },
    "rogue": {
        "name": "Shadow Rogue",
        "desc": "A stealthy operative who strikes from the shadows",
        "hp": 95,
        "mana": 45,
        "stamina": 120,
        "str": 6,
        "dex": 10,
        "int": 5,
        "special": "shadow_step",
        "icon": "🗡️"
    },
    "mage": {
        "name": "Arcane Mage",
        "desc": "A scholar of ancient magic with devastating spell power",
        "hp": 75,
        "mana": 140,
        "stamina": 70,
        "str": 3,
        "dex": 5,
        "int": 12,
        "special": "arcane_burst",
        "icon": "🔮"
    },
    "ranger": {
        "name": "Wild Ranger",
        "desc": "A master of the wilderness with unmatched survival skills",
        "hp": 110,
        "mana": 60,
        "stamina": 90,
        "str": 7,
        "dex": 8,
        "int": 6,
        "special": "wild_call",
        "icon": "🏹"
    }
}

# Enhanced Items System
ITEMS = {
    # Consumables
    "potion_minor": {
        "name": "Health Potion",
        "desc": "Restores 40 HP",
        "type": "consumable",
        "hp": 40,
        "price": 12,
        "rarity": "common"
    },
    "potion_major": {
        "name": "Greater Health Potion",
        "desc": "Restores 90 HP",
        "type": "consumable",
        "hp": 90,
        "price": 25,
        "rarity": "uncommon"
    },
    "ether_minor": {
        "name": "Mana Crystal",
        "desc": "Restores 40 Mana",
        "type": "consumable",
        "mana": 40,
        "price": 15,
        "rarity": "common"
    },
    "ether_major": {
        "name": "Greater Mana Crystal",
        "desc": "Restores 90 Mana",
        "type": "consumable",
        "mana": 90,
        "price": 30,
        "rarity": "uncommon"
    },
    "meat": {
        "name": "Jerky",
        "desc": "Restores 35 Stamina",
        "type": "consumable",
        "stamina": 35,
        "price": 8,
        "rarity": "common"
    },
    "elixir": {
        "name": "Elixir of Vitality",
        "desc": "Restores 60 HP + 30 Mana",
        "type": "consumable",
        "hp": 60,
        "mana": 30,
        "price": 40,
        "rarity": "rare"
    },

    # Combat Items
    "bomb": {
        "name": "Fire Bomb",
        "desc": "Deals 50 fire damage",
        "type": "combat",
        "dmg": 50,
        "price": 28,
        "rarity": "uncommon"
    },
    "poison_dart": {
        "name": "Poison Dart",
        "desc": "Deals 30 damage + poison",
        "type": "combat",
        "dmg": 30,
        "effect": "poison",
        "price": 22,
        "rarity": "uncommon"
    },
    "holy_water": {
        "name": "Holy Water",
        "desc": "Deals 60 damage to undead",
        "type": "combat",
        "dmg": 60,
        "vs": "undead",
        "price": 35,
        "rarity": "rare"
    },

    # Utility Items
    "lockpick": {
        "name": "Master Lockpick",
        "desc": "Opens locked chests and doors",
        "type": "utility",
        "price": 18,
        "rarity": "common"
    },
    "rope": {
        "name": "Climbing Rope",
        "desc": "Essential for climbing and traps",
        "type": "utility",
        "price": 15,
        "rarity": "common"
    },
    "lantern": {
        "name": "Everbright Lantern",
        "desc": "Lights dark areas permanently",
        "type": "utility",
        "price": 50,
        "rarity": "rare"
    },

    # Artifacts and Trinkets
    "rune_power": {
        "name": "Rune of Power",
        "desc": "+3 STR while equipped",
        "type": "trinket",
        "str": 3,
        "price": 80,
        "rarity": "epic"
    },
    "rune_focus": {
        "name": "Rune of Focus",
        "desc": "+3 INT while equipped",
        "type": "trinket",
        "int": 3,
        "price": 80,
        "rarity": "epic"
    },
    "rune_grace": {
        "name": "Rune of Grace",
        "desc": "+3 DEX while equipped",
        "type": "trinket",
        "dex": 3,
        "price": 80,
        "rarity": "epic"
    },
    "rune_vigor": {
        "name": "Rune of Vigor",
        "desc": "+25 Max HP while equipped",
        "type": "trinket",
        "hp_max": 25,
        "price": 120,
        "rarity": "legendary"
    },

    # Quest Items
    "ancient_key": {
        "name": "Ancient Key",
        "desc": "Opens the Chamber of Secrets",
        "type": "quest",
        "price": 0,
        "rarity": "unique"
    },
    "dragon_scale": {
        "name": "Dragon Scale",
        "desc": "Proof of your victory",
        "type": "quest",
        "price": 0,
        "rarity": "unique"
    },
    "cursed_amulet": {
        "name": "Cursed Amulet",
        "desc": "Whispers dark secrets",
        "type": "quest",
        "price": 0,
        "rarity": "unique"
    },
}

# Enhanced Perks System
PERKS = {
    "steel_heart": {
        "name": "Steel Heart",
        "desc": "+15 Max HP per rank",
        "hp_max": 15
    },
    "arcane_well": {
        "name": "Arcane Well",
        "desc": "+15 Max Mana per rank",
        "mana_max": 15
    },
    "endless_stride": {
        "name": "Endless Stride",
        "desc": "+15 Max Stamina per rank",
        "stamina_max": 15
    },
    "veteran": {
        "name": "Battle Veteran",
        "desc": "+2 STR per rank",
        "str": 2
    },
    "shadowdance": {
        "name": "Shadow Dancer",
        "desc": "+2 DEX per rank",
        "dex": 2
    },
    "sage_mind": {
        "name": "Sage Mind",
        "desc": "+2 INT per rank",
        "int": 2
    },
    "lucky_pouch": {
        "name": "Fortune's Favor",
        "desc": "+2-4 bonus Gold after battles",
        "gold_bonus": True
    },
    "regeneration": {
        "name": "Rapid Recovery",
        "desc": "Regenerate 5 HP per minute",
        "hp_regen": 5
    },
    "mana_shield": {
        "name": "Mana Shield",
        "desc": "Use Mana to block damage",
        "mana_shield": True
    },
    "critical_strike": {
        "name": "Critical Strike",
        "desc": "+15% critical hit chance",
        "crit_chance": 15
    },
}

# Enhanced Enemy System
ENEMIES = {
    "goblin_scout": {
        "name": "Goblin Scout",
        "hp": 35,
        "atk": (4, 8),
        "dex": 8,
        "desc": "Sneaky little pest",
        "img": "goblin_scout.png",
        "xp": 10
    },
    "wolf_pack": {
        "name": "Dire Wolf",
        "hp": 60,
        "atk": (8, 15),
        "dex": 10,
        "desc": "Ferocious forest predator",
        "img": "dire_wolf.png",
        "xp": 25
    },
    "bandit_highwayman": {
        "name": "Highway Bandit",
        "hp": 85,
        "atk": (10, 18),
        "dex": 9,
        "desc": "Road robber with a price on his head",
        "img": "highway_bandit.png",
        "xp": 40
    },
    "skeleton_warrior": {
        "name": "Skeleton Warrior",
        "hp": 70,
        "atk": (12, 20),
        "dex": 6,
        "desc": "Undead soldier from ancient times",
        "img": "skeleton_warrior.png",
        "xp": 35,
        "type": "undead"
    },
    "troll_bridge": {
        "name": "Bridge Troll",
        "hp": 150,
        "atk": (15, 25),
        "dex": 4,
        "desc": "Massive, stupid, but incredibly strong",
        "img": "bridge_troll.png",
        "xp": 80
    },
    "dark_wizard": {
        "name": "Dark Wizard",
        "hp": 90,
        "atk": (18, 28),
        "dex": 8,
        "desc": "Master of forbidden magic",
        "img": "dark_wizard.png",
        "xp": 65
    },
    "forest_dragon": {
        "name": "Forest Dragon",
        "hp": 400,
        "atk": (25, 45),
        "dex": 12,
        "desc": "Ancient guardian of the woods",
        "img": "forest_dragon.png",
        "xp": 200
    },
    "vampire_lord": {
        "name": "Vampire Lord",
        "hp": 200,
        "atk": (20, 35),
        "dex": 15,
        "desc": "Immortal noble with hypnotic powers",
        "img": "vampire_lord.png",
        "xp": 150,
        "type": "undead"
    },
    "vampire_guard": {
        "name": "Vampire Duelist",
        "hp": 120,
        "atk": (16, 28),
        "dex": 14,
        "desc": "A swift blade in silks",
        "img": "vampire_lord.png",
        "xp": 90,
        "type": "undead"
    },
}

# Scenes are nodes; each node returns next choices
# To keep this file very large and content-rich, we’ll implement many chapters and branches.
# Each chapter_X_* function will build embeds and register component callbacks.


def detective_init_schema_wrapper():
    """Ensure DB tables exist at cog load time"""
    try:
        detective_init_schema()
    except Exception:
        pass


@dataclass
class Character:
    """Enhanced character system with more stats and progression"""
    hp: int
    hp_max: int
    mana: int
    mana_max: int
    stamina: int
    stamina_max: int
    str: int
    dex: int
    int: int
    xp: int = 0
    level: int = 1
    gold: int = 0
    reputation: Dict[str,
                     int] = field(default_factory=dict)  # faction reputation
    quests_completed: List[str] = field(default_factory=list)
    special_meter: int = 0  # for class special abilities
    special_max: int = 100

    def clamp(self):
        """Ensure stats stay within bounds"""
        self.hp = max(0, min(self.hp, self.hp_max))
        self.mana = max(0, min(self.mana, self.mana_max))
        self.stamina = max(0, min(self.stamina, self.stamina_max))
        self.special_meter = max(0, min(self.special_meter, self.special_max))

    def get_status_bar(self, stat: str, current: int, maximum: int) -> str:
        """Create a visual status bar"""
        percentage = current / maximum if maximum > 0 else 0
        filled = int(10 * percentage)
        bar = "█" * filled + "░" * (10 - filled)
        return f"{stat}: {bar} {current}/{maximum}"

    def get_full_status(self, user_id: int = None) -> str:
        """Get complete character status display"""
        lines = []
        # Use QC-based gold if user_id is provided, otherwise use stored gold
        display_gold = get_story_gold(user_id) if user_id else self.gold
        lines.append(
            f"**Level {self.level}** • **{self.xp} XP** • **{display_gold} Gold**"
        )
        lines.append("")
        lines.append(self.get_status_bar("HP", self.hp, self.hp_max))
        lines.append(self.get_status_bar("Mana", self.mana, self.mana_max))
        lines.append(
            self.get_status_bar("Stamina", self.stamina, self.stamina_max))
        lines.append(
            self.get_status_bar("Special", self.special_meter,
                                self.special_max))
        lines.append("")
        lines.append(
            f"**STR:** {self.str} • **DEX:** {self.dex} • **INT:** {self.int}")
        return "\n".join(lines)

    def get_compact_status(self, user_id: int = None) -> str:
        """Compact status with visual bars for embeds"""
        hp_bar = self.get_status_bar("HP", self.hp, self.hp_max)
        mp_bar = self.get_status_bar("Mana", self.mana, self.mana_max)
        st_bar = self.get_status_bar("Stamina", self.stamina, self.stamina_max)
        # Use QC-based gold if user_id is provided, otherwise use stored gold
        display_gold = get_story_gold(user_id) if user_id else self.gold
        lines = [
            f"Lvl {self.level} • XP {self.xp} • {display_gold}🪙",
            hp_bar,
            mp_bar,
            st_bar,
            f"STR {self.str} | DEX {self.dex} | INT {self.int}",
        ]
        return "\n".join(lines)

    def gain_xp(self, amount: int) -> bool:
        """Gain XP and check for level up. Returns True if leveled up."""
        self.xp += amount
        old_level = self.level
        self.level = max(1, self.xp // 100 + 1)  # Level up every 100 XP

        if self.level > old_level:
            # Level up bonuses
            hp_gain = random.randint(8, 15)
            mana_gain = random.randint(5, 12)
            stamina_gain = random.randint(6, 13)

            self.hp_max += hp_gain
            self.mana_max += mana_gain
            self.stamina_max += stamina_gain
            self.hp += hp_gain  # Heal on level up
            self.mana += mana_gain // 2
            self.stamina += stamina_gain // 2

            # Stat point distribution
            stat_points = 2
            for _ in range(stat_points):
                stat = random.choice(["str", "dex", "int"])
                if stat == "str":
                    self.str += 1
                elif stat == "dex":
                    self.dex += 1
                else:
                    self.int += 1

            return True
        return False


def calc_effective_stats(base: Character, user_id: int) -> Character:
    """Apply all perk and equipment bonuses"""
    perks = detective_perk_get_all(user_id)
    char = Character(**asdict(base))

    # Passive companion bonuses (persisted via char.reputation keys)
    companion_bonuses = {
        "companion_wolf_pup": {
            "dex": 1,
            "hp_max": 10
        },
        "companion_spirit_wisp": {
            "int": 2,
            "mana_max": 20
        },
        "companion_squire": {
            "str": 2,
            "stamina_max": 15
        },
    }

    # Apply perks
    for perk_key, rank in perks.items():
        perk = PERKS.get(perk_key, {})
        if "hp_max" in perk:
            char.hp_max += perk["hp_max"] * rank
        if "mana_max" in perk:
            char.mana_max += perk["mana_max"] * rank
        if "stamina_max" in perk:
            char.stamina_max += perk["stamina_max"] * rank
        if "str" in perk:
            char.str += perk["str"] * rank
        if "dex" in perk:
            char.dex += perk["dex"] * rank
        if "int" in perk:
            char.int += perk["int"] * rank

    # Apply equipment bonuses
    inv = detective_inventory_get(user_id)
    for item_key, count in inv.items():
        if count > 0 and item_key in ITEMS:
            item = ITEMS[item_key]
            if item.get("str"):
                char.str += item["str"]
            if item.get("dex"):
                char.dex += item["dex"]
            if item.get("int"):
                char.int += item["int"]
            if item.get("hp_max"):
                char.hp_max += item["hp_max"]

    # Apply companion bonuses from reputation flags
    for rep_key, value in char.reputation.items():
        if value and rep_key in companion_bonuses:
            bonus = companion_bonuses[rep_key]
            char.hp_max += bonus.get("hp_max", 0)
            char.mana_max += bonus.get("mana_max", 0)
            char.stamina_max += bonus.get("stamina_max", 0)
            char.str += bonus.get("str", 0)
            char.dex += bonus.get("dex", 0)
            char.int += bonus.get("int", 0)

    char.clamp()
    return char


def load_session(
    user_id: int
) -> Optional[Tuple[str, str, Character, str, str, Optional[int],
                    Optional[int]]]:
    """Load session data. Returns (chapter, scene, Character, class_name, session_id, last_msg_id, last_chan_id) or None."""
    sess = detective_get_session(user_id)
    if not sess:
        return None

    char = Character(
        hp=int(sess["hp"]),
        hp_max=int(sess["hp_max"]),
        mana=int(sess["mana"]),
        mana_max=int(sess["mana_max"]),
        stamina=int(sess["stamina"]),
        stamina_max=int(sess["stamina_max"]),
        str=int(sess["str"]),
        dex=int(sess["dex"]),
        int=int(sess["int"]),
        xp=int(sess.get("xp", 0)),
        level=int(sess.get("level", 1)),
        gold=int(sess["gold"]),
        reputation=json.loads(sess.get("flags_json", "{}"))
        if sess.get("flags_json") else {},
        quests_completed=json.loads(sess.get("checkpoints_json", "[]"))
        if sess.get("checkpoints_json") else [],
    )

    return (
        sess["chapter"],
        sess["scene"],
        char,
        sess["class"],
        sess["session_id"],
        sess.get("last_embed_msg_id"),
        sess.get("last_channel_id"),
    )


def save_session(
    user_id: int,
    chapter: str,
    scene: str,
    char: Character,
    class_name: str,
    last_embed_msg_id: Optional[int] = None,
    last_channel_id: Optional[int] = None,
) -> None:
    """Save character and session data"""
    detective_upsert_session(
        user_id=user_id,
        session_id=str(uuid.uuid4()),
        chapter=chapter,
        scene=scene,
        stats={
            "hp": char.hp,
            "hp_max": char.hp_max,
            "mana": char.mana,
            "mana_max": char.mana_max,
            "stamina": char.stamina,
            "stamina_max": char.stamina_max,
            "str": char.str,
            "dex": char.dex,
            "int": char.int,
        },
        class_name=class_name,
        gold=char.gold,
        flags_json=json.dumps(char.reputation),
        checkpoints_json=json.dumps(char.quests_completed),
        last_embed_msg_id=last_embed_msg_id,
        last_channel_id=last_channel_id,
    )


# ==================== STORY GOLD SYSTEM (SEPARATE FROM QC) ====================
# Story gold is now managed through the database system


def get_story_gold(user_id: int) -> int:
    """Get current story gold for user from database."""
    session = detective_get_session(user_id)
    if session:
        return int(session.get("gold", 100))
    return 100  # Default starting gold


def spend_story_gold(user_id: int, gold_amount: int) -> bool:
    """Spend story gold using database."""
    # This already updates the session in the DB and logs QC mirror; do not double‑update here.
    return detective_spend_gold(user_id, gold_amount)


def add_story_gold(user_id: int, gold_amount: int) -> bool:
    """Add story gold using database. Always returns True."""
    detective_grant_gold(user_id, gold_amount)
    return True


def gold_text(g: int) -> str:
    """Format gold display for story (no QC reference)."""
    return f"🪙 {g} Gold"


def _resolve_asset_filename(name: Optional[str]) -> Optional[str]:
    """Return a filename that exists in `emoji_assets/`.

    Accepts either an explicit filename (e.g., "forest_path.png") or a base
    name without caring about the extension. Tries common extensions in order
    of preference and returns the first that exists. When nothing is found,
    returns None.
    """
    if not name:
        return None

    try:
        base = str(name).split("/")[-1]
        # If an exact filename exists, prefer it
        direct_path = ASSET_DIR / base
        if direct_path.exists():
            return base

        # Try by stem with common extensions
        stem = base.rsplit(".", 1)[0]
        for ext in (".png", ".jpg", ".jpeg", ".webp"):
            candidate = f"{stem}{ext}"
            if (ASSET_DIR / candidate).exists():
                return candidate

        # Synonym fallbacks (map stem -> alternative stem)
        synonyms_map = {
            "inn": "inn_bedroom",
            "river_scene": "deep_forest",
            "village_elder": "village_square",
            "shop_stall": "market_stalls",
            "ancient_library": "elder_temple",
            "ruined_tower": "castle_siege",
            "wizard_portal": "mystic_shop",
            "bandit_ambush": "highway_bandit",
            "goblin_arrives": "goblin_scout",
            "goblin_threatens": "goblin_scout",
            "dragon_perched": "dragon_lair",
            "wizard_casts": "dark_wizard",
            "catacomb_gate": "elder_temple",
            "campfire_glow": "forest_path",
            "treasure_found": "village_square",
            "large_boom": "forest_dragon",
            "shrine_blessing": "mystic_shop",
            "cursed_relic": "mystic_shop",
            "castle_guard": "castle_siege",
        }
        alt = synonyms_map.get(stem)
        if alt:
            for ext in (".png", ".jpg", ".jpeg", ".webp"):
                candidate = f"{alt}{ext}"
                if (ASSET_DIR / candidate).exists():
                    return candidate
        return None
    except Exception:
        return None


def asset(path: str) -> Optional[discord.File]:
    """Load asset file from emoji_assets directory with extension fallback."""
    fname = _resolve_asset_filename(path)
    if not fname:
        return None
    p = ASSET_DIR / fname
    try:
        return discord.File(p, filename=fname)
    except Exception:
        return None


def mk_embed(title: str,
             desc: str,
             color: int = C_PRIMARY,
             thumbnail: str = None) -> discord.Embed:
    """Create rich embed with enhanced styling.

    If a `thumbnail` is provided, the function will resolve it against the
    `emoji_assets/` directory and set the attachment URL accordingly so callers
    can send the embed with the resolved file.
    """
    e = discord.Embed(title=title, description=desc, color=color)
    e.set_footer(text="🌟 Eldercrest Chronicles • Interactive Fantasy RPG",
                 icon_url=None)
    if thumbnail:
        resolved = _resolve_asset_filename(thumbnail)
        if resolved:
            e.set_thumbnail(url=f"attachment://{resolved}")
    return e


def _wrap_text(draw: "ImageDraw.ImageDraw", text: str,
               font: "ImageFont.ImageFont", max_width: int) -> str:
    if not text:
        return ""
    words = text.split()
    lines = []
    cur = []
    for w in words:
        test = (" ".join(cur + [w])).strip()
        # Use modern Pillow API - textbbox instead of deprecated textsize
        try:
            # For newer Pillow versions (>= 8.0.0)
            bbox = draw.textbbox((0, 0), test, font=font)
            w_px = bbox[2] - bbox[0]  # width = right - left
        except AttributeError:
            # Fallback for older Pillow versions
            w_px, _ = draw.textsize(test, font=font)

        if w_px <= max_width or not cur:
            cur.append(w)
        else:
            lines.append(" ".join(cur))
            cur = [w]
    if cur:
        lines.append(" ".join(cur))
    return "\n".join(lines)


def _compose_story_card(title: str, desc: str, char: "Character",
                        routes: Optional[str],
                        asset_name: Optional[str]) -> Optional[discord.File]:
    if Image is None:
        return None
    try:
        W, H = 980, 1000  # MASSIVE height for HUGE fonts
        left_w = int(W * 0.56)
        right_w = W - left_w
        pad = 18
        img = Image.new("RGB", (W, H), (18, 20, 25))
        draw = ImageDraw.Draw(img)

        # Fonts - MASSIVE sizes for maximum readability
        try:
            font_title = ImageFont.truetype("arial.ttf", 72)  # HUGE title
            font_text = ImageFont.truetype("arial.ttf", 56)  # HUGE body text
            font_small = ImageFont.truetype("arial.ttf", 48)  # HUGE small text
        except Exception:
            # Fallback to default fonts if arial.ttf not available
            try:
                font_title = ImageFont.truetype("DejaVuSans-Bold.ttf", 72)
                font_text = ImageFont.truetype("DejaVuSans.ttf", 56)
                font_small = ImageFont.truetype("DejaVuSans.ttf", 48)
            except Exception:
                font_title = ImageFont.load_default()
                font_text = ImageFont.load_default()
                font_small = ImageFont.load_default()

        # Title
        draw.text((pad, pad), title, fill=(255, 239, 140), font=font_title)

        # Description block
        title_h = 100  # HUGE height for massive title
        desc_top = pad + title_h
        desc_height = 500  # HUGE height for massive description
        desc_box = (pad, desc_top, left_w - pad, desc_top + desc_height)
        draw.rectangle(desc_box, outline=(70, 70, 80), width=2)
        wrapped = _wrap_text(draw, desc, font_text, (left_w - 2 * pad) - 10)
        draw.multiline_text((pad + 8, desc_top + 8),
                            wrapped,
                            fill=(230, 230, 235),
                            font=font_text,
                            spacing=16)

        # Stats block
        stats_top = desc_top + desc_height + 10
        stats_h = 250  # HUGE height for massive stats
        stats_box = (pad, stats_top, left_w - pad, stats_top + stats_h)
        draw.rectangle(stats_box, outline=(70, 70, 80), width=2)

        def bar(y_off: int, label: str, cur: int, mx: int, color: tuple):
            x0, y0 = pad + 12, stats_top + y_off

            # Enhanced label with percentage
            percentage = int((cur / mx * 100)) if mx > 0 else 0
            draw.text((x0, y0),
                      f"{label} {cur}/{mx} ({percentage}%)",
                      fill=(240, 240, 240),
                      font=font_small)
            y0 += 50  # HUGE spacing after text

            # Enhanced progress bar dimensions
            bw, bh = (left_w - pad * 2 - 24), 40  # HUGE progress bar height

            # Draw background with subtle border and rounded appearance
            bg_color = (25, 30, 35)
            border_color = (60, 65, 70)

            # Main background
            draw.rectangle((x0, y0, x0 + bw, y0 + bh),
                           fill=bg_color,
                           outline=border_color,
                           width=1)

            # Inner shadow effect (top)
            draw.rectangle((x0 + 1, y0 + 1, x0 + bw - 1, y0 + 2),
                           fill=(15, 20, 25))

            # Progress fill with gradient effect
            if mx > 0:
                ratio = max(0.0, min(1.0, cur / mx))
                fill_width = int(bw * ratio)

                if fill_width > 2:
                    # Main fill color
                    draw.rectangle(
                        (x0 + 1, y0 + 1, x0 + fill_width - 1, y0 + bh - 1),
                        fill=color)

                    # Highlight gradient on top edge
                    highlight_color = (min(255, color[0] + 40),
                                       min(255, color[1] + 40),
                                       min(255, color[2] + 40))
                    draw.rectangle(
                        (x0 + 1, y0 + 1, x0 + fill_width - 1, y0 + 4),
                        fill=highlight_color)

                    # Subtle inner glow
                    if fill_width > 6:
                        glow_color = (min(255, color[0] + 20),
                                      min(255, color[1] + 20),
                                      min(255, color[2] + 20))
                        draw.rectangle(
                            (x0 + 2, y0 + 2, x0 + fill_width - 2, y0 + bh - 2),
                            fill=glow_color)

                    # Core bright fill
                    if fill_width > 4:
                        draw.rectangle(
                            (x0 + 2, y0 + 3, x0 + fill_width - 2, y0 + bh - 3),
                            fill=color)

        spacing = 80  # HUGE spacing between progress bars
        bar(6, "HP", char.hp, char.hp_max, (200, 70, 70))
        bar(6 + spacing, "Mana", char.mana, char.mana_max, (70, 140, 220))
        bar(6 + spacing * 2, "Stamina", char.stamina, char.stamina_max,
            (80, 180, 110))

        # Activities block removed - buttons are self-explanatory

        # Right scenic image
        resolved = _resolve_asset_filename(asset_name)
        if resolved and (ASSET_DIR / resolved).exists():
            try:
                src = Image.open(ASSET_DIR / resolved).convert("RGB")
                # Fit and crop to right column
                target = (right_w - pad * 2, H - pad * 2)
                src_ratio = src.width / src.height
                tgt_ratio = target[0] / target[1]
                if src_ratio > tgt_ratio:
                    # wider than target; fit height, crop width
                    new_h = target[1]
                    new_w = int(new_h * src_ratio)
                else:
                    new_w = target[0]
                    new_h = int(new_w / src_ratio)
                src = src.resize((new_w, new_h), Image.LANCZOS)
                # center crop
                left = (new_w - target[0]) // 2
                top = (new_h - target[1]) // 2
                src = src.crop((left, top, left + target[0], top + target[1]))
                img.paste(src, (left_w + pad, pad))
                draw.rectangle((left_w, 0, W - 1, H - 1),
                               outline=(70, 70, 80),
                               width=3)
            except Exception:
                pass

        # Export to buffer
        buf = BytesIO()
        fname = f"story_card_{uuid.uuid4().hex[:8]}.png"
        img.save(buf, format="PNG")
        buf.seek(0)
        return discord.File(buf, filename=fname)
    except Exception as e:
        print(f"❌ Image composition failed: {e}")
        import traceback
        traceback.print_exc()
        return None


def mk_rich_embed(
        title: str,
        desc: str,
        char: Character,
        color: int = C_PRIMARY,
        thumbnail: str = None,
        routes: str | None = None,
        user_id: int = None) -> tuple[discord.Embed, Optional[discord.File]]:
    """Create a compact composite-image embed that fits like the provided mock.

    Implementation notes:
    - If Pillow is available, we render one image containing description, stats
      (bars), and activities on the left, plus the scenic image on the right.
      The embed then only contains a title and that single image, keeping the
      overall height compact.
    - If Pillow isn't available, we fall back to a normal embed with two inline
      fields and a thumbnail.
    """
    # Force use of Discord's native embed system with large text formatting
    print(f"🎨 Creating large text embed for: {title}")
    e = discord.Embed(title=f"# {title}", color=color, description="")

    # Add large, formatted description
    e.add_field(name="📖 **Story**", value=f"**{desc}**", inline=False)

    # Add large, formatted character stats
    stats_text = f"""
**❤️ HP:** `{char.hp}/{char.hp_max}` ({int(char.hp/char.hp_max*100)}%)
**🔮 Mana:** `{char.mana}/{char.mana_max}` ({int(char.mana/char.mana_max*100)}%)
**⚡ Stamina:** `{char.stamina}/{char.stamina_max}` ({int(char.stamina/char.stamina_max*100)}%)
**💪 STR:** `{char.str}` • **🏃 DEX:** `{char.dex}` • **🧠 INT:** `{char.int}`
**⭐ Level:** `{char.level}` • **💰 Gold:** `{get_story_gold(user_id) if user_id else char.gold}`
"""

    e.add_field(name="📊 **Character Stats**", value=stats_text, inline=False)

    # Add thumbnail if provided
    if thumbnail:
        resolved = _resolve_asset_filename(thumbnail)
        if resolved:
            e.set_thumbnail(url=f"attachment://{resolved}")
            # Return the thumbnail file
            thumb_file = asset(resolved)
            return e, thumb_file

    return e, None


async def send_embed(ctx: commands.Context,
                     embed: discord.Embed,
                     *,
                     view: Optional[discord.ui.View] = None,
                     extra_file: Optional[discord.File] = None,
                     image_first: bool = True,
                     image_delay: float = 0.0,
                     embed_delay: float = 2.0):
    """Send story content with better UX: image first, then embed after a pause.

    - If any image file is available (thumbnail or extra_file), send the image
      first (optionally with a tiny delay), then wait `embed_delay` seconds and
      send the interactive embed with buttons. This prevents the embed UI from
      overshadowing the visual.
    - Returns the embed message (the one with the buttons if provided).
    """
    # Resolve thumbnail asset (if any)
    thumb_file: Optional[discord.File] = None
    try:
        thumb_url = getattr(getattr(embed, "thumbnail", None), "url", None)
        if isinstance(thumb_url,
                      str) and thumb_url.startswith("attachment://"):
            fname = thumb_url.split("attachment://", 1)[1]
            thumb_file = asset(fname)
    except Exception:
        thumb_file = None

    # Collect files (de-duplicate by filename)
    image_files: list[discord.File] = []
    if extra_file is not None:
        image_files.append(extra_file)
    if thumb_file is not None:
        image_files.append(thumb_file)

    # De-duplicate by filename to avoid double image sends
    try:
        seen = set()
        deduped = []
        for f in image_files:
            name = getattr(f, "filename", None) or ""
            if name in seen:
                continue
            seen.add(name)
            deduped.append(f)
        image_files = deduped
    except Exception:
        pass

    embed_msg: Optional[discord.Message] = None

    if image_first and image_files:
        # Send images first (no embed), then embed after a pause
        try:
            if image_delay > 0:
                await asyncio.sleep(image_delay)
            await ctx.send(files=image_files)
        except Exception:
            # Fallback: ignore image-first if permission fails
            pass
        # Pause before sending the interactive embed
        try:
            if embed_delay > 0:
                await asyncio.sleep(embed_delay)
        except Exception:
            pass
        try:
            embed_msg = await ctx.send(embed=embed, view=view)
        except Exception:
            embed_msg = await ctx.send(embed=embed)
        return embed_msg

    # Default: single send (embed + any files)
    try:
        if image_files:
            return await ctx.send(embed=embed, view=view, files=image_files)
        return await ctx.send(embed=embed, view=view)
    except Exception:
        return await ctx.send(embed=embed)


class ChoiceButton(discord.ui.Button):
    """Enhanced button with better styling"""

    def __init__(self,
                 label: str,
                 custom_id: str,
                 style: discord.ButtonStyle = discord.ButtonStyle.primary,
                 emoji: str = None):
        super().__init__(label=label,
                         custom_id=custom_id,
                         style=style,
                         emoji=emoji)


class PaginationView(discord.ui.View):
    """View for paginated content"""

    def __init__(self, timeout: Optional[float] = IDLE_TIMEOUT):
        super().__init__(timeout=timeout)


class ChoiceView(discord.ui.View):
    """Enhanced choice view with better interaction handling"""

    def __init__(self,
                 user_id: int,
                 choices: List[Tuple[str, str]],
                 timeout: Optional[float] = IDLE_TIMEOUT):
        super().__init__(timeout=timeout)
        self.user_id = user_id
        self.choices = choices

        for text, cid in choices:
            # Add emojis to make buttons more visually appealing
            emoji_map = {
                "attack": "⚔️",
                "defend": "🛡️",
                "explore": "🗺️",
                "talk": "💬",
                "shop": "🏪",
                "rest": "🛏️",
                "inventory": "🎒",
                "quest": "📜"
            }

            emoji = None
            for key, em in emoji_map.items():
                if key in text.lower():
                    emoji = em
                    break

            self.add_item(ChoiceButton(text, cid, emoji=emoji))

    async def interaction_check(self,
                                interaction: discord.Interaction) -> bool:
        return interaction.user and interaction.user.id == self.user_id


# ============================================================================
# 📖 WORKING STORY SYSTEM (NO RECURSIVE LOOPS)
# ============================================================================

# Story state management to prevent recursive loops
STORY_STATES = {
    "main_menu": "Main Menu",
    "character_creation": "Creating Character",
    "chapter1_intro": "Chapter 1: The Awakening",
    "chapter1_town": "Chapter 1: Town Exploration",
    "chapter2_forest": "Chapter 2: Dark Forest",
    "chapter3_mountains": "Chapter 3: Mountain Pass",
    "chapter3_catacombs": "Chapter 3: Catacombs",
    "chapter4_city": "Chapter 4: Fallen City",
    "chapter5_court": "Chapter 5: Vampire Court",
    "combat": "In Combat",
    "shopping": "Shopping",
    "resting": "Resting"
}


def get_story_state(user_id: int) -> str:
    """Get current story state for a user"""
    sess = detective_get_session(user_id)
    if not sess:
        return "main_menu"
    return sess.get("chapter", "main_menu")


def set_story_state(user_id: int, state: str, char: Character,
                    class_name: str):
    """Update user's story state"""
    # Preserve last message/channel ids so cleanup logic can still find the channel
    sess = detective_get_session(user_id)
    last_msg_id = sess.get("last_embed_msg_id") if sess else None
    last_chan_id = sess.get("last_channel_id") if sess else None
    save_session(user_id,
                 state,
                 state,
                 char,
                 class_name,
                 last_embed_msg_id=last_msg_id,
                 last_channel_id=last_chan_id)


async def handle_story_timeout(ctx: commands.Context, user_id: int):
    """Handle story session timeout"""
    await ctx.send(embed=mk_embed(
        "⏰ Session Timed Out",
        "Your adventure has been saved. Use `!story` to continue where you left off!",
        C_INFO))
    # Attempt to cleanup private channel shortly after timeout
    try:
        await _schedule_delete_story_channel(ctx, user_id, delay_seconds=10)
    except Exception:
        pass


async def route_to_chapter(ctx: commands.Context, user_id: int, chapter: str,
                           char: Character, class_name: str):
    """Route to the appropriate chapter function - NO RECURSIVE LOOPS"""
    if chapter == "chapter1_intro":
        await chapter1_intro(ctx, user_id, char, class_name)
    elif chapter == "chapter1_town":
        await chapter1_town(ctx, user_id, char, class_name)
    elif chapter == "chapter2_forest":
        await chapter2_forest(ctx, user_id, char, class_name)
    elif chapter == "chapter3_mountains":
        await chapter3_mountains(ctx, user_id, char, class_name)
    elif chapter == "chapter3_catacombs":
        await chapter3_catacombs(ctx, user_id, char, class_name)
    elif chapter == "chapter4_city":
        await chapter4_city(ctx, user_id, char, class_name)
    elif chapter == "chapter5_court":
        await chapter5_court(ctx, user_id, char, class_name)
    else:
        await chapter1_town(ctx, user_id, char, class_name)  # Safe fallback


# ---------------- Story Entry Command ----------------
@commands.command(name="story")
async def story(ctx: commands.Context,
                action: str | None = None,
                class_name: str | None = None):
    """
    🌟 Start your epic fantasy adventure!

    Usage:
      !story                 → start/resume adventure
      !story start <class>   → start as warrior/rogue/mage/ranger
      !story end             → save and end current session
      !story help            → show story help

    Classes:
      • warrior ⚔️  - Battle-hardened fighter
      • rogue   🗡️  - Stealthy operative
      • mage    🔮  - Arcane spellcaster
      • ranger  🏹  - Wilderness master
    """
    uid = ctx.author.id

    # Ensure or create private channel if possible
    target_channel = await _get_or_create_private_story_channel(ctx)
    if target_channel and ctx.channel.id != target_channel.id:
        try:
            await ctx.reply(embed=mk_embed(
                "📥 Moving to Private Channel",
                f"Let's continue in {target_channel.mention} for a distraction-free adventure.",
                C_INFO))
        except Exception:
            pass
        try:
            # Redirect context: send a starter note in the private channel
            await target_channel.send(embed=mk_embed(
                "🌟 Eldercrest Chronicles",
                "Your private adventure channel is ready. Type `!story` here to begin or resume!",
                C_INFO))
        except Exception:
            pass
        # Store last_channel_id for resume
        try:
            sess = load_session(uid)
            if sess:
                chapter, scene, char, cls_name, session_id, last_msg_id, _ = sess
                save_session(uid,
                             chapter,
                             scene,
                             char,
                             cls_name,
                             last_embed_msg_id=last_msg_id,
                             last_channel_id=target_channel.id)
        except Exception:
            pass
        # If invoked elsewhere, just return; user will use !story in private channel
        if ctx.channel.id != target_channel.id and not (
                action and action.lower() in ("end", "help")):
            return

    # Handle different actions
    # '!story save' replaces old 'end' behavior: save and close channel
    if action and action.lower() == "save":
        sess = load_session(uid)
        if sess:
            chapter, scene, char, class_name, _, _, _ = sess
            set_story_state(uid, "main_menu", char, class_name)
            await ctx.send(embed=mk_embed(
                "💾 Session Saved",
                "Your adventure has been saved! Use `!story` to continue your epic tale. this channel will be deleted in few seconds, do !story again to form this channel again to continue with story.",
                C_SUCCESS))
            # Schedule channel deletion if in a private story channel
            await _schedule_delete_story_channel(ctx, uid, delay_seconds=5)
        else:
            await ctx.send(embed=mk_embed(
                "❌ No Session", "You don't have an active session.", C_DANGER))
        return

    # '!story end' now performs a true reset: deletes session, inventory, perks
    if action and action.lower() == "end":
        try:
            detective_delete_session(uid)
        except Exception:
            pass
        await ctx.send(embed=mk_embed(
            "🏁 Journey Concluded",
            "Your tale is ended and the ledger wiped clean. Should you wish to walk the road anew, invoke `!story` and begin afresh.",
            C_INFO))
        try:
            await _schedule_delete_story_channel(ctx, uid, delay_seconds=5)
        except Exception:
            pass
        return

    if action and action.lower() == "help":
        help_embed = mk_embed(
            "🌟 Eldercrest Chronicles - Help", "**Commands:**\n"
            "• `!story` - Start/resume your adventure\n"
            "• `!story start <class>` - Start new game\n"
            "• `!story end` - Save and exit\n"
            "• `!storyinv` - View inventory\n"
            "• `!storyprofile` - Character stats\n"
            "\n"
            "**How to Play:**\n"
            "• Make choices by clicking buttons\n"
            "• Manage HP, Mana, and Stamina\n"
            "• Gain XP and level up\n"
            "• Complete quests and side missions\n"
            "• Battle enemies and explore dungeons", C_INFO)
        await ctx.send(embed=help_embed)
        return

    # Check existing session
    sess = load_session(uid)
    if sess:
        chapter, scene, char, class_name, _, _, _ = sess
        await ctx.send(embed=mk_embed(
            "📖 Resuming Adventure",
            f"Continuing from **{STORY_STATES.get(chapter, chapter)}**...",
            C_INFO))
        await route_to_chapter(ctx, uid, chapter, char, class_name)
        return

    # New game - prompt confirmation of currency rate before character creation
    confirm_view = ChoiceView(uid, [("Aye, proceed", "confirm.yes"),
                                    ("Nay, not now", "confirm.no")])
    rate_text = f"By decree of the Guild Treasurer: 1 Gold = {GOLD_TO_QC_RATE} QC.\n\n" \
                "Your spoils shall be tallied thus, and the coffers of the Realm balanced accordingly.\n" \
                "Do you accept these terms and set your boots upon the road?"
    confirm_embed = mk_embed("📜 A Traveler’s Accord", rate_text, C_GOLD)
    msg = await send_embed(ctx, confirm_embed, view=confirm_view)
    try:
        inter = await ctx.bot.wait_for(
            "interaction",
            check=lambda i: getattr(i, "message", None) and getattr(
                i.message, "id", None) == msg.id and i.user and i.user.id ==
            uid,
            timeout=IDLE_TIMEOUT,
        )
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "confirm.no":
            await msg.edit(view=None)
            await ctx.send(embed=mk_embed(
                "🚪 Another Day",
                "Very well. Return when the stars are favorable and your purse is ready.",
                C_INFO))
            return
    except asyncio.TimeoutError:
        await msg.edit(view=None)
        await handle_story_timeout(ctx, uid)
        return

    # New game - character creation
    valid_classes = list(CLASS_PRESETS.keys())
    if action and action.lower(
    ) == "start" and class_name and class_name.lower() in valid_classes:
        chosen = class_name.lower()
    else:
        # Class selection menu
        choices = []
        for class_key, class_data in CLASS_PRESETS.items():
            choices.append((f"{class_data['icon']} {class_data['name']}",
                            f"class.{class_key}"))

        view = ChoiceView(uid, choices)
        embed = mk_embed(
            "🌟 Choose Your Hero",
            "Select your class to begin your epic adventure!\n\n"
            "• ⚔️ **Warrior** - Master of combat, unmatched strength\n"
            "• 🗡️ **Rogue** - Stealthy operative, strikes from shadows\n"
            "• 🔮 **Mage** - Scholar of magic, devastating spells\n"
            "• 🏹 **Ranger** - Wilderness expert, survival master", C_MYSTIC)
        embed.set_footer(
            text="Take your time - your choice shapes your destiny!")

        msg = await send_embed(ctx, embed, view=view)
        try:
            inter = await ctx.bot.wait_for(
                "interaction",
                check=lambda i: getattr(i, "message", None) and getattr(
                    i.message, "id", None) == msg.id and i.user and i.user.id
                == uid,
                timeout=IDLE_TIMEOUT,
            )
            cid = inter.data.get("custom_id", "")
            chosen = cid.split(".", 1)[1] if cid.startswith("class.") else None
            await inter.response.defer()
        except asyncio.TimeoutError:
            await msg.edit(view=None)
            await handle_story_timeout(ctx, uid)
            return

        if not chosen or chosen not in valid_classes:
            await ctx.send(embed=mk_embed(
                "❌ Invalid Choice", "Please select a valid class.", C_DANGER))
            return

    # Create new character
    await create_new_character(ctx, uid, chosen)


async def create_new_character(ctx: commands.Context, uid: int,
                               class_name: str):
    """Create and initialize a new character"""
    class_data = CLASS_PRESETS[class_name]
    char = Character(
        hp=class_data["hp"],
        hp_max=class_data["hp"],
        mana=class_data["mana"],
        mana_max=class_data["mana"],
        stamina=class_data["stamina"],
        stamina_max=class_data["stamina"],
        str=class_data["str"],
        dex=class_data["dex"],
        int=class_data["int"],
        xp=0,
        level=1,
        gold=50,  # Starting gold
        special_max=100)

    # Starting items based on class
    starting_items = {
        "warrior": ["potion_minor", "potion_minor"],
        "rogue": ["lockpick", "poison_dart"],
        "mage": ["ether_minor", "ether_minor"],
        "ranger": ["rope", "meat"]
    }

    for item in starting_items.get(class_name, []):
        detective_inventory_add(uid, item, 1)

    # Save initial session
    set_story_state(uid, "chapter1_intro", char, class_name)

    # Start the adventure
    await chapter1_intro(ctx, uid, char, class_name)


# ============================================================================
# 📖 CHAPTER 1: THE AWAKENING
# ============================================================================


async def chapter1_intro(ctx: commands.Context, user_id: int, char: Character,
                         class_name: str):
    """Opening chapter - The hero awakens in a mysterious place"""
    class_data = CLASS_PRESETS[class_name]

    # Rich opening narrative
    embed, extra_file = mk_rich_embed(
        "🌟 Chapter 1: The Awakening", f"**{char.hp}**\n\n"
        f"You awaken in a misty grove, the scent of pine and earth filling your nostrils. "
        f"Sunlight filters through ancient trees, casting dappled shadows on the forest floor.\n\n"
        f"**{class_data['icon']} {class_data['name']}**\n"
        f"*{class_data['desc']}*\n\n"
        f"You have no memory of how you arrived here, but you sense that destiny has brought you to this place for a reason. "
        f"The air hums with ancient magic, and you feel a strange energy coursing through your veins.\n\n"
        f"**Before you lies a narrow path leading deeper into the forest. What do you do?**",
        char, C_MYSTIC, "forest_path.png")

    embed.add_field(
        name="🎯 Your Journey Begins",
        value=
        "• Explore the mysterious forest\n• Discover your purpose\n• Master your abilities\n• Uncover the ancient secrets",
        inline=False)

    choices = [("Enter the forest", "explore.forest"),
               ("Search the grove", "explore.grove"),
               ("Check your equipment", "inventory.check"),
               ("Rest and recover", "rest.grove")]

    view = ChoiceView(user_id, choices)
    msg = await send_embed(ctx,
                           embed,
                           view=view,
                           extra_file=extra_file,
                           image_first=True,
                           image_delay=0.0,
                           embed_delay=2.0)
    set_story_state(user_id, "chapter1_intro", char, class_name)

    try:
        inter = await ctx.bot.wait_for(
            "interaction",
            check=lambda i: getattr(i, "message", None) and getattr(
                i.message, "id", None) == msg.id and i.user and i.user.id ==
            user_id,
            timeout=IDLE_TIMEOUT,
        )
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()

        if cid == "explore.forest":
            await chapter1_town(ctx, user_id, char, class_name)  # Go to town
        elif cid == "explore.grove":
            await explore_grove_scene(ctx, user_id, char, class_name)
        elif cid == "inventory.check":
            await check_inventory_scene(ctx, user_id, char, class_name)
        elif cid == "rest.grove":
            await rest_grove_scene(ctx, user_id, char, class_name)

    except asyncio.TimeoutError:
        await handle_story_timeout(ctx, user_id)


# ============================================================================
# 🏘️ CHAPTER 1: TOWN EXPLORATION
# ============================================================================


async def chapter1_town(ctx: commands.Context, user_id: int, char: Character,
                        class_name: str):
    """Town exploration hub with multiple activities"""
    routes_text = ("• **Tavern** - Gather rumors and information\n"
                   "• **Market** - Buy supplies and equipment\n"
                   "• **Forest Path** - Continue your journey\n"
                   "• **Town Hall** - Speak with village elders\n"
                   "• **Thief in the crowd** - (chance event)")
    embed, extra_file = mk_rich_embed(
        "🏘️ Eldergrove Village",
        "You arrive at the outskirts of Eldergrove, a quaint village nestled in the forest. "
        "The villagers go about their daily routines, but you sense an undercurrent of unease. "
        "Strange rumors speak of disappearances and shadowy figures in the night.\n\n"
        "**What would you like to do in the village?**",
        char,
        C_INFO,
        "village_square.png",
        routes=routes_text)

    choices = [("Visit the Tavern", "visit.tavern"),
               ("Browse the Market", "visit.market"),
               ("Explore Forest", "explore.forest"),
               ("Town Hall", "visit.hall"), ("Rest at Inn", "rest.inn")]

    view = ChoiceView(user_id, choices)
    msg = await send_embed(ctx,
                           embed,
                           view=view,
                           extra_file=extra_file,
                           image_first=True,
                           image_delay=0.0,
                           embed_delay=2.0)
    set_story_state(user_id, "chapter1_town", char, class_name)

    try:
        inter = await ctx.bot.wait_for(
            "interaction",
            check=lambda i: i.message.id == msg.id and i.user.id == user_id,
            timeout=IDLE_TIMEOUT,
        )
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()

        if cid == "visit.tavern":
            await tavern_scene(ctx, user_id, char, class_name)
        elif cid == "visit.market":
            await market_scene(ctx, user_id, char, class_name)
        elif cid == "explore.forest":
            await chapter2_forest(ctx, user_id, char, class_name)
        elif cid == "visit.hall":
            await town_hall_scene(ctx, user_id, char, class_name)
        elif cid == "rest.inn":
            await inn_rest_scene(ctx, user_id, char, class_name)

    except asyncio.TimeoutError:
        await handle_story_timeout(ctx, user_id)


# ----------------------------------------------------------------------------
# Scenes accessible from Chapter 1
# ----------------------------------------------------------------------------


async def explore_grove_scene(ctx: commands.Context, user_id: int,
                              char: Character, class_name: str):
    embed, extra_file = mk_rich_embed(
        "🌿 Mysterious Grove",
        "You comb through mossy stones and twisted roots. A faint glimmer catches your eye...",
        char, C_NATURE, "forest_path.png")
    choices = [("Search thoroughly", "grove.search"),
               ("Return to village", "grove.back")]
    view = ChoiceView(user_id, choices)
    msg = await send_embed(ctx, embed, view=view, extra_file=extra_file)
    set_story_state(user_id, "chapter1_intro", char, class_name)

    try:
        inter = await ctx.bot.wait_for(
            "interaction",
            check=lambda i: i.message.id == msg.id and i.user.id == user_id,
            timeout=IDLE_TIMEOUT,
        )
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "grove.search":
            # Random reward
            roll = random.random()
            if roll < 0.6:
                add_story_gold(user_id, 8)
                await ctx.send(embed=mk_embed(
                    "Hidden Pouch", "You find 8 Gold tucked under a root.",
                    C_SUCCESS))
            else:
                key = random.choice(["potion_minor", "meat", "ether_minor"])
                detective_inventory_add(user_id, key, 1)
                await ctx.send(embed=mk_embed(
                    "Small Cache", f"You found a {ITEMS[key]['name']}!",
                    C_SUCCESS))
            await chapter1_town(ctx, user_id, char, class_name)
        else:
            await chapter1_town(ctx, user_id, char, class_name)
    except asyncio.TimeoutError:
        await handle_story_timeout(ctx, user_id)


async def rest_grove_scene(ctx: commands.Context, user_id: int,
                           char: Character, class_name: str):
    heal_hp = min(12, char.hp_max - char.hp)
    heal_mana = min(8, char.mana_max - char.mana)
    heal_sta = min(12, char.stamina_max - char.stamina)
    char.hp += max(0, heal_hp)
    char.mana += max(0, heal_mana)
    char.stamina += max(0, heal_sta)
    embed, extra_file = mk_rich_embed(
        "🔥 Campfire Rest",
        f"You rest beside a gentle fire. Recovered +{heal_hp} HP, +{heal_mana} Mana, +{heal_sta} Stamina.",
        char, C_INFO, "campfire_glow.png")
    await ctx.send(embed=embed)
    await chapter1_town(ctx, user_id, char, class_name)


async def check_inventory_scene(ctx: commands.Context, user_id: int,
                                char: Character, class_name: str):
    inv = detective_inventory_get(user_id)
    if not inv:
        await ctx.send(
            embed=mk_embed("Inventory", "Your pack is empty.", C_INFO))
        await chapter1_town(ctx, user_id, char, class_name)
        return
    lines = []
    for k, q in inv.items():
        nm = ITEMS.get(k, {}).get("name", k)
        lines.append(f"{nm} x{q}")
    e = mk_embed("🎒 Inventory", "\n".join(lines), C_PRIMARY,
                 "inventory_grid.png")
    await ctx.send(embed=e)
    await chapter1_town(ctx, user_id, char, class_name)


async def tavern_scene(ctx: commands.Context, user_id: int, char: Character,
                       class_name: str):
    embed, extra_file = mk_rich_embed(
        "🍻 The Rusty Chalice",
        "Laughter and lute music drift through the tavern. Travelers whisper rumors of shadows in the woods.",
        char, C_PRIMARY, "tavern_interior.png")
    choices = [
        ("Hear rumors", "tavern.rumors"),
        ("Play dice (5 Gold)", "tavern.dice"),
        ("Order a meal (5 Gold)", "tavern.meal"),
        ("Return to village", "tavern.back"),
    ]
    view = ChoiceView(user_id, choices)
    msg = await send_embed(ctx, embed, view=view, extra_file=extra_file)
    set_story_state(user_id, "chapter1_town", char, class_name)

    try:
        inter = await ctx.bot.wait_for(
            "interaction",
            check=lambda i: i.message.id == msg.id and i.user.id == user_id,
            timeout=IDLE_TIMEOUT,
        )
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()

        if cid == "tavern.rumors":
            await ctx.send(embed=mk_embed(
                "Whispered Rumors",
                "They say an old tower in the forest hides a sealed door—and the key was lost long ago...",
                C_INFO))
            await chapter1_town(ctx, user_id, char, class_name)
        elif cid == "tavern.dice":
            cost = 5
            if spend_story_gold(user_id, cost):
                if random.random() < 0.45:
                    winnings = random.randint(6, 14)
                    add_story_gold(user_id, winnings)
                    await ctx.send(embed=mk_embed(
                        "Lucky Throw!", f"You win {gold_text(winnings)}!",
                        C_SUCCESS))
                else:
                    await ctx.send(embed=mk_embed(
                        "Bad Roll", "House takes the coin.", C_INFO))
            else:
                await ctx.send(embed=mk_embed(
                    "Not Enough Gold", "Dice games require 5 Gold.", C_DANGER))
            await chapter1_town(ctx, user_id, char, class_name)
        elif cid == "tavern.meal":
            cost = 5
            if spend_story_gold(user_id, cost):
                heal = random.randint(8, 16)
                char.hp = min(char.hp_max, char.hp + heal)
                await ctx.send(embed=mk_embed(
                    "Warm Meal", f"Stew and bread restore +{heal} HP.",
                    C_SUCCESS))
            else:
                await ctx.send(embed=mk_embed(
                    "Not Enough Gold", "A meal costs 5 Gold.", C_DANGER))
            await chapter1_town(ctx, user_id, char, class_name)
        else:
            await chapter1_town(ctx, user_id, char, class_name)
    except asyncio.TimeoutError:
        await handle_story_timeout(ctx, user_id)


async def market_scene(ctx: commands.Context, user_id: int, char: Character,
                       class_name: str):
    embed, extra_file = mk_rich_embed(
        "🏪 Market Stalls",
        "Merchants hawk wares under colorful awnings. Useful supplies gleam from the shelves.",
        char, C_INFO, "market_stalls.png")

    # Rotating stock + rare items
    rng = random.random()
    base_items = [
        ("Health Potion (12 Gold)", "buy.potion_minor", "potion_minor", 12),
        ("Mana Crystal (15 Gold)", "buy.ether_minor", "ether_minor", 15),
        ("Jerky (8 Gold)", "buy.meat", "meat", 8),
        ("Fire Bomb (28 Gold)", "buy.bomb", "bomb", 28),
        ("Rope (14 Gold)", "buy.rope", "rope", 14),
    ]
    rare_items = [
        ("Lucky Charm (45 Gold)", "buy.lucky_charm", "lucky_charm", 45),
        ("Torch (10 Gold)", "buy.torch", "torch", 10),
    ]
    stock = base_items[:]
    if rng > 0.6:
        stock.append(random.choice(rare_items))
    stock.append(("Return to village", "market.back", None, 0))
    shop_items = stock
    view = ChoiceView(user_id,
                      [(label, cid) for (label, cid, _, _) in shop_items])
    msg = await send_embed(ctx, embed, view=view, extra_file=extra_file)
    set_story_state(user_id, "shopping", char, class_name)

    try:
        inter = await ctx.bot.wait_for(
            "interaction",
            check=lambda i: i.message.id == msg.id and i.user.id == user_id,
            timeout=IDLE_TIMEOUT,
        )
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()

        if cid.startswith("buy."):
            item_key = next((k for (_, c, k, _) in shop_items if c == cid),
                            None)
            price = next((p for (_, c, _, p) in shop_items if c == cid), 0)
            if item_key and spend_story_gold(user_id, price):
                # Update local character gold so the UI reflects the new amount immediately
                try:
                    char.gold = max(0, int(char.gold) - int(price))
                except Exception:
                    pass
                detective_inventory_add(user_id, item_key, 1)
                await ctx.send(embed=mk_embed(
                    "Purchase Complete",
                    f"Bought {ITEMS.get(item_key, {}).get('name','item')} for {price} Gold.",
                    C_SUCCESS))
            else:
                await ctx.send(embed=mk_embed(
                    "Cannot Purchase", "Insufficient Gold or invalid item.",
                    C_DANGER))
            await market_scene(ctx, user_id, char, class_name)
        else:
            await chapter1_town(ctx, user_id, char, class_name)
    except asyncio.TimeoutError:
        await handle_story_timeout(ctx, user_id)


async def town_hall_scene(ctx: commands.Context, user_id: int, char: Character,
                          class_name: str):
    embed, extra_file = mk_rich_embed(
        "🏛️ Town Hall",
        "The village elder leans on a cane, eyes grave. 'Wolves menace our hunters at dusk. Will you help?'",
        char, C_INFO, "village_elder.png")
    choices = [("Accept the hunt", "hall.accept"),
               ("Ask for payment", "hall.payment"),
               ("Return to village", "hall.back")]
    view = ChoiceView(user_id, choices)
    msg = await send_embed(ctx, embed, view=view, extra_file=extra_file)
    set_story_state(user_id, "chapter1_town", char, class_name)

    try:
        inter = await ctx.bot.wait_for(
            "interaction",
            check=lambda i: i.message.id == msg.id and i.user.id == user_id,
            timeout=IDLE_TIMEOUT,
        )
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "hall.accept":
            char.reputation["eldergrove"] = char.reputation.get(
                "eldergrove", 0) + 5
            await ctx.send(embed=mk_embed(
                "Quest Accepted",
                "Hunt the wolves along the river trail at dusk.", C_SUCCESS))
            await chapter2_forest(ctx, user_id, char, class_name)
        elif cid == "hall.payment":
            await ctx.send(embed=mk_embed(
                "Negotiations", "The elder offers 12 Gold upon success.",
                C_INFO))
            await chapter1_town(ctx, user_id, char, class_name)
        else:
            await chapter1_town(ctx, user_id, char, class_name)
    except asyncio.TimeoutError:
        await handle_story_timeout(ctx, user_id)


async def river_scene(ctx: commands.Context, user_id: int, char: Character,
                      class_name: str):
    embed, extra_file = mk_rich_embed(
        "🌊 Riverbank",
        "A silver thread of water winds through the trees. Tracks crisscross the muddy banks.",
        char, C_NATURE, "river_scene.png")
    choices = [("Follow the tracks", "river.tracks"),
               ("Fish for food", "river.fish"),
               ("Return to forest", "river.back")]
    view = ChoiceView(user_id, choices)
    msg = await send_embed(ctx, embed, view=view, extra_file=extra_file)
    set_story_state(user_id, "chapter2_forest", char, class_name)
    try:
        inter = await ctx.bot.wait_for(
            "interaction",
            check=lambda i: i.message.id == msg.id and i.user.id == user_id,
            timeout=IDLE_TIMEOUT,
        )
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "river.tracks":
            # Wolf combat
            enemy_key = "wolf_pack"
            char, gd, vic = await do_combat(ctx, user_id, char, class_name,
                                            enemy_key, 1.1)
            if vic:
                add_story_gold(user_id, 12)
                add_story_gold(user_id, 12)
                char.gold += 12
                await ctx.send(embed=mk_embed(
                    "Hunters Safe",
                    "Villagers will sleep easier tonight. +12 Gold.",
                    C_SUCCESS))
            await chapter2_forest(ctx, user_id, char, class_name)
        elif cid == "river.fish":
            if random.random() < 0.6:
                detective_inventory_add(user_id, "meat", 1)
                await ctx.send(embed=mk_embed(
                    "Fresh Catch",
                    "You caught a large trout. Gained Jerky (meat).",
                    C_SUCCESS))
            else:
                await ctx.send(
                    embed=mk_embed("No Bite", "The river runs quiet.", C_INFO))
            await chapter2_forest(ctx, user_id, char, class_name)
        else:
            await chapter2_forest(ctx, user_id, char, class_name)
    except asyncio.TimeoutError:
        await handle_story_timeout(ctx, user_id)


async def ruins_scene(ctx: commands.Context, user_id: int, char: Character,
                      class_name: str):
    embed, extra_file = mk_rich_embed(
        "🏚️ Crumbling Ruins",
        "Weathered stones jut from the earth like broken teeth. A chill creeps over your skin...",
        char, C_SHADOW, "elder_temple.png")
    choices = [("Descend the stairs", "ruins.descend"),
               ("Examine carvings", "ruins.carvings"),
               ("Return to forest", "ruins.back")]
    view = ChoiceView(user_id, choices)
    msg = await send_embed(ctx, embed, view=view, extra_file=extra_file)
    set_story_state(user_id, "chapter2_forest", char, class_name)
    try:
        inter = await ctx.bot.wait_for(
            "interaction",
            check=lambda i: i.message.id == msg.id and i.user.id == user_id,
            timeout=IDLE_TIMEOUT,
        )
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "ruins.descend":
            char, gd, vic = await do_combat(ctx, user_id, char, class_name,
                                            "skeleton_warrior", 1.2)
            if vic:
                key = "ancient_key"
                detective_inventory_add(user_id, key, 1)
                await ctx.send(embed=mk_embed(
                    "Unlocked Secret",
                    "You found an Ancient Key among the bones.", C_SUCCESS))
            await chapter2_forest(ctx, user_id, char, class_name)
        elif cid == "ruins.carvings":
            await ctx.send(embed=mk_embed(
                "Ancient Warnings",
                "Carvings speak of a sealed door in a forest tower.", C_INFO))
            await chapter2_forest(ctx, user_id, char, class_name)
        else:
            await chapter2_forest(ctx, user_id, char, class_name)
    except asyncio.TimeoutError:
        await handle_story_timeout(ctx, user_id)


# ============================================================================
# 🌲 CHAPTER 2: DARK FOREST
# ============================================================================


async def inn_rest_scene(ctx: commands.Context, user_id: int, char: Character,
                         class_name: str):
    """Rest at the Eldergrove Inn: paid room (full heal) or free relax (small heal)."""
    embed, extra_file = mk_rich_embed(
        "🛏️ Eldergrove Inn",
        "Warm lamplight and the scent of stew welcome you. The innkeeper nods: 'A private room is 10 Gold. "
        "You may also rest by the hearth for free.'", char, C_INFO, "inn.png")

    embed.add_field(
        name="Services",
        value=("• Rent a private room (10 Gold) — Full recovery\n"
               "• Relax by the hearth (Free) — Minor recovery\n"
               "• Return to village"),
        inline=False,
    )

    choices = [
        ("Rent a room (10 Gold)", "inn.rent"),
        ("Relax by the hearth (Free)", "inn.relax"),
        ("Return to village", "inn.leave"),
    ]

    view = ChoiceView(user_id, choices)
    msg = await send_embed(ctx, embed, view=view, extra_file=extra_file)
    set_story_state(user_id, "chapter1_town", char, class_name)

    try:
        inter = await ctx.bot.wait_for(
            "interaction",
            check=lambda i: i.message.id == msg.id and i.user.id == user_id,
            timeout=IDLE_TIMEOUT,
        )
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()

        if cid == "inn.rent":
            cost = 10
            if spend_story_gold(user_id, cost):
                char.hp = char.hp_max
                char.mana = char.mana_max
                char.stamina = char.stamina_max
                char.special_meter = 0
                await ctx.send(embed=mk_embed(
                    "😴 Rested Night",
                    "A warm bed and a hearty meal restore you completely.",
                    C_SUCCESS))
            else:
                await ctx.send(
                    embed=mk_embed("❌ Not Enough Gold",
                                   "A private room costs 10 Gold.", C_DANGER))
            await chapter1_town(ctx, user_id, char, class_name)

        elif cid == "inn.relax":
            heal_hp = min(10, max(0, char.hp_max - char.hp))
            heal_mana = min(10, max(0, char.mana_max - char.mana))
            heal_stamina = min(10, max(0, char.stamina_max - char.stamina))
            char.hp += heal_hp
            char.mana += heal_mana
            char.stamina += heal_stamina
            await ctx.send(embed=mk_embed(
                "☕ Hearthside Rest",
                f"Recovered +{heal_hp} HP, +{heal_mana} Mana, +{heal_stamina} Stamina.",
                C_INFO))
            await chapter1_town(ctx, user_id, char, class_name)

        elif cid == "inn.leave":
            await chapter1_town(ctx, user_id, char, class_name)

    except asyncio.TimeoutError:
        await handle_story_timeout(ctx, user_id)


async def chapter2_forest(ctx: commands.Context, user_id: int, char: Character,
                          class_name: str):
    """Forest exploration with potential combat"""
    routes_text = ("• **Scout ahead** - Look for enemies or treasures\n"
                   "• **Follow the river** - Let nature guide you\n"
                   "• **Investigate ruins** - Explore ancient structures\n"
                   "• **Return to village** - Go back to safety")
    embed, extra_file = mk_rich_embed(
        "🌲 Chapter 2: Dark Forest",
        "The forest grows darker as you venture deeper. Ancient trees tower above, their branches intertwining to form a natural canopy. "
        "Strange sounds echo through the woods - the rustle of leaves, distant howls, and something... unnatural.\n\n"
        "**The path ahead is shrouded in mystery. Danger and opportunity await.**",
        char,
        C_NATURE,
        "deep_forest.png",
        routes=routes_text)

    choices = [("Scout ahead", "scout.ahead"),
               ("Follow river", "follow.river"),
               ("Investigate ruins", "investigate.ruins"),
               ("Climb toward the mountains", "path.mountains"),
               ("Return to village", "return.village")]

    view = ChoiceView(user_id, choices)
    msg = await send_embed(ctx,
                           embed,
                           view=view,
                           extra_file=extra_file,
                           image_first=True,
                           image_delay=0.0,
                           embed_delay=2.0)
    set_story_state(user_id, "chapter2_forest", char, class_name)

    try:
        inter = await ctx.bot.wait_for(
            "interaction",
            check=lambda i: i.message.id == msg.id and i.user.id == user_id,
            timeout=IDLE_TIMEOUT,
        )
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()

        if cid == "scout.ahead":
            # Random encounter
            roll = random.random()
            if roll < 0.4:
                # Goblin scout
                char, gold_delta, victory = await do_combat(
                    ctx, user_id, char, class_name, "goblin_scout", 0.9)
                if victory:
                    add_story_gold(user_id, 8)
                    await ctx.send(embed=mk_embed(
                        "Pouch Found", "+8 Gold from a goblin stash.",
                        C_SUCCESS))
            elif roll < 0.75:
                # Wolf pack
                char, gold_delta, _ = await do_combat(ctx, user_id, char,
                                                      class_name, "wolf_pack",
                                                      1.0)
            else:
                # Ambush skill check
                if random.random() < min(0.8, 0.35 + char.dex / 18):
                    await ctx.send(embed=mk_embed(
                        "Silent Step",
                        "You slip past an ambush—saving strength for later.",
                        C_INFO))
                else:
                    dmg = random.randint(5, 12)
                    char.hp = max(0, char.hp - dmg)
                    await ctx.send(embed=mk_embed(
                        "Hidden Snare",
                        f"You take {dmg} damage escaping a trap.", C_DANGER))

            await chapter1_town(ctx, user_id, char, class_name)

        elif cid == "follow.river":
            await river_scene(ctx, user_id, char, class_name)
        elif cid == "investigate.ruins":
            await ruins_scene(ctx, user_id, char, class_name)
        elif cid == "path.mountains":
            await chapter3_mountains(ctx, user_id, char, class_name)
        elif cid == "return.village":
            await chapter1_town(ctx, user_id, char, class_name)

    except asyncio.TimeoutError:
        await handle_story_timeout(ctx, user_id)


# ============================================================================
# 🏔️ CHAPTER 3: MOUNTAIN PASS
# ============================================================================


async def chapter3_mountains(ctx: commands.Context, user_id: int,
                             char: Character, class_name: str):
    routes = ("• Brave the cliff trail\n"
              "• Explore a cave mouth\n"
              "• Help a stranded caravan\n"
              "• Return to the forest")
    embed, extra_file = mk_rich_embed("🏔️ Mountain Pass",
                                      "Jagged peaks and thin air.",
                                      char,
                                      C_INFO,
                                      "mountain_pass.png",
                                      routes=routes)
    choices = [
        ("Cliff trail", "mount.cliff"),
        ("Explore cave", "mount.cave"),
        ("Aid caravan", "mount.caravan"),
        ("Return to forest", "mount.back"),
    ]
    view = ChoiceView(user_id, choices)
    msg = await send_embed(ctx,
                           embed,
                           view=view,
                           extra_file=extra_file,
                           image_first=True,
                           image_delay=0.0,
                           embed_delay=2.0)
    set_story_state(user_id, "chapter3_mountains", char, class_name)
    try:
        inter = await ctx.bot.wait_for(
            "interaction",
            check=lambda i: i.message.id == msg.id and i.user.id == user_id,
            timeout=IDLE_TIMEOUT)
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "mount.cliff":
            if random.random() < min(0.8, 0.4 + char.dex / 20):
                add_qc_gold(user_id, 10)
                await ctx.send(embed=mk_embed(
                    "Skyward Path",
                    "You scale the cliff expertly. Found a dropped coin purse (+10 Gold).",
                    C_SUCCESS))
            else:
                dmg = random.randint(8, 18)
                char.hp = max(0, char.hp - dmg)
                await ctx.send(embed=mk_embed(
                    "Loose Scree",
                    f"You slip and scrape down the slope (-{dmg} HP).",
                    C_DANGER))
            await chapter3_mountains(ctx, user_id, char, class_name)
        elif cid == "mount.cave":
            await chapter3_catacombs(ctx, user_id, char, class_name)
        elif cid == "mount.caravan":
            char, gd, vic = await do_combat(ctx, user_id, char, class_name,
                                            "bandit_highwayman", 1.2)
            if vic:
                reward = random.choice(
                    ["rune_grace", "potion_major", "ether_major"])
                detective_inventory_add(user_id, reward, 1)
                await ctx.send(embed=mk_embed(
                    "Grateful Traders",
                    f"They gift you {ITEMS[reward]['name']}.", C_SUCCESS))
            # Random mountain event
            if random.random() < 0.3:
                heal = random.randint(6, 14)
                char.hp = min(char.hp_max, char.hp + heal)
                await ctx.send(embed=mk_embed(
                    "Hot Spring",
                    f"You rest by a steaming spring (+{heal} HP).", C_INFO))
            await chapter3_mountains(ctx, user_id, char, class_name)
        else:
            await chapter2_forest(ctx, user_id, char, class_name)
    except asyncio.TimeoutError:
        await handle_story_timeout(ctx, user_id)


# ============================================================================
# 🕯️ CHAPTER 3: CATACOMBS (CAVE)
# ============================================================================


async def chapter3_catacombs(ctx: commands.Context, user_id: int,
                             char: Character, class_name: str):
    routes = ("• Light the lantern\n"
              "• Search alcoves\n"
              "• Open the heavy door\n"
              "• Return to mountains")
    embed, extra_file = mk_rich_embed("🕯️ Catacombs",
                                      "Incense, bones, and whispers.",
                                      char,
                                      C_SHADOW,
                                      "elder_temple.png",
                                      routes=routes)
    choices = [
        ("Light the lantern", "cata.light"),
        ("Search the alcoves", "cata.search"),
        ("Open the heavy door", "cata.door"),
        ("Return to mountains", "cata.back"),
    ]
    view = ChoiceView(user_id, choices)
    msg = await send_embed(ctx,
                           embed,
                           view=view,
                           extra_file=extra_file,
                           image_first=True,
                           image_delay=0.0,
                           embed_delay=2.0)
    set_story_state(user_id, "chapter3_catacombs", char, class_name)
    try:
        inter = await ctx.bot.wait_for(
            "interaction",
            check=lambda i: i.message.id == msg.id and i.user.id == user_id,
            timeout=IDLE_TIMEOUT)
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "cata.light":
            if detective_inventory_get(user_id).get("lantern", 0) > 0:
                await ctx.send(embed=mk_embed(
                    "Everbright Lantern",
                    "Shadows shrink from crystalline light.", C_INFO))
            else:
                await ctx.send(embed=mk_embed(
                    "Dim Light", "A sputtering torch reveals only fragments.",
                    C_INFO))
            await chapter3_catacombs(ctx, user_id, char, class_name)
        elif cid == "cata.search":
            char, gd, vic = await do_combat(ctx, user_id, char, class_name,
                                            "skeleton_warrior", 1.25)
            if vic:
                detective_inventory_add(user_id, "ancient_key", 1)
                await ctx.send(embed=mk_embed(
                    "Reliquary Key", "An old key clinks among the bones.",
                    C_SUCCESS))
            await chapter3_catacombs(ctx, user_id, char, class_name)
        elif cid == "cata.door":
            inv = detective_inventory_get(user_id)
            if inv.get("ancient_key", 0) > 0:
                detective_inventory_consume(user_id, "ancient_key", 1)
                add_story_gold(user_id, 30)
                add_story_gold(user_id, 30)
                char.gold += 30
                await ctx.send(embed=mk_embed(
                    "Reliquary Unsealed",
                    "Gleaming coin spills from a hidden chamber (+30 Gold).",
                    C_SUCCESS))
            else:
                await ctx.send(embed=mk_embed(
                    "Sealed", "The lock yields to no blade.", C_INFO))
            await chapter3_catacombs(ctx, user_id, char, class_name)
        else:
            await chapter3_mountains(ctx, user_id, char, class_name)
    except asyncio.TimeoutError:
        await handle_story_timeout(ctx, user_id)


# ============================================================================
# 🏚️ CHAPTER 4: FALLEN CITY (stub routing)
# ============================================================================


async def chapter4_city(ctx: commands.Context, user_id: int, char: Character,
                        class_name: str):
    routes = ("• Plazas — scout threats\n"
              "• Vaults — salvage relics\n"
              "• Wardens — quests/squire\n"
              "• Workshop — craft/socket\n"
              "• Shadows — contracts/fence\n"
              "• Court — audience/duel")
    embed, extra_file = mk_rich_embed("🏚️ Fallen City",
                                      "Fog, echoes, and secrets.",
                                      char,
                                      C_SHADOW,
                                      "fallen_city.png",
                                      routes=routes)
    choices = [
        ("Scout plazas", "c4.scout"),
        ("Search vaults", "c4.vault"),
        ("Parley with wardens", "c4.wardens"),
        ("Artificer’s Workshop", "c4.workshop"),
        ("Shadows Guild", "c4.shadows"),
        ("World Events Board", "c4.events"),
        ("Proceed to court", "c4.court"),
        ("Return to forest", "c4.back"),
    ]
    view = ChoiceView(user_id, choices)
    msg = await send_embed(ctx,
                           embed,
                           view=view,
                           extra_file=extra_file,
                           image_first=True,
                           image_delay=0.0,
                           embed_delay=2.0)
    set_story_state(user_id, "chapter4_city", char, class_name)
    try:
        inter = await ctx.bot.wait_for(
            "interaction",
            check=lambda i: i.message.id == msg.id and i.user.id == user_id,
            timeout=IDLE_TIMEOUT)
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "c4.scout":
            char, gd, _ = await do_combat(ctx, user_id, char, class_name,
                                          "dark_wizard", 1.3)
            await chapter4_city(ctx, user_id, char, class_name)
        elif cid == "c4.vault":
            detective_inventory_add(user_id, "rune_power", 1)
            await ctx.send(embed=mk_embed(
                "Gleaming Relic", "You salvage a Rune of Power.", C_SUCCESS))
            await chapter4_city(ctx, user_id, char, class_name)
        elif cid == "c4.wardens":
            await city_wardens_outpost(ctx, user_id, char, class_name)
        elif cid == "c4.workshop":
            await city_workshop(ctx, user_id, char, class_name)
        elif cid == "c4.shadows":
            await city_shadows_guild(ctx, user_id, char, class_name)
        elif cid == "c4.events":
            await city_world_events(ctx, user_id, char, class_name)
        elif cid == "c4.court":
            await chapter5_court(ctx, user_id, char, class_name)
        else:
            await chapter2_forest(ctx, user_id, char, class_name)
    except asyncio.TimeoutError:
        await handle_story_timeout(ctx, user_id)


# ============================================================================
# 🎮 EPIC COMBAT SYSTEM
# ============================================================================


@dataclass
class Enemy:
    """Enhanced enemy with more detailed combat stats"""
    key: str
    name: str
    hp: int
    hp_max: int
    atk_range: Tuple[int, int]
    dex: int
    defense: int = 0
    magic_resist: int = 0
    desc: str = ""
    img: Optional[str] = None
    xp_reward: int = 0
    gold_reward: int = 0
    type: str = "normal"  # normal, undead, elemental, etc.
    special_ability: Optional[str] = None

    def get_status_bar(self) -> str:
        """Visual HP bar for enemy"""
        percentage = self.hp / self.hp_max if self.hp_max > 0 else 0
        filled = int(10 * percentage)
        bar = "█" * filled + "░" * (10 - filled)
        return f"{self.name}: {bar} {self.hp}/{self.hp_max} HP"

    def take_damage(self, damage: int, damage_type: str = "physical") -> int:
        """Apply damage with type considerations"""
        if damage_type == "magic" and self.magic_resist > 0:
            damage = max(1, damage - self.magic_resist)
        elif damage_type == "physical" and self.defense > 0:
            damage = max(1, damage - self.defense)

        actual_damage = max(0, damage)
        self.hp = max(0, self.hp - actual_damage)
        return actual_damage


def create_enemy(enemy_key: str, difficulty: float = 1.0) -> Enemy:
    """Create an enemy instance with scaling"""
    base = ENEMIES[enemy_key]
    hp = int(base["hp"] * (0.8 + 0.4 * difficulty))
    low, high = base["atk"]
    low = int(low * (0.9 + 0.3 * difficulty))
    high = int(high * (0.9 + 0.3 * difficulty))
    dex = max(1, int(base["dex"] * (0.8 + 0.4 * difficulty)))

    return Enemy(key=enemy_key,
                 name=base["name"],
                 hp=hp,
                 hp_max=hp,
                 atk_range=(low, high),
                 dex=dex,
                 desc=base.get("desc", ""),
                 img=base.get("img"),
                 xp_reward=base.get("xp", 10),
                 gold_reward=random.randint(5, 15),
                 type=base.get("type", "normal"))


def roll_damage(low: int, high: int) -> int:
    """Roll random damage within range"""
    return random.randint(low, high)


def calculate_player_damage(char: Character,
                            class_name: str,
                            attack_type: str = "normal") -> Tuple[int, int]:
    """Calculate player attack damage based on class and stats"""
    base_damage = {
        "warrior": (12, 20),
        "rogue": (10, 16),
        "mage": (8, 14),
        "ranger": (11, 18)
    }

    low, high = base_damage.get(class_name, (8, 15))

    # Stat bonuses
    if class_name == "warrior":
        bonus = char.str // 3
    elif class_name == "rogue":
        bonus = char.dex // 3
    elif class_name == "mage":
        bonus = char.int // 3
    else:  # ranger
        bonus = (char.str + char.dex) // 4

    # Special attack modifiers
    if attack_type == "special":
        low = int(low * 1.5)
        high = int(high * 1.8)
    elif attack_type == "magic":
        low = int(low * 0.8)
        high = int(high * 1.2)
        bonus += char.int // 4

    return (low + bonus, high + bonus)


def get_special_ability(class_name: str, char: Character) -> dict:
    """Get class-specific special ability"""
    abilities = {
        "warrior": {
            "name": "Berserker Rage",
            "desc": "Deal massive damage but take recoil",
            "cost": 30,
            "cost_type": "stamina",
            "damage_mult": 2.0
        },
        "rogue": {
            "name": "Shadow Step",
            "desc": "High damage strike with bleed effect",
            "cost": 25,
            "cost_type": "stamina",
            "damage_mult": 1.8,
            "effect": "bleed"
        },
        "mage": {
            "name": "Arcane Burst",
            "desc": "Magical explosion hitting all enemies",
            "cost": 35,
            "cost_type": "mana",
            "damage_mult": 2.2
        },
        "ranger": {
            "name": "Wild Call",
            "desc": "Summon nature spirits for aid",
            "cost": 20,
            "cost_type": "mana",
            "effect": "heal",
            "heal_amount": 25
        }
    }
    return abilities.get(class_name, {})


async def do_combat(ctx: commands.Context,
                    user_id: int,
                    char: Character,
                    class_name: str,
                    enemy_key: str,
                    difficulty: float = 1.0,
                    can_flee: bool = True) -> Tuple[Character, int, bool]:
    """
    Enhanced turn-based combat system with rich UI and mechanics
    Returns (updated_char, gold_delta, victory_flag)
    """
    enemy = create_enemy(enemy_key, difficulty)
    turn_count = 0
    combat_log = []

    # Combat start message
    embed, extra_file = mk_rich_embed(
        f"⚔️ Combat: {enemy.name}", f"**{enemy.desc}**\n\n"
        f"{enemy.get_status_bar()}\n\n"
        f"**Combat begins! What do you do?**", char, C_DANGER, enemy.img)

    choices = [
        ("Attack", "combat.attack"),
        ("Special", "combat.special"),
        ("Item", "combat.item"),
    ]

    if can_flee:
        choices.append(("Flee", "combat.flee"))

    view = ChoiceView(user_id, choices)
    msg = await send_embed(ctx, embed, view=view, extra_file=extra_file)
    set_story_state(user_id, "combat", char, class_name)

    while char.hp > 0 and enemy.hp > 0 and turn_count < 50:  # Prevent infinite loops
        try:
            inter = await ctx.bot.wait_for(
                "interaction",
                check=lambda i: i.message.id == msg.id and i.user.id ==
                user_id,
                timeout=IDLE_TIMEOUT,
            )
        except asyncio.TimeoutError:
            await msg.edit(view=None)
            await ctx.send(embed=mk_embed(
                "⏰ Combat Timed Out", "Combat paused. Your progress is saved!",
                C_INFO))
            return char, 0, False

        cid = inter.data.get("custom_id", "")
        turn_count += 1
        combat_log = []

        # Player action
        if cid == "combat.attack":
            await inter.response.defer()
            damage = roll_damage(*calculate_player_damage(char, class_name))
            actual_damage = enemy.take_damage(damage)
            combat_log.append(f"⚔️ You attack for **{actual_damage}** damage!")

        elif cid == "combat.special":
            ability = get_special_ability(class_name, char) or {}
            if "name" not in ability:
                # Safe default special when class ability not found
                ability = {
                    "name": "Special Strike",
                    "desc": "A focused, powerful blow",
                    "cost": 20,
                    "cost_type": "stamina",
                    "damage_mult": 1.5,
                }

            # Check the correct resource based on cost_type
            cost = ability.get("cost", 0)
            cost_type = ability.get("cost_type", "special")

            if cost_type == "stamina" and char.stamina < cost:
                await inter.response.send_message(
                    f"Not enough stamina! You have {char.stamina}/{char.stamina_max} stamina.",
                    ephemeral=True)
                continue
            elif cost_type == "mana" and char.mana < cost:
                await inter.response.send_message(
                    f"Not enough mana! You have {char.mana}/{char.mana_max} mana.",
                    ephemeral=True)
                continue
            elif cost_type == "special" and char.special_meter < cost:
                await inter.response.send_message(
                    f"Not enough special meter! You have {char.special_meter}/{char.special_max} special.",
                    ephemeral=True)
                continue

            await inter.response.defer()

            # Consume the correct resource based on cost_type
            if cost_type == "stamina":
                char.stamina -= cost
            elif cost_type == "mana":
                char.mana -= cost
            else:  # special meter
                char.special_meter = max(0, char.special_meter - cost)

            # Execute special ability
            if ability.get("effect") == "heal":
                heal_amount = ability.get("heal_amount", 0)
                char.hp = min(char.hp_max, char.hp + heal_amount)
                combat_log.append(
                    f"🌿 {ability['name']}: Restored **{heal_amount}** HP!")
            else:
                damage_mult = ability.get("damage_mult", 1.0)
                base_damage = roll_damage(
                    *calculate_player_damage(char, class_name))
                damage = int(base_damage * damage_mult)
                actual_damage = enemy.take_damage(
                    damage, "special" if class_name == "mage" else "physical")

                ability_desc = f"{ability['name']}: **{actual_damage}** damage!"
                if ability.get("effect") == "bleed":
                    ability_desc += " (Bleeding!)"
                combat_log.append(f"✨ {ability_desc}")

        elif cid == "combat.item":
            inv = detective_inventory_get(user_id)
            usable_items = []

            for item_key, count in inv.items():
                if count > 0:
                    item = ITEMS.get(item_key, {})
                    if item.get("type") in ("consumable", "combat"):
                        usable_items.append(
                            (f"{item['name']} ({count})", f"use.{item_key}"))

            if not usable_items:
                await inter.response.send_message("No usable items!",
                                                  ephemeral=True)
                continue

            # Show item selection
            item_view = ChoiceView(user_id, usable_items)
            await inter.response.send_message("Choose an item:",
                                              view=item_view,
                                              ephemeral=True)

            try:
                item_inter = await ctx.bot.wait_for(
                    "interaction",
                    check=lambda i: i.user.id == user_id and any(
                        i.data.get("custom_id", "") == c[1]
                        for c in usable_items),
                    timeout=30,
                )

                item_cid = item_inter.data.get("custom_id", "")
                if item_cid.startswith("use."):
                    item_key = item_cid.split(".", 1)[1]
                    item = ITEMS.get(item_key)

                    if item and detective_inventory_consume(
                            user_id, item_key, 1):
                        # Apply item effects
                        if item.get("hp"):
                            old_hp = char.hp
                            char.hp = min(char.hp_max, char.hp + item["hp"])
                            combat_log.append(
                                f"🩸 Used {item['name']}: Restored **{char.hp - old_hp}** HP!"
                            )

                        if item.get("mana"):
                            old_mana = char.mana
                            char.mana = min(char.mana_max,
                                            char.mana + item["mana"])
                            combat_log.append(
                                f"🔮 Used {item['name']}: Restored **{char.mana - old_mana}** Mana!"
                            )

                        if item.get("stamina"):
                            old_stamina = char.stamina
                            char.stamina = min(char.stamina_max,
                                               char.stamina + item["stamina"])
                            combat_log.append(
                                f"💨 Used {item['name']}: Restored **{char.stamina - old_stamina}** Stamina!"
                            )

                        if item.get("dmg"):
                            damage = item["dmg"]
                            if item.get(
                                    "vs"
                            ) == "undead" and enemy.type == "undead":
                                damage *= 2
                            actual_damage = enemy.take_damage(
                                damage, "magic" if "holy" in item.get(
                                    "name", "").lower() else "physical")
                            combat_log.append(
                                f"💥 Used {item['name']}: **{actual_damage}** damage!"
                            )

                        await item_inter.response.defer()
                else:
                    await item_inter.response.send_message(
                        "Cannot use that item!", ephemeral=True)
                    continue
            except asyncio.TimeoutError:
                continue

        elif cid == "combat.flee" and can_flee:
            flee_chance = max(0.2, 0.7 + (char.dex - enemy.dex) * 0.02)
            if random.random() < flee_chance:
                await inter.response.edit_message(embed=mk_embed(
                    "🏃 Escape!", f"You successfully fled from {enemy.name}!",
                    C_INFO),
                                                  view=None)
                return char, 0, False
            else:
                combat_log.append("🏃 Failed to flee!")
            await inter.response.defer()

        # Enemy turn
        if enemy.hp > 0:
            # Enemy attack
            damage = roll_damage(*enemy.atk_range)

            # Player dodge chance
            dodge_chance = min(0.3, char.dex / 100.0)
            if random.random() < dodge_chance:
                combat_log.append(f"💨 {enemy.name} attacks but you dodge!")
            else:
                actual_damage = max(1, damage)
                char.hp = max(0, char.hp - actual_damage)
                combat_log.append(
                    f"💥 {enemy.name} hits for **{actual_damage}** damage!")

            # Special enemy abilities
            if enemy.special_ability and random.random() < 0.3:
                if enemy.special_ability == "poison":
                    poison_damage = random.randint(3, 8)
                    char.hp = max(0, char.hp - poison_damage)
                    combat_log.append(f"🟢 Poison: **{poison_damage}** damage!")
                elif enemy.special_ability == "heal":
                    heal_amount = random.randint(10, 20)
                    enemy.hp = min(enemy.hp_max, enemy.hp + heal_amount)
                    combat_log.append(
                        f"💚 {enemy.name} heals for **{heal_amount}** HP!")

        # Regenerate special meter
        char.special_meter = min(char.special_max, char.special_meter + 10)
        char.clamp()

        # Update combat display
        status_lines = "\n".join(combat_log[-3:])  # Show last 3 actions

        embed, extra_file = mk_rich_embed(
            f"⚔️ Combat: {enemy.name}", f"{status_lines}\n\n"
            f"{enemy.get_status_bar()}", char,
            C_DANGER if enemy.hp > 0 and char.hp > 0 else
            (C_SUCCESS if enemy.hp <= 0 else C_DANGER), enemy.img)

        await msg.edit(embed=embed,
                       view=view if enemy.hp > 0 and char.hp > 0 else None)

    # Combat outcome
    if char.hp <= 0:
        # Defeat
        defeat_embed = mk_embed(
            "💀 Defeat!", f"You have fallen in battle against {enemy.name}.\n\n"
            f"**Lost {min(char.gold, random.randint(5, 15))} gold as penalty.**",
            C_DANGER)
        await ctx.send(embed=defeat_embed)

        # Apply defeat penalty
        penalty = min(char.gold, random.randint(5, 15))
        if penalty > 0:
            spend_story_gold(user_id, penalty)
            char.gold = max(0, char.gold - penalty)

        # Partial HP recovery
        char.hp = max(1, char.hp_max // 4)
        set_story_state(user_id, "chapter1_town", char, class_name)
        return char, -penalty, False

    else:
        # Victory!
        victory_embed = mk_embed(
            "🎉 Victory!", f"You defeated {enemy.name}!\n\n"
            f"**Rewards:**\n"
            f"• 🪙 **{enemy.gold_reward}** Gold\n"
            f"• ⭐ **{enemy.xp_reward}** XP\n\n"
            f"**Continue your adventure!**", C_SUCCESS)
        await ctx.send(embed=victory_embed)

        # Grant rewards (single credit)
        add_story_gold(user_id, enemy.gold_reward)
        char.gold += enemy.gold_reward
        leveled_up = char.gain_xp(enemy.xp_reward)

        if leveled_up:
            level_embed = mk_embed(
                "⬆️ Level Up!",
                f"Congratulations! You reached **Level {char.level}**!\n\n"
                f"**Stat bonuses gained:**\n"
                f"• +{char.hp_max - char.hp} Max HP\n"
                f"• +{char.mana_max - char.mana} Max Mana\n"
                f"• +{char.stamina_max - char.stamina} Max Stamina\n\n"
                f"You feel stronger than ever!", C_SUCCESS)
            await ctx.send(embed=level_embed)

        set_story_state(user_id, "chapter1_town", char, class_name)
        return char, enemy.gold_reward, True


# Shop
async def open_shop(ctx: commands.Context, user_id: int, stats: Stats,
                    class_name: str, gold: int) -> Tuple[Stats, int]:
    items_for_sale = [
        ("Minor Potion", "potion_minor"),
        ("Major Potion", "potion_major"),
        ("Minor Ether", "ether_minor"),
        ("Smoked Meat", "meat"),
        ("Fire Bomb", "bomb"),
        ("Lockpick", "lockpick"),
        ("Rune: Power", "rune_power"),
        ("Rune: Focus", "rune_focus"),
        ("Rune: Grace", "rune_grace"),
    ]

    def price(key: str) -> int:
        return ITEMS[key]["price"]

    emb = mk_embed("Trader Steve",
                   "Welcome to my stall, traveler. What do you fancy today?",
                   C_GOLD)
    file = asset("steve_trader.png")
    if file:
        emb.set_thumbnail(url="attachment://steve_trader.png")
    inv_lines = []
    for _, k in items_for_sale:
        inv_lines.append(f"{ITEMS[k]['name']} — {price(k)} Gold")
    emb.add_field(name="Goods",
                  value="\n".join(inv_lines) or "Sold out.",
                  inline=False)
    emb.add_field(name="Purse", value=gold_text(gold), inline=True)
    emb.add_field(name="Stats", value=stats.view(), inline=False)
    choices = [(f"Buy {ITEMS[k]['name']}", f"shop.buy.{k}")
               for _, k in items_for_sale]
    choices.append(("Leave", "shop.leave"))
    view = ChoiceView(user_id, choices)
    msg = await ctx.send(embed=emb, view=view, file=file)
    save_session(user_id, "chapter_world", "shop_steve", stats, class_name,
                 gold, msg.id, msg.channel.id)

    while True:
        try:
            inter: discord.Interaction = await ctx.bot.wait_for(
                "interaction",
                check=lambda i: i.message.id == msg.id and i.user.id ==
                user_id,
                timeout=IDLE_TIMEOUT,
            )
        except asyncio.TimeoutError:
            await msg.edit(view=None)
            await ctx.send(embed=mk_embed(
                "Shop closed", "Steve packs up for the day. Come again.",
                C_INFO))
            return stats, gold

        cid = inter.data.get("custom_id", "")
        if cid == "shop.leave":
            await inter.response.edit_message(view=None)
            await ctx.send(embed=mk_embed("Farewell", "Safe travels, friend.",
                                          C_INFO),
                           file=asset("steve_leaves.png"))
            return stats, gold

        if cid.startswith("shop.buy."):
            key = cid.split(".", 2)[2]
            cost = price(key)
            if gold < cost:
                await inter.response.send_message("Not enough Gold.",
                                                  ephemeral=True)
                continue
            # spend gold and add item
            if spend_story_gold(user_id, cost):
                gold -= cost
                detective_inventory_add(user_id, key, 1)
                await inter.response.send_message(
                    f"Purchased {ITEMS[key]['name']} for {gold_text(cost)}.",
                    ephemeral=True)
            else:
                await inter.response.send_message("Failed to process payment.",
                                                  ephemeral=True)

            # Update panel
            new = mk_embed("Trader Steve", "Anything else?", C_GOLD)
            if file: new.set_thumbnail(url="attachment://steve_trader.png")
            new.add_field(name="Goods",
                          value="\n".join(inv_lines) or "Sold out.",
                          inline=False)
            new.add_field(name="Purse", value=gold_text(gold), inline=True)
            new.add_field(name="Stats", value=stats.view(), inline=False)
            await msg.edit(embed=new,
                           view=view,
                           attachments=[file] if file else [])
            save_session(user_id, "chapter_world", "shop_steve", stats,
                         class_name, gold, msg.id, msg.channel.id)


# Chapters and scenes (legacy large selection)
# Chapter 1: Arrival (legacy)
async def legacy_chapter1_intro(ctx: commands.Context, user_id: int,
                                class_name: str) -> None:
    base = CLASS_PRESETS[class_name]
    stats = Stats(hp=base["hp"],
                  hp_max=base["hp"],
                  mana=base["mana"],
                  mana_max=base["mana"],
                  stamina=base["stamina"],
                  stamina_max=base["stamina"],
                  str=base["str"],
                  dex=base["dex"],
                  int=base["int"])
    stats = calc_effective_stats(stats, user_id)
    gold = 20
    emb = mk_embed(
        "Eldercrest Gates",
        "Thunder rolls over the old walls as a traveler arrives under flickering torchlight.",
        C_PRIMARY)
    f = asset("village_square.png")
    if f:
        emb.set_image(url="attachment://village_square.png")
    emb.add_field(name="Class", value=class_name.capitalize(), inline=True)
    emb.add_field(name="Stats", value=stats.view(), inline=False)
    choices = [
        ("Enter the tavern", "c1.tavern"),
        ("Visit the marketplace", "c1.market"),
        ("Head to the forest path", "c1.forest"),
    ]
    view = ChoiceView(user_id, choices)
    if f:
        await ctx.send(file=f)
        await asyncio.sleep(2)
    msg = await ctx.send(embed=emb, view=view)
    save_session(user_id, "chapter1", "intro", stats, class_name, gold, msg.id,
                 msg.channel.id)
    # No sync needed for story gold

    while True:
        try:
            inter: discord.Interaction = await ctx.bot.wait_for(
                "interaction",
                check=lambda i: i.message.id == msg.id and i.user.id ==
                user_id,
                timeout=IDLE_TIMEOUT,
            )
        except asyncio.TimeoutError:
            await msg.edit(view=None)
            await ctx.send(embed=mk_embed(
                "Session saved", "Use !story to resume from the city gates.",
                C_INFO))
            return

        cid = inter.data.get("custom_id", "")
        if cid == "c1.tavern":
            await inter.response.defer()
            await scene_tavern(ctx, user_id, stats, class_name, gold)
            return
        elif cid == "c1.market":
            await inter.response.defer()
            await open_shop(ctx, user_id, stats, class_name, gold)
            await chapter1_hub(ctx, user_id)
            return
        elif cid == "c1.forest":
            await inter.response.defer()
            await scene_forest_path(ctx, user_id, stats, class_name, gold)
            return
        else:
            await inter.response.defer()


async def chapter1_hub(ctx: commands.Context, user_id: int) -> None:
    session = load_session(user_id)
    if not session:
        return
    chapter, scene, stats, class_name, gold, _, _, _ = session
    emb = mk_embed("Eldercrest", "Where next?", C_PRIMARY)
    f = asset("village_square.png")
    if f:
        emb.set_thumbnail(url="attachment://village_square.png")
    choices = [
        ("Tavern", "c1.tavern"),
        ("Marketplace", "c1.market"),
        ("Forest path", "c1.forest"),
        ("Ruined tower", "c1.tower"),
        ("Catacomb gate", "c1.catacomb"),
    ]
    view = ChoiceView(user_id, choices)
    if f:
        await ctx.send(file=f)
        await asyncio.sleep(2)
    msg = await ctx.send(embed=emb, view=view)
    save_session(user_id, "chapter1", "hub", stats, class_name, gold, msg.id,
                 msg.channel.id)
    while True:
        try:
            inter = await ctx.bot.wait_for("interaction",
                                           check=lambda i: i.message.id == msg.
                                           id and i.user.id == user_id,
                                           timeout=IDLE_TIMEOUT)
        except asyncio.TimeoutError:
            await msg.edit(view=None)
            await ctx.send(
                embed=mk_embed("Session saved",
                               "Use !story to resume from Eldercrest.", C_INFO)
            )
            return
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "c1.tavern":
            await scene_tavern(ctx, user_id, stats, class_name, gold)
            return
        if cid == "c1.market":
            await inter.response.defer()
            stats, gold_delta = await open_shop(ctx, user_id, stats,
                                                class_name, gold)
            gold += gold_delta
            await chapter1_hub(ctx, user_id)
            return
        if cid == "c1.forest":
            await inter.response.defer()
            await scene_forest_path(ctx, user_id, stats, class_name, gold)
            return
        if cid == "c1.tower":
            await inter.response.defer()
            await scene_ruined_tower(ctx, user_id, stats, class_name, gold)
            return
        if cid == "c1.catacomb":
            await inter.response.defer()
            await scene_catacomb_gate(ctx, user_id, stats, class_name, gold)
            return


# Tavern scene
async def scene_tavern(ctx, user_id: int, stats: Stats, class_name: str,
                       gold: int):
    emb = mk_embed(
        "The Rusty Chalice",
        "Laughter and lute notes spill into the street. Inside, rumors and quests await.",
        C_PRIMARY)
    f = asset("shop_stall.png")
    if f:
        emb.set_thumbnail(url="attachment://shop_stall.png")
    emb.add_field(name="Options",
                  value="• Hear rumors\n• Play dice\n• Rest",
                  inline=False)
    choices = [("Hear rumors", "tavern.rumors"),
               ("Play dice (5 Gold)", "tavern.dice"),
               ("Rest (10 Gold)", "tavern.rest"), ("Leave", "tavern.leave")]
    view = ChoiceView(user_id, choices)
    if f:
        await ctx.send(file=f)
        await asyncio.sleep(2)
    msg = await ctx.send(embed=emb, view=view)
    save_session(user_id, "chapter1", "tavern", stats, class_name, gold,
                 msg.id, msg.channel.id)

    while True:
        try:
            inter = await ctx.bot.wait_for("interaction",
                                           check=lambda i: i.message.id == msg.
                                           id and i.user.id == user_id,
                                           timeout=IDLE_TIMEOUT)
        except asyncio.TimeoutError:
            await msg.edit(view=None)
            await ctx.send(embed=mk_embed("Session saved",
                                          "Back to tavern later.", C_INFO))
            return
        cid = inter.data.get("custom_id", "")
        if cid == "tavern.rumors":
            await inter.response.send_message(
                "Whispers speak of a wizard in the ruined tower and bandits on the northern road.",
                ephemeral=True)
        elif cid == "tavern.dice":
            if gold < 5:
                await inter.response.send_message("Not enough Gold to gamble.",
                                                  ephemeral=True)
            else:
                spend_story_gold(user_id, 5)
                gold -= 5
                if random.random() < 0.45:
                    win = random.randint(6, 12)
                    add_story_gold(user_id, win)
                    gold += win
                    await inter.response.send_message(
                        f"Dice clatter. Luck smiles: won {win} Gold!",
                        ephemeral=True)
                else:
                    await inter.response.send_message(
                        "Bad roll. House takes the coin.", ephemeral=True)
        elif cid == "tavern.rest":
            if gold < 10:
                await inter.response.send_message("Not enough Gold.",
                                                  ephemeral=True)
            else:
                spend_story_gold(user_id, 10)
                gold -= 10
                stats.hp = stats.hp_max
                stats.mana = stats.mana_max
                stats.stamina = stats.stamina_max
                await inter.response.send_message(
                    "After a warm meal and bed, fully restored.",
                    ephemeral=True)
        elif cid == "tavern.leave":
            await inter.response.defer()
            await chapter1_hub(ctx, user_id)
            return
        else:
            await inter.response.defer()
        # Update display
        new = mk_embed("The Rusty Chalice", "Anything else?", C_PRIMARY)
        if f: new.set_thumbnail(url="attachment://shop_stall.png")
        new.add_field(name="Purse", value=gold_text(gold), inline=True)
        new.add_field(name="Stats", value=stats.view(), inline=False)
        await msg.edit(embed=new, view=view, attachments=[f] if f else [])
        save_session(user_id, "chapter1", "tavern", stats, class_name, gold,
                     msg.id, msg.channel.id)


# Forest path: early combat and treasure
async def scene_forest_path(ctx, user_id: int, stats: Stats, class_name: str,
                            gold: int):
    emb = mk_embed("Forest Path",
                   "Owls watch from crooked boughs as fog creeps low.",
                   C_PRIMARY)
    f = asset("forest_path.png")
    if f: emb.set_image(url="attachment://forest_path.png")
    choices = [("Investigate rustling", "forest.rustle"),
               ("Search for herbs", "forest.herbs"),
               ("Return to town", "forest.town")]
    view = ChoiceView(user_id, choices)
    msg = await ctx.send(embed=emb, view=view, file=f)
    save_session(user_id, "chapter1", "forest_path", stats, class_name, gold,
                 msg.id, msg.channel.id)

    while True:
        try:
            inter = await ctx.bot.wait_for("interaction",
                                           check=lambda i: i.message.id == msg.
                                           id and i.user.id == user_id,
                                           timeout=IDLE_TIMEOUT)
        except asyncio.TimeoutError:
            await msg.edit(view=None)
            await ctx.send(embed=mk_embed(
                "Session saved", "The forest awaits your return.", C_INFO))
            return
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "forest.rustle":
            stats, gold_delta, victory = await do_combat(
                ctx, user_id, stats, class_name, gold, "goblin", 1.0)
            gold += gold_delta
            await chapter1_hub(ctx, user_id)
            return
        if cid == "forest.herbs":
            detective_inventory_add(user_id, "potion_minor", 1)
            await ctx.send(embed=mk_embed(
                "Foraging", "Found a Minor Potion among dew-laden leaves.",
                C_SUCCESS),
                           file=asset("ancient_library.png"))
            await chapter1_hub(ctx, user_id)
            return
        if cid == "forest.town":
            await chapter1_hub(ctx, user_id)
            return


# Ruined tower: wizard branch starter
async def scene_ruined_tower(ctx, user_id: int, stats: Stats, class_name: str,
                             gold: int):
    emb = mk_embed(
        "Ruined Tower",
        "Arcane symbols faintly glow on weathered stone. A whisper calls...",
        C_PRIMARY)
    f = asset("ruined_tower.png")
    if f: emb.set_image(url="attachment://ruined_tower.png")
    choices = [("Enter the tower", "tower.enter"),
               ("Circle the base", "tower.base"), ("Leave", "tower.leave")]
    view = ChoiceView(user_id, choices)
    msg = await ctx.send(embed=emb, view=view, file=f)
    save_session(user_id, "chapter1", "ruined_tower", stats, class_name, gold,
                 msg.id, msg.channel.id)

    while True:
        try:
            inter = await ctx.bot.wait_for("interaction",
                                           check=lambda i: i.message.id == msg.
                                           id and i.user.id == user_id,
                                           timeout=IDLE_TIMEOUT)
        except asyncio.TimeoutError:
            await msg.edit(view=None)
            await ctx.send(embed=mk_embed("Session saved",
                                          "The tower stands silent.", C_INFO))
            return
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "tower.enter":
            stats, gd, victory = await do_combat(ctx, user_id, stats,
                                                 class_name, gold, "wizard",
                                                 1.1)
            gold += gd
            if victory:
                detective_perk_add(user_id, "sage_mind", 1)
                await ctx.send(embed=mk_embed(
                    "Relic found",
                    "A shard hums with thought. Perk gained: Sage Mind +1 INT.",
                    C_SUCCESS),
                               file=asset("wizard_portal.png"))
            await chapter1_hub(ctx, user_id)
            return
        if cid == "tower.base":
            detective_inventory_add(user_id, "lockpick", 1)
            await ctx.send(embed=mk_embed(
                "Hidden Cache",
                "A lockbox under rubble—added Lockpick to inventory.",
                C_SUCCESS),
                           file=asset("treasure_found.png"))
            await chapter1_hub(ctx, user_id)
            return
        if cid == "tower.leave":
            await chapter1_hub(ctx, user_id)
            return


# Catacomb gate: troll, bandits, branching later to dragon arc
async def scene_catacomb_gate(ctx, user_id: int, stats: Stats, class_name: str,
                              gold: int):
    emb = mk_embed(
        "Catacomb Gate",
        "An iron gate yawns open to a stairwell that breathes cold air.",
        C_PRIMARY)
    f = asset("catacomb_gate.png")
    if f: emb.set_image(url="attachment://catacomb_gate.png")
    choices = [("Descend", "cata.descend"),
               ("Pay respects at shrine", "cata.shrine"),
               ("Leave", "cata.leave")]
    view = ChoiceView(user_id, choices)
    msg = await ctx.send(embed=emb, view=view, file=f)
    save_session(user_id, "chapter1", "catacomb_gate", stats, class_name, gold,
                 msg.id, msg.channel.id)

    while True:
        try:
            inter = await ctx.bot.wait_for("interaction",
                                           check=lambda i: i.message.id == msg.
                                           id and i.user.id == user_id,
                                           timeout=IDLE_TIMEOUT)
        except asyncio.TimeoutError:
            await msg.edit(view=None)
            await ctx.send(embed=mk_embed(
                "Session saved", "The catacombs wait in darkness.", C_INFO))
            return
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "cata.descend":
            stats, gd, victory = await do_combat(ctx, user_id, stats,
                                                 class_name, gold, "troll",
                                                 1.2)
            gold += gd
            if victory:
                detective_perk_add(user_id, "steel_heart", 1)
                await ctx.send(embed=mk_embed("Troll’s Talisman",
                                              "Max HP +10 via Steel Heart.",
                                              C_SUCCESS),
                               file=asset("large_boom.png"))
            await chapter2_start(ctx, user_id)  # advance to deeper chapter
            return
        if cid == "cata.shrine":
            stats.hp = min(stats.hp_max, stats.hp + 25)
            detective_achievement_add(user_id, "catacomb_shrine")
            await ctx.send(embed=mk_embed("Blessing",
                                          "A hush falls. Restored 25 HP.",
                                          C_SUCCESS),
                           file=asset("shrine_blessing.png"))
            await chapter1_hub(ctx, user_id)
            return
        if cid == "cata.leave":
            await chapter1_hub(ctx, user_id)
            return


# Chapter 2 and beyond (bandits, deeper ruins, dragon arc)
async def chapter2_start(ctx: commands.Context, user_id: int):
    session = load_session(user_id)
    if not session: return
    chapter, scene, stats, class_name, gold, _, _, _ = session
    emb = mk_embed("Northern Road",
                   "Road dust and watchful eyes. Bandits prowl the ditches.",
                   C_PRIMARY)
    f = asset("bandit_ambush.png")
    if f: emb.set_image(url="attachment://bandit_ambush.png")
    choices = [("Face the ambush", "c2.ambush"),
               ("Take a detour", "c2.detour"),
               ("Camp for the night", "c2.camp")]
    view = ChoiceView(user_id, choices)
    msg = await ctx.send(embed=emb, view=view, file=f)
    save_session(user_id, "chapter2", "road", stats, class_name, gold, msg.id,
                 msg.channel.id)

    while True:
        try:
            inter = await ctx.bot.wait_for("interaction",
                                           check=lambda i: i.message.id == msg.
                                           id and i.user.id == user_id,
                                           timeout=IDLE_TIMEOUT)
        except asyncio.TimeoutError:
            await msg.edit(view=None)
            await ctx.send(embed=mk_embed("Session saved",
                                          "Camped by the roadside.", C_INFO))
            return
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "c2.ambush":
            stats, gd, vic = await do_combat(ctx, user_id, stats, class_name,
                                             gold, "bandit", 1.15)
            gold += gd
            if vic:
                add_story_gold(user_id, 4)
                gold += 4
            await chapter2_hub(ctx, user_id)
            return
        if cid == "c2.detour":
            await ctx.send(embed=mk_embed(
                "Quiet path",
                "A calmer way through thickets; time passes uneventfully.",
                C_INFO),
                           file=asset("forest_path.png"))
            await chapter2_hub(ctx, user_id)
            return
        if cid == "c2.camp":
            stats.stamina = min(stats.stamina_max, stats.stamina + 20)
            await ctx.send(embed=mk_embed(
                "Night camp", "Stars drift above. Gained 20 Stamina.",
                C_SUCCESS),
                           file=asset("village_square.png"))
            await chapter2_hub(ctx, user_id)
            return


async def chapter2_hub(ctx, user_id: int):
    session = load_session(user_id)
    if not session: return
    chapter, scene, stats, class_name, gold, _, _, _ = session
    emb = mk_embed("Crossroads", "Three markers point: Ruins, Cliff, River.",
                   C_PRIMARY)
    f = asset("forest_path.png")
    if f: emb.set_thumbnail(url="attachment://forest_path.png")
    choices = [("Ancient Ruins", "c2.ruins"), ("Cliffside trail", "c2.cliff"),
               ("Follow the river", "c2.river"),
               ("Return to town", "c2.return")]
    view = ChoiceView(user_id, choices)
    if f:
        await ctx.send(file=f)
        await asyncio.sleep(2)
    msg = await ctx.send(embed=emb, view=view)
    save_session(user_id, "chapter2", "hub", stats, class_name, gold, msg.id,
                 msg.channel.id)

    while True:
        try:
            inter = await ctx.bot.wait_for("interaction",
                                           check=lambda i: i.message.id == msg.
                                           id and i.user.id == user_id,
                                           timeout=IDLE_TIMEOUT)
        except asyncio.TimeoutError:
            await msg.edit(view=None)
            await ctx.send(
                embed=mk_embed("Session saved", "Paths remain open.", C_INFO))
            return
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "c2.ruins":
            await scene_ruins(ctx, user_id, stats, class_name, gold)
            return
        if cid == "c2.cliff":
            await scene_cliff(ctx, user_id, stats, class_name, gold)
            return
        if cid == "c2.river":
            await scene_river(ctx, user_id, stats, class_name, gold)
            return
        if cid == "c2.return":
            await chapter1_hub(ctx, user_id)
            return


async def scene_ruins(ctx, user_id: int, stats: Stats, class_name: str,
                      gold: int):
    emb = mk_embed(
        "Ancient Ruins",
        "Pillars half-swallowed by earth. A sealed door awaits a lockpick.",
        C_PRIMARY)
    f = asset("ancient_library.png")
    if f: emb.set_image(url="attachment://ancient_library.png")
    choices = [("Pick the lock", "ruins.lock"),
               ("Search the area", "ruins.search"), ("Leave", "ruins.leave")]
    view = ChoiceView(user_id, choices)
    msg = await ctx.send(embed=emb, view=view, file=f)
    save_session(user_id, "chapter2", "ruins", stats, class_name, gold, msg.id,
                 msg.channel.id)

    while True:
        try:
            inter = await ctx.bot.wait_for("interaction",
                                           check=lambda i: i.message.id == msg.
                                           id and i.user.id == user_id,
                                           timeout=IDLE_TIMEOUT)
        except asyncio.TimeoutError:
            await msg.edit(view=None)
            await ctx.send(
                embed=mk_embed("Session saved", "Ruins sleep again.", C_INFO))
            return
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "ruins.lock":
            inv = detective_inventory_get(user_id)
            if inv.get("lockpick", 0) > 0 and detective_inventory_consume(
                    user_id, "lockpick", 1):
                detective_perk_add(user_id, "lucky_pouch", 1)
                await ctx.send(embed=mk_embed(
                    "Treasure door", "Lock yields. Gained perk: Lucky Pouch.",
                    C_SUCCESS),
                               file=asset("treasure_found.png"))
            else:
                await ctx.send(embed=mk_embed("Stuck",
                                              "No lockpick to attempt it.",
                                              C_INFO),
                               file=asset("cursed_relic.png"))
            await chapter2_hub(ctx, user_id)
            return
        if cid == "ruins.search":
            stats, gd, vic = await do_combat(ctx, user_id, stats, class_name,
                                             gold, "wolf", 1.1)
            gold += gd
            await chapter2_hub(ctx, user_id)
            return
        if cid == "ruins.leave":
            await chapter2_hub(ctx, user_id)
            return


async def scene_cliff(ctx, user_id: int, stats: Stats, class_name: str,
                      gold: int):
    emb = mk_embed("Cliffside", "Wind whips the ledge. A glint in a crevice.",
                   C_PRIMARY)
    f = asset("forest_path.png")
    if f: emb.set_thumbnail(url="attachment://forest_path.png")
    choices = [("Climb carefully", "cliff.climb"),
               ("Use rope (safer)", "cliff.rope"),
               ("Explore ledge cave", "cliff.cave"),
               ("Ignore and move on", "cliff.move")]
    view = ChoiceView(user_id, choices)
    msg = await ctx.send(embed=emb, view=view, file=f)
    save_session(user_id, "chapter2", "cliff", stats, class_name, gold, msg.id,
                 msg.channel.id)
    while True:
        try:
            inter = await ctx.bot.wait_for("interaction",
                                           check=lambda i: i.message.id == msg.
                                           id and i.user.id == user_id,
                                           timeout=IDLE_TIMEOUT)
        except asyncio.TimeoutError:
            await msg.edit(view=None)
            await ctx.send(embed=mk_embed(
                "Session saved", "Cliff remains treacherous.", C_INFO))
            return
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "cliff.climb":
            # DEX check
            if random.random() < min(0.85, 0.4 + stats.dex / 20.0):
                add_story_gold(user_id, 10)
                gold += 10
                await ctx.send(embed=mk_embed(
                    "Shiny find",
                    "A purse dangling on a root—claimed 10 Gold.", C_SUCCESS),
                               file=asset("treasure_found.png"))
            else:
                dmg = random.randint(8, 16)
                stats.hp = max(0, stats.hp - dmg)
                await ctx.send(embed=mk_embed(
                    "Slip!", f"Scraped on shale. Lost {dmg} HP.", C_DANGER),
                               file=asset("large_boom.png"))
            await chapter2_hub(ctx, user_id)
            return
        if cid == "cliff.rope":
            inv = detective_inventory_get(user_id)
            if inv.get("rope", 0) <= 0:
                await ctx.send(embed=mk_embed(
                    "No Rope", "You need a rope (buy at market).", C_INFO))
            else:
                detective_inventory_consume(user_id, "rope", 1)
                add_story_gold(user_id, 15)
                gold += 15
                await ctx.send(embed=mk_embed(
                    "Secured!",
                    "Rope anchored. You safely reach a nook and find 15 Gold.",
                    C_SUCCESS),
                               file=asset("treasure_found.png"))
            await chapter2_hub(ctx, user_id)
            return
        if cid == "cliff.cave":
            await ctx.send(embed=mk_embed(
                "Ledge Cave",
                "A narrow opening leads to a guano-slick chamber. A swarm of bats erupts!",
                C_DANGER),
                           file=asset("cursed_relic.png"))
            stats, gd, vic = await do_combat(ctx, user_id, stats, class_name,
                                             "bat_swarm", 0.8, False)
            gold += gd
            await chapter2_hub(ctx, user_id)
            return
        if cid == "cliff.move":
            await chapter2_hub(ctx, user_id)
            return


async def scene_river(ctx, user_id: int, stats: Stats, class_name: str,
                      gold: int):
    emb = mk_embed("Riverbank",
                   "Reeds sway. A ferry bell tolls across the mist.",
                   C_PRIMARY)
    f = asset("forest_path.png")
    if f: emb.set_thumbnail(url="attachment://forest_path.png")
    choices = [("Pay ferryman (12 Gold)", "river.pay"),
               ("Follow the bank", "river.walk"),
               ("Fish for food", "river.fish"),
               ("Call to the river spirit", "river.spirit")]
    view = ChoiceView(user_id, choices)
    msg = await ctx.send(embed=emb, view=view, file=f)
    save_session(user_id, "chapter2", "river", stats, class_name, gold, msg.id,
                 msg.channel.id)
    while True:
        try:
            inter = await ctx.bot.wait_for("interaction",
                                           check=lambda i: i.message.id == msg.
                                           id and i.user.id == user_id,
                                           timeout=IDLE_TIMEOUT)
        except asyncio.TimeoutError:
            await msg.edit(view=None)
            await ctx.send(embed=mk_embed(
                "Session saved", "The ferry drifts away for now.", C_INFO))
            return
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "river.pay":
            if gold >= 12 and spend_story_gold(user_id, 12):
                gold -= 12
                await ctx.send(embed=mk_embed(
                    "Across the water",
                    "The ferryman nods, and the opposite bank hides a cave entrance.",
                    C_INFO),
                               file=asset("ancient_library.png"))
                # Lead towards dragon arc
                await chapter3_dragon_arc(ctx, user_id)
                return
            else:
                await ctx.send(embed=mk_embed(
                    "Short on coin", "The ferryman shakes his head silently.",
                    C_INFO),
                               file=asset("shop_stall.png"))
                await chapter2_hub(ctx, user_id)
                return
        if cid == "river.walk":
            stats, gd, vic = await do_combat(ctx, user_id, stats, class_name,
                                             gold, "bandit", 1.2)
            gold += gd
            await chapter2_hub(ctx, user_id)
            return
        if cid == "river.fish":
            # Simple stamina to food conversion
            if stats.stamina >= 10:
                stats.stamina -= 10
                detective_inventory_add(user_id, "meat", 1)
                await ctx.send(embed=mk_embed(
                    "Catch!", "A plump trout becomes smoked meat.", C_SUCCESS),
                               file=asset("treasure_found.png"))
            else:
                await ctx.send(embed=mk_embed("Too tired",
                                              "Not enough Stamina.", C_INFO),
                               file=asset("village_square.png"))
            await chapter2_hub(ctx, user_id)
            return
        if cid == "river.spirit":
            await ctx.send(embed=mk_embed(
                "Whisper to the Current",
                "You kneel and whisper a plea. The river seems to listen...",
                C_INFO),
                           file=asset("forest_dragon.jpg"))
            if random.random() < 0.6:
                heal = random.randint(8, 16)
                stats.hp = min(stats.hp_max, stats.hp + heal)
                await ctx.send(embed=mk_embed(
                    "Blessing", f"Water mists over you. Restored {heal} HP.",
                    C_SUCCESS))
            else:
                tax = min(gold, random.randint(3, 8))
                if tax > 0 and spend_story_gold(user_id, tax):
                    gold -= tax
                await ctx.send(embed=mk_embed(
                    "Tithe", "A cold eddy tugs a few coins from your purse.",
                    C_INFO))
            await chapter2_hub(ctx, user_id)
            return


# Chapter 3: Dragon arc (multiple steps leading to final boss)
# ... continuation from chapter3_dragon_arc header ...


async def chapter3_dragon_arc(ctx, user_id: int):
    session = load_session(user_id)
    if not session: return
    chapter, scene, stats, class_name, gold, _, _, _ = session
    emb = mk_embed(
        "Cavern Mouth",
        "Warm air breathes from the dark; the scent of ash and gems.",
        C_PRIMARY)
    f = asset("dragon_perched.png")
    if f: emb.set_image(url="attachment://dragon_perched.png")
    choices = [("Enter the cavern", "c3.enter"), ("Set a camp", "c3.camp"),
               ("Return downstream", "c3.back")]
    view = ChoiceView(user_id, choices)
    msg = await ctx.send(embed=emb, view=view, file=f)
    save_session(user_id, "chapter3", "cavern_mouth", stats, class_name, gold,
                 msg.id, msg.channel.id)

    while True:
        try:
            inter = await ctx.bot.wait_for("interaction",
                                           check=lambda i: i.message.id == msg.
                                           id and i.user.id == user_id,
                                           timeout=IDLE_TIMEOUT)
        except asyncio.TimeoutError:
            await msg.edit(view=None)
            await ctx.send(embed=mk_embed(
                "Session saved", "The cavern breathes, patient and eternal.",
                C_INFO))
            return
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "c3.enter":
            await scene_dragon_depths(ctx, user_id, stats, class_name, gold)
            return
        if cid == "c3.camp":
            stats.hp = min(stats.hp_max, stats.hp + 20)
            stats.stamina = min(stats.stamina_max, stats.stamina + 20)
            await ctx.send(embed=mk_embed(
                "Campfire",
                "A quiet rest steels resolve. +20 HP, +20 Stamina.",
                C_SUCCESS),
                           file=asset("shrine_blessing.png"))
            await chapter3_dragon_arc(ctx, user_id)
            return
        if cid == "c3.back":
            await chapter2_hub(ctx, user_id)
            return


async def scene_dragon_depths(ctx, user_id: int, stats: Stats, class_name: str,
                              gold: int):
    emb = mk_embed(
        "Sulfur Tunnels",
        "Heat shimmers over black stone. Scratches scar the walls.", C_PRIMARY)
    f = asset("ancient_library.png")
    if f: emb.set_image(url="attachment://ancient_library.png")
    choices = [("Fight through drakes", "c3.drakes"),
               ("Sneak along ledge", "c3.sneak"),
               ("Roar a challenge", "c3.challenge")]
    view = ChoiceView(user_id, choices)
    msg = await ctx.send(embed=emb, view=view, file=f)
    save_session(user_id, "chapter3", "depths", stats, class_name, gold,
                 msg.id, msg.channel.id)

    while True:
        try:
            inter = await ctx.bot.wait_for("interaction",
                                           check=lambda i: i.message.id == msg.
                                           id and i.user.id == user_id,
                                           timeout=IDLE_TIMEOUT)
        except asyncio.TimeoutError:
            await msg.edit(view=None)
            await ctx.send(
                embed=mk_embed("Session saved", "The tunnels rumble.", C_INFO))
            return
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "c3.drakes":
            stats, gd, vic = await do_combat(ctx, user_id, stats, class_name,
                                             gold, "wolf", 1.35)
            gold += gd
            await scene_dragon_antechamber(ctx, user_id, stats, class_name,
                                           gold)
            return
        if cid == "c3.sneak":
            # DEX check to skip one fight
            if random.random() < min(0.85, 0.35 + stats.dex / 18):
                await ctx.send(embed=mk_embed(
                    "Silent Steps",
                    "Shadows cloak the approach. A fight avoided.", C_SUCCESS),
                               file=asset("goblin_arrives.png"))
                await scene_dragon_antechamber(ctx, user_id, stats, class_name,
                                               gold)
                return
            else:
                await ctx.send(embed=mk_embed(
                    "Pebble Skitters",
                    "A snort answers the clatter. Prepare yourself!",
                    C_DANGER),
                               file=asset("goblin_threatens.png"))
                stats, gd, vic = await do_combat(ctx, user_id, stats,
                                                 class_name, gold, "bandit",
                                                 1.25)
                gold += gd
                await scene_dragon_antechamber(ctx, user_id, stats, class_name,
                                               gold)
                return
        if cid == "c3.challenge":
            # STR check to gain morale perk
            if random.random() < min(0.8, 0.3 + stats.str / 16):
                detective_perk_add(user_id, "veteran", 1)
                await ctx.send(embed=mk_embed(
                    "The Echo Answers",
                    "Your voice steadies the heart. Perk Veteran +1 STR.",
                    C_SUCCESS),
                               file=asset("large_boom.png"))
            else:
                dmg = random.randint(10, 18)
                stats.hp = max(0, stats.hp - dmg)
                await ctx.send(embed=mk_embed(
                    "Boiling Air", f"Heat saps strength: -{dmg} HP.",
                    C_DANGER),
                               file=asset("dragon_breath.png"))
            await scene_dragon_antechamber(ctx, user_id, stats, class_name,
                                           gold)
            return


async def scene_dragon_antechamber(ctx, user_id: int, stats: Stats,
                                   class_name: str, gold: int):
    emb = mk_embed(
        "Antechamber of Ash",
        "A mound of coins glitters in the gloom. Something vast stirs.",
        C_PRIMARY)
    f = asset("dragon_perched.png")
    if f: emb.set_image(url="attachment://dragon_perched.png")
    choices = [("Approach the hoard", "c3.hoard"), ("Set a trap", "c3.trap"),
               ("Call out parley", "c3.parley")]
    view = ChoiceView(user_id, choices)
    msg = await ctx.send(embed=emb, view=view, file=f)
    save_session(user_id, "chapter3", "antechamber", stats, class_name, gold,
                 msg.id, msg.channel.id)

    while True:
        try:
            inter = await ctx.bot.wait_for("interaction",
                                           check=lambda i: i.message.id == msg.
                                           id and i.user.id == user_id,
                                           timeout=IDLE_TIMEOUT)
        except asyncio.TimeoutError:
            await msg.edit(view=None)
            await ctx.send(embed=mk_embed("Session saved",
                                          "Ash drifts like snow.", C_INFO))
            return
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "c3.hoard":
            # INT check to spot a safe route
            if random.random() < min(0.85, 0.35 + stats.int / 18):
                g = random.randint(20, 40)
                add_story_gold(user_id, g)
                gold += g
                await ctx.send(embed=mk_embed(
                    "Soft Steps",
                    f"You skim the edges and pocket {gold_text(g)}.",
                    C_SUCCESS),
                               file=asset("treasure_found.png"))
            else:
                await ctx.send(embed=mk_embed(
                    "Coinslide", "The hoard shifts; scales rasp awake.",
                    C_DANGER),
                               file=asset("dragon_breath.png"))
            await scene_dragon_boss(ctx, user_id, stats, class_name, gold)
            return
        if cid == "c3.trap":
            # consume a bomb for advantage
            inv = detective_inventory_get(user_id)
            advantage = False
            if inv.get("bomb", 0) > 0 and detective_inventory_consume(
                    user_id, "bomb", 1):
                advantage = True
                await ctx.send(embed=mk_embed(
                    "Fuse Hisses", "A makeshift trap waits by a choke point.",
                    C_SUCCESS),
                               file=asset("large_boom.png"))
            else:
                await ctx.send(embed=mk_embed("Empty Satchel",
                                              "No bomb to set a trap.",
                                              C_INFO),
                               file=asset("cursed_relic.png"))
            await scene_dragon_boss(ctx,
                                    user_id,
                                    stats,
                                    class_name,
                                    gold,
                                    advantage=advantage)
            return
        if cid == "c3.parley":
            # Requires INT; success grants safe exit with modest reward
            if random.random() < min(0.75, 0.25 + stats.int / 14):
                bonus = random.randint(15, 25)
                add_story_gold(user_id, bonus)
                gold += bonus
                await ctx.send(embed=mk_embed(
                    "A Bargain in Ember",
                    f"Old words soothe rage. You leave with {gold_text(bonus)}.",
                    C_SUCCESS),
                               file=asset("wizard_portal.png"))
                await chapter4_library(ctx, user_id)
                return
            else:
                await ctx.send(embed=mk_embed(
                    "Ancient Pride", "‘Parley?’ The cavern laughs back.",
                    C_DANGER),
                               file=asset("dragon_breath.png"))
                await scene_dragon_boss(ctx, user_id, stats, class_name, gold)
                return


async def scene_dragon_boss(ctx,
                            user_id: int,
                            stats: Stats,
                            class_name: str,
                            gold: int,
                            advantage: bool = False):
    # Two-phase boss: reduce to 0 -> phase 2 burst -> finish
    # Advantage gives player an opening salvo
    if advantage:
        poke = random.randint(20, 40)
        stats, _, _ = await do_combat(ctx, user_id, stats, class_name, gold,
                                      "dragon", 1.35)
        stats.hp = max(1, stats.hp)  # ensure alive after initial clash
    else:
        stats, _, _ = await do_combat(ctx, user_id, stats, class_name, gold,
                                      "dragon", 1.45)
    # Mid-cutscene: breath weapon
    if stats.hp > 0:
        dmg = random.randint(20, 45)
        stats.hp = max(0, stats.hp - dmg)
        await ctx.send(embed=mk_embed("Inferno Blast",
                                      f"Flames surge! -{dmg} HP.", C_DANGER),
                       file=asset("dragon_breath.png"))
        if stats.hp <= 0:
            await ctx.send(embed=mk_embed("Collapsed",
                                          "Even heroes bow to fire. Retreat…",
                                          C_DANGER),
                           file=asset("steve_leaves.png"))
            await chapter2_hub(ctx, user_id)
            return
        # Phase 2 quick exchange
        stats, gd, vic = await do_combat(ctx, user_id, stats, class_name, gold,
                                         "dragon", 1.25)
        # Victory path
        if vic:
            detective_perk_add(user_id, "arcane_well", 1)
            add_story_gold(user_id, 80)
            await ctx.send(embed=mk_embed(
                "Dragon Subdued",
                "Ash falls like snow. Perk +10 Max Mana; +80 Gold.",
                C_SUCCESS),
                           file=asset("treasure_found.png"))
            await chapter4_library(ctx, user_id)
            return
        else:
            await chapter2_hub(ctx, user_id)
            return
    else:
        await chapter2_hub(ctx, user_id)
        return


# Chapter 4: Wizard’s Library (lore, crafting runes, spell paths)
async def chapter4_library(ctx, user_id: int):
    session = load_session(user_id)
    if not session: return
    chapter, scene, stats, class_name, gold, _, _, _ = session
    emb = mk_embed("Hidden Library",
                   "Stacks of dust-laden tomes hum with quiet power.",
                   C_PRIMARY)
    f = asset("ancient_library.png")
    if f: emb.set_image(url="attachment://ancient_library.png")
    choices = [("Study rituals (10 Gold)", "c4.rituals"),
               ("Craft a rune (20 Gold)", "c4.craft"),
               ("Consult a spirit (15 Gold)", "c4.spirit"),
               ("Return to the city", "c4.back")]
    view = ChoiceView(user_id, choices)
    msg = await ctx.send(embed=emb, view=view, file=f)
    save_session(user_id, "chapter4", "library", stats, class_name, gold,
                 msg.id, msg.channel.id)
    while True:
        try:
            inter = await ctx.bot.wait_for("interaction",
                                           check=lambda i: i.message.id == msg.
                                           id and i.user.id == user_id,
                                           timeout=IDLE_TIMEOUT)
        except asyncio.TimeoutError:
            await msg.edit(view=None)
            await ctx.send(embed=mk_embed(
                "Session saved", "Candles gutter in the hush.", C_INFO))
            return
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "c4.rituals":
            if gold >= 10 and spend_story_gold(user_id, 10):
                gold -= 10
                detective_perk_add(user_id, "sage_mind", 1)
                await ctx.send(embed=mk_embed(
                    "Insights", "Mind widens to sigils. +1 INT via Sage Mind.",
                    C_SUCCESS),
                               file=asset("wizard_casts.png"))
            else:
                await ctx.send(embed=mk_embed("Short on Gold",
                                              "Knowledge demands its price.",
                                              C_INFO),
                               file=asset("shop_stall.png"))
        elif cid == "c4.craft":
            if gold >= 20 and spend_story_gold(user_id, 20):
                gold -= 20
                key = random.choice(["rune_power", "rune_focus", "rune_grace"])
                detective_inventory_add(user_id, key, 1)
                await ctx.send(embed=mk_embed(
                    "Rune Crafted", f"You inlaid a {ITEMS[key]['name']}.",
                    C_SUCCESS),
                               file=asset("ancient_library.png"))
            else:
                await ctx.send(embed=mk_embed("Short on Gold",
                                              "The forge grows cold.", C_INFO),
                               file=asset("shop_stall.png"))
        elif cid == "c4.spirit":
            if gold >= 15 and spend_story_gold(user_id, 15):
                gold -= 15
                heal = random.randint(20, 40)
                stats.hp = min(stats.hp_max, stats.hp + heal)
                await ctx.send(embed=mk_embed(
                    "Whispered Boon",
                    f"A gentle warmth knits wounds (+{heal} HP).", C_SUCCESS),
                               file=asset("shrine_blessing.png"))
            else:
                await ctx.send(embed=mk_embed("Short on Gold",
                                              "The spirit fades away.",
                                              C_INFO),
                               file=asset("shop_stall.png"))
        elif cid == "c4.back":
            await chapter1_hub(ctx, user_id)
            return
        # refresh panel
        new = mk_embed("Hidden Library", "Parchment rustles softly.",
                       C_PRIMARY)
        if f: new.set_image(url="attachment://ancient_library.png")
        new.add_field(name="Purse", value=gold_text(gold), inline=True)
        new.add_field(name="Stats", value=stats.view(), inline=False)
        await msg.edit(embed=new, view=view, attachments=[f] if f else [])
        save_session(user_id, "chapter4", "library", stats, class_name, gold,
                     msg.id, msg.channel.id)


# Finale: Convergence at Eldercrest
async def finale_convergence(ctx, user_id: int):
    session = load_session(user_id)
    if not session: return
    chapter, scene, stats, class_name, gold, _, _, _ = session
    emb = mk_embed(
        "Eldercrest Keep",
        "Banners snap in a stormwind as forces array for a final stand.",
        C_PRIMARY)
    f = asset("village_square.png")
    if f: emb.set_image(url="attachment://village_square.png")
    choices = [("Defend the gate", "fin.gate"), ("Lead a sally", "fin.sally"),
               ("Arcane ward", "fin.ward")]
    view = ChoiceView(user_id, choices)
    msg = await ctx.send(embed=emb, view=view, file=f)
    save_session(user_id, "finale", "convergence", stats, class_name, gold,
                 msg.id, msg.channel.id)

    while True:
        try:
            inter = await ctx.bot.wait_for("interaction",
                                           check=lambda i: i.message.id == msg.
                                           id and i.user.id == user_id,
                                           timeout=IDLE_TIMEOUT)
        except asyncio.TimeoutError:
            await msg.edit(view=None)
            await ctx.send(embed=mk_embed("Session saved",
                                          "The keep holds for now.", C_INFO))
            return
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "fin.gate":
            stats, gd, vic = await do_combat(ctx, user_id, stats, class_name,
                                             gold, "troll", 1.35)
            await finale_outcome(ctx, user_id, stats, class_name, gold + gd,
                                 "gate", vic)
            return
        if cid == "fin.sally":
            stats, gd, vic = await do_combat(ctx, user_id, stats, class_name,
                                             gold, "bandit", 1.45)
            await finale_outcome(ctx, user_id, stats, class_name, gold + gd,
                                 "sally", vic)
            return
        if cid == "fin.ward":
            # Mage shines, others still possible
            bonus = 5 if class_name == "mage" else 0
            heal = random.randint(10, 25) + bonus
            stats.hp = min(stats.hp_max, stats.hp + heal)
            await ctx.send(embed=mk_embed(
                "Warding Sigils",
                f"Glyphs flare; defenders cheer (+{heal} HP).", C_SUCCESS),
                           file=asset("wizard_portal.png"))
            stats, gd, vic = await do_combat(ctx, user_id, stats, class_name,
                                             gold, "wizard", 1.4)
            await finale_outcome(ctx, user_id, stats, class_name, gold + gd,
                                 "ward", vic)
            return


async def finale_outcome(ctx, user_id: int, stats: Stats, class_name: str,
                         gold: int, path: str, vic: bool):
    if vic:
        add_story_gold(user_id, 50)
        emb = mk_embed("Dawn Over Eldercrest",
                       "Trumpets ring. The banners lift in the new light.",
                       C_SUCCESS)
        f = asset("treasure_found.png")
        if f: emb.set_image(url="attachment://treasure_found.png")
        emb.add_field(name="Honors",
                      value="You are hailed as a hero of Eldercrest.",
                      inline=False)
        await ctx.send(embed=emb, file=f)
        detective_achievement_add(user_id, f"finale_{path}_victory")
    else:
        emb = mk_embed("Ashes and Vows",
                       "Not all tales end in triumph—but the saga continues.",
                       C_INFO)
        await ctx.send(embed=emb, file=asset("steve_leaves.png"))
    # Epilogue and reset option
    await epilogue_and_reset(ctx, user_id, stats, class_name, gold)


async def epilogue_and_reset(ctx, user_id: int, stats: Stats, class_name: str,
                             gold: int):
    emb = mk_embed("Epilogue",
                   "Songs will be sung—of triumphs, and near-misses alike.",
                   C_PRIMARY)
    emb.add_field(name="Final Purse", value=gold_text(gold), inline=True)
    emb.add_field(name="Final Stats", value=stats.view(), inline=False)
    view = ChoiceView(user_id, [("Play again (keep perks)", "epi.again"),
                                ("End for now", "epi.end")])
    msg = await ctx.send(embed=emb, view=view)
    save_session(user_id, "epilogue", "choice", stats, class_name, gold,
                 msg.id, msg.channel.id)
    try:
        inter = await ctx.bot.wait_for(
            "interaction",
            check=lambda i: i.message.id == msg.id and i.user.id == user_id,
            timeout=IDLE_TIMEOUT)
    except asyncio.TimeoutError:
        await msg.edit(view=None)
        await ctx.send(embed=mk_embed(
            "Session saved", "Return when the road calls again.", C_INFO))
        return
    cid = inter.data.get("custom_id", "")
    await inter.response.defer()
    if cid == "epi.again":
        # Keep perks/achievements; reset inventory/session stats, grant small starting gold
        base = CLASS_PRESETS[class_name]
        stats = Stats(hp=base["hp"],
                      hp_max=base["hp"],
                      mana=base["mana"],
                      mana_max=base["mana"],
                      stamina=base["stamina"],
                      stamina_max=base["stamina"],
                      str=base["str"],
                      dex=base["dex"],
                      int=base["int"])
        stats = calc_effective_stats(stats, user_id)
        gold = 15
        # No sync needed
        await chapter1_intro(ctx, user_id, class_name)
    else:
        await ctx.send(embed=mk_embed(
            "Farewell", "Use !story to begin anew when ready.", C_INFO))


# --------------- Convenience commands to jump chapters (optional; comment out for production) ---------------


def _safe_int(s: str, default: int = 0) -> int:
    try:
        return int(s)
    except Exception:
        return default


@commands.command(name="storyjump")
@commands.is_owner()
async def storyjump(ctx: commands.Context, chapter: str):
    uid = ctx.author.id
    s = load_session(uid)
    if not s:
        await ctx.send("No session.")
        return
    _, _, stats, class_name, gold, _, _, _ = s
    if chapter == "1":
        await chapter1_intro(ctx, uid, class_name)
    elif chapter == "2":
        await chapter2_start(ctx, uid)
    elif chapter == "3":
        await chapter3_dragon_arc(ctx, uid)
    elif chapter == "4":
        await chapter4_library(ctx, uid)
    elif chapter == "fin":
        await finale_convergence(ctx, uid)
    else:
        await ctx.send("Unknown chapter key.")


# --------------- End of continuation ---------------
# ---------- Chapter 3 continuation: side chambers and hoard clean-up ----------


async def c3_side_chamber(ctx, user_id: int, stats: Stats, class_name: str,
                          gold: int):
    emb = mk_embed("Lava-Kissed Chamber",
                   "Basalt shelves hold cracked urns and melted sigils.",
                   C_PRIMARY)
    f = asset("ancient_library.png")
    if f: emb.set_thumbnail(url="attachment://ancient_library.png")
    choices = [("Loot the urns", "c3.urns"),
               ("Search the cracks", "c3.cracks"),
               ("Back to antechamber", "c3.back_ante")]
    view = ChoiceView(user_id, choices)
    msg = await ctx.send(embed=emb, view=view, file=f)
    save_session(user_id, "chapter3", "side_chamber", stats, class_name, gold,
                 msg.id, msg.channel.id)
    while True:
        try:
            inter = await ctx.bot.wait_for("interaction",
                                           check=lambda i: i.message.id == msg.
                                           id and i.user.id == user_id,
                                           timeout=IDLE_TIMEOUT)
        except asyncio.TimeoutError:
            await msg.edit(view=None)
            await ctx.send(embed=mk_embed(
                "Session saved", "Heat shimmers over cooling basalt.", C_INFO))
            return
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "c3.urns":
            if random.random() < 0.65:
                g = random.randint(8, 20)
                add_story_gold(user_id, g)
                gold += g
                await ctx.send(embed=mk_embed(
                    "Ancient Coin", f"The urn wasn’t empty: {gold_text(g)}.",
                    C_SUCCESS),
                               file=asset("treasure_found.png"))
            else:
                dmg = random.randint(6, 12)
                stats.hp = max(0, stats.hp - dmg)
                await ctx.send(embed=mk_embed("Ash Puff",
                                              f"Coughing fit. Lost {dmg} HP.",
                                              C_DANGER),
                               file=asset("large_boom.png"))
        elif cid == "c3.cracks":
            detective_inventory_add(user_id, "bomb", 1)
            await ctx.send(embed=mk_embed(
                "Hidden Cache", "A wrapped fire bomb wedged in the rock.",
                C_SUCCESS),
                           file=asset("treasure_found.png"))
        elif cid == "c3.back_ante":
            await scene_dragon_antechamber(ctx, user_id, stats, class_name,
                                           gold)
            return
        save_session(user_id, "chapter3", "side_chamber", stats, class_name,
                     gold, msg.id, msg.channel.id)


# ---------- Chapter 5: Side quests and long-form progression ----------


async def chapter5_side_quests(ctx, user_id: int):
    session = load_session(user_id)
    if not session: return
    chapter, scene, stats, class_name, gold, _, _, _ = session
    emb = mk_embed("Caravan Road",
                   "Banners of distant cities flutter above creaking wagons.",
                   C_PRIMARY)
    f = asset("village_square.png")
    if f: emb.set_thumbnail(url="attachment://village_square.png")
    choices = [
        ("Escort the caravan", "c5.escort"),
        ("Hunt marauders", "c5.hunt"),
        ("Scholar’s request", "c5.scholar"),
        ("Return to Eldercrest", "c5.back"),
    ]
    view = ChoiceView(user_id, choices)
    msg = await ctx.send(embed=emb, view=view, file=f)
    save_session(user_id, "chapter5", "hub", stats, class_name, gold, msg.id,
                 msg.channel.id)

    while True:
        try:
            inter = await ctx.bot.wait_for("interaction",
                                           check=lambda i: i.message.id == msg.
                                           id and i.user.id == user_id,
                                           timeout=IDLE_TIMEOUT)
        except asyncio.TimeoutError:
            await msg.edit(view=None)
            await ctx.send(embed=mk_embed(
                "Session saved", "The caravan circles wagons for the night.",
                C_INFO))
            return
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "c5.escort":
            await c5_escort(ctx, user_id, stats, class_name, gold)
            return
        if cid == "c5.hunt":
            await c5_hunt(ctx, user_id, stats, class_name, gold)
            return
        if cid == "c5.scholar":
            await c5_scholar(ctx, user_id, stats, class_name, gold)
            return
        if cid == "c5.back":
            await chapter1_hub(ctx, user_id)
            return


async def c5_escort(ctx, user_id: int, stats: Stats, class_name: str,
                    gold: int):
    emb = mk_embed("Escort Duty",
                   "Wheels grind as sentries scan the hedgerows.", C_PRIMARY)
    f = asset("forest_path.png")
    if f: emb.set_image(url="attachment://forest_path.png")
    choices = [("Hold formation", "c5.escort.hold"),
               ("Scout ahead", "c5.escort.scout"),
               ("Lay an ambush", "c5.escort.ambush")]
    view = ChoiceView(user_id, choices)
    msg = await ctx.send(embed=emb, view=view, file=f)
    save_session(user_id, "chapter5", "escort", stats, class_name, gold,
                 msg.id, msg.channel.id)

    while True:
        try:
            inter = await ctx.bot.wait_for("interaction",
                                           check=lambda i: i.message.id == msg.
                                           id and i.user.id == user_id,
                                           timeout=IDLE_TIMEOUT)
        except asyncio.TimeoutError:
            await msg.edit(view=None)
            await ctx.send(embed=mk_embed(
                "Session saved", "The caravan halts at dusk.", C_INFO))
            return
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "c5.escort.hold":
            stats, gd, vic = await do_combat(ctx, user_id, stats, class_name,
                                             gold, "bandit", 1.25)
            gold += gd
            if vic:
                add_story_gold(user_id, 12)
                gold += 12
                await ctx.send(embed=mk_embed(
                    "Safe Passage",
                    "Merchants pay a bonus for steady shields (+12 Gold).",
                    C_SUCCESS),
                               file=asset("treasure_found.png"))
            await chapter5_side_quests(ctx, user_id)
            return
        if cid == "c5.escort.scout":
            # DEX check
            if random.random() < min(0.85, 0.35 + stats.dex / 18):
                detective_inventory_add(user_id, "potion_major", 1)
                await ctx.send(embed=mk_embed(
                    "Stashed Aid", "Found a hidden stash: Major Potion.",
                    C_SUCCESS),
                               file=asset("treasure_found.png"))
            else:
                dmg = random.randint(6, 13)
                stats.hp = max(0, stats.hp - dmg)
                await ctx.send(embed=mk_embed(
                    "Thorny Way", f"Brambles snag and scratch (-{dmg} HP).",
                    C_DANGER),
                               file=asset("large_boom.png"))
            await chapter5_side_quests(ctx, user_id)
            return
        if cid == "c5.escort.ambush":
            stats, gd, vic = await do_combat(ctx, user_id, stats, class_name,
                                             gold, "wolf", 1.2)
            gold += gd
            await chapter5_side_quests(ctx, user_id)
            return


async def c5_hunt(ctx, user_id: int, stats: Stats, class_name: str, gold: int):
    emb = mk_embed("Marauder Hunt", "Tracks cut through ferns into a ravine.",
                   C_PRIMARY)
    f = asset("forest_path.png")
    if f: emb.set_thumbnail(url="attachment://forest_path.png")
    choices = [("Track at a jog", "c5.hunt.jog"),
               ("Set snares", "c5.hunt.snare"),
               ("Call for backup", "c5.hunt.call")]
    view = ChoiceView(user_id, choices)
    msg = await ctx.send(embed=emb, view=view, file=f)
    save_session(user_id, "chapter5", "hunt", stats, class_name, gold, msg.id,
                 msg.channel.id)
    while True:
        try:
            inter = await ctx.bot.wait_for("interaction",
                                           check=lambda i: i.message.id == msg.
                                           id and i.user.id == user_id,
                                           timeout=IDLE_TIMEOUT)
        except asyncio.TimeoutError:
            await msg.edit(view=None)
            await ctx.send(embed=mk_embed("Session saved",
                                          "Footprints fade in dew.", C_INFO))
            return
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "c5.hunt.jog":
            stats, gd, vic = await do_combat(ctx, user_id, stats, class_name,
                                             gold, "bandit", 1.3)
            gold += gd
            await chapter5_side_quests(ctx, user_id)
            return
        if cid == "c5.hunt.snare":
            # INT check
            if random.random() < min(0.85, 0.35 + stats.int / 18):
                add_story_gold(user_id, 14)
                gold += 14
                await ctx.send(embed=mk_embed(
                    "Caught Red-Handed", "A purse and a confession: +14 Gold.",
                    C_SUCCESS),
                               file=asset("treasure_found.png"))
            else:
                await ctx.send(embed=mk_embed("Empty Noose",
                                              "The snare hangs lonely.",
                                              C_INFO),
                               file=asset("cursed_relic.png"))
            await chapter5_side_quests(ctx, user_id)
            return
        if cid == "c5.hunt.call":
            stats.hp = min(stats.hp_max, stats.hp + 15)
            await ctx.send(embed=mk_embed(
                "Watchmen Arrive", "Band of militia restores morale (+15 HP).",
                C_SUCCESS),
                           file=asset("village_square.png"))
            await chapter5_side_quests(ctx, user_id)
            return


async def c5_scholar(ctx, user_id: int, stats: Stats, class_name: str,
                     gold: int):
    emb = mk_embed(
        "Scholar’s Plea",
        "‘Retrieve a sigil plate from the old aqueduct,’ the scholar begs.",
        C_PRIMARY)
    f = asset("ancient_library.png")
    if f: emb.set_thumbnail(url="attachment://ancient_library.png")
    choices = [("Accept (travel)", "c5.scholar.go"),
               ("Politely refuse", "c5.scholar.no"),
               ("Request advance (5 Gold)", "c5.scholar.ask")]
    view = ChoiceView(user_id, choices)
    msg = await ctx.send(embed=emb, view=view, file=f)
    save_session(user_id, "chapter5", "scholar", stats, class_name, gold,
                 msg.id, msg.channel.id)
    while True:
        try:
            inter = await ctx.bot.wait_for("interaction",
                                           check=lambda i: i.message.id == msg.
                                           id and i.user.id == user_id,
                                           timeout=IDLE_TIMEOUT)
        except asyncio.TimeoutError:
            await msg.edit(view=None)
            await ctx.send(embed=mk_embed(
                "Session saved", "The scholar waits at the fountain.", C_INFO))
            return
        cid = inter.data.get("custom_id", "")
        await inter.response.defer()
        if cid == "c5.scholar.go":
            # short dungeon: wolf -> bandit -> reward
            stats, gd, _ = await do_combat(ctx, user_id, stats, class_name,
                                           gold, "wolf", 1.2)
            gold += gd
            stats, gd, vic = await do_combat(ctx, user_id, stats, class_name,
                                             gold, "bandit", 1.35)
            gold += gd
            if vic:
                detective_perk_add(user_id, "shadowdance", 1)
                add_story_gold(user_id, 18)
                gold += 18
                await ctx.send(embed=mk_embed(
                    "Sigil Plate",
                    "Dancing lines grant grace: +1 DEX and +18 Gold.",
                    C_SUCCESS),
                               file=asset("wizard_portal.png"))
            await chapter5_side_quests(ctx, user_id)
            return
        if cid == "c5.scholar.no":
            await ctx.send(embed=mk_embed("Another Time",
                                          "The scholar nods, disappointed.",
                                          C_INFO),
                           file=asset("steve_leaves.png"))
            await chapter5_side_quests(ctx, user_id)
            return
        if cid == "c5.scholar.ask":
            if spend_story_gold(
                    user_id,
                    0):  # zero spend path for structure; actual grant below
                add_story_gold(user_id, 5)
                gold += 5
                await ctx.send(embed=mk_embed("Advance Secured",
                                              "+5 Gold for supplies.",
                                              C_SUCCESS),
                               file=asset("treasure_found.png"))
            await chapter5_side_quests(ctx, user_id)
            return


# ---------- QoL: profile and help for the story ----------


@commands.command(name="storyinv")
async def storyinv(ctx: commands.Context):
    uid = ctx.author.id
    sess = detective_get_session(uid)
    if not sess or sess.get("user_id") is None:
        await ctx.send(
            embed=mk_embed("No Session", "Start with !story.", C_INFO))
        return
    inv = detective_inventory_get(uid)
    if not inv:
        await ctx.send(
            embed=mk_embed("Inventory", "Your pack is empty.", C_INFO))
        return
    lines = []
    for k, q in inv.items():
        nm = ITEMS.get(k, {}).get("name", k)
        lines.append(f"{nm} x{q}")
    e = mk_embed("Inventory", "\n".join(lines), C_PRIMARY)
    await ctx.send(embed=e)


@commands.command(name="storyprofile")
async def storyprofile(ctx: commands.Context):
    uid = ctx.author.id
    data = load_session(uid)
    if not data:
        await ctx.send(
            embed=mk_embed("No Session", "Start with !story.", C_INFO))
        return
    _, _, stats, class_name, gold, _, _, _ = data
    # Use QC-based gold value instead of stored gold
    qc_gold = get_story_gold(uid)
    e = mk_embed(
        "Adventurer Profile",
        f"Class: {class_name.capitalize()}\n{stats.view()}\nPurse: {gold_text(qc_gold)}",
        C_PRIMARY)
    await ctx.send(embed=e)


@commands.command(name="storyhelp")
async def storyhelp(ctx: commands.Context):
    e = mk_embed(
        "Story Commands",
        "• !story — start/resume\n• !story end — save and end\n• !storyinv — view inventory\n• !storyprofile — view stats\n• Use the buttons on embeds to make choices.",
        C_PRIMARY)
    e.set_footer(
        text=
        "One session per user. Gold value is now directly tied to QC balance at 1 Gold = 0.001 QC."
    )
    await ctx.send(embed=e)


# ---------- Hook side-quests and finale into earlier flow ----------


async def chapter3_dragon_entrypoint(ctx, user_id: int):
    # Safe router in case other branches want to reach the dragon arc
    await chapter3_dragon_arc(ctx, user_id)


# Optional long-loop route from various chapters
async def open_longplay_route(ctx, user_id: int):
    # Send the player to a long set of side quests to extend session time
    await chapter5_side_quests(ctx, user_id)


# ---- discord.py extension entrypoint ----
async def setup(bot: commands.Bot):
    # Ensure DB schema exists
    detective_init_schema_wrapper()

    # Register module-level commands
    bot.add_command(storyinv)
    bot.add_command(storyprofile)
    bot.add_command(storyhelp)
    bot.add_command(storyjump)
    bot.add_command(story)
