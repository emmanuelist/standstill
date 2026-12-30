"""python3 -m standstill find PROGRAM [ARGUMENT...]    searches a program for a race
python3 -m standstill replay found.json            makes the race it found happen again

Runs on a host where lab/setup.sh has put virtax with Standstill's monitor."""

from __future__ import annotations

import argparse
import collections
import json
import pathlib
import subprocess
import sys
import traceback

from . import machines, monitor
from .find import find, replay, report
from .program import GO, Program
from .recipe import Recipe


def _part(said: str) -> tuple[int, int]:
    which, _, parts = said.partition("/")
    if not (which.isdigit() and parts.isdigit() and 1 <= int(which) <= int(parts)):
        raise argparse.ArgumentTypeError(f"{said} is not K/N with K from 1 to N")
    return int(which), int(parts)


def _words() -> argparse.ArgumentParser:
    words = argparse.ArgumentParser(prog="standstill", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    does = words.add_subparsers(dest="does", required=True)
    finds = does.add_parser("find", help="search a program for a race",
                            description="Searches a program for a race. The exit status is 1 when one is found, and 0 when none is.")
    finds.add_argument("--check", default=Program.check, metavar="COMMAND",
                       help="a shell command that fails when the program is broken; it is run in the machine, with what the program "
                            "said as its input and the status it ended with as $status (default: %(default)s)")
    finds.add_argument("--within", type=int, default=Program.within, metavar="SECONDS",
                       help="a program that has not ended by then is broken too (default: %(default)s)")
    finds.add_argument("--image", default=Program.image, help="what the machine is made from; with its registry when it is not one of Docker's own (default: %(default)s)")
    finds.add_argument("--memory", default=Program.memory, help="of the machine (default: %(default)s)")
    finds.add_argument("--file", action="append", default=[], help="one more file to put into the machine's / (as often as needed)")
    finds.add_argument("--waits", action="store_true", help=f"the program itself waits until {GO} is there, and is not kept before its main")
    finds.add_argument("--env", action="append", default=[], metavar="NAME=VALUE", help="something for the program's environment (as often as needed)")
    finds.add_argument("--guard", action="store_true", help="give the program a malloc that makes any use of freed memory break it (guest/guard.c); "
                                                            "slower, and takes more memory")
    finds.add_argument("--part", type=_part, default=(1, 1), metavar="K/N", help="only every Nth place, from the Kth: for a search on N hosts")
    finds.add_argument("--minutes", type=float, metavar="MINUTES", help="stop after this long and say how far it came")
    finds.add_argument("--passes", type=int, default=3, help="hold at the first pass of a place, then at the next, up to this one (default: %(default)s)")
    finds.add_argument("--hold", type=int, default=20000, metavar="MICROSECONDS", help="how long a thread is held (default: %(default)s)")
    finds.add_argument("--at-once", type=int, default=2, metavar="FORKS", help="forks side by side (default: %(default)s)")
    finds.add_argument("--out", type=pathlib.Path, default=pathlib.Path("found.json"), help="where the recipe goes (default: %(default)s)")
    finds.add_argument("program", help="the program: x86-64, best built with -g")
    finds.add_argument("arguments", nargs=argparse.REMAINDER, help="the program's own")
    again = does.add_parser("replay", help="make a found race happen again",
                            description="Forks the point again and holds at the same place. The exit status is 0 when every fork broke.")
    again.add_argument("found", type=pathlib.Path)
    again.add_argument("--times", type=int, default=20, help="how many forks (default: %(default)s)")
    return words


def main(words: list[str] | None = None) -> int:
    asked = _words().parse_args(words)
    if asked.does == "replay":
        try:
            saved = json.loads(asked.found.read_text())
            recipe, program = Recipe.of(saved["recipe"]), Program("", check=saved["check"], within=saved["within"])
        except (ValueError, KeyError, TypeError):
            raise ValueError(f"{asked.found} is not what `find` writes") from None
        tries = replay(recipe, machines.boot_disk(recipe.point), program.work, asked.times)
        for how, times in collections.Counter(one.how or "it did not break" for one in tries).most_common():
            print(f"{times} of {len(tries)}: {how}")
        return 0 if all(one.broke for one in tries) else 1
    program = Program(asked.program, tuple(asked.arguments), asked.check, asked.within, asked.image, tuple(asked.file),
                      asked.memory, asked.waits, tuple(asked.env), asked.guard)
    if wrong := [one for one in program.env if not one.partition("=")[0].isidentifier() or "=" not in one or one.startswith("LD_PRELOAD=")]:
        raise ValueError(f"--env takes NAME=VALUE, and not LD_PRELOAD: {wrong[0]}")
    found = find(program, asked.passes, asked.hold, asked.at_once, asked.part, asked.minutes)
    print(report(found))
    if not found.recipe:
        return 0
    found.save(asked.out, program)
    print(f"again: python3 -m standstill replay {asked.out}")
    return 1


def run(words: list[str] | None = None) -> int:
    """`main`, with 2 for whatever goes wrong: 1 says that there is a race, and nothing else."""
    try:
        return main(words)
    except (RuntimeError, ValueError, OSError, monitor.Refused, subprocess.SubprocessError) as wrong:
        print(f"standstill: {wrong}", file=sys.stderr)
    except Exception:
        traceback.print_exc()
    return 2


if __name__ == "__main__":
    sys.exit(run())
