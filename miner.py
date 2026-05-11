#!/usr/bin/env python3
"""
HASH Token GPU Miner v2
========================
https://hash256.org — keccak256 PoW на Ethereum mainnet.

Пазл (из whitepaper):
  challenge = keccak256(chainId ‖ contract ‖ miner ‖ epoch)
  valid iff keccak256(challenge ‖ nonce) < currentDifficulty

Верифицированные функции контракта (через cast 4byte):
  mine(uint256 nonce)        — 0x4d474898
  currentDifficulty()        — 0x5c062d6c
  totalMiningMinted()        — 0x3271e471
  miningState()              — 0xf06d67bb
  epochBlocksLeft()          — 0x89db6bb3
  EPOCH_BLOCKS()             — 0x74c259c6
  ERA_MINTS()                — 0xbda7172e
  MAX_MINTS_PER_BLOCK()      — 0xe2da2b4f
"""

import os
import sys
import time
import json
import logging
import argparse
import subprocess
from pathlib import Path

from web3 import Web3
from eth_account import Account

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

# ─── ABI (верифицированный через cast 4byte) ─────────────────────────────────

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
        "name": "totalMiningMinted",
        "type": "function",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"name": "", "type": "uint256"}]
    },
    {
        "name": "miningState",
        "type": "function",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"name": "", "type": "uint256"}]
    },
    {
        "name": "epochBlocksLeft",
        "type": "function",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"name": "", "type": "uint256"}]
    },
    {
        "name": "EPOCH_BLOCKS",
        "type": "function",
        "stateMutability": "pure",
        "inputs": [],
        "outputs": [{"name": "", "type": "uint256"}]
    },
    {
        "name": "ERA_MINTS",
        "type": "function",
        "stateMutability": "pure",
        "inputs": [],
        "outputs": [{"name": "", "type": "uint256"}]
    },
    {
        "name": "MAX_MINTS_PER_BLOCK",
        "type": "function",
        "stateMutability": "pure",
        "inputs": [],
        "outputs": [{"name": "", "type": "uint256"}]
    },
    {
        "name": "MINING_SUPPLY",
        "type": "function",
        "stateMutability": "pure",
        "inputs": [],
        "outputs": [{"name": "", "type": "uint256"}]
    },
    {
        "name": "TOTAL_SUPPLY",
        "type": "function",
        "stateMutability": "pure",
        "inputs": [],
        "outputs": [{"name": "", "type": "uint256"}]
    },
    {
        "name": "usedProofs",
        "type": "function",
        "stateMutability": "view",
        "inputs": [{"name": "", "type": "bytes32"}],
        "outputs": [{"name": "", "type": "bool"}]
    },
    {
        "name": "lastAdjustmentMint",
        "type": "function",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"name": "", "type": "uint256"}]
    },
    {
        "name": "lastAdjustmentBlock",
        "type": "function",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"name": "", "type": "uint256"}]
    },
    {
        "name": "balanceOf",
        "type": "function",
        "stateMutability": "view",
        "inputs": [{"name": "", "type": "address"}],
        "outputs": [{"name": "", "type": "uint256"}]
    },
    {
        "name": "symbol",
        "type": "function",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"name": "", "type": "string"}]
    },
    {
        "name": "decimals",
        "type": "function",
        "stateMutability": "pure",
        "inputs": [],
        "outputs": [{"name": "", "type": "uint8"}]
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
log.info(f"RPC           : {RPC_URL[:50]}...")
log.info(f"GPU mode      : {'ON' if USE_GPU else 'OFF (CPU fallback)'}")


# ─── Challenge & epoch computation ───────────────────────────────────────────

def get_current_epoch(block_number: int, epoch_blocks: int = 100) -> int:
    """Эпоха = block_number / EPOCH_BLOCKS."""
    return block_number // epoch_blocks


def compute_challenge(chain_id: int, contract_addr: str, miner_addr: str, epoch: int) -> bytes:
    """
    challenge = keccak256(chainId ‖ contract ‖ miner ‖ epoch)
    Вариант 1: abi.encodePacked — 32 + 20 + 20 + 32 = 104 bytes
    """
    packed = (
        chain_id.to_bytes(32, "big")
        + bytes.fromhex(contract_addr[2:].lower())
        + bytes.fromhex(miner_addr[2:].lower())
        + epoch.to_bytes(32, "big")
    )
    return Web3.keccak(packed)


def compute_challenge_v2(chain_id: int, contract_addr: str, miner_addr: str, epoch: int) -> bytes:
    """
    Вариант 2: abi.encode — все по 32 байта = 128 bytes
    """
    packed = (
        chain_id.to_bytes(32, "big")
        + bytes(12) + bytes.fromhex(contract_addr[2:].lower())
        + bytes(12) + bytes.fromhex(miner_addr[2:].lower())
        + epoch.to_bytes(32, "big")
    )
    return Web3.keccak(packed)


# ─── CPU fallback miner ─────────────────────────────────────────────────────

def cpu_mine(challenge: bytes, difficulty: int, start_nonce: int, count: int) -> int | None:
    for i in range(count):
        nonce = start_nonce + i
        preimage = challenge + nonce.to_bytes(32, "big")
        h = Web3.keccak(preimage)
        if int.from_bytes(h, "big") < difficulty:
            return nonce
    return None


# ─── GPU miner ───────────────────────────────────────────────────────────────

CUDA_BINARY = Path(__file__).parent / "keccak_miner"

def gpu_mine(challenge: bytes, difficulty: int, start_nonce: int) -> int | None:
    if not CUDA_BINARY.exists():
        log.error(f"CUDA binary not found: {CUDA_BINARY}")
        log.error("Compile: nvcc -O3 -arch=sm_86 -o keccak_miner keccak_miner.cu")
        sys.exit(1)

    cmd = [
        str(CUDA_BINARY),
        challenge.hex(),
        hex(difficulty),
        str(start_nonce),
        str(GPU_THREADS),
        str(GPU_BLOCKS),
    ]

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        output = result.stdout.strip()

        if result.returncode != 0 and result.stderr.strip():
            log.warning(f"GPU stderr: {result.stderr.strip()[:200]}")

        if output and output != "NOTFOUND":
            return int(output)
        return None

    except subprocess.TimeoutExpired:
        log.warning("GPU solver timed out")
        return None
    except Exception as e:
        log.error(f"GPU error: {e}")
        return None


# ─── Transaction submission ──────────────────────────────────────────────────

def submit_solution(nonce: int) -> str | None:
    try:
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
            "type": 2,
        })

        signed = account.sign_transaction(tx)
        tx_hash = w3.eth.send_raw_transaction(signed.raw_transaction)
        log.info(f"TX sent: {tx_hash.hex()}")

        receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=120)
        gas_cost = receipt["gasUsed"] * receipt["effectiveGasPrice"] / 1e18

        if receipt["status"] == 1:
            log.info(f"✅ MINED! Block {receipt['blockNumber']} | Gas: {gas_cost:.6f} ETH")
            return tx_hash.hex()
        else:
            log.warning(f"❌ Reverted in block {receipt['blockNumber']} | Gas lost: {gas_cost:.6f} ETH")
            return None

    except Exception as e:
        log.error(f"TX error: {e}")
        return None


