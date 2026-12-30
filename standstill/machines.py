"""Makes, forks and removes machines with vx, and knows which monitor each has."""

from __future__ import annotations

import contextlib
import dataclasses
import itertools
import json
import subprocess
import threading
import time
from collections.abc import Iterator

from . import monitor


def vx(*words: str, within: float = 120) -> str:
    try:
        # What a broken program says may be anything.
        done = subprocess.run(["vx", *words], capture_output=True, text=True, errors="replace", timeout=within)
    except FileNotFoundError:
        raise RuntimeError("vx is not here: run lab/setup.sh on this host, then `. .virtax-state/env` in this shell") from None
    if done.returncode:
        raise RuntimeError(f"vx {' '.join(words)}: exit {done.returncode}: {done.stderr.strip() or done.stdout.strip()}")
    return done.stdout


def made(*words: str, within: float = 120) -> dict:
    return json.loads(vx("--json", *words, within=within))


@dataclasses.dataclass(frozen=True)
class Machine:
    id: str
    monitor: int

    def run(self, script: str, within: float = 60) -> str:
        return vx("machine", "exec", "--no-terminal", self.id, "--", "sh", "-c", script, within=within)

    def write(self, file: str, path: str) -> None:
        """Puts a file of this host into the machine, to be run there."""
        vx("machine", "fs", "write", self.id, path, "--input", file, "--mode", "755")


_numbers = itertools.count(1)
_making = threading.Lock()


def _make(disk: str, *words: str) -> Machine:
    """Machines are made one at a time: the monitor that begins to listen meanwhile is the new machine's."""
    before = monitor.listening()
    id = made("machine", "create", disk, "--name", f"standstill-{next(_numbers)}", "--wait", *words)["id"]
    until = time.monotonic() + 10
    while len(new := monitor.listening() - before) != 1:
        if len(new) > 1 or time.monotonic() > until:
            _remove(id)
            raise RuntimeError(f"which monitor {id} has is not known: {sorted(new)} are new")
        time.sleep(0.01)
    return Machine(id, new.pop())


def _remove(id: str) -> None:
    vx("machine", "stop", id, "--force", "--wait")
    vx("machine", "remove", id, "--disks", "all")


@contextlib.contextmanager
def machine(disk: str, *words: str) -> Iterator[Machine]:
    """A running machine from `disk`, removed with its disks at the end."""
    with _making:
        made_one = _make(disk, *words)
    try:
        yield made_one
    finally:
        _remove(made_one.id)


def capture(source: Machine) -> str:
    point = made("machine", "capture", source.id)["id"]
    vx("point", "wait", point)
    return point


def boot_disk(point: str) -> str:
    return next(disk["disk"] for disk in made("point", "get", point)["disks"] if disk["name"] == "boot")


@contextlib.contextmanager
def fork(point: str, boot: str) -> Iterator[Machine]:
    """A machine that goes on from `point`, on a disk of its own."""
    disk = made("disk", "copy", boot)["id"]
    with machine(disk, "--point", point) as copy:
        yield copy
