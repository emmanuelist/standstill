"""Forks one point many times and holds a processor at another instruction in each fork.

1. Forks with no hold: the planted race should not show.
2. One fork for each instruction of sell(), held there once: which of them break?
3. The first that breaks is written down as a recipe, and replayed.

It passes when 1. breaks nothing, 2. breaks exactly where the code says it can, and 3. breaks at least 19 times in 20.
"""

from __future__ import annotations

import json
import os
import pathlib
import statistics
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
from standstill import code, machines, monitor  # noqa: E402
from standstill.recipe import Recipe  # noqa: E402

CONTROLS, REPLAYS = 10, 20
OPEN = ": > /go; i=0; while [ ! -s /result ] && [ $i -lt 1000 ]; do usleep 10000; i=$((i+1)); done; cat /result"


def tried(point: str, boot: str, recipe: Recipe | None) -> dict:
    """One fork of the point, held as the recipe says, in which the shop opens once."""
    began = time.monotonic()
    with machines.fork(point, boot) as copy:
        if recipe:
            monitor.ask(copy.monitor, recipe.order())
        forked = time.monotonic() - began
        said = copy.run(OPEN).strip()
        counted = monitor.read(copy.monitor)
    if said not in ("rounds=1 sold_twice=0", "rounds=1 sold_twice=1"):
        raise RuntimeError(f"the shop said {said!r}")
    return {"broke": said.endswith("=1"), "stops": counted.stops, "elsewhere": counted.elsewhere,
            "stray": counted.stray, "errors": counted.errors, "fork_s": round(forked, 3)}


def window(instructions: list[code.Instruction]) -> set[int]:
    """Where a held seller has seen the item and not yet taken it: after the first use of the stock, up to its last."""
    uses = [n for n, instruction in enumerate(instructions) if "<stock>" in instruction.text]
    return {instruction.at for instruction in instructions[uses[0] + 1:uses[-1] + 1]}


def main() -> int:
    subprocess.run("gcc -O2 -static -no-pie -pthread -o shop guest/shop.c".split(), check=True)
    instructions = code.of("shop", "sell")
    waiting = code.of("shop", "waiting")[0].at
    disk = machines.made("disk", "from-image", "docker.io/library/busybox:1.37")["id"]
    machines.vx("disk", "wait", disk)

    with machines.machine(disk, "--cpus", "2", "--memory", "512M", "--", "sleep", "86400") as source:
        machines.vx("machine", "fs", "write", source.id, "/shop", "--input", "shop", "--mode", "755")
        source.run("/shop wait /go >/result 2>&1 </dev/null &")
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

    controls = [tried(point, boot, None) for _ in range(CONTROLS)]
    print(f"no hold: {sum(t['broke'] for t in controls)} of {CONTROLS} forks broke", flush=True)

    expected, tries = window(instructions), []
    for instruction in instructions:
        found = tried(point, boot, Recipe(point, instruction.at, 0, space))
        tries.append({"at": hex(instruction.at), "text": instruction.text, "expected": instruction.at in expected} | found)
        print(f"{'BROKE' if found['broke'] else '  -  '} {instruction.at:x} {instruction.text:<44} "
              f"stops={found['stops']} elsewhere={found['elsewhere']}", flush=True)

    replays = []
    if broke := [t for t in tries if t["broke"]]:
        Recipe(point, int(broke[0]["at"], 16), 0, space).save(pathlib.Path("recipe.json"))
        recipe = Recipe.load(pathlib.Path("recipe.json"))
        replays = [tried(point, boot, recipe) for _ in range(REPLAYS)]
    again = sum(t["broke"] for t in replays)
    every = controls + tries + replays
    median = statistics.median(t["fork_s"] for t in every)
    print(f"recipe {recipe.order() if broke else 'none'}\nreplayed: {again} of {REPLAYS} broke")
    print(f"{len(every)} forks, ready and armed in {median:.2f} s at the median")

    checks = {
        "no fork without a hold broke": not any(t["broke"] for t in controls),
        "forks broke exactly where the code says they can": all(t["broke"] == t["expected"] for t in tries),
        "the recipe broke at least 19 of 20 forks": again >= REPLAYS * 0.95,
        "no stray stops and no errors": not any(t["stray"] or t["errors"] for t in every),
    }
    for check, held in checks.items():
        print("PASS" if held else "FAIL", check)
    pathlib.Path("snapshot.json").write_text(json.dumps(
        {"controls": controls, "map": tries, "replays": replays, "median_fork_s": median, "checks": checks}, indent=1) + "\n")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a") as out:
            print("| Held before | Broke |\n| - | - |", file=out)
            print(f"| nothing, {CONTROLS} forks | {sum(t['broke'] for t in controls)} |", file=out)
            for t in tries:
                print(f"| `{t['at']}` `{t['text']}` | {'**yes**' if t['broke'] else 'no'} |", file=out)
            print(f"| the recipe, {REPLAYS} forks | {again} |", file=out)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
