# HASH Token GPU Miner

GPU-майнер для токена [$HASH](https://hash256.org) — keccak256 PoW на Ethereum mainnet.

---

## Архитектура

```
┌──────────────────────────────────────────┐
│  Vast.ai GPU Server                      │
│                                          │
│  miner.py (Python оркестратор)           │
│    ├── Читает состояние контракта (RPC)  │
│    ├── Вычисляет challenge               │
│    ├── Запускает keccak_miner (CUDA)     │
│    └── Отправляет mine() транзакцию      │
│                                          │
│  keccak_miner (CUDA binary)              │
│    └── Параллельный перебор nonce на GPU │
└──────────┬───────────────────────────────┘
           │ RPC (Alchemy/Infura)
           ▼
┌──────────────────────┐
│  Ethereum Mainnet    │
│  HASH Contract       │
│  0xAC7b...A0cc       │
└──────────────────────┘
```

---

## Vast.ai — какой template и инстанс

### Рекомендуемый template

**`nvidia/cuda:12.2.0-devel-ubuntu22.04`**

На Vast.ai при создании инстанса:
1. Нажми **"Edit Image & Config"**
2. В поле **Docker Image** введи: `nvidia/cuda:12.2.0-devel-ubuntu22.04`
3. Или выбери из шаблонов: **PyTorch 2.x** (он тоже содержит CUDA toolkit)

### Выбор GPU (по соотношению цена/хешрейт)

| GPU         | ~kH/s keccak256 | Цена/час  | Рекомендация       |
|-------------|-----------------|-----------|---------------------|
| RTX 3090    | ~800-1200       | $0.15-0.25| Хорошее соотношение |
| RTX 4090    | ~1500-2500      | $0.30-0.50| Лучший хешрейт      |
| A100 80GB   | ~1200-1800      | $0.80-1.50| Переплата за VRAM   |
| A6000       | ~900-1300       | $0.30-0.50| Хороший баланс      |
| T4          | ~300-500        | $0.05-0.10| Самый дешёвый       |

**Рекомендация: RTX 3090 или RTX 4090** — лучшее соотношение для keccak256.

### Параметры инстанса

- **Disk Space**: 20 GB (минимум)
- **RAM**: 8 GB+
- **Internet**: включить (нужен для RPC)
- **On-demand** (не spot) — чтобы не отключили в процессе

---

## Пошаговая инструкция

### 1. Создай инстанс на Vast.ai

```
vast.ai → Create Instance → выбери GPU
Docker Image: nvidia/cuda:12.2.0-devel-ubuntu22.04
Launch Type: on-demand (recommended)
```

### 2. Подключись по SSH

```bash
ssh -p PORT root@IP_ADDRESS
# или через Vast.ai web terminal
```

### 3. Загрузи файлы майнера

```bash
cd /workspace
mkdir hash-miner && cd hash-miner

# Вариант A: через git (если выложишь на GitHub)
# git clone https://github.com/YOU/hash-miner .

# Вариант B: скопируй файлы через scp
# scp -P PORT miner.py config.py keccak_miner.cu setup.sh root@IP:/workspace/hash-miner/
```

### 4. Запусти setup

```bash
chmod +x setup.sh
./setup.sh
```

### 5. Настрой config.py

```bash
nano config.py
```

Заполни:
- `RPC_URL` — получи бесплатный ключ на https://alchemy.com или https://infura.io
- `PRIVATE_KEY` — приватный ключ кошелька (с ETH для газа)
- `GPU_BLOCKS` — по таблице в config.py под твою GPU

### 6. Запусти майнер

```bash
# В screen чтобы работал после отключения SSH
screen -S miner
python3 miner.py

# Отключиться от screen: Ctrl+A, затем D
# Переподключиться: screen -r miner
```

---

## Мониторинг

```bash
# GPU загрузка
nvidia-smi -l 1

# Логи майнера (если в screen)
screen -r miner

# Проверить баланс HASH
# Добавь контракт 0xAC7b...A0cc как кастомный токен в MetaMask
```

---

## Экономика

Перед запуском посчитай рентабельность:

```
Доход  = (HASH за минт) × (кол-во минтов/час) × (цена HASH)
Расход = (цена GPU/час) + (газ за транзакции/час)
```

- Era 1: 100 HASH за минт
- Глобальная скорость: ~1 минт/минуту (60/час на ВСЕХ майнеров)
- Газ: ~50-200k gas за mine() → при 10 gwei ~$0.10-0.50 за TX
- Если ты единственный майнер и находишь все минты — 6000 HASH/час
- Чем больше майнеров — тем меньше твоя доля

---

## Важные замечания

1. **ABI может отличаться!** Контракт может быть ещё не верифицирован на Etherscan.
   Проверь реальные имена функций через:
   ```bash
   cast abi-decode ...  # foundry
   # или https://dedaub.com/decompile
   ```

2. **Формат challenge** — точная паковка (encodePacked vs encode) 
   может отличаться от whitepaper. Сверься с исходным кодом контракта.

3. **Майнинг ещё не открыт** (на момент написания). 
   Скрипт будет ждать в цикле пока `miningOpen()` не вернёт true.

4. **Газ на mainnet** — держи минимум 0.05 ETH на кошельке.

5. **Безопасность** — НИКОГДА не используй основной кошелёк.
   Создай отдельный hot wallet только для майнинга.

---

## Файлы

| Файл              | Описание                              |
|--------------------|---------------------------------------|
| `miner.py`        | Python-оркестратор                     |
| `config.py`       | Конфигурация (RPC, ключ, GPU)         |
| `keccak_miner.cu` | CUDA-кернел для GPU keccak256         |
| `setup.sh`        | Скрипт установки на Vast.ai          |
