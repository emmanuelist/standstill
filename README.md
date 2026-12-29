# Standstill

Standstill finds race conditions by making them happen. It takes one [virtax](https://github.com/boxd-sh/virtax) snapshot of
a program that has not started yet and forks it hundreds of times. In each fork it holds one thread still at a different
instruction, for 20 ms, while the other threads run on. If the program breaks, and breaks again when held there again,
Standstill tells you both sides of the race and saves a recipe that replays it.

It needs the program and a way to tell that it broke. It is not told where to look, and the program is not rebuilt or changed.

This is what it prints for [C-Thread-Pool](https://github.com/Pithikos/C-Thread-Pool), shortened:

```
$ python3 -m standstill find ./pools 1
no hold: 0 of 10 forks broke
cover: 180 instructions may touch shared memory, 180 were watched in one fork, the work came by 133
BROKE pass 2   1ac0 call 1310 <pthread_mutex_unlock@plt>, and 5 of 5 again: it died of SIGSEGV
        thread_do thpool.c:403
searched in 41.1 s: held at 261, 1 broke and did again, 0 broke by chance
the race, on the 8 bytes at 0x7f650bd87010:
  held   call 1310 <pthread_mutex_unlock@plt>
         thread_do thpool.c:403
  other  movb $0xdf,(%rdx) (4026 us after the hold began)
         free guard.c:27
         main pools.c:31, calling thpool_destroy
replayed: 20 of 20 broke
```

The last worker thread is about to unlock a mutex, and `thpool_destroy` has already freed the memory the mutex is in. I found
no earlier report of this race, so I [reported it](https://github.com/Pithikos/C-Thread-Pool/issues/139).

## Results

From [one run](https://github.com/emmanuelist/standstill/actions/runs/52614197172) of the
[`prove` workflow](.github/workflows/prove.yml) on GitHub's free runners. Each program was searched on three separate hosts.

| Program | Broke by itself | Places tried | Places that broke | Search time | Replays that broke |
| - | - | - | - | - | - |
| [`shop`](guest/shop.c), a race I planted | 1 of 300 runs of 1,000 rounds | 37–38 | 2 | 9–16 s | 60 of 60 |
| CRoaring 5.1.1, a [known bug](https://github.com/RoaringBitmap/CRoaring/issues/876) | 0 of 300 runs of 1,000 rounds | 151 | 8 | 35–38 s | 60 of 60 |
| CRoaring 5.2.0, where it is fixed | 0 of 300 runs of 1,000 rounds | 150 | **0** in 1,057 held forks | 54–80 s | |
| C-Thread-Pool, [reported from here](https://github.com/Pithikos/C-Thread-Pool/issues/139) | 0 of 300 runs of 100 rounds | 133 | 1 | 41–83 s | 60 of 60 |
| C-Thread-Pool with [my fix](guest/pools-fix.patch) | 0 of 300 runs of 100 rounds | 135 | **0** in 1,034 held forks | 72–105 s | |

- **Places tried** are the instructions the program really came by, out of all those that may touch shared memory: 9,982 in
  CRoaring 5.1.1. A search holds at each of them up to three times over, at the first, second and third pass.
- The workflow fails if a search finds nothing in the broken versions, finds anything in the fixed ones, or names the
  wrong other side.
- The CRoaring bug was already known and fixed. It is here to show that the search finds a real bug in real code.
- I chose C-Thread-Pool because I suspected this race from reading its code. The search was not told.
- C-Thread-Pool is linked with [`guard.c`](guest/guard.c), a `malloc` that makes any use of freed memory crash. Without it, the
  late unlock writes into freed memory and need not crash.

## How it works

1. **Snapshot.** A [small preloaded library](guest/gate.c) keeps the program waiting just before its `main`. Standstill
   captures a virtax point there. Every fork starts from the same memory, so an address learned in one fork holds in all of
   them.
2. **Cover.** One throwaway fork gets a breakpoint at every instruction that may touch shared memory, and each breakpoint
   goes away at its first hit. One or two more forks catch what the first one missed. This cuts 9,982 candidates to 151
   in about a second.
3. **Hold.** Each covered instruction gets a fork of its own, in which the first thread to arrive is held there for 20 ms. If
   nothing breaks, the search goes on to the second pass and then the third.
4. **Repeat.** A race can also happen by luck in a fork that was held somewhere else. A break counts only if at least three of
   five more forks, held at the same place, break too.
5. **Explain.** Standstill holds there once more and watches the memory the instruction is about to use. The first
   conflicting access by another thread is the other side of the race, and its stack gives the callers.
6. **Replay.** The recipe is the point, the address, the pass and the hold time. `replay` makes it happen again, in as many
   forks as you ask for.

### Holding a thread from outside the machine

The hold is in [`monitor/hold.rs`](monitor/hold.rs), an addition to virtax's machine monitor. It uses the processor's debug
registers through KVM, so nothing in the guest knows about it.

My first version froze the whole virtual processor, and it missed the C-Thread-Pool race. When the pool is
freed, `guard.c` makes its memory inaccessible, and Linux then interrupts the other processor the program runs on and waits
for its answer. The frozen processor could not answer, so the free waited for as long as the hold lasted.

So Standstill holds the *thread*. The processor is sent back to the same instruction and stops again before running it, over
and over. In between it takes its interrupts, and the kernel may switch to another thread, which runs normally. The held
thread is recognised by its address space and stack pointer.

## What virtax makes possible

- **Forks with memory.** Hundreds of experiments start from the same running program, not from a new boot or a new process.
- **Speed.** In the [snapshot lab](lab/snapshot.py), a fork is ready with its hold set in about 0.05 s (median).
- **Throwaway machines.** Standstill can write breakpoints into a fork's memory or crash the program in it, and the point
  stays untouched.
- **An open monitor.** The hold needed a change inside the processor loop, and virtax's source is there to change.

## Run it

**Without a host of your own:** fork this repository, enable Actions, and run the `prove` workflow. It builds everything and
runs every search in the table.

**On your own host:** use a disposable x86-64 machine with Ubuntu 26.04 and KVM, because the setup changes ssh, the firewall
and system services.

```sh
lab/build.sh            # builds virtax 0.1.26's monitor with the hold in it
lab/setup.sh            # installs virtax here, with that monitor
. .virtax-state/env     # lets this shell use it

gcc -O2 -g -pthread -o shop guest/shop.c
python3 -m standstill find ./shop 1
python3 -m standstill replay found.json --times 5
```

**On your own program:** give `find` the program and its arguments. It should do its work once and then end. By default,
"broken" means that it ended with a status other than 0, died of a signal, or did not end within 10 seconds. `--check` takes a
shell command that decides it instead:

```sh
python3 -m standstill find --check 'grep -q "total=100"' ./counter 100
```

Build with `-g` to get source lines. `find` exits with 1 when it found a race and 0 when it did not.
`python3 -m standstill find --help` lists the rest.

## Limits

- It holds one thread at one place. A race that needs several switches in a fixed order is missed.
- It holds only in the program's own code and at its direct calls into libraries, not inside shared libraries. To search a
  library, link it statically, as the examples here do.
- It finds only races that the given work can reach, and that break something your check can see.
- Finding nothing does not prove that there is no race.
- Forks start the same but do not run in lockstep, so now and then a replay may miss.
- It handles one process at a time, on x86-64 only.
- A fully static program has to [wait by itself](guest/shop.c) and be searched with `--waits`.
- A recipe works for the build it was found in. After a fix, search again.

## What was built during the hackathon

All of it, from 29 December 2026 on: the [monitor's hold](monitor/hold.rs), the [search](standstill), the
[example programs](guest), the [labs](lab) and the [tests](tests). Virtax, CRoaring and C-Thread-Pool are other people's work;
they are fetched when needed and not copied here.

## Prior work

- [DataCollider](https://www.usenix.org/conference/osdi10/effective-data-race-detection-kernel) (Erickson and others, OSDI
  2010) finds races in kernels by pausing a thread at a sampled memory access and watching that memory with a data breakpoint.
- [SKI](https://www.usenix.org/conference/osdi14/technical-sessions/presentation/fonseca) (Fonseca and others, OSDI 2014)
  explores the interleavings of a kernel from a modified machine monitor.

Standstill takes the pause and the watched memory from the first, and working from outside the machine from the second. What it
adds is a fork for every place: each instruction the program comes by is tried from the same starting memory, a race is
reported only when it breaks the program repeatedly, and what is left at the end is a replay.

## License

Apache-2.0, except that `monitor/` changes virtax's machine monitor, and the monitor built with it stays under virtax's own
license, the [PolyForm Noncommercial License 1.0.0](https://polyformproject.org/licenses/noncommercial/1.0.0) with virtax's
Small Company Exception. Virtax's source is fetched when the monitor is built; it is not copied here.
