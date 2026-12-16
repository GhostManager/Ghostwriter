"""Restart the local Django Q cluster when Python source changes."""

import signal
import subprocess
import sys
from threading import Event

from watchfiles import PythonFilter, watch


def main():
    """Watch application code and let Django Q drain before each restart."""
    stopping = Event()
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())

    command = [sys.executable, "/app/manage.py", "qcluster"]
    changes = watch(
        "/app/manage.py",
        "/app/config",
        "/app/ghostwriter",
        watch_filter=PythonFilter(),
        stop_event=stopping,
        yield_on_timeout=True,
    )
    while not stopping.is_set():
        with subprocess.Popen(command) as worker:
            try:
                for changed_files in changes:
                    if worker.poll() is not None:
                        raise SystemExit(worker.returncode)
                    if changed_files:
                        print("Python source changed. Restarting Django Q after queued work drains.", flush=True)
                        break
            finally:
                if worker.poll() is None:
                    worker.terminate()


if __name__ == "__main__":
    main()
