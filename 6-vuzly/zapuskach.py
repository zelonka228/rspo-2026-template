"""Багатовузловий стенд: up / stan / stop / pauza / vymknuty / uvimknuty / down."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parent
HOST = "127.0.0.1"
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def suspend(proc, pause):
    if proc.poll() is not None:
        raise RuntimeError("процес уже завершився")
    if os.name == "nt":
        from ctypes import wintypes
        k = ctypes.windll.kernel32
        k.OpenProcess.restype = wintypes.HANDLE
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        h = k.OpenProcess(0x0800, False, proc.pid)
        if not h:
            raise OSError("OpenProcess не вдалося")
        try:
            f = ctypes.windll.ntdll.NtSuspendProcess if pause else ctypes.windll.ntdll.NtResumeProcess
            f.argtypes = [wintypes.HANDLE]
            f.restype = ctypes.c_long
            code = f(h)
            if code != 0:
                raise OSError(f"NTSTATUS {code}")
        finally:
            k.CloseHandle(h)
    else:
        os.kill(proc.pid, signal.SIGSTOP if pause else signal.SIGCONT)


class Node:
    def __init__(self, row, args):
        self.name = row["imya"]
        self.cmd = list(row["komanda"])
        self.cmd += ["--port", str(args.broker_port)]
        if self.name == "broker":
            self.cmd += ["--merezha-ms", str(args.merezha_ms), "--vydymist", str(args.vydymist)]
        elif args.demo:
            self.cmd += ["--povilno", "3"]
        self.auto = row.get("perezapusk", True)
        self.logs = Path(args.logs)
        self.proc = None
        self.restarts = 0
        self.dead_since = None
        self.restart_at = None
        self.resume_at = None
        self.disabled = False
        self.started = None
        self.last_recovery = None
        self.reader = None

    def start(self):
        assert self.proc is None or self.proc.poll() is not None
        env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8",
                   BROKER_HOST=HOST)
        self.proc = subprocess.Popen([sys.executable, "-u", *self.cmd], cwd=ROOT,
                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                     text=True, encoding="utf-8", errors="replace", env=env, creationflags=HIDDEN)
        self.started = time.monotonic()
        self.resume_at = None
        self.restart_at = None
        self.reader = threading.Thread(target=self.copy_log, args=(self.proc,), daemon=True)
        self.reader.start()

    def copy_log(self, proc):
        with (self.logs / (self.name + ".log")).open("a", encoding="utf8") as f:
            for line in proc.stdout:
                line = line.rstrip()
                print(f"{self.name} │ {line}", flush=True)
                f.write(line + "\n")
                f.flush()

    def terminate(self):
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=3)
        self.resume_at = None

    def status(self):
        now = time.monotonic()
        active = self.proc is not None and self.proc.poll() is None
        state = "вимкнено" if self.disabled else "працює" if active else "мертвий"
        if active and self.resume_at is not None:
            state = "заморожено"
        return dict(imya=self.name, pid=self.proc.pid if active else None, stan=state,
                    perezapuskiv=self.restarts, sekund=round(now-self.started,3) if self.started else 0,
                    vidnovlennya_s=self.last_recovery)


class Stand:
    def __init__(self, args):
        spec = json.loads(Path(args.konfig).read_text("utf8"))
        configured = {n["imya"]:n for n in spec["vuzly"]}
        self.nodes = {"broker":Node(configured["broker"],args)}
        workers = args.workers or len(configured)-1
        if not 1 <= workers <= 5:
            raise ValueError("кількість працівників 1..5")
        for i in range(1,workers+1):
            row=configured.get(f"P{i}",dict(imya=f"P{i}",komanda=["pratsivnyk.py","--imya",f"P{i}"]))
            self.nodes[f"P{i}"]=Node(row,args)
        self.args = args
        self.lock = threading.RLock()
        self.ending = threading.Event()
        self.started = time.monotonic()
        self.logs = Path(args.logs)
        self.logs.mkdir(parents=True, exist_ok=True)
        self.events = self.logs / "podiyi.jsonl"
        self.sock = socket.socket()
        if os.name != "nt":
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((HOST, args.control_port))  # до запуску дочірніх процесів
        self.sock.listen(8)
        self.sock.settimeout(.25)

    def event(self, event, name=None, **more):
        row = dict(t_s=round(time.monotonic()-self.started, 4), event=event, node=name, **more)
        with self.events.open("a", encoding="utf8") as f:
            f.write(json.dumps(row, ensure_ascii=False)+"\n")
        print(f"[запускач {row['t_s']:.3f} с] {event} {name or ''} " +
              " ".join(f"{k}={v}" for k, v in more.items()), flush=True)

    def up(self):
        # Не підключаємося до стороннього процесу з тим самим портом.
        with socket.socket() as check:
            if check.connect_ex((HOST, self.args.broker_port)) == 0:
                raise RuntimeError("порт брокера вже зайнятий")
        self.nodes["broker"].start()
        self.event("start", "broker", pid=self.nodes["broker"].proc.pid)
        end = time.monotonic()+8
        while True:
            if self.nodes["broker"].proc.poll() is not None:
                raise RuntimeError("брокер не запустився, див. журнал")
            try:
                with socket.create_connection((HOST,self.args.broker_port), timeout=.1):
                    break
            except OSError:
                if time.monotonic()>end:
                    raise TimeoutError("брокер не слухає")
                time.sleep(.05)
        for n in list(self.nodes.values())[1:]:
            n.start()
            self.event("start", n.name, pid=n.proc.pid)
        self.event("ready", nodes=list(self.nodes))
        threading.Thread(target=self.watch, daemon=True).start()

    def watch(self):
        while not self.ending.wait(.08):
            with self.lock:
                now = time.monotonic()
                for n in self.nodes.values():
                    if n.disabled:
                        continue
                    if n.proc.poll() is not None:
                        if n.restart_at is None:
                            n.dead_since = now
                            n.restart_at = now+1
                            self.event("dead", n.name, code=n.proc.returncode)
                        if n.auto and now >= n.restart_at:
                            gap = round(now-n.dead_since,4)
                            n.restarts += 1
                            n.start()
                            n.last_recovery = gap
                            self.event("restart", n.name, pid=n.proc.pid, downtime_s=gap, n=n.restarts)
                    elif n.resume_at is not None and now >= n.resume_at:
                        try:
                            suspend(n.proc, False)
                            self.event("resume", n.name)
                            n.resume_at = None
                        except Exception as e:
                            self.event("resume_error", n.name, error=str(e))
                            n.terminate()

    def command(self, obj):
        with self.lock:
            dia = obj.get("dia")
            if dia == "stan":
                return {"ok":True, "vuzly":[n.status() for n in self.nodes.values()]}
            if dia == "down":
                self.ending.set()
                return {"ok":True}
            n = self.nodes.get(obj.get("imya"))
            if not n:
                return {"ok":False, "chomu":"невідомий вузол"}
            if dia=="stop":
                if n.disabled or n.proc.poll() is not None:
                    return {"ok":False,"chomu":"вузол не працює"}
                n.dead_since = time.monotonic()
                pid = n.proc.pid
                n.terminate()
                n.restart_at = n.dead_since+1
                self.event("stop", n.name, pid=pid)
            elif dia=="pauza":
                seconds = float(obj.get("sekund",5))
                if not (0 < seconds <= 120) or n.resume_at is not None:
                    return {"ok":False,"chomu":"некоректна пауза"}
                suspend(n.proc, True)
                n.resume_at = time.monotonic()+seconds
                self.event("pause", n.name, seconds=seconds, pid=n.proc.pid)
            elif dia=="vymknuty":
                n.disabled=True
                n.terminate()
                self.event("disable", n.name)
            elif dia=="uvimknuty":
                if not n.disabled:
                    return {"ok":False,"chomu":"вузол уже увімкнено"}
                n.disabled=False
                n.start()
                self.event("enable",n.name,pid=n.proc.pid)
            else:
                return {"ok":False,"chomu":"невідома команда"}
            return {"ok":True}

    def serve(self):
        try:
            self.up()
            while not self.ending.is_set():
                try:
                    conn, _ = self.sock.accept()
                except socket.timeout:
                    continue
                with conn, conn.makefile("rwb") as f:
                    conn.settimeout(5)
                    try:
                        cmd = json.loads(f.readline(16384))
                        result = self.command(cmd)
                    except Exception as e:
                        result = {"ok":False, "chomu":str(e)}
                    try:
                        f.write((json.dumps(result,ensure_ascii=False)+"\n").encode())
                        f.flush()
                    except OSError:
                        pass
        finally:
            self.ending.set()
            with self.lock:
                for n in self.nodes.values():
                    n.terminate()
                self.sock.close()
                self.event("down")


def main():
    sys.stdout.reconfigure(line_buffering=True)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("dia",choices=["up","stan","stop","pauza","vymknuty","uvimknuty","down"])
    p.add_argument("imya",nargs="?")
    p.add_argument("sekund",nargs="?",type=float,default=5)
    p.add_argument("--konfig",default=str(ROOT/"stend.json"))
    p.add_argument("--logs",default=str(ROOT/"zhurnaly"))
    p.add_argument("--control-port",type=int,default=50090)
    p.add_argument("--broker-port",type=int,default=50030)
    p.add_argument("--merezha-ms",type=float,default=0)
    p.add_argument("--vydymist",type=float,default=0,help="таймаут видимості, с; 0 — вимкнено")
    p.add_argument("--workers",type=int,default=0)
    p.add_argument("--demo",action="store_true",help="тільки для захисту: працівники із затримкою ×3")
    p.add_argument("--json",action="store_true")
    a=p.parse_args()
    if a.dia=="up":
        stand=Stand(a)
        try:
            stand.serve()
        except KeyboardInterrupt:
            pass
        return
    try:
        with socket.create_connection((HOST,a.control_port),timeout=5) as conn, conn.makefile("rwb") as f:
            f.write((json.dumps(dict(dia=a.dia,imya=a.imya,sekund=a.sekund))+"\n").encode()); f.flush()
            result=json.loads(f.readline())
    except (OSError,ValueError):
        sys.exit("запускач не працює або не відповідає")
    if a.json:
        print(json.dumps(result,ensure_ascii=False))
    elif a.dia=="stan" and result["ok"]:
        for row in result["vuzly"]:
            print(f"{row['imya']:<8} pid {row['pid']} · {row['stan']} · перезапусків {row['perezapuskiv']} · останнє відновлення {row['vidnovlennya_s']} с")
    else:
        print("✔" if result["ok"] else "❌ "+result["chomu"])
    if not result["ok"]:
        sys.exit(1)


if __name__=="__main__":
    main()