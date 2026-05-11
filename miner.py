#!/usr/bin/env python3
"""
HASH Token GPU Miner for Vast.ai
=================================
Майнер для https://hash256.org — keccak256 PoW на Ethereum mainnet.

Пазл (из whitepaper):
  challenge = keccak256(chainId ‖ contract ‖ miner ‖ epoch)
  valid iff keccak256(challenge ‖ nonce) < currentDifficulty

Использование:
  1. Отредактируй config.py (приватный ключ, RPC)
  2. python miner.py
"""

import os
import sys
import time
import json
import signal
import struct
import logging
import argparse
import subprocess
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor, as_completed

from web3 import Web3
from eth_account import Account
from eth_abi import encode as abi_encode

# ─── Config ──────────────────────────────────────────────────────────────────

from config import (
    RPC_URL,
    PRIVATE_KEY,
    CONTRACT_ADDRESS,
    CHAIN_ID,
    GPU_THREADS,
    GPU_BLOCKS,
    USE_GPU,
    GAS_LIMIT,
    MAX_PRIORITY_FEE_GWEI,
    CHECK_INTERVAL_SEC,
)

# ─── Logging ─────────────────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s │ %(levelname)-7s │ %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("hash-miner")

# ─── ABI (минимальный — дополни после верификации контракта на Etherscan) ────
#
# ВАЖНО: Точные имена функций могут отличаться.
# Проверь ABI на Etherscan после верификации контракта.
# Ниже — предполагаемый ABI на основе whitepaper.
#
# Если контракт ещё не верифицирован, используй:
#   cast abi-decode / cast 4byte-decode
# или декомпилируй через dedaub.com / heimdall
#

MINER_ABI = json.loads("""[
    {
        "name": "mine",
        "type": "function",
        "stateMutability": "nonpayable",
        "inputs": [{"name": "nonce", "type": "uint256"}],
        "outputs": []
    },
    {
        "name": "currentDifficulty",
        "type": "function",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"name": "", "type": "uint256"}]
    },
    {
        "name": "currentEpoch",
        "type": "function",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"name": "", "type": "uint256"}]
    },
    {
        "name": "totalMints",
        "type": "function",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"name": "", "type": "uint256"}]
    },
    {
        "name": "miningOpen",
        "type": "function",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"name": "", "type": "bool"}]
    }
]""")

# ─── Web3 setup ──────────────────────────────────────────────────────────────

w3 = Web3(Web3.HTTPProvider(RPC_URL))
account = Account.from_key(PRIVATE_KEY)
MINER_ADDRESS = account.address
contract = w3.eth.contract(
    address=Web3.to_checksum_address(CONTRACT_ADDRESS),
    abi=MINER_ABI,
)

log.info(f"Miner address : {MINER_ADDRESS}")
log.info(f"Contract      : {CONTRACT_ADDRESS}")
log.info(f"Chain ID      : {CHAIN_ID}")
log.info(f"RPC           : {RPC_URL}")
log.info(f"GPU mode      : {'ON' if USE_GPU else 'OFF (CPU fallback)'}")


# ─── Challenge computation ───────────────────────────────────────────────────

def compute_challenge(chain_id: int, contract_addr: str, miner_addr: str, epoch: int) -> bytes:
    """
    challenge = keccak256(chainId ‖ contract ‖ miner ‖ epoch)
    
    Паковка: abi.encodePacked(uint256, address, address, uint256)
    = 32 bytes + 20 bytes + 20 bytes + 32 bytes = 104 bytes
    
    ВНИМАНИЕ: Точный формат паковки может отличаться!
    Проверь исходник контракта. Возможные варианты:
      - abi.encodePacked (без паддинга)
      - abi.encode (с паддингом до 32 байт)
    """
    packed = (
        chain_id.to_bytes(32, "big")
        + bytes.fromhex(contract_addr[2:].lower())   # 20 bytes
        + bytes.fromhex(miner_addr[2:].lower())       # 20 bytes
        + epoch.to_bytes(32, "big")
    )
    return Web3.keccak(packed)


