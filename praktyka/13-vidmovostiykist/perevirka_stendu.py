"""Локальні прогони практичної 13. Тільки вигадані рахунки навчального стенда."""
import argparse
from concurrent.futures import ThreadPoolExecutor,as_completed
from datetime import datetime
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time

from uchasnyk import zapyt

ROOT=Path(__file__).resolve().parent
PY=sys.executable
FLAGS=getattr(subprocess,"CREATE_NO_WINDOW",0)
ENV=dict(os.environ,PYTHONIOENCODING="utf-8",PYTHONDONTWRITEBYTECODE="1",PYTHONUNBUFFERED="1")
NAMES=("U1","U2","U3")

def dump(path,obj):
    path.write_text(json.dumps(obj,ensure_ascii=False,indent=2)+"\n",encoding="utf8")

def journal(path):
    return [json.loads(x) for x in path.read_text("utf8").splitlines()] if path.exists() else []

def waits(condition,timeout=8):
    end=time.perf_counter()+timeout
    while time.perf_counter()<end:
        value=condition()
        if value:return value
        time.sleep(.06)
    raise TimeoutError("не дочекалися стану")

class Stand:
    def __init__(self,folder,port,options=None):
        self.folder=folder
        folder.mkdir()
        self.port=port
        self.opts=options or {}
        self.live={}
        self.all=[]
        self.trace=[]
        self.clean=False
        self.t0=time.perf_counter()
        self.n=0

    def __enter__(self):
        try:
            for i in range(3):
                with socket.socket() as probe:probe.bind(("127.0.0.1",self.port+i))
            for name in NAMES:self.start(name)
            return self
        except BaseException:
            self.close();raise

    def start(self,name):
        args=["uchasnyk.py","--imya",name,"--port-baza",str(self.port),*self.opts.get(name,[])]
        with (self.folder/(name+".txt")).open("ab") as f:
            p=subprocess.Popen([PY,"-B","-u",str(ROOT/args[0]),*args[1:]],cwd=self.folder,env=ENV,stdin=subprocess.DEVNULL,
                               stdout=f,stderr=subprocess.STDOUT,creationflags=FLAGS)
        self.live[name]=p;self.all.append(p)
        self.trace.append(dict(event="start",node=name,pid=p.pid,args=args,t_s=time.perf_counter()-self.t0))
        def ready():
            if p.poll() is not None:raise RuntimeError("учасник завершився")
            try:return zapyt(self.port+int(name[-1])-1,dict(dia="stan"),.2)
            except OSError:return None
        waits(ready,8)
        return p.pid

    def terminate(self,name):
        p=self.live[name]
        p.terminate();p.wait(timeout=4)
        self.trace.append(dict(event="terminate",node=name,pid=p.pid,code=p.returncode,t_s=time.perf_counter()-self.t0))
        return p.pid

    def command(self,script,*args,expect=0):
        argv=[script,*args,"--port-baza",str(self.port)]
        t=time.perf_counter()
        c=subprocess.run([PY,"-B","-u",str(ROOT/script),*argv[1:]],cwd=self.folder,env=ENV,stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE,stderr=subprocess.STDOUT,encoding="utf8",creationflags=FLAGS,timeout=30)
        self.n+=1
        name=f"{self.n:02d}_{'coord' if script.startswith('koord') else 'client'}.txt"
        (self.folder/name).write_text("python "+" ".join(argv)+"\n"+c.stdout+f"\nКод завершення: {c.returncode}\n",encoding="utf8",newline="\n")
        row=dict(event="command",argv=argv,code=c.returncode,file=name,
                 started_s=t-self.t0,elapsed_s=time.perf_counter()-t)
        self.trace.append(row)
        if c.returncode!=expect:raise RuntimeError(f"очікував код {expect}: {c.stdout}")
        if script.startswith("kliyent"):
            row["result"]=json.loads(next(x[7:] for x in c.stdout.splitlines() if x.startswith("RESULT ")))
        else:
            match=re.search(r"транзакція (T-[0-9a-f]+)",c.stdout)
            if match:row["tx"]=match[1]
        return row

    def coord(self,*args,expect=0):
        return self.command("koordynator_2pc.py",*args,expect=expect)

    def client(self,*args):
        return self.command("kliyent_bank.py",*args,"--json")["result"]

    def states(self):
        st={n:zapyt(self.port+i,dict(dia="stan"),.5) for i,n in enumerate(NAMES)}
        return dict(states=st,total=sum(r["zalyshok"] for r in st.values()),
                    locked=any(r["gotovyi"] for r in st.values()))

    def rpc(self,node,**req):
        t=time.perf_counter()
        response=zapyt(self.port+int(node[-1])-1,req,2)
        row=dict(event="rpc",node=node,request=req,response=response,start_s=t-self.t0,elapsed_ms=(time.perf_counter()-t)*1000)
        self.trace.append(row)
        return row

    def holds(self,tx):
        result={}
        for n in NAMES:
            lines=[q for q in journal(self.folder/f"zhurnal-{n}.txt") if q["tx"]==tx]
            p=next((x for x in lines if x["podiya"]=="gotovyi"),None)
            d=next((x for x in lines if x["podiya"] in ("skasovano","zafiksovano")),None)
            if p and d:
                result[n]=dict(prepared=p["chas"],decision=d["chas"],duration_s=d["chas"]-p["chas"],state=d["podiya"])
        return result

    def close(self):
        for p in reversed(self.all):
            if p.poll() is None:p.terminate()
            p.wait(timeout=4)
        for i in range(3):
            with socket.socket() as probe:
                probe.settimeout(.2)
                if probe.connect_ex(("127.0.0.1",self.port+i))==0:
                    raise RuntimeError("порт не закрився")
        self.clean=True
        dump(self.folder/"trace.json",dict(port=self.port,options=self.opts,events=self.trace,clean=True))

    def __exit__(self,*args):
        self.close()

