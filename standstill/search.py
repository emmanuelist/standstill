"""Finds where a program breaks when it is held there, from nothing but a point, the program and what "broken" is.

1. Cover. In one fork, every instruction that may touch shared memory has a breakpoint, taken away as it is first come to:
   those that the work comes by are known after one run.
2. Hold. One fork for each of them, held there once, at the first pass; if none breaks, at the second pass, and so on.
3. Explain. Where it broke, the memory the held instruction was about to use is watched during the hold: who else touches it
   is the other side of the race.
"""

from __future__ import annotations

import concurrent.futures
import dataclasses
import time
from collections.abc import Callable, Iterator

from . import code, machines, monitor
from .recipe import Recipe

# Does the work in a machine; whether it broke.
Work = Callable[[machines.Machine], bool]


@dataclasses.dataclass(frozen=True)
class Tried:
    broke: bool
    stops: int
    elsewhere: int
    late: int
    stray: int
    errors: int
    ready_s: float


def tried(point: str, boot: str, recipe: Recipe | None, work: Work) -> Tried:
    """One fork of the point, held as the recipe says, in which the work is done once."""
    began = time.monotonic()
    with machines.fork(point, boot) as copy:
        if recipe:
            monitor.ask(copy.monitor, recipe.order())
        ready = time.monotonic() - began
        broke = work(copy)
        counted = monitor.read(copy.monitor)
    return Tried(broke, counted.stops, counted.elsewhere, counted.late, counted.stray, counted.errors,
                 round(ready, 3))


@dataclasses.dataclass(frozen=True)
class Covered:
    asked: int
    placed: int
    space: int
    came: list[code.Instruction]


def cover(point: str, boot: str, process: code.Process, instructions: list[code.Instruction], work: Work) -> Covered:
    """Which of the instructions the work comes by, in the order it first does, and the program's address space."""
    known = {process.base + instruction.at: instruction for instruction in instructions}
    places = [place for instruction in instructions if (place := process.place(instruction))]
    with machines.fork(point, boot) as copy:
        put = monitor.fields(monitor.ask(copy.monitor, f"cover at={','.join(places)}"))
        work(copy)
        said = monitor.fields(monitor.ask(copy.monitor, "covered"))
    if said["errors"] != "0" or said["stray"] != "0":
        raise RuntimeError(f"the cover did not go as it should: stray={said['stray']} errors={said['errors']}")
    hits = [hit.split(":") for hit in said["hits"].split(",") if hit]
    if len(spaces := {int(space, 16) for _, _, space in hits}) != 1:
        raise RuntimeError(f"{len(spaces)} address spaces came by, not one")
    return Covered(len(instructions), int(put["placed"]), spaces.pop(), [known[int(at, 16)] for at, _, _ in hits])


@dataclasses.dataclass(frozen=True)
class Try:
    instruction: code.Instruction
    recipe: Recipe
    tried: Tried


def hold(point: str, boot: str, process: code.Process, covered: Covered, work: Work,
         passes: int = 3, hold_us: int = 5000, at_once: int = 2) -> Iterator[Try]:
    """Holds at each covered instruction, in `at_once` forks side by side; goes to a later pass only while nothing broke and
    the work comes there again."""
    def held(instruction: code.Instruction) -> Try:
        recipe = Recipe(point, process.base + instruction.at, None, covered.space, number, hold_us)
        return Try(instruction, recipe, tried(point, boot, recipe, work))

    left = covered.came
    with concurrent.futures.ThreadPoolExecutor(at_once) as forks:
        for number in range(1, passes + 1):
            again, broke = [], False
            for one in forks.map(held, left):
                yield one
                broke |= one.tried.broke
                if one.tried.stops:
                    again.append(one.instruction)
            if broke:
                return
            left = again


@dataclasses.dataclass(frozen=True)
class Touch:
    """The other side: which instruction of the program touched the memory, or which file's code did, and what called it."""

    processor: int
    instruction: code.Instruction | None
    file: str
    callers: tuple[int, ...]

    def writes(self) -> bool | None:
        return self.instruction.writes() if self.instruction else None


@dataclasses.dataclass(frozen=True)
class Explained:
    memory: int
    size: int
    broke: bool
    touches: list[Touch]


def touches(line: str, process: code.Process, program: list[code.Instruction], space: int) -> list[Touch]:
    """What a monitor's `touched` says, in the program's terms. The callers are the return addresses still on the stack: the
    nearest are sure to be, one further up may be left from a call that is over."""
    ends = {process.base + one.at + one.length: one for one in program}
    found = []
    for touch in filter(None, monitor.fields(line)["touches"].split(",")):
        after, processor, its, stack = touch.split(":")
        if int(its, 16) != space:
            continue
        after = int(after, 16)
        words = (int(word, 16) for word in stack.split(".") if word)
        callers = tuple(ends[word].at for word in words if word in ends and "call" in ends[word].text)
        found.append(Touch(int(processor), ends.get(after), process.whose(after), callers))
    return found


def explain(one: Try, boot: str, process: code.Process, program: list[code.Instruction], work: Work) -> Explained | None:
    """Holds there again and watches the memory the instruction uses. Where that is, a first fork tells when registers do: a
    second one, with the same memory, watches it from the start. None: it is not known what the instruction uses."""
    if (operand := one.instruction.operand(process.base)) is None:
        return None
    while True:
        with machines.fork(one.recipe.point, boot) as copy:
            monitor.ask(copy.monitor, one.recipe.order(operand))
            broke = work(copy)
            said = monitor.ask(copy.monitor, "touched")
        fields = monitor.fields(said)
        fixed = f"{int(fields['at'], 16):x}:-:-:1:{fields['size']}"
        if fields["at"] == "0":
            return None
        if ":-:-:" in operand:
            return Explained(int(fields["at"], 16), int(fields["size"]), broke,
                             touches(said, process, program, one.recipe.space))
        operand = fixed
