"""The programs the labs try, and how each is built. Each takes a number of rounds, and ends with status 1 when one went wrong."""

from __future__ import annotations

import dataclasses
import hashlib
import pathlib
import subprocess

from standstill import machines
from standstill.program import Program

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

    def program(self) -> Program:
        """One round of it."""
        return Program(self.name, ("1",))

    def often(self, copy: machines.Machine) -> int:
        """Lets it run as it would by itself, 100 times with `rounds` each: how many of the 100 broke."""
        return int(copy.run(f"n=0; for i in $(seq 100); do /{self.name} {self.rounds} >/dev/null 2>&1 || n=$((n+1)); done; echo $n",
                            within=100))


TARGETS = {target.name: target for target in (
    Target("shop", ("guest/shop.c",)),
    Target("bitmaps", ("guest/bitmaps.c",), (f"{ROARING}/v5.1.1", "roaring")),
    Target("bitmaps-fixed", ("guest/bitmaps.c",), (f"{ROARING}/v5.2.0", "roaring")),
    Target("pools", ("guest/pools.c", "guest/guard.c"), (POOL, "thpool"), 100),
    Target("pools-fixed", ("guest/pools.c", "guest/guard.c"), (POOL, "thpool"), 100, "guest/pools-fix.patch"),
)}
