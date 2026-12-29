"""The shop of guest/shop.c in a machine, waiting to be opened."""

from __future__ import annotations

import contextlib
import subprocess
from collections.abc import Iterator

from standstill import machines

OPEN = ": > /go; i=0; while [ ! -s /result ] && [ $i -lt 1000 ]; do sleep 0.01; i=$((i+1)); done; cat /result"


def built(*flags: str) -> str:
    subprocess.run(["gcc", "-O2", "-g", "-pthread", *flags, "-o", "shop", "guest/shop.c"], check=True)
    return "shop"


def opened(copy: machines.Machine) -> bool:
    """Opens the shop once: whether its one item was sold twice."""
    said = copy.run(OPEN).strip()
    if said not in ("rounds=1 sold_twice=0", "rounds=1 sold_twice=1"):
        raise RuntimeError(f"the shop said {said!r}")
    return said.endswith("=1")


@contextlib.contextmanager
def waiting(image: str) -> Iterator[machines.Machine]:
    disk = machines.made("disk", "from-image", f"docker.io/library/{image}")["id"]
    machines.vx("disk", "wait", disk)
    with machines.machine(disk, "--cpus", "2", "--memory", "512M", "--", "sleep", "86400") as source:
        machines.vx("machine", "fs", "write", source.id, "/shop", "--input", "shop", "--mode", "755")
        source.run("/shop wait /go >/result 2>&1 </dev/null &")
        yield source
