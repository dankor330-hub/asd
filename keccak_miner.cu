/*
 * keccak_miner.cu — CUDA keccak256 brute-force miner for HASH token
 * 
 * Компиляция:
 *   nvcc -O3 -arch=sm_80 -o keccak_miner keccak_miner.cu
 *   (sm_80 для A100, sm_89 для RTX 4090, sm_75 для T4)
 *
 * Использование:
 *   ./keccak_miner <challenge_hex> <difficulty_hex> <start_nonce> <threads> <blocks>
 *
 * Вывод:
 *   Найденный nonce (число) или "NOTFOUND"
 */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>

// ═══════════════════════════════════════════════════════════════════════════
// Keccak-256 (SHA-3 / Ethereum keccak) — минимальная GPU-реализация
// ═══════════════════════════════════════════════════════════════════════════

#define KECCAK_ROUNDS 24

__device__ __constant__ uint64_t keccak_round_constants[24] = {
    0x0000000000000001ULL, 0x0000000000008082ULL,
    0x800000000000808aULL, 0x8000000080008000ULL,
    0x000000000000808bULL, 0x0000000080000001ULL,
    0x8000000080008081ULL, 0x8000000000008009ULL,
    0x000000000000008aULL, 0x0000000000000088ULL,
    0x0000000080008009ULL, 0x000000008000000aULL,
    0x000000008000808bULL, 0x800000000000008bULL,
    0x8000000000008089ULL, 0x8000000000008003ULL,
    0x8000000000008002ULL, 0x8000000000000080ULL,
    0x000000000000800aULL, 0x800000008000000aULL,
    0x8000000080008081ULL, 0x8000000000008080ULL,
    0x0000000080000001ULL, 0x8000000080008008ULL,
};

__device__ __constant__ int keccak_rotation_offsets[25] = {
     0,  1, 62, 28, 27,
    36, 44,  6, 55, 20,
     3, 10, 43, 25, 39,
    41, 45, 15, 21,  8,
    18,  2, 61, 56, 14,
};

__device__ __constant__ int keccak_pi[25] = {
     0, 10,  7, 11, 17,
    20,  4,  3,  5, 16,
     8, 21, 24,  2, 15,
    23, 18,  1,  9, 22,
    14, 12, 13, 19,  6,
};

__device__ __forceinline__ uint64_t rotl64(uint64_t x, int n) {
    return (x << n) | (x >> (64 - n));
}

__device__ void keccak_f1600(uint64_t state[25]) {
    uint64_t B[25], C[5], D[5];

    for (int round = 0; round < KECCAK_ROUNDS; round++) {
        // θ step
        for (int x = 0; x < 5; x++)
            C[x] = state[x] ^ state[x+5] ^ state[x+10] ^ state[x+15] ^ state[x+20];
        for (int x = 0; x < 5; x++)
            D[x] = C[(x+4)%5] ^ rotl64(C[(x+1)%5], 1);
        for (int x = 0; x < 25; x++)
            state[x] ^= D[x%5];

        // ρ and π steps
        for (int x = 0; x < 25; x++)
            B[keccak_pi[x]] = rotl64(state[x], keccak_rotation_offsets[x]);

        // χ step
        for (int x = 0; x < 25; x++)
            state[x] = B[x] ^ ((~B[(x/5)*5 + (x%5+1)%5]) & B[(x/5)*5 + (x%5+2)%5]);

        // ι step
        state[0] ^= keccak_round_constants[round];
    }
}

/*
 * keccak256 для ровно 64 байт входа (challenge 32 + nonce 32)
 * rate = 136 байт (1088 бит) для keccak-256
 * Вход влезает в один блок — не нужен multi-block.
 */
__device__ void keccak256_64bytes(const uint8_t input[64], uint8_t output[32]) {
    uint64_t state[25];
    memset(state, 0, sizeof(state));

    // Absorb: XOR 64 байта input в state (little-endian uint64)
    for (int i = 0; i < 8; i++) {
        uint64_t word = 0;
        for (int j = 0; j < 8; j++) {
            word |= ((uint64_t)input[i*8 + j]) << (j*8);
        }
        state[i] ^= word;
    }

    // Padding: byte 64 = 0x01, byte 135 (last byte of rate) = 0x80
    // Позиция 64 — это state[8], байт 0
    state[8] ^= 0x01ULL;
    // Позиция 135 — это state[16], байт 7
    state[16] ^= 0x80ULL << 56;

    keccak_f1600(state);

    // Squeeze: первые 32 байта = state[0..3]
    for (int i = 0; i < 4; i++) {
        for (int j = 0; j < 8; j++) {
            output[i*8 + j] = (uint8_t)(state[i] >> (j*8));
        }
    }
}

// ═══════════════════════════════════════════════════════════════════════════
// Mining kernel
// ═══════════════════════════════════════════════════════════════════════════

__device__ int d_found;          // глобальный флаг "нашли"
__device__ uint64_t d_nonce;     // найденный nonce

