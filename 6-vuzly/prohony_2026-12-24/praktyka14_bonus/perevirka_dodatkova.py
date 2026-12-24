"""Додаткові досліди практичної 14: 1/3/5 працівників, пауза брокера."""
from pathlib import Path
import argparse, json, os, socket, struct, subprocess, sys, time
ROOT=Path(__file__).resolve().parents[2]
ENV=dict(os.environ,PYTHONUTF8="1",PYTHONIOENCODING="utf-8",PYTHONDONTWRITEBYTECODE="1")
FLAGS=getattr(subprocess,"CREATE_NO_WINDOW",0)
EXPECTED="44a33a7d1ae67fbc245d8320ef414fc64d41a37a82054c0fdadfbee67e793381"

def dump(path,obj):
    path.write_text(json.dumps(obj,ensure_ascii=False,indent=2)+"\n",encoding="utf8")

def rpc(port,obj,framed=False):
    with socket.create_connection(("127.0.0.1",port),timeout=2) as s:
        msg=json.dumps(obj).encode()
        if framed:
            def read(n):
                x=b""
                while len(x)<n:
                    part=s.recv(n-len(x))
                    if not part: raise ConnectionError("EOF")
                    x+=part
                return x
            s.sendall(struct.pack(">I",len(msg))+msg)
            return json.loads(read(struct.unpack(">I",read(4))[0]))
        s.sendall(msg+b"\n")
        with s.makefile("rb") as f:return json.loads(f.readline())

def run_cli(args,log,timeout=20):
    c=subprocess.run([sys.executable,"-B","-u",*map(str,args)],cwd=ROOT,env=ENV,stdin=subprocess.DEVNULL,
                     stdout=subprocess.PIPE,stderr=subprocess.STDOUT,creationflags=FLAGS,timeout=timeout,encoding="utf8")
    log.write_text(c.stdout,encoding="utf8")
    c.check_returncode()
    return c.stdout

def check_ports(a):
    for port in (a.port,a.control):
        with socket.socket() as s:
            s.bind(("127.0.0.1",port))

def status(a): return rpc(a.control,{"dia":"stan"})["vuzly"]

