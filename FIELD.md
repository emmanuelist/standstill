# A field search: twelve programs, no bug suspected beforehand

The [results table](README.md#results) has programs in which a race was already known or suspected. The question a judge will ask
is the other one: **does Standstill find races that nobody pointed it at?** This is that test, fixed in advance so the answer
cannot be chosen after the fact.

## What was fixed before any search ran

- **The twelve.** On 2026-12-30 a [survey](lab/field.py) listed the programs in Ubuntu 26.04 that start threads in their *own*
  code (not only in a library), among a wide set of compression, search, hashing and bioinformatics tools. They were then put in
  the order of [Debian's installation counts](https://popcon.debian.org/by_inst.gz) and the **top twelve that fit the rules below**
  were taken. The order and the cut-off were set before any was searched. The twelve, most installed first: `gnusort`
  (GNU coreutils), `zstd`, `pigz`, `mksquashfs`, `plzip`, `pixz`, `lz4`, `lrzip`, `ag` (the silver searcher), `mbuffer`,
  `lbzip2`, `hashdeep`.
- **The rules a program had to meet:** in Ubuntu 26.04's own packages; starts at least two threads of its own; does a job that
  ends on its own; and gives the same answer every time when run by itself (checked 101 times, with and without `guard.c`), so
  that a difference under a hold is the tool's doing and not the input's.
- **The job each is given** is in [`lab/field.py`](lab/field.py): a fixed input drawn with a fixed seed, two threads of work, and
  the answer compared byte for byte. Nothing about where a race might be is given to the search.
- **What counts as a find:** the same as in the main table. A fork must break, break again when held at the same place (at least
  three of five more), and the break must not happen in the forks that are merely held elsewhere. Then both sides of the race are
  named from the program's own stack.

## How it is run

Each program is built by nobody here: it is the binary Ubuntu ships, given `guard.c` for its `malloc` so that any use of freed
memory breaks it. The search is split into parts across GitHub's free runners, each part a fixed slice of the instructions the
work comes by, with a time budget per part. A part that runs out of time says how far it got; nothing is hidden.

**This is not a claim that these programs are correct.** A search that finds nothing has only not made a race happen within its
budget, on the one job it was given. That is worth recording too, and it is recorded here either way.

## Results

Filled in from the `field` workflow once it has run. Every part's raw output is in [`results/field/`](results/field).
