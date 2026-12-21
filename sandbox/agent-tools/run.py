#!/usr/bin/env python3
"""Hosted sandboxes only (ADR 0049): run `bash -lc COMMAND` in a process group of its own, note the group's id in PIDFILE,
and end when the command ends.

    run.py PIDFILE COMMAND

Vercel calls a command finished when nobody holds its output any more, so a server that the command left in the background
would keep it "running". Here such a process holds only the pipe to this script.
"""

import os
import selectors
import signal
import subprocess
import sys


def main(pidfile: str, command: str) -> int:
    child = subprocess.Popen(
        ["bash", "-lc", command],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    with open(pidfile, "w") as fh:
        fh.write(str(child.pid))
    signal.signal(signal.SIGTERM, lambda *_: os.killpg(child.pid, signal.SIGTERM))
    pipes = selectors.DefaultSelector()
    for source, target in ((child.stdout, 1), (child.stderr, 2)):
        pipes.register(source, selectors.EVENT_READ, target)
    ended = os.pidfd_open(child.pid)
    pipes.register(ended, selectors.EVENT_READ, None)
    over = False
    while pipes.get_map():
        # Once the command is over, all that it wrote is in the pipes: read what is there and wait for nothing else.
        ready = pipes.select(0 if over else None)
        if not ready:
            break
        for key, _ in ready:
            if key.data is None:
                over = True
                pipes.unregister(ended)
            elif data := os.read(key.fd, 65536):
                write(key.data, data)
            else:
                pipes.unregister(key.fileobj)
    code = child.wait()
    try:
        os.unlink(pidfile)
    except OSError:
        pass
    return code if code >= 0 else 128 - code


def write(target: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(target, view) :]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
