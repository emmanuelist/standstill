"""Searches programs as Ubuntu ships them: not built again, not changed, and with no race suspected in them beforehand.

python3 lab/field.py try               runs each by itself, without virtax: is its result the same every time?
python3 lab/field.py search NAME K/N   searches part K of N of one of them

How the twelve were chosen, before any was searched, is in FIELD.md."""

from __future__ import annotations

import collections
import concurrent.futures
import dataclasses
import hashlib
import json
import os
import pathlib
import random
import re
import shlex
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
from standstill.find import find, report  # noqa: E402
from standstill.program import Program, guard  # noqa: E402

BASE = "ubuntu:26.04"
MINUTES = float(os.environ.get("MINUTES", 60))


@dataclasses.dataclass(frozen=True)
class Case:
    package: str
    file: str
    # The job: two threads of work on /text or on /text0 to /text7, with its result in /out or, when that is None, in what it says.
    words: str
    kilobytes: int = 400
    pieces: int = 0
    out: str | None = "/out"
    parts: int = 3

    @property
    def name(self) -> str:
        return pathlib.Path(self.file).name

    def inputs(self, folder: pathlib.Path) -> list[pathlib.Path]:
        """The same text on every host: lines of words drawn with a fixed seed."""
        draw, made = random.Random(1), []
        words = ["".join(draw.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(draw.randint(2, 9))) for _ in range(500)]
        for name in [f"text{n}" for n in range(self.pieces)] or ["text"]:
            lines, size = [], 0
            while size < self.kilobytes * 1024:
                lines.append(" ".join(draw.choices(words, k=draw.randint(1, 3))))
                size += len(lines[-1]) + 1
            made.append(folder / name)
            made[-1].write_text("\n".join(lines) + "\n")
        return made

    def digest(self) -> str:
        """A command that prints the result's digest. What is said comes in any order of lines."""
        return f"sha256sum <{self.out}" if self.out else "LC_ALL=C sort | sha256sum"

    def libraries(self) -> list[str]:
        """Those it needs that the image does not have."""
        there = subprocess.run(["docker", "run", "--rm", BASE, "ldconfig", "-p"], capture_output=True, text=True, check=True).stdout
        needs = subprocess.run(["ldd", self.file], capture_output=True, text=True, check=True).stdout
        return [path for name, path in re.findall(r"(\S+) => (/\S+)", needs) if f"\t{name} " not in there]


# In the order of Debian's count of installations.
CASES = {case.name: case for case in (
    Case("gnu-coreutils", "/usr/bin/gnusort", "--parallel=2 -S 40M -o /out /text", 3000),
    Case("zstd", "/usr/bin/zstd", "-q -T2 -1 -B512K -f /text -o /out", 1600, parts=6),
    Case("pigz", "/usr/bin/pigz", "-p 2 -b 32 -n -1 -c /text", 200, out=None),
    Case("squashfs-tools", "/usr/bin/mksquashfs", "/text0 /text1 /text2 /text3 /out -processors 2 -noappend -quiet -no-progress -b 16K -mkfs-time 0 -all-time 0 -all-root", 40, 4, parts=4),
    Case("plzip", "/usr/bin/lzip.plzip", "-n 2 -0 -B 64KiB -f -o /out /text", 200),
    Case("pixz", "/usr/bin/pixz", "-p 2 -0 -f 0.5 /text /out", 600),
    Case("lz4", "/usr/bin/lz4", "-q -T2 -B4 -f /text /out", 9000),
    Case("lrzip", "/usr/bin/lrzip", "-q -p 2 -l -m 1 -f -o /out /text", 400, parts=4),
    Case("silversearcher-ag", "/usr/bin/ag", "--workers 2 --nocolor --nogroup -Q ab /text0 /text1 /text2 /text3 /text4 /text5 /text6 /text7", 8, 8, out=None),
    Case("mbuffer", "/usr/bin/mbuffer", "-q -s 4k -m 64k -i /text -o /out", 400),
    Case("lbzip2", "/usr/bin/lbzip2", "-n 2 -1 -c /text", 400, out=None),
    Case("hashdeep", "/usr/bin/hashdeep", "-j 2 -c md5,sha256 /text0 /text1 /text2 /text3 /text4 /text5 /text6 /text7", 40, 8, out=None),
)}
# Not one of the twelve, for it was searched before: to see that the search works on a program as it is shipped.
REHEARSAL = Case("pbzip2", "/usr/bin/pbzip2", "-p2 -b1 -q -c /text", 400, out=None)


