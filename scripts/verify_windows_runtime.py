"""Check desktop-user PostgreSQL start/stop using an isolated smoke cluster."""
from __future__ import annotations

import json
import csv
import io
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.bootstrap_db import BIN,RUNTIME


def main():
    smoke=RUNTIME / "restart-smoke"
    smoke.mkdir(exist_ok=True)
    data=smoke / "pgdata"
    data.mkdir(exist_ok=True)
    env={**os.environ,"PGCLIENTENCODING":"UTF8"}
    events=[]
    with (smoke / "process.log").open("a",encoding="utf-8") as log:
        def run(binary,*args):
            begin=time.perf_counter()
            proc=subprocess.run([str(BIN/f"{binary}.exe"),*map(str,args)],stdout=log,stderr=log,env=env,
                                timeout=40,creationflags=subprocess.CREATE_NO_WINDOW)
            events.append({"command":binary,"action":str(args[0]) if args else "","returncode":proc.returncode,
                           "duration_ms":round((time.perf_counter()-begin)*1000,3)})
            if proc.returncode:
                raise RuntimeError(f"{binary} failed: see .runtime/restart-smoke/process.log")
        if not (data/"PG_VERSION").exists():
            run("initdb","-D",data,"-U","smoke_admin","--encoding=UTF8","--locale=C","--auth=trust")
        for i in range(2):
            run("pg_ctl","start","-D",data,"-l",smoke/"postgresql.log","-o","-h 127.0.0.1 -p 15433","-w","-t","30")
            run("pg_ctl","stop","-D",data,"-m","fast","-w","-t","30")
    who=subprocess.run(["whoami"],capture_output=True,text=True).stdout.strip()
    raw_groups=subprocess.run(["whoami","/groups","/fo","csv"],capture_output=True).stdout
    try:
        groups=raw_groups.decode("utf-8")
    except UnicodeDecodeError:
        groups=raw_groups.decode("mbcs")
    report={"passed":all(e["returncode"]==0 for e in events),"account":who,"port":15433,
            "cluster":".runtime/restart-smoke/pgdata","public_cluster_touched":False,
            "events":events,"startup_method":"pg_ctl with ordinary desktop-user process, no Windows service and no UAC admin installer",
            "ascii_junction":str(RUNTIME)}
    group_rows=list(csv.DictReader(io.StringIO(groups)))
    report["token_evidence"]=[row for row in group_rows if row.get("SID")=="S-1-5-32-544" or row.get("SID","").startswith("S-1-16-")]
    (ROOT/"runs/windows-runtime-verification.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
    print(json.dumps(report,indent=2))


if __name__=="__main__":
    main()
