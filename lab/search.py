"""Finds where a program breaks without being told where to look: python3 lab/search.py TARGET.

The search gets the program, a point in which it waits, and what "broken" is. It is not given a function, a line or a
processor. Only when it is done is what it found compared with where the source says the race is.

shop            the race planted in guest/shop.c
bitmaps         CRoaring 5.1.1, unchanged: https://github.com/RoaringBitmap/CRoaring/issues/876
bitmaps-fixed   the same with CRoaring 5.2.0, where it is fixed: nothing should break
pools           C-Thread-Pool as of 2b56942, unchanged, with a malloc that cuts off freed memory
pools-fixed     the same with guest/pools-fix.patch: nothing should break
"""

from __future__ import annotations

import dataclasses
import json
import os
import pathlib
import statistics
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
from lab import snapshot  # noqa: E402
from lab.targets import TARGETS, Target  # noqa: E402
from standstill import code, machines, search  # noqa: E402
from standstill.recipe import Recipe  # noqa: E402

CONTROLS, REPLAYS = 10, 20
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
    if target.name == "pools":
        return bool(broke)
    return not broke


OTHER_SIDE = {"shop": {"sell"}, "bitmaps": {"shared_container_free", "container_free"}, "pools": {"thpool_destroy"}}


def told(program: str, at: int) -> str:
    return " < ".join(f"{function} {line}" for function, line in code.source(program, at))


def explained(program: str, process: code.Process, boot: str, broke: list[search.Try], target: Target) -> dict | None:
    """Both sides of the race: the first instruction that broke for which another processor is known to have raced with it."""
    instructions = code.every(program)
    for one in broke:
        found = search.explain(one, boot, process, instructions, target.work)
        if found and (touch := search.other_side(one.instruction, found.touches)):
            other = [told(program, touch.instruction.at)] if touch.instruction else []
            # A function that ends in a jump to another is not on the stack; the call to it is.
            other += [told(program, call.at) + (f", calling {call.calls()}" if call.calls() else "")
                      for call in touch.callers[:4]]
            race = {"held": one.instruction.text, "held_in": told(program, one.instruction.at), "writes": one.instruction.writes(),
                    "memory": hex(found.memory), "bytes": found.size, "broke": found.broke,
                    "other": touch.instruction.text if touch.instruction else touch.file, "other_writes": touch.writes(), "after_us": touch.after_us, "said": found.said, "base": hex(process.base),
                    "other_in": other}
            print(f"the race, on the {found.size} bytes at {found.memory:#x}:\n  held   {race['held']}\n         {race['held_in']}\n"
                  f"  other  {race['other']} ({touch.after_us} us after the hold began)")
            for where in race["other_in"]:
                print(f"         {where}", flush=True)
            return race
    return None


def main() -> int:
    target = TARGETS[sys.argv[1]]
    # An ordinary build: position-independent, with the C library of the image.
    program = target.build()
    candidates = code.shared(program)
    with target.waiting("ubuntu:26.04") as source:
        time.sleep(0.5)
        process = code.process(source, program, f"/{target.name}")
        point = machines.capture(source)
    boot = machines.boot_disk(point)

    with machines.fork(point, boot) as copy:
        often = target.often(copy)
    print(f"by itself: {often} of 100 runs of {target.rounds} rounds broke", flush=True)
    controls = [search.tried(point, boot, None, target.work) for _ in range(CONTROLS)]
    print(f"no hold: {sum(t.broke for t in controls)} of {CONTROLS} forks broke", flush=True)

    began = time.monotonic()
    covered = search.cover(point, boot, process, candidates, target.work)
    print(f"cover: {len(candidates)} instructions may touch shared memory, {covered.placed} were watched in one fork, "
          f"the work came by {len(covered.came)}, in {covered.runs} forks of which {covered.broke} broke ({time.monotonic() - began:.1f} s)", flush=True)
    tries = []
    for one in search.hold(point, boot, process, covered, target.work):
        tries.append(one)
        if one.tried.broke:
            print(f"{'BROKE' if one.repeats() else 'by chance'} pass {one.recipe.passes} {one.instruction.at:6x} "
                  f"{one.instruction.text}, and {one.again} of {search.AGAIN} again")
            for function, line in code.source(program, one.instruction.at):
                print(f"        {function} {line}", flush=True)
    took = time.monotonic() - began
    race = explained(program, process, boot, [one for one in tries if one.repeats()], target)
    broke = [one for one in tries if one.repeats()]
    chance = sum(one.tried.broke for one in tries) - len(broke)
    print(f"searched in {took:.1f} s: held at {len(tries)}, {len(broke)} broke and did again, {chance} broke by chance", flush=True)

    replays = []
    if broke:
        max(broke, key=lambda one: one.again).recipe.save(pathlib.Path("found.json"))
        recipe = Recipe.load(pathlib.Path("found.json"))
        print(f"recipe {recipe.order()}")
        replays = [search.tried(point, boot, recipe, target.work) for _ in range(REPLAYS)]
        print(f"replayed: {sum(t.broke for t in replays)} of {REPLAYS} broke")

    every = controls + [one.tried for one in tries] + replays
    checks = {
        "no fork without a hold broke": not any(t.broke for t in controls),
        "every instruction asked for was watched": covered.placed == covered.asked,
        "what broke is what the source says can": as_the_source_says(target, program, candidates, broke),
        "no stray stops and no errors": not any(t.stray or t.errors for t in every),
    }
    if broke:
        checks["the other side of the race is what the source says it is"] = race is not None and any(
            name in where for where in race["other_in"] for name in OTHER_SIDE[target.name])
        checks["the recipe broke at least 19 of 20 forks"] = sum(t.broke for t in replays) >= REPLAYS * 0.95
    for check, held in checks.items():
        print("PASS" if held else "FAIL", check)
    pathlib.Path("search.json").write_text(json.dumps({
        "target": target.name, "often": often, "candidates": len(candidates), "watched": covered.placed,
        "came": len(covered.came), "seconds": round(took, 1), "median_ready_s": statistics.median(t.ready_s for t in every),
        "tries": [{"at": hex(one.instruction.at), "text": one.instruction.text, "pass": one.recipe.passes, "again": one.again,
                   "source": code.source(program, one.instruction.at)} | dataclasses.asdict(one.tried) for one in tries],
        "controls": [dataclasses.asdict(t) for t in controls], "replays": [dataclasses.asdict(t) for t in replays], "race": race, "checks": checks}, indent=1) + "\n")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a") as out:
            print(f"**{target.name}**: {len(candidates)} instructions may touch shared memory; the work came by "
                  f"{len(covered.came)}; held at {len(tries)}, {len(broke)} broke and did again, {chance} by chance, in {took:.1f} s. By itself {often} of 100 "
                  f"runs of {target.rounds} rounds broke; without a hold {sum(t.broke for t in controls)} of {CONTROLS} forks did; the "
                  f"recipe broke {sum(t.broke for t in replays)} of {len(replays)}.\n", file=out)
            if race:
                print(f"Held: `{race['held']}` in {race['held_in']}. Meanwhile the other processor: `{race['other']}` in "
                      f"{', called from '.join(race['other_in'][:3])}.\n", file=out)
            for one in broke:
                function, line = code.source(program, one.instruction.at)[0]
                print(f"- `{one.instruction.text}` in `{function}`, {line}", file=out)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
