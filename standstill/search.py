"""Finds where a program breaks when it is held there, from nothing but a point, the program and what "broken" is.

1. Cover. In one fork, every instruction that may touch shared memory has a breakpoint, taken away as it is first come to:
   those that the work comes by are known after one run. More forks do the same with those not come to yet, until one adds
   none: a program that breaks half way, or takes another way, does not hide the rest.
2. Hold. One fork for each of them, held there once, at the first pass; if none breaks, at the second pass, and so on. A
   race can also happen by chance in a fork that is held somewhere else: only a break that repeats counts.
   A thread that is held too long may come back when all is over. So if none broke, once more for each, now holding for
   longer and watching the memory the instruction is about to use: when another thread writes to it, the two change
   places. The held one goes on at once with what was written, and the writer waits.
3. Explain. Where it broke, the memory the held instruction was about to use is watched during the hold: who else touches it
   is the other side of the race.
"""

from __future__ import annotations

import concurrent.futures
import dataclasses
import subprocess
import time
from collections.abc import Callable, Iterator

from . import code, machines, monitor
from .recipe import Recipe

# Does the work in a machine: how it broke, or nothing when it did not.
Work = Callable[[machines.Machine], str]
AGAIN = 5
# How much longer a thread is held when it may change places with another.
LONGER = 10


@dataclasses.dataclass(frozen=True)
class Tried:
    broke: bool
    stops: int
    elsewhere: int
    late: int
    stray: int
    errors: int
    ready_s: float
    how: str = ""
    swaps: int = 0


def tried(point: str, boot: str, recipe: Recipe | None, work: Work) -> Tried:
    """One fork of the point, held as the recipe says, in which the work is done once."""
    began = time.monotonic()
    with machines.fork(point, boot) as copy:
        if recipe:
            monitor.ask(copy.monitor, recipe.order())
        ready = time.monotonic() - began
        how = work(copy)
        counted = monitor.read(copy.monitor)
    return Tried(bool(how), counted.stops, counted.elsewhere, counted.late, counted.stray, counted.errors,
                 round(ready, 3), how, counted.swaps)


def sure(point: str, boot: str, recipe: Recipe | None, work: Work) -> Tried:
    """The same, once more if the machine could not be made or asked: a long search should not end for that."""
    try:
        return tried(point, boot, recipe, work)
    except (RuntimeError, OSError, monitor.Refused, subprocess.SubprocessError):
        time.sleep(1)
        return tried(point, boot, recipe, work)


@dataclasses.dataclass(frozen=True)
class Covered:
    asked: int
    placed: int
    space: int
    came: list[code.Instruction]
    runs: int = 1
    broke: int = 0


def cover(point: str, boot: str, process: code.Process, instructions: list[code.Instruction], work: Work,
          runs: int = 6) -> Covered:
    """Which of the instructions the work comes by, in the order it first does, and the program's address space."""
    known = {process.base + instruction.at: instruction for instruction in instructions}
    places = {at: place for at, instruction in known.items() if (place := process.place(instruction))}
    placed, spaces, came, broke = None, set(), [], 0
    for run in range(1, runs + 1):
        with machines.fork(point, boot) as copy:
            put = monitor.fields(monitor.ask(copy.monitor, f"cover at={','.join(places.values())}"))
            broke += bool(work(copy))
            said = monitor.fields(monitor.ask(copy.monitor, "covered"))
        if said["errors"] != "0" or said["stray"] != "0":
            raise RuntimeError(f"the cover did not go as it should: stray={said['stray']} errors={said['errors']}")
        placed = int(put["placed"]) if placed is None else placed
        hits = [hit.split(":") for hit in said["hits"].split(",") if hit]
        spaces |= {int(space, 16) for _, _, space in hits}
        came += [known[int(at, 16)] for at, _, _ in hits]
        for at, _, _ in hits:
            del places[int(at, 16)]
        if not hits or not places:
            break
    if len(spaces) != 1:
        raise RuntimeError(f"{len(spaces)} address spaces came by, not one")
    return Covered(len(instructions), placed or 0, spaces.pop(), came, run, broke)


@dataclasses.dataclass(frozen=True)
class Try:
    instruction: code.Instruction
    recipe: Recipe
    tried: Tried
    # Of AGAIN more forks held the same way, how many broke; none are made when the first did not.
    again: int = 0

    def repeats(self) -> bool:
        return self.tried.broke and self.again * 2 > AGAIN


