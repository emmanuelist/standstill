"""Talks to the monitor of a machine on this host."""

from __future__ import annotations

import dataclasses
import pathlib
import re
import socket

NAME = "standstill-"


class Refused(Exception):
    """The monitor did not take an order."""


@dataclasses.dataclass(frozen=True)
class Counted:
    stops: int
    early: int
    elsewhere: int
    stray: int
    errors: int
    spaces: tuple[int, ...]

    @classmethod
    def parse(cls, line: str) -> Counted:
        fields = dict(word.split("=", 1) for word in line.split())
        spaces = tuple(int(space, 16) for space in fields.pop("spaces").split(",") if space)
        return cls(spaces=spaces, **{name: int(value) for name, value in fields.items()})


def ask(pid: int, line: str) -> str:
    with socket.socket(socket.AF_UNIX) as stream:
        stream.settimeout(5)
        stream.connect(f"\0{NAME}{pid}")
        stream.sendall(line.encode() + b"\n")
        with stream.makefile() as answers:
            answer = answers.readline().strip()
    if not answer or answer == "not understood":
        raise Refused(f"the monitor {pid} answered {answer!r} to {line!r}")
    return answer


def read(pid: int) -> Counted:
    return Counted.parse(ask(pid, "read"))


def listening(sockets: str | None = None) -> set[int]:
    """The processes of this host's monitors whose machine has run."""
    if sockets is None:
        sockets = pathlib.Path("/proc/net/unix").read_text(errors="replace")
    return {int(pid) for pid in re.findall(rf"@{NAME}(\d+)", sockets)}
