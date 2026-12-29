"""Forks one point many times and holds a processor at another instruction in each fork.

1. Forks with no hold: the planted race should not show.
2. One fork for each instruction of sell(), held there once: which of them break?
3. The first that breaks is written down as a recipe, and replayed.

It passes when 1. breaks nothing, 2. breaks exactly where the code says it can, and 3. breaks at least 19 times in 20.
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
from lab.targets import TARGETS  # noqa: E402
from standstill import code, machines, monitor  # noqa: E402
from standstill.program import GO, Program  # noqa: E402
from standstill.recipe import Recipe  # noqa: E402
from standstill.search import tried  # noqa: E402

CONTROLS, REPLAYS = 10, 20


def window(instructions: list[code.Instruction]) -> set[int]:
    """Where a held seller has seen the item and not yet taken it: after the first use of the stock, up to its last."""
    uses = [n for n, instruction in enumerate(instructions) if "<stock>" in instruction.text]
    return {instruction.at for instruction in instructions[uses[0] + 1:uses[-1] + 1]}


def main() -> int:
    program = TARGETS["shop"].build("-static", "-no-pie")
    shop = Program(program, ("wait", GO), image="busybox:1.37", waits=True)
    instructions = code.of(program, "sell")
    waiting = code.of(program, "waiting")[0].at
    with shop.waiting() as source:
        # The shop's address space, learned where only it comes by. A fork has the same one.
        monitor.ask(source.monitor, f"arm at={waiting:x} stops=50")
        time.sleep(1)
        learned = monitor.read(source.monitor)
        monitor.ask(source.monitor, "off")
        if learned.stops != 50 or len(learned.spaces) != 1:
            raise RuntimeError(f"the shop's address space is not known: {learned}")
        space = learned.spaces[0]
        point = machines.capture(source)
    boot = machines.boot_disk(point)
    print(f"point {point}, the shop's address space {space:#x}", flush=True)

    controls = [tried(point, boot, None, shop.work) for _ in range(CONTROLS)]
    print(f"no hold: {sum(t.broke for t in controls)} of {CONTROLS} forks broke", flush=True)

    expected, tries = window(instructions), []
    for instruction in instructions:
        found = dataclasses.asdict(tried(point, boot, Recipe(point, instruction.at, 0, space), shop.work))
        tries.append({"at": hex(instruction.at), "text": instruction.text, "expected": instruction.at in expected} | found)
        print(f"{'BROKE' if found['broke'] else '  -  '} {instruction.at:x} {instruction.text:<44} "
              f"stops={found['stops']} elsewhere={found['elsewhere']}", flush=True)

    replays = []
    if broke := [t for t in tries if t["broke"]]:
        Recipe(point, int(broke[0]["at"], 16), 0, space).save(pathlib.Path("recipe.json"))
        recipe = Recipe.load(pathlib.Path("recipe.json"))
        replays = [tried(point, boot, recipe, shop.work) for _ in range(REPLAYS)]
    again = sum(t.broke for t in replays)
    every = [dataclasses.asdict(t) for t in controls] + tries + [dataclasses.asdict(t) for t in replays]
    median = statistics.median(t["ready_s"] for t in every)
    print(f"recipe {recipe.order() if broke else 'none'}\nreplayed: {again} of {REPLAYS} broke")
    print(f"{len(every)} forks, ready and armed in {median:.2f} s at the median")

    checks = {
        "no fork without a hold broke": not any(t.broke for t in controls),
        "forks broke exactly where the code says they can": all(t["broke"] == t["expected"] for t in tries),
        "the recipe broke at least 19 of 20 forks": again >= REPLAYS * 0.95,
        "no stray stops and no errors": not any(t["stray"] or t["errors"] for t in every),
    }
    for check, held in checks.items():
        print("PASS" if held else "FAIL", check)
    pathlib.Path("snapshot.json").write_text(json.dumps(
        {"controls": every[:CONTROLS], "map": tries, "replays": every[CONTROLS + len(tries):], "median_fork_s": median, "checks": checks}, indent=1) + "\n")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a") as out:
            print("| Held before | Broke |\n| - | - |", file=out)
            print(f"| nothing, {CONTROLS} forks | {sum(t.broke for t in controls)} |", file=out)
            for t in tries:
                print(f"| `{t['at']}` `{t['text']}` | {'**yes**' if t['broke'] else 'no'} |", file=out)
            print(f"| the recipe, {REPLAYS} forks | {again} |", file=out)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
