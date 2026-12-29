/* Two copies of one bitmap, used on two threads as CRoaring's README allows with copy-on-write: one thread adds a value to
 * its copy, the other, up to 50 us later, frees its own. Built with an unchanged release of CRoaring.
 *
 * bitmaps ROUNDS     that often, at once
 * bitmaps wait FILE  once, when FILE is there: a point can be captured while it waits */
#define _GNU_SOURCE
#include <stdatomic.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "roaring.h"

enum { VALUES = 100 };

static roaring_bitmap_t *second;
static atomic_long opened, closed;
static long rounds = 1;

static uint64_t now(void) {
    struct timespec at;
    clock_gettime(CLOCK_MONOTONIC, &at);
    return at.tv_sec * 1000000000ull + at.tv_nsec;
}

static void *frees(void *unused) {
    uint64_t random = 88172645463325252ull;
    for (long round = 1; round <= rounds; round++) {
        while (atomic_load(&opened) < round) atomic_signal_fence(memory_order_seq_cst);
        random ^= random << 13; random ^= random >> 7; random ^= random << 17;
        for (uint64_t until = now() + random % 50000; now() < until;) ;
        roaring_bitmap_free(second);
        atomic_store(&closed, round);
    }
    return unused;
}

/* Whether the bitmap has the values that were put into it, and no other. */
static int right(const roaring_bitmap_t *bitmap) {
    if (roaring_bitmap_get_cardinality(bitmap) != VALUES + 1) return 0;
    for (uint32_t value = 0; value <= VALUES; value++)
        if (!roaring_bitmap_contains(bitmap, 3 * value)) return 0;
    return 1;
}

int main(int count, char **words) {
    const char *file = count == 3 && !strcmp(words[1], "wait") ? words[2] : 0;
    if (!file && (count != 2 || (rounds = atol(words[1])) < 1)) { fprintf(stderr, "usage: bitmaps ROUNDS | bitmaps wait FILE\n"); return 2; }
    pthread_t thread;
    long wrong = 0;
    while (file && access(file, F_OK)) usleep(1000);
    if (pthread_create(&thread, 0, frees, 0)) { perror("pthread_create"); return 1; }
    for (long round = 1; round <= rounds; round++) {
        roaring_bitmap_t *first = roaring_bitmap_create();
        roaring_bitmap_set_copy_on_write(first, true);
        for (uint32_t value = 0; value < VALUES; value++) roaring_bitmap_add(first, 3 * value);
        second = roaring_bitmap_copy(first);
        atomic_store(&opened, round);
        roaring_bitmap_add(first, 3 * VALUES);
        while (atomic_load(&closed) < round) atomic_signal_fence(memory_order_seq_cst);
        if (right(first)) roaring_bitmap_free(first);
        else wrong++;
    }
    pthread_join(thread, 0);
    printf("rounds=%ld wrong=%ld\n", rounds, wrong);
    return 0;
}
