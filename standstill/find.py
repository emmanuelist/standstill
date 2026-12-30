"""The whole way from a program to both sides of its race and a recipe that replays it, told as it goes."""

from __future__ import annotations

import dataclasses
import json
import pathlib
import time

from . import code, machines, search
from .program import Program
from .recipe import Recipe

CONTROLS, REPLAYS = 10, 20


@dataclasses.dataclass(frozen=True)
class Race:
    """The two instructions, where the source has them, and the memory they both use."""

    held: str
    held_in: str
    writes: bool | None
    memory: str
    bytes: int
    other: str
    other_in: list[str]
    other_writes: bool | None
    after_us: int
    # What the monitor said, as it said it, and where the program was.
    said: str
    base: str


@dataclasses.dataclass(frozen=True)
class Found:
    point: str
    boot: str
    candidates: list[code.Instruction]
    covered: search.Covered
    controls: list[search.Tried]
    tries: list[search.Try]
    seconds: float
    race: Race | None
    recipe: Recipe | None
    replays: list[search.Tried]
    # Whether the time was over before every place was tried in every way.
    cut: bool = False

    def broke(self) -> list[search.Try]:
        return [one for one in self.tries if one.repeats()]

    def by_chance(self) -> int:
        return sum(one.tried.broke for one in self.tries) - len(self.broke())

    def save(self, path: pathlib.Path, program: Program) -> None:
        """What a replay needs, and what was found, without the monitor's own words."""
        path.write_text(json.dumps({
            "recipe": self.recipe.fields(), "check": program.check, "within": program.within,
            "how": next(one.tried.how for one in self.broke() if one.recipe == self.recipe), "race": self.race and {name: value for name, value in dataclasses.asdict(self.race).items() if name != "said"},
        }, indent=2) + "\n")


def told(program: str, at: int) -> str:
    return " < ".join(f"{function} {line}" for function, line in code.source(program, at))


def _race(program: str, process: code.Process, boot: str, broke: list[search.Try], work: search.Work) -> Race | None:
    """Both sides: the first instruction that broke for which another thread is known to have raced with it."""
    instructions = code.every(program) if broke else []
    for one in broke:
        found = search.explain(one, boot, process, instructions, work)
        if found and (touch := search.other_side(one.instruction, found.touches)):
            other = [told(program, touch.instruction.at)] if touch.instruction else []
            # A function that ends in a jump to another is not on the stack; the call to it is.
            other += [told(program, call.at) + (f", calling {call.calls()}" if call.calls() else "")
                      for call in touch.callers[:4]]
            return Race(one.instruction.text, told(program, one.instruction.at), one.instruction.writes(), hex(found.memory),
                        found.size, touch.instruction.text if touch.instruction else f"code of {touch.file}", other,
                        touch.writes(), touch.after_us, found.said, hex(process.base))
    return None


def replay(recipe: Recipe, boot: str, work: search.Work, times: int) -> list[search.Tried]:
    return [search.tried(recipe.point, boot, recipe, work) for _ in range(times)]


def share(candidates: list[code.Instruction], came: list[code.Instruction], part: tuple[int, int]) -> list[code.Instruction]:
    """Part K of N of the places the work came by. An instruction is in the same part on every host."""
    which, parts = part
    mine = {one.at for one in candidates[which - 1::parts]}
    return [one for one in came if one.at in mine]


def find(program: Program, passes: int = 3, hold_us: int = 20000, at_once: int = 2, part: tuple[int, int] = (1, 1),
         minutes: float | None = None) -> Found:
    """Searches the program. When nothing is found, the point is removed; else it stays, for the recipe needs it."""
    program.fits()
    candidates = code.shared(program.file)
    with program.waiting() as source:
        process = code.process(source, program.file, program.path)
        point = machines.capture(source)
    boot = machines.boot_disk(point)
    recipe = None
    try:
        controls = [search.tried(point, boot, None, program.work) for _ in range(CONTROLS)]
        alone = [one.how for one in controls if one.broke]
        print(f"no hold: {len(alone)} of {CONTROLS} forks broke", flush=True)
        if len(alone) * 5 > CONTROLS:
            raise RuntimeError(f"it breaks without a hold too often to tell what a hold does: {alone[0]}")

        began = time.monotonic()
        covered = search.cover(point, boot, process, candidates, program.work)
        print(f"cover: {len(candidates)} instructions may touch shared memory, {covered.placed} were watched in one fork, "
              f"the work came by {len(covered.came)}, in {covered.runs} forks of which {covered.broke} broke "
              f"({time.monotonic() - began:.1f} s)", flush=True)
        if part != (1, 1):
            covered = dataclasses.replace(covered, came=share(candidates, covered.came, part))
            print(f"part {part[0]} of {part[1]}: {len(covered.came)} of them", flush=True)
        until = began + 60 * minutes if minutes else None
        tries = []
        for one in search.hold(point, boot, process, covered, program.work, passes, hold_us, at_once, until):
            tries.append(one)
            if one.tried.broke:
                print(f"{'BROKE' if one.repeats() else 'by chance'} pass {one.recipe.passes} {one.instruction.at:6x} "
                      f"{one.instruction.text}, and {one.again} of {search.AGAIN} again: {one.tried.how}\n"
                      f"        {told(program.file, one.instruction.at)}", flush=True)
        seconds = time.monotonic() - began
        broke = [one for one in tries if one.repeats()]
        race, replays = _race(program.file, process, boot, broke, program.work), []
        if broke:
            recipe = max(broke, key=lambda one: one.again).recipe
            replays = replay(recipe, boot, program.work, REPLAYS)
        return Found(point, boot, candidates, covered, controls, tries, seconds, race, recipe, replays,
                     bool(until) and began + seconds > until and not broke)
    finally:
        if not recipe:
            machines.vx("point", "remove", point)


def report(found: Found) -> str:
    broke, race = found.broke(), found.race
    lines = [f"searched in {found.seconds:.1f} s: held at {len(found.tries)}, {len(broke)} broke and did again, "
             f"{found.by_chance()} broke by chance"]
    if found.cut:
        first = {one.recipe.at for one in found.tries if not one.recipe.swap_us}
        swapped = {one.recipe.at for one in found.tries if one.recipe.swap_us}
        lines.append(f"the time was over: {len(first)} of the {len(found.covered.came)} places were held at, {len(swapped)} with a swap")
    if race:
        lines += [f"the race, on the {race.bytes} bytes at {race.memory}:", f"  held   {race.held}", f"         {race.held_in}",
                  f"  other  {race.other} ({race.after_us} us after the hold began)",
                  *(f"         {where}" for where in race.other_in)]
    elif broke:
        lines.append("which other thread it races with is not known")
    if found.recipe:
        lines += [f"recipe {found.recipe.order()}",
                  f"replayed: {sum(one.broke for one in found.replays)} of {len(found.replays)} broke"]
    return "\n".join(lines)
