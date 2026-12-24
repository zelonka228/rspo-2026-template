"""Повторити практичну 08 на loopback. Запуск: python perevirka.py [--vyvid КАТАЛОГ]."""
from __future__ import annotations

import argparse
import contextlib
from datetime import datetime
import json
import os
from pathlib import Path
import platform
import socket
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent
PY = sys.executable
ENV = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
       "PYTHONDONTWRITEBYTECODE": "1"}
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
LOSS = ["--vtratyty-vidpovid", "0.5", "--nasinnia", "7"]
RATE = ["--shvydkist", "200"]
FIVE = ["--kilkist", "5", "--taimaut", "4"]
# Особистий експеримент: обсяг примітки і ліміт каналу змінюємо окремо.
CASES = [
    ("00_direct", None, []),
    ("01_delay", ["--zatrymka", "300"], []),
    ("01b_delay_timeout", ["--zatrymka", "300"], ["--taimaut", "2"]),
    ("02_lost_reply", LOSS, ["--taimaut", "2"]),
    ("03_retry", LOSS, ["--taimaut", "2", "--sprob", "4"]),
    ("04_key", LOSS, ["--bezpechno"]),
    ("05a_free_short", [], FIVE),
    ("05b_limited_short", RATE, FIVE),
    ("05c_free_long", [], [*FIVE, "--bajt-prymitky", "256"]),
    ("05d_limited_long", RATE, [*FIVE, "--bajt-prymitky", "256"]),
]


def find_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@contextlib.contextmanager
def server(script, args, port, log):
    with log.open("wb") as out:
        proc = subprocess.Popen([PY, "-u", script, *args], cwd=ROOT, env=ENV,
                                stdin=subprocess.DEVNULL, stdout=out,
                                stderr=subprocess.STDOUT, creationflags=FLAGS)
        try:
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError(f"{script} завершився; див. {log.name}")
                # Порожнє підключення перевіряє готовність і не передає даних.
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=.15):
                        break
                except OSError:
                    time.sleep(.03)
            else:
                raise TimeoutError(script)
            yield
        finally:
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def run_one(base, name, netargs, clientargs):
    folder = base / name
    folder.mkdir()
    direct = find_port()
    port = direct
    with contextlib.ExitStack() as stack:
        stack.enter_context(server("sluzhba.py", ["--port", str(direct)], direct, folder / "sluzhba.txt"))
        if netargs is not None:
            port = find_port()
            stack.enter_context(server("nenadiyna_merezha.py", ["--slukhaty", str(port),
                "--kudy", str(direct), *netargs], port, folder / "merezha.txt"))
        cmd = ["kliyent.py", "--port", str(port), "--port-stanu", str(direct), "--json", *clientargs]
        c = subprocess.run([PY, "-u", *cmd], cwd=ROOT, env=ENV, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8",
            creationflags=FLAGS, timeout=110)
        (folder / "kliyent.txt").write_text("python " + " ".join(cmd) + "\n" + c.stdout,
                                            encoding="utf-8", newline="\n")
        c.check_returncode()
        last = [line[7:] for line in c.stdout.splitlines() if line.startswith("RESULT ")]
        if len(last) != 1:
            raise RuntimeError("Немає підсумку: " + name)
        return dict(case=name, proxy=netargs, client=clientargs, **json.loads(last[0]))


def main():
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("--vyvid", type=Path, help="нова тека для сирих журналів; існуюча не перезаписується")
    args = a.parse_args()
    now = datetime.now().astimezone()
    base = args.vyvid or ROOT / ("prohon_" + now.strftime("%Y%m%d_%H%M%S_%f"))
    base.mkdir(exist_ok=False)
    data = dict(started=now.isoformat(timespec="seconds"), python=platform.python_version(),
                system=platform.system(), rows=[])
    for name, netargs, clientargs in CASES:
        row = run_one(base, name, netargs, clientargs)
        data["rows"].append(row)
        (base / "rezultaty.json").write_text(json.dumps(data, indent=2) + "\n",
                                            encoding="utf-8", newline="\n")
        print(name, row["confirmed"], row["records"], row["seconds"], flush=True)


if __name__ == "__main__":
    main()