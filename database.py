import logging
import os
import sqlite3
import threading
import json
import base64
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Generator, Optional, Tuple

import base58
from solders.keypair import Keypair
from solders.pubkey import Pubkey
from solana.rpc.async_api import AsyncClient

# -----------------------------------------------------------------------------
# Configuration
# -----------------------------------------------------------------------------
DB_PATH: str = os.getenv("QUANTA_DB_PATH", "quanta.db")


# Build RPC URL with priority: Syndica > Helius > Custom > Default
def _get_primary_rpc_url() -> str:
    syndica_key = os.getenv("SYNDICA_API_KEY")
    if syndica_key:
        return f"https://solana-mainnet.api.syndica.io/api-key/{syndica_key}"

    helius_key = os.getenv("HELIUS_API_KEY")
    if helius_key:
        return f"https://mainnet.helius-rpc.com/?api-key={helius_key}"

    return os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")


RPC_URL = _get_primary_rpc_url()
HOUSE_SECRET = os.getenv("SOLANA_SECRET_KEY")  # can be base58, base64, or JSON

_log = logging.getLogger("quanta.database")

# SQLite PRAGMAs for performance & safety
_PRAGMAS: Tuple[Tuple[str, Any], ...] = (
    ("journal_mode", "wal"),
    ("foreign_keys", 1),
    ("synchronous", 1),
    ("cache_size", 8192),
    ("busy_timeout", 5000),
)

# -----------------------------------------------------------------------------
# Load house wallet key (supports base58, JSON, base64 seed)
# -----------------------------------------------------------------------------
if not HOUSE_SECRET:
    raise SystemExit("❌ Missing SOLANA_SECRET_KEY in env")

_house: Optional[Keypair] = None

# Try base58 full 64-byte keypair
try:
    _house = Keypair.from_base58_string(HOUSE_SECRET)
    _log.info("Loaded house wallet from base58 string")
except Exception:
    pass

# Try JSON array (Solana CLI id.json)
if _house is None:
    try:
        raw_64 = bytes(json.loads(HOUSE_SECRET))
        if len(raw_64) == 64:
            _house = Keypair.from_bytes(raw_64)
            _log.info("Loaded house wallet from JSON array")
    except Exception:
        pass

# Try base64 32-byte seed
if _house is None:
    try:
        seed32 = base64.b64decode(HOUSE_SECRET)
        if len(seed32) == 32:
            _house = Keypair.from_seed(seed32)
            _log.info("Loaded house wallet from base64 32-byte seed")
    except Exception:
        pass

if _house is None:
    raise SystemExit(
        "❌ Failed to parse SOLANA_SECRET_KEY in any supported format")

_log.info("House wallet public key: %s", _house.pubkey())

# -----------------------------------------------------------------------------
# SQLite globals
# -----------------------------------------------------------------------------
_lock = threading.Lock()
_conn: Optional[sqlite3.Connection] = None

# Ensure forward availability of optional initializer to avoid NameError during early get_conn
try:
    _init_loans_table  # type: ignore[name-defined]
except Exception:

    def _init_loans_table(
        conn: sqlite3.Connection
    ) -> None:  # fallback no-op; real def appears later
        try:
            conn.execute("""CREATE TABLE IF NOT EXISTS loans(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                unique_id TEXT UNIQUE NOT NULL,
                user_id INTEGER NOT NULL,
                principal_qc REAL NOT NULL,
                duration_sec INTEGER NOT NULL,
                due_date INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at INTEGER NOT NULL,
                approved_by INTEGER,
                withdraw_during_loan INTEGER NOT NULL DEFAULT 0
            )""")
        except Exception:
            pass


# Fallback ensure for battle schema to prevent NameError on early calls
try:
    _ensure_battle_schema  # type: ignore[name-defined]
except Exception:

    def _ensure_battle_schema(conn: sqlite3.Connection) -> None:
        try:
            conn.executescript("""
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
            );
            CREATE TABLE IF NOT EXISTS battle_participants(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                battle_id INTEGER,
                user_id INTEGER,
                joined_at INTEGER,
                UNIQUE(battle_id,user_id)
            );
            """)
        except Exception:
            pass


def _column_exists(conn: sqlite3.Connection, table: str, column: str) -> bool:
    """Check if a column exists in a table."""
    row = conn.execute(
        f"SELECT 1 FROM pragma_table_info('{table}') WHERE name=?",
        (column, ),
    ).fetchone()
    return row is not None


def _ensure_columns(conn: sqlite3.Connection) -> None:
    if not _column_exists(conn, "users", "sol_address"):
        conn.execute("ALTER TABLE users ADD COLUMN sol_address TEXT")
        _log.info("Added missing column: sol_address")
    if not _column_exists(conn, "users", "sol_balance"):
        conn.execute(
            "ALTER TABLE users ADD COLUMN sol_balance REAL NOT NULL DEFAULT 0")
        _log.info("Added missing column: sol_balance")
    # New: per-user preference for ephemeral balance display
    if not _column_exists(conn, "users", "balance_ephemeral"):
        conn.execute(
            "ALTER TABLE users ADD COLUMN balance_ephemeral INTEGER NOT NULL DEFAULT 0"
        )
        _log.info("Added missing column: balance_ephemeral")
    # 2FA columns (for withdraw safety)
    if not _column_exists(conn, "users", "twofa_enabled"):
        conn.execute(
            "ALTER TABLE users ADD COLUMN twofa_enabled INTEGER NOT NULL DEFAULT 0"
        )
        _log.info("Added missing column: twofa_enabled")
    if not _column_exists(conn, "users", "twofa_active_secret"):
        conn.execute("ALTER TABLE users ADD COLUMN twofa_active_secret TEXT")
        _log.info("Added missing column: twofa_active_secret")
    if not _column_exists(conn, "users", "twofa_staged_secret"):
        conn.execute("ALTER TABLE users ADD COLUMN twofa_staged_secret TEXT")
        _log.info("Added missing column: twofa_staged_secret")
    if not _column_exists(conn, "users", "twofa_recent_counters"):
        conn.execute("ALTER TABLE users ADD COLUMN twofa_recent_counters TEXT")
        _log.info("Added missing column: twofa_recent_counters")
    if not _column_exists(conn, "users", "twofa_last_disable_ts"):
        conn.execute("ALTER TABLE users ADD COLUMN twofa_last_disable_ts REAL")
        _log.info("Added missing column: twofa_last_disable_ts")
    if not _column_exists(conn, "users", "last_deposit_signature"):
        conn.execute(
            "ALTER TABLE users ADD COLUMN last_deposit_signature TEXT")
        _log.info("Added missing column: last_deposit_signature")
    if not _column_exists(conn, "users", "last_deposit_at"):
        conn.execute("ALTER TABLE users ADD COLUMN last_deposit_at TEXT")
        _log.info("Added missing column: last_deposit_at")
    if not _column_exists(conn, "users", "total_sol_deposited"):
        conn.execute(
            "ALTER TABLE users ADD COLUMN total_sol_deposited REAL NOT NULL DEFAULT 0"
        )
        _log.info("Added missing column: total_sol_deposited")
    # Special title and fun stats columns
    if not _column_exists(conn, "users", "special_title"):
        conn.execute("ALTER TABLE users ADD COLUMN special_title TEXT")
        _log.info("Added missing column: special_title")
    if not _column_exists(conn, "users", "fun_usage"):
        conn.execute("ALTER TABLE users ADD COLUMN fun_usage TEXT")
        _log.info("Added missing column: fun_usage")
    # Manual badges (JSON list of badge keys)
    if not _column_exists(conn, "users", "manual_badges"):
        conn.execute("ALTER TABLE users ADD COLUMN manual_badges TEXT")
        _log.info("Added missing column: manual_badges")

    # Litecoin support columns
    if not _column_exists(conn, "users", "lc_balance"):
        conn.execute(
            "ALTER TABLE users ADD COLUMN lc_balance REAL NOT NULL DEFAULT 0"
        )
        _log.info("Added missing column: lc_balance")
    if not _column_exists(conn, "users", "ltc_address"):
        conn.execute("ALTER TABLE users ADD COLUMN ltc_address TEXT")
        _log.info("Added missing column: ltc_address")
    if not _column_exists(conn, "users", "ltc_private_key"):
        conn.execute("ALTER TABLE users ADD COLUMN ltc_private_key TEXT")
        _log.info("Added missing column: ltc_private_key")
    if not _column_exists(conn, "users", "ltc_balance"):
        conn.execute(
            "ALTER TABLE users ADD COLUMN ltc_balance REAL NOT NULL DEFAULT 0"
        )
        _log.info("Added missing column: ltc_balance")
    if not _column_exists(conn, "users", "total_ltc_deposited"):
        conn.execute(
            "ALTER TABLE users ADD COLUMN total_ltc_deposited REAL NOT NULL DEFAULT 0"
        )
        _log.info("Added missing column: total_ltc_deposited")
    if not _column_exists(conn, "users", "last_ltc_deposit_txid"):
        conn.execute("ALTER TABLE users ADD COLUMN last_ltc_deposit_txid TEXT")
        _log.info("Added missing column: last_ltc_deposit_txid")
    if not _column_exists(conn, "users", "last_ltc_deposit_at"):
        conn.execute("ALTER TABLE users ADD COLUMN last_ltc_deposit_at TEXT")
        _log.info("Added missing column: last_ltc_deposit_at")
    if not _column_exists(conn, "users", "total_lc_wagered"):
        conn.execute(
            "ALTER TABLE users ADD COLUMN total_lc_wagered REAL NOT NULL DEFAULT 0"
        )
        _log.info("Added missing column: total_lc_wagered")
    if not _column_exists(conn, "users", "total_lc_withdraw"):
        conn.execute(
            "ALTER TABLE users ADD COLUMN total_lc_withdraw REAL NOT NULL DEFAULT 0"
        )
        _log.info("Added missing column: total_lc_withdraw")


