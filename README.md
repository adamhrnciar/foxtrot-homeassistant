# Teco Foxtrot to Home Assistant

How I connected the heating, lights and blinds of a family house, run by a Teco Foxtrot PLC from
about 2013, to Home Assistant, and the bug in the vendor's export tool that made Home Assistant
show the wrong heating valves.

This repo holds the write-up and two offline tools. The bridge service itself controls a real
house (doors, gates, alarm coupling), so its code and the house mapping stay private.

## The system

- **PLC:** Teco Foxtrot CP-1000, programmed with FoxTool 2.0.2 (Teco's tool for home
  installations, not Mosaic).
- **Peripherals** on the CIB bus: iNELS relay modules (SA2-012M with 12 relays, SA2-04M),
  wall switches with room thermometers, digital inputs (door contacts).
- **Heating:** ground-water heat pump with underfloor heating in 16 zones. Each zone is one
  room thermometer plus one thermo valve on the manifold, switched by a relay. The PLC runs 10
  weekly time programs with four modes (minimum, setback, normal, comfort).
- About 60 lighting circuits and 14 blinds on the same PLC.

## How the data gets to Home Assistant

```mermaid
flowchart LR
    PLC["Foxtrot CP-1000<br/>+ iNELS modules"] -- "EPSNET" --> COMS["PLCComS<br/>(Teco server, LXC)"]
    COMS -- "text protocol<br/>TCP 5010" --> BR["foxtrot-bridge<br/>(Python)"]
    BR -- "MQTT + discovery" --> MQ["Mosquitto"]
    MQ --> HA["Home Assistant"]
```

- **PLCComS** is Teco's communication server. It talks EPSNET to the PLC and offers a plain text
  protocol on TCP: `GET:<var>`, `SET:<var>,<value>`, and `EN:<var>` to subscribe, after which the
  server pushes `DIFF:<var>,<value>` on every change. It needs the PLC's variable list, a `.pub`
  file. It has no authentication, so it runs in its own container with an nftables rule that
  allows only Home Assistant and the host.
- **foxtrot-bridge** (Python, paho-mqtt) keeps one TCP connection to PLCComS with one request in
  flight, subscribes about 200 variables, and publishes them over MQTT with Home Assistant
  discovery: lights, blinds, temperatures, setpoints and heating modes, one device per room.
  It started read-only. Writes came later, one step at a time, with an allow-list and a list of
  forbidden variable patterns that is checked again before every single `SET`.
- **Variable names** are generated, not typed: a generator reads the `.pub` file and the FoxTool
  project and writes the mapping, so a name is never copied by hand.

## Reading the FoxTool project without FoxTool

The FoxTool project backup (`.piz`) is not a normal ZIP: every byte is XORed with `0x55`. After
that it is a ZIP of INI files in cp1250: hardware modules and IO captions (`project.idmm`),
events, heating time programs (`project.idmtp`) and floor plans.
[`tools/foxproject.py`](tools/foxproject.py) decodes it and prints the modules, heating zones
(thermometer and valve resolved to their captions) and time programs, or diffs two project
versions. It never parses the GSM file, which can hold phone numbers.

## The bug: relays 9 to 12 showed the state of relays 1 to 4

**Symptom.** In Home Assistant one child's room valve always showed the same state as another
room's valve, the WC valve followed the kitchen, and blinds 5, 6, 11 and 12 showed as moving
whenever blinds 1, 2, 7 and 8 moved. Switching them from Home Assistant worked correctly. Only
the displayed states were wrong.

**Finding it.**

1. Writes were right and states were wrong, so the PLC program and wiring were probably fine and
   the problem was in how states were read.
2. I diffed the PLC's own copy of the project (from a FoxTool online sync) against the backup with
   `foxproject.py diff`: identical, and every heating zone had its own thermometer, valve and
   program. So the PLC logic was not mixing zones.
3. That left the `.pub` variable list exported by FoxTool. Its lines look like
   `NAME R B <byte> .<bit> BOOL PUB_INOUT`. On every 12-relay module (SA2-012M), the state bits of
   relays 9 to 12 had the same byte and bit as relays 1 to 4:

   ```
   state_..._KA_25_1_...  R B 3099 .0 BOOL
   state_..._KA_25_9_...  R B 3099 .0 BOOL   <- same address
   ```

4. A 12-relay module needs 2 bytes of state, and the byte after each of these (3074, 3094, 3096,
   3098, 3100, 3102) was not used by anything else in the file. So relays 9 to 12 really live at
   byte + 1, bits .0 to .3. The command bits (`_ON`, `_OFF`, `_TRIG`) had unique addresses, which
   explains why writes were never affected.

**Fix.** [`tools/fix_pub.py`](tools/fix_pub.py) writes a corrected copy of the `.pub`: every BOOL
that shares its exact address with an earlier line moves to byte + 1, but only if nothing else
uses that byte. Anything ambiguous is reported and left alone. On the real file it moved exactly
24 bits (relays 9 to 12 on six modules). After PLCComS was switched to the corrected file, the
first check matched the physics: rooms above their target temperature had their valves closed,
and the WC, below target, had its own valve open.

The PLC program never changed. The fix is only in the variable list that PLCComS reads, so going
back is one line in its config.

## What I learned about the PLC along the way

- **Command bits are one-shot pulses.** `X_ON`, `X_OFF` and `X_TRIG` are bits the PLC clears by
  itself in its next cycle, about 0.1 s later. `SET:X_ON,1` switches on, `X_OFF` off, `X_TRIG`
  toggles. Home Assistant uses `_ON` and `_OFF`, never toggle, so a repeated or delayed command
  cannot invert a light. Relay latency from `SET` to the state bit is about 0.3 s.
- **Blinds are two relays** (up and down). A short wall-switch press turns a relay on for 0.37 s
  (one slat step). A long press latches it and the PLC itself switches it off after 70 s. A
  relay switched on over PLCComS has no such PLC timer, so the bridge times the run itself,
  switches the other direction off first, and stops both if both are ever on.
- **Heating time programs** are a 184-byte block in a type PLCComS cannot parse. `fix_pub.py
  --ttp4-bytes` exposes the block as plain bytes so the schedule can be read, and a later option
  makes only the schedule and mode temperatures writable, one program at a time.

## Tools in this repo

```sh
python3 tools/fix_pub.py FOXTOOL.PUB FOXTOOL_FIXED.PUB      # prints every moved address
python3 tools/fix_pub.py examples/sample.pub /tmp/out.pub   # try it on the synthetic sample
python3 tools/foxproject.py PROJECT.piz summary             # modules, zones, time programs
python3 -I tests/test_fix_pub.py                            # offline tests, stdlib only
```

`examples/sample.pub` is a made-up 12-relay module that reproduces the bug. Both tools are
offline and read-only: they never connect to a PLC.

Tested against FoxTool 2.0.2.702 exports, PLCComS 6.2 and a CP-1000. Other versions may differ.

## License

MIT, see [LICENSE](LICENSE).
