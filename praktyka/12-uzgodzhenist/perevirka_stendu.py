"""Відтворювані експерименти практичної 12: три локальні TCP-репліки."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
from pathlib import Path
import socket
import statistics
import subprocess
import sys
import time
import threading

from replika import zapyt

ROOT=Path(__file__).resolve().parent
PY=sys.executable
FLAGS=getattr(subprocess,"CREATE_NO_WINDOW",0)
ENV=dict(os.environ,PYTHONIOENCODING="utf-8",PYTHONDONTWRITEBYTECODE="1",PYTHONUNBUFFERED="1")

def dump(path,data):
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf8")

class Stand:
    def __init__(self,folder,port,delay=300,lww=False,skew=None,naive=False):
        self.folder=folder
        folder.mkdir()
        self.port=port
        self.delay=delay
        self.lww=lww
        self.skew=skew
        self.naive=naive
        self.procs={}
        self.pids={}
        self.trace=[]
        self.clean=False
        self.t0=time.perf_counter()

    def __enter__(self):
        try:
            for i in range(3):
                with socket.socket() as s:s.bind(("127.0.0.1",self.port+i))
            for n in ("R1","R2","R3"):
                args=["replika.py","--imya",n,"--port-baza",str(self.port),"--zatrymka-ms",str(self.delay)]
                if self.lww:args+=["--lww"]
                if self.naive:args+=["--naivne-vydalennia"]
                if self.skew is not None and n=="R3":args+=["--zsuv",str(self.skew)]
                with (self.folder/(n+".txt")).open("wb") as f:
                    p=subprocess.Popen([PY,"-B","-u",*args],cwd=ROOT,env=ENV,stdin=subprocess.DEVNULL,
                        stdout=f,stderr=subprocess.STDOUT,creationflags=FLAGS)
                self.procs[n]=p
                self.pids[n]=p.pid
            deadline=time.monotonic()+8
            for i in range(3):
                while True:
                    try:
                        assert zapyt(self.port+i,dict(dia="stan"),.3)["ok"];break
                    except OSError:
                        if time.monotonic()>deadline:raise
                        time.sleep(.05)
            return self
        except BaseException:
            self.close()
            raise

    def close(self):
        for p in reversed(list(self.procs.values())):
            if p.poll() is None:p.terminate()
            p.wait(timeout=4)
        for i in range(3):
            with socket.socket() as s:
                s.settimeout(.2)
                if s.connect_ex(("127.0.0.1",self.port+i))==0:
                    raise RuntimeError("порт репліки не закрився")
        self.clean=True
        dump(self.folder/"trace.json",dict(pids=self.pids,delay_ms=self.delay,lww=self.lww,
             skew_R3=self.skew,naive_delete=self.naive,events=self.trace,clean=self.clean))

    def __exit__(self,*args):
        self.close()

    def cli(self,*args):
        cmd=["kliyent_kv.py",*args,"--port-baza",str(self.port),"--json"]
        t=time.perf_counter()
        c=subprocess.run([PY,"-B","-u",*cmd],cwd=ROOT,env=ENV,stdin=subprocess.DEVNULL,
             stdout=subprocess.PIPE,stderr=subprocess.STDOUT,encoding="utf8",creationflags=FLAGS,timeout=25)
        with (self.folder/"client.txt").open("a",encoding="utf8") as f:
            f.write("python "+" ".join(json.dumps(x,ensure_ascii=False) if " " in x else x for x in cmd)+"\n"+c.stdout+"\n")
        c.check_returncode()
        result=json.loads(next(x[7:] for x in c.stdout.splitlines() if x.startswith("RESULT ")))
        self.trace.append(dict(via="cli",args=list(args),start_s=t-self.t0,result=result))
        return result

    def rpc(self,node,**request):
        # Той самий протокол клієнта, без накладних витрат нового процесу Python.
        t=time.perf_counter()
        result=zapyt(self.port+int(node[-1])-1,request,6)
        row=dict(via="rpc",node=node,request=request,start_s=t-self.t0,ms=(time.perf_counter()-t)*1000,response=result)
        self.trace.append(row)
        with (self.folder/"rpc.txt").open("a",encoding="utf8") as f:
            f.write(json.dumps(row,ensure_ascii=False)+"\n")
        return row

    def converged(self,key,expected):
        end=time.monotonic()+4
        while True:
            states={}
            for node in self.procs:
                st=zapyt(self.port+int(node[-1])-1,{"dia":"stan"},.5)
                states[node]=st["dani"].get(key)
            sets=[set(e["id"] for e in v["znach"]) if v else set() for v in states.values()]
            if len(sets)==3 and all(len(q)==expected for q in sets) and all(q==sets[0] for q in sets):
                return
            if time.monotonic()>end:raise RuntimeError(f"репліки не збіглися: {states}")
            time.sleep(.04)

    def terminate(self,node):
        p=self.procs[node]
        p.terminate();p.wait(timeout=4)
        self.trace.append(dict(via="process",event="terminate",node=node,pid=p.pid,t_s=time.perf_counter()-self.t0,code=p.returncode))

def ids(state,key="zamiry"):
    return {n:sorted(e["id"] for e in st["dani"].get(key,{"znach":[]})["znach"]) if st else None for n,st in state.items()}

def texts(state,key="zamiry"):
    return {n:[e["tekst"] for e in st["dani"].get(key,{"znach":[]})["znach"]] if st else None for n,st in state.items()}

def finish(s,data):
    data["clean"]=s.clean
    dump(s.folder/"summary.json",data)
    return data

def windows(base,port,delay,first=False):
    name="01_window_"+str(delay)
    s=Stand(base/name,port,delay,lww=True)
    with s:
        r=dict(case=name,delay_ms=delay)
        if first:
            w=s.cli("dodaty","zamiry","Початковий: 3.2 с","--do","R1")
            read=s.cli("chytaty","zamiry","--z","R3")
            if read["response"]["versiya"] is not None:
                # Якщо старт процесу клієнта тривав довше за затримку: ще одна спроба тим самим RPC.
                w=s.rpc("R1",dia="dodaty",kliuch="mittyevo",znach="Початковий: 3.2 с")
                read=s.rpc("R3",dia="chytaty",kliuch="mittyevo")
                key="mittyevo"
            else:key="zamiry"
            assert w["response"]["ok"] and read["response"]["versiya"] is None
            s.converged(key,1)
            later=s.cli("chytaty",key,"--z","R3")
            assert later["response"]["versiya"] is not None
            r["immediate"]=dict(write=w,read=read,later=later,key=key)
        r["window"]=s.cli("vikno","--do","R1","--z","R3","--raz","10")
        assert len(r["window"]["samples_ms"])==10
    return finish(s,r)

def split(base,port,lww,zero=False):
    name="02_lww" if lww and not zero else "03_union" if not lww else "06_lww_zero_skew"
    s=Stand(base/name,port,lww=lww,skew=0 if zero else None)
    with s:
        initial=s.cli("dodaty","zamiry","Спільний: 9.8 с","--do","R1")
        assert initial["response"]["ok"]
        s.converged("zamiry",1)
        before=s.cli("stan")
        s.cli("rozryv","R3")
        # R3 справді записує першим; не запускаємо зайвий процес між двома RPC.
        right=s.rpc("R3",dia="dodaty",kliuch="zamiry",znach="Праворуч (R3, раніше): 4.1 с")
        time.sleep(.025)
        left=s.rpc("R1",dia="dodaty",kliuch="zamiry",znach="Ліворуч (R1, пізніше): 3.2 с")
        assert right["response"]["ok"] and left["response"]["ok"]
        time.sleep(.55)
        during=s.cli("stan")
        assert len(ids(during)["R1"])==len(ids(during)["R2"])==len(ids(during)["R3"])==2
        s.cli("zyednaty")
        s.converged("zamiry",2 if lww else 3)
        after=s.cli("stan")
        expected="Ліворуч" if zero else "Праворуч"
        if lww:
            assert all(any(expected in t for t in a) for a in texts(after).values()),texts(after)
        r=dict(case=name,initial=initial,before=before,right=right,left=left,during=during,after=after,
          before_ids=ids(before),during_ids=ids(during),after_ids=ids(after),
          real_gap_ms=(left["start_s"]-right["start_s"])*1000, right_ts=right["response"]["versiya"]["ts"],
          left_ts=left["response"]["versiya"]["ts"])
    return finish(s,r)

def quorum(base,port):
    s=Stand(base/"04_quorum",port)
    with s:
        s.cli("dodaty","zamiry","Спільний: 9.8 с","--do","R1")
        s.converged("zamiry",1)
        s.cli("rozryv","R3")
        minor=s.cli("dodaty","zamiry","Меншість, W=2","--do","R3","--W","2")
        major=s.cli("dodaty","zamiry","Більшість, W=2","--do","R1","--W","2")
        r2=s.cli("chytaty","zamiry","--z","R3","--R","2")
        r1=s.cli("chytaty","zamiry","--z","R3")
        splitstate=s.cli("stan")
        assert not minor["response"]["ok"] and major["response"]["ok"] and not r2["response"]["ok"] and r1["response"]["ok"]
        assert all("Меншість" not in t for vals in texts(splitstate).values() for t in vals)
        assert not any("Більшість" in t for t in texts(splitstate)["R3"])
        s.cli("zyednaty");s.converged("zamiry",2)
        after=s.cli("stan")
        r=dict(case="04_quorum",minor_W2=minor,major_W2=major,minor_R2=r2,minor_R1=r1,
            split=splitstate,after=after)
    return finish(s,r)

def price(base,port):
    s=Stand(base/"05_price",port)
    with s:
        writes={};reads={}
        for W in (1,2,3):
            writes[str(W)]=[s.cli("dodaty",f"price-W{W}-{i}","Запис","--do","R1","--W",str(W)) for i in range(3)]
            assert all(q["response"]["ok"] for q in writes[str(W)])
        s.cli("dodaty","readprice","Спільне","--do","R1");s.converged("readprice",1)
        for R in (1,2,3):
            reads[str(R)]=[s.cli("chytaty","readprice","--z","R1","--R",str(R)) for i in range(3)]
            assert all(q["response"]["ok"] for q in reads[str(R)])
        s.terminate("R2")
        no_W3=s.cli("dodaty","uncertain","W=3 відмова, але дані","--do","R1","--W","3")
        stored=s.cli("chytaty","uncertain","--z","R1","--R","1")
        assert not no_W3["response"]["ok"] and stored["response"]["versiya"] is not None
        state=s.cli("stan")
        r=dict(case="05_price",writes=writes,reads=reads,failed_W3=no_W3,stored=stored,state=state)
    return finish(s,r)

def race(base,port,lww):
    case="07_race_lww" if lww else "08_race_union"
    s=Stand(base/case,port,lww=lww)
    with s:
        barrier=threading.Barrier(2)
        def send(node,text):
            barrier.wait()
            return s.rpc(node,dia="dodaty",kliuch="zamiry",znach=text)
        with ThreadPoolExecutor(2) as p:
            fut1=p.submit(send,"R1","Запис R1")
            fut2=p.submit(send,"R3","Запис R3")
            writes=[fut1.result(),fut2.result()]
        assert all(w["response"]["ok"] and len(w["response"]["versiya"]["znach"])==1 for w in writes)
        s.converged("zamiry",1 if lww else 2)
        state=s.cli("stan")
        r=dict(case=case,writes=writes,first_send_gap_ms=abs(writes[0]["start_s"]-writes[1]["start_s"])*1000,state=state,ids=ids(state))
    return finish(s,r)

def delete(base,port,naive):
    case="09_delete_naive" if naive else "10_delete_tombstone"
    s=Stand(base/case,port,naive=naive)
    with s:
        w=s.cli("dodaty","zamiry","Запис до видалення","--do","R1")
        target=w["response"]["versiya"]["znach"][0]["id"]
        s.converged("zamiry",1)
        before=s.cli("stan")
        s.cli("rozryv","R1")
        removed=s.cli("vydalyty","zamiry",target,"--do","R1")
        time.sleep(.4)
        during=s.cli("stan")
        assert target not in ids(during)["R1"] and target in ids(during)["R3"]
        s.cli("zyednaty")
        s.converged("zamiry",1 if naive else 0)
        after=s.cli("stan")
        assert all((target in a)==naive for a in ids(after).values())
        r=dict(case=case,id=target,before=before,delete=removed,during=during,after=after)
        if not naive:
            w2=s.cli("dodaty","zamiry","Новий запис","--do","R1");s.converged("zamiry",1)
            post=s.cli("stan")
            assert all(target not in ids(post)[n] and target in post[n]["dani"]["zamiry"]["vydaleni"] for n in post)
            r.update(new=w2,after_new=post)
    return finish(s,r)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",required=True,type=Path)
    p.add_argument("--port-baza",default=51751,type=int)
    a=p.parse_args()
    base=a.out.resolve();base.mkdir(exist_ok=True,parents=True)
    if (base/"pidsumok.json").exists():raise FileExistsError("не перезаписуємо попередні виміри")
    report=dict(started=datetime.now().astimezone().isoformat(timespec="seconds"),rows=[])
    def add(r):
        report["rows"].append(r);dump(base/"pidsumok.json",report)
        print(r["case"],r.get("window",{}).get("median_ms","ok"),flush=True)
    add(windows(base,a.port_baza,300,True))
    add(windows(base,a.port_baza,50))
    add(split(base,a.port_baza,True))
    add(split(base,a.port_baza,False))
    add(quorum(base,a.port_baza))
    add(price(base,a.port_baza))
    add(split(base,a.port_baza,True,True))
    add(race(base,a.port_baza,True))
    add(race(base,a.port_baza,False))
    add(delete(base,a.port_baza,True))
    add(delete(base,a.port_baza,False))
    print("Усі власні процеси завершено, порти закриті.")
if __name__=="__main__":
    main()