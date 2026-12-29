"""A program to search: how it is started in a machine and kept before its main, and what "broken" is."""

from __future__ import annotations

import contextlib
import dataclasses
import pathlib
import shlex
import signal
import subprocess
import tempfile
import time
from collections.abc import Iterator

from . import machines

# Where the program's things are in a machine: the gate, what it said, and the status it ended with.
AT = "/standstill"
GO = f"{AT}/go"
GATE = pathlib.Path(__file__).parent.parent / "guest/gate.c"


def gate(folder: str, at: str = AT) -> str:
    """Builds the library that keeps a program waiting."""
    built = f"{folder}/gate.so"
    subprocess.run(["gcc", "-O2", "-shared", "-fPIC", "-nostdlib", "-fno-stack-protector", f'-DAT="{at}"', "-o", built, GATE],
                   check=True)
    return built


@dataclasses.dataclass(frozen=True)
class Program:
    file: str
    words: tuple[str, ...] = ()
    # A shell command in the machine, with what the program said as its input and the status it ended with as $status.
    # It fails when the program is broken.
    check: str = '[ "$status" = 0 ]'
    within: int = 10
    image: str = "ubuntu:26.04"
    files: tuple[str, ...] = ()
    memory: str = "512M"
    # Whether it waits for GO by itself. Any other is kept before its main.
    waits: bool = False

    @property
    def path(self) -> str:
        return f"/{pathlib.Path(self.file).name}"

    def fits(self) -> None:
        """Refuses a file that cannot be searched."""
        with open(self.file, "rb") as file:
            head = file.read(64)
        if head[:4] != b"\x7fELF" or head[4:6] != b"\2\1" or head[18:20] != b"\x3e\0":
            raise ValueError(f"{self.file} is not a program for Linux on x86-64")
        for file in self.files:
            if not pathlib.Path(file).is_file():
                raise ValueError(f"{file} is not a file")
        if not self.waits and "INTERP" not in subprocess.run(["readelf", "-lW", self.file], capture_output=True, text=True, check=True).stdout:
            raise ValueError(f"{self.file} is linked statically, so nothing can keep it before its main: let it wait for {GO} "
                             "itself and say --waits")

    @contextlib.contextmanager
    def waiting(self) -> Iterator[machines.Machine]:
        """A machine in which the program is in memory and has not begun."""
        disk = machines.made("disk", "from-image", f"docker.io/library/{self.image}" if "/" not in self.image else self.image)["id"]
        machines.vx("disk", "wait", disk)
        with machines.machine(disk, "--cpus", "2", "--memory", self.memory, "--", "sleep", "86400") as source, \
                tempfile.TemporaryDirectory() as folder:
            source.run(f"mkdir {AT}")
            for file in (self.file, *self.files):
                source.write(file, f"/{pathlib.Path(file).name}")
            if not self.waits:
                source.write(gate(folder), f"{AT}/gate.so")
            source.run(f"cd /; ({'' if self.waits else f'LD_PRELOAD={AT}/gate.so '}{shlex.join([self.path, *self.words])} "
                       f">{AT}/said 2>&1 </dev/null; echo $? >{AT}/ended; mv {AT}/ended {AT}/status) >/dev/null 2>&1 </dev/null &")
            here = f"[ -e {AT}/here ]" if not self.waits else "sleep 0.5"
            said = source.run(f"i=0; until {here} || [ -e {AT}/status ] || [ $i -ge 500 ]; do sleep 0.01; i=$((i+1)); done; "
                              f"if [ -e {AT}/status ] || ! {here}; then echo; tail -c 1000 {AT}/said; fi")
            if said:
                raise RuntimeError(f"{self.path} did not get as far as its main in {self.image}: {said.strip()}")
            yield source

    def work(self, copy: machines.Machine) -> str:
        """Lets it go on to its end: how it broke, or nothing when it did not."""
        said = copy.run(f": >{GO}; i=0; until [ -e {AT}/status ] || [ $i -ge {self.within * 100} ]; do sleep 0.01; i=$((i+1)); done\n"
                        f"[ -e {AT}/status ] || {{ echo hangs; exit; }}\n"
                        f"status=$(cat {AT}/status); export status\n"
                        f"if ({self.check}\n) <{AT}/said >/dev/null 2>&1; then echo fine; exit; fi\n"
                        f"echo $status; tail -c 300 {AT}/said", within=60 + 3 * self.within)
        return how(said, self.within)


def how(said: str, within: int) -> str:
    word, _, rest = said.partition("\n")
    if word == "fine":
        return ""
    if word == "hangs":
        return f"it did not end in {within} s"
    if not word.isdigit():
        raise RuntimeError(f"the machine said {said!r}")
    status, last = int(word), " ".join(rest.split())
    ended = f"it died of {signal.Signals(status - 128).name}" if status - 128 in set(signal.Signals) else f"it ended with status {status}"
    return ended + (f", saying {last!r}" if last else "")
