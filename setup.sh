#!/bin/bash
# ═══════════════════════════════════════════════════════════════
# setup.sh — Установка всего необходимого на Vast.ai инстансе
# ═══════════════════════════════════════════════════════════════
set -e

echo "╔══════════════════════════════════════════╗"
echo "║  HASH Token Miner — Vast.ai Setup       ║"
echo "╚══════════════════════════════════════════╝"

# ─── 1. Системные пакеты ────────────────────────────────────
echo "[1/5] Обновляем пакеты..."
apt-get update -qq
apt-get install -y -qq python3-pip git screen htop > /dev/null 2>&1

# ─── 2. Python зависимости ──────────────────────────────────
echo "[2/5] Устанавливаем Python-пакеты..."
pip3 install --quiet web3 eth-account eth-abi pycryptodome requests

# ─── 3. Проверяем CUDA ──────────────────────────────────────
echo "[3/5] Проверяем CUDA..."
if command -v nvcc &> /dev/null; then
    echo "  nvcc: $(nvcc --version | grep release)"
else
    echo "  ⚠ nvcc не найден! Убедись что выбран CUDA-template"
fi

if command -v nvidia-smi &> /dev/null; then
    echo "  GPU:"
    nvidia-smi --query-gpu=name,memory.total --format=csv,noheader | sed 's/^/    /'
else
    echo "  ⚠ nvidia-smi не найден!"
fi

# ─── 4. Компилируем CUDA-майнер ─────────────────────────────
echo "[4/5] Компилируем keccak_miner..."
cd /workspace/hash-miner 2>/dev/null || cd "$(dirname "$0")"

# Определяем compute capability GPU
GPU_NAME=$(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -1)
ARCH="sm_80"  # default: A100

case "$GPU_NAME" in
    *"4090"*|*"4080"*|*"4070"*|*"L40"*)  ARCH="sm_89" ;;
    *"3090"*|*"3080"*|*"3070"*|*"A40"*)  ARCH="sm_86" ;;
    *"A100"*|*"A30"*)                     ARCH="sm_80" ;;
    *"H100"*|*"H200"*)                    ARCH="sm_90" ;;
    *"T4"*)                               ARCH="sm_75" ;;
    *"V100"*)                             ARCH="sm_70" ;;
    *"A6000"*|*"A5000"*)                  ARCH="sm_86" ;;
esac

echo "  GPU: $GPU_NAME → arch=$ARCH"

nvcc -O3 -arch=$ARCH -o keccak_miner keccak_miner.cu
echo "  ✅ keccak_miner скомпилирован"

# ─── 5. Напоминание ─────────────────────────────────────────
echo "[5/5] Готово!"
echo ""
echo "╔══════════════════════════════════════════╗"
echo "║  Следующие шаги:                        ║"
echo "║                                          ║"
echo "║  1. Отредактируй config.py:              ║"
echo "║     - RPC_URL (Alchemy/Infura)           ║"
echo "║     - PRIVATE_KEY                        ║"
echo "║     - GPU_BLOCKS под твою карту           ║"
echo "║                                          ║"
echo "║  2. Запускай:                            ║"
echo "║     screen -S miner                      ║"
echo "║     python3 miner.py                     ║"
echo "║     (Ctrl+A, D — отключиться от screen)  ║"
echo "║                                          ║"
echo "║  3. Мониторинг:                          ║"
echo "║     screen -r miner                      ║"
echo "║     nvidia-smi -l 1                      ║"
echo "╚══════════════════════════════════════════╝"
