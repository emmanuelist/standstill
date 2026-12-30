/* A malloc for finding uses of freed memory: each piece has pages of its own, which are never used again. What is freed is
 * written over and then cut off, so that whoever still uses it, the C library too, dies there and then. */
#include <errno.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <sys/mman.h>

enum { PAGE = 4096 };
struct head { size_t size, mapped; };

static struct head *head(void *piece) { return (struct head *)((char *)piece - PAGE); }

void *malloc(size_t size) {
    if (size > PTRDIFF_MAX - 2 * PAGE) { errno = ENOMEM; return 0; }
    size_t mapped = PAGE + (size + PAGE - 1) / PAGE * PAGE;
    char *map = mmap(0, mapped, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (map == MAP_FAILED) { errno = ENOMEM; return 0; }
    *(struct head *)map = (struct head){ size, mapped };
    return map + PAGE;
}

void free(void *piece) {
    if (!piece) return;
    int before = errno;
    volatile unsigned char *bytes = piece;
    for (size_t at = 0; at < head(piece)->size; at++) bytes[at] = 0xdf;
    size_t mapped = head(piece)->mapped;
    mprotect(head(piece), mapped, PROT_NONE);
    madvise(head(piece), mapped, MADV_DONTNEED);  /* its place stays taken, its memory does not */
    errno = before;
}

void *calloc(size_t count, size_t size) {
    size_t whole;
    if (__builtin_mul_overflow(count, size, &whole)) { errno = ENOMEM; return 0; }
    return malloc(whole);
}

void *realloc(void *piece, size_t size) {
    void *other = malloc(size);
    if (piece && other) {
        memcpy(other, piece, head(piece)->size < size ? head(piece)->size : size);
        free(piece);
    }
    return other;
}

size_t malloc_usable_size(void *piece) { return piece ? head(piece)->size : 0; }

void *memalign(size_t to, size_t size) {
    if (to > PAGE) { errno = ENOMEM; return 0; }
    return malloc(size);
}

void *aligned_alloc(size_t to, size_t size) { return memalign(to, size); }

int posix_memalign(void **piece, size_t to, size_t size) {
    if (to > PAGE) return ENOMEM;
    return (*piece = malloc(size)) ? 0 : ENOMEM;
}
