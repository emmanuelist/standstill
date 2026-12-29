/* Keeps a program waiting before its main until AT/go is there, so that a point can be captured with the program in memory
 * and nothing done yet. Loaded with LD_PRELOAD. It uses no C library, so it goes with any; it opens no file, so the program
 * gets the file numbers it would have had. */
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

static long call(long number, const void *first, long second, long third) {
    long got;
    __asm__ volatile("syscall" : "=a"(got) : "a"(number), "D"(first), "S"(second), "d"(third) : "rcx", "r11", "memory");
    return got;
}

__attribute__((constructor)) static void gate(void) {
    static const long millisecond[2] = {0, 1000000};
    call(SYS_mknod, AT "/here", S_IFREG | 0644, 0);
    while (call(SYS_access, AT "/go", F_OK, 0)) call(SYS_nanosleep, millisecond, 0, 0);
}
