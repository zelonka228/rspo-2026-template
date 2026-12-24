"""Мандельброт: послідовний еталон або координатор брокера; перевірка всіх рядків."""
import argparse
import hashlib
import json
from multiprocessing import Pool
import os
from pathlib import Path
import struct
import sys
import time
import uuid
import zlib

import mandelbrot as m
from ramka import pidkliuchytys, zapyt

ROOT=Path(__file__).resolve().parent
W,H=m.W,m.H


def checksum(rows):
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


def write_png(path, rows):
    # Справжній результат обчислення, не ілюстрація; 8-bit RGB, стандартна бібліотека.
    def chunk(kind, data):
        return struct.pack(">I",len(data))+kind+data+struct.pack(">I",zlib.crc32(kind+data)&0xffffffff)
    raw=bytearray()
    for row in rows:
        raw.append(0)
        for n in row:
            if n>=m.MAX_ITER:
                raw.extend((10,13,25))
            else:
                raw.extend(((n*11)%256,(n*5+30)%256,(n*17+75)%256))
    data=b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">IIBBBBB",W,H,8,2,0,0,0))
    data+=chunk(b"IDAT",zlib.compress(raw,6))+chunk(b"IEND",b"")
    Path(path).write_bytes(data)


def output(args, data, rows=None):
    if args.rezultat:
        Path(args.rezultat).write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    if rows is not None and args.vyvid:
        write_png(args.vyvid,rows)
    print("RESULT "+json.dumps(data,ensure_ascii=False),flush=True)


def sequential(args):
    t=time.perf_counter()
    if args.lokalno:
        with Pool(args.lokalno) as pool:
            rows=pool.map(m.ryadok,range(H),chunksize=args.shmatok)
    else:
        rows=[m.ryadok(y) for y in range(H)]
    sec=time.perf_counter()-t
    data=dict(mode="pool" if args.lokalno else "sequential",seconds=sec,sha256=checksum(rows),
              W=W,H=H,MAX_ITER=m.MAX_ITER,ok=True,workers=args.lokalno or 1)
    if not args.lokalno:
        Path(args.etalon).write_text(json.dumps(data,indent=2)+"\n",encoding="utf8")
    else:
        if Path(args.etalon).exists():
            data["ok"]=data["sha256"]==json.loads(Path(args.etalon).read_text("utf8"))["sha256"]
    print(f"локально: {sec:.3f} с · SHA256 {data['sha256']} · {W}×{H}")
    output(args,data,rows)
    return data["ok"]