def bal(s):
    return [s["states"][n]["zalyshok"] for n in NAMES]

def locked(s):
    return [n for n in NAMES if s["states"][n]["gotovyi"]]

def finish(s,result):
    result["clean"]=s.clean
    dump(s.folder/"summary.json",result)
    return result

def core(base,port):
    s=Stand(base/"01_core",port)
    with s:
        initial=s.client("stan")
        assert bal(initial)==[1000,1000,1000]
        normal=s.coord()
        normal_state=s.client("stan")
        assert bal(normal_state)==[800,1150,1050] and not locked(normal_state)
        denied=s.coord("--suma","5000")
        denied_state=s.client("stan")
        assert bal(denied_state)==bal(normal_state) and not locked(denied_state)
        crash=s.coord("--vpasty","pislia-holosuvannia",expect=1)
        t=time.perf_counter()
        stuck=s.client("stan")
        assert locked(stuck)==list(NAMES) and bal(stuck)==bal(normal_state)
        refused_initial=s.client("znyaty","U2","50")
        assert not refused_initial["ok"]
        print("core: 3 accounts prepared; first operation rejected; real 60-second wait",flush=True)
        time.sleep(max(0,t+60-time.perf_counter()))
        refused_after_minute=s.client("znyaty","U2","50")
        minute_s=time.perf_counter()-t
        minute_state=s.client("stan")
        assert not refused_after_minute["ok"] and locked(minute_state)==list(NAMES)
        old=s.terminate("U2");new=s.start("U2")
        after_restart=s.client("stan")
        after_restart_try=s.client("znyaty","U2","50")
        assert old!=new and locked(after_restart)==list(NAMES) and not after_restart_try["ok"]
        recover_abort=s.coord("--vidnovyty")
        abort_state=s.client("stan")
        hold=s.holds(crash["tx"])
        assert bal(abort_state)==bal(normal_state) and not locked(abort_state) and len(hold)==3
        partial=s.coord("--vpasty","pislia-pershoho-rishennia",expect=1)
        partial_state=s.client("stan")
        knowledge=s.client("rozpytaty",partial["tx"])
        assert bal(partial_state)==[600,1150,1050] and locked(partial_state)==["U2","U3"] and partial_state["total"]==2800
        recover_commit=s.coord("--vidnovyty")
        final=s.client("stan")
        holds_partial=s.holds(partial["tx"])
        assert bal(final)==[600,1300,1100] and not locked(final) and final["total"]==3000
        again=s.coord("--vidnovyty")
        again_state=s.client("stan")
        assert bal(again_state)==bal(final)
        result=dict(case="01_core",initial=initial,normal=normal,normal_state=normal_state,
            normal_holds=s.holds(normal["tx"]),denied=denied,denied_state=denied_state,denied_holds=s.holds(denied["tx"]),
            crash=crash,stuck=stuck,refused_initial=refused_initial,refused_after_minute=refused_after_minute,
            wait_s=minute_s,minute_state=minute_state,U2_restart=dict(old=old,new=new),after_restart=after_restart,
            after_restart_try=after_restart_try,recover_abort=recover_abort,abort_state=abort_state,holds=hold,
            partial=partial,partial_state=partial_state,knowledge=knowledge,recover_commit=recover_commit,
            final=final,holds_partial=holds_partial,recover_again=again,again_state=again_state)
    return finish(s,result)

