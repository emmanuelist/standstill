"""The instructions of one function of a program, read with objdump."""

from __future__ import annotations

import dataclasses
import re
import subprocess

LINE = re.compile(r"^\s*([0-9a-f]+):\s+(.+?)\s*$")


@dataclasses.dataclass(frozen=True)
class Instruction:
    at: int
    text: str


def parse(listing: str) -> list[Instruction]:
    found = (LINE.match(line) for line in listing.splitlines())
    return [Instruction(int(line[1], 16), re.sub(r"\s+", " ", line[2])) for line in found if line]


def of(program: str, function: str) -> list[Instruction]:
    listing = subprocess.run(["objdump", "-d", "--no-show-raw-insn", f"--disassemble={function}", program],
                             capture_output=True, text=True, check=True).stdout
    if not (instructions := parse(listing)):
        raise ValueError(f"{program} has no function {function}")
    return instructions