def hold(point: str, boot: str, process: code.Process, covered: Covered, work: Work,
         passes: int = 3, hold_us: int = 20000, at_once: int = 2, until: float | None = None) -> Iterator[Try]:
    """Holds at each covered instruction, in `at_once` forks side by side; goes to a later pass only while no break repeats and
    the work comes there again. When it is later than `until`, it goes to no more."""
    def held(instruction: code.Instruction) -> Try | None:
        if until and time.monotonic() > until:
            return None
        recipe = Recipe(point, process.base + instruction.at, None, covered.space, number, hold_us)
        if swap:
            recipe = dataclasses.replace(recipe, hold_us=LONGER * hold_us, watch=instruction.operand(process.base), swap_us=hold_us)
        first = sure(point, boot, recipe, work)
        again = sum(sure(point, boot, recipe, work).broke for _ in range(AGAIN)) if first.broke else 0
        return Try(instruction, recipe, first, again)

    with concurrent.futures.ThreadPoolExecutor(at_once) as forks:
        for swap in (False, True):
            left = [one for one in covered.came if not swap or one.operand(process.base)]
            for number in range(1, passes + 1):
                later, found = [], False
                for one in forks.map(held, left):
                    if one is None:
                        return
                    yield one
                    found |= one.repeats()
                    if one.tried.stops:
                        later.append(one.instruction)
                if found:
                    return
                left = later


@dataclasses.dataclass(frozen=True)
class Touch:
    """The other side: which instruction of the program touched the memory, or which file's code did, and what called it."""

    processor: int
    after_us: int
    instruction: code.Instruction | None
    file: str
    callers: tuple[code.Instruction, ...]

    def writes(self) -> bool | None:
        return self.instruction.writes() if self.instruction else None


@dataclasses.dataclass(frozen=True)
class Explained:
    memory: int
    size: int
    broke: bool
    touches: list[Touch]
    # What the monitor said, as it said it.
    said: str


def touches(line: str, process: code.Process, program: list[code.Instruction], space: int) -> list[Touch]:
    """What a monitor's `touched` says of the threads that were not held, in the program's terms: before the hold those of
    other processors, during it any, for the held one does not get to it. The callers are the return addresses still on the stack: the
    nearest are sure to be, one further up may be left from a call that is over."""
    ends = {process.base + one.at + one.length: one for one in program}
    found, said = [], monitor.fields(line)
    for touch in filter(None, said["touches"].split(",")):
        after, processor, its, when, stack = touch.split(":")
        if int(its, 16) != space or (processor == said["cpu"] and int(when) < 0):
            continue
        after = int(after, 16)
        words = (int(word, 16) for word in stack.split(".") if word)
        callers = tuple(ends[word] for word in words if word in ends and "call" in ends[word].text)
        found.append(Touch(int(processor), int(when), ends.get(after), process.whose(after), callers))
    return found


def other_side(held: code.Instruction, found: list[Touch], just_before_us: int = 200) -> Touch | None:
    """The first touch during the hold that races with the held instruction: one of the two writes. If there is none, the last
    one that came so little before that the held processor was already there: it takes some microseconds from its stop until
    the hold is noted. One that nothing of the program made is not told: a thread that ends clears up its memory too."""
    racing = [touch for touch in found if (touch.instruction or touch.callers)
              and (held.writes() is not False or touch.writes() is not False)]
    during = [touch for touch in racing if touch.after_us >= 0]
    before = [touch for touch in racing if -just_before_us <= touch.after_us < 0]
    return during[0] if during else before[-1] if before else None


def explain(one: Try, boot: str, process: code.Process, program: list[code.Instruction], work: Work) -> Explained | None:
    """Holds there again and watches the memory the instruction uses. Where that is, a first fork tells when registers do: a
    second one, with the same memory, watches it from the start. None: it is not known what the instruction uses."""
    if (operand := one.instruction.operand(process.base)) is None:
        return None
    while True:
        with machines.fork(one.recipe.point, boot) as copy:
            monitor.ask(copy.monitor, one.recipe.order(operand))
            broke = bool(work(copy))
            said = monitor.ask(copy.monitor, "touched")
        fields = monitor.fields(said)
        fixed = f"{int(fields['at'], 16):x}:-:-:1:{fields['size']}"
        if fields["at"] == "0":
            return None
        if ":-:-:" in operand:
            return Explained(int(fields["at"], 16), int(fields["size"]), broke,
                             touches(said, process, program, one.recipe.space), said)
        operand = fixed