def price(base,port):
    s=Stand(base/"02_price",port)
    with s:
        c=s.coord("--vpasty","pislia-holosuvannia",expect=1)
        start=time.perf_counter()
        attempts=[]
        for i in range(20):
            time.sleep(max(0,start+i*.25-time.perf_counter()))
            attempts.append(s.rpc("U1",dia="operatsiia",delta=-10))
        time.sleep(max(0,start+5-time.perf_counter()))
        snapshot=s.client("stan")
        s.coord("--vidnovyty")
        after=s.client("stan")
        refused=sum(not a["response"]["ok"] for a in attempts)
        assert refused==20 and after["total"]==3000 and not locked(after)
        r=dict(case="02_price",tx=c["tx"],period_s=.25,window_s=5,attempts=attempts,refused=refused,
               during=snapshot,after=after,holds=s.holds(c["tx"]))
    return finish(s,r)

def self_abort(base,port):
    s=Stand(base/"03_self_abort",port,dict(U3=["--samovilno-cherez","3"]))
    with s:
        c=s.coord("--vpasty","pislia-pershoho-rishennia",expect=1)
        partial=s.client("stan")
        tx=c["tx"]
        waits(lambda:s.states()["states"]["U3"]["rishennia"].get(tx)=="skasovano",7)
        auto=s.client("stan")
        recovered=s.coord("--vidnovyty",expect=2)
        after=s.client("stan")
        assert after["total"]==2950 and not locked(after) and bal(after)==[800,1150,1000]
        r=dict(case="03_self_abort",tx=tx,partial=partial,auto=auto,recovered=recovered,after=after,holds=s.holds(tx))
    return finish(s,r)

def no_log(base,port):
    s=Stand(base/"04_no_log",port,dict(U2=["--bez-zhurnalu"]))
    with s:
        c=s.coord("--vpasty","pislia-pershoho-rishennia",expect=1)
        partial=s.client("stan")
        old=s.terminate("U2");new=s.start("U2")
        lost=s.client("stan")
        assert lost["states"]["U2"]["gotovyi"] is None and not lost["states"]["U2"]["rishennia"] and old!=new
        rec=s.coord("--vidnovyty",expect=2)
        after=s.client("stan")
        assert bal(after)==[800,1000,1050] and after["total"]==2850 and not locked(after)
        assert not (s.folder/"zhurnal-U2.txt").exists()
        r=dict(case="04_no_log",tx=c["tx"],partial=partial,old_pid=old,new_pid=new,lost=lost,recovered=rec,after=after,holds=s.holds(c["tx"]))
    return finish(s,r)