def distributed(args):
    ref=json.loads(Path(args.etalon).read_text("utf8"))
    if (ref["W"],ref["H"],ref["MAX_ITER"])!=(W,H,m.MAX_ITER):
        raise ValueError("еталон для іншої задачі")
    blocks={y:min(y+args.shmatok,H) for y in range(0,H,args.shmatok)}
    run=uuid.uuid4().hex
    rows=[None]*H
    stat=dict(mode="broker",run=run,shmatok=args.shmatok,done=0,total=H,duplicates=0,foreign=0,
              reconnected=0,reconnect_wait_s=0.0,resent=0,by_worker={},events=[])
    t=time.perf_counter()
    sock=None
    last=t
    failure=None
    network_seconds=0.0

    def event(kind,**fields):
        row=dict(t_s=round(time.perf_counter()-t,4),event=kind,**fields)
        stat["events"].append(row)
        if kind!="block" or not args.bez_postupu:
            print("EVENT "+json.dumps(row,ensure_ascii=False),flush=True)

    def request(obj):
        r=zapyt(sock,obj)
        if r is None:
            raise ConnectionError("broker disconnected")
        return r

    def connect():
        deadline=time.monotonic()+args.connect_timeout
        while True:
            try:
                return pidkliuchytys(args.port,taimaut=max(3,args.taimaut+2))
            except OSError:
                if time.monotonic()>=deadline:
                    raise
                time.sleep(.15)

    def send_missing():
        nonlocal network_seconds
        begin=time.perf_counter()
        sent=0
        for y0,y1 in blocks.items():
            if rows[y0] is None:
                result=request(dict(dia="poklasty",cherga="zavdannya",
                              dani=dict(zapusk=run,y0=y0,y1=y1)))
                if not result.get("ok"):
                    raise RuntimeError("broker rejected job")
                sent+=1
        network_seconds+=time.perf_counter()-begin
        return sent

    try:
        sock=connect()
        for q in ("zavdannya","rezultaty"):
            request(dict(dia="ochystyty",cherga=q))
        event("start",blocks=len(blocks))
        pending=True
        while stat["done"]<H:
            try:
                if pending:
                    sent=send_missing()
                    if stat["reconnected"]:
                        stat["resent"]+=sent
                    event("sent",blocks=sent)
                    pending=False
                    last=time.perf_counter()
                res=request(dict(dia="vzyaty",cherga="rezultaty",chekaty=1))
                if not res.get("ok"):
                    if time.perf_counter()-last>=args.taimaut:
                        failure="таймаут без нових рядків"
                        break
                    continue
                r=res["dani"]
                if r.get("zapusk")!=run:
                    stat["foreign"]+=1
                else:
                    y0=r["y0"]
                    rd=r["ryadky"]
                    if y0 not in blocks or len(rd)!=blocks[y0]-y0 or any(len(x)!=W for x in rd):
                        raise ValueError("неправильні межі блока")
                    if rows[y0] is not None:
                        if rows[y0:blocks[y0]]!=rd:
                            raise ValueError("дублікати відрізняються")
                        stat["duplicates"]+=1
                    else:
                        rows[y0:blocks[y0]]=rd
                        stat["done"]+=len(rd)
                        who=r["pratsivnyk"]
                        stat["by_worker"][who]=stat["by_worker"].get(who,0)+1
                        event("block",y0=y0,y1=blocks[y0],worker=who,done=stat["done"])
                        last=time.perf_counter()
                # Підтверджуємо результат після його прийняття. На повторі перевіряємо рівність.
                if res.get("treba_pidtverdyty"):
                    request(dict(dia="pidtverdyty",id=res["id"]))
            except (OSError,ConnectionError) as err:
                event("broker_lost",reason=type(err).__name__,done=stat["done"])
                if not args.vidnovlennya:
                    failure="брокер недоступний"
                    break
                if stat["reconnected"]>=3:
                    failure="забагато відновлень"
                    break
                if sock:
                    sock.close()
                started=time.perf_counter()
                sock=connect()
                wait=time.perf_counter()-started
                stat["reconnected"]+=1
                stat["reconnect_wait_s"]+=wait
                event("broker_back",wait_s=round(wait,4),done=stat["done"])
                pending=True
        if sock:
            try:
                stat["broker_status"]=request(dict(dia="stan"))
            except (ConnectionError,OSError):
                pass
    except (ConnectionError,OSError) as e:
        failure=type(e).__name__
    finally:
        if sock:
            sock.close()
    elapsed=time.perf_counter()-t
    missing=sum(x is None for x in rows)
    sha=checksum(rows) if not missing else None
    ok=not missing and sha==ref["sha256"] and failure is None
    stat.update(seconds=elapsed,dispatch_seconds=network_seconds,sha256=sha,expected_sha256=ref["sha256"],
                missing=missing,ok=ok,failure=failure,baseline_s=ref["seconds"],
                speedup=ref["seconds"]/elapsed if ok else None)
    print(f"час через брокер: {elapsed:.3f} с · рядків {stat['done']}/{H} · SHA256 {sha}")
    print("обслужили: "+str(stat["by_worker"]))
    if ok:
        print("✔ результат збігається з послідовним")
    else:
        print(f"❌ бракує рядків: {missing}; причина: {failure or 'не збігається контрольна сума'}")
    output(args,stat,rows if ok else None)
    return ok


def main():
    sys.stdout.reconfigure(line_buffering=True)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--poslidovno",action="store_true")
    p.add_argument("--lokalno",type=int,default=0,help="локальний пул процесів без TCP")
    p.add_argument("--shmatok",type=int,default=10)
    p.add_argument("--port",type=int,default=50030)
    p.add_argument("--taimaut",type=float,default=10)
    p.add_argument("--connect-timeout",type=float,default=15)
    p.add_argument("--vidnovlennya",action="store_true")
    p.add_argument("--bez-postupu",action="store_true")
    p.add_argument("--etalon",default=str(ROOT/"etalon.json"))
    p.add_argument("--vyvid",help="зберегти правильне зображення в PNG")
    p.add_argument("--rezultat",help="зберегти JSON")
    a=p.parse_args()
    if a.shmatok<1 or a.taimaut<=0 or a.lokalno<0:
        p.error("некоректний параметр")
    ok=sequential(a) if a.poslidovno or a.lokalno else distributed(a)
    sys.exit(0 if ok else 2)


if __name__=="__main__":
    main()