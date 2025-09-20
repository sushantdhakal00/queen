"""
Litecoin integration module for the Discord bot.
This version uses a hybrid approach: Blockchair for reliable data fetching
and Tatum for robust, API-driven transaction creation and broadcast.
"""

import logging
import time
from decimal import Decimal
from typing import Dict, List, Optional, Tuple

import requests
import bitcoinlib
import base58
import hashlib
from decimal import Decimal
from ecdsa import SigningKey, SECP256k1
from ecdsa.util import sigencode_der_canonize
from bitcoinlib.keys import Key

# Price providers
try:
    from price_providers import fetch_price_sync as _fetch_price_sync
except Exception:
    _fetch_price_sync = None

# Configure logging
log = logging.getLogger("litecoin")


def fetch_utxos_from_blockchair(address: str) -> Optional[List[Dict]]:
    """Fetches UTXOs using the public Blockchair API."""
    try:
        url = f"https://api.blockchair.com/litecoin/dashboards/address/{address}?unspent=true"
        response = requests.get(url, timeout=20)
        response.raise_for_status()
        data = response.json()
        utxo_data = data.get("data", {}).get(address, {}).get("utxo", [])
        if not utxo_data:
            return []

        # FINAL FIX Part 1: Standardize keys to exactly what the Tatum API needs.
        return [
            {
                'txHash': utxo.get('transaction_hash'),
                'index': utxo.get('index'),
                'value_litoshi':
                utxo.get('value')  # Keep value in litoshis for our own sum
            } for utxo in utxo_data
        ]
    except Exception as e:
        log.error(
            f"Critical error fetching UTXOs from Blockchair for {address}: {e}"
        )
        return None


def get_balance_ltc(address: str) -> Optional[Decimal]:
    """Return confirmed balance for an address by summing UTXOs (in LTC)."""
    try:
        utxos = fetch_utxos_from_blockchair(address)
        if utxos is None:
            return None
        total_litoshi = sum(int(utxo.get("value_litoshi", 0)) for utxo in utxos)
        return Decimal(total_litoshi) / Decimal(10**8)
    except Exception as e:
        log.warning(f"Failed to fetch LTC balance for {address}: {e}")
        return None


def normalize_wif(wif: str) -> Optional[str]:
    """Return a compressed 52-char WIF for Litecoin if possible.
    Accepts WIF (51/52) or raw hex (64) and converts to proper WIF.
    """
    try:
        if not isinstance(wif, str) or not wif.strip():
            return None
        w = wif.strip()
        # Try direct import
        try:
            k = Key(w, network='litecoin')
            # bitcoinlib Key.wif() returns the canonical WIF (same compression as input)
            out = k.wif()
            if isinstance(out, str) and len(out) == 52:
                return out
            # If uncompressed (51), convert to compressed form
            try:
                return to_compressed_wif(out)
            except Exception:
                return out
        except Exception:
            pass
        # Try hex-encoded 32-byte private key
        try:
            raw = bytes.fromhex(w)
            if len(raw) == 32:
                k = Key(import_key=raw, network='litecoin')
                out = k.wif()
                if len(out) == 52:
                    return out
                return to_compressed_wif(out)
        except Exception:
            pass
    except Exception:
        return None
    return None


def derive_address_from_wif(wif: str) -> Optional[str]:
    try:
        k = Key(wif, network='litecoin')
        return k.address()
    except Exception:
        return None


def to_compressed_wif(wif_in: str) -> Optional[str]:
    """Convert a WIF (51/52) to a 52-char compressed WIF.
    If already compressed, returns input. Returns None on failure.
    """
    try:
        raw = base58.b58decode(wif_in)
        # raw: prefix(1) + key(32) [+ 0x01] + checksum(4)
        if len(raw) not in (37, 38):
            return None
        prefix = raw[0:1]
        key = raw[1:33]
        if len(raw) == 38 and raw[33] == 0x01:
            return wif_in  # already compressed
        payload = prefix + key + b"\x01"
        chk = hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]
        return base58.b58encode(payload + chk).decode("ascii")
    except Exception:
        return None


