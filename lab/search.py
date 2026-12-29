"""Finds the shop's race without being told where it is.

The search gets the program, a point in which it waits, and "the item was sold twice". It is not given a function, a line or a
processor. Only when it is done is what it found compared with where the code says the race is.

It passes when no fork breaks without a hold, the search breaks exactly the instructions that can, and the first of them, as a
recipe, breaks at least 19 forks of 20.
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
from lab import shop, snapshot  # noqa: E402
from standstill import code, machines, search  # noqa: E402
from standstill.recipe import Recipe  # noqa: E402

CONTROLS, REPLAYS = 10, 20


def main() -> int:
    # An ordinary build: position-independent, with the C library of the image.
    program = shop.built()
    candidates = code.shared(program)
    with shop.waiting("ubuntu:26.04") as source:
        time.sleep(0.5)
        process = code.process(source, program, "/shop")
        point = machines.capture(source)
    boot = machines.boot_disk(point)

    controls = [search.tried(point, boot, None, shop.opened) for _ in range(CONTROLS)]
    print(f"no hold: {sum(t.broke for t in controls)} of {CONTROLS} forks broke", flush=True)

    began = time.monotonic()
    covered = search.cover(point, boot, process, candidates, shop.opened)
    print(f"cover: {len(candidates)} instructions may touch shared memory, {covered.placed} were watched in one fork, "
          f"the work came by {len(covered.came)} ({time.monotonic() - began:.1f} s)", flush=True)
    tries = []
    for one in search.hold(point, boot, process, covered, shop.opened):
        tries.append(one)
        where = code.line(program, one.instruction.at)
        print(f"{'BROKE' if one.tried.broke else '  -  '} pass {one.recipe.passes} {one.instruction.at:6x} "
              f"{one.instruction.function:<8} {where:<12} {one.instruction.text}", flush=True)
    took = time.monotonic() - began
    broke = [one for one in tries if one.tried.broke]
    print(f"searched in {took:.1f} s: {len(tries)} forks held, {len(broke)} broke", flush=True)

    replays = []
    if broke:
        broke[0].recipe.save(pathlib.Path("found.json"))
        recipe = Recipe.load(pathlib.Path("found.json"))
        print(f"recipe {recipe.order()}")
        replays = [search.tried(point, boot, recipe, shop.opened) for _ in range(REPLAYS)]
    again = sum(t.broke for t in replays)
    print(f"replayed: {again} of {REPLAYS} broke")

    # Only now, where the code says the race is.
    window = snapshot.window(code.of(program, "sell"))
    can = {instruction.at for instruction in candidates if instruction.at in window}
    every = controls + [one.tried for one in tries] + replays
    checks = {
        "no fork without a hold broke": not any(t.broke for t in controls),
        "every instruction asked for was watched": covered.placed == covered.asked,
        "the search broke exactly the instructions that can": {one.instruction.at for one in broke} == can,
        "the recipe broke at least 19 of 20 forks": again >= REPLAYS * 0.95,
        "no stray stops and no errors": not any(t.stray or t.errors for t in every),
    }
    for check, held in checks.items():
        print("PASS" if held else "FAIL", check)
    pathlib.Path("search.json").write_text(json.dumps({
        "candidates": len(candidates), "watched": covered.placed, "came": len(covered.came), "seconds": round(took, 1),
        "median_ready_s": statistics.median(t.ready_s for t in every),
        "tries": [{"at": hex(one.instruction.at), "function": one.instruction.function, "text": one.instruction.text,
                   "line": code.line(program, one.instruction.at), "pass": one.recipe.passes} | dataclasses.asdict(one.tried)
                  for one in tries],
        "controls": [t.broke for t in controls], "replays": [t.broke for t in replays], "checks": checks}, indent=1) + "\n")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a") as out:
            print(f"{len(candidates)} instructions may touch shared memory; the work came by {len(covered.came)}; "
                  f"{len(tries)} forks held, {len(broke)} broke, in {took:.1f} s. Without a hold "
                  f"{sum(t.broke for t in controls)} of {CONTROLS} broke; the recipe broke {again} of {REPLAYS}.\n", file=out)
            print("| Broke when held before | Line |\n| - | - |", file=out)
            for one in broke:
                print(f"| `{one.instruction.text}` in `{one.instruction.function}` | "
                      f"{code.line(program, one.instruction.at)} |", file=out)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
