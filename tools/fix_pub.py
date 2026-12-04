#!/usr/bin/env python3
"""Write a corrected copy of FoxTool's FOXTOOL.PUB for PLCComS.

FoxTool 2.0.2 bug (found 2026-11-28): for 12-relay modules (iNELS SA2-012M) the
state bits of relays 9-12 are exported with the same byte as relays 1-4
(e.g. KA_25_9 -> Y B 3099 .0, same as KA_25_1). The module image is 2 bytes, so
relays 9-12 really live at byte+1, bits .0-.3 (those bytes are otherwise unused).
Result before the fix: HA showed the 2.09 valve following 2.07, WC following the
kitchen, blinds 5/6/11/12 mirroring blinds 1/2/7/8, etc.

Fix rule: for every BOOL with an explicit bit that shares (area, byte, bit) with
an earlier line, move it to byte+1 if nothing else uses byte+1. Anything else
that is ambiguous is reported and left alone.

--ttp4-bytes: replace each __TTP4__ time program SETUP (PLCComS cannot parse
the type) with 184 read-only BYTE variables <NAME>_B000.._B183, so the
schedule bytes can be read (GETMEM:<NAME>_B000 184 reads all in one call).

--ttp4-writable (implies --ttp4-bytes): additionally make the parts foxctl may
write PUB_INOUT: the 4 mode temperatures as UINT words <NAME>_T0.._T3 (bytes
0-7, atomic 16-bit writes) and the schedule bytes _B016.._B183. Bytes 0-15
as BYTE and the extra temperatures (8-15) stay read-only.
--only=PREFIX[,PREFIX]: with --ttp4-writable, make only these programs writable
(e.g. --only=Casovy_pr_1_NP_garaz for the first live test); others stay read-only.

Usage: fix_pub.py [--ttp4-bytes|--ttp4-writable [--only=P,..]] IN.PUB OUT.PUB   (prints every change)
"""
import collections
import sys

# Time program SETUP blocks (__TTP4__): StateTH sits 184 bytes after SETUP, so SETUP is 184 bytes.
TTP4_SIZE = 184
SCHED_START = 16  # first schedule byte; 0-7 mode temps, 8-15 extra temps


def main(src: str, dst: str, ttp4_bytes: bool = False, ttp4_writable: bool = False, only=None) -> int:
    ttp4_bytes = ttp4_bytes or ttp4_writable
    if only is not None:
        if not only:
            print("ERROR: --only needs at least one program prefix", file=sys.stderr)
            return 1
        only = {o.upper() + "_SETUP" for o in only}
    found = set()
    text = open(src, encoding="utf-8", newline="").read()
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines()
    parsed = []
    used_bytes = collections.defaultdict(set)  # area -> bytes in use
    for ln in lines:
        p = ln.split()
        parsed.append(p)
        if len(p) >= 5 and p[3].isdigit():
            used_bytes[p[1]].add(int(p[3]))
    seen = {}
    out, changes, skipped = [], 0, 0
    for ln, p in zip(lines, parsed):
        if len(p) >= 6 and p[3].isdigit() and p[4].startswith(".") and p[5] == "BOOL":
            key = (p[1], int(p[3]), p[4])
            if key in seen:
                nb = int(p[3]) + 1
                if nb in used_bytes[p[1]] or (p[1], nb, p[4]) in seen:
                    print(f"SKIP (byte+1 busy): {p[0]} {p[1]} {p[3]} {p[4]}", file=sys.stderr)
                    skipped += 1
                else:
                    print(f"{p[0]}: {p[1]} B {p[3]} {p[4]} -> {p[1]} B {nb} {p[4]}  (was duplicate of {seen[key]})")
                    p = p[:3] + [str(nb)] + p[4:]
                    ln = " " + " ".join(p)
                    seen[(p[1], nb, p[4])] = p[0]
                    changes += 1
            else:
                seen[key] = p[0]
        if ttp4_bytes and len(p) >= 5 and p[4] == "__TTP4__":
            # PLCComS skips __TTP4__ (unknown type). Expose its bytes instead (read-only unless --ttp4-writable).
            base = int(p[3])
            writable = ttp4_writable and (only is None or p[0].upper() in only)
            found.add(p[0].upper())
            for i in range(TTP4_SIZE):
                acc = "PUB_INOUT" if writable and i >= SCHED_START else "PUB_IN"
                out.append(f" {p[0]}_B{i:03d} {p[1]} B {base + i} BYTE {acc}")
            if writable:
                for i in range(4):
                    out.append(f" {p[0]}_T{i} {p[1]} B {base + 2 * i} UINT PUB_INOUT")
                print(f"{p[0]}: writable (schedule bytes 16-183, temps T0-T3)", file=sys.stderr)
            changes += 1
            continue
        out.append(ln)
    if ttp4_bytes and not found:
        print("ERROR: no __TTP4__ time program found (input already converted?)", file=sys.stderr)
        return 1
    if only and only - found:
        print(f"ERROR: --only names not found: {sorted(only - found)}", file=sys.stderr)
        return 1
    open(dst, "w", encoding="utf-8", newline="").write(nl.join(out) + nl)
    print(f"{changes} addresses moved, {skipped} skipped", file=sys.stderr)
    return 0


if __name__ == "__main__":
    only_arg = [a for a in sys.argv[1:] if a.startswith("--only=")]
    flags = {a for a in sys.argv[1:] if a.startswith("--") and not a.startswith("--only=")}
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) != 2 or flags - {"--ttp4-bytes", "--ttp4-writable"} or (only_arg and "--ttp4-writable" not in flags):
        print(__doc__)
        sys.exit(2)
    if len(only_arg) > 1:
        print("give --only once (comma list)")
        sys.exit(2)
    only = [x for x in only_arg[0].split("=", 1)[1].split(",") if x] if only_arg else None
    sys.exit(main(args[0], args[1], "--ttp4-bytes" in flags, "--ttp4-writable" in flags, only))
