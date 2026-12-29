"""What ThreadSanitizer says of the same programs: python3 lab/compare.py

Each is built again with gcc -fsanitize=thread and run ten times, 100 rounds each. Told are the places it warns of, and in how
many of the ten runs. It wants no virtax and no luck: a warning means that nothing orders two uses of the same memory."""

from __future__ import annotations

import collections
import concurrent.futures
import json
import os
import pathlib
import re
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
from lab.targets import TARGETS, Whole  # noqa: E402

RUNS = 10


def warned(name: str) -> tuple[str, dict]:
    target = TARGETS[name]
    file = pathlib.Path(target.build("-fsanitize=thread")).absolute()
    words = [word.replace("/pbzip2.cpp", f"fetched/{name}/pbzip2.cpp") for word in target.many()] if isinstance(target, Whole) else ["100"]
    places: collections.Counter = collections.Counter()
    ended: collections.Counter = collections.Counter()
    for _ in range(RUNS):
        # Its shadow memory wants the program where it is without randomised addresses.
        done = subprocess.run(["setarch", "-R", file, *words], capture_output=True, text=True, timeout=300)
        said = done.stderr
        ended[done.returncode] += 1
        # 66 is how it ends a program it warned of. Any other end but a good one means that it did not get to look.
        if done.returncode not in (0, 1, 66) or "FATAL" in said:
            raise RuntimeError(f"{name} ended with {done.returncode}: {said[-2000:]}")
        places.update({f"{where[2]} {where[1]}" for where in
                       re.finditer(r"^SUMMARY: ThreadSanitizer: .*?([^/ ]+:\d+)(?::\d+)? in (.+)$", said, re.MULTILINE)})
    return name, {"places": places, "ended": ended}


def main() -> int:
    with concurrent.futures.ThreadPoolExecutor(os.cpu_count()) as runs:
        found = dict(runs.map(warned, TARGETS))
    for name, of in found.items():
        places = of["places"]
        print(f"{name}: " + (f"warns at {len(places)} places" if places else "no warning")
              + f", ended with status {', '.join(f'{status} in {times}' for status, times in of['ended'].items())} of {RUNS} runs")
        for place, runs_ in places.most_common():
            print(f"  {runs_:2} of {RUNS}  {place}")
    pathlib.Path("compare.json").write_text(json.dumps(found, indent=1) + "\n")
    broken = [name for name in TARGETS if f"{name}-fixed" in TARGETS]
    for name in broken:
        functions = {place.split(":")[0].rsplit(" ", 1)[0] for place in found[name]["places"]} \
            & {place.split(":")[0].rsplit(" ", 1)[0] for place in found[f"{name}-fixed"]["places"]}
        print(f"{name}: {len(functions)} functions are warned of in the fixed version too: {', '.join(sorted(functions))}")
    # The comparison is worth nothing if it did not run as it should: it must warn of the race that was planted.
    return 0 if found["shop"]["places"] else 1


if __name__ == "__main__":
    sys.exit(main())
