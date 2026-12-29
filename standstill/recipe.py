"""What makes a race happen: a point to start from, and where to hold which processor for how long."""

from __future__ import annotations

import dataclasses
import json
import pathlib


@dataclasses.dataclass(frozen=True)
class Recipe:
    point: str
    at: int
    processor: int | None  # None: whichever comes there
    space: int
    passes: int = 1
    hold_us: int = 20000

    def order(self, watch: str = "") -> str:
        """The recipe as an order to a machine's monitor: one stop, with memory to watch meanwhile if any."""
        which = "" if self.processor is None else f"cpu={self.processor} "
        return (f"arm at={self.at:x} {which}space={self.space:x} "
                f"pass={self.passes} stops=1 hold={self.hold_us}"
                + (f" watch={watch}" if watch else ""))

    def save(self, path: pathlib.Path) -> None:
        fields = dataclasses.asdict(self) | {"at": hex(self.at), "space": hex(self.space)}
        path.write_text(json.dumps(fields, indent=2) + "\n")

    @classmethod
    def load(cls, path: pathlib.Path) -> Recipe:
        fields = json.loads(path.read_text())
        return cls(**fields | {"at": int(fields["at"], 16), "space": int(fields["space"], 16)})
