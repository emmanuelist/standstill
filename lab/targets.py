"""The programs the labs try, and how each is built. Those of guest/ take a number of rounds, and end with status 1 when one went wrong."""

from __future__ import annotations

import dataclasses
import hashlib
import pathlib
import subprocess

from standstill import machines
from standstill.program import Program

ROARING = "https://github.com/RoaringBitmap/CRoaring/releases/download"
POOL = "https://raw.githubusercontent.com/Pithikos/C-Thread-Pool/2b56942a7347280ea4d0ede238cefacef96db4bb"
PBZIP2 = "https://raw.githubusercontent.com/jieyu/concurrency-bugs/dcfb9af0106d94031b67e08c19abb655ece7206c/pbzip2-0.9.4/pbzip2-0.9.4.tar.gz"
PBZIP2_NOW = "https://launchpad.net/pbzip2/1.1/1.1.13/+download/pbzip2-1.1.13.tar.gz"
DIGESTS = {
    PBZIP2: "d11a8821a510c26f1fd3254742354729125a5b7d0ce98bb6c195045d19fb966d",
    PBZIP2_NOW: "8fd13eaaa266f7ee91f85c1ea97c86d9c9cc985969db9059cdebcb1e1b7bdbe6",
    f"{POOL}/thpool.c": "74be2a6efcbc27f93c378d6feedad2b4c56b490d4cddc5dad01e3dfdb12dd255",
    f"{POOL}/thpool.h": "f34afa340172aa24d6373d66a854adef14e35589b4ea14c2288204d491c9282b",
    f"{ROARING}/v5.1.1/roaring.c": "57aaf76644fd5d1bc7ab14b116f8b8dd8733b69e9fd7b1f48098370a2ce45387",
    f"{ROARING}/v5.1.1/roaring.h": "cb719362f408e158f0aabd129397baaff17abfa155ee3b2800e8762f4275bf97",
    f"{ROARING}/v5.2.0/roaring.c": "b04bb3d9a6637cacb26eb09bafc5dde1e78acebc74d2026f014e9b11cf62b363",
    f"{ROARING}/v5.2.0/roaring.h": "a936cc99882113f27002e8fe6eb7210d2a5af3b546f460b17206f5297afe93cd",
}


def fetch(url: str, path: pathlib.Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["curl", "-fsSL", "--retry", "3", "-o", path, url], check=True)
    if hashlib.sha256(path.read_bytes()).hexdigest() != DIGESTS[url]:
        raise RuntimeError(f"{path} is not the file that was asked for")


@dataclasses.dataclass(frozen=True)
class Target:
    """A program of guest/, with a library that is fetched, unchanged: where from, and its name there without .c and .h."""

    name: str
    sources: tuple[str, ...]
    library: tuple[str, str] | None = None
    rounds: int = 1000
    patch: str | None = None

    def build(self, *flags: str) -> str:
        more: list[str] = []
        if self.library:
            source, name = self.library
            folder = pathlib.Path("fetched") / self.name
            for file in (f"{name}.c", f"{name}.h"):
                fetch(f"{source}/{file}", folder / file)
            if self.patch:
                subprocess.run(["patch", "-d", folder, "-p1", "-i", pathlib.Path(self.patch).absolute()], check=True)
            more = [f"-I{folder}", str(folder / f"{name}.c")]
        # guard.c is a malloc of its own; so is what a sanitizer brings.
        sources = [source for source in self.sources if not (source.endswith("guard.c") and "-fsanitize=thread" in flags)]
        subprocess.run(["gcc", "-O2", "-g", "-pthread", *flags, "-o", self.name, *sources, *more], check=True)
        return self.name

    def program(self) -> Program:
        """One round of it."""
        return Program(self.name, ("1",))

    def many(self) -> tuple[str, ...]:
        """What it is given to run as it would by itself."""
        return (str(self.rounds),)

    def often(self, copy: machines.Machine) -> int:
        """Lets it run by itself 100 times: how many of the 100 broke."""
        return int(copy.run(f"n=0; for i in $(seq 100); do {self.program().path} {' '.join(self.many())} >/dev/null 2>&1 || n=$((n+1)); done; echo $n",
                            within=100))


@dataclasses.dataclass(frozen=True)
class Whole(Target):
    """A whole program that is fetched and built as it is, given its own source to compress."""

    archive: str = ""
    rounds: int = 1

    def build(self, *flags: str) -> str:
        folder = pathlib.Path("fetched") / self.name
        fetch(self.archive, folder / "source.tar.gz")
        subprocess.run(["tar", "-xzf", "source.tar.gz", "--strip-components=1"], cwd=folder, check=True)
        subprocess.run(["g++", "-O2", "-g", "-w", "-pthread", "-D_LARGEFILE64_SOURCE", "-D_FILE_OFFSET_BITS=64", *flags, "-o", self.name,
                        *(str(folder / source) for source in self.sources), "-lbz2"], check=True)
        return self.name

    def program(self) -> Program:
        return Program(self.name, self.many(), files=(f"fetched/{self.name}/pbzip2.cpp",))

    def many(self) -> tuple[str, ...]:
        return "-p2", "-k", "-f", "-q", "/pbzip2.cpp"


TARGETS = {target.name: target for target in (
    Target("shop", ("guest/shop.c",)),
    Target("bitmaps", ("guest/bitmaps.c",), (f"{ROARING}/v5.1.1", "roaring")),
    Target("bitmaps-fixed", ("guest/bitmaps.c",), (f"{ROARING}/v5.2.0", "roaring")),
    Target("pools", ("guest/pools.c", "guest/guard.c"), (POOL, "thpool"), 100),
    Target("pools-fixed", ("guest/pools.c", "guest/guard.c"), (POOL, "thpool"), 100, "guest/pools-fix.patch"),
    Whole("pbzip2", ("pbzip2.cpp",), archive=PBZIP2),
    Whole("pbzip2-fixed", ("pbzip2.cpp", "BZ2StreamScanner.cpp", "ErrorContext.cpp"), archive=PBZIP2_NOW),
)}
