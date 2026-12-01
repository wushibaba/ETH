# ZHM22 Modbus TCP Implementation Plan

> **For agentic workers:** Follow the tasks in order and verify each checkpoint before continuing. This session uses inline execution.

**Goal:** Make the N32H497 test node and FIELDLINK web client implement the ZHM22 DC-ATS Modbus TCP protocol with configurable connection settings and realistic random telemetry.

**Architecture:** The MCU serves FC03/FC06 on TCP 8081 with the existing board IPv4, configurable Unit ID, sparse register ranges, and bounded random test values. The Python collector selects a ZHM22 profile per device, reads five contiguous register blocks, decodes a canonical profile description, and stores full snapshots. The browser renders profile-defined modules, DC values, alarms, branches, and guarded parameter writes.

**Tech Stack:** C99, N32H49x Keil project, LwIP raw TCP, Python 3 standard library, SQLite, HTML/CSS/JavaScript, `unittest`.

---

## File map

- Modify `vendor/N32H49x_Library/projects/n32h49x_EVAL/examples/ETH/Modbus_TCP/inc/n32eth_cfg.h`: keep IP `192.168.50.10/24`, add `ZHM22_TCP_PORT` and `ZHM22_UNIT_ID` configuration.
- Modify `vendor/N32H49x_Library/projects/n32h49x_EVAL/examples/ETH/Modbus_TCP/inc/modbus_tcp.h` and `vendor/N32H49x_Library/projects/n32h49x_EVAL/examples/ETH/Modbus_TCP/src/modbus_tcp.c`: implement ZHM22 map, FC03/FC06, Unit ID policy and random snapshot generation.
- Modify `vendor/N32H49x_Library/projects/n32h49x_EVAL/examples/ETH/Modbus_TCP/src/main.c` and `vendor/N32H49x_Library/projects/n32h49x_EVAL/examples/ETH/Modbus_TCP/src/n32h49x_it.c`: run sample updates outside SysTick; preserve the current NO_SYS/LwIP loop.
- Create `tools/protocols/zhm22.json`: canonical client-side register blocks, field descriptors, scales, bit labels, write ranges and enum labels.
- Create `tools/zhm22_profile.py`: parse and validate the profile, decode register blocks, and provide FC03 polling layout.
- Modify `tools/web_bridge.py`: profile-aware collection, endpoint persistence, FC06 guard/readback and arbitrary profile snapshot storage/export.
- Modify `index.html`, `app.js`, `fleet.css`, and `fleet-controls.css`: endpoint/profile editor and ZHM22 views.
- Create `tests/test_zhm22_profile.py`, `tests/test_modbus_tcp.py`, and `tools/acceptance_zhm22.py`: decoder/validation tests and live board acceptance client.
- Update `README.md` and `docs/MCU_设计说明.md`: ZHM22 setup, register map, limitations and acceptance evidence.

## Task 1: Canonical ZHM22 profile and decoder

- [x] Define JSON poll blocks as `0x1100/57`, `0x1200/8`, `0x1400/14`, `0x2200/59`, and `0x5000/3`.
- [x] Describe module fields by stride 7 for eight modules, 12 branch fields by stride 4, each scale, units, bit names, and the three writable parameters.
- [x] Implement `decode_zhm22(blocks: dict[int, list[int]]) -> dict` with strict checks for required blocks, exact word counts, unsigned 16-bit values, scaling, named bit extraction, and energy `whole*1000 + remainder/10`.
- [x] Add `unittest` vectors for each block, module 1/8 boundaries, branch 1/12 boundaries, alarm bits, enum values, scaling, and the document example `41,9985 → 41998.5 kWh`.
- [x] Run `python -m unittest discover -s tests -p test_zhm22_profile.py -v`; all profile tests pass.

## Task 2: MCU ZHM22 register server