# ─── Contract state ──────────────────────────────────────────────────────────

def get_state() -> dict | None:
    try:
        block = w3.eth.get_block("latest")
        block_number = block["number"]
        difficulty = contract.functions.currentDifficulty().call()
        total_minted = contract.functions.totalMiningMinted().call()
        mining_state = contract.functions.miningState().call()
        epoch_blocks_left = contract.functions.epochBlocksLeft().call()
        epoch_blocks = contract.functions.EPOCH_BLOCKS().call()
        epoch = get_current_epoch(block_number, epoch_blocks)

        return {
            "block_number": block_number,
            "difficulty": difficulty,
            "total_minted": total_minted,
            "total_minted_hash": total_minted / 1e18,
            "mining_state": mining_state,
            "epoch": epoch,
            "epoch_blocks": epoch_blocks,
            "epoch_blocks_left": epoch_blocks_left,
        }
    except Exception as e:
        log.error(f"State read failed: {e}")
        return None


# ─── Main loop ───────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="HASH Token GPU Miner v2")
    parser.add_argument("--cpu", action="store_true", help="Force CPU mining")
    parser.add_argument("--dry-run", action="store_true", help="Find nonce but don't submit TX")
    parser.add_argument("--batch", type=int, default=None, help="Nonces per batch")
    parser.add_argument("--v2-challenge", action="store_true",
                        help="Use abi.encode for challenge (try if v1 solutions get reverted)")
    args = parser.parse_args()

    use_gpu = USE_GPU and not args.cpu
    challenge_fn = compute_challenge_v2 if args.v2_challenge else compute_challenge

    if args.batch:
        batch_size = args.batch
    elif use_gpu:
        batch_size = GPU_THREADS * GPU_BLOCKS * 1024
    else:
        batch_size = 5_000_000

    log.info("=" * 60)
    log.info("  HASH Token Miner v2 — https://hash256.org")
    log.info("=" * 60)

    # Баланс
    try:
        hash_bal = contract.functions.balanceOf(MINER_ADDRESS).call() / 1e18
        eth_bal = w3.eth.get_balance(MINER_ADDRESS) / 1e18
        log.info(f"HASH balance  : {hash_bal:.2f}")
        log.info(f"ETH balance   : {eth_bal:.6f}")
    except Exception:
        pass

    nonce_offset = int.from_bytes(os.urandom(8), "big")
    total_hashes = 0
    solutions_found = 0
    last_epoch = -1
    start_time = time.time()

    while True:
        state = get_state()
        if state is None:
            time.sleep(10)
            continue

        # miningState = 0 → active (судя по тому что 1.4M уже намайнено)
        if state["mining_state"] != 0:
            log.info(f"⏳ miningState = {state['mining_state']}, waiting...")
            time.sleep(30)
            continue

        difficulty = state["difficulty"]
        epoch = state["epoch"]

        if epoch != last_epoch:
            log.info(
                f"━━━ Epoch {epoch} | Block {state['block_number']} | "
                f"Difficulty {hex(difficulty)[:24]}... | "
                f"Minted: {state['total_minted_hash']:,.0f} HASH | "
                f"Blocks left: {state['epoch_blocks_left']}"
            )
            last_epoch = epoch

        challenge = challenge_fn(CHAIN_ID, CONTRACT_ADDRESS, MINER_ADDRESS, epoch)

        t0 = time.time()
        found_nonce = None

        if use_gpu:
            found_nonce = gpu_mine(challenge, difficulty, nonce_offset)
            nonce_offset += batch_size
            total_hashes += batch_size
        else:
            cpu_batch = 1_000_000
            for bs in range(0, batch_size, cpu_batch):
                found_nonce = cpu_mine(challenge, difficulty, nonce_offset + bs, cpu_batch)
                total_hashes += cpu_batch
                if found_nonce is not None:
                    break
            nonce_offset += batch_size

        elapsed = time.time() - t0

        if found_nonce is not None:
            # Verify
            preimage = challenge + found_nonce.to_bytes(32, "big")
            h = Web3.keccak(preimage)
            if int.from_bytes(h, "big") < difficulty:
                solutions_found += 1
                log.info(f"🎯 Nonce {found_nonce} valid! ({elapsed:.1f}s) [#{solutions_found}]")

                # Проверяем что эпоха не сменилась
                fresh = get_state()
                if fresh and fresh["epoch"] != epoch:
                    log.warning("Epoch changed, solution stale. Skipping.")
                    continue

                if not args.dry_run:
                    submit_solution(found_nonce)
                else:
                    log.info("[DRY RUN] Not submitting")
            else:
                log.warning("Verification failed (hash >= difficulty)")
        else:
            # Периодически показываем хешрейт
            total_elapsed = time.time() - start_time
            rate = total_hashes / max(total_elapsed, 1)
            if total_hashes % (batch_size * 5) < batch_size:
                log.info(f"📊 {total_hashes/1e9:.2f}G hashes | {rate/1e6:.1f} MH/s | {solutions_found} found")

        time.sleep(CHECK_INTERVAL_SEC)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log.info("\nStopped.")
        sys.exit(0)
