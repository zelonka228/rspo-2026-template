"""Повторювані локальні виміри практичної 11. Усі дочірні вузли приховані на Windows."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import socket
import statistics
import subprocess
import sys
import threading
import time

import zvesty

ROOT=Path(__file__).resolve().parent
PY=sys.executable
FLAGS=getattr(subprocess,"CREATE_NO_WINDOW",0)
ENV=dict(os.environ,PYTHONIOENCODING="utf-8",PYTHONDONTWRITEBYTECODE="1",PYTHONUNBUFFERED="1")

def read_jsonl(path):
    if not path.exists():
        return []
    rows=[]
    for line in path.read_text("utf8",errors="strict").splitlines():
        try:rows.append(json.loads(line))
        except ValueError:pass
    return rows

def wait_for(condition,timeout=12):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        v=condition()
        if v:return v
        time.sleep(.025)
    raise TimeoutError("не дочекались очікуваної події")

def write(path,obj):
    path.write_text(json.dumps(obj,ensure_ascii=False,indent=2)+"\n",encoding="utf8")

def command(folder,script,*args):
    c=subprocess.run([PY,"-B","-u",str(ROOT/script),*args],cwd=folder,env=ENV,stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,stderr=subprocess.STDOUT,encoding="utf8",creationflags=FLAGS,timeout=15)
    if c.returncode: raise RuntimeError(c.stdout)
    return c.stdout

class Stand:
    def __init__(self,folder,port):
        self.folder=folder
        self.folder.mkdir()
        self.port=port
        self.procs={}
        self.all=[]
        self.launches=[]
        self.clean=False

    def start(self,name,*args):
        output=self.folder/(name+".txt")
        timestamp=time.monotonic_ns()
        with output.open("ab") as f:
            c=subprocess.Popen([PY,"-B","-u",str(ROOT/"vuzol.py"),"--imya",name,"--port-baza",str(self.port),"--telemetry",*args],
                cwd=self.folder,env=ENV,stdin=subprocess.DEVNULL,stdout=f,stderr=subprocess.STDOUT,creationflags=FLAGS)
        self.procs[name]=c
        self.all.append(c)
        self.launches.append(dict(node=name,pid=c.pid,start_mono_ns=timestamp,args=list(args)))
        return c

    def events(self,name):
        return read_jsonl(self.folder/f"podiyi-{name}.jsonl")

    def find(self,name,needle,after=0):
        return next((r for r in self.events(name) if needle in r["text"] and r["mono_ns"]>=after),None)

    def stop(self,name):
        c=self.procs[name]
        if c.poll() is not None:
            raise RuntimeError("вузол завершився сам")
        ts=time.monotonic_ns()
        c.terminate();c.wait(timeout=3)
        return ts,c.pid

    def settled(self):
        def ready():
            if any(p.poll() is not None for p in self.procs.values()):
                raise RuntimeError("вузол не працює, див. журнал")
            return (self.find("C","★ я — координатор") and
                    self.find("A","координатор тепер C") and
                    self.find("B","координатор тепер C"))
        wait_for(ready,12)

    def close(self):
        for p in reversed(self.all):
            if p.poll() is None:p.terminate()
            p.wait(timeout=4)
        # На UDP пробуємо прив'язати ті самі порти: усі саме наші процеси зупинились.
        for i in range(3):
            with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as s:
                s.bind(("127.0.0.1",self.port+i))
        self.clean=True

def udp_probe():
    ts=[]
    with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as server, socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as client:
        server.bind(("127.0.0.1",0));server.settimeout(1);client.settimeout(1)
        def echo():
            for _ in range(100):
                data,addr=server.recvfrom(64);server.sendto(data,addr)
        worker=threading.Thread(target=echo)
        worker.start()
        for i in range(100):
            t=time.perf_counter_ns()
            data=str(i).encode()
            client.sendto(data,server.getsockname())
            assert client.recvfrom(64)[0]==data
            ts.append((time.perf_counter_ns()-t)/1e6)
        worker.join()
    return dict(n=100,rtt_ms=ts,median_rtt_ms=statistics.median(ts),min_rtt_ms=min(ts),max_rtt_ms=max(ts))

def chat(base,port,raw):
    name="01_raw" if raw else "02_lamport_vector"
    d=base/name
    if d.exists() and raw and not (d/"summary.json").exists():
        # Початковий контроль завершив усі три розмови; помилка очікуваної кількості
        # (25, не 24 події) виникла тільки під час аналізу. Не перезаписуємо сирі журнали.
        assert all(any("розмову закінчено" in r["text"] for r in read_jsonl(d/f"podiyi-{n}.jsonl")) for n in "ABC")
        for i in range(3):
            with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as probe:
                probe.bind(("127.0.0.1",port+i))
        launches=[];clean=True
    else:
        s=Stand(d,port)
        try:
            for n in "ABC":s.start(n,*(["--bez-logichnoho"] if raw else []))
            wait_for(lambda:all(s.find(n,"розмову закінчено") for n in "ABC"),15)
            time.sleep(.15)
        finally:s.close()
        launches=s.launches;clean=s.clean
    rows=[r for n in "ABC" for r in read_jsonl(d/f"zhurnal-{n}.jsonl")]
    ids,edges,messages=zvesty.hrafa(rows)
    assert len(rows)==25 and len(ids)==25 and len(messages)==14,(len(rows),len(ids),len(messages))
    def vio(key):
        order={r["id"]:i for i,r in enumerate(sorted(rows,key=key))}
        return sum(order[a["id"]]>order[b["id"]] for a,b in messages)
    report=command(d,"zvesty.py")
    (d/"zvesty.txt").write_text(report,encoding="utf8",newline="\n")
    cause=next(a for a,b in messages if a["tekst"].startswith("Питання") and b["vuzol"]=="B")
    effect=next(b for a,b in messages if a==cause and b["vuzol"]=="B")
    ans=dict(case=name,events=len(rows),messages=len(messages),physical_violations=vio(lambda r:r["fiz"]),
        example=dict(sent=cause,received=effect,apparent_ms=1000*(effect["fiz"]-cause["fiz"]),
        elapsed_ms=(effect["mono_ns"]-cause["mono_ns"])/1e6,
        corrected_ms=1000*(effect["fiz"]-cause["fiz"]+.3)),launches=launches,clean=clean)
    if raw:
        assert all(r["L"]==0 for r in rows)
    else:
        ans["logical_violations"]=vio(lambda r:(r["L"],r["vuzol"]))
        causal=[(a,b) for a in ids for b in ids if a!=b and zvesty.shliakh(edges,a,b)]
        ans.update(causal_pairs=len(causal),lamport_valid=sum(ids[a]["L"]<ids[b]["L"] for a,b in causal))
        assert ans["logical_violations"]==0 and ans["causal_pairs"]==ans["lamport_valid"]
        konk=[(a,b) for i,a in enumerate(ids) for b in list(ids)[i+1:] if not zvesty.shliakh(edges,a,b) and not zvesty.shliakh(edges,b,a)]
        less=lambda a,b:all(ids[a]["V"][k]<=ids[b]["V"][k] for k in "ABC") and ids[a]["V"]!=ids[b]["V"]
        vector=[(a,b) for i,a in enumerate(ids) for b in list(ids)[i+1:] if not less(a,b) and not less(b,a)]
        ans.update(concurrent_pairs=len(konk),vector_pairs=len(vector),vector_equal=set(vector)==set(konk))
        assert ans["vector_equal"]
        pair=("B3","C1")
        if not (pair in konk or pair[::-1] in konk) or ids[pair[0]]["L"]==ids[pair[1]]["L"]:
            pair=next((a,b) for a,b in konk if ids[a]["L"]!=ids[b]["L"])
        cp=("A2","C3")
        if not zvesty.shliakh(edges,*cp):
            cp=next((a,b) for a,b in causal if ids[a]["vuzol"]!=ids[b]["vuzol"])
        ans["concurrent_example"]=[ids[i] for i in pair]
        ans["causal_example"]=zvesty.shliakh(edges,*cp)
        (d/"para_concurrent.txt").write_text(command(d,"zvesty.py","--para",*pair),encoding="utf8",newline="\n")
        (d/"para_causal.txt").write_text(command(d,"zvesty.py","--para",*cp),encoding="utf8",newline="\n")
    write(d/"summary.json",ans)
    return ans

def election(base,port,timeout):
    name=f"03_election_{str(timeout).replace('.','p')}"
    if (base/name).exists():
        name+="_retry"
    d=base/name
    s=Stand(d,port)
    opts=["--tilky-vybory","--taimaut",str(timeout)]
    try:
        for n in "ABC":s.start(n,*opts)
        s.settled()
        time.sleep(.8)
        killed,pid=s.stop("C")
        elected=wait_for(lambda:s.find("B","★ я — координатор",killed),timeout+5)
        agree=wait_for(lambda:s.find("A","координатор тепер B",killed),4)
        time.sleep(.25)
        back=time.monotonic_ns();new=s.start("C",*opts)
        regained=wait_for(lambda:s.find("C","★ я — координатор",back),6)
        yield_b=wait_for(lambda:s.find("B","координатор тепер C",back),5)
        yield_a=wait_for(lambda:s.find("A","координатор тепер C",back),5)
        b_lost=s.find("B","координатор C мовчить",killed)
        result=dict(case=name,timeout_s=timeout,old_C_pid=pid,new_C_pid=new.pid,killed_mono_ns=killed,
            B_elected=elected,A_agreed=agree,B_notice=b_lost,C_regained=regained,B_yield=yield_b,A_yield=yield_a,
            downtime_from_last_pulse_s=float(re.search(r"було ([\d.]+) с",elected["text"])[1]),
            kill_to_B_s=(elected["mono_ns"]-killed)/1e9,
            return_to_C_s=(regained["mono_ns"]-back)/1e9,launches=s.launches)
    finally:s.close()
    result["clean"]=s.clean
    write(d/"summary.json",result)
    return result

def jitter(base,port,timeout):
    name=f"04_jitter_{str(timeout).replace('.','p')}"
    d=base/name;s=Stand(d,port)
    opts=["--tilky-vybory","--taimaut",str(timeout)]
    try:
        for n in "ABC":s.start(n,*opts,*(["--drizhannia","0.4","--nasinnia","11"] if n=="C" else []))
        s.settled()
        start=time.monotonic_ns();time.sleep(10);end=start+10_000_000_000
        r=[e for e in s.events("A") if start<=e["mono_ns"]<end and re.search(r"координатор [ABC] мовчить",e["text"])]
        result=dict(case=name,timeout_s=timeout,jitter_max_s=.4,seed=11,window_start_ns=start,window_end_ns=end,
                    false_elections_A=len(r),events=r,C_pid=s.procs["C"].pid,C_alive=s.procs["C"].poll() is None,launches=s.launches)
    finally:s.close()
    result["clean"]=s.clean;write(d/"summary.json",result)
    return result

def freeze(base,port):
    name="05_freeze_C";d=base/name
    if d.exists() and not (d/"summary.json").exists():
        # Вузли вже записали всі події: приймальний потік C відновився трохи раніше,
        # ніж потік виборів надрукував "прокинувся". Аналізуємо без повторного запуску.
        C=read_jsonl(d/"podiyi-C.jsonl");B=read_jsonl(d/"podiyi-B.jsonl")
        frozen=next(r for r in C if "завмираю на 3" in r["text"])
        new_B=next(r for r in B if "★ я — координатор" in r["text"] and r["mono_ns"]>=frozen["mono_ns"])
        awake=next(r for r in C if "прокинувся" in r["text"] and r["mono_ns"]>=frozen["mono_ns"])
        yield_B=next(r for r in B if "координатор тепер C" in r["text"] and r["mono_ns"]>=new_B["mono_ns"])
        for i in range(3):
            with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as probe:
                probe.bind(("127.0.0.1",port+i))
        launches=[];clean=True
    else:
        s=Stand(d,port)
        try:
            for n in "ABC":s.start(n,"--tilky-vybory",*(["--zavmerty","6"] if n=="C" else []))
            s.settled()
            frozen=wait_for(lambda:s.find("C","завмираю на 3"),12)
            new_B=wait_for(lambda:s.find("B","★ я — координатор",frozen["mono_ns"]),5)
            awake=wait_for(lambda:s.find("C","прокинувся",frozen["mono_ns"]),5)
            # Не прив'язуємося до черговості друку двох потоків C.
            yield_B=wait_for(lambda:s.find("B","координатор тепер C",new_B["mono_ns"]),5)
        finally:s.close()
        launches=s.launches;clean=s.clean
    result=dict(case=name,frozen=frozen,B_elected=new_B,C_awake=awake,B_yield=yield_B,
         overlap_s=(yield_B["mono_ns"]-new_B["mono_ns"])/1e9,
         both_coordinator_beliefs=(frozen["coordinator"]=="C" and awake["coordinator"]=="C" and new_B["coordinator"]=="B"),
         launches=launches,clean=clean)
    write(d/"summary.json",result)
    return result

def ntp(base):
    cmd=["w32tm","/stripchart","/computer:time.windows.com","/samples:3","/dataonly"]
    try:
        c=subprocess.run(cmd,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL,
                         creationflags=FLAGS,timeout=30)
        raw,status=c.stdout,c.returncode
    except subprocess.TimeoutExpired as e:
        raw,status=e.stdout or b"","timeout 30 s"
    try:t=raw.decode("utf8")
    except UnicodeDecodeError:t=raw.decode("oem",errors="replace")
    (base/"ntp-repeat.txt").write_text(" ".join(cmd)+"\n"+t+"\nКод завершення: "+str(status)+"\n",encoding="utf8",newline="\n")

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,required=True)
    p.add_argument("--port-baza",type=int,default=51641)
    p.add_argument("--ntp",action="store_true",help="дозволити окремий read-only NTP запит")
    p.add_argument("--resume",action="store_true",help="продовжити після перерваної перевірки, не змінюючи старі результати")
    args=p.parse_args()
    base=args.out.resolve();base.mkdir(exist_ok=True,parents=True)
    if (base/"pidsumok.json").exists():
        if not args.resume:
            raise FileExistsError("не перезаписуємо результати")
        report=json.loads((base/"pidsumok.json").read_text("utf8"))
    else:
        report=dict(started=datetime.now().astimezone().isoformat(timespec="seconds"),rows=[])
    completed={r["case"] for r in report["rows"]}
    def add(r):
        report["rows"].append(r);write(base/"pidsumok.json",report)
        print(r["case"],json.dumps({k:v for k,v in r.items() if k in ("physical_violations","logical_violations","causal_pairs","concurrent_pairs","downtime_from_last_pulse_s","kill_to_B_s","false_elections_A","overlap_s")},ensure_ascii=False),flush=True)
    if args.ntp:
        t=threading.Thread(target=ntp,args=(base,),daemon=True);t.start()
    if not (base/"udp_rtt.json").exists():write(base/"udp_rtt.json",udp_probe())
    if "01_raw" not in completed:add(chat(base,args.port_baza,True))
    if "02_lamport_vector" not in completed:add(chat(base,args.port_baza,False))
    for val in (.6,1.5,3.):
        key=f"03_election_{str(val).replace('.','p')}"
        if not any(c.startswith(key) for c in completed):add(election(base,args.port_baza,val))
    for val in (.6,1.5):
        if f"04_jitter_{str(val).replace('.','p')}" not in completed:add(jitter(base,args.port_baza,val))
    if "05_freeze_C" not in completed:add(freeze(base,args.port_baza))
    if args.ntp:t.join(timeout=32)
    print("Усі процеси завершені, порти вільні.")
if __name__=="__main__":
    main()