def alone(case: Case, runs: int = 10) -> dict:
    """What it does by itself on this host, plainly and with guard.c for its malloc."""
    did = {"package": case.package, "version": subprocess.run(["dpkg-query", "-W", "-f", "${Version}", case.package], capture_output=True, text=True, check=True).stdout,
           "sha256": hashlib.sha256(pathlib.Path(case.file).read_bytes()).hexdigest(), "libraries": case.libraries()}
    with tempfile.TemporaryDirectory() as made:
        folder = pathlib.Path(made)
        files = case.inputs(folder)
        for how, preload in (("plain", ""), ("guard", guard(made))):
            seen, longest, most = collections.Counter(), 0.0, 0
            for _ in range(runs):
                (folder / "out").unlink(missing_ok=True)
                words = [re.sub(r"^/(?=text|out)", f"{made}/", word) for word in shlex.split(case.words)]
                began = time.monotonic()
                done = subprocess.run(["/usr/bin/time", "-q", "-o", f"{made}/used", "-f", "%M", "setarch", "-R", "env", *([f"LD_PRELOAD={preload}"] if preload else []), case.file, *words],
                                      stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
                longest = max(longest, time.monotonic() - began)
                most = max(most, int((folder / "used").read_text().split()[-1]))
                result = (folder / "out").read_bytes() if case.out and (folder / "out").exists() else b"\n".join(sorted(done.stdout.replace(made.encode(), b"").splitlines()))
                seen[f"{done.returncode} {hashlib.sha256(result).hexdigest()[:12]} {len(result)}"] += 1
                if done.returncode:
                    did["said"] = done.stdout.decode(errors="replace")[-300:]
            did[how] = {"results": dict(seen), "seconds": round(longest, 3), "kilobytes": most}
        (folder / "out").unlink(missing_ok=True)
        traced = subprocess.run(["strace", "-f", "-qq", "-e", "trace=clone3,clone,vfork", case.file, *words], capture_output=True, stdin=subprocess.DEVNULL)
        did["threads"] = traced.stderr.count(b"CLONE_THREAD")
        did["inputs"] = [file.stat().st_size for file in files]
    return did


def try_all() -> int:
    with concurrent.futures.ThreadPoolExecutor(2) as runs:
        for name, did in {name: runs.submit(alone, case) for name, case in CASES.items()}.items():
            print(name, json.dumps(did.result()) if not did.exception() else f"FAILED {did.exception()!r}", flush=True)
    return 0


def search(case: Case, part: tuple[int, int]) -> int:
    with tempfile.TemporaryDirectory() as folder:
        files = [str(file) for file in case.inputs(pathlib.Path(folder))]
        libraries = case.libraries()
        program = Program(case.file, tuple(shlex.split(case.words)), files=(*files, *libraries), guard=True,
                          env=("LD_LIBRARY_PATH=/",) if libraries else (), memory="1G")
        # What it makes when nothing holds it, 101 times, is what is right.
        with program.waiting() as source:
            # As the forks run it, with guard.c and the same environment; only the gate, which waits, is left out. From / too: hashdeep
            # writes where it was started into what it says.
            again = (f"cd /; rm -f /out; {dataclasses.replace(program, waits=True).begin()} </dev/null >/said 2>&1; s=$?; "
                     f"{{ {case.digest()}; }} </said | cut -c1-64 | sed \"s/^/$s /\"")
            by_itself = collections.Counter(source.run(f"for i in $(seq 101); do {again}; done", within=600).split("\n"))
        by_itself.pop("", None)
        right, often = by_itself.most_common(1)[0]
        print(f"by itself: {101 - often} of 101 runs were not like the others", flush=True)
        if not right.startswith("0 "):
            raise RuntimeError(f"it does not do its job: {dict(by_itself)}")
        check = f'[ "$status" = 0 ] && [ "$({case.digest()} | cut -c1-64)" = {right.split()[1]} ]'
        found = find(dataclasses.replace(program, check=check), part=part, minutes=MINUTES)
    print(report(found))
    if found.recipe:
        found.save(pathlib.Path("found.json"), program)
    pathlib.Path("field.json").write_text(json.dumps({
        "name": case.name, "package": case.package, "part": part, "sha256": hashlib.sha256(pathlib.Path(case.file).read_bytes()).hexdigest(),
        "by_itself": by_itself, "candidates": len(found.candidates), "placed": found.covered.placed, "came": len(found.covered.came),
        "tries": len(found.tries), "seconds": round(found.seconds, 1), "cut": found.cut, "broke": len(found.broke()), "by_chance": found.by_chance(),
        "hows": collections.Counter(one.tried.how for one in found.tries if one.tried.broke), "race": found.race and dataclasses.asdict(found.race),
        "replays": sum(one.broke for one in found.replays)}, indent=1) + "\n")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a") as out:
            print(f"**{case.name}** {part[0]}/{part[1]}\n```\n{report(found)}\n```", file=out)
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["try"]:
        sys.exit(try_all())
    which, parts = sys.argv[3].split("/")
    sys.exit(search(CASES.get(sys.argv[2], REHEARSAL), (int(which), int(parts))))
