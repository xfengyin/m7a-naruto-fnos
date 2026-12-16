#!/usr/bin/env python3
"""Independent schedule runner. Invoked by system cron every minute."""
import fcntl
import os
import sys

PANEL_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, PANEL_DIR)

if not os.environ.get("NARUTO_DATA_DIR"):
    raise SystemExit("NARUTO_DATA_DIR not set")
os.environ.setdefault("NARUTO_APP_DEST", os.path.dirname(PANEL_DIR))

import panel  # noqa: E402


def main():
    lock_path = panel.DATA / "scheduler.lock"
    with open(lock_path, "a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        panel.scheduler_tick()


if __name__ == "__main__":
    main()
