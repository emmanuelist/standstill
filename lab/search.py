"""Finds where a program breaks without being told where to look: python3 lab/search.py TARGET.

This is `python3 -m standstill find` with a check after it. The search gets the program and what "broken" is. It is not given a function, a line or a
processor. Only when it is done is what it found compared with where the source says the race is.

shop            the race planted in guest/shop.c
bitmaps         CRoaring 5.1.1, unchanged: https://github.com/RoaringBitmap/CRoaring/issues/876
bitmaps-fixed   the same with CRoaring 5.2.0, where it is fixed: nothing should break
pools           C-Thread-Pool as of 2b56942, unchanged, with a malloc that cuts off freed memory
pools-fixed     the same with guest/pools-fix.patch: nothing should break
pbzip2          pbzip2 0.9.4, the whole program, unchanged: its queue is deleted while a consumer still uses it
pbzip2-fixed    the same with pbzip2 1.1.13, where it is fixed: nothing should break
"""

from __future__ import annotations

import dataclasses
import json
import os
import pathlib
import statistics
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
from lab import snapshot  # noqa: E402
from lab.targets import TARGETS, Target  # noqa: E402
from standstill import code, search  # noqa: E402
from standstill.find import REPLAYS, find, report  # noqa: E402

# Issue 876: a copy gives up its share of a container, and only then clones it.
CLONE = {"shared_container_extract_copy", "container_clone", "array_container_clone",
         "array_container_create_given_capacity", "roaring_malloc"}


def as_the_source_says(target: Target, program: str, candidates: list[code.Instruction], broke: list[search.Try]) -> bool:
    if target.name == "shop":
        window = snapshot.window(code.of(program, "sell"))
        return {one.instruction.at for one in broke} == {i.at for i in candidates if i.at in window}
    if target.name == "bitmaps":
        return bool(broke) and all(CLONE & {function for function, _ in code.source(program, one.instruction.at)}
                                   for one in broke)
    if target.name in ("pools", "pbzip2"):
        return bool(broke)
    return not broke


OTHER_SIDE = {"shop": {"sell"}, "bitmaps": {"shared_container_free", "container_free"}, "pools": {"thpool_destroy"}, "pbzip2": {"queueDelete"}}


def main() -> int:
    target = TARGETS[sys.argv[1]]
    # An ordinary build: position-independent, with the C library of the image.
    file = target.build()
    program = target.program()
    with program.waiting() as source:
        often = target.often(source)
    print(f"by itself: {often} of 100 runs of {target.rounds} rounds broke", flush=True)
    found = find(program)
    print(report(found))
    if found.recipe:
        found.save(pathlib.Path("found.json"), program)

    broke, race, replays = found.broke(), found.race, found.replays
    every = found.controls + [one.tried for one in found.tries] + replays
    checks = {
        "no fork without a hold broke": not any(t.broke for t in found.controls),
        "every instruction asked for was watched": found.covered.placed == found.covered.asked,
        "what broke is what the source says can": as_the_source_says(target, file, found.candidates, broke),
        "no stray stops and no errors": not any(t.stray or t.errors for t in every),
    }
    if broke:
        checks["the other side of the race is what the source says it is"] = race is not None and any(
            name in where for where in race.other_in for name in OTHER_SIDE[target.name])
        checks["the recipe broke at least 19 of 20 forks"] = sum(t.broke for t in replays) >= REPLAYS * 0.95
    for check, held in checks.items():
        print("PASS" if held else "FAIL", check)
    pathlib.Path("search.json").write_text(json.dumps({
        "target": target.name, "often": often, "candidates": len(found.candidates), "watched": found.covered.placed,
        "came": len(found.covered.came), "seconds": round(found.seconds, 1), "median_ready_s": statistics.median(t.ready_s for t in every),
        "tries": [{"at": hex(one.instruction.at), "text": one.instruction.text, "pass": one.recipe.passes, "again": one.again,
                   "source": code.source(file, one.instruction.at)} | dataclasses.asdict(one.tried) for one in found.tries],
        "controls": [dataclasses.asdict(t) for t in found.controls], "replays": [dataclasses.asdict(t) for t in replays],
        "race": race and dataclasses.asdict(race), "checks": checks}, indent=1) + "\n")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a") as out:
            print(f"**{target.name}**\n```\nby itself: {often} of 100 runs of {target.rounds} rounds broke\n"
                  f"no hold: {sum(t.broke for t in found.controls)} of {len(found.controls)} forks broke\n"
                  f"{len(found.candidates)} instructions may touch shared memory, the work came by {len(found.covered.came)}\n"
                  f"{report(found)}\n```", file=out)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
