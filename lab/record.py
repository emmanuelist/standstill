"""Records commands with all they say and when, as an asciicast: python3 lab/record.py OUT COMMAND..."""

import json
import os
import pty
import sys
import time


def main(out: str, *commands: str) -> None:
    with open(out, "w") as file:
        print(json.dumps({"version": 2, "width": 130, "height": 36}), file=file)
        began = time.monotonic()

        def said(text: str) -> None:
            print(json.dumps([round(time.monotonic() - began, 3), "o", text]), file=file)

        def read(terminal: int) -> bytes:
            raw = os.read(terminal, 65536)
            said(raw.decode(errors="replace"))
            return raw

        for command in commands:
            said(f"$ {command}\r\n")
            print(f"$ {command}", flush=True)
            pty.spawn(["bash", "-c", command], read)


if __name__ == "__main__":
    main(*sys.argv[1:])
