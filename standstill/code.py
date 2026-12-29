"""The instructions of a program, read with objdump, and where they are in a running process."""

from __future__ import annotations

import base64
import dataclasses
import re
import struct
import subprocess

from .machines import Machine

PAGE = 4096
HEAD = re.compile(r"^[0-9a-f]+ <(.+)>:$")
LINE = re.compile(r"^\s*([0-9a-f]+):\t((?:[0-9a-f]{2} )+)\s*\t(.+?)\s*$")
# Names an address without going there, or only keeps the stack.
NO_ACCESS = re.compile(r"^(?:(?:bnd|notrack|data16|cs|ds) )*(?:lea|nop|push|pop|call|ret|endbr|prefetch)")
STACK = re.compile(r"\(%[re][sb]p[,)]")


@dataclasses.dataclass(frozen=True)
class Instruction:
    at: int
    text: str
    function: str = ""
    byte: int = 0

    def shared(self) -> bool:
        """Whether it reads or writes memory that another thread may: any but that at the stack's own registers."""
        operands = self.text.split("#")[0].split("<")[0]
        return "(" in operands and not NO_ACCESS.match(self.text) and not STACK.search(operands)


def parse(listing: str) -> list[Instruction]:
    found, function = [], ""
    for line in listing.splitlines():
        if head := HEAD.match(line):
            function = head[1]
        elif code := LINE.match(line):
            found.append(Instruction(int(code[1], 16), re.sub(r"\s+", " ", code[3]), function, int(code[2][:2], 16)))
    return found


def _listing(program: str, *which: str) -> list[Instruction]:
    return parse(subprocess.run(["objdump", "-d", "--insn-width=16", *which, program],
                                capture_output=True, text=True, check=True).stdout)


def of(program: str, function: str) -> list[Instruction]:
    if not (instructions := _listing(program, f"--disassemble={function}")):
        raise ValueError(f"{program} has no function {function}")
    return instructions


def shared(program: str) -> list[Instruction]:
    """Every instruction of the program's own code that may touch memory another thread does."""
    return [instruction for instruction in _listing(program, "--section=.text") if instruction.shared()]


def source(program: str, at: int) -> list[tuple[str, str]]:
    """The function and the source line of an instruction, then those it was inlined into, as far as the program tells."""
    said = subprocess.run(["addr2line", "-i", "-f", "-s", "-e", program, hex(at)],
                          capture_output=True, text=True, check=True).stdout.splitlines()
    return [(function, re.sub(r" \(discriminator \d+\)", "", line)) for function, line in zip(said[::2], said[1::2])]


@dataclasses.dataclass(frozen=True)
class Process:
    """A program running in a machine: how far from its file's addresses it is, and which physical pages it is in."""

    pid: int
    base: int
    pages: dict[int, int]

    def place(self, instruction: Instruction) -> str | None:
        """The instruction as a monitor's `cover` takes it."""
        at = self.base + instruction.at
        if (page := self.pages.get(at // PAGE)) is None:
            return None
        return f"{at:x}:{page * PAGE + at % PAGE:x}:{instruction.byte:x}"


def ranges(maps: str, path: str) -> tuple[int, list[tuple[int, int]]]:
    """Where the first byte of the file is, and the pages from which it is run, as (first, count)."""
    first, run = None, []
    for mapping in maps.splitlines():
        fields = mapping.split(maxsplit=5)
        if len(fields) < 6 or fields[5] != path:
            continue
        begin, end = (int(part, 16) for part in fields[0].split("-"))
        if int(fields[2], 16) == 0 and first is None:
            first = begin
        if "x" in fields[1]:
            run.append((begin // PAGE, (end - begin) // PAGE))
    if first is None or not run:
        raise ValueError(f"{path} is not mapped as a program")
    return first, run


def frames(first: int, raw: bytes) -> dict[int, int]:
    """/proc/PID/pagemap from page `first` on: the physical page of each that is in memory."""
    entries = struct.unpack(f"<{len(raw) // 8}Q", raw)
    return {first + n: entry & (1 << 55) - 1 for n, entry in enumerate(entries) if entry >> 63 and entry & (1 << 55) - 1}


def process(machine: Machine, program: str, path: str) -> Process:
    """The one process of the machine that runs `path`, which is `program` here. Its code is read in whole first."""
    pids = machine.run(f'for p in /proc/[0-9]*; do [ "$(readlink $p/exe)" = {path} ] && echo ${{p#/proc/}}; done; true').split()
    if len(pids) != 1:
        raise RuntimeError(f"{len(pids)} processes run {path}, not one")
    pid = int(pids[0])
    first, run = ranges(machine.run(f"cat /proc/{pid}/maps"), path)
    pages: dict[int, int] = {}
    for begin, count in run:
        raw = machine.run(f"dd if=/proc/{pid}/mem of=/dev/null bs={PAGE} skip={begin} count={count} 2>/dev/null; "
                          f"dd if=/proc/{pid}/pagemap bs=8 skip={begin} count={count} 2>/dev/null | base64")
        pages |= frames(begin, base64.b64decode(raw))
    if not pages:
        raise RuntimeError(f"where {path} is in the machine's memory is not known")
    with open(program, "rb") as file:
        moved = struct.unpack("<H", file.read(18)[16:])[0] == 3  # ET_DYN: its addresses count from where it is put
    return Process(pid, first if moved else 0, pages)
