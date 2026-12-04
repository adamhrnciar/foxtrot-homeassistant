#!/usr/bin/env python3
"""Offline tests for tools/fix_pub.py on a synthetic .pub (stdlib only).

Run: python -I tests/test_fix_pub.py
"""
import contextlib
import io
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
import fix_pub  # noqa: E402

SAMPLE = os.path.join(os.path.dirname(HERE), "examples", "sample.pub")


def parse(path):
    out = {}
    for ln in open(path, encoding="utf-8"):
        p = ln.split()
        if len(p) >= 5 and p[3].isdigit():
            bit = p[4] if p[4].startswith(".") else None
            out[p[0]] = (p[1], int(p[3]), bit)
    return out


def run(src, dst):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return fix_pub.main(src, dst)


class FixPubTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.dst = os.path.join(self.tmp, "fixed.pub")

    def test_relays_9_to_12_move_to_next_byte(self):
        self.assertEqual(run(SAMPLE, self.dst), 0)
        v = parse(self.dst)
        for ch, bit in zip((9, 10, 11, 12), (".0", ".1", ".2", ".3")):
            name = next(k for k in v if f"_KA_25_{ch}_" in k)
            self.assertEqual(v[name], ("R", 3100, bit), name)
        for ch in (1, 2, 3, 4):
            name = next(k for k in v if f"_KA_25_{ch}_" in k)
            self.assertEqual(v[name][1], 3099, name)

    def test_no_shared_bool_address_left(self):
        run(SAMPLE, self.dst)
        seen = set()
        for name, key in parse(self.dst).items():
            if key[2]:
                self.assertNotIn(key, seen, name)
                seen.add(key)

    def test_non_bool_lines_unchanged(self):
        run(SAMPLE, self.dst)
        self.assertEqual(parse(self.dst)["WSB20_C1_01_room_A_TERM"], ("R", 4200, None))

    def test_busy_next_byte_is_skipped_not_moved(self):
        src = os.path.join(self.tmp, "busy.pub")
        with open(SAMPLE, encoding="utf-8") as f:
            text = f.read()
        with open(src, "w", encoding="utf-8") as f:
            f.write(text + " other_var R B 3100 BYTE PUB_IN\n")
        run(src, self.dst)
        v = parse(self.dst)
        name = next(k for k in v if "_KA_25_9_" in k)
        self.assertEqual(v[name][1], 3099)


if __name__ == "__main__":
    unittest.main()