# --- Reminders schema ---------------------------------------------------------
def _init_reminders_table(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS reminders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            remind_at INTEGER NOT NULL,
            text TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            sent_at INTEGER
        )
        """)


def _init_schema(conn: sqlite3.Connection) -> None:
    """Create base schema for a new DB."""
    conn.executescript("""
    BEGIN;
    CREATE TABLE IF NOT EXISTS users (
        user_id         INTEGER PRIMARY KEY,
        balance         REAL    NOT NULL DEFAULT 0,
        total_wagered   REAL    NOT NULL DEFAULT 0,
        net_profit_loss REAL    NOT NULL DEFAULT 0,
        total_depo      REAL    NOT NULL DEFAULT 0,
        total_withdraw  REAL    NOT NULL DEFAULT 0,
        sol_address     TEXT,
        sol_balance     REAL    NOT NULL DEFAULT 0,
        lc_balance      REAL    NOT NULL DEFAULT 0,
        ltc_address     TEXT,
        ltc_private_key TEXT,
        ltc_balance     REAL    NOT NULL DEFAULT 0,
        total_ltc_deposited REAL NOT NULL DEFAULT 0,
        last_ltc_deposit_txid TEXT,
        last_ltc_deposit_at TEXT,
        total_lc_wagered REAL NOT NULL DEFAULT 0,
        total_lc_withdraw REAL NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS meta (
        key   TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS processed_ltc_deposits (
        txid TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL,
        amount_ltc REAL NOT NULL,
        amount_lc REAL NOT NULL,
        processed_at INTEGER NOT NULL
    );
    INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', 1);
    COMMIT;
    """)


def get_conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:

        def _open_and_init() -> None:
            global _conn
            first_local = not Path(DB_PATH).exists()
            _conn = sqlite3.connect(DB_PATH,
                                    isolation_level=None,
                                    check_same_thread=False)
            _conn.row_factory = sqlite3.Row
            for pragma, val in _PRAGMAS:
                _conn.execute(f"PRAGMA {pragma} = {val}")
            if first_local:
                _init_schema(_conn)
            _ensure_columns(_conn)
            _init_rewards_table(_conn)
            _init_loans_table(_conn)
            _ensure_battle_schema(_conn)
            _init_reminders_table(_conn)
            # Initialize rigging schema; defer silently if not yet defined during import
            try:
                _rigging_init_schema()
            except Exception as e:
                _log.warning(f"[RIGGING] Schema init deferred: {e}")
            airdrop_init_schema()
            _ensure_guild_access_schema()
            _withdraw_init_schema()
            ensure_lottery_tables()
            # Detective tables lazy-init via cog as well, but safe to call here if available
            try:
                from cogs.detective import detective_init_schema  # type: ignore
                detective_init_schema()
            except Exception:
                pass

        try:
            _open_and_init()
        except sqlite3.DatabaseError as db_err:
            # Attempt automatic recovery if disk image is malformed
            msg = str(db_err).lower()
            if "malformed" in msg or "file is not a database" in msg:
                _log.error("SQLite corruption detected: %s", db_err)
                try:
                    _attempt_db_recovery()
                except Exception as rec_err:
                    _log.error("DB recovery failed: %s", rec_err)
                    raise
                # retry once after recovery
                _open_and_init()
            else:
                raise
        _log.info("SQLite ready: %s", DB_PATH)
    return _conn


def _attempt_db_recovery() -> None:
    """Try to restore a corrupted SQLite DB from a backup or create fresh.
    - Moves current DB to DB_PATH.corrupt.<ts>
    - Restores from quanta.db.backup or latest quanta.db.pre_rollback.* if present
    - Removes -wal/-shm sidecars
    """
    import shutil, time, glob
    ts = int(time.time())
    dbp = Path(DB_PATH)
    try:
        if dbp.exists():
            corrupt_path = dbp.with_name(dbp.name + f".corrupt.{ts}")
            shutil.move(str(dbp), str(corrupt_path))
            _log.warning("Moved corrupt DB to %s", corrupt_path)
    except Exception as e:
        _log.warning("Failed to move corrupt DB: %s", e)

    # Clean sidecar files
    for side in [f"{DB_PATH}-wal", f"{DB_PATH}-shm"]:
        try:
            Path(side).unlink(missing_ok=True)
        except Exception:
            pass

    # Try restore candidates
    candidates: list[str] = []
    try:
        if Path("quanta.db.backup").exists():
            candidates.append("quanta.db.backup")
    except Exception:
        pass
    try:
        prelist = sorted(glob.glob("quanta.db.pre_rollback.*"), reverse=True)
        candidates.extend(prelist)
    except Exception:
        pass

    for cand in candidates:
        try:
            shutil.copy2(cand, DB_PATH)
            _log.warning("Restored DB from backup candidate: %s", cand)
            return
        except Exception as e:
            _log.warning("Restore attempt from %s failed: %s", cand, e)

    # No backup available — create a fresh DB file
    try:
        Path(DB_PATH).unlink(missing_ok=True)
    except Exception:
        pass
    _log.warning("No valid backup found; starting with a fresh database.")


@contextmanager
def _transaction() -> Generator[sqlite3.Cursor, None, None]:
    """Thread-safe transaction block."""
    conn = get_conn()
    with _lock:
        conn.execute("BEGIN IMMEDIATE")
    try:
        cur = conn.cursor()
        yield cur
        conn.commit()
    except Exception:
        conn.rollback()
        _log.exception("Transaction rolled back!")
        raise


# =============================================================================
# USER API
# =============================================================================


def create_user(user_id: int) -> None:
    with _transaction() as cur:
        cur.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)",
                    (user_id, ))


def fetch_user(user_id: int) -> Dict[str, Any]:
    create_user(user_id)
    row = get_conn().execute("SELECT * FROM users WHERE user_id=?",
                             (user_id, )).fetchone()
    data = dict(row) if row else {}

    # Ensure defaults so old DBs without migration don't cause KeyError
    data.setdefault("sol_address", None)
    data.setdefault("sol_balance", 0.0)

    # 2FA defaults
    data.setdefault("twofa_enabled", 0)
    data.setdefault("twofa_active_secret", None)
    data.setdefault("twofa_staged_secret", None)
    data.setdefault("twofa_recent_counters", None)
    data.setdefault("twofa_last_disable_ts", None)

    # 🆕 Deposit tracking defaults
    data.setdefault("last_deposit_signature", None)
    data.setdefault("last_deposit_at", None)
    data.setdefault("total_sol_deposited", 0.0)

    # 🆕 Balance visibility preference default
    data.setdefault("balance_ephemeral", 0)
    # Title and fun counters defaults
    data.setdefault("special_title", None)
    data.setdefault("fun_usage", None)
    data.setdefault("manual_badges", None)

    # Litecoin defaults
    data.setdefault("lc_balance", 0.0)
    data.setdefault("ltc_address", None)
    data.setdefault("ltc_private_key", None)
    data.setdefault("ltc_balance", 0.0)
    data.setdefault("total_ltc_deposited", 0.0)
    data.setdefault("last_ltc_deposit_txid", None)
    data.setdefault("last_ltc_deposit_at", None)
    data.setdefault("total_lc_wagered", 0.0)
    data.setdefault("total_lc_withdraw", 0.0)

    return data


def update_balance(user_id: int, delta: float) -> None:
    if delta == 0:
        return
    with _transaction() as cur:
        cur.execute("UPDATE users SET balance = balance + ? WHERE user_id = ?",
                    (delta, user_id))


def update_stats(user_id: int, **fields: float) -> None:
    if not fields:
        return
    assigns = ", ".join(f"{k} = {k} + ?" for k in fields)
    params = list(fields.values()) + [user_id]
    with _transaction() as cur:
        cur.execute(f"UPDATE users SET {assigns} WHERE user_id = ?", params)


def tip_coins(sender: int, recipient: int, amount: float) -> bool:
    if amount <= 0 or sender == recipient:
        return False
    ok = False
    with _transaction() as cur:
        # ensure both users exist (fix: create recipient if new)
        cur.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)",
                    (int(sender), ))
        cur.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)",
                    (int(recipient), ))

        # check sender balance
        cur.execute("SELECT balance FROM users WHERE user_id=?",
                    (int(sender), ))
        row = cur.fetchone()
        bal = float(
            row["balance"] if hasattr(row, "keys") else row[0]) if row else 0.0
        if bal < amount:
            ok = False
        else:
            # move funds
            cur.execute(
                "UPDATE users SET balance = balance - ? WHERE user_id = ?",
                (float(amount), int(sender)))
            cur.execute(
                "UPDATE users SET balance = balance + ? WHERE user_id = ?",
                (float(amount), int(recipient)))
            ok = True

    if ok:
        # Log the transactions post-commit
        try:
            log_transaction(
                user_id=int(sender),
                transaction_type="tip_sent",
                amount_qc=-float(amount),
                recipient_id=int(recipient),
            )
            log_transaction(
                user_id=int(recipient),
                transaction_type="tip_received",
                amount_qc=float(amount),
                sender_id=int(sender),
            )
        except Exception:
            pass
    return ok


def update_lc_balance(user_id: int, delta: float) -> None:
    """Update a user's LC balance."""
    with _transaction() as cur:
        cur.execute(
            "UPDATE users SET lc_balance = lc_balance + ? WHERE user_id = ?",
            (delta, user_id))


def deposit_lc(user_id: int, amount: float) -> bool:
    """Deposit LC to a user's account."""
    if amount <= 0:
        return False
    with _transaction() as cur:
        cur.execute(
            """
            UPDATE users
            SET lc_balance = lc_balance + ?
            WHERE user_id = ?
        """, (amount, user_id))

    # Log the transaction
    try:
        log_transaction(
            user_id=user_id,
            transaction_type="deposit_lc",
            amount_qc=0,
            amount_sol=0,
            amount_lc=amount,
            amount_ltc=amount / 1000.0  # Approximate, will be updated with real conversion
        )
    except Exception:
        pass
    return True


def withdraw_lc(user_id: int, amount: float) -> bool:
    """Withdraw LC from a user's account."""
    if amount <= 0:
        return False
    with _transaction() as cur:
        cur.execute("SELECT lc_balance FROM users WHERE user_id=?", (user_id, ))
        result = cur.fetchone()
        if not result:
            return False
        bal = result["lc_balance"]
        if bal < amount:
            return False
        cur.execute(
            """
            UPDATE users
            SET lc_balance = lc_balance - ?,
                total_lc_withdraw = total_lc_withdraw + ?
            WHERE user_id = ?
        """, (amount, amount, user_id))

    # Log the transaction
    try:
        log_transaction(
            user_id=user_id,
            transaction_type="withdraw_lc",
            amount_qc=0,
            amount_sol=0,
            amount_lc=amount,
            amount_ltc=amount / 1000.0  # Approximate
        )
    except Exception:
        pass
    return True


def update_lc_stats(user_id: int, **fields: float) -> None:
    """Update LC-related stats for a user."""
    if not fields:
        return
    assigns = ", ".join(f"{k} = {k} + ?" for k in fields)
    params = list(fields.values()) + [user_id]
    with _transaction() as cur:
        cur.execute(f"UPDATE users SET {assigns} WHERE user_id = ?", params)


def get_user_balance_by_currency(user_id: int, currency: str) -> float:
    """Get user balance for a specific currency."""
    user = fetch_user(user_id)
    currency = currency.lower()

    if currency == "qc":
        return user.get("balance", 0.0)
    elif currency == "lc":
        return user.get("lc_balance", 0.0)
    elif currency == "sol":
        return user.get("sol_balance", 0.0)
    elif currency == "ltc":
        return user.get("ltc_balance", 0.0)
    else:
        return 0.0


def update_balance_by_currency(user_id: int, currency: str, delta: float) -> bool:
    """Update user balance for a specific currency."""
    if delta == 0:
        return True

    currency = currency.lower()

    with _transaction() as cur:
        if currency == "qc":
            cur.execute("UPDATE users SET balance = balance + ? WHERE user_id = ?", (delta, user_id))
        elif currency == "lc":
            cur.execute("UPDATE users SET lc_balance = lc_balance + ? WHERE user_id = ?", (delta, user_id))
        elif currency == "sol":
            cur.execute("UPDATE users SET sol_balance = sol_balance + ? WHERE user_id = ?", (delta, user_id))
        elif currency == "ltc":
            cur.execute("UPDATE users SET ltc_balance = ltc_balance + ? WHERE user_id = ?", (delta, user_id))
        else:
            return False

    return True


def check_balance_by_currency(user_id: int, currency: str, amount: float) -> bool:
    """Check if user has sufficient balance for a specific currency."""
    balance = get_user_balance_by_currency(user_id, currency)
    return balance >= amount


def deposit(user_id: int, amount: float) -> bool:
    if amount <= 0:
        return False
    with _transaction() as cur:
        cur.execute(
            """
            UPDATE users
            SET balance = balance + ?,
                total_depo = total_depo + ?
            WHERE user_id = ?
        """, (amount, amount, user_id))

    # Log the transaction
    log_transaction(
        user_id=user_id,
        transaction_type="deposit",
        amount_qc=amount,
        amount_sol=amount / 1000.0  # FIXED: 1 QC = 0.001 SOL (consistent with main conversion)
    )
    return True


def withdraw(user_id: int, amount: float) -> bool:
    if amount <= 0:
        return False
    with _transaction() as cur:
        cur.execute("SELECT balance FROM users WHERE user_id=?", (user_id, ))
        result = cur.fetchone()
        if not result:  # FIXED: Handle case where user doesn't exist
            return False
        bal = result["balance"]
        if bal < amount:
            return False
        cur.execute(
            """
            UPDATE users
            SET balance = balance - ?,
                total_withdraw = total_withdraw + ?
            WHERE user_id = ?
        """, (amount, amount, user_id))

    # Log the transaction
    log_transaction(
        user_id=user_id,
        transaction_type="withdraw",
        amount_qc=amount,
        amount_sol=amount / 1000.0  # FIXED: 1 QC = 0.001 SOL (consistent with main conversion)
    )
    return True


def record_user_deposit(user_id: int, lamports: int, signature: str,
                        iso_time: str) -> None:
    sol_amount = lamports / 1_000_000_000
    with _transaction() as cur:
        cur.execute(
            """
            UPDATE users
            SET total_sol_deposited = total_sol_deposited + ?,
                last_deposit_signature = ?,
                last_deposit_at = ?
            WHERE user_id = ?
            """, (sol_amount, signature, iso_time, user_id))


# -----------------------------------------------------------------------------
# DEBUG CLI
# -----------------------------------------------------------------------------
if __name__ == "__main__":
    import argparse, pprint

    parser = argparse.ArgumentParser(
        description="Simple DB CLI for Quanta Coin")
    parser.add_argument("command",
                        choices=["get", "deposit", "withdraw", "tip"])
    parser.add_argument("args", nargs="+", help="Arguments for the command")
    ns = parser.parse_args()

    if ns.command == "get":
        uid = int(ns.args[0])
        pprint.pprint(fetch_user(uid))
    elif ns.command == "deposit":
        uid, amt = map(float, ns.args)
        deposit(int(uid), amt)
        print("Deposited.")
    elif ns.command == "withdraw":
        uid, amt = map(float, ns.args)
        withdraw(int(uid), amt)
        print("Withdrew.")
    elif ns.command == "tip":
        sender, dest, amt = map(float, ns.args)
        ok = tip_coins(int(sender), int(dest), amt)
        print("OK" if ok else "Failed")

from datetime import datetime


# --- Rewards schema/init ---
def _init_rewards_table(conn: sqlite3.Connection) -> None:
    """Create the user_rewards table if not exists."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_rewards (
            user_id INTEGER PRIMARY KEY,
            last_reward TEXT
        )
    """)


# --- Rewards helpers ---
def can_claim_reward(user_id: int) -> bool:
    """Return True if the user can claim today's reward."""
    _init_rewards_table(get_conn())
    today = datetime.utcnow().date().isoformat()
    row = get_conn().execute(
        "SELECT last_reward FROM user_rewards WHERE user_id=?",
        (user_id, )).fetchone()
    if row is None:
        return True
    return row["last_reward"] != today


def record_reward_claim(user_id: int) -> None:
    """Record that the user claimed today's reward."""
    _init_rewards_table(get_conn())
    today = datetime.utcnow().date().isoformat()
    with _transaction() as cur:
        cur.execute(
            "INSERT OR REPLACE INTO user_rewards (user_id, last_reward) VALUES (?, ?)",
            (user_id, today))


# --- Optional: expose a helper to ensure lottery tables from DB module ---
def ensure_lottery_tables():
    conn = get_conn()
    with conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS lottery (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                status TEXT NOT NULL,
                entry_cost REAL NOT NULL,
                pot REAL NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                ends_at INTEGER NOT NULL,
                winner_id INTEGER,
                channel_id INTEGER
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS lottery_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                lottery_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                FOREIGN KEY(lottery_id) REFERENCES lottery(id)
            )
        """)


def record_transaction(user_id: int,
                       type_: str,
                       category: str,
                       amount: float,
                       description: str = "") -> None:
    try:
        log_transaction(
            user_id=user_id,
            transaction_type=type_,
            amount_qc=float(amount),
            game_name=category,
            game_details={"description": description} if description else None,
        )
    except Exception:
        # Keep backward-compat behavior as best effort
        pass


# ===== Airdrop DB schema and helpers =====
# Requirements:
# - get_conn() -> sqlite3.Connection
# - _transaction() context manager
# These should already exist in your database layer.

import time
from typing import Optional, List, Dict, Any


def airdrop_init_schema():
    """
    Initialize or upgrade the airdrop schema.
    Adds guild_id and scope if missing (migration-safe).
    """
    conn = get_conn()
    with _transaction() as cur:
        # Core tables
        cur.execute("""
        CREATE TABLE IF NOT EXISTS airdrop (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            unique_id TEXT NOT NULL UNIQUE,       -- human-friendly ID
            status TEXT NOT NULL,                 -- 'open','settled','cancelled'
            amount_qc REAL NOT NULL,              -- total QC reserved
            created_at INTEGER NOT NULL,          -- epoch seconds
            ends_at INTEGER NOT NULL,             -- epoch seconds
            created_by INTEGER NOT NULL,          -- user_id
            channel_id INTEGER,                   -- origin channel
            guild_id INTEGER,                     -- origin guild (for local scope)
            scope TEXT NOT NULL DEFAULT 'local',  -- 'local' or 'public'
            note TEXT                             -- optional metadata
        )
        """)
        cur.execute("""
        CREATE TABLE IF NOT EXISTS airdrop_claims (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            airdrop_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            joined_at INTEGER NOT NULL,
            UNIQUE(airdrop_id, user_id),
            FOREIGN KEY(airdrop_id) REFERENCES airdrop(id) ON DELETE CASCADE
        )
        """)

        # Migration: ensure guild_id and scope exist
        try:
            cols = {
                r[1]
                for r in conn.execute("PRAGMA table_info(airdrop)").fetchall()
            }
            if "guild_id" not in cols:
                cur.execute("ALTER TABLE airdrop ADD COLUMN guild_id INTEGER")
            if "scope" not in cols:
                cur.execute(
                    "ALTER TABLE airdrop ADD COLUMN scope TEXT NOT NULL DEFAULT 'local'"
                )
        except Exception:
            # If PRAGMA fails for any reason, we skip; table definition above covers new installs.
            pass


def airdrop_create(
    unique_id: str,
    amount_qc: float,
    duration_seconds: int,
    created_by: int,
    channel_id: Optional[int],
    guild_id: Optional[int],
    scope: str = "local",
    note: str = "",
) -> int:
    """
    Create a new airdrop record (status='open').
    Returns the inserted row id (PK).
    """
    now = int(time.time())
    ends = now + int(duration_seconds)
    with _transaction() as cur:
        cur.execute(
            """
            INSERT INTO airdrop (unique_id, status, amount_qc, created_at, ends_at, created_by, channel_id, guild_id, scope, note)
            VALUES (?,?,?,?,?,?,?,?,?,?)
        """, (
                unique_id,
                "open",
                float(amount_qc),
                now,
                ends,
                int(created_by),
                channel_id,
                guild_id,
                scope,
                note,
            ))
        return cur.lastrowid


def airdrop_get_by_unique(unique_id: str) -> Optional[Dict[str, Any]]:
    """
    Fetch an airdrop by its human-friendly unique ID.
    """
    row = get_conn().execute("SELECT * FROM airdrop WHERE unique_id=?",
                             (unique_id, )).fetchone()
    return dict(row) if row else None


def airdrop_get_by_id(airdrop_pk: int) -> Optional[Dict[str, Any]]:
    """
    Fetch an airdrop by primary key (internal ID).
    """
    row = get_conn().execute("SELECT * FROM airdrop WHERE id=?",
                             (airdrop_pk, )).fetchone()
    return dict(row) if row else None


def airdrop_list_open(limit: int = 100) -> List[Dict[str, Any]]:
    """
    List up to 'limit' open airdrops ordered by soonest ending.
    """
    rows = get_conn().execute(
        "SELECT * FROM airdrop WHERE status='open' ORDER BY ends_at ASC LIMIT ?",
        (int(limit), ),
    ).fetchall()
    return [dict(r) for r in rows] if rows else []


def airdrop_recent(limit: int = 10) -> List[Dict[str, Any]]:
    """
    List recent airdrops (any status), newest first.
    """
    rows = get_conn().execute(
        "SELECT * FROM airdrop ORDER BY id DESC LIMIT ?",
        (int(limit), ),
    ).fetchall()
    return [dict(r) for r in rows] if rows else []


def airdrop_add_claim(airdrop_pk: int, user_id: int) -> None:
    """
    Register a user for an airdrop (idempotent).
    """
    now = int(time.time())
    with _transaction() as cur:
        cur.execute(
            """
            INSERT OR IGNORE INTO airdrop_claims (airdrop_id, user_id, joined_at)
            VALUES (?,?,?)
        """, (airdrop_pk, int(user_id), now))


def airdrop_fetch_claimants(airdrop_pk: int) -> List[int]:
    """
    Get a list of user IDs who joined an airdrop.
    """
    rows = get_conn().execute(
        "SELECT user_id FROM airdrop_claims WHERE airdrop_id=?",
        (airdrop_pk, ),
    ).fetchall()
    return [int(r["user_id"] if hasattr(r, "keys") else r[0]) for r in rows]


def airdrop_mark_settled(airdrop_pk: int) -> None:
    """
    Mark an airdrop as settled (distribution completed).
    """
    with _transaction() as cur:
        cur.execute(
            "UPDATE airdrop SET status='settled' WHERE id=?",
            (airdrop_pk, ),
        )


def airdrop_cancel(airdrop_pk: int) -> None:
    """
    Mark an airdrop as cancelled (funds should be refunded by caller).
    """
    with _transaction() as cur:
        cur.execute(
            "UPDATE airdrop SET status='cancelled' WHERE id=?",
            (airdrop_pk, ),
        )


def db_create_battle(channel_id, host_id, pot_qc, ratio, max_players,
                     duration):
    now = int(time.time())
    ends = now + duration
    with _transaction() as cur:
        cur.execute(
            """INSERT INTO battles(channel_id,host_id,pot_qc,ratio,max_players,created_at,ends_at,status)
                      VALUES(?,?,?,?,?,?,?,?)""",
            (channel_id, host_id, pot_qc, ratio, max_players, now, ends,
             "open"))
        return cur.lastrowid


def db_add_participant(battle_id, user_id):
    with _transaction() as cur:
        cur.execute(
            """INSERT OR IGNORE INTO battle_participants(battle_id,user_id,joined_at)
                      VALUES(?,?,?)""", (battle_id, user_id, int(time.time())))


def db_update_battle_status(bid, status, winner_id=None):
    with _transaction() as cur:
        cur.execute("UPDATE battles SET status=?, winner_id=? WHERE id=?",
                    (status, winner_id, bid))


def db_get_battle(bid):
    return get_conn().execute("SELECT * FROM battles WHERE id=?",
                              (bid, )).fetchone()


def db_list_participants(bid):
    return [
        r["user_id"] for r in get_conn().execute(
            "SELECT user_id FROM battle_participants WHERE battle_id=?", (
                bid, ))
    ]


def db_list_open():
    return get_conn().execute(
        "SELECT * FROM battles WHERE status='open' ORDER BY id DESC").fetchall(
        )


def db_list_recent(limit=5):
    return get_conn().execute("SELECT * FROM battles ORDER BY id DESC LIMIT ?",
                              (limit, )).fetchall()


# database.py — Guild paywall utilities for "pay once per server"

import time
import sqlite3
from typing import Optional

# These should already exist in your project:
# from your_db_module import get_conn, _transaction


def _ensure_guild_access_schema():
    """
    Create tables to track guild activation and grandfathered servers (joined before paywall).
    - guild_access: records paid/bypassed status
    - guild_grandfathered: one-time list of servers that were already in before feature launch
    """
    conn = get_conn()
    with _transaction() as cur:
        cur.execute("""
        CREATE TABLE IF NOT EXISTS guild_access (
            guild_id INTEGER PRIMARY KEY,
            status TEXT NOT NULL,         -- 'paid', 'bypass'
            paid_by INTEGER,              -- user id who paid or set bypass (for audit)
            amount_qc REAL NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL
        )
        """)
        cur.execute("""
        CREATE TABLE IF NOT EXISTS guild_grandfathered (
            guild_id INTEGER PRIMARY KEY,
            noted_at INTEGER NOT NULL
        )
        """)


def guild_mark_grandfathered(guild_id: int):
    """
    Mark guild as grandfathered (free forever, no paywall), used exactly once
    at feature-activation time when the bot starts, to capture already-joined servers.
    """
    _ensure_guild_access_schema()
    with _transaction() as cur:
        cur.execute(
            "INSERT OR IGNORE INTO guild_grandfathered (guild_id, noted_at) VALUES (?, ?)",
            (int(guild_id), int(time.time())))


def guild_is_grandfathered(guild_id: int) -> bool:
    _ensure_guild_access_schema()
    conn = get_conn()
    row = conn.execute("SELECT 1 FROM guild_grandfathered WHERE guild_id=?",
                       (int(guild_id), )).fetchone()
    return bool(row)


def guild_is_paid(guild_id: int) -> bool:
    """
    True if guild has status 'paid' or 'bypass'.
    """
    _ensure_guild_access_schema()
    conn = get_conn()
    row = conn.execute("SELECT status FROM guild_access WHERE guild_id=?",
                       (int(guild_id), )).fetchone()
    if not row:
        return False
    status = str(row["status"]) if hasattr(row, "keys") else str(row[0])
    return status in ("paid", "bypass")


def guild_mark_paid(guild_id: int, user_id: int, amount_qc: float):
    _ensure_guild_access_schema()
    with _transaction() as cur:
        cur.execute(
            "INSERT OR REPLACE INTO guild_access (guild_id, status, paid_by, amount_qc, created_at) VALUES (?, 'paid', ?, ?, ?)",
            (int(guild_id), int(user_id), float(amount_qc), int(time.time())))


def guild_mark_bypass(guild_id: int, by_user_id: int):
    _ensure_guild_access_schema()
    with _transaction() as cur:
        cur.execute(
            "INSERT OR REPLACE INTO guild_access (guild_id, status, paid_by, amount_qc, created_at) VALUES (?, 'bypass', ?, 0, ?)",
            (int(guild_id), int(by_user_id), int(time.time())))


def guild_access_status(guild_id: int) -> Optional[dict]:
    """
    Return status dict or None.
    """
    _ensure_guild_access_schema()
    conn = get_conn()
    row = conn.execute(
        "SELECT guild_id, status, paid_by, amount_qc, created_at FROM guild_access WHERE guild_id=?",
        (int(guild_id), )).fetchone()
    if not row:
        return None
    d = dict(row) if hasattr(row, "keys") else {
        "guild_id": row[0],
        "status": row[1],
        "paid_by": row[2],
        "amount_qc": row[3],
        "created_at": row[4],
    }
    return d


# ================= Reminders API =================
def reminders_add(user_id: int, remind_at_epoch: int, text: str) -> int:
    import time
    with _transaction() as cur:
        cur.execute(
            """
            INSERT INTO reminders(user_id, remind_at, text, created_at)
            VALUES(?,?,?,?)
            """,
            (int(user_id), int(remind_at_epoch), str(text), int(time.time())),
        )
        return cur.lastrowid


def reminders_due(now_epoch: int) -> list[dict]:
    rows = get_conn().execute(
        "SELECT id, user_id, remind_at, text FROM reminders WHERE sent_at IS NULL AND remind_at <= ? ORDER BY remind_at ASC",
        (int(now_epoch), ),
    ).fetchall()
    return [dict(r) for r in rows] if rows else []


def reminders_mark_sent(reminder_id: int) -> None:
    import time
    with _transaction() as cur:
        cur.execute(
            "UPDATE reminders SET sent_at=? WHERE id=?",
            (int(time.time()), int(reminder_id)),
        )


# ===== Withdraw Book + Withdraw Logs (Schema + Helpers) =====


def _withdraw_init_schema():
    conn = get_conn()
    with _transaction() as cur:
        # Address book (nickname -> SOL address per user)
        cur.execute("""
        CREATE TABLE IF NOT EXISTS withdraw_book (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            nickname TEXT NOT NULL,
            sol_address TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            UNIQUE(user_id, nickname)
        )
        """)
        # Withdraw logs
        cur.execute("""
        CREATE TABLE IF NOT EXISTS withdrawals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            amount_qc REAL NOT NULL,
            amount_sol REAL NOT NULL,
            amount_usd REAL,
            dest_nickname TEXT,
            dest_address TEXT,
            status TEXT NOT NULL,       -- pending, confirmed, sent, failed, cancelled
            signature TEXT,
            error TEXT,
            fee_lamports INTEGER,
            net_lamports INTEGER,
            created_at INTEGER NOT NULL,
            confirmed_at INTEGER,
            sent_at INTEGER
        )
        """)
        # Transaction history table
        cur.execute("""
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            transaction_type TEXT NOT NULL,  -- deposit, withdraw, tip_sent, tip_received, game_wager, game_win, game_loss, airdrop, lottery, loan
            amount_qc REAL NOT NULL,
            amount_sol REAL,
            amount_usd REAL,
            amount_lc REAL,
            amount_ltc REAL,
            game_name TEXT,              -- for game transactions
            game_details TEXT,           -- JSON details like bet type, result, etc.
            recipient_id INTEGER,        -- for tips, transfers
            sender_id INTEGER,           -- for tips, transfers
            reference_id INTEGER,        -- withdrawal ID, game session ID, etc.
            created_at INTEGER NOT NULL,
            balance_after REAL NOT NULL
        )
        """)
        # Create index for faster queries
        cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_transactions_user_time 
        ON transactions(user_id, created_at DESC)
        """)
        cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_transactions_type 
        ON transactions(transaction_type)
        """)


# Call once at startup
try:
    _withdraw_init_schema()
except Exception as e:
    _log.warning(f"[WITHDRAW] Schema init deferred: {e}")

# =============================================================================
# TRANSACTION HISTORY API
# =============================================================================


def log_transaction(user_id: int,
                    transaction_type: str,
                    amount_qc: float,
                    amount_sol: float = None,
                    amount_usd: float = None,
                    amount_lc: float = None,
                    amount_ltc: float = None,
                    game_name: str = None,
                    game_details: dict = None,
                    recipient_id: int = None,
                    sender_id: int = None,
                    reference_id: int = None) -> int:
    """
    Log a transaction to the transaction history table.
    Returns the transaction ID.
    """
    import time
    import json

    # Get current balance after the transaction
    user = fetch_user(user_id)
    balance_after = user.get("balance", 0.0)
    lc_balance_after = user.get("lc_balance", 0.0)

    with _transaction() as cur:
        cur.execute(
            """
            INSERT INTO transactions (
                user_id, transaction_type, amount_qc, amount_sol, amount_usd, amount_lc, amount_ltc,
                game_name, game_details, recipient_id, sender_id, reference_id,
                created_at, balance_after
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (user_id, transaction_type,
              float(amount_qc), amount_sol, amount_usd, amount_lc, amount_ltc, game_name,
              json.dumps(game_details) if game_details else None, recipient_id,
              sender_id, reference_id, int(time.time()), balance_after))
        return cur.lastrowid


