"""Talks to the monitor of a machine on this host."""

from __future__ import annotations

import dataclasses
import pathlib
import re
import socket

NAME = "standstill-"


class Refused(Exception):
    """The monitor did not take an order."""


def fields(line: str) -> dict[str, str]:
    return dict(word.split("=", 1) for word in line.split())


@dataclasses.dataclass(frozen=True)
class Counted:
    stops: int
    early: int
    elsewhere: int
    late: int
    stray: int
    errors: int
    spaces: tuple[int, ...]
    swaps: int = 0

    @classmethod
    def parse(cls, line: str) -> Counted:
        said = fields(line)
        spaces = tuple(int(space, 16) for space in said.pop("spaces").split(",") if space)
        return cls(spaces=spaces, **{name: int(value) for name, value in said.items()})


def ask(pid: int, line: str) -> str:
    with socket.socket(socket.AF_UNIX) as stream:
        stream.settimeout(30)
        stream.connect(f"\0{NAME}{pid}")
        stream.sendall(line.encode() + b"\n")
        with stream.makefile() as answers:
            answer = answers.readline().strip()
    if not answer or answer == "not understood" or answer.startswith("error"):
        raise Refused(f"the monitor {pid} answered {answer!r} to {line[:200]!r}")
    return answer


def read(pid: int) -> Counted:
    return Counted.parse(ask(pid, "read"))


def listening(sockets: str | None = None) -> set[int]:
    """The processes of this host's monitors whose machine has run."""
    if sockets is None:
        sockets = pathlib.Path("/proc/net/unix").read_text(errors="replace")
    return {int(pid) for pid in re.findall(rf"@{NAME}(\d+)", sockets)}
