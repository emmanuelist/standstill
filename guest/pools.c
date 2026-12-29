/* A thread pool from its making to its end, as the example of C-Thread-Pool's README goes: make it, give it work, wait,
 * destroy it. Built with the unchanged library and guard.c.
 *
 * pools ROUNDS   that often; ends with status 1 when one went wrong */
#define _GNU_SOURCE
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

#include "thpool.h"

enum { THREADS = 2, JOBS = 4 };

static atomic_int done;

static void job(void *unused) {
    (void)unused;
    atomic_fetch_add(&done, 1);
}

int main(int count, char **words) {
    long rounds = 1, wrong = 0;
    if (count != 2 || (rounds = atol(words[1])) < 1) { fprintf(stderr, "usage: pools ROUNDS\n"); return 2; }
    for (long round = 1; round <= rounds; round++) {
        atomic_store(&done, 0);
        threadpool pool = thpool_init(THREADS);
        for (int n = 0; n < JOBS; n++) thpool_add_work(pool, job, 0);
        thpool_wait(pool);
        wrong += atomic_load(&done) != JOBS;
        thpool_destroy(pool);
    }
    usleep(50000);
    printf("rounds=%ld wrong=%ld\n", rounds, wrong);
    return wrong > 0;
}