# ============================
# Rigging session tracking
# ============================


def rigging_init_schema() -> None:
    """Create table for per-user play sessions used for dynamic edge and streaks."""
    with _transaction() as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS rigging_sessions (
                user_id INTEGER PRIMARY KEY,
                session_started_at INTEGER NOT NULL,
                last_event_at INTEGER NOT NULL,
                games_played INTEGER NOT NULL DEFAULT 0,
                session_profit REAL NOT NULL DEFAULT 0,
                consecutive_wins INTEGER NOT NULL DEFAULT 0,
                consecutive_losses INTEGER NOT NULL DEFAULT 0,
                total_wins INTEGER NOT NULL DEFAULT 0,
                total_losses INTEGER NOT NULL DEFAULT 0
            )
            """)


def rigging_get_session(user_id: int) -> dict:
    """Return rigging session row; create default if missing."""
    import time
    now = int(time.time())
    try:
        row = get_conn().execute(
            "SELECT * FROM rigging_sessions WHERE user_id=?",
            (int(user_id), )).fetchone()
    except Exception:
        try:
            _rigging_init_schema()
        except Exception:
            pass
        row = get_conn().execute(
            "SELECT * FROM rigging_sessions WHERE user_id=?",
            (int(user_id), )).fetchone()
    if row:
        return dict(row)
    with _transaction() as cur:
        cur.execute(
            """
            INSERT OR IGNORE INTO rigging_sessions (
                user_id, session_started_at, last_event_at, games_played,
                session_profit, consecutive_wins, consecutive_losses, total_wins, total_losses
            ) VALUES (?, ?, ?, 0, 0, 0, 0, 0, 0)
            """,
            (int(user_id), now, now),
        )
    return {
        "user_id": int(user_id),
        "session_started_at": now,
        "last_event_at": now,
        "games_played": 0,
        "session_profit": 0.0,
        "consecutive_wins": 0,
        "consecutive_losses": 0,
        "total_wins": 0,
        "total_losses": 0,
    }


def rigging_reset_session(user_id: int, reason: str | None = None) -> None:
    import time
    now = int(time.time())
    with _transaction() as cur:
        cur.execute(
            """
            INSERT INTO rigging_sessions(user_id, session_started_at, last_event_at, games_played, session_profit, consecutive_wins, consecutive_losses, total_wins, total_losses)
            VALUES(?,?,?,?,?,?,?,?,?)
            ON CONFLICT(user_id) DO UPDATE SET
                session_started_at=excluded.session_started_at,
                last_event_at=excluded.last_event_at,
                games_played=0,
                session_profit=0,
                consecutive_wins=0,
                consecutive_losses=0
            """,
            (int(user_id), now, now, 0, 0.0, 0, 0, 0, 0),
        )


def rigging_record_result(user_id: int,
                          result: str,
                          wager_qc: float,
                          payout_qc: float,
                          session_timeout_sec: int = 3600,
                          max_age_sec: int = 7200) -> dict:
    """
    Update rigging session with a single game outcome.
    Applies time-based resets when idle > session_timeout_sec or age > max_age_sec.
    Returns updated session dict.
    """
    import time
    now = int(time.time())
    sess = rigging_get_session(user_id)

    # Time-based reset
    idle = now - int(sess.get("last_event_at", now))
    age = now - int(sess.get("session_started_at", now))
    if idle > int(session_timeout_sec) or age > int(max_age_sec):
        rigging_reset_session(
            user_id,
            reason="timeout" if idle > session_timeout_sec else "max_age")
        sess = rigging_get_session(user_id)

    net = float(payout_qc) - float(wager_qc)
    games_played = int(sess.get("games_played", 0)) + 1
    total_wins = int(sess.get("total_wins", 0)) + (1 if result == "win" else 0)
    total_losses = int(sess.get("total_losses",
                                0)) + (1 if result != "win" else 0)
    consecutive_wins = int(sess.get("consecutive_wins", 0))
    consecutive_losses = int(sess.get("consecutive_losses", 0))
    if result == "win":
        consecutive_wins += 1
        consecutive_losses = 0
    else:
        consecutive_losses += 1
        consecutive_wins = 0

    session_profit = float(sess.get("session_profit", 0.0)) + net

    with _transaction() as cur:
        cur.execute(
            """
            UPDATE rigging_sessions
            SET last_event_at=?, games_played=?, session_profit=?,
                consecutive_wins=?, consecutive_losses=?, total_wins=?, total_losses=?
            WHERE user_id=?
            """,
            (
                now,
                games_played,
                session_profit,
                consecutive_wins,
                consecutive_losses,
                total_wins,
                total_losses,
                int(user_id),
            ),
        )

    sess.update({
        "last_event_at": now,
        "games_played": games_played,
        "session_profit": session_profit,
        "consecutive_wins": consecutive_wins,
        "consecutive_losses": consecutive_losses,
        "total_wins": total_wins,
        "total_losses": total_losses,
    })
    return sess


def analytics_recent_summary(hours: int = 24) -> dict:
    """Return basic analytics for the last N hours across all users."""
    import time
    cutoff = int(time.time()) - int(hours * 3600)
    conn = get_conn()
    # Total wagered (absolute of negative 'game_wager')
    wager_row = conn.execute(
        """
        SELECT COALESCE(SUM(ABS(amount_qc)),0) AS s
        FROM transactions
        WHERE transaction_type='game_wager' AND created_at>=?
        """,
        (cutoff, ),
    ).fetchone()
    total_wagered = float(wager_row[0] if not hasattr(wager_row, "keys") else
                          wager_row["s"]) if wager_row else 0.0

    # Total payouts (wins)
    win_row = conn.execute(
        """
        SELECT COALESCE(SUM(amount_qc),0) AS s
        FROM transactions
        WHERE transaction_type='game_win' AND created_at>=?
        """,
        (cutoff, ),
    ).fetchone()
    total_paid = float(win_row[0] if not hasattr(win_row, "keys") else
                       win_row["s"]) if win_row else 0.0

    # Top profitable users (net win - wager) in window
    top_rows = conn.execute(
        """
        SELECT user_id,
               COALESCE((SELECT COALESCE(SUM(amount_qc),0) FROM transactions t2 WHERE t2.user_id=t.user_id AND t2.transaction_type='game_win' AND t2.created_at>=?),0)
             - COALESCE((SELECT COALESCE(SUM(ABS(amount_qc)),0) FROM transactions t3 WHERE t3.user_id=t.user_id AND t3.transaction_type='game_wager' AND t3.created_at>=?),0)
               AS net
        FROM transactions t
        WHERE t.created_at>=?
        GROUP BY user_id
        ORDER BY net DESC
        LIMIT 10
        """,
        (cutoff, cutoff, cutoff),
    ).fetchall()
    top_users = [{
        "user_id":
        int(r[0] if not hasattr(r, "keys") else r["user_id"]),
        "net_qc":
        float(r[1] if not hasattr(r, "keys") else r["net"])
    } for r in (top_rows or [])]

    return {
        "total_wagered_qc": total_wagered,
        "total_paid_qc": total_paid,
        "house_ev_qc": total_wagered - total_paid,
        "top_users": top_users,
    }


def get_user_transactions(user_id: int,
                          transaction_type: str = None,
                          limit: int = 50,
                          offset: int = 0) -> list:
    """
    Get transaction history for a user with optional filtering.
    Returns list of transaction records.
    """
    query = """
        SELECT * FROM transactions 
        WHERE user_id = ?
    """
    params = [user_id]

    if transaction_type:
        query += " AND transaction_type = ?"
        params.append(transaction_type)

    query += " ORDER BY created_at DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])

    rows = get_conn().execute(query, params).fetchall()
    return [dict(row) for row in rows] if rows else []


def get_user_transaction_count(user_id: int,
                               transaction_type: str = None) -> int:
    """
    Get total count of transactions for a user with optional filtering.
    """
    query = "SELECT COUNT(*) as count FROM transactions WHERE user_id = ?"
    params = [user_id]

    if transaction_type:
        query += " AND transaction_type = ?"
        params.append(transaction_type)

    row = get_conn().execute(query, params).fetchone()
    return row["count"] if row else 0


def get_transaction_summary(user_id: int) -> dict:
    """
    Get a summary of all transaction types for a user.
    """
    query = """
        SELECT 
            transaction_type,
            COUNT(*) as count,
            SUM(amount_qc) as total_qc,
            SUM(amount_sol) as total_sol,
            SUM(amount_usd) as total_usd
        FROM transactions 
        WHERE user_id = ?
        GROUP BY transaction_type
        ORDER BY transaction_type
    """

    rows = get_conn().execute(query, [user_id]).fetchall()
    summary = {}

    for row in rows:
        summary[row["transaction_type"]] = {
            "count": row["count"],
            "total_qc": row["total_qc"] or 0.0,
            "total_sol": row["total_sol"] or 0.0,
            "total_usd": row["total_usd"] or 0.0
        }

    return summary


# ----- Manual Badge helpers -----
def badges_get(user_id: int) -> set[str]:
    import json
    row = get_conn().execute(
        "SELECT manual_badges FROM users WHERE user_id=?",
        (int(user_id), ),
    ).fetchone()
    if not row:
        return set()
    raw = row[0] if not hasattr(row, "keys") else row["manual_badges"]
    if not raw:
        return set()
    try:
        arr = json.loads(raw)
        if isinstance(arr, list):
            return {str(x) for x in arr}
    except Exception:
        pass
    return set()


def badges_add(user_id: int, badge: str) -> set[str]:
    import json
    s = badges_get(user_id)
    s.add(str(badge).lower())
    with _transaction() as cur:
        cur.execute(
            "UPDATE users SET manual_badges=? WHERE user_id=?",
            (json.dumps(sorted(s)), int(user_id)),
        )
    return s


def badges_add_many(user_id: int, badges: list[str]) -> set[str]:
    import json
    s = badges_get(user_id)
    for b in badges:
        s.add(str(b).lower())
    with _transaction() as cur:
        cur.execute(
            "UPDATE users SET manual_badges=? WHERE user_id=?",
            (json.dumps(sorted(s)), int(user_id)),
        )
    return s


def set_special_title(user_id: int, title: str | None) -> None:
    with _transaction() as cur:
        cur.execute(
            "UPDATE users SET special_title=? WHERE user_id=?",
            (title, int(user_id)),
        )


def increment_fun_usage(user_id: int, key: str, inc: int = 1) -> dict:
    """Increment per-user fun usage counter for a given key.
    Stored as JSON in users.fun_usage. Returns the updated mapping.
    """
    import json
    row = get_conn().execute("SELECT fun_usage FROM users WHERE user_id=?",
                             (int(user_id), )).fetchone()
    m = {}
    if row:
        raw = row[0] if not hasattr(row, "keys") else row["fun_usage"]
        if raw:
            try:
                m = json.loads(raw) or {}
            except Exception:
                m = {}
    m[key] = int(m.get(key, 0)) + int(inc)
    with _transaction() as cur:
        cur.execute(
            "UPDATE users SET fun_usage=? WHERE user_id=?",
            (json.dumps(m), int(user_id)),
        )
    return m


def get_game_wager_totals(user_id: int) -> dict:
    """
    Sum wagered QC per game for a user based on transactions table.
    Returns mapping {game_name_lower: total_qc_wagered}.
    """
    rows = get_conn().execute(
        """
        SELECT LOWER(COALESCE(game_name,'')) AS g, SUM(ABS(amount_qc)) AS s
        FROM transactions
        WHERE user_id=? AND transaction_type='game_wager'
        GROUP BY LOWER(COALESCE(game_name,''))
        """,
        (int(user_id), ),
    ).fetchall()
    return {str(r[0]): float(r[1] or 0.0) for r in rows} if rows else {}


# -------- Address book helpers --------
def wb_upsert(user_id: int, nickname: str, sol_address: str):
    import time
    with _transaction() as cur:
        cur.execute(
            """
            INSERT INTO withdraw_book(user_id, nickname, sol_address, created_at)
            VALUES(?,?,?,?)
            ON CONFLICT(user_id, nickname) DO UPDATE SET sol_address=excluded.sol_address
        """, (user_id, nickname.strip().lower(), sol_address.strip(),
              int(time.time())))


def wb_get(user_id: int, nickname: str) -> str | None:
    row = get_conn().execute(
        """
        SELECT sol_address FROM withdraw_book
        WHERE user_id=? AND nickname=?
    """, (user_id, nickname.strip().lower())).fetchone()
    return row["sol_address"] if row else None


def wb_list(user_id: int):
    rows = get_conn().execute(
        """
        SELECT nickname, sol_address FROM withdraw_book
        WHERE user_id=? ORDER BY nickname
    """, (user_id, )).fetchall()
    return [(r["nickname"], r["sol_address"]) for r in rows] if rows else []


def wb_delete(user_id: int, nickname: str) -> bool:
    with _transaction() as cur:
        cur.execute("DELETE FROM withdraw_book WHERE user_id=? AND nickname=?",
                    (user_id, nickname.strip().lower()))
        return cur.rowcount > 0


# -------- Withdraw log helpers --------
def wlog_create(user_id: int,
                amount_qc: float,
                amount_sol: float,
                amount_usd: float | None,
                dest_nickname: str | None,
                dest_address: str | None,
                status: str = "pending") -> int:
    import time
    with _transaction() as cur:
        cur.execute(
            """
            INSERT INTO withdrawals(user_id, amount_qc, amount_sol, amount_usd, dest_nickname, dest_address,
                                    status, created_at)
            VALUES(?,?,?,?,?,?,?,?)
        """, (user_id, float(amount_qc), float(amount_sol), amount_usd,
              (dest_nickname.strip().lower() if dest_nickname else None),
              (dest_address.strip() if dest_address else None), status,
              int(time.time())))
        return cur.lastrowid


def wlog_update_status(wid: int, status: str, **fields):
    sets = ["status=?"]
    vals = [status]
    if "signature" in fields:
        sets.append("signature=?")
        vals.append(fields["signature"])
    if "error" in fields:
        sets.append("error=?")
        vals.append(fields["error"])
    if "fee_lamports" in fields:
        sets.append("fee_lamports=?")
        vals.append(int(fields["fee_lamports"]))
    if "net_lamports" in fields:
        sets.append("net_lamports=?")
        vals.append(int(fields["net_lamports"]))
    if "confirmed" in fields:
        sets.append("confirmed_at=?")
        vals.append(int(fields["confirmed"]))
    if "sent" in fields:
        sets.append("sent_at=?")
        vals.append(int(fields["sent"]))
    with _transaction() as cur:
        cur.execute(f"UPDATE withdrawals SET {', '.join(sets)} WHERE id=?",
                    (*vals, wid))


def wlog_get(wid: int) -> dict | None:
    """Return a withdrawal log row as dict or None."""
    row = get_conn().execute("SELECT * FROM withdrawals WHERE id=?",
                             (int(wid), )).fetchone()
    return dict(row) if row else None


def wlog_list_by_status(status: str, limit: int = 50) -> list[dict]:
    """List withdrawals by status (e.g., 'pending'), oldest first."""
    rows = get_conn().execute(
        "SELECT * FROM withdrawals WHERE status=? ORDER BY id ASC LIMIT ?",
        (str(status), int(limit)),
    ).fetchall()
    return [dict(r) for r in rows] if rows else []


def withdraw_manual_lock_get() -> bool:
    """Return True if withdrawals are set to require manual verification."""
    row = get_conn().execute("SELECT value FROM meta WHERE key=?",
                             ("withdraw_manual_lock", )).fetchone()
    try:
        v = row[0] if not hasattr(row, "keys") else row["value"]
        return str(v) == "1"
    except Exception:
        return False


def withdraw_manual_lock_set(flag: bool) -> None:
    """Enable/disable manual verification requirement for withdrawals."""
    with _transaction() as cur:
        cur.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
            ("withdraw_manual_lock", "1" if flag else "0"),
        )


def wipe_user_balance(user_id: int) -> bool:
    """Set a single user's QC balance to zero."""
    with _transaction() as cur:
        cur.execute("UPDATE users SET balance=0 WHERE user_id=?",
                    (int(user_id), ))
        return cur.rowcount > 0


