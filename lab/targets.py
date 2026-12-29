"""The programs the labs try: how each is built, and when it is broken. Each waits in a machine and does its work once /go is there."""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import pathlib
import re
import subprocess
from collections.abc import Callable, Iterator

from standstill import machines

WORK = ": > /go; i=0; until grep -q ^exit= /result || [ $i -ge 1000 ]; do sleep 0.01; i=$((i+1)); done; cat /result"
ROARING = "https://github.com/RoaringBitmap/CRoaring/releases/download"
POOL = "https://raw.githubusercontent.com/Pithikos/C-Thread-Pool/2b56942a7347280ea4d0ede238cefacef96db4bb"
DIGESTS = {
    f"{POOL}/thpool.c": "74be2a6efcbc27f93c378d6feedad2b4c56b490d4cddc5dad01e3dfdb12dd255",
    f"{POOL}/thpool.h": "f34afa340172aa24d6373d66a854adef14e35589b4ea14c2288204d491c9282b",
    f"{ROARING}/v5.1.1/roaring.c": "57aaf76644fd5d1bc7ab14b116f8b8dd8733b69e9fd7b1f48098370a2ce45387",
    f"{ROARING}/v5.1.1/roaring.h": "cb719362f408e158f0aabd129397baaff17abfa155ee3b2800e8762f4275bf97",
    f"{ROARING}/v5.2.0/roaring.c": "b04bb3d9a6637cacb26eb09bafc5dde1e78acebc74d2026f014e9b11cf62b363",
    f"{ROARING}/v5.2.0/roaring.h": "a936cc99882113f27002e8fe6eb7210d2a5af3b546f460b17206f5297afe93cd",
}


@dataclasses.dataclass(frozen=True)
class Target:
    name: str
    sources: tuple[str, ...]
    # What one round of it says: broken or not, or None when it is neither.
    judge: Callable[[str], bool | None]
    # A library that is fetched, unchanged: where from, and its name there without .c and .h.
    library: tuple[str, str] | None = None
    rounds: int = 1000
    patch: str | None = None

    def build(self, *flags: str) -> str:
        more: list[str] = []
        if self.library:
            source, name = self.library
            folder = pathlib.Path("fetched") / self.name
            folder.mkdir(parents=True, exist_ok=True)
            for file in (f"{name}.c", f"{name}.h"):
                subprocess.run(["curl", "-fsSL", "--retry", "3", "-o", folder / file, f"{source}/{file}"], check=True)
                if hashlib.sha256((folder / file).read_bytes()).hexdigest() != DIGESTS[f"{source}/{file}"]:
                    raise RuntimeError(f"{folder / file} is not the file that was asked for")
            if self.patch:
                subprocess.run(["patch", "-d", folder, "-p1", "-i", pathlib.Path(self.patch).absolute()], check=True)
            more = [f"-I{folder}", str(folder / f"{name}.c")]
        subprocess.run(["gcc", "-O2", "-g", "-pthread", *flags, "-o", self.name, *self.sources, *more], check=True)
        return self.name

    def work(self, copy: machines.Machine) -> bool:
        """Lets it do its work once: whether it broke."""
        said = copy.run(WORK)
        if (broke := self.judge(said)) is None:
            raise RuntimeError(f"{self.name} said {said!r}")
        return broke

    def often(self, copy: machines.Machine) -> int:
        """Lets it run as it would by itself, 100 times with `rounds` each: how many of the 100 broke."""
        good = f"rounds={self.rounds} {'sold_twice' if self.name == 'shop' else 'wrong'}=0"
        return int(copy.run(f"n=0; for i in $(seq 100); do /{self.name} {self.rounds} 2>&1 | grep -qx '{good}' || n=$((n+1)); done; echo $n",
                            within=100))

    @contextlib.contextmanager
    def waiting(self, image: str) -> Iterator[machines.Machine]:
        disk = machines.made("disk", "from-image", f"docker.io/library/{image}")["id"]
        machines.vx("disk", "wait", disk)
        with machines.machine(disk, "--cpus", "2", "--memory", "512M", "--", "sleep", "86400") as source:
            path = f"/{self.name}"
            machines.vx("machine", "fs", "write", source.id, path, "--input", self.name, "--mode", "755")
            source.run(f"({path} wait /go; echo exit=$?) >/result 2>&1 </dev/null &")
            yield source


def _shop(said: str) -> bool | None:
    return {"rounds=1 sold_twice=0\nexit=0": False, "rounds=1 sold_twice=1\nexit=0": True}.get(said.strip())


def _counts(said: str) -> bool | None:
    """Broken: the program counted something wrong, or died of a signal."""
    if said.strip() == "rounds=1 wrong=0\nexit=0":
        return False
    return True if re.search(r"^(rounds=1 wrong=1|exit=1(3[2-9]|[4-9]\d))$", said, re.MULTILINE) else None


TARGETS = {target.name: target for target in (
    Target("shop", ("guest/shop.c",), _shop),
    Target("bitmaps", ("guest/bitmaps.c",), _counts, (f"{ROARING}/v5.1.1", "roaring")),
    Target("bitmaps-fixed", ("guest/bitmaps.c",), _counts, (f"{ROARING}/v5.2.0", "roaring")),
    Target("pools", ("guest/pools.c", "guest/guard.c"), _counts, (POOL, "thpool"), 100),
    Target("pools-fixed", ("guest/pools.c", "guest/guard.c"), _counts, (POOL, "thpool"), 100, "guest/pools-fix.patch"),
)}