__global__ void mine_kernel(
    const uint8_t* challenge,    // 32 bytes
    const uint8_t* target,       // 32 bytes (difficulty as big-endian)
    uint64_t start_nonce,
    uint64_t nonces_per_thread
) {
    uint64_t tid = (uint64_t)blockIdx.x * blockDim.x + threadIdx.x;
    uint64_t my_start = start_nonce + tid * nonces_per_thread;

    uint8_t input[64];
    uint8_t hash[32];

    // Копируем challenge в первые 32 байта
    for (int i = 0; i < 32; i++)
        input[i] = challenge[i];

    for (uint64_t n = 0; n < nonces_per_thread; n++) {
        if (d_found) return;  // кто-то уже нашёл

        uint64_t nonce = my_start + n;

        // Пишем nonce как uint256 big-endian (последние 8 байт из 32)
        // nonce занимает байты 32-63, но uint256 = 32 байта big-endian
        // Для uint64 nonce: первые 24 байта = 0, последние 8 = nonce BE
        for (int i = 0; i < 24; i++)
            input[32 + i] = 0;
        for (int i = 0; i < 8; i++)
            input[56 + i] = (uint8_t)(nonce >> ((7-i)*8));

        keccak256_64bytes(input, hash);

        // Сравниваем hash < target (big-endian, старший байт первый)
        bool less = false;
        bool decided = false;
        for (int i = 0; i < 32 && !decided; i++) {
            if (hash[i] < target[i]) {
                less = true;
                decided = true;
            } else if (hash[i] > target[i]) {
                decided = true;
            }
        }

        if (less) {
            d_found = 1;
            d_nonce = nonce;
            return;
        }
    }
}

// ═══════════════════════════════════════════════════════════════════════════
// Host code
// ═══════════════════════════════════════════════════════════════════════════

void hex_to_bytes(const char* hex, uint8_t* bytes, int len) {
    for (int i = 0; i < len; i++) {
        unsigned int val;
        sscanf(hex + i*2, "%02x", &val);
        bytes[i] = (uint8_t)val;
    }
}

// Конвертируем difficulty (uint256) в big-endian target bytes
void difficulty_to_target(const char* diff_hex, uint8_t target[32]) {
    memset(target, 0, 32);

    // Пропускаем "0x" если есть
    if (diff_hex[0] == '0' && diff_hex[1] == 'x')
        diff_hex += 2;

    int hex_len = strlen(diff_hex);

    // Паддим слева нулями до 64 hex chars
    int offset = 64 - hex_len;
    char padded[65];
    memset(padded, '0', 64);
    padded[64] = '\0';
    memcpy(padded + offset, diff_hex, hex_len);

    hex_to_bytes(padded, target, 32);
}

int main(int argc, char** argv) {
    if (argc < 6) {
        fprintf(stderr, "Usage: %s <challenge_hex> <difficulty_hex> <start_nonce> <threads> <blocks>\n", argv[0]);
        return 1;
    }

    const char* challenge_hex = argv[1];
    const char* difficulty_hex = argv[2];
    uint64_t start_nonce = strtoull(argv[3], NULL, 10);
    int threads = atoi(argv[4]);
    int blocks = atoi(argv[5]);

    uint8_t h_challenge[32];
    uint8_t h_target[32];

    hex_to_bytes(challenge_hex, h_challenge, 32);
    difficulty_to_target(difficulty_hex, h_target);

    // Выделяем память на GPU
    uint8_t *d_challenge_buf, *d_target_buf;
    cudaMalloc(&d_challenge_buf, 32);
    cudaMalloc(&d_target_buf, 32);
    cudaMemcpy(d_challenge_buf, h_challenge, 32, cudaMemcpyHostToDevice);
    cudaMemcpy(d_target_buf, h_target, 32, cudaMemcpyHostToDevice);

    // Сбрасываем флаг
    int zero = 0;
    cudaMemcpyToSymbol(d_found, &zero, sizeof(int));

    uint64_t total_threads = (uint64_t)blocks * threads;
    uint64_t nonces_per_thread = 1024;  // каждый поток проверяет 1024 nonce

    // fprintf(stderr, "Launching %llu threads, %llu nonces each, total batch: %llu\n",
    //         total_threads, nonces_per_thread, total_threads * nonces_per_thread);

    mine_kernel<<<blocks, threads>>>(
        d_challenge_buf, d_target_buf, start_nonce, nonces_per_thread
    );
    cudaDeviceSynchronize();

    // Проверяем результат
    int found;
    uint64_t found_nonce;
    cudaMemcpyFromSymbol(&found, d_found, sizeof(int));
    cudaMemcpyFromSymbol(&found_nonce, d_nonce, sizeof(uint64_t));

    if (found) {
        printf("%llu\n", (unsigned long long)found_nonce);
    } else {
        printf("NOTFOUND\n");
    }

    cudaFree(d_challenge_buf);
    cudaFree(d_target_buf);
    return 0;
}
