"""
Database Backup and Recovery System
Handles SQLite corruption, automated backups, and recovery operations.
"""

import sqlite3
import shutil
import os
import time
import logging
from pathlib import Path
from typing import Optional, Dict, Any
import asyncio
import discord
from datetime import datetime, timezone

# Configure logging
logging.basicConfig(level=logging.INFO)
backup_log = logging.getLogger('database.backup')

class DatabaseBackupManager:
    def __init__(self, db_path: str = "quanta.db", backup_dir: str = "db_backups"):
        self.db_path = db_path
        self.backup_dir = Path(backup_dir)
        self.backup_dir.mkdir(exist_ok=True)
        self.max_backups = 10  # Keep last 10 backups
        
    def check_database_integrity(self) -> bool:
        """Check if the database is corrupted."""
        try:
            conn = sqlite3.connect(self.db_path)
            conn.execute("PRAGMA integrity_check")
            result = conn.execute("PRAGMA integrity_check").fetchone()
            conn.close()
            
            if result and result[0] == "ok":
                return True
            else:
                backup_log.error(f"Database integrity check failed: {result}")
                return False
        except Exception as e:
            backup_log.error(f"Database integrity check error: {e}")
            return False
    
    def create_backup(self, suffix: str = "") -> Optional[str]:
        """Create a backup of the current database."""
        try:
            if not os.path.exists(self.db_path):
                backup_log.error(f"Database file {self.db_path} not found")
                return None
                
            timestamp = int(time.time())
            backup_name = f"quanta_backup_{timestamp}{suffix}.db"
            backup_path = self.backup_dir / backup_name
            
            # Create backup using sqlite3 backup API for consistency
            source = sqlite3.connect(self.db_path)
            backup = sqlite3.connect(str(backup_path))
            source.backup(backup)
            source.close()
            backup.close()
            
            backup_log.info(f"Database backup created: {backup_path}")
            
            # Clean up old backups
            self.cleanup_old_backups()
            
            return str(backup_path)
        except Exception as e:
            backup_log.error(f"Failed to create backup: {e}")
            return None
    
    def restore_from_backup(self, backup_path: str) -> bool:
        """Restore database from a backup file."""
        try:
            if not os.path.exists(backup_path):
                backup_log.error(f"Backup file {backup_path} not found")
                return False
            
            # Create emergency backup of current db
            emergency_backup = f"{self.db_path}.emergency_{int(time.time())}"
            shutil.copy2(self.db_path, emergency_backup)
            backup_log.info(f"Emergency backup created: {emergency_backup}")
            
            # Replace current database with backup
            shutil.copy2(backup_path, self.db_path)
            
            # Verify restored database
            if self.check_database_integrity():
                backup_log.info(f"Database successfully restored from {backup_path}")
                return True
            else:
                # Restore failed, rollback
                shutil.copy2(emergency_backup, self.db_path)
                backup_log.error("Restore failed, rolled back to emergency backup")
                return False
                
        except Exception as e:
            backup_log.error(f"Failed to restore from backup: {e}")
            return False
    
    def cleanup_old_backups(self):
        """Remove old backup files, keeping only the most recent ones."""
        try:
            backup_files = list(self.backup_dir.glob("quanta_backup_*.db"))
            backup_files.sort(key=lambda x: x.stat().st_mtime, reverse=True)
            
            # Remove backups beyond max_backups
            for old_backup in backup_files[self.max_backups:]:
                old_backup.unlink()
                backup_log.info(f"Removed old backup: {old_backup}")
                
        except Exception as e:
            backup_log.error(f"Failed to cleanup old backups: {e}")
    
    def get_backup_list(self) -> list:
        """Get list of available backups sorted by creation time."""
        try:
            backup_files = list(self.backup_dir.glob("quanta_backup_*.db"))
            backups = []
            
            for backup_file in backup_files:
                stat = backup_file.stat()
                backups.append({
                    'path': str(backup_file),
                    'name': backup_file.name,
                    'size': stat.st_size,
                    'created': datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc),
                    'timestamp': int(stat.st_mtime)
                })
            
            return sorted(backups, key=lambda x: x['timestamp'], reverse=True)
        except Exception as e:
            backup_log.error(f"Failed to get backup list: {e}")
            return []
    
    def repair_database(self) -> bool:
        """Attempt to repair a corrupted database."""
        try:
            backup_log.info("Attempting database repair...")
            
            # First, create a backup of the corrupted db
            corrupted_backup = f"{self.db_path}.corrupted_{int(time.time())}"
            shutil.copy2(self.db_path, corrupted_backup)
            
            # Try to dump and recreate the database
            temp_dump = "temp_dump.sql"
            
            # Dump what we can from the corrupted database
            with open(temp_dump, 'w') as f:
                conn = sqlite3.connect(self.db_path)
                for line in conn.iterdump():
                    f.write(f"{line}\n")
                conn.close()
            
            # Create new database from dump
            os.rename(self.db_path, f"{self.db_path}.broken")
            conn = sqlite3.connect(self.db_path)
            
            with open(temp_dump, 'r') as f:
                conn.executescript(f.read())
            
            conn.close()
            os.remove(temp_dump)
            
            # Verify repaired database
            if self.check_database_integrity():
                backup_log.info("Database repair successful")
                return True
            else:
                backup_log.error("Database repair failed")
                return False
                
        except Exception as e:
            backup_log.error(f"Database repair failed: {e}")
            return False