def to_uncompressed_wif(wif_in: str) -> Optional[str]:
    """Convert a WIF to uncompressed (51-char) WIF form.
    If already uncompressed, returns input. Returns None on failure.
    """
    try:
        raw = base58.b58decode(wif_in)
        if len(raw) not in (37, 38):
            return None
        prefix = raw[0:1]
        key = raw[1:33]
        # remove optional 0x01 compressed flag
        payload = prefix + key
        chk = hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]
        return base58.b58encode(payload + chk).decode("ascii")
    except Exception:
        return None


def _wif_or_hex_to_privkey_bytes(wif_or_hex: str) -> Optional[bytes]:
    try:
        s = (wif_or_hex or "").strip()
        if not s:
            return None
        # hex path
        if all(c in "0123456789abcdefABCDEF" for c in s) and len(s) == 64:
            return bytes.fromhex(s)
        # WIF path
        raw = base58.b58decode(s)
        if len(raw) not in (37, 38):
            return None
        key = raw[1:33]
        return key
    except Exception:
        return None


def derive_addresses_from_privkey(priv_bytes: bytes) -> tuple[str, str]:
    """Return (addr_uncompressed, addr_compressed) for a 32-byte privkey."""
    ku = Key(import_key=priv_bytes, network='litecoin', compressed=False)
    kc = Key(import_key=priv_bytes, network='litecoin', compressed=True)
    return ku.address(), kc.address()


def wif_variants_for_address(wif_or_hex: str, target_addr: Optional[str]) -> tuple[Optional[str], str, str]:
    """
    Given a WIF or hex privkey and a target address, return a WIF that matches the
    target address' pubkey format if possible, along with both derived addresses.
    Returns (selected_wif_or_none, addr_uncompressed, addr_compressed).
    """
    priv = _wif_or_hex_to_privkey_bytes(wif_or_hex)
    if not priv:
        return None, "", ""
    addr_u, addr_c = derive_addresses_from_privkey(priv)
    # Build WIFs
    wu = to_uncompressed_wif(normalize_wif(wif_or_hex) or wif_or_hex) or to_uncompressed_wif(wif_or_hex)
    # Ensure uncompressed
    if not wu:
        try:
            ku = Key(import_key=priv, network='litecoin', compressed=False)
            wu = ku.wif()
        except Exception:
            wu = None
    try:
        kc = Key(import_key=priv, network='litecoin', compressed=True)
        wc = kc.wif()
    except Exception:
        wc = None

    selected = None
    if target_addr:
        if target_addr.strip() == addr_u and wu:
            selected = wu
        elif target_addr.strip() == addr_c and wc:
            selected = wc
    return selected, addr_u, addr_c


class LitecoinRPC:
    """Handles Tatum API communication for deposit scanning and sweeping."""

    def __init__(self, rpc_url: str, api_key: str):
        self.rpc_url = rpc_url
        self.api_key = api_key
        self.session = requests.Session()
        self.session.headers.update({'x-api-key': api_key})

    def get_transactions(self, address: str, limit: int = 50) -> List[Dict]:
        """Get transaction history for an address using Tatum API."""
        try:
            url = f"https://api.tatum.io/v3/litecoin/transaction/address/{address}?pageSize={limit}"
            response = self.session.get(url, timeout=20)
            response.raise_for_status()
            return response.json()
        except Exception as e:
            log.warning(
                f"Failed to get transactions for {address} via Tatum: {e}")
            return []

    def send_sweep_from_utxos(self, from_utxos_with_key: List[Dict],
                              to_outputs: List[Dict]) -> Optional[str]:
        """Uses Tatum's API to build, sign, and broadcast a transaction from specific UTXOs."""
        try:
            url = "https://api.tatum.io/v3/litecoin/transaction"
            payload = {"fromUTXO": from_utxos_with_key, "to": to_outputs}
            log.info(
                f"[LTC SWEEP] Sending explicit UTXO sweep request to Tatum...")
            response = self.session.post(url, json=payload, timeout=45)

            if response.status_code >= 400:
                # bubble up full error for caller to present
                raise RuntimeError(
                    f"Tatum fromUTXO error {response.status_code}: {response.text}")

            response.raise_for_status()
            data = response.json()
            return data.get("txId")

        except Exception as e:
            log.error(f"Tatum fromUTXO sweep API call failed: {e}",
                      exc_info=True)
            return None

    def send_from_address(self,
                          from_address: str,
                          from_private_wif: str,
                          to_address: str,
                          amount_ltc: Decimal) -> Optional[str]:
        """Send LTC from a specific address (house wallet) to a recipient using Tatum.

        Builds, signs (via provided WIF), and broadcasts the transaction via Tatum.
        """
        try:
            if amount_ltc is None or Decimal(str(amount_ltc)) <= Decimal("0"):
                log.error("[LTC SEND] Invalid amount: %s", amount_ltc)
                return None

            url = "https://api.tatum.io/v3/litecoin/transaction"
            payload = {
                "fromAddress": [{
                    "address": from_address,
                    "privateKey": from_private_wif
                }],
                "to": [{
                    "address": to_address,
                    "value": float(round(Decimal(str(amount_ltc)), 8))
                }]
            }
            log.info("[LTC SEND] Tatum fromAddress transaction: %s -> %s (%.8f)",
                     from_address, to_address,
                     float(round(Decimal(str(amount_ltc)), 8)))
            response = self.session.post(url, json=payload, timeout=45)
            if response.status_code >= 400:
                log.error(
                    f"[LTC SEND] Tatum error: {response.status_code} - {response.text}")
                return None
            response.raise_for_status()
            data = response.json()
            return data.get("txId")
        except Exception as e:
            log.error("[LTC SEND] Exception during Tatum call: %s", e,
                      exc_info=True)
            return None