def wipe_all_balances() -> int:
    """Set all users' QC balances to zero. Returns number of rows affected (best-effort)."""
    with _transaction() as cur:
        cur.execute("UPDATE users SET balance=0")
        # SQLite may return -1 for rowcount on mass updates; we coerce to >=0
        return max(cur.rowcount or 0, 0)


def create_safe_db_backup(dest_path: str) -> str:
    """Create a consistent SQLite backup to dest_path using sqlite3 backup API."""
    src = get_conn()
    dest = sqlite3.connect(dest_path)
    try:
        src.backup(dest)
    finally:
        try:
            dest.close()
        except Exception:
            pass
    return dest_path


# =============================
# 2FA helpers (withdraw safety)
# =============================


def _json_load_int_list(raw: Optional[str]) -> list[int]:
    if not raw:
        return []
    try:
        arr = json.loads(raw)
        if isinstance(arr, list):
            return [int(x) for x in arr]
    except Exception:
        pass
    return []


def _json_dump_int_list(arr: list[int]) -> str:
    try:
        return json.dumps([int(x) for x in arr])
    except Exception:
        return "[]"


def twofa_stage_secret(user_id: int, staged_secret: str) -> None:
    with _transaction() as cur:
        cur.execute(
            "UPDATE users SET twofa_staged_secret=? WHERE user_id=?",
            (staged_secret, int(user_id)),
        )


