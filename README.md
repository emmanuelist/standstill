# Standstill

Some bugs show only when two things happen at exactly the wrong moment. Standstill makes that moment happen. It forks a
running [virtax](https://github.com/boxd-sh/virtax) machine many times from one point, stops one processor of each fork at
another instruction while the others run on, and sees which fork breaks. What broke it is written down as a recipe that
replays it.

**Work in progress** for the virtax holiday hackathon, begun on 29 December 2026. What works is what the
[`prove` workflow](.github/workflows/prove.yml) shows on GitHub's free runners. Today it is told which function to try; it does
not find the place by itself yet, and the only race tried is one planted in [`guest/shop.c`](guest/shop.c).

## How it works

1. **Hold.** [`monitor/hold.rs`](monitor/hold.rs) adds one thing to virtax's machine monitor: a hardware breakpoint, set from
   outside the machine, that stops one processor at one instruction of one program, on the pass asked for, for some
   microseconds. Nothing is installed or changed inside the machine.
2. **Fork.** Every try starts from the same point, with the same memory. A program keeps its addresses and its address space
   (CR3) in a fork, so what was learned once holds in every fork.
3. **Replay.** A recipe is a point, a processor, an address, a pass and a time to hold.

## Run it

On a disposable Ubuntu 26.04 host (x86-64, KVM, kernel 6.17 or later), after building the monitor as the workflow does:

```sh
lab/setup.sh             # installs virtax 0.1.26 here, with Standstill's monitor
python3 lab/snapshot.py  # forks, holds, replays
```

## Prior work

Holding a thread at a chosen place to widen a race is from DataCollider (Erickson and others, OSDI 2010). Exploring the
schedules of a whole machine from its monitor is from SKI (Fonseca and others, OSDI 2014).

## License

Apache-2.0, except that `monitor/` changes virtax's machine monitor, and the monitor built with it stays under virtax's own
license, the [PolyForm Noncommercial License 1.0.0](https://polyformproject.org/licenses/noncommercial/1.0.0) with virtax's
Small Company Exception. Virtax's source is fetched when the monitor is built; it is not copied here.
