/* A shop with one item left and two sellers, and no lock between "is there one?" and "take it": the planted race.
 * Seller 0 is on processor 0; seller 1, on processor 1, comes up to 50 us later.
 *
 * shop ROUNDS     opens ROUNDS times at once
 * shop wait FILE  opens once, when FILE is there: a point can be captured while it waits */
#define _GNU_SOURCE
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static volatile int stock;
static volatile int sold[2];
static atomic_int come, here;
static atomic_long opened, closed;
static long rounds = 1;

__attribute__((noinline, noclone)) void sell(int who) {
    if (stock > 0) {
        stock = stock - 1;
        sold[who] = 1;
    }
}

/* Where the waiting shop comes by every millisecond. */
__attribute__((noinline, noclone)) void waiting(void) { __asm__ volatile("nop"); }

static void on(int processor) {
    cpu_set_t set;
    CPU_ZERO(&set);
    CPU_SET(processor, &set);
    if (sched_setaffinity(0, sizeof set, &set)) { perror("sched_setaffinity"); exit(1); }
}

static uint64_t now(void) {
    struct timespec at;
    clock_gettime(CLOCK_MONOTONIC, &at);
    return at.tv_sec * 1000000000ull + at.tv_nsec;
}

static void *second(void *unused) {
    uint64_t random = 88172645463325252ull;
    on(1);
    while (!atomic_load(&come)) usleep(1000);
    atomic_store(&here, 1);
    for (long round = 1; round <= rounds; round++) {
        while (atomic_load(&opened) < round) __builtin_ia32_pause();
        random ^= random << 13; random ^= random >> 7; random ^= random << 17;
        uint64_t until = now() + 200 + random % 50000;
        while (now() < until) __builtin_ia32_pause();
        sell(1);
        atomic_store(&closed, round);
    }
    return unused;
}

int main(int count, char **words) {
    const char *file = count == 3 && !strcmp(words[1], "wait") ? words[2] : 0;
    if (!file && (count != 2 || (rounds = atol(words[1])) < 1)) { fprintf(stderr, "usage: shop ROUNDS | shop wait FILE\n"); return 2; }
    pthread_t thread;
    long twice = 0;
    if (pthread_create(&thread, 0, second, 0)) { perror("pthread_create"); return 1; }
    on(0);
    while (file && access(file, F_OK)) { waiting(); usleep(1000); }
    atomic_store(&come, 1);
    while (!atomic_load(&here)) __builtin_ia32_pause();
    for (long round = 1; round <= rounds; round++) {
        stock = 1; sold[0] = sold[1] = 0;
        atomic_store(&opened, round);
        sell(0);
        while (atomic_load(&closed) < round) __builtin_ia32_pause();
        twice += sold[0] + sold[1] > 1;
    }
    pthread_join(thread, 0);
    printf("rounds=%ld sold_twice=%ld\n", rounds, twice);
    return twice > 0;
}
