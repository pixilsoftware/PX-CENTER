"""Read-only process sampling from /proc; no command lines are read."""
from dataclasses import dataclass
from pathlib import Path
import os, time

HZ = os.sysconf("SC_CLK_TCK")
PAGE = os.sysconf("SC_PAGE_SIZE")

@dataclass(frozen=True)
class ProcessUse:
    pid: int; name: str; cpu_percent: float; memory_bytes: int

def _sample(proc=Path("/proc")):
    values = {}
    try:
        for entry in proc.iterdir():
            if not entry.name.isdigit(): continue
            try:
                stat = (entry / "stat").read_text(); close = stat.rfind(")"); fields = stat[close + 2:].split()
                values[int(entry.name)] = (stat[stat.find("(") + 1:close], int(fields[11]) + int(fields[12]), int(fields[21]) * PAGE)
            except (OSError, ValueError, IndexError): pass
    except OSError:
        return values
    return values

def top_processes(interval=0.35, sleeper=time.sleep, sampler=None, clock=time.monotonic):
    sampler = sampler or _sample
    first = sampler(); start = clock(); sleeper(interval); elapsed = max(clock()-start, .001); second = sampler()
    rows = [ProcessUse(pid, name, max(0, (ticks-first[pid][1]) / HZ / elapsed * 100), rss) for pid, (name,ticks,rss) in second.items() if pid in first]
    return rows
