"""Локальні відтворювані прогони. Сам піднімає стенд і завершує всі свої процеси."""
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

from ramka import pidkliuchytys,zapyt

ROOT=Path(__file__).resolve().parent
PY=sys.executable
FLAGS=getattr(subprocess,"CREATE_NO_WINDOW",0)
ENV=dict(os.environ,PYTHONIOENCODING="utf-8",PYTHONDONTWRITEBYTECODE="1",PYTHONUNBUFFERED="1")

def call(cmd, cwd=ROOT,timeout=10):
    c=subprocess.run([PY,"-B","-u",*cmd],cwd=cwd,env=ENV,stdin=subprocess.DEVNULL,
                     stdout=subprocess.PIPE,stderr=subprocess.STDOUT,encoding="utf8",timeout=timeout,creationflags=FLAGS)
    if c.returncode:
        raise RuntimeError(f"{cmd}: {c.stdout}")
    return c.stdout

def control(args,cmd,*extra):
    return json.loads(call(["zapuskach.py",cmd,*extra,"--control-port",str(args.control_port),"--json"]))

def broker(args):
    with pidkliuchytys(args.broker_port,1) as s:
        return zapyt(s,dict(dia="stan"))

def progress(path):
    try:
        rows=[]
        for s in path.read_text("utf8",errors="replace").splitlines():
            if s.startswith("EVENT "):
                try:rows.append(json.loads(s[6:]))
                except ValueError:pass
        return max((r.get("done",0) for r in rows),default=0)
    except OSError:return 0

def wait_ready(args,proc):
    end=time.monotonic()+12
    while time.monotonic()<end:
        if proc.poll() is not None:
            raise RuntimeError("stand stopped")
        try:
            rows=control(args,"stan")["vuzly"]
            if len(rows)==4 and all(r["stan"]=="працює" for r in rows):
                broker(args)
                return rows
        except (OSError,ValueError,RuntimeError,subprocess.TimeoutExpired):
            pass
        time.sleep(.1)
    raise TimeoutError("stand readiness")

def local(args,folder,etalon,worker_count=0):
    folder.mkdir()
    out=folder/"koordynator.txt"
    data=folder/"rezultat.json"
    cmd=["koordynator.py","--etalon",str(etalon),"--rezultat",str(data)]
    if worker_count:
        cmd+=["--lokalno",str(worker_count)]
    else:
        cmd+=["--poslidovno"]
        if not (folder.parent/"etalon.png").exists():
            cmd+=["--vyvid",str(folder.parent/"etalon.png")]
    with out.open("wb") as f:
        cp=subprocess.run([PY,"-B","-u",*cmd],cwd=ROOT,env=ENV,stdin=subprocess.DEVNULL,
                          stdout=f,stderr=subprocess.STDOUT,creationflags=FLAGS,timeout=160)
    cp.check_returncode()
    return json.loads(data.read_text("utf8"))