def experiment(a,name,workers,delay,pause=False):
    check_ports(a)
    d=a.out/name;d.mkdir()
    result={"case":name,"workers":workers,"delay_ms":delay,"pause_broker":pause}
    stand=None;coord=None;ready=False
    try:
        with (d/"zapuskach.txt").open("wb") as log:
            stand=subprocess.Popen([sys.executable,"-B","-u","zapuskach.py","up","--broker-port",str(a.port),
                "--control-port",str(a.control),"--logs",str(d/"vuzly"),"--workers",str(workers),
                "--merezha-ms",str(delay)],cwd=ROOT,env=ENV,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,creationflags=FLAGS)
            deadline=time.monotonic()+12
            while True:
                if stand.poll() is not None:raise RuntimeError("стенд не запустився")
                try:
                    rows=status(a)
                    if len(rows)==workers+1 and all(v["stan"]=="працює" for v in rows):
                        ready=True
                        break
                except (OSError,ValueError,ConnectionError,KeyError):
                    pass
                if time.monotonic()>deadline:raise TimeoutError("стенд")
                time.sleep(.06)
            result["before"]=rows
            run_cli(["zapuskach.py","stan","--control-port",str(a.control)],d/"before.txt")
            cmd=["koordynator.py","--port",str(a.port),"--shmatok","10","--etalon",str(ROOT/"etalon.json"),
                 "--rezultat",str(d/"rezultat.json")]
            if not pause:cmd+=["--bez-postupu"]
            with (d/"koordynator.txt").open("wb") as fout:
                coord=subprocess.Popen([sys.executable,"-B","-u",*cmd],cwd=ROOT,env=ENV,stdin=subprocess.DEVNULL,stdout=fout,stderr=subprocess.STDOUT,creationflags=FLAGS)
                started=time.perf_counter()
                if pause:
                    deadline=time.monotonic()+20
                    while True:
                        if coord.poll() is not None or time.monotonic()>deadline:raise RuntimeError("не встигли заморозити активний брокер")
                        st=rpc(a.port,{"dia":"stan"},True)
                        if st["zavdannya_v_roboti"] and time.perf_counter()-started>=.7:
                            result["pause_at_s"]=time.perf_counter()-started
                            result["active_before_pause"]=st["zavdannya_v_roboti"]
                            run_cli(["zapuskach.py","pauza","broker","3","--control-port",str(a.control)],d/"pause.txt")
                            result["during"]=status(a)
                            assert next(v for v in result["during"] if v["imya"]=="broker")["stan"]=="заморожено"
                            break
                        time.sleep(.035)
                result["coordinator_exit"]=coord.wait(timeout=100)
                assert result["coordinator_exit"]==0
            r=json.loads((d/"rezultat.json").read_text("utf8"))
            assert r["ok"] and r["sha256"]==EXPECTED and r["done"]==800 and r["missing"]==0
            result.update(seconds=r["seconds"],dispatch_seconds=r["dispatch_seconds"],sha256=r["sha256"],done=r["done"],missing=r["missing"],by_worker=r["by_worker"],duplicates=r["duplicates"])
            result["after"]=status(a)
            assert len(result["after"])==workers+1 and all(x["stan"]=="працює" and x["perezapuskiv"]==0 for x in result["after"])
            assert {x["imya"]:x["pid"] for x in result["before"]}=={x["imya"]:x["pid"] for x in result["after"]}
            run_cli(["zapuskach.py","stan","--control-port",str(a.control)],d/"after.txt")
            if pause:
                rows=[json.loads(x) for x in (d/"vuzly"/"podiyi.jsonl").read_text("utf8").splitlines()]
                p=next(x for x in rows if x["event"]=="pause" and x["node"]=="broker")
                q=next(x for x in rows if x["event"]=="resume" and x["node"]=="broker")
                result["actual_pause_s"]=q["t_s"]-p["t_s"]
                result["pause_event"]=p
                result["resume_event"]=q
            result["ok"]=True
    except BaseException as e:
        result["ok"]=False
        result["error"]=repr(e)
    finally:
        if coord and coord.poll() is None:coord.terminate();coord.wait(timeout=6)
        if stand and stand.poll() is None:
            try:
                run_cli(["zapuskach.py","down","--control-port",str(a.control)],d/"down.txt")
                stand.wait(timeout=15)
            except Exception as e:
                result["cleanup_error"]=repr(e)
        result["launcher_exit"]=stand.poll() if stand else None
        result["ports_closed"]={}
        for label,port in (("broker",a.port),("control",a.control)):
            with socket.socket() as s:
                s.settimeout(.2)
                result["ports_closed"][label]=s.connect_ex(("127.0.0.1",port))!=0
        dump(d/"summary.json",result)
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",required=True,type=Path)
    p.add_argument("--port",type=int,default=53130)
    p.add_argument("--control",type=int,default=53190)
    a=p.parse_args();a.out=a.out.resolve();a.out.mkdir(exist_ok=False,parents=True)
    assert json.loads((ROOT/"etalon.json").read_text("utf8"))["sha256"]==EXPECTED
    data={"note":"Ті самі 1200x800, max_iter=300, шматок 10; один прогін на сценарій; окремо від базових вимірів.", "rows":[]}
    for name,w,delay,pause in [("workers_1",1,5,False),("workers_3",3,5,False),("workers_5",5,5,False),("broker_pause3",3,0,True)]:
        r=experiment(a,name,w,delay,pause)
        data["rows"].append(r);dump(a.out/"pidsumok.json",data)
        print(name,r.get("seconds"),r["ok"],flush=True)
        if not r["ok"] or r["launcher_exit"]!=0 or not all(r["ports_closed"].values()):raise RuntimeError(name)
if __name__=="__main__":main()