class LitecoinWallet:

    @staticmethod
    def generate_address() -> Tuple[str, str]:
        key = Key(network='litecoin')
        return key.address(), key.wif()

    @staticmethod
    def validate_address(address: str) -> bool:
        """Basic validation for Litecoin addresses (P2PKH/P2SH/Bech32)."""
        try:
            if not isinstance(address, str):
                return False
            addr = address.strip()
            if len(addr) < 26 or len(addr) > 74:
                return False
            # Accept common LTC formats: L/M legacy, 3 (compat), ltc1 bech32
            if addr.lower().startswith("ltc1"):
                return True
            if addr[0] in ("L", "M", "3"):
                return True
            return False
        except Exception:
            return False

    @staticmethod
    def create_and_send_withdrawal(rpc: 'LitecoinRPC',
                                   house_wif: str,
                                   house_address: str,
                                   recipient_address: str,
                                   amount_ltc: Decimal) -> Optional[str]:
        """Create and send an LTC payment from the house wallet to a recipient via Tatum.

        Returns the txid on success, or None on failure.
        """
        try:
            if not LitecoinWallet.validate_address(recipient_address):
                log.error("[LTC SEND] Invalid recipient address: %s",
                          recipient_address)
                return None
            if not LitecoinWallet.validate_address(house_address):
                log.error("[LTC SEND] Invalid house address: %s", house_address)
                return None
            amt = Decimal(str(amount_ltc))
            if amt <= Decimal("0"):
                log.error("[LTC SEND] Non-positive amount: %s", amt)
                return None
            return rpc.send_from_address(house_address, house_wif,
                                         recipient_address, amt)
        except Exception as e:
            log.error("[LTC SEND] Failed to create/send withdrawal: %s", e,
                      exc_info=True)
            return None

    @staticmethod
    def send_amount_via_utxo(rpc: 'LitecoinRPC',
                             from_wif: str,
                             from_address: str,
                             to_address: str,
                             amount_ltc: Decimal) -> Optional[str]:
        """
        Fallback path for legacy (uncompressed) addresses:
        - Fetch UTXOs for from_address
        - Select enough UTXOs to cover amount + rough fee
        - Build fromUTXO payload with change back to from_address
        - Broadcast via Tatum fromUTXO endpoint
        """
        try:
            if amount_ltc is None or Decimal(str(amount_ltc)) <= Decimal("0"):
                return None

            utxos = fetch_utxos_from_blockchair(from_address) or []
            if not utxos:
                log.info(f"[LTC SEND FBU] No UTXOs for {from_address}")
                return None

            amount_litoshi = int(Decimal(str(amount_ltc)) * Decimal(10**8))
            # Rough fee headroom when selecting inputs; and a fixed fee we subtract from change output
            FEE_BUFFER = 80000
            FIXED_FEE_LITOSHIS = 30000
            selected = []
            total = 0
            # Greedy selection (largest-first to reduce inputs/fee)
            for u in sorted(utxos, key=lambda x: int(x.get('value_litoshi', 0)), reverse=True):
                selected.append(u)
                total += int(u.get('value_litoshi', 0))
                if total >= amount_litoshi + FEE_BUFFER:
                    break
            if total < amount_litoshi + 546:
                return None

            change = total - amount_litoshi - FIXED_FEE_LITOSHIS
            # Ensure we leave fee headroom and avoid negative change
            if change <= 0:
                return None

            from_utxos_with_key = [{
                "txHash": str(u['txHash']),
                "index": int(u['index']),
                "privateKey": str(from_wif)
            } for u in selected]

            to_outputs = [{
                "address": str(to_address),
                "value": float(round(Decimal(str(amount_ltc)), 8))
            }]
            ch_ltc = Decimal(change) / Decimal(10**8)
            # skip tiny dust change
            if ch_ltc > Decimal("0.00001000"):
                to_outputs.append({
                    "address": str(from_address),
                    "value": float(round(ch_ltc, 8))
                })

            txid = rpc.send_sweep_from_utxos(from_utxos_with_key, to_outputs)
            return txid
        except Exception as e:
            log.error(f"[LTC SEND FBU] Error building UTXO-based send: {e}", exc_info=True)
            return None

    @staticmethod
    def create_and_send_sweep(rpc: 'LitecoinRPC', user_wif: str,
                              house_address: str) -> Optional[str]:
        """Sweep all UTXOs from a user LW/legacy address to the house address via Tatum fromUTXO."""
        user_key = None
        try:
            user_key = Key(user_wif, network='litecoin')
            user_address = user_key.address()
            log.info(f"[LTC SWEEP] Checking address: {user_address}")

            utxos = fetch_utxos_from_blockchair(user_address)
            if utxos is None or not utxos:
                log.info(f"[LTC SWEEP] No UTXOs found for {user_address}.")
                return None

            total_input_value = sum(utxo['value_litoshi'] for utxo in utxos)
            FIXED_FEE_LITOSHIS = 30000
            sweep_amount_litoshi = total_input_value - FIXED_FEE_LITOSHIS

            if sweep_amount_litoshi <= 546:
                log.info(
                    f"[LTC SWEEP] Balance of {total_input_value} litoshis is too low to sweep after fee."
                )
                return None

            sweep_amount_ltc = sweep_amount_litoshi / 10**8

            from_utxos_with_key = []
            for utxo in utxos:
                from_utxos_with_key.append({
                    "txHash": utxo['txHash'],
                    "index": utxo['index'],
                    "privateKey": user_wif
                })

            to_outputs = [{
                "address": house_address,
                "value": sweep_amount_ltc
            }]

            txid = rpc.send_sweep_from_utxos(from_utxos_with_key, to_outputs)
            return txid

        except Exception as e:
            addr_str = user_key.address() if user_key else "unknown"
            log.error(
                f"[LTC SWEEP] Sweep process failed for address {addr_str}: {e}",
                exc_info=True)
            return None