# Global backup manager instance
backup_manager = DatabaseBackupManager()

def create_scheduled_backup():
    """Create a scheduled backup (called periodically)."""
    return backup_manager.create_backup("_scheduled")

def create_emergency_backup():
    """Create an emergency backup (called on corruption detection)."""
    return backup_manager.create_backup("_emergency")

def check_and_repair_database() -> bool:
    """Check database integrity and attempt repair if needed."""
    if not backup_manager.check_database_integrity():
        backup_log.warning("Database corruption detected!")
        
        # Try to repair first
        if backup_manager.repair_database():
            return True
        
        # If repair fails, try to restore from backup
        backups = backup_manager.get_backup_list()
        if backups:
            backup_log.info("Attempting to restore from most recent backup...")
            return backup_manager.restore_from_backup(backups[0]['path'])
        else:
            backup_log.error("No backups available for restoration!")
            return False
    
    return True

async def notify_admins_of_corruption(bot, error_details: str = ""):
    """Notify admins about database corruption."""
    try:
        # Use the existing bug report channel for critical alerts
        BUG_ROUTE_CHANNEL_ID = 1414298686783094785
        
        chan = bot.get_channel(BUG_ROUTE_CHANNEL_ID)
        if not chan:
            chan = await bot.fetch_channel(BUG_ROUTE_CHANNEL_ID)
        
        if chan:
            embed = discord.Embed(
                title="🚨 CRITICAL: Database Corruption Detected",
                description="The bot's database has become corrupted and requires immediate attention.",
                color=discord.Color.red(),
                timestamp=discord.utils.utcnow()
            )
            
            embed.add_field(name="Status", value="Corruption Detected", inline=True)
            embed.add_field(name="Auto-Repair Attempted", value="Yes", inline=True)
            embed.add_field(name="Backup System", value="Active", inline=True)
            
            if error_details:
                embed.add_field(name="Error Details", value=error_details[:1000], inline=False)
            
            embed.add_field(
                name="Immediate Actions Needed",
                value="1. Check bot functionality\n2. Verify data integrity\n3. Monitor for further issues",
                inline=False
            )
            
            await chan.send(embed=embed)
            
    except Exception as e:
        backup_log.error(f"Failed to notify admins of corruption: {e}")

# Auto-backup decorator for critical operations
def with_backup(func):
    """Decorator to create backup before critical database operations."""
    def wrapper(*args, **kwargs):
        # Create backup before operation
        backup_manager.create_backup("_pre_operation")
        
        try:
            return func(*args, **kwargs)
        except Exception as e:
            # If operation failed, check if database got corrupted
            if not backup_manager.check_database_integrity():
                backup_log.error("Database corruption detected after operation!")
                check_and_repair_database()
            raise e
            
    return wrapper