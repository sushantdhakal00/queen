# Solana-Powered Discord Bot

A fast, production-ready Discord bot integrating Solana for deposits, on-chain insights, and tokenized mini-games — secured with TOTP 2FA and an interactive UX.  
**Profit generated:** $700+ across live deployments.

---

## 🚀 Why This Bot

- **Solana-native flows:** SOL deposits, activity tracking, and on-chain–linked rewards for sticky server economies.  
- **Proven traction:** Over $700 cumulative profit validating utility and mini-game revenue loops.  
- **Smooth UX:** Async commands, rich embeds, pagination, and DM-first secure flows.

---

## ⚡ Solana Integration

**Deposit Tracking**  
Tracks total SOL deposited, last deposit signature, and recent activity windows to power streaks and quests.

**User Mapping**  
Associates Discord users with balances and actions for wagers, lotteries, and Battle Royale rewards.

**Dashboards**  
Displays server economy summaries: deposit volume, top depositors, and net P/L distribution.

---

## 🧩 Features

### 2FA Security
- Staged TOTP secret issuance  
- DM-delivered QR + backup codes  
- Replay-guarded verification on enable  

### Dog Command
- Random images by breed or sub-breed  
- Rich embeds, pagination, and owner-only DM save  

### Battle Royale Scaffolding
- Create, join, and list battles  
- Async event loop hooks for future expansions  

### Economy Insights
- Circulating balances and wager totals  
- Whale/minnow counts and P/L metrics for community ops  

---

## 💬 Commands

### 2FA

!generate 2FA        # DMs QR/secret and backup codes
!enable 2FA <code>   # Verifies against staged secret and activates
!disable 2FA <code>  # Requires valid TOTP to disable
```bash
