#!/usr/bin/env python3
"""Read a FoxTool project backup (.piz) without FoxTool.

Read-only. Decodes the XOR'd ZIP and the cp1250 INI files inside and gives
structured data: hardware modules and their IO captions, heating zones
(thermometer + valve resolved to captions), time programs (mode temperatures
and the weekly schedule).

CLI:
  foxproject.py PROJECT.piz summary          # human readable overview
  foxproject.py PROJECT.piz json             # everything as JSON (for agents)
  foxproject.py PROJECT.piz zones            # heating zone table
  foxproject.py PROJECT.piz programs         # time programs + schedules
  foxproject.py PROJECT.piz io [REGEX]       # IO list, optional caption filter
  foxproject.py PROJECT.piz diff OTHER       # what changed between two projects

PROJECT may also be a folder with the extracted project.* files.

project.idmgsm (GSM config, phone numbers) is never parsed or printed.
"""
from __future__ import annotations

import io
import json
import re
import sys
import zipfile
from dataclasses import dataclass, field, asdict

XOR_KEY = 0x55
LEVELS = {25: "minimum", 50: "utlm", 75: "normal", 100: "komfort"}
DAYS = ["pondelok", "utorok", "streda", "stvrtok", "piatok", "sobota", "nedela"]
SKIP_FILES = {"project.idmgsm"}  # may contain phone numbers


def open_piz(path: str) -> dict[str, bytes]:
    """A .piz file, or a folder of extracted project files (e.g. FoxTool's
    C:\\ProgramData\\FoxTool\\RESTORE\\BACKUP\\project after an online sync)."""
    import os
    if os.path.isdir(path):
        return {n: open(os.path.join(path, n), "rb").read() for n in os.listdir(path)
                if n.startswith("project.") and n not in SKIP_FILES}
    raw = open(path, "rb").read()
    z = zipfile.ZipFile(io.BytesIO(bytes(b ^ XOR_KEY for b in raw)))
    return {n: z.read(n) for n in z.namelist() if n not in SKIP_FILES}


def parse_ini(data: bytes) -> dict[str, dict[str, str]]:
    """FoxTool INI: [Section] then KEY=VALUE. Keys keep case. cp1250."""
    text = data.decode("cp1250", errors="replace")
    out: dict[str, dict[str, str]] = {}
    sec = out.setdefault("", {})
    for line in text.splitlines():
        if line.startswith("[") and line.rstrip().endswith("]"):
            sec = out.setdefault(line.strip()[1:-1], {})
        elif "=" in line:
            k, v = line.split("=", 1)
            sec[k] = v
    return out


def io_id(module: int, za: int, io_: int) -> int:
    """FoxTool IO reference: io << 24 | za << 16 | module index."""
    return (io_ << 24) | (za << 16) | module


def split_io_id(v: int) -> tuple[int, int, int]:
    return v & 0xFFFF, (v >> 16) & 0xFF, (v >> 24) & 0xFF


@dataclass
class IO:
    id: int
    module: int
    za: int
    io: int
    module_caption: str
    za_caption: str
    caption: str
    scada: str = ""


@dataclass
class Zone:
    index: int
    caption: str
    program: str | None
    thermometer: IO | None
    valve: IO | None
    raw_par1: str
    raw_par2: str


@dataclass
class Program:
    index: int
    caption: str
    guid: str
    setup_var: str
    pos: list[int]
    temps: list[float]  # minimum, utlm, normal, komfort, then 4 unused slots
    schedule: list[list[tuple[str, str]]]  # 7 days x [(HH:MM, level)]
    onoff: list[list[str]] = field(default_factory=list)