- [x] Replace the demo-only register table with ZHM22 address lookup, including reserved registers at zero.
- [x] Implement only FC03 and FC06, strict address/value checks, standard exception codes, configured Unit ID filtering and malformed-MBAP session close.
- [x] Preserve transaction ID and MBAP Unit ID; set port 8081 and retain board IP `192.168.50.10/24`.
- [x] Generate a coherent one-second pseudo-random snapshot in the main loop; retain 8 modules, 12 branches, fault bitmaps and writable settings.
- [x] Add `tools/acceptance_zhm22.py` for register blocks, writes/readback, exception codes, Unit ID filtering, wrong endpoint and malformed MBAP checks.
- [x] Compile modified C files with ArmClang, link with Armlink (0 errors), and generate `Objects/MSP_Board_ZHM22.hex`. Keil UV4 itself stalled in the pre-existing hidden IDE process, so the project GUI build did not complete.

## Task 3: Profile-aware collector and history

- [x] Add profile identity with a SQLite migration; set the built-in port to 8081 and persist endpoint settings.
- [x] Poll the five FC03 ranges under the request lock, keep retry/backoff and report the failing address range.
- [x] Decode all blocks and expose `data.zhm22`; do not issue old FC04 reads for ZHM22.
- [x] Store profile snapshots as JSON and flatten ZHM22 values for CSV while preserving legacy rows and event exports.
- [x] Add mock collector/writeback tests; hardware-only frame behavior is covered by the live acceptance client.
- [x] Run `python -m unittest discover -s tests -v`; all 11 tests pass.

## Task 4: ZHM22 dashboard and safe FC06 controls

- [x] Add profile selector and editable host/IP, port and Unit ID; use existing board IP with port 8081 and Unit ID 1 by default.
- [x] Render 8 modules, DC summary, labeled alarm bits, 12 branches and all 3 settings.
- [x] Use the shared JSON profile descriptors and decoded labels/scales.
- [x] Provide only three confirmed FC06 controls for ZHM22, followed by FC03 readback.
- [x] Preserve selected-device scope, diagnostics, history, flattened CSV and per-device snapshots.
- [x] Run `node --check app.js`; verify API history/export and headless page rendering (8 module rows, 12 branch rows, 3 settings, 3 write buttons).

## Task 5: On-board acceptance and iteration

- [x] Rebuild with Keil/ArmClang (0 errors; 307 SDK/compiler warnings). Drag-and-drop was followed by USB descriptor error 43; after a 10-second DAPLink power cycle, Keil at 10 MHz erased but failed programming with `RDDI-DAP Error`. Reduce CMSIS-DAP SWD to 1 MHz; Keil reported `Erase Done. Programming Done. Verify OK.` with exit code 0.
- [x] Run `python tools/acceptance_zhm22.py --host 192.168.50.10 --port 8081 --unit 1`. All five FC03 blocks passed; all three FC06 settings wrote, read back and were restored.
- [x] Verify exception codes 01/02/03, read-only/undefined address behavior, invalid values, wrong Unit ID, malformed MBAP, wrong TCP port and wrong IP. Full acceptance passed.
- [x] Verify hidden webpage HTTP 200 and online real-board API snapshot with 8 modules/12 branches; telemetry changed between reads. Web API wrote 0x5000, confirmed readback and restored 5600.
- [x] Repeat build, flash and acceptance after the SWD rate change. Test firmware produces random data because no ZHM22 device/sensors are attached; this validates protocol integration, not physical ATS measurements.

## Task 6: Documentation and final handoff

- [x] Update `README.md` with protocol map, board defaults, browser settings and test commands.
- [x] Update `docs/MCU_设计说明.md` with ZHM22 operation, generated data, Unit ID behavior and safe write handling.
- [x] Run Python syntax checks, all 11 unit tests, and `node --check app.js`.
- [x] Confirm hidden service reports the board online and reads all three settings after flash; original settings remain 5600/0/0.
- [ ] Leave GitHub push for the separate final Git step; exclude the restricted Nsing SDK and HEX unless redistribution permission is established.