def blockcypher_sweep_legacy_to_compressed(token: str,
                                           from_wif_uncompressed_or_hex: str,
                                           to_address: str,
                                           fee_rate_sat_per_byte: int = 25) -> Optional[str]:
    """
    One-time sweep for legacy LW... address to compressed LU... twin using BlockCypher txs/new+send.
    Signs locally with the uncompressed key.
    Returns tx hash on success, or None.
    """
    try:
        priv = _wif_or_hex_to_privkey_bytes(from_wif_uncompressed_or_hex)
        if not priv:
            log.error("[BC SWEEP] Invalid private key material")
            return None

        # Derive uncompressed address (source) and ensure to_address is not the same format
        addr_u, addr_c = derive_addresses_from_privkey(priv)
        from_address = addr_u
        if not to_address:
            to_address = addr_c

        utxos = fetch_utxos_from_blockchair(from_address) or []
        if not utxos:
            log.info(f"[BC SWEEP] No UTXOs to sweep on {from_address}")
            return None

        # Largest-first selection
        selected = []
        total = 0
        for u in sorted(utxos, key=lambda x: int(x.get('value_litoshi', 0)), reverse=True):
            selected.append(u)
            total += int(u.get('value_litoshi', 0))

        # Estimate fee
        num_in = len(selected)
        num_out = 1  # single output
        est_vbytes = num_in * 148 + num_out * 34 + 10
        est_fee = est_vbytes * int(fee_rate_sat_per_byte)
        send_value = total - est_fee
        if send_value <= 0:
            log.error("[BC SWEEP] Insufficient to cover estimated fee")
            return None

        # Build tx skeleton (explicit prevouts)
        url_new = f"https://api.blockcypher.com/v1/ltc/main/txs/new?token={token}"
        inputs = [{
            "prev_hash": str(u['txHash']),
            "output_index": int(u['index']),
            "addresses": [from_address],
            "script_type": "pay-to-pubkey-hash",
        } for u in selected]
        outputs = [{
            "addresses": [to_address],
            "value": int(send_value)
        }]
        skel_req = {
            "inputs": inputs,
            "outputs": outputs,
            "preference": "high",
        }
        r = requests.post(url_new, json=skel_req, timeout=30)
        if r.status_code >= 400:
            log.error(f"[BC SWEEP] new error {r.status_code}: {r.text}")
            return None
        skel = r.json()
        tosign = skel.get("tosign", [])
        if not tosign:
            log.error("[BC SWEEP] No tosign returned")
            return None

        # Sign each hash with uncompressed pubkey
        sk = SigningKey.from_string(priv, curve=SECP256k1)
        # Uncompressed pubkey (04 + X + Y)
        k_u = bitcoinlib.keys.Key(import_key=priv, network='litecoin', compressed=False)
        pubhex = k_u.public_hex
        signatures = [sk.sign_digest(bytes.fromhex(h), sigencode=sigencode_der_canonize).hex() for h in tosign]
        pubkeys = [pubhex for _ in tosign]

        skel['signatures'] = signatures
        skel['pubkeys'] = pubkeys

        # Broadcast
        url_send = f"https://api.blockcypher.com/v1/ltc/main/txs/send?token={token}"
        rs = requests.post(url_send, json=skel, timeout=30)
        if rs.status_code >= 400:
            log.error(f"[BC SWEEP] send error {rs.status_code}: {rs.text}")
            return None
        js = rs.json()
        tx = js.get('tx') or {}
        h = tx.get('hash') or js.get('tx_hash') or js.get('hash')
        if not h:
            log.error(f"[BC SWEEP] unexpected send response: {js}")
            return None
        log.info(f"[BC SWEEP] Sweep sent {send_value/1e8:.8f} LTC from {from_address} to {to_address} (tx {h})")
        return str(h)
    except Exception as e:
        log.error(f"[BC SWEEP] Exception: {e}", exc_info=True)
        return None


