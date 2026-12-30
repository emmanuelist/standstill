# A field search: twelve programs, no bug suspected beforehand

The [results table](README.md#results) has programs in which a race was already known or suspected. The question a judge will ask
is the other one: **does Standstill find races where nobody suspects one?** This is that test, fixed in advance so the answer
cannot be chosen after the fact.

## What was fixed before any search ran

- **The candidates** are 80 packages of Ubuntu 26.04 that I listed by hand: compressors, search, hashing, media, storage and
  bioinformatics tools. It is not every program in Ubuntu. A
  [survey](https://github.com/emmanuelist/standstill/blob/0d1d8eb/.github/workflows/survey.yml) kept those whose own file starts
  threads.
- **The twelve** are the first of them that fit, in the order of
  [Debian's installation counts](https://popcon.debian.org/by_inst.gz) of 30 December 2026: `sort` (as `gnusort`, ranked by
  coreutils, its package in Debian), `zstd`, `pigz`, `mksquashfs`, `plzip`, `pixz`, `lz4`, `lrzip`, `ag`, `mbuffer`, `lbzip2`
  and `hashdeep`.
- **To fit,** a program had to start threads itself, do a small job on local files that ends, and give the same answer every time. Each
  was run ten times with `guard.c` and ten times without. In the machine that is searched it then ran 101 times more.
- **Seven that rank higher than the last of the twelve were left out:** par2 and john (OpenMP's library starts their threads),
  pbzip2 (searched already, in the main table), sysbench and fio (they measure, so their answer changes), ogg123 (plays sound) and
  hashcat (needs a graphics processor or its like). I wrote these reasons down only after the search. The list of twelve itself was
  committed before it.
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

**Standstill found no race in any of the twelve.** It also raised no false alarm: across 48,927 held forks, no fork broke
without a hold, and none broke by chance at a place where it was merely held. Every part finished within its time budget, so
every instruction that the job came by was held at, and held again with a swap wherever the memory it uses could be named.

From runs [52714949860](https://github.com/emmanuelist/standstill/actions/runs/52714949860) (eleven programs) and
[52720451371](https://github.com/emmanuelist/standstill/actions/runs/52720451371) (hashdeep, see below), on GitHub's free
runners. The full output of every part is in [`results/field/`](results/field), and what each program did by itself, with and
without `guard.c`, is in [`by-itself.txt`](results/field/by-itself.txt).

| Program, as Ubuntu 26.04 ships it | Version | Threads it started | Instructions that may touch shared memory | The job came by | Held forks | Races found | Broke by chance | Minutes for a part |
| - | - | - | - | - | - | - | - | - |
| GNU coreutils `sort --parallel` | 9.7-3ubuntu2.1 | 1 | 2,375 | 405 | 2,039 | 0 | 0 | 4.3–4.7 |
| zstd `-T2` | 1.5.7+dfsg-3ubuntu0.1 | 4 | 30,199 | 2,278 | 12,376 | 0 | 0 | 8.2–11.6 |
| pigz | 2.8-1build1 | 3 | 4,199 | 497 | 2,546 | 0 | 0 | 2.9–4.1 |
| mksquashfs | 1:4.7.5-1 | 15 | 10,684 | 1,667 | 8,705 | 0 | 0 | 9.6–13.5 |
| plzip | 1.13~rc1-3 | 3 | 2,198 | 391 | 1,980 | 0 | 0 | 2.1–2.3 |
| pixz | 1.0.7-4build1 | 3 | 910 | 295 | 1,515 | 0 | 0 | 2.4–2.6 |
| lz4 `-T2` | 1.10.0-8 | 3 | 3,469 | 330 | 1,619 | 0 | 0 | 3.5–3.6 |
| lrzip | 0.660-1 | 103 | 8,197 | 649 | 3,054 | 0 | 0 | 6.9–7.6 |
| ag, the silver searcher | 2.2.0+git20200805-1.2build1 | 2 | 1,518 | 483 | 2,504 | 0 | 0 | 3.6–4.0 |
| mbuffer | 20251025+ds1-1 | 2 | 2,047 | 418 | 1,847 | 0 | 0 | 2.3–2.8 |
| lbzip2 | 2.5-5 | 4 | 3,027 | 1,054 | 5,895 | 0 | 0 | 9.8–11.7 |
| hashdeep `-j 2` | 4.4+git20170824+ds-1build1 | 2 | 5,374 | 899 | 4,847 | 0 | 0 | 7.6–8.2 |

- **Threads it started** is counted with `strace` on the same job, by itself. GNU `sort` starts one thread besides its own, so two run
  at once.
- **The job came by** is the number of places held at. Each was held at its first pass and, while the work came there again, its
  second and third; then again with a swap, where the memory it uses could be named. That makes the held forks.
- **hashdeep had to be run twice.** In the first run every fork without a hold gave a different answer, so the search refused, as
  it should. The cause was mine: hashdeep writes the folder it was started from into its output, and the check of what it does
  by itself started it from another folder than the forks did. With the same folder it was searched in full. The refusals are in
  [the first run](https://github.com/emmanuelist/standstill/actions/runs/52714949860).

### What this says, and what it does not

These are mature programs that many people run every day, and races that break their output on an ordinary job would likely have
been found already. A search that finds nothing has only failed to make a race break the answer of one job, within one hold of
20 or 200 ms at one place at a time. It does not prove that they are free of races: ThreadSanitizer, for one, may well warn about
some of them, and those warnings were not checked here.

What it does show is the other half of a tool's worth. Over almost 49,000 deliberate disturbances of twelve programs it did not
know, Standstill never reported a race that was not there. In the [main table](README.md#results), the same search found the race
in every broken version on every host. Taken together: in these runs, every race it reported was real, and it reported none that was not.