def peer(base,port,partial):
    case="05_peer_commit" if partial else "06_peer_ready"
    s=Stand(base/case,port,{n:["--rozpytuvaty-cherez","1.2"] for n in NAMES})
    with s:
        c=s.coord("--vpasty","pislia-pershoho-rishennia" if partial else "pislia-holosuvannia",expect=1)
        first=s.client("stan")
        knowledge=s.client("rozpytaty",c["tx"])
        if partial:
            waits(lambda:not s.states()["locked"],8)
            without=s.client("stan")
            j=journal(s.folder/"zhurnal-koordynatora.txt")
            assert without["total"]==3000 and bal(without)==[800,1150,1050] and not any(x["podiya"]=="kinets" for x in j)
            r=dict(case=case,tx=c["tx"],partial=first,knowledge=knowledge,without_coordinator=without,holds=s.holds(c["tx"]),
                   coordinator_journal=j)
        else:
            time.sleep(3)
            without=s.client("stan")
            assert locked(without)==list(NAMES) and bal(without)==[1000,1000,1000]
            rec=s.coord("--vidnovyty")
            after=s.client("stan")
            assert after["total"]==3000 and not locked(after)
            r=dict(case=case,tx=c["tx"],first=first,knowledge=knowledge,without_coordinator=without,
                   recovery=rec,after=after,holds=s.holds(c["tx"]))
    return finish(s,r)

def fence(base,port):
    # Не було голосу U2: перед відповіддю він стійко фіксує НІ;
    # запізнілий PREPARE не може змінити цю обіцянку навіть після перезапуску.
    s=Stand(base/"07_peer_fence",port,dict(U1=["--rozpytuvaty-cherez","0.7"]))
    with s:
        tx="T-peer-fence"
        prepare=s.rpc("U1",dia="pidhotuvatysia",tx=tx,delta=-200)
        assert prepare["response"]["holos"]=="tak"
        waits(lambda:s.states()["states"]["U1"]["rishennia"].get(tx)=="skasovano")
        state=s.client("stan")
        old=s.terminate("U2");new=s.start("U2")
        late=s.rpc("U2",dia="pidhotuvatysia",tx=tx,delta=150)
        final=s.client("stan")
        assert late["response"]["holos"]=="ni" and final["total"]==3000 and not locked(final) and old!=new
        r=dict(case="07_peer_fence",tx=tx,prepare=prepare,state=state,old_pid=old,new_pid=new,late_prepare=late,final=final)
    return finish(s,r)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,required=True)
    p.add_argument("--core-port",type=int,default=51861)
    p.add_argument("--star-port",type=int,default=51961)
    a=p.parse_args()
    base=a.out.resolve();base.mkdir(exist_ok=False,parents=True)
    report=dict(started=datetime.now().astimezone().isoformat(timespec="seconds"),rows=[])
    def stars():
        out=[]
        for fn in (price,self_abort,no_log,lambda b,p:peer(b,p,True),lambda b,p:peer(b,p,False),fence):
            r=fn(base,a.star_port)
            out.append(r)
            # Подальші прогони не перезаписують уже зібраний результат.
            print(r["case"],"OK",flush=True)
        return out
    with ThreadPoolExecutor(2) as pool:
        c=pool.submit(core,base,a.core_port)
        st=pool.submit(stars)
        for f in as_completed([c,st]):
            r=f.result()
            report["rows"].extend(r if isinstance(r,list) else [r])
            report["rows"].sort(key=lambda x:x["case"])
            dump(base/"pidsumok.json",report)
    print("Усі власні процеси завершено, порти закриті.")
if __name__=="__main__":
    main()