# ─── CPU fallback miner ─────────────────────────────────────────────────────

def cpu_mine(challenge: bytes, difficulty: int, start_nonce: int, count: int) -> int | None:
    """Перебор nonce на CPU (медленный fallback)."""
    from Crypto.Hash import keccak as pycryptodome_keccak

    for i in range(count):
        nonce = start_nonce + i
        preimage = challenge + nonce.to_bytes(32, "big")
        h = Web3.keccak(preimage)
        if int.from_bytes(h, "big") < difficulty:
            return nonce
    return None


# ─── GPU miner (вызов CUDA бинарника) ───────────────────────────────────────

CUDA_BINARY = Path(__file__).parent / "keccak_miner"

def gpu_mine(challenge: bytes, difficulty: int, start_nonce: int) -> int | None:
    """
    Вызывает скомпилированный CUDA-бинарник keccak_miner.
    Аргументы: challenge_hex difficulty_hex start_nonce gpu_threads gpu_blocks
    Stdout: найденный nonce (или "NOTFOUND")
    """
    if not CUDA_BINARY.exists():
        log.error(f"CUDA binary not found at {CUDA_BINARY}")
        log.error("Compile: nvcc -O3 -o keccak_miner keccak_miner.cu")
        sys.exit(1)

    challenge_hex = challenge.hex()
    difficulty_hex = hex(difficulty)

    cmd = [
        str(CUDA_BINARY),
        challenge_hex,
        difficulty_hex,
        str(start_nonce),
        str(GPU_THREADS),
        str(GPU_BLOCKS),
    ]

    log.debug(f"GPU cmd: {' '.join(cmd)}")

    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=300
        )
        output = result.stdout.strip()

        if output and output != "NOTFOUND":
            nonce = int(output)
            log.info(f"GPU found nonce: {nonce}")
            return nonce
        else:
            return None

    except subprocess.TimeoutExpired:
        log.warning("GPU solver timed out")
        return None
    except Exception as e:
        log.error(f"GPU solver error: {e}")
        return None


# ─── Transaction submission ──────────────────────────────────────────────────

def submit_solution(nonce: int) -> str | None:
    """Отправляет mine(nonce) транзакцию в контракт."""
    try:
        # Получаем текущие параметры газа
        base_fee = w3.eth.get_block("latest")["baseFeePerGas"]
        priority_fee = Web3.to_wei(MAX_PRIORITY_FEE_GWEI, "gwei")
        max_fee = base_fee * 2 + priority_fee

        tx = contract.functions.mine(nonce).build_transaction({
            "from": MINER_ADDRESS,
            "nonce": w3.eth.get_transaction_count(MINER_ADDRESS),
            "gas": GAS_LIMIT,
            "maxFeePerGas": max_fee,
            "maxPriorityFeePerGas": priority_fee,
            "chainId": CHAIN_ID,
        })

        signed = account.sign_transaction(tx)
        tx_hash = w3.eth.send_raw_transaction(signed.raw_transaction)
        log.info(f"TX sent: {tx_hash.hex()}")

        # Ждём подтверждения
        receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=120)
        if receipt["status"] == 1:
            log.info(f"✅ MINED! Block: {receipt['blockNumber']}, Gas: {receipt['gasUsed']}")
            return tx_hash.hex()
        else:
            log.warning(f"❌ TX reverted. Block: {receipt['blockNumber']}")
            return None

    except Exception as e:
        log.error(f"TX error: {e}")
        return None


# ─── Read contract state ─────────────────────────────────────────────────────