def twofa_promote_staged_to_active(user_id: int) -> None:
    with _transaction() as cur:
        cur.execute(
            """
            UPDATE users
            SET twofa_active_secret = twofa_staged_secret,
                twofa_staged_secret = NULL,
                twofa_enabled = 1
            WHERE user_id=?
            """,
            (int(user_id), ),
        )


def twofa_set_enabled(user_id: int, enabled: bool) -> None:
    with _transaction() as cur:
        cur.execute(
            "UPDATE users SET twofa_enabled=? WHERE user_id=?",
            (1 if enabled else 0, int(user_id)),
        )


def twofa_disable(user_id: int) -> None:
    # Keep active secret, just disable and set last_disable_ts
    with _transaction() as cur:
        cur.execute(
            "UPDATE users SET twofa_enabled=0, twofa_last_disable_ts=strftime('%s','now') WHERE user_id=?",
            (int(user_id), ),
        )


def twofa_get_active_secret(user_id: int) -> Optional[str]:
    row = get_conn().execute(
        "SELECT twofa_active_secret FROM users WHERE user_id=?",
        (int(user_id), ),
    ).fetchone()
    return str(row["twofa_active_secret"]
               ) if row and row["twofa_active_secret"] else None


def twofa_get_staged_secret(user_id: int) -> Optional[str]:
    row = get_conn().execute(
        "SELECT twofa_staged_secret FROM users WHERE user_id=?",
        (int(user_id), ),
    ).fetchone()
    return str(row["twofa_staged_secret"]
               ) if row and row["twofa_staged_secret"] else None


