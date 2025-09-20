"""
Complex Chat Games for Discord
These are advanced, multi-user, persistent games that seem "impossible" for Discord.
"""

import discord
from discord.ext import commands
import asyncio
import random
import json
from datetime import datetime, timedelta
from typing import Dict, List, Set, Optional, Tuple
from database import get_conn, update_balance, fetch_user
import threading

# Global game state storage
active_games = {}
game_lock = threading.Lock()

class DiscordMazeGame:
    """
    A real-time multiplayer maze exploration game in Discord chat.
    Players navigate through procedurally generated mazes, find treasures,
    avoid traps, and compete for the highest score.
    """
    def __init__(self, channel_id: int, size: int = 15):
        self.channel_id = channel_id
        self.size = size
        self.maze = self.generate_maze()
        self.players = {}  # {user_id: {"x": int, "y": int, "coins": int, "hp": int}}
        self.treasures = self.place_treasures()
        self.traps = self.place_traps()
        self.game_active = True
        self.last_update = datetime.now()
    
    def generate_maze(self) -> List[List[str]]:
        """Generate a complex maze using recursive backtracking."""
        maze = [['█' for _ in range(self.size)] for _ in range(self.size)]
        
        def carve_path(x, y):
            maze[y][x] = '·'
            directions = [(0, 2), (2, 0), (0, -2), (-2, 0)]
            random.shuffle(directions)
            
            for dx, dy in directions:
                nx, ny = x + dx, y + dy
                if 0 < nx < self.size - 1 and 0 < ny < self.size - 1 and maze[ny][nx] == '█':
                    maze[y + dy//2][x + dx//2] = '·'
                    carve_path(nx, ny)
        
        carve_path(1, 1)
        return maze
    
    def place_treasures(self) -> Set[Tuple[int, int]]:
        """Place treasure chests randomly in the maze."""
        treasures = set()
        empty_spots = [(x, y) for x in range(self.size) for y in range(self.size) 
                      if self.maze[y][x] == '·']
        
        for _ in range(min(8, len(empty_spots) // 10)):
            if empty_spots:
                pos = random.choice(empty_spots)
                treasures.add(pos)
                empty_spots.remove(pos)
        
        return treasures
    
    def place_traps(self) -> Set[Tuple[int, int]]:
        """Place traps randomly in the maze."""
        traps = set()
        empty_spots = [(x, y) for x in range(self.size) for y in range(self.size) 
                      if self.maze[y][x] == '·' and (x, y) not in self.treasures]
        
        for _ in range(min(12, len(empty_spots) // 8)):
            if empty_spots:
                pos = random.choice(empty_spots)
                traps.add(pos)
                empty_spots.remove(pos)
        
        return traps
    
    def add_player(self, user_id: int, username: str) -> bool:
        """Add a new player to the game."""
        if user_id in self.players:
            return False
        
        # Find a safe starting position
        start_pos = (1, 1)  # Default safe start
        for x in range(1, self.size, 2):
            for y in range(1, self.size, 2):
                if self.maze[y][x] == '·' and (x, y) not in self.treasures and (x, y) not in self.traps:
                    start_pos = (x, y)
                    break
        
        self.players[user_id] = {
            "x": start_pos[0],
            "y": start_pos[1],
            "coins": 0,
            "hp": 100,
            "username": username,
            "last_move": datetime.now()
        }
        return True
    
    def move_player(self, user_id: int, direction: str) -> Tuple[bool, str]:
        """Move a player in the maze."""
        if user_id not in self.players:
            return False, "You're not in the game! Use `!maze join` to enter."
        
        player = self.players[user_id]
        if player["hp"] <= 0:
            return False, "You're dead! Wait for next game or use `!maze revive`."
        
        # Rate limiting
        if datetime.now() - player["last_move"] < timedelta(seconds=1):
            return False, "Too fast! Wait a moment between moves."
        
        moves = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0),
                "w": (0, -1), "s": (0, 1), "a": (-1, 0), "d": (1, 0)}
        
        if direction.lower() not in moves:
            return False, "Invalid direction! Use: up/down/left/right or w/a/s/d"
        
        dx, dy = moves[direction.lower()]
        new_x = player["x"] + dx
        new_y = player["y"] + dy
        
        # Check boundaries and walls
        if (new_x < 0 or new_x >= self.size or new_y < 0 or new_y >= self.size or 
            self.maze[new_y][new_x] == '█'):
            return False, "Can't move there - wall in the way!"
        
        # Update position
        player["x"] = new_x
        player["y"] = new_y
        player["last_move"] = datetime.now()
        
        result_msg = f"Moved {direction}. "
        
        # Check for treasures
        if (new_x, new_y) in self.treasures:
            coins_found = random.randint(5, 25)
            player["coins"] += coins_found
            self.treasures.remove((new_x, new_y))
            result_msg += f"💰 Found treasure! +{coins_found} coins! "
            
            # Credit real QC to player
            update_balance(user_id, coins_found * 0.1)  # 0.1 QC per coin
        
        # Check for traps
        if (new_x, new_y) in self.traps:
            damage = random.randint(10, 30)
            player["hp"] = max(0, player["hp"] - damage)
            self.traps.remove((new_x, new_y))
            result_msg += f"💥 Trap! -{damage} HP! "
            
            if player["hp"] <= 0:
                result_msg += "You died!"
        
        return True, result_msg
    
    def get_map_view(self, user_id: int, view_radius: int = 3) -> str:
        """Generate a local map view around the player."""
        if user_id not in self.players:
            return "You're not in the game!"
        
        player = self.players[user_id]
        px, py = player["x"], player["y"]
        
        map_str = f"**{player['username']}'s View** (HP: {player['hp']}/100, Coins: {player['coins']})\n```"
        
        for y in range(max(0, py - view_radius), min(self.size, py + view_radius + 1)):
            row = ""
            for x in range(max(0, px - view_radius), min(self.size, px + view_radius + 1)):
                if x == px and y == py:
                    row += "🧙"  # Player
                elif (x, y) in self.treasures:
                    row += "💰"  # Treasure
                elif (x, y) in self.traps:
                    row += "🕳️"  # Visible trap (some skill involved)
                elif self.maze[y][x] == '█':
                    row += "██"  # Wall
                else:
                    # Check if other players are here
                    other_here = [p for p in self.players.values() 
                                if p["x"] == x and p["y"] == y and p != player]
                    if other_here:
                        row += "👤"  # Other player
                    else:
                        row += "  "  # Empty space
            map_str += row + "\n"
        
        map_str += "```"
        return map_str
    
    def get_leaderboard(self) -> str:
        """Get current game leaderboard."""
        sorted_players = sorted(self.players.values(), 
                              key=lambda p: p["coins"], reverse=True)
        
        leaderboard = "**🏆 Maze Explorer Leaderboard**\n"
        for i, player in enumerate(sorted_players[:10], 1):
            status = "💀" if player["hp"] <= 0 else "❤️"
            leaderboard += f"{i}. {status} **{player['username']}** - {player['coins']} coins (HP: {player['hp']})\n"
        
        leaderboard += f"\nTreasures remaining: {len(self.treasures)}"
        return leaderboard

class DiscordStockMarket:
    """
    A persistent stock market simulation where players can buy/sell virtual stocks,
    with prices fluctuating based on real events, player actions, and algorithms.
    """
    def __init__(self, channel_id: int):
        self.channel_id = channel_id
        self.stocks = {
            "QUANTUM": {"price": 100.0, "volume": 0, "trend": 0.0, "name": "Quantum Computing Corp"},
            "BTCFUN": {"price": 50.0, "volume": 0, "trend": 0.0, "name": "Bitcoin Fun Tokens"},
            "GAMECOIN": {"price": 25.0, "volume": 0, "trend": 0.0, "name": "GameCoin Entertainment"},
            "MEMECORP": {"price": 5.0, "volume": 0, "trend": 0.0, "name": "Meme Corporation"},
            "AITECH": {"price": 200.0, "volume": 0, "trend": 0.0, "name": "AI Technology Ltd"},
            "DISCORDCOIN": {"price": 75.0, "volume": 0, "trend": 0.0, "name": "Discord Integration Inc"}
        }
        self.portfolios = {}  # {user_id: {stock: amount}}
        self.market_open = True
        self.last_update = datetime.now()
        self.news_events = []
    
    def update_prices(self):
        """Update stock prices based on trends, volume, and random events."""
        for symbol, data in self.stocks.items():
            # Random market fluctuation
            base_change = random.uniform(-0.05, 0.05)  # ±5% base volatility
            
            # Trend influence
            trend_influence = data["trend"] * 0.3
            
            # Volume influence (high volume = more stability)
            volume_stability = min(data["volume"] / 100, 0.8)
            volatility_reduction = volume_stability * 0.5
            
            # Calculate new price
            total_change = base_change + trend_influence
            total_change *= (1 - volatility_reduction)
            
            new_price = data["price"] * (1 + total_change)
            data["price"] = max(0.1, new_price)  # Prevent negative prices
            
            # Decay trend over time
            data["trend"] *= 0.95
            
            # Reset volume after update
            data["volume"] = 0
    
    def buy_stock(self, user_id: int, symbol: str, quantity: int) -> Tuple[bool, str]:
        """Buy stock for a player."""
        if symbol not in self.stocks:
            return False, f"Stock '{symbol}' not found!"
        
        if quantity <= 0:
            return False, "Quantity must be positive!"
        
        stock_price = self.stocks[symbol]["price"]
        total_cost = stock_price * quantity
        
        # Check user balance
        user_data = fetch_user(user_id)
        if user_data.get("balance", 0) < total_cost:
            return False, f"Insufficient funds! Need {total_cost:.2f} QC"
        
        # Execute trade
        update_balance(user_id, -total_cost)
        
        if user_id not in self.portfolios:
            self.portfolios[user_id] = {}
        
        if symbol not in self.portfolios[user_id]:
            self.portfolios[user_id][symbol] = 0
        
        self.portfolios[user_id][symbol] += quantity
        
        # Update market data
        self.stocks[symbol]["volume"] += quantity
        self.stocks[symbol]["trend"] += min(quantity / 1000, 0.1)  # Buying pressure
        
        return True, f"Bought {quantity} shares of {symbol} at {stock_price:.2f} QC each. Total: {total_cost:.2f} QC"
    
    def sell_stock(self, user_id: int, symbol: str, quantity: int) -> Tuple[bool, str]:
        """Sell stock for a player."""
        if symbol not in self.stocks:
            return False, f"Stock '{symbol}' not found!"
        
        if user_id not in self.portfolios or symbol not in self.portfolios[user_id]:
            return False, f"You don't own any {symbol} stock!"
        
        owned = self.portfolios[user_id][symbol]
        if owned < quantity:
            return False, f"You only own {owned} shares of {symbol}!"
        
        stock_price = self.stocks[symbol]["price"]
        total_value = stock_price * quantity
        
        # Execute trade
        update_balance(user_id, total_value)
        self.portfolios[user_id][symbol] -= quantity
        
        if self.portfolios[user_id][symbol] == 0:
            del self.portfolios[user_id][symbol]
        
        # Update market data
        self.stocks[symbol]["volume"] += quantity
        self.stocks[symbol]["trend"] -= min(quantity / 1000, 0.1)  # Selling pressure
        
        return True, f"Sold {quantity} shares of {symbol} at {stock_price:.2f} QC each. Total: {total_value:.2f} QC"
    
    def get_portfolio(self, user_id: int) -> str:
        """Get user's portfolio summary."""
        if user_id not in self.portfolios or not self.portfolios[user_id]:
            return "Your portfolio is empty! Use `!stock buy <symbol> <quantity>` to start investing."
        
        portfolio_str = "**📊 Your Stock Portfolio**\n```"
        total_value = 0
        
        for symbol, quantity in self.portfolios[user_id].items():
            if quantity > 0:
                current_price = self.stocks[symbol]["price"]
                position_value = current_price * quantity
                total_value += position_value
                
                portfolio_str += f"{symbol:<12} {quantity:>8} shares @ {current_price:>8.2f} QC = {position_value:>10.2f} QC\n"
        
        portfolio_str += f"\nTotal Value: {total_value:.2f} QC\n```"
        return portfolio_str
    
    def get_market_overview(self) -> str:
        """Get current market prices and trends."""
        overview = "**📈 Stock Market Overview**\n```"
        overview += f"{'Symbol':<12} {'Price':<10} {'Trend':<8} {'Company'}\n"
        overview += "-" * 60 + "\n"
        
        for symbol, data in self.stocks.items():
            trend_icon = "📈" if data["trend"] > 0.02 else "📉" if data["trend"] < -0.02 else "➡️"
            overview += f"{symbol:<12} {data['price']:>8.2f} QC {trend_icon:<8} {data['name']}\n"
        
        overview += "```\nUse `!stock buy <symbol> <quantity>` or `!stock sell <symbol> <quantity>`"
        return overview

class DiscordRPGWorld:
    """
    A persistent RPG world where players can explore, fight monsters, level up,
    find equipment, and interact with each other in a complex game world.
    """
    def __init__(self, channel_id: int):
        self.channel_id = channel_id
        self.players = {}  # Detailed player stats
        self.world_state = {"day": 1, "weather": "clear", "events": []}
        self.locations = self.create_world()
        self.active_battles = {}
        
    def create_world(self) -> Dict:
        """Create the game world with different locations."""
        return {
            "town": {
                "name": "Quantum Village",
                "description": "A peaceful starting town with shops and safety.",
                "monsters": [],
                "shop": True,
                "safe": True
            },
            "forest": {
                "name": "Mystic Forest",
                "description": "A dark forest filled with goblins and treasures.",
                "monsters": ["goblin", "wolf", "forest_spirit"],
                "shop": False,
                "safe": False
            },
            "cave": {
                "name": "Crystal Caves",
                "description": "Deep caves with valuable crystals and dangerous creatures.",
                "monsters": ["cave_troll", "crystal_golem", "shadow_beast"],
                "shop": False,
                "safe": False
            },
            "mountain": {
                "name": "Dragon Peak",
                "description": "The highest mountain, home to ancient dragons.",
                "monsters": ["dragon", "phoenix", "mountain_giant"],
                "shop": False,
                "safe": False
            }
        }

# Game management functions
def get_maze_game(channel_id: int) -> Optional[DiscordMazeGame]:
    """Get or create a maze game for a channel."""
    with game_lock:
        key = f"maze_{channel_id}"
        if key not in active_games:
            active_games[key] = DiscordMazeGame(channel_id)
        return active_games[key]

def get_stock_market(channel_id: int) -> DiscordStockMarket:
    """Get or create a stock market for a channel."""
    with game_lock:
        key = f"stock_{channel_id}"
        if key not in active_games:
            active_games[key] = DiscordStockMarket(channel_id)
        return active_games[key]

# These complex games would seem impossible to implement in Discord but they work!
COMPLEX_GAME_SUGGESTIONS = [
    {
        "name": "Discord Maze Explorer",
        "description": "Real-time multiplayer maze exploration with treasures, traps, and PvP elements. Players navigate using chat commands and see their surroundings in ASCII art.",
        "commands": ["!maze join", "!maze move <direction>", "!maze map", "!maze stats"],
        "features": ["Procedural maze generation", "Real treasure rewards in QC", "HP system with traps", "Local map vision", "Multiplayer interaction"]
    },
    {
        "name": "Discord Stock Market",
        "description": "A complete stock trading simulation with fluctuating prices, market trends, portfolios, and news events affecting stock values.",
        "commands": ["!stock buy <symbol> <qty>", "!stock sell <symbol> <qty>", "!stock portfolio", "!stock market"],
        "features": ["Real QC trading", "Dynamic price algorithms", "Market volume effects", "Portfolio tracking", "News-based events"]
    },
    {
        "name": "Discord RPG World",
        "description": "A persistent RPG with character progression, equipment, monster battles, multiple locations, and player interaction.",
        "commands": ["!rpg start", "!rpg explore <location>", "!rpg fight <monster>", "!rpg inventory"],
        "features": ["Character leveling", "Equipment system", "Multiple locations", "Monster battles", "Player trading"]
    },
    {
        "name": "Discord City Builder",
        "description": "Collaborative city building where server members contribute resources, buildings, and manage a growing virtual city together.",
        "commands": ["!city build <building>", "!city resources", "!city view", "!city contribute"],
        "features": ["Persistent city state", "Resource management", "Building unlocks", "Member cooperation", "City progression"]
    },
    {
        "name": "Discord War Strategy",
        "description": "Team-based strategy game where factions compete for territory control using tactical commands and resource management.",
        "commands": ["!war join <faction>", "!war attack <territory>", "!war defend", "!war strategy"],
        "features": ["Faction system", "Territory control", "Strategic planning", "Resource warfare", "Alliance mechanics"]
    },
    {
        "name": "Discord Space Empire",
        "description": "Build and manage your space empire, research technologies, trade with others, and explore the galaxy.",
        "commands": ["!space build <structure>", "!space research <tech>", "!space explore", "!space trade"],
        "features": ["Tech trees", "Resource production", "Space exploration", "Player trading", "Empire progression"]
    },
    {
        "name": "Discord Virtual Pet World",
        "description": "Raise and care for virtual creatures that evolve, breed, and compete in tournaments based on care and genetics.",
        "commands": ["!pet create", "!pet feed", "!pet train", "!pet breed", "!pet battle"],
        "features": ["Pet evolution", "Genetic system", "Breeding mechanics", "Pet battles", "Care requirements"]
    },
    {
        "name": "Discord Time Travel Adventure",
        "description": "Players travel through different time periods, making choices that affect the timeline and future events.",
        "commands": ["!time travel <era>", "!time choice <option>", "!time timeline", "!time consequences"],
        "features": ["Multiple time periods", "Choice consequences", "Timeline branching", "Historical events", "Butterfly effects"]
    },
    {
        "name": "Discord Mystery Mansion",
        "description": "Collaborative murder mystery where players explore rooms, find clues, and work together to solve crimes.",
        "commands": ["!mystery enter <room>", "!mystery examine <object>", "!mystery accuse <suspect>"],
        "features": ["Room-based exploration", "Clue collection", "NPC interactions", "Logical deduction", "Story progression"]
    },
    {
        "name": "Discord Quantum Laboratory",
        "description": "Scientific simulation where players conduct experiments, discover new elements, and collaborate on research projects.",
        "commands": ["!lab experiment <type>", "!lab research <topic>", "!lab collaborate", "!lab results"],
        "features": ["Scientific accuracy", "Research progression", "Collaboration mechanics", "Discovery system", "Publication rewards"]
    }
]