def run(args,folder,etalon,delay=0,chunk=10,fault=None,lease=0,recover=False,save_png=False):
    folder.mkdir()
    stand_log=folder/"zapuskach.txt"
    child_logs=folder/"vuzly"
    cmd=["zapuskach.py","up","--broker-port",str(args.broker_port),"--control-port",str(args.control_port),
         "--logs",str(child_logs),"--merezha-ms",str(delay),"--vydymist",str(lease)]
    info=dict(delay_ms=delay,chunk=chunk,fault=fault,visibility_s=lease,recover=recover)
    t0=time.monotonic()
    with stand_log.open("wb") as sf:
        stand=subprocess.Popen([PY,"-B","-u",*cmd],cwd=ROOT,env=ENV,stdin=subprocess.DEVNULL,
                               stdout=sf,stderr=subprocess.STDOUT,creationflags=FLAGS)
        info["launcher_pid"]=stand.pid
        coord=None
        log=folder/"koordynator.txt"
        data=folder/"rezultat.json"
        try:
            info["before"]=wait_ready(args,stand)
            info["ready_s"]=time.monotonic()-t0
            cc=["koordynator.py","--port",str(args.broker_port),"--etalon",str(etalon),
                "--shmatok",str(chunk),"--rezultat",str(data)]
            if save_png: cc+=["--vyvid",str(folder/"mandelbrot.png")]
            if recover:cc+=["--vidnovlennya"]
            if not fault:cc+=["--bez-postupu"]
            with log.open("wb") as f:
                coord=subprocess.Popen([PY,"-B","-u",*cc],cwd=ROOT,env=ENV,stdin=subprocess.DEVNULL,stdout=f,
                    stderr=subprocess.STDOUT,creationflags=FLAGS)
                started=time.monotonic()
                if fault:
                    dia,node,secs=fault
                    end=started+60
                    while True:
                        if coord.poll() is not None or time.monotonic()>end:
                            raise RuntimeError("Не вдалося встигнути вимкнути активний вузол")
                        try:
                            st=broker(args)
                            candidates=[r for r in st["zavdannya_v_roboti"] if r["worker"]==node]
                            after=(time.monotonic()-started)>=.7
                            # Довга пауза біля кінця: інші блоки встигають завершитись до таймауту.
                            if dia=="pauza" and secs==15 and lease==0:
                                after=after and progress(log)>=580
                            if after and (candidates or (node=="broker" and st["v_roboti"])):
                                info["fault_at_s"]=round(time.monotonic()-started,4)
                                info["in_flight"]=candidates if node!="broker" else st["zavdannya_v_roboti"]
                                response=control(args,dia,node,*([str(secs)] if secs else []))
                                info["fault_response"]=response
                                break
                        except (OSError,ConnectionError):
                            pass
                        time.sleep(.06)
                rc=coord.wait(timeout=180)
            info["coordinator_returncode"]=rc
            info["coord_wall_s"]=time.monotonic()-started
            # Дати вузлу повернутися, навіть якщо координатор вже завершився.
            if fault:
                deadline=time.monotonic()+20
                while time.monotonic()<deadline:
                    rows=control(args,"stan")["vuzly"]
                    target=next(r for r in rows if r["imya"]==node)
                    if (target["stan"]=="працює"
                        and (dia!="stop" or target["perezapuskiv"]>0)):
                        break
                    time.sleep(.15)
                info["after"]=rows
                try:info["broker_after"]=broker(args)
                except OSError:pass
            else:
                info["after"]=control(args,"stan")["vuzly"]
            if not data.exists():
                raise RuntimeError("coordinator did not write JSON")
            r=json.loads(data.read_text("utf8"))
            info["result"]={k:v for k,v in r.items() if k!="events"}
        finally:
            if coord and coord.poll() is None:
                coord.kill();coord.wait()
            try:
                info["down"]=control(args,"down")
            except Exception as e:
                info["down_error"]=type(e).__name__
            try:stand.wait(timeout=8)
            except subprocess.TimeoutExpired:
                stand.kill();stand.wait()
            info["launcher_exit"]=stand.returncode
            (folder/"eksperyment.json").write_text(json.dumps(info,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    return info

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,required=True)
    p.add_argument("--broker-port",type=int,default=51130)
    p.add_argument("--control-port",type=int,default=51190)
    p.add_argument("--core-only",action="store_true")
    a=p.parse_args()
    a.out=a.out.resolve()
    a.out.mkdir(exist_ok=False,parents=True)
    ref=a.out/"etalon.json"
    report=dict(started=datetime.now().astimezone().isoformat(timespec="seconds"),python=platform.python_version(),
                system=platform.system(),rows=[])
    def add(name,result):
        report["rows"].append(dict(case=name,**result))
        (a.out/"pidsumok.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
        print(name,result.get("result",result).get("seconds"),result.get("result",result).get("ok"),flush=True)
    add("00_sequential",local(a,a.out/"00_sequential",ref))
    add("00_pool3",local(a,a.out/"00_pool3",ref,3))
    cases=[
      ("01_normal",dict(save_png=True)),
      ("02_stop_P2",dict(fault=["stop","P2",0],save_png=True)),
      ("03_pause5",dict(fault=["pauza","P2",5])),
      ("04_pause15",dict(fault=["pauza","P2",15])),
      ("05_stop_broker",dict(fault=["stop","broker",0])),
      ("06_broker_recover",dict(fault=["stop","broker",0],recover=True)),
      ("07_pause15_lease",dict(fault=["pauza","P2",15],lease=4)),
      ("08_chunk10_zero",dict()),
      ("09_chunk1_zero_a",dict(chunk=1)),
      ("10_chunk1_zero_b",dict(chunk=1)),
      ("11_chunk10_delay_a",dict(delay=5)),
      ("12_chunk10_delay_b",dict(delay=5)),
      ("13_chunk1_delay_a",dict(delay=5,chunk=1)),
      ("14_chunk1_delay_b",dict(delay=5,chunk=1)),
    ]
    for name,kw in cases[:2] if a.core_only else cases:
        add(name,run(a,a.out/name,ref,**kw))
    # Повторна перевірка, що прихований запуск не лишив своїх слухачів.
    for port in (a.control_port,a.broker_port):
        with socket.socket() as s:
            s.settimeout(.3)
            if s.connect_ex(("127.0.0.1",port))==0:
                raise RuntimeError("Стенд не зупинився")
    print("Усі власні процеси стенда завершено.")

if __name__=="__main__":
    main()