def twofa_get_enabled(user_id: int) -> bool:
    row = get_conn().execute(
        "SELECT twofa_enabled FROM users WHERE user_id=?",
        (int(user_id), ),
    ).fetchone()
    try:
        return bool(int(row["twofa_enabled"])) if row is not None else False
    except Exception:
        return False


def twofa_get_recent_counters(user_id: int) -> list[int]:
    row = get_conn().execute(
        "SELECT twofa_recent_counters FROM users WHERE user_id=?",
        (int(user_id), ),
    ).fetchone()
    if not row:
        return []
    return _json_load_int_list(row["twofa_recent_counters"]) if isinstance(
        row, sqlite3.Row) else []


def twofa_add_recent_counter(user_id: int,
                             counter: int,
                             keep_last: int = 6) -> None:
    arr = twofa_get_recent_counters(user_id)
    if counter not in arr:
        arr.append(int(counter))
        if len(arr) > keep_last:
            arr = arr[-keep_last:]
        with _transaction() as cur:
            cur.execute(
                "UPDATE users SET twofa_recent_counters=? WHERE user_id=?",
                (_json_dump_int_list(arr), int(user_id)),
            )


def twofa_clear_recent_counters(user_id: int) -> None:
    with _transaction() as cur:
        cur.execute(
            "UPDATE users SET twofa_recent_counters=? WHERE user_id=?",
            ("[]", int(user_id)),
        )


import logging
import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Generator, Optional, Tuple
import random
import time

# Configuration
DB_PATH: str = os.getenv("QUANTA_DB_PATH", "quanta.db")
_log = logging.getLogger("quanta.database")

# SQLite PRAGMAs for performance & safety
_PRAGMAS: Tuple[Tuple[str, Any], ...] = (
    ("journal_mode", "wal"),
    ("foreign_keys", 1),
    ("synchronous", 1),
    ("cache_size", 8192),
    ("busy_timeout", 5000),
)

# SQLite globals
_lock = threading.Lock()
_conn: Optional[sqlite3.Connection] = None


def _column_exists(conn: sqlite3.Connection, table: str, column: str) -> bool:
    row = conn.execute(
        f"SELECT 1 FROM pragma_table_info('{table}') WHERE name=?",
        (column, ),
    ).fetchone()
    return row is not None


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    """Check if a table exists in the database."""
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table,)).fetchone()
    return row is not None


def _init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript("""
    BEGIN;
    CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        balance REAL NOT NULL DEFAULT 0,
        total_wagered REAL NOT NULL DEFAULT 0,
        net_profit_loss REAL NOT NULL DEFAULT 0,
        total_depo REAL NOT NULL DEFAULT 0,
        total_withdraw REAL NOT NULL DEFAULT 0,
        sol_address TEXT,
        sol_balance REAL NOT NULL DEFAULT 0,
        loan_banned INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', 1);
    COMMIT;
    """)


def _ensure_columns(conn: sqlite3.Connection) -> None:
    # First ensure the users table exists
    if not _table_exists(conn, "users"):
        _init_schema(conn)
        return  # Schema init creates all necessary columns

    # Now safely check and add missing columns
    if not _column_exists(conn, "users", "total_depo"):
        conn.execute(
            "ALTER TABLE users ADD COLUMN total_depo REAL NOT NULL DEFAULT 0")
    if not _column_exists(conn, "users", "total_withdraw"):
        conn.execute(
            "ALTER TABLE users ADD COLUMN total_withdraw REAL NOT NULL DEFAULT 0"
        )
    if not _column_exists(conn, "users", "sol_address"):
        conn.execute("ALTER TABLE users ADD COLUMN sol_address TEXT")
    if not _column_exists(conn, "users", "sol_balance"):
        conn.execute(
            "ALTER TABLE users ADD COLUMN sol_balance REAL NOT NULL DEFAULT 0")
    if not _column_exists(conn, "users", "loan_banned"):
        conn.execute(
            "ALTER TABLE users ADD COLUMN loan_banned INTEGER NOT NULL DEFAULT 0"
        )


def _init_rewards_table(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_rewards (
            user_id INTEGER PRIMARY KEY,
            last_reward TEXT
        )
    """)


def _init_loans_table(conn: sqlite3.Connection) -> None:
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS loans (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        unique_id TEXT UNIQUE NOT NULL,
        user_id INTEGER NOT NULL,
        principal_qc REAL NOT NULL,
        duration_sec INTEGER NOT NULL,
        due_date INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        created_at INTEGER NOT NULL,
        approved_by INTEGER,
        withdraw_during_loan INTEGER DEFAULT 0,
        FOREIGN KEY (user_id) REFERENCES users(user_id)
    );
    """)
    if not _column_exists(conn, "users", "loan_banned"):
        conn.execute(
            "ALTER TABLE users ADD COLUMN loan_banned INTEGER NOT NULL DEFAULT 0"
        )


def _ensure_battle_schema(conn: sqlite3.Connection) -> None:
    conn.executescript("""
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
    );
    CREATE TABLE IF NOT EXISTS battle_participants(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        battle_id INTEGER,
        user_id INTEGER,
        joined_at INTEGER,
        UNIQUE(battle_id,user_id)
    );
    """)


def airdrop_init_schema() -> None:
    conn = get_conn()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS airdrop (
        airdrop_id INTEGER PRIMARY KEY AUTOINCREMENT,
        creator_id INTEGER NOT NULL,
        amount REAL NOT NULL,
        max_users INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'open',
        created_at INTEGER NOT NULL,
        FOREIGN KEY (creator_id) REFERENCES users(user_id)
    );
    CREATE TABLE IF NOT EXISTS airdrop_claims (
        airdrop_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        amount REAL NOT NULL,
        claimed_at INTEGER NOT NULL,
        PRIMARY KEY (airdrop_id, user_id),
        FOREIGN KEY (airdrop_id) REFERENCES airdrop(airdrop_id),
        FOREIGN KEY (user_id) REFERENCES users(user_id)
    );
    """)


def _ensure_guild_access_schema() -> None:
    conn = get_conn()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS guild_access (
        guild_id INTEGER PRIMARY KEY,
        access_type TEXT NOT NULL DEFAULT 'all'
    );
    CREATE TABLE IF NOT EXISTS guild_grandfathered (
        guild_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        PRIMARY KEY (guild_id, user_id),
        FOREIGN KEY (user_id) REFERENCES users(user_id)
    );
    """)


def _withdraw_init_schema() -> None:
    conn = get_conn()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS withdraw_book (
        user_id INTEGER PRIMARY KEY,
        sol_address TEXT NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users(user_id)
    );
    CREATE TABLE IF NOT EXISTS withdrawals (
        withdrawal_id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        amount REAL NOT NULL,
        sol_address TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        created_at INTEGER NOT NULL,
        tx_signature TEXT,
        FOREIGN KEY (user_id) REFERENCES users(user_id)
    );
    """)


def ensure_lottery_tables() -> None:
    conn = get_conn()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS lottery (
        lottery_id INTEGER PRIMARY KEY AUTOINCREMENT,
        creator_id INTEGER NOT NULL,
        amount REAL NOT NULL,
        max_tickets INTEGER NOT NULL,
        ticket_price REAL NOT NULL,
        status TEXT NOT NULL DEFAULT 'open',
        created_at INTEGER NOT NULL,
        FOREIGN KEY (creator_id) REFERENCES users(user_id)
    );
    CREATE TABLE IF NOT EXISTS lottery_entries (
        lottery_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        ticket_count INTEGER NOT NULL,
        entered_at INTEGER NOT NULL,
        PRIMARY KEY (lottery_id, user_id),
        FOREIGN KEY (lottery_id) REFERENCES lottery(lottery_id),
        FOREIGN KEY (user_id) REFERENCES users(user_id)
    );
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
    except sqlite3.DatabaseError as e:
        conn.rollback()
        _log.exception("Transaction rolled back!")

        # Check if it's database corruption
        if "database disk image is malformed" in str(e):
            _log.error("🚨 Database corruption detected! Attempting repair...")
            try:
                # Import here to avoid circular import
                from database_backup import check_and_repair_database
                if check_and_repair_database():
                    _log.info("✅ Database repair successful!")
                else:
                    _log.error("❌ Database repair failed!")
            except ImportError:
                _log.error("Backup system not available for repair")

        raise
    except Exception:
        conn.rollback()
        _log.exception("Transaction rolled back!")
        raise


def fetch_user(user_id: int) -> Dict[str, Any]:
    with _transaction() as cur:
        cur.execute(
            "INSERT OR IGNORE INTO users (user_id, balance, total_wagered, net_profit_loss, total_depo, total_withdraw, sol_balance, loan_banned) VALUES (?, 0, 0, 0, 0, 0, 0, 0)",
            (user_id, ))
        row = cur.execute("SELECT * FROM users WHERE user_id = ?",
                          (user_id, )).fetchone()
    return dict(row) if row else {}


def update_balance(user_id: int, delta: float) -> None:
    with _transaction() as cur:
        cur.execute(
            "INSERT OR IGNORE INTO users (user_id, balance, total_wagered, net_profit_loss, total_depo, total_withdraw, sol_balance, loan_banned) VALUES (?, 0, 0, 0, 0, 0, 0, 0)",
            (user_id, ))
        cur.execute("UPDATE users SET balance = balance + ? WHERE user_id = ?",
                    (delta, user_id))


# --- LOANS: schema + helpers (database.py) ---
import sqlite3
import time
from typing import Optional, Dict, Any
from contextlib import contextmanager

# Assumes your module already exposes:
# get_conn() -> sqlite3.Connection
# _transaction() -> @contextmanager yielding cursor


def loans_init_schema() -> None:
    """
    Create/migrate loan tables and supporting meta/flags. Idempotent.
    """
    conn = get_conn()
    with _transaction() as cur:
        cur.execute("""
        CREATE TABLE IF NOT EXISTS loans(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            unique_id TEXT UNIQUE NOT NULL,
            user_id INTEGER NOT NULL,
            principal_qc REAL NOT NULL,
            duration_sec INTEGER NOT NULL,
            due_date INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',  -- pending|active|repaid|denied|defaulted
            created_at INTEGER NOT NULL,
            approved_by INTEGER,
            withdraw_during_loan INTEGER NOT NULL DEFAULT 0
        )
        """)
        # user flag
        try:
            conn.execute(
                "ALTER TABLE users ADD COLUMN loan_banned INTEGER NOT NULL DEFAULT 0"
            )
        except Exception:
            pass
        # meta store for loan-wide flags (pause, caps, thresholds, etc.)
        cur.execute("""
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """)
        # default meta keys if missing
        defaults = {
            "loans_paused": "0",
            "loans_total_outstanding_cap_qc": "100000",  # global cap
        }
        for k, v in defaults.items():
            cur.execute("INSERT OR IGNORE INTO meta(key,value) VALUES(?,?)",
                        (k, v))


def _meta_get(key: str, default: str = "") -> str:
    row = get_conn().execute("SELECT value FROM meta WHERE key=?",
                             (key, )).fetchone()
    return (row["value"]
            if row and "value" in row.keys() else row[0]) if row else default


def _meta_set(key: str, value: str) -> None:
    with _transaction() as cur:
        cur.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                    (key, value))


def loans_paused() -> bool:
    return _meta_get("loans_paused", "0") == "1"


def loans_set_paused(flag: bool) -> None:
    _meta_set("loans_paused", "1" if flag else "0")


def loans_outstanding_cap_qc() -> float:
    try:
        return float(_meta_get("loans_total_outstanding_cap_qc", "100000"))
    except Exception:
        return 100000.0


def loans_set_outstanding_cap_qc(v: float) -> None:
    _meta_set("loans_total_outstanding_cap_qc", f"{float(v):.6f}")


def loans_total_outstanding_qc() -> float:
    """
    Sum principal of active loans; a simple measure of risk.
    """
    row = get_conn().execute(
        "SELECT COALESCE(SUM(principal_qc),0) AS s FROM loans WHERE status='active'"
    ).fetchone()
    if not row:
        return 0.0
    try:
        return float(row["s"] if hasattr(row, "keys") else row[0])
    except Exception:
        return 0.0


def loans_has_status(user_id: int, status: str) -> bool:
    row = get_conn().execute(
        "SELECT 1 FROM loans WHERE user_id=? AND status=? LIMIT 1",
        (int(user_id), status),
    ).fetchone()
    return bool(row)


def loans_get_by_unique(unique_id: str) -> Optional[Dict[str, Any]]:
    row = get_conn().execute("SELECT * FROM loans WHERE unique_id=?",
                             (unique_id, )).fetchone()
    return dict(row) if row else None


def loans_get_active(user_id: int) -> Optional[Dict[str, Any]]:
    row = get_conn().execute(
        "SELECT * FROM loans WHERE user_id=? AND status='active' LIMIT 1",
        (int(user_id), ),
    ).fetchone()
    return dict(row) if row else None


def loans_get_pending(user_id: int) -> Optional[Dict[str, Any]]:
    row = get_conn().execute(
        "SELECT * FROM loans WHERE user_id=? AND status='pending' LIMIT 1",
        (int(user_id), ),
    ).fetchone()
    return dict(row) if row else None


def loans_list(status: Optional[str] = None,
               limit: int = 50) -> list[Dict[str, Any]]:
    if status:
        rows = get_conn().execute(
            "SELECT * FROM loans WHERE status=? ORDER BY id DESC LIMIT ?",
            (status, int(limit)),
        ).fetchall()
    else:
        rows = get_conn().execute(
            "SELECT * FROM loans ORDER BY id DESC LIMIT ?",
            (int(limit), ),
        ).fetchall()
    return [dict(r) for r in rows]


def loans_create_pending(user_id: int, principal_qc: float,
                         duration_sec: int) -> str:
    """
    Insert a pending loan; returns unique loan id.
    """
    unique_id = f"LOAN-{int(time.time()*1000)%100000000}"
    now = int(time.time())
    due = now + int(duration_sec)
    with _transaction() as cur:
        cur.execute(
            """
            INSERT INTO loans(unique_id, user_id, principal_qc, duration_sec, due_date, created_at, status)
            VALUES(?,?,?,?,?,?,'pending')
        """, (unique_id, int(user_id), float(principal_qc), int(duration_sec),
              int(due), now))
    return unique_id


def loans_update_status(loan_id: int,
                        status: str,
                        approved_by: int | None = None):
    with _transaction() as cur:
        if approved_by is None:
            cur.execute("UPDATE loans SET status=? WHERE id=?",
                        (status, int(loan_id)))
        else:
            cur.execute("UPDATE loans SET status=?, approved_by=? WHERE id=?",
                        (status, int(approved_by), int(loan_id)))


def loans_mark_withdraw_flag(user_id: int):
    """
    If user withdraws while an active loan exists, mark withdraw_during_loan=1 for that loan.
    """
    with _transaction() as cur:
        cur.execute(
            """
            UPDATE loans
            SET withdraw_during_loan=1
            WHERE user_id=? AND status='active'
        """, (int(user_id), ))


# === Alerts Table & Helpers ===


def alerts_init(conn):
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS alerts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        coin TEXT NOT NULL,
        currency TEXT NOT NULL,
        target REAL NOT NULL,
        above INTEGER NOT NULL,
        created_at INTEGER NOT NULL
    );
    """)


def alert_add(user_id: int, coin: str, currency: str, target: float,
              above: bool) -> int:
    with _transaction() as cur:
        cur.execute(
            "INSERT INTO alerts (user_id, coin, currency, target, above, created_at) VALUES (?,?,?,?,?, strftime('%s','now'))",
            (user_id, coin.lower(), currency.lower(), target,
             1 if above else 0),
        )
        return cur.lastrowid


def alert_list(user_id: int):
    conn = get_conn()
    rows = conn.execute(
        "SELECT id, coin, currency, target, above FROM alerts WHERE user_id=? ORDER BY id",
        (user_id, ),
    ).fetchall()
    return [dict(r) for r in rows]


def alert_delete(user_id: int, alert_id: int) -> bool:
    with _transaction() as cur:
        cur.execute("DELETE FROM alerts WHERE id=? AND user_id=?",
                    (alert_id, user_id))
        return cur.rowcount > 0


def alert_all():
    """Return all alerts (for the loop)."""
    conn = get_conn()
    rows = conn.execute(
        "SELECT id, user_id, coin, currency, target, above FROM alerts"
    ).fetchall()
    return [dict(r) for r in rows]


# ================== ALERTS TABLE ==================


def ensure_alerts_table_now():
    """Ensure the alerts table exists (create if missing)."""
    conn = get_conn()
    conn.execute("""
    CREATE TABLE IF NOT EXISTS alerts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        coin TEXT NOT NULL,
        currency TEXT NOT NULL,
        target REAL NOT NULL,
        above INTEGER NOT NULL,
        created_at INTEGER NOT NULL
    )
    """)
    conn.commit()


def alert_add(user_id: int, coin: str, currency: str, target: float,
              above: bool) -> int:
    with _transaction() as cur:
        cur.execute(
            "INSERT INTO alerts (user_id, coin, currency, target, above, created_at) VALUES (?,?,?,?,?, strftime('%s','now'))",
            (user_id, coin.lower(), currency.lower(), target,
             1 if above else 0),
        )
        return cur.lastrowid


def alert_list(user_id: int):
    rows = get_conn().execute(
        "SELECT id, coin, currency, target, above FROM alerts WHERE user_id=? ORDER BY id",
        (user_id, ),
    ).fetchall()
    return [dict(r) for r in rows]


def alert_delete(user_id: int, alert_id: int) -> bool:
    with _transaction() as cur:
        cur.execute("DELETE FROM alerts WHERE id=? AND user_id=?",
                    (alert_id, user_id))
        return cur.rowcount > 0


def alert_all():
    """Return all alerts for the background loop."""
    rows = get_conn().execute(
        "SELECT id, user_id, coin, currency, target, above FROM alerts"
    ).fetchall()
    return [dict(r) for r in rows]


# ==== STORY GAME: schema + helpers (database.py patch) ====
# Drop this in your database.py (anywhere below get_conn/_transaction are defined).
# It adds tables and helper functions for the Detective/Story cog.

import time
from typing import Optional, Dict, Any, List, Tuple


def detective_init_schema() -> None:
    """
    Initialize or migrate tables for the story game.
    """
    conn = get_conn()
    with _transaction() as cur:
        # Per-user session immutable id and current progress
        cur.execute("""
        CREATE TABLE IF NOT EXISTS story_sessions (
            user_id INTEGER PRIMARY KEY,
            session_id TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL,
            chapter TEXT NOT NULL,
            scene TEXT NOT NULL,
            hp INTEGER NOT NULL,
            hp_max INTEGER NOT NULL,
            mana INTEGER NOT NULL,
            mana_max INTEGER NOT NULL,
            stamina INTEGER NOT NULL,
            stamina_max INTEGER NOT NULL,
            str INTEGER NOT NULL,
            dex INTEGER NOT NULL,
            int INTEGER NOT NULL,
            class TEXT NOT NULL,                   -- 'knight' | 'rogue' | 'mage'
            gold INTEGER NOT NULL DEFAULT 0,       -- Gold coins in-game
            flags TEXT,                            -- JSON map of booleans/ints/strings
            checkpoints TEXT,                      -- JSON array of reached checkpoints
            last_embed_msg_id INTEGER,             -- optional last embed id for UX
            last_channel_id INTEGER                -- optional last channel id for resume
        )
        """)

        # Inventory: simple rows per item with stack counts
        cur.execute("""
        CREATE TABLE IF NOT EXISTS story_inventory (
            user_id INTEGER NOT NULL,
            item_key TEXT NOT NULL,
            qty INTEGER NOT NULL,
            PRIMARY KEY (user_id, item_key)
        )
        """)

        # Relics/perks: store acquired perks with ranks
        cur.execute("""
        CREATE TABLE IF NOT EXISTS story_perks (
            user_id INTEGER NOT NULL,
            perk_key TEXT NOT NULL,
            rank INTEGER NOT NULL,
            PRIMARY KEY (user_id, perk_key)
        )
        """)

        # Achievements or codex: for tracking completion/extras
        cur.execute("""
        CREATE TABLE IF NOT EXISTS story_achievements (
            user_id INTEGER NOT NULL,
            badge_key TEXT NOT NULL,
            earned_at INTEGER NOT NULL,
            PRIMARY KEY (user_id, badge_key)
        )
        """)

        # Content index optional (for analytics/debug)
        cur.execute("""
        CREATE TABLE IF NOT EXISTS story_progress_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            chapter TEXT NOT NULL,
            scene TEXT NOT NULL,
            choice TEXT,
            delta_gold INTEGER NOT NULL DEFAULT 0,
            delta_hp INTEGER NOT NULL DEFAULT 0,
            delta_mana INTEGER NOT NULL DEFAULT 0,
            delta_stamina INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL
        )
        """)


def detective_upsert_session(
    user_id: int,
    session_id: str,
    chapter: str,
    scene: str,
    stats: Dict[str, int],
    class_name: str,
    gold: int,
    flags_json: Optional[str],
    checkpoints_json: Optional[str],
    last_embed_msg_id: Optional[int] = None,
    last_channel_id: Optional[int] = None,
) -> None:
    """
    Create or update a per-user session.
    stats: {hp, hp_max, mana, mana_max, stamina, stamina_max, str, dex, int}
    """
    now = int(time.time())
    with _transaction() as cur:
        cur.execute(
            """
            INSERT INTO story_sessions (
                user_id, session_id, created_at, updated_at, chapter, scene,
                hp, hp_max, mana, mana_max, stamina, stamina_max,
                str, dex, int, class, gold, flags, checkpoints,
                last_embed_msg_id, last_channel_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                session_id=excluded.session_id,
                updated_at=excluded.updated_at,
                chapter=excluded.chapter,
                scene=excluded.scene,
                hp=excluded.hp,
                hp_max=excluded.hp_max,
                mana=excluded.mana,
                mana_max=excluded.mana_max,
                stamina=excluded.stamina,
                stamina_max=excluded.stamina_max,
                str=excluded.str,
                dex=excluded.dex,
                int=excluded.int,
                class=excluded.class,
                gold=excluded.gold,
                flags=excluded.flags,
                checkpoints=excluded.checkpoints,
                last_embed_msg_id=excluded.last_embed_msg_id,
                last_channel_id=excluded.last_channel_id
            """,
            (
                int(user_id),
                str(session_id),
                now,
                now,
                chapter,
                scene,
                stats["hp"],
                stats["hp_max"],
                stats["mana"],
                stats["mana_max"],
                stats["stamina"],
                stats["stamina_max"],
                stats["str"],
                stats["dex"],
                stats["int"],
                class_name,
                int(gold),
                flags_json,
                checkpoints_json,
                last_embed_msg_id,
                last_channel_id,
            ),
        )


def detective_get_session(user_id: int) -> Optional[Dict[str, Any]]:
    row = get_conn().execute("SELECT * FROM story_sessions WHERE user_id=?",
                             (int(user_id), )).fetchone()
    return dict(row) if row else None


def detective_delete_session(user_id: int) -> None:
    with _transaction() as cur:
        cur.execute("DELETE FROM story_sessions WHERE user_id=?",
                    (int(user_id), ))
        cur.execute("DELETE FROM story_inventory WHERE user_id=?",
                    (int(user_id), ))
        cur.execute("DELETE FROM story_perks WHERE user_id=?",
                    (int(user_id), ))
        cur.execute("DELETE FROM story_achievements WHERE user_id=?",
                    (int(user_id), ))


def detective_inventory_get(user_id: int) -> Dict[str, int]:
    rows = get_conn().execute(
        "SELECT item_key, qty FROM story_inventory WHERE user_id=?",
        (int(user_id), ),
    ).fetchall()
    return {r["item_key"]: int(r["qty"]) for r in rows} if rows else {}


def detective_inventory_add(user_id: int, item_key: str, qty: int) -> int:
    with _transaction() as cur:
        cur.execute(
            """
            INSERT INTO story_inventory(user_id, item_key, qty)
            VALUES(?,?,?)
            ON CONFLICT(user_id, item_key) DO UPDATE SET qty=qty+excluded.qty
            """,
            (int(user_id), item_key, int(qty)),
        )
    row = get_conn().execute(
        "SELECT qty FROM story_inventory WHERE user_id=? AND item_key=?",
        (int(user_id), item_key),
    ).fetchone()
    return int(row["qty"]) if row else 0


def detective_inventory_consume(user_id: int, item_key: str, qty: int) -> bool:
    inv = detective_inventory_get(user_id)
    if inv.get(item_key, 0) < qty:
        return False
    with _transaction() as cur:
        cur.execute(
            "UPDATE story_inventory SET qty=qty-? WHERE user_id=? AND item_key=?",
            (int(qty), int(user_id), item_key),
        )
        cur.execute(
            "DELETE FROM story_inventory WHERE user_id=? AND item_key=? AND qty<=0",
            (int(user_id), item_key),
        )
    return True


def detective_perk_get_all(user_id: int) -> Dict[str, int]:
    rows = get_conn().execute(
        "SELECT perk_key, rank FROM story_perks WHERE user_id=?",
        (int(user_id), ),
    ).fetchall()
    return {r["perk_key"]: int(r["rank"]) for r in rows} if rows else {}


def detective_perk_add(user_id: int, perk_key: str, inc: int = 1) -> int:
    with _transaction() as cur:
        cur.execute(
            """
            INSERT INTO story_perks(user_id, perk_key, rank)
            VALUES(?,?,?)
            ON CONFLICT(user_id, perk_key) DO UPDATE SET rank=rank+excluded.rank
            """,
            (int(user_id), perk_key, int(inc)),
        )
    row = get_conn().execute(
        "SELECT rank FROM story_perks WHERE user_id=? AND perk_key=?",
        (int(user_id), perk_key),
    ).fetchone()
    return int(row["rank"]) if row else inc


def detective_achievement_add(user_id: int, badge_key: str) -> None:
    with _transaction() as cur:
        cur.execute(
            "INSERT OR IGNORE INTO story_achievements(user_id, badge_key, earned_at) VALUES(?,?,?)",
            (int(user_id), badge_key, int(time.time())),
        )


def detective_log_progress(
    user_id: int,
    chapter: str,
    scene: str,
    choice: Optional[str],
    delta_gold: int = 0,
    delta_hp: int = 0,
    delta_mana: int = 0,
    delta_stamina: int = 0,
) -> None:
    with _transaction() as cur:
        cur.execute(
            """
            INSERT INTO story_progress_log(user_id, chapter, scene, choice, delta_gold, delta_hp, delta_mana, delta_stamina, created_at)
            VALUES(?,?,?,?,?,?,?, ?, ?)
            """,
            (int(user_id), chapter, scene, choice, int(delta_gold),
             int(delta_hp), int(delta_mana), int(delta_stamina),
             int(time.time())),
        )


# Gold <-> QC integration

GOLD_TO_QC_RATE = 0.001  # 1 Gold = 0.001 QC


def detective_grant_gold(user_id: int, gold: int) -> None:
    """
    Grant in-game Gold and mirror a QC micro-credit to the real balance per fixed rate.
    The real balance is tracked in QC and logged as a game_win transaction named 'story'.
    """
    # Update in-game session gold
    sess = detective_get_session(user_id)
    if not sess:
        return
    new_gold = max(0, int(sess["gold"]) + int(gold))
    stats = {
        "hp": sess["hp"],
        "hp_max": sess["hp_max"],
        "mana": sess["mana"],
        "mana_max": sess["mana_max"],
        "stamina": sess["stamina"],
        "stamina_max": sess["stamina_max"],
        "str": sess["str"],
        "dex": sess["dex"],
        "int": sess["int"],
    }
    detective_upsert_session(
        user_id=user_id,
        session_id=sess["session_id"],
        chapter=sess["chapter"],
        scene=sess["scene"],
        stats=stats,
        class_name=sess["class"],
        gold=new_gold,
        flags_json=sess.get("flags"),
        checkpoints_json=sess.get("checkpoints"),
        last_embed_msg_id=sess.get("last_embed_msg_id"),
        last_channel_id=sess.get("last_channel_id"),
    )
    # Mirror to real balances: credit user, debit bot treasury
    qc_delta = float(gold) * GOLD_TO_QC_RATE
    if qc_delta != 0:
        update_balance(int(user_id), qc_delta)
        try:
            from main import bot  # runtime import
            update_balance(bot.user.id, -qc_delta)
        except Exception:
            pass
        try:
            log_transaction(
                user_id=int(user_id),
                transaction_type="game_win" if gold >= 0 else "game_loss",
                amount_qc=float(qc_delta),
                game_name="story",
                game_details={
                    "source": "gold_sync",
                    "gold_delta": gold
                },
            )
        except Exception:
            pass


def detective_spend_gold(user_id: int, gold: int) -> bool:
    sess = detective_get_session(user_id)
    if not sess:
        return False
    if int(sess["gold"]) < int(gold):
        return False
    new_gold = int(sess["gold"]) - int(gold)
    stats = {
        "hp": sess["hp"],
        "hp_max": sess["hp_max"],
        "mana": sess["mana"],
        "mana_max": sess["mana_max"],
        "stamina": sess["stamina"],
        "stamina_max": sess["stamina_max"],
        "str": sess["str"],
        "dex": sess["dex"],
        "int": sess["int"],
    }
    detective_upsert_session(
        user_id=user_id,
        session_id=sess["session_id"],
        chapter=sess["chapter"],
        scene=sess["scene"],
        stats=stats,
        class_name=sess["class"],
        gold=new_gold,
        flags_json=sess.get("flags"),
        checkpoints_json=sess.get("checkpoints"),
        last_embed_msg_id=sess.get("last_embed_msg_id"),
        last_channel_id=sess.get("last_channel_id"),
    )
    qc_delta = -float(gold) * GOLD_TO_QC_RATE
    update_balance(int(user_id), qc_delta)
    try:
        from main import bot  # runtime import
        update_balance(bot.user.id, -qc_delta)  # bot receives the QC spent
    except Exception:
        pass
    try:
        log_transaction(
            user_id=int(user_id),
            transaction_type="game_wager",
            amount_qc=float(qc_delta),
            game_name="story",
            game_details={
                "source": "gold_spend",
                "gold_delta": -gold
            },
        )
    except Exception:
        pass
    return True