class LitecoinDepositScanner:

    def __init__(self, rpc: LitecoinRPC):
        self.rpc = rpc

    def scan_address(self,
                     address: str,
                     last_txid: Optional[str] = None) -> List[Dict]:
        try:
            transactions = self.rpc.get_transactions(address, 50)
            deposits = []
            for tx in transactions:
                txid = tx.get("hash")
                if last_txid and txid == last_txid:
                    break
                for output in tx.get("outputs", []):
                    if output.get("address") == address:
                        amount = Decimal(output.get("value", "0"))
                        if amount > 0:
                            deposits.append({
                                "txid":
                                txid,
                                "amount":
                                amount,
                                "confirmations":
                                tx.get("confirmations", 0)
                            })
                            break
            return deposits
        except Exception as e:
            log.error(f"Failed to scan address {address}: {e}")
            return []


def fetch_ltc_price() -> Optional[Decimal]:
    if _fetch_price_sync is None: return None
    try:
        val = _fetch_price_sync("litecoin", "usd")
        return Decimal(str(val)) if val is not None else None
    except Exception as e:
        log.warning(f"Failed to fetch LTC price via providers: {e}")
        return None


def calculate_lc_amount(ltc_amount: Decimal, ltc_price: Decimal,
                        sol_price: Decimal) -> Decimal:
    if not ltc_price or not sol_price:
        return Decimal("0")
    usd_value = ltc_amount * ltc_price
    sol_value = usd_value / sol_price
    lc_amount = sol_value / Decimal("0.001")
    return lc_amount
