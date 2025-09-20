import os
import logging
import discord
from discord import app_commands
from discord.ext import commands
from database import get_conn


class SlashCommands(commands.Cog):

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._target_guild_id: int | None = None

    async def cog_load(self) -> None:
        # Global registration (Discord may take time to propagate)
        self._target_guild_id = None

    async def _ctx(self, interaction: discord.Interaction) -> commands.Context:
        # discord.py v2.x helper to build a Context from an interaction
        return await commands.Context.from_interaction(interaction)

    async def _invoke(self, interaction: discord.Interaction,
                      command_name: str, *args):
        cmd = self.bot.get_command(command_name)
        if not cmd:
            await interaction.response.send_message(
                f"❌ Command `{command_name}` not found.", ephemeral=True)
            return
        ctx = await self._ctx(interaction)
        # Provide interaction to ctx so text-commands can respond ephemerally
        try:
            setattr(ctx, "interaction", interaction)
        except Exception:
            pass
        # Ensure we acknowledge the interaction quickly
        if not interaction.response.is_done():
            # Ephemeral preference for balance command
            prefer_ephemeral = False
            is_balance_like = command_name.lower() in ("balance", "bal",
                                                       "wallet", "qc")
            try:
                if is_balance_like:
                    row = get_conn().execute(
                        "SELECT balance_ephemeral FROM users WHERE user_id=?",
                        (interaction.user.id, ),
                    ).fetchone()
                    prefer_ephemeral = bool(
                        int(row["balance_ephemeral"])
                        if row and row["balance_ephemeral"] is not None else 0)
            except Exception:
                prefer_ephemeral = False

            # For ephemeral balance, don't defer so the command can send the initial ephemeral message
            if not (is_balance_like and prefer_ephemeral):
                try:
                    await interaction.response.defer(
                        thinking=True, ephemeral=prefer_ephemeral)
                except Exception:
                    # Fallback: ignore defer errors
                    pass
        await cmd.callback(ctx, *args)

    # Wallet & On-chain -------------------------------------------------------
    @app_commands.command(
        name="balance", description="Show your QC balance and SOL equivalent")
    async def balance_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "balance")

    @app_commands.command(name="deposit",
                          description="Get your SOL deposit address")
    async def deposit_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "sol_deposit")

    @app_commands.command(name="withdraw",
                          description="Withdraw QC to a SOL address")
    @app_commands.describe(amount="Amount token (e.g., 5, 5 qc, 0.01 sol, $5)")
    @app_commands.describe(
        unit_or_dest="Unit (qc/sol/$) or destination nickname/address")
    @app_commands.describe(
        maybe_nick_or_addr="Destination nickname/address if unit is provided")
    async def withdraw_slash(self,
                             interaction: discord.Interaction,
                             amount: str,
                             unit_or_dest: str | None = None,
                             maybe_nick_or_addr: str | None = None):
        await self._invoke(interaction, "withdraw", amount, unit_or_dest,
                           maybe_nick_or_addr)

    @app_commands.command(name="tip", description="Send QC to another user")
    async def tip_slash(self, interaction: discord.Interaction,
                        member: discord.Member, amount: str):
        await self._invoke(interaction, "tip", member, amount)

    @app_commands.command(
        name="ctip",
        description="Send SOL directly to a user's wallet (on-chain tip)")
    @app_commands.describe(amount="Amount (e.g., 10, 0.8, 0.01, $5)")
    @app_commands.describe(unit="Unit: qc, sol, or $ (use $ for USD amounts)")
    @app_commands.describe(recipient="SOL address or @user mention")
    @app_commands.describe(
        nickname="Nickname from user's withdraw book (if using @user)")
    async def ctip_slash(self,
                         interaction: discord.Interaction,
                         amount: str,
                         unit: str,
                         recipient: str,
                         nickname: str = None):
        await self._invoke(interaction, "ctip", amount, unit, recipient,
                           nickname)

    @app_commands.command(name="txstatus",
                          description="Check transaction status")
    @app_commands.describe(tx_hash="Transaction hash to check")
    async def txstatus_slash(self, interaction: discord.Interaction,
                             tx_hash: str):
        await self._invoke(interaction, "txstatus", tx_hash)

    @app_commands.command(name="ratelimit",
                          description="Check your rate limit status")
    async def ratelimit_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "ratelimit")

    @app_commands.command(name="premium",
                          description="Premium server management")
    @app_commands.describe(action="Action: buy, give, revoke, transfer, list")
    @app_commands.describe(server_id="Server ID (for give/revoke/transfer)")
    async def premium_slash(self,
                            interaction: discord.Interaction,
                            action: str,
                            server_id: str = None):
        if server_id:
            await self._invoke(interaction, "premium", action, server_id)
        else:
            await self._invoke(interaction, "premium", action)

    @app_commands.command(name="convert",
                          description="Convert QC or SOL to fiats")
    async def convert_slash(self, interaction: discord.Interaction,
                            amount: float, unit: str):
        await self._invoke(interaction, "convert", amount, unit)

    # Info / Tools ------------------------------------------------------------
    @app_commands.command(name="ticker", description="Live price from Coinlib")
    async def ticker_slash(self, interaction: discord.Interaction,
                           symbol: str):
        await self._invoke(interaction, "ticker", symbol)

    @app_commands.command(name="meme", description="Fetch a meme")
    async def meme_slash(self,
                         interaction: discord.Interaction,
                         subreddit: str | None = None):
        await self._invoke(interaction, "meme", subreddit)

    @app_commands.command(name="cat", description="Random cat image")
    async def cat_slash(self,
                        interaction: discord.Interaction,
                        breed: str | None = None,
                        imgtype: str | None = None,
                        count: int | None = 1):
        await self._invoke(interaction, "cat", breed, imgtype, count)

    @app_commands.command(name="dog", description="Random dog image")
    async def dog_slash(self,
                        interaction: discord.Interaction,
                        breed: str | None = None,
                        count: int | None = 1):
        await self._invoke(interaction, "dog", breed, count)

    @app_commands.command(name="games", description="Show games catalog")
    async def games_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "games")

    @app_commands.command(name="about", description="About the bot")
    async def about_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "about")

    @app_commands.command(name="botstats",
                          description="Show global bot stats (admin-only)")
    async def botstats_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "bot_stats")

    @app_commands.command(name="profile", description="Show a QC user profile")
    async def profile_slash(self,
                            interaction: discord.Interaction,
                            member: discord.Member | None = None):
        await self._invoke(interaction, "profile", member)

    @app_commands.command(name="profile_restrict",
                          description="Toggle profile privacy")
    async def profile_restrict_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "profile_restrict")

    # Transaction History ------------------------------------------------------
    @app_commands.command(name="debit",
                          description="Show your debit transactions")
    async def debit_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "debit")

    @app_commands.command(name="credit",
                          description="Show your credit transactions")
    async def credit_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "credit")

    @app_commands.command(name="transaction",
                          description="Show your transaction history")
    @app_commands.describe(limit="Number of transactions to show (1-50)")
    async def transaction_slash(self,
                                interaction: discord.Interaction,
                                limit: int = 20):
        await self._invoke(interaction, "transaction", limit)

    # Reminders ---------------------------------------------------------------
    @app_commands.command(name="remind",
                          description="DM reminder at a time in the future")
    @app_commands.describe(time_spec="Time like 10s, 5d, 2w, 3 months")
    @app_commands.describe(text="Reminder text")
    async def remind_slash(self, interaction: discord.Interaction,
                           time_spec: str, text: str):
        # Acknowledge ephemerally that the reminder is set
        try:
            await interaction.response.send_message(
                "✅ Reminder saved. You'll get a DM at that time.",
                ephemeral=True)
        except Exception:
            pass
        # Call the prefix command logic
        await self._invoke(interaction, "remind", time_spec, text)

    # Games (maps to existing commands) --------------------------------------
    @app_commands.command(name="blackjack", description="Play Blackjack")
    async def blackjack_slash(self, interaction: discord.Interaction,
                              amount: str):
        await self._invoke(interaction, "blackjack", amount)

    @app_commands.command(name="dice", description="Roll-under dice")
    async def dice_slash(self, interaction: discord.Interaction, amount: str,
                         target: int):
        await self._invoke(interaction, "dice", amount, target)

    @app_commands.command(name="roulette", description="Roulette bet")
    async def roulette_slash(self, interaction: discord.Interaction,
                             amount: str, bet: str):
        await self._invoke(interaction, "roulette", amount, bet)

    @app_commands.command(name="slots", description="Spin slots")
    async def slots_slash(self, interaction: discord.Interaction, amount: str):
        await self._invoke(interaction, "slots", amount)

    @app_commands.command(name="wheel", description="Spin the wheel")
    async def wheel_slash(self, interaction: discord.Interaction, amount: str):
        await self._invoke(interaction, "wheel", amount)

    @app_commands.command(name="hilo", description="Hi-Lo card game")
    async def hilo_slash(self, interaction: discord.Interaction, amount: str,
                         guess: str):
        await self._invoke(interaction, "hilo", amount, guess)

    @app_commands.command(name="limbo", description="Play Limbo")
    async def limbo_slash(self, interaction: discord.Interaction, amount: str):
        await self._invoke(interaction, "limbo", amount)

    @app_commands.command(name="keno", description="Play Keno")
    async def keno_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "keno")

    # Extra game controls: rerolls, seeds, verifies --------------------------
    @app_commands.command(name="coinflip", description="Coinflip: heads/tails")
    async def coinflip_slash(self, interaction: discord.Interaction,
                             amount: str, choice: str):
        await self._invoke(interaction, "coinflip", amount, choice)

    @app_commands.command(name="coinflip_reroll",
                          description="Reroll last coinflip")
    async def coinflip_reroll_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "coinflip_reroll")

    @app_commands.command(name="coinflip_verify",
                          description="Verify coinflip")
    async def coinflip_verify_slash(self, interaction: discord.Interaction,
                                    server_seed: str, client_seed: str,
                                    nonce: int):
        await self._invoke(interaction, "coinflip_verify", server_seed,
                           client_seed, nonce)

    @app_commands.command(name="dice_reroll", description="Reroll last dice")
    async def dice_reroll_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "d_reroll")

    @app_commands.command(name="dice_verify", description="Verify dice roll")
    async def dice_verify_slash(self, interaction: discord.Interaction,
                                server_seed: str, client_seed: str, nonce: int,
                                target: int):
        await self._invoke(interaction, "dice_verify", server_seed,
                           client_seed, nonce, target)

    @app_commands.command(name="roulette_reroll",
                          description="Reroll last roulette")
    async def roulette_reroll_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "r_reroll")

    @app_commands.command(name="roulette_verify",
                          description="Verify roulette")
    async def roulette_verify_slash(self, interaction: discord.Interaction,
                                    server_seed: str, client_seed: str,
                                    nonce: int, bet: str):
        await self._invoke(interaction, "roulette_verify", server_seed,
                           client_seed, nonce, bet)

    @app_commands.command(name="slots_reroll", description="Reroll last slots")
    async def slots_reroll_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "sl_reroll")

    @app_commands.command(name="slots_verify", description="Verify slots")
    async def slots_verify_slash(self, interaction: discord.Interaction,
                                 server_seed: str, client_seed: str,
                                 start_nonce: int):
        await self._invoke(interaction, "slots_verify", server_seed,
                           client_seed, start_nonce)

    @app_commands.command(name="wheel_reroll", description="Reroll last wheel")
    async def wheel_reroll_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "wh_reroll")

    @app_commands.command(name="wheel_verify", description="Verify wheel")
    async def wheel_verify_slash(self, interaction: discord.Interaction,
                                 server_seed: str, client_seed: str,
                                 nonce: int):
        await self._invoke(interaction, "wheel_verify", server_seed,
                           client_seed, nonce)

    @app_commands.command(name="hilo_reroll", description="Reroll last hilo")
    async def hilo_reroll_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "hl_reroll")

    @app_commands.command(name="hilo_verify", description="Verify hilo")
    async def hilo_verify_slash(self, interaction: discord.Interaction,
                                server_seed: str, client_seed: str,
                                nonce: int):
        await self._invoke(interaction, "hilo_verify", server_seed,
                           client_seed, nonce)

    @app_commands.command(name="blackjack_reroll",
                          description="Reroll last blackjack")
    async def blackjack_reroll_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "bj_reroll")

    @app_commands.command(name="blackjack_verify",
                          description="Verify blackjack")
    async def blackjack_verify_slash(self, interaction: discord.Interaction,
                                     server_seed: str, client_seed: str,
                                     start_nonce: int):
        await self._invoke(interaction, "blackjack_verify", server_seed,
                           client_seed, start_nonce)

    @app_commands.command(name="limbo_seed",
                          description="Set Limbo client seed")
    async def limbo_seed_slash(self, interaction: discord.Interaction,
                               client_seed: str):
        await self._invoke(interaction, "limbo_seed", client_seed)

    @app_commands.command(name="limbo_verify", description="Verify Limbo")
    async def limbo_verify_slash(self, interaction: discord.Interaction,
                                 server_seed: str, client_seed: str,
                                 nonce: int):
        # Limbo verify expects an interactive flow in text; use direct verifier
        await self._invoke(interaction, "limbo_verify")

    @app_commands.command(name="keno_seed", description="Set Keno client seed")
    async def keno_seed_slash(self, interaction: discord.Interaction,
                              client_seed: str):
        await self._invoke(interaction, "keno_seed", client_seed)

    @app_commands.command(name="keno_reroll", description="Reroll last Keno")
    async def keno_reroll_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "keno_reroll")

    @app_commands.command(name="keno_verify", description="Verify Keno")
    async def keno_verify_slash(self, interaction: discord.Interaction,
                                server_seed: str, client_seed: str,
                                nonce: int):
        await self._invoke(interaction, "keno_verify", server_seed,
                           client_seed, nonce)

    @app_commands.command(name="mines", description="Play Mines")
    async def mines_slash(self,
                          interaction: discord.Interaction,
                          amount: str,
                          bombs: int = 5):
        await self._invoke(interaction, "mines", amount, bombs)

    @app_commands.command(name="mines_payout",
                          description="Show Mines payout multipliers")
    async def mines_payout_slash(self,
                                 interaction: discord.Interaction,
                                 bombs: int = 5):
        await self._invoke(interaction, "mines_payout", bombs)

    # Airdrop ---------------------------------------------------------------
    @app_commands.command(name="airdrop", description="Create an airdrop")
    @app_commands.describe(value_qc="Total QC to airdrop (e.g., 10)")
    @app_commands.describe(duration="Duration (e.g., 10m, 1h, 1d)")
    @app_commands.describe(
        public="Make the airdrop public (True) or local (False)")
    async def airdrop_slash(self,
                            interaction: discord.Interaction,
                            value_qc: float,
                            duration: str,
                            public: bool = False):
        # Map to legacy command format
        scope = "public" if public else "local"
        # Many legacy bots take arguments as: amount duration scope
        await self._invoke(interaction, "airdrop", value_qc, duration, scope)

    @app_commands.command(name="join_airdrop",
                          description="Join an open airdrop by ID")
    async def join_airdrop_slash(self, interaction: discord.Interaction,
                                 airdrop_id: str):
        await self._invoke(interaction, "join_airdrop", airdrop_id)

    @app_commands.command(name="airdrop_status",
                          description="Show airdrop status")
    async def airdrop_status_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "airdrop_status")

    @app_commands.command(name="airdrop_verify",
                          description="Verify airdrop ID")
    async def airdrop_verify_slash(self, interaction: discord.Interaction,
                                   airdrop_id: str):
        await self._invoke(interaction, "airdrop_verify", airdrop_id)

    # Lottery ---------------------------------------------------------------
    @app_commands.command(name="lottery", description="Start a lottery")
    @app_commands.describe(entry_cost="QC per entry")
    @app_commands.describe(duration="Duration (e.g., 10m, 1h, 1d)")
    async def lottery_slash(self,
                            interaction: discord.Interaction,
                            entry_cost: float = 1.0,
                            duration: str = "10m"):
        await self._invoke(interaction, "lottery", entry_cost, duration)

    @app_commands.command(name="lottery_join",
                          description="Join the open lottery")
    async def lottery_join_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "join")

    @app_commands.command(name="lottery_status",
                          description="Show lottery status")
    async def lottery_status_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "lottery_status")

    # Battle Royale ---------------------------------------------------------
    @app_commands.command(name="battle_create", description="Create a battle")
    async def battle_create_slash(self,
                                  interaction: discord.Interaction,
                                  amount: float,
                                  cur: str,
                                  duration: str = "45s",
                                  ratio: str = "100",
                                  max_players: int = 20):
        await self._invoke(interaction, "battle create", amount, cur, duration,
                           ratio, max_players)

    @app_commands.command(
        name="battle_start",
        description="Start the most recent open battle in this channel")
    async def battle_start_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "battle start")

    @app_commands.command(name="battle_status",
                          description="Show battles status")
    async def battle_status_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "battle_status")

    @app_commands.command(name="battle_verify", description="Verify a battle")
    async def battle_verify_slash(self, interaction: discord.Interaction,
                                  battle_id: int):
        await self._invoke(interaction, "battle_verify", battle_id)

    # Loans -----------------------------------------------------------------
    @app_commands.command(name="loan_check",
                          description="Check loan eligibility")
    async def loan_check_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "loan check_eligibility")

    @app_commands.command(name="loan_apply",
                          description="Apply for a loan (QC)")
    @app_commands.describe(amount_qc="Loan amount in QC")
    @app_commands.describe(duration="Duration (e.g., 7d, 14d)")
    async def loan_apply_slash(self, interaction: discord.Interaction,
                               amount_qc: float, duration: str):
        await self._invoke(interaction, "loan apply", amount_qc, "qc",
                           duration)

    @app_commands.command(name="loan_status",
                          description="Show your loan status")
    async def loan_status_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "loan status")

    @app_commands.command(name="loan_repay",
                          description="Repay your active loan")
    async def loan_repay_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "loan repay")

    # Admin loan controls (map to existing commands)
    @app_commands.command(
        name="loan_verify",
        description="Admin: verify a pending loan by unique ID")
    async def loan_verify_slash(self, interaction: discord.Interaction,
                                unique_id: str):
        await self._invoke(interaction, "loan verify", unique_id)

    @app_commands.command(name="loan_approve",
                          description="Admin: approve a pending loan")
    async def loan_approve_slash(self, interaction: discord.Interaction,
                                 unique_id: str):
        await self._invoke(interaction, "loan approve", unique_id)

    @app_commands.command(name="loan_deny",
                          description="Admin: deny a pending loan")
    async def loan_deny_slash(self, interaction: discord.Interaction,
                              unique_id: str):
        await self._invoke(interaction, "loan deny", unique_id)

    @app_commands.command(name="loan_list",
                          description="Admin: list loans (optional status)")
    async def loan_list_slash(self,
                              interaction: discord.Interaction,
                              status: str | None = None):
        if status:
            await self._invoke(interaction, "loan list", status)
        else:
            await self._invoke(interaction, "loan list")

    @app_commands.command(name="loan_pause",
                          description="Admin: pause/unpause loan applications")
    async def loan_pause_slash(self,
                               interaction: discord.Interaction,
                               toggle: str | None = None):
        if toggle:
            await self._invoke(interaction, "loan pause", toggle)
        else:
            await self._invoke(interaction, "loan pause")

    @app_commands.command(
        name="loan_set_cap",
        description="Admin: set global active loans cap (QC)")
    async def loan_set_cap_slash(self, interaction: discord.Interaction,
                                 cap_qc: float):
        await self._invoke(interaction, "loan set_cap", cap_qc)

    @app_commands.command(name="loan_ban",
                          description="Admin: ban a user from loans")
    async def loan_ban_slash(self, interaction: discord.Interaction,
                             user_id: int):
        await self._invoke(interaction, "loan ban", user_id)

    @app_commands.command(name="loan_unban",
                          description="Admin: unban a user from loans")
    async def loan_unban_slash(self, interaction: discord.Interaction,
                               user_id: int):
        await self._invoke(interaction, "loan unban", user_id)

    # Fun / Funmeters (routed to existing cogs) ------------------------------
    @app_commands.command(name="fun", description="Fun meters")
    async def fun_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "fun")

    @app_commands.command(name="help_fun",
                          description="Show fun commands help")
    async def help_fun_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "help_fun")

    @app_commands.command(name="pp", description="Fun: PP size meter")
    async def pp_slash(self,
                       interaction: discord.Interaction,
                       user: discord.Member | None = None):
        await self._invoke(interaction, "pp", user)

    # Help --------------------------------------------------------------------
    @app_commands.command(name="help",
                          description="Show help or details for a command")
    async def help_slash(self,
                         interaction: discord.Interaction,
                         command: str | None = None):
        # Map slash param to text version: !help [command]
        await self._invoke(interaction, "help", command)

    # Bug & Feedback -----------------------------------------------------------
    @app_commands.command(name="bug",
                          description="Report a bug to the administrator")
    @app_commands.describe(message="Description of the bug you encountered")
    async def bug_slash(self, interaction: discord.Interaction, message: str):
        await self._invoke(interaction, "bug", message)

    @app_commands.command(name="feedback",
                          description="Send feedback to the administrator")
    @app_commands.describe(message="Your feedback message")
    async def feedback_slash(self, interaction: discord.Interaction,
                             message: str):
        await self._invoke(interaction, "feedback", message)

    # New Help Commands -----------------------------------------------------------
    @app_commands.command(name="quickstart",
                          description="Quick start guide for new users")
    async def quickstart_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "quickstart")

    @app_commands.command(name="commands",
                          description="Show all available commands")
    async def commands_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "commands")

    @app_commands.command(name="status",
                          description="Show bot status and information")
    async def status_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "status")

    @app_commands.command(
        name="typos", description="Show common command typos and corrections")
    async def typos_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "typos")

    @app_commands.command(
        name="whatis", description="Learn about Quanta Coin and how it works")
    async def whatis_slash(self, interaction: discord.Interaction):
        await self._invoke(interaction, "whatis")


async def setup(bot: commands.Bot):
    await bot.add_cog(SlashCommands(bot))

    async def _sync_after_ready():
        await bot.wait_until_ready()
        try:
            await bot.tree.sync()
            cmds = bot.tree.get_commands()
            names = ", ".join(c.name for c in cmds) if cmds else "<none>"
            logging.getLogger(__name__).warning(
                f"Global slash sync complete; commands: {names}")
        except Exception as e:
            logging.getLogger(__name__).warning(f"Slash sync error: {e}")

    try:
        bot.loop.create_task(_sync_after_ready())
    except Exception:
        pass