class Project:
    def __init__(self, path: str):
        self.files = open_piz(path)
        self.mm = parse_ini(self.files["project.idmm"])
        self.tp = parse_ini(self.files.get("project.idmtp", b""))
        self.ios: dict[int, IO] = {}
        self.modules: dict[int, str] = {}
        self._parse_hw()
        self.programs = self._parse_programs()
        self.zones = self._parse_zones()

    def _parse_hw(self) -> None:
        for sec, kv in self.mm.items():
            m = re.fullmatch(r"HardwareHW(\d+)", sec)
            if not m:
                continue
            tag = "HW" + m.group(1)
            head = kv.get(tag, "").split(";")
            if len(head) < 2 or not head[1].lstrip("-").isdigit():
                continue
            mod = int(head[1])
            mcap = kv.get(tag + "_Caption", "")
            self.modules[mod] = mcap
            for k, v in kv.items():
                km = re.fullmatch(rf"{tag}_ZA(\d+)_IO(\d+)_Caption", k)
                if not km:
                    continue
                za, n = int(km.group(1)), int(km.group(2))
                zcap = kv.get(f"{tag}_ZA{za}_Caption", "")
                scada = kv.get(f"{tag}_ZA{za}_IO{n}_SCADA", "")
                i = IO(io_id(mod, za, n), mod, za, n, mcap, zcap, v, scada)
                self.ios[i.id] = i

    def _parse_programs(self) -> dict[str, Program]:
        out: dict[str, Program] = {}
        for sec, kv in self.tp.items():
            m = re.fullmatch(r"TimeProg(\d+)", sec)
            if not m:
                continue
            p = sec
            guid = kv.get(p, "").split(";")[1] if ";" in kv.get(p, "") else ""
            temps = [float(x) for x in kv.get(p + "_WARMS", "").split(";") if x]
            sched = []
            for day in kv.get(p + "_Termo", "").split("|"):
                pts = []
                for pt in day.split(";"):
                    if "," in pt:
                        t, lv = pt.split(",")
                        pts.append((t, LEVELS.get(int(lv), lv)))
                sched.append(pts)
            onoff = [d.split(";") for d in kv.get(p + "_ONOFF", "").split("|") if d]
            setup = kv.get(p + "_SCADA_SETUP", ";").split(";")[1]
            pos = [int(x) for x in kv.get(p + "_POS", "").split(";") if x]
            out[guid] = Program(int(m.group(1)), kv.get(p + "_Caption", ""), guid, setup, pos, temps, sched, onoff)
        return out

    def _parse_zones(self) -> list[Zone]:
        heat = self.mm.get("Heating", {})
        zones = []
        i = 0
        while f"HT{i}" in heat:
            par1 = heat.get(f"HT{i}_PAR1", "").split(";")
            par2 = heat.get(f"HT{i}_PAR2", "").split(";")
            therm = self.ios.get(int(par1[0])) if par1 and par1[0] not in ("", "-1") else None
            valve = self.ios.get(int(par1[2])) if len(par1) > 2 and par1[2] not in ("", "-1") else None
            prog = self.programs.get(par2[1]) if len(par2) > 1 else None
            zones.append(Zone(i, heat.get(f"HT{i}_Caption", ""), prog.caption if prog else None,
                              therm, valve, ";".join(par1), ";".join(par2)))
            i += 1
        return zones


def _io_str(i: IO | None) -> str:
    if i is None:
        return "-"
    return f"{i.module_caption} / {i.caption} (mod {i.module} za{i.za} io{i.io})"


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print(__doc__)
        return 2
    pr = Project(argv[1])
    cmd = argv[2]
    if cmd == "json":
        json.dump({
            "modules": pr.modules,
            "io": [asdict(i) for i in pr.ios.values()],
            "zones": [asdict(z) for z in pr.zones],
            "programs": [asdict(p) for p in pr.programs.values()],
        }, sys.stdout, ensure_ascii=False, indent=1)
    elif cmd == "zones":
        for z in pr.zones:
            print(f"HT{z.index:<2} {z.caption}\n     program:     {z.program}\n"
                  f"     thermometer: {_io_str(z.thermometer)}\n     valve:       {_io_str(z.valve)}")
    elif cmd == "programs":
        for p in sorted(pr.programs.values(), key=lambda p: p.index):
            print(f"TimeProg{p.index} {p.caption}  (SETUP var {p.setup_var}, pos {p.pos})")
            print("  temps min/utlm/norm/komf:", p.temps[:4])
            for d, pts in zip(DAYS, p.schedule):
                print(f"  {d:9}", " ".join(f"{t}={lv}" for t, lv in pts))
    elif cmd == "io":
        rx = re.compile(argv[3], re.I) if len(argv) > 3 else None
        for i in sorted(pr.ios.values(), key=lambda i: (i.module, i.za, i.io)):
            s = _io_str(i)
            if rx is None or rx.search(s):
                print(s)
    elif cmd == "diff":
        other = Project(argv[3])
        n = 0
        for fname, a, b in (("project.idmm", pr.mm, other.mm), ("project.idmtp", pr.tp, other.tp)):
            for s in sorted(set(a) | set(b)):
                if s.startswith("HardwareHW"):  # duplicates [Hardware] lines
                    continue
                for k in sorted(set(a.get(s, {})) | set(b.get(s, {}))):
                    va, vb = a.get(s, {}).get(k), b.get(s, {}).get(k)
                    if va != vb and not re.fullmatch(r"(admin|power|user)\d*", k):
                        print(f"{fname} [{s}] {k}\n  - {va}\n  + {vb}")
                        n += 1
        print(f"{n} differences (idmm + idmtp)")
    elif cmd == "summary":
        print(f"{len(pr.modules)} modules, {len(pr.ios)} IO, {len(pr.zones)} heating zones, {len(pr.programs)} time programs")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