def get_state() -> dict:
    """Читает текущее состояние контракта."""
    try:
        difficulty = contract.functions.currentDifficulty().call()
        epoch = contract.functions.currentEpoch().call()
        total_mints = contract.functions.totalMints().call()

        # Проверяем, открыт ли майнинг
        try:
            mining_open = contract.functions.miningOpen().call()
        except Exception:
            mining_open = True  # Если функции нет — предполагаем открыт

        return {
            "difficulty": difficulty,
            "epoch": epoch,
            "total_mints": total_mints,
            "mining_open": mining_open,
        }
    except Exception as e:
        log.error(f"Failed to read contract state: {e}")
        return None


# ─── Main loop ───────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="HASH Token GPU Miner")
    parser.add_argument("--cpu", action="store_true", help="Force CPU mining")
    parser.add_argument("--dry-run", action="store_true", help="Find nonce but don't submit TX")
    parser.add_argument("--batch", type=int, default=2**28, help="Nonces per GPU batch")
    args = parser.parse_args()

    use_gpu = USE_GPU and not args.cpu

    log.info("=" * 60)
    log.info("  HASH Token Miner — https://hash256.org")
    log.info("=" * 60)

    nonce_offset = int.from_bytes(os.urandom(8), "big")  # random start
    total_found = 0
    total_hashes = 0

    while True:
        # 1. Читаем состояние контракта
        state = get_state()
        if state is None:
            log.warning("Can't read state, retrying in 10s...")
            time.sleep(10)
            continue

        if not state["mining_open"]:
            log.info("⏳ Mining not open yet. Waiting...")
            time.sleep(30)
            continue

        difficulty = state["difficulty"]
        epoch = state["epoch"]
        era = state["total_mints"] // 100_000
        reward = 100 / (2 ** era)

        log.info(f"Epoch: {epoch} | Difficulty: {hex(difficulty)[:20]}... | "
                 f"Mints: {state['total_mints']} | Era: {era} | Reward: {reward} HASH")

        # 2. Вычисляем challenge
        challenge = compute_challenge(CHAIN_ID, CONTRACT_ADDRESS, MINER_ADDRESS, epoch)
        log.info(f"Challenge: {challenge.hex()[:32]}...")

        # 3. Ищем nonce
        start_time = time.time()
        found_nonce = None

        if use_gpu:
            found_nonce = gpu_mine(challenge, difficulty, nonce_offset)
            nonce_offset += args.batch
            total_hashes += args.batch
        else:
            # CPU: перебираем пачками по 1M
            batch_size = 1_000_000
            for batch_start in range(0, args.batch, batch_size):
                found_nonce = cpu_mine(
                    challenge, difficulty, nonce_offset + batch_start, batch_size
                )
                total_hashes += batch_size
                if found_nonce is not None:
                    break

            nonce_offset += args.batch

        elapsed = time.time() - start_time
        rate = total_hashes / max(elapsed, 0.001)

        if found_nonce is not None:
            log.info(f"🎯 Found valid nonce: {found_nonce} ({elapsed:.1f}s, {rate:.0f} H/s)")

            # Верифицируем локально
            preimage = challenge + found_nonce.to_bytes(32, "big")
            h = Web3.keccak(preimage)
            h_int = int.from_bytes(h, "big")

            if h_int < difficulty:
                log.info(f"✓ Local verification passed: {h.hex()[:32]}...")

                if not args.dry_run:
                    tx = submit_solution(found_nonce)
                    if tx:
                        total_found += 1
                        log.info(f"Total mined: {total_found} | {total_found * reward} HASH")
                else:
                    log.info("[DRY RUN] Skipping TX submission")
            else:
                log.warning(f"✗ Local verification FAILED — stale epoch?")
        else:
            log.info(f"No nonce found in batch ({elapsed:.1f}s, ~{rate/1e6:.1f} MH/s). Continuing...")

        # Небольшая пауза чтобы не спамить RPC
        time.sleep(CHECK_INTERVAL_SEC)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log.info("\nShutting down...")
        sys.exit(0)
