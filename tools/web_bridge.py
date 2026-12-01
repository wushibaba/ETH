#!/usr/bin/env python3
"""FIELDLINK local fleet dashboard and resilient Modbus TCP collector."""
from __future__ import annotations

import argparse
import csv
import io
import json
import math
import random
import socket
import sqlite3
import struct
import threading
import time
import uuid
from dataclasses import dataclass, field
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from zhm22_profile import POLL_BLOCKS, PROFILE as ZHM22_PROFILE, decode_zhm22, validate_write

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "data" / "fieldlink.db"
DEFAULT_POLL_MS = 2000
READ_TIMEOUT = 1.0
RETRY_DELAYS = (0.2, 0.5)
BACKOFF_SECONDS = (1, 2, 5, 10)
HISTORY_RETENTION_SECONDS = 7 * 24 * 60 * 60
HISTORY_MIN_PERIOD = 5.0
MAX_DEVICES = 32


class ModbusError(Exception):
    pass


class ModbusException(ModbusError):
    pass


def recv_exact(sock: socket.socket, count: int) -> bytes:
    data = bytearray()
    while len(data) < count:
        part = sock.recv(count - len(data))
        if not part:
            raise ModbusError("Modbus TCP peer closed the connection")
        data.extend(part)
    return bytes(data)


def transact(device: "Device", pdu: bytes, timeout: float = READ_TIMEOUT) -> bytes:
    tid = device.next_tid()
    frame = struct.pack(">HHHB", tid, 0, len(pdu) + 1, device.unit) + pdu
    with socket.create_connection((device.host, device.port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(frame)
        header = recv_exact(sock, 7)
        r_tid, proto, length, unit = struct.unpack(">HHHB", header)
        if r_tid != tid or proto != 0 or unit != device.unit or not 2 <= length <= 254:
            raise ModbusError("Modbus TCP MBAP header mismatch")
        response = recv_exact(sock, length - 1)
    if not response or response[0] & 0x80:
        code = response[1] if len(response) > 1 else 0
        raise ModbusException(f"Modbus exception 0x{code:02X}")
    return response


def read_words(device: "Device", function: int, start: int, count: int) -> list[int]:
    response = transact(device, struct.pack(">BHH", function, start, count))
    if len(response) != 2 + count * 2 or response[0] != function or response[1] != count * 2:
        raise ModbusError("Invalid Modbus register response")
    return list(struct.unpack(f">{count}H", response[2:]))


def read_coils(device: "Device", start: int, count: int) -> list[bool]:
    response = transact(device, struct.pack(">BHH", 1, start, count))
    if len(response) < 2 or response[0] != 1 or response[1] != len(response) - 2:
        raise ModbusError("Invalid Modbus coil response")
    bits = int.from_bytes(response[2:], "little")
    return [bool((bits >> i) & 1) for i in range(count)]


@dataclass
class Device:
    id: str
    name: str
    kind: str
    host: str
    port: int = 8081
    unit: int = 1
    created: float = field(default_factory=time.time)
    data: dict = field(default_factory=dict)
    status: str = "connecting"
    last_ok: float | None = None
    last_attempt: float | None = None
    last_error: str = "尚未采集"
    latency_ms: float | None = None
    fail_streak: int = 0
    requests: int = 0
    retries: int = 0
    timeouts: int = 0
    missed_polls: int = 0
    fault: str = "none"
    fault_delay: float = 2.0
    enabled: bool = True
    poll_ms: int | None = None
    mock_writes: dict = field(default_factory=dict)
    phase: float = field(default_factory=time.monotonic)
    tid: int = 0
    lock: threading.RLock = field(default_factory=threading.RLock)
    request_lock: threading.Lock = field(default_factory=threading.Lock)
    stop_event: threading.Event = field(default_factory=threading.Event)
    wake_event: threading.Event = field(default_factory=threading.Event)
    worker: threading.Thread | None = None
    history_at: float = 0.0
    profile: str = "legacy"
    zhm22_settings: dict = field(default_factory=lambda: {0x5000: 5600, 0x5001: 0, 0x5002: 0})

    def next_tid(self) -> int:
        with self.lock:
            self.tid = (self.tid + 1) & 0xFFFF
            return self.tid


class FleetStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        with self.lock:
            self.db.executescript("""
              PRAGMA journal_mode=WAL;
              CREATE TABLE IF NOT EXISTS samples (
                id INTEGER PRIMARY KEY, device_id TEXT NOT NULL, ts REAL NOT NULL,
                temperature REAL, humidity REAL, smoke INTEGER, water INTEGER, door INTEGER,
                mains_voltage REAL, mains_frequency REAL, battery_voltage REAL, battery_percent INTEGER
              );
              CREATE INDEX IF NOT EXISTS idx_samples_device_ts ON samples(device_id, ts);
              CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY, device_id TEXT NOT NULL, ts REAL NOT NULL,
                severity TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL,
                detail TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
                acknowledged INTEGER NOT NULL DEFAULT 0
              );
              CREATE TABLE IF NOT EXISTS device_configs (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,
                host TEXT NOT NULL, port INTEGER NOT NULL, unit INTEGER NOT NULL,
                poll_ms INTEGER, enabled INTEGER NOT NULL DEFAULT 1,
                profile TEXT NOT NULL DEFAULT 'legacy'
              );
              CREATE TABLE IF NOT EXISTS profile_samples (
                id INTEGER PRIMARY KEY, device_id TEXT NOT NULL, profile TEXT NOT NULL,
                ts REAL NOT NULL, data_json TEXT NOT NULL
              );
              CREATE INDEX IF NOT EXISTS idx_profile_samples_device_ts ON profile_samples(device_id, ts);
              CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY, value TEXT NOT NULL
              );
              CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts DESC);
            """)
            columns = {row[1] for row in self.db.execute("PRAGMA table_info(device_configs)")}
            if "profile" not in columns:
                self.db.execute("ALTER TABLE device_configs ADD COLUMN profile TEXT NOT NULL DEFAULT 'legacy'")
            self.db.execute("DELETE FROM samples WHERE ts < ?", (time.time() - HISTORY_RETENTION_SECONDS,))
            self.db.execute("DELETE FROM events WHERE ts < ?", (time.time() - HISTORY_RETENTION_SECONDS,))
            self.db.execute("DELETE FROM profile_samples WHERE ts < ?", (time.time() - HISTORY_RETENTION_SECONDS,))
            self.db.commit()

    def sample(self, device_id: str, data: dict, ts: float) -> None:
        cols = ("temperature", "humidity", "smoke", "water", "door", "mains_voltage", "mains_frequency", "battery_voltage", "battery_percent")
        with self.lock:
            self.db.execute(
                "INSERT INTO samples(device_id,ts," + ",".join(cols) + ") VALUES (" + ",".join("?" for _ in range(2 + len(cols))) + ")",
                (device_id, ts, *(data.get(col) for col in cols)),
            )
            self.db.commit()

    def profile_sample(self, device_id: str, profile: str, data: dict, ts: float) -> None:
        with self.lock:
            self.db.execute("INSERT INTO profile_samples(device_id,profile,ts,data_json) VALUES (?,?,?,?)",
                            (device_id, profile, ts, json.dumps(data, ensure_ascii=False, separators=(",", ":"))))
            self.db.commit()

    def event(self, device_id: str, severity: str, kind: str, title: str, detail: str, active: bool = True) -> None:
        with self.lock:
            self.db.execute(
                "INSERT INTO events(device_id,ts,severity,kind,title,detail,active) VALUES (?,?,?,?,?,?,?)",
                (device_id, time.time(), severity, kind, title, detail, int(active)),
            )
            self.db.commit()

    def recent_events(self, device_id: str | None = None, limit: int = 100) -> list[dict]:
        query = "SELECT id,device_id,ts,severity,kind,title,detail,active,acknowledged FROM events"
        params: tuple = ()
        if device_id:
            query += " WHERE device_id=?"
            params = (device_id,)
        query += " ORDER BY ts DESC LIMIT ?"
        with self.lock:
            rows = self.db.execute(query, (*params, limit)).fetchall()
        names = ("id", "device_id", "ts", "severity", "kind", "title", "detail", "active", "acknowledged")
        return [dict(zip(names, row)) for row in rows]

    def history(self, device_id: str, since: float, until: float) -> list[dict]:
        with self.lock:
            rows = self.db.execute(
                "SELECT ts,temperature,humidity,smoke,water,door,mains_voltage,mains_frequency,battery_voltage,battery_percent FROM samples WHERE device_id=? AND ts BETWEEN ? AND ? ORDER BY ts",
                (device_id, since, until),
            ).fetchall()
        names = ("ts", "temperature", "humidity", "smoke", "water", "door", "mains_voltage", "mains_frequency", "battery_voltage", "battery_percent")
        return [dict(zip(names, row)) for row in rows]

    def profile_history(self, device_id: str, since: float, until: float) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT ts,data_json FROM profile_samples WHERE device_id=? AND ts BETWEEN ? AND ? ORDER BY ts",
                                   (device_id, since, until)).fetchall()
        return [{"ts": row[0], "data": json.loads(row[1])} for row in rows]

    def export_rows(self, kind: str, device_id: str | None, since: float, until: float) -> tuple[list[str], list[tuple]]:
        with self.lock:
            if kind == "events":
                query = "SELECT device_id,ts,severity,kind,title,detail,active,acknowledged FROM events WHERE ts BETWEEN ? AND ?"
                params: tuple = (since, until)
                if device_id:
                    query += " AND device_id=?"
                    params += (device_id,)
                query += " ORDER BY ts"
                rows = self.db.execute(query, params).fetchall()
                return ["device_id", "timestamp", "severity", "kind", "title", "detail", "active", "acknowledged"], rows
            query = "SELECT device_id,ts,temperature,humidity,smoke,water,door,mains_voltage,mains_frequency,battery_voltage,battery_percent FROM samples WHERE ts BETWEEN ? AND ?"
            params = (since, until)
            if device_id:
                query += " AND device_id=?"
                params += (device_id,)
            query += " ORDER BY ts"
            rows = self.db.execute(query, params).fetchall()
            profiles = self.db.execute("SELECT device_id,ts,profile,data_json FROM profile_samples WHERE ts BETWEEN ? AND ?" + (" AND device_id=?" if device_id else "") + " ORDER BY ts", (since, until, device_id) if device_id else (since, until)).fetchall()
        legacy_names = ("temperature_c", "humidity_pct", "smoke", "water", "door_open", "mains_voltage_v", "mains_frequency_hz_x10", "battery_voltage_v", "battery_percent")
        combined = []
        for row in rows:
            combined.append((row[0], row[1], "legacy", dict(zip(legacy_names, row[2:]))))
        for row in profiles:
            data = json.loads(row[3]).get("zhm22", {})
            flat: dict[str, object] = {}
            for module in data.get("modules", []):
                prefix = f"module_{module['number']}"
                for item in module.get("fields", []):
                    flat[f"{prefix}_{item['key']}"] = item.get("value")
                for key, value in module.get("status", {}).items():
                    flat[f"{prefix}_status_{key}"] = value
            for key, alarm in data.get("alarms", {}).items():
                if "raw" in alarm:
                    flat[f"alarm_{key}_raw"] = alarm["raw"]
                if "active" in alarm:
                    flat[f"alarm_{key}_active"] = alarm["active"]
                for bit in alarm.get("bits", []):
                    flat[f"alarm_{key}_bit_{bit['bit']}"] = int(bit["active"])
                for index, value in enumerate(alarm.get("raw_values", [])):
                    flat[f"alarm_{key}_{index}"] = value
            for key, item in data.get("dc", {}).items():
                flat[f"dc_{key}"] = item.get("value")
                if "high_raw" in item:
                    flat[f"dc_{key}_high_raw"] = item["high_raw"]
                    flat[f"dc_{key}_low_raw"] = item["low_raw"]
            for branch in data.get("branches", []):
                for item in branch.get("fields", []):
                    flat[f"branch_{branch['number']}_{item['key']}"] = item.get("value")
                    if "high_raw" in item:
                        flat[f"branch_{branch['number']}_{item['key']}_high_raw"] = item["high_raw"]
                        flat[f"branch_{branch['number']}_{item['key']}_low_raw"] = item["low_raw"]
            for setting in data.get("settings", []):
                flat[f"setting_{setting['key']}"] = setting.get("raw")
            combined.append((row[0], row[1], row[2], flat))
        combined.sort(key=lambda row: row[1])
        columns = sorted({key for row in combined for key in row[3]})
        headers = ["device_id", "timestamp", "profile", *columns]
        output = [(device, ts, profile, *(values.get(key) for key in columns)) for device, ts, profile, values in combined]
        return headers, output

    def acknowledge(self, device_id: str | None = None) -> int:
        with self.lock:
            if device_id:
                cursor = self.db.execute("UPDATE events SET acknowledged=1 WHERE device_id=? AND active=1 AND acknowledged=0", (device_id,))
            else:
                cursor = self.db.execute("UPDATE events SET acknowledged=1 WHERE active=1 AND acknowledged=0")
            self.db.commit()
            return cursor.rowcount

    def prune(self, cutoff: float) -> None:
        with self.lock:
            self.db.execute("DELETE FROM samples WHERE ts < ?", (cutoff,))
            self.db.execute("DELETE FROM events WHERE ts < ?", (cutoff,))
            self.db.commit()

    def device_configs(self) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT id,name,kind,host,port,unit,poll_ms,enabled,profile FROM device_configs ORDER BY id").fetchall()
        keys = ("id", "name", "kind", "host", "port", "unit", "poll_ms", "enabled", "profile")
        return [dict(zip(keys, row)) for row in rows]

    def save_device(self, device: Device) -> None:
        with device.lock, self.lock:
            self.db.execute("""INSERT INTO device_configs(id,name,kind,host,port,unit,poll_ms,enabled,profile)
                VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,
                kind=excluded.kind,host=excluded.host,port=excluded.port,unit=excluded.unit,
                poll_ms=excluded.poll_ms,enabled=excluded.enabled,profile=excluded.profile""",
                (device.id, device.name, device.kind, device.host, device.port, device.unit, device.poll_ms, int(device.enabled), device.profile))
            self.db.commit()

    def delete_device(self, device_id: str) -> None:
        with self.lock:
            self.db.execute("DELETE FROM device_configs WHERE id=?", (device_id,))
            self.db.commit()

    def get_setting(self, key: str) -> str | None:
        with self.lock:
            row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set_setting(self, key: str, value: str) -> None:
        with self.lock:
            self.db.execute("INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
            self.db.commit()

    def resolve_alarm(self, device_id: str, kind: str) -> None:
        with self.lock:
            self.db.execute("UPDATE events SET active=0 WHERE device_id=? AND kind=? AND active=1", (device_id, kind))
            self.db.commit()


class Fleet:
    def __init__(self, device_host: str, port: int, unit: int, mock: bool, poll_ms: int):
        self.lock = threading.RLock()
        self.store = FleetStore(DB_PATH)
        self.last_prune = time.monotonic()
        saved_poll = self.store.get_setting("poll_ms")
        self.poll_ms = int(saved_poll) if saved_poll and int(saved_poll) in (500, 1000, 2000, 5000, 10000) else poll_ms
        self.thresholds = {"temperature": 35.0, "humidity": 85.0, "battery_voltage": 24.0}
        saved_thresholds = self.store.get_setting("thresholds")
        if saved_thresholds:
            try:
                candidate = json.loads(saved_thresholds)
                if 0 < float(candidate["temperature"]) <= 100 and 0 < float(candidate["humidity"]) <= 100 and 0 < float(candidate["battery_voltage"]) <= 60:
                    self.thresholds = {key: float(candidate[key]) for key in self.thresholds}
            except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                pass
        self.stopping = threading.Event()
        self.devices: dict[str, Device] = {}
        saved_endpoint = self.store.get_setting("msp_endpoint")
        board_profile = "zhm22"
        if saved_endpoint:
            try:
                endpoint = json.loads(saved_endpoint)
                device_host, port, unit = endpoint["host"], int(endpoint["port"]), int(endpoint["unit"])
                board_profile = endpoint.get("profile", "zhm22")
            except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                pass
        self.add_device("msp-board", "MSP Board 01", "real", device_host, port, unit, start=False, profile=board_profile)
        presets = [
            ("ups-sim-01", "UPS-SIM-01", 0.0),
            ("ac-sim-01", "AC-SIM-01", 1.8),
            ("env-sim-01", "ENV-SIM-01", 3.2),
        ]
        for dev_id, name, phase in presets:
            d = self.add_device(dev_id, name, "simulated", "", 8081, 1, start=False, profile="zhm22")
            d.phase -= phase
        for config in self.store.device_configs():
            if config["id"] in self.devices:
                continue
            if config["kind"] == "real" and any(d.kind == "real" and (d.host, d.port, d.unit) == (config["host"], config["port"], config["unit"]) for d in self.devices.values()):
                continue
            device = self.add_device(config["id"], config["name"], config["kind"], config["host"], config["port"], config["unit"], start=False)
            device.poll_ms = config["poll_ms"]
            device.enabled = bool(config["enabled"])
            device.profile = config.get("profile", "legacy")
        self.start_all()

    def add_device(self, dev_id: str, name: str, kind: str, host: str, port: int, unit: int, start: bool = True, profile: str = "legacy") -> Device:
        if kind not in ("real", "simulated"):
            raise ValueError("设备类型必须是 real 或 simulated")
        if not name.strip() or len(name) > 48:
            raise ValueError("设备名称不能为空且不超过 48 个字符")
        if kind == "real":
            if not host or len(host) > 253 or any(c in host for c in "/\\\r\n"):
                raise ValueError("真实设备需要有效的主机地址")
            if not 1 <= int(port) <= 65535 or not 1 <= int(unit) <= 247:
                raise ValueError("端口或 Unit ID 超出范围")
        if profile not in ("legacy", "zhm22"):
            raise ValueError("未知 Modbus 协议配置")
        with self.lock:
            if len(self.devices) >= MAX_DEVICES:
                raise ValueError(f"本机采集器最多管理 {MAX_DEVICES} 台设备")
            if dev_id in self.devices:
                raise ValueError("设备 ID 已存在")
            if kind == "real" and any(d.kind == "real" and (d.host, d.port, d.unit) == (host.strip(), int(port), int(unit)) for d in self.devices.values()):
                raise ValueError("该真实设备地址已在采集，避免同一 MCU 被重复轮询")
            device = Device(dev_id, name.strip(), kind, host.strip(), int(port), int(unit))
            device.profile = profile
            self.devices[dev_id] = device
            if start and not self.stopping.is_set():
                self.store.save_device(device)
                self.start_device(device)
            return device

    def start_device(self, device: Device) -> None:
        device.stop_event.clear()
        device.worker = threading.Thread(target=self.poll_loop, args=(device,), daemon=True, name=f"poll-{device.id}")
        device.worker.start()

    def start_all(self) -> None:
        for device in list(self.devices.values()):
            self.start_device(device)

    def stop(self) -> None:
        self.stopping.set()
        for device in self.devices.values():
            device.stop_event.set()
            device.wake_event.set()
        for device in self.devices.values():
            if device.worker:
                device.worker.join(timeout=2)
        self.store.db.close()

    def get(self, device_id: str) -> Device:
        with self.lock:
            device = self.devices.get(device_id)
        if device is None:
            raise KeyError("设备不存在")
        return device

    def set_poll_ms(self, interval: int) -> None:
        if interval not in (500, 1000, 2000, 5000, 10000):
            raise ValueError("查询周期仅支持 0.5、1、2、5、10 秒")
        with self.lock:
            self.poll_ms = interval
            devices = list(self.devices.values())
        self.store.set_setting("poll_ms", str(interval))
        for device in devices:
            device.wake_event.set()

    def configure_device(self, device: Device, interval: int | None = None, enabled: bool | None = None) -> None:
        if interval is not None and interval not in (0, 500, 1000, 2000, 5000, 10000):
            raise ValueError("查询周期仅支持继承全局、0.5、1、2、5、10 秒")
        with device.lock:
            if interval is not None:
                device.poll_ms = None if interval == 0 else interval
            if enabled is not None:
                device.enabled = bool(enabled)
                device.status = "connecting" if enabled else "paused"
                device.last_error = "正在恢复采集" if enabled else "已暂停此设备采集"
            device.wake_event.set()
        if device.id not in ("msp-board", "ups-sim-01", "ac-sim-01", "env-sim-01"):
            self.store.save_device(device)

    def remove_device(self, device_id: str) -> None:
        if device_id in ("msp-board", "ups-sim-01", "ac-sim-01", "env-sim-01"):
            raise ValueError("内置设备不可删除")
        with self.lock:
            device = self.devices.pop(device_id, None)
        if device is None:
            raise KeyError("设备不存在")
        device.stop_event.set()
        device.wake_event.set()
        if device.worker:
            device.worker.join(timeout=2)
        self.store.delete_device(device_id)

    def snapshot(self, device: Device) -> dict:
        with device.lock:
            data = dict(device.data) if device.data else None
            return {
                "id": device.id, "name": device.name, "kind": device.kind,
                "host": device.host, "port": device.port, "unit": device.unit,
                "status": device.status, "data": data,
                "last_ok": device.last_ok, "last_attempt": device.last_attempt,
                "last_error": device.last_error, "latency_ms": device.latency_ms,
                "fail_streak": device.fail_streak, "requests": device.requests,
                "retries": device.retries, "timeouts": device.timeouts,
                "missed_polls": device.missed_polls, "fault": device.fault,
                "enabled": device.enabled, "poll_ms": device.poll_ms,
                "profile": device.profile,
            }

    def fleet_snapshot(self) -> dict:
        with self.lock:
            devices = list(self.devices.values())
            poll_ms = self.poll_ms
        snaps = [self.snapshot(d) for d in devices]
        counts = {status: sum(1 for d in snaps if d["status"] == status) for status in ("online", "degraded", "offline", "connecting", "paused")}
        active_alarms = sum(1 for d in snaps if d["data"] and self.has_alarm(d["data"]))
        events = self.store.recent_events(limit=60)
        return {"ok": True, "devices": snaps, "counts": counts, "active_alarm_devices": active_alarms,
                "poll_ms": poll_ms, "events": events, "history_days": 7, "thresholds": dict(self.thresholds)}

    def has_alarm(self, data: dict) -> bool:
        if data.get("profile") == "zhm22":
            return bool(data.get("zhm22", {}).get("active_alarm_count", 0))
        return bool(data.get("smoke") or data.get("water") or data.get("door")
                    or float(data.get("temperature", 0)) > self.thresholds["temperature"]
                    or float(data.get("humidity", 0)) > self.thresholds["humidity"]
                    or float(data.get("battery_voltage", 99)) < self.thresholds["battery_voltage"])

    def poll_loop(self, device: Device) -> None:
        while not self.stopping.is_set() and not device.stop_event.is_set():
            if not device.enabled:
                with device.lock:
                    device.status = "paused"
                    device.last_error = "已暂停此设备采集"
                self.wait_device(device, 0.2)
                continue
            started = time.monotonic()
            device.last_attempt = time.time()
            if not device.request_lock.acquire(timeout=0.05):
                with device.lock:
                    device.missed_polls += 1
                    device.last_error = "采集通道忙，合并跳过本次轮询"
                self.wait_device(device, 0.1)
                continue
            try:
                data = None
                last_exc: Exception | None = None
                for attempt, delay in enumerate((0.0, *RETRY_DELAYS)):
                    if delay:
                        with device.lock:
                            device.retries += 1
                        if device.stop_event.wait(delay):
                            break
                    try:
                        with device.lock:
                            device.requests += 1
                        data = self.collect(device)
                        last_exc = None
                        break
                    except (OSError, ModbusError, TimeoutError, ValueError) as exc:
                        last_exc = exc
                        if isinstance(exc, TimeoutError) or "timed out" in str(exc).lower():
                            with device.lock:
                                device.timeouts += 1
                if data is None:
                    raise last_exc or ModbusError("采集已取消")
                elapsed = (time.monotonic() - started) * 1000
                self.record_success(device, data, elapsed)
                interval = device.poll_ms or self.poll_ms
                wait = max(0.02, interval / 1000 - (time.monotonic() - started))
            except (OSError, ModbusError, TimeoutError, ValueError) as exc:
                if device.enabled:
                    wait = self.record_failure(device, exc)
                else:
                    with device.lock:
                        device.status = "paused"
                        device.last_error = "已暂停此设备采集"
                    wait = 0.02
            finally:
                device.request_lock.release()
            self.wait_device(device, wait)

    def wait_device(self, device: Device, seconds: float) -> None:
        if device.stop_event.is_set():
            return
        device.wake_event.wait(max(0.02, seconds))
        device.wake_event.clear()

    def collect(self, device: Device) -> dict:
        if device.kind == "simulated":
            if device.profile == "zhm22":
                return self.simulated_zhm22(device)
            return self.simulated_sample(device)
        if device.fault != "none":
            raise ModbusError("实板不支持模拟故障注入")
        if device.profile == "zhm22":
            blocks = {}
            for start, count in POLL_BLOCKS:
                try:
                    blocks[start] = read_words(device, 3, start, count)
                except (OSError, ModbusError, TimeoutError) as exc:
                    raise ModbusError(f"FC03 0x{start:04X}/{count} 读取失败：{exc}") from exc
            return {"profile": "zhm22", "source": "device", "zhm22": decode_zhm22(blocks)}
        regs = read_words(device, 4, 0, 9)
        coils = read_coils(device, 0, 4)
        return {
            "temperature": round(regs[0] / 10, 1), "humidity": round(regs[1] / 10, 1),
            "smoke": regs[2], "water": regs[3], "door": regs[4],
            "mains_voltage": round(regs[5] / 10, 1), "mains_frequency": regs[6],
            "battery_voltage": round(regs[7] / 10, 1), "battery_percent": regs[8],
            "alarm_ack": int(coils[0]), "source": "device",
        }

    def simulated_zhm22(self, device: Device) -> dict:
        if device.fault == "offline":
            raise ConnectionError("模拟设备已断网")
        if device.fault == "timeout":
            if device.stop_event.wait(READ_TIMEOUT + .2):
                raise ModbusError("采集器正在关闭")
            raise TimeoutError("模拟响应超时")
        if device.fault == "delay" and device.stop_event.wait(device.fault_delay):
            raise ModbusError("采集器正在关闭")
        now = time.monotonic() - device.phase
        settings = device.zhm22_settings
        bus = random.randint(5400, 5940)
        blocks = {
            0x1100: [8] + [v for _ in range(8) for v in (bus, random.randint(10, 180), 2200, 2200, random.randint(220, 450), random.randint(220, 450), random.randint(240, 480))],
            0x1200: [4 | (2 if random.random() < .01 else 0) for _ in range(8)],
            0x1400: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
            0x2200: [int(now / 30) % 2, bus, random.randint(100, 850), 2200, 2200, 150, 12, 900, 500, 0, int(now * 2) % 10000] + [v for _ in range(12) for v in (random.randint(5, 100), random.randint(2, 60), 0, random.randint(0, 9999))],
            0x5000: [settings[0x5000], settings[0x5001], settings[0x5002]],
        }
        return {"profile": "zhm22", "source": "simulated", "zhm22": decode_zhm22(blocks)}

    def simulated_sample(self, device: Device, honor_fault: bool = True) -> dict:
        if honor_fault and device.fault == "offline":
            raise ConnectionError("模拟设备已断网")
        if honor_fault and device.fault == "timeout":
            if device.stop_event.wait(READ_TIMEOUT + 0.2):
                raise ModbusError("采集器正在关闭")
            raise TimeoutError("模拟响应超时（已丢弃响应）")
        if honor_fault and device.fault == "delay":
            if device.stop_event.wait(device.fault_delay):
                raise ModbusError("采集器正在关闭")
        t = time.monotonic() - device.phase
        data = {
            "temperature": round(24.6 + math.sin(t / 7) * 1.1, 1),
            "humidity": round(56 + math.cos(t / 10) * 4, 1),
            "smoke": int((t % 65) > 59), "water": int((t % 95) > 91), "door": int((t % 127) > 120),
            "mains_voltage": round(220 + math.sin(t / 13) * 2, 1), "mains_frequency": 500,
            "battery_voltage": round(27.2 + math.sin(t / 17) * 0.4, 1),
            "battery_percent": max(0, min(100, int(86 + math.sin(t / 30) * 4))),
            "alarm_ack": 0, "source": "simulated",
        }
        for address, value in device.mock_writes.items():
            if address == 0: data["alarm_ack"] = int(bool(value))
            elif address == 1: data["temperature"] = round(value / 10, 1)
            elif address == 2: data["humidity"] = round(value / 10, 1)
            elif address == 3: data["smoke"] = int(bool(value))
            elif address == 4: data["water"] = int(bool(value))
            elif address == 5: data["door"] = int(bool(value))
        return data

    def record_success(self, device: Device, data: dict, latency_ms: float) -> None:
        now = time.time()
        with device.lock:
            previous_status = device.status
            device.data = data
            device.last_ok = now
            device.latency_ms = round(latency_ms, 1)
            device.fail_streak = 0
            device.status = "online" if device.enabled else "paused"
            device.last_error = "" if device.enabled else "已暂停此设备采集"
        if device.enabled and previous_status != "online":
            self.store.event(device.id, "info", "online", f"{device.name} 已在线", "采集通信恢复", False)
        self.update_alarms(device, data)
        if now - device.history_at >= HISTORY_MIN_PERIOD:
            if device.profile == "zhm22":
                self.store.profile_sample(device.id, device.profile, data, now)
            else:
                self.store.sample(device.id, data, now)
            with device.lock:
                device.history_at = now
        if time.monotonic() - self.last_prune >= 3600:
            self.store.prune(now - HISTORY_RETENTION_SECONDS)
            self.last_prune = time.monotonic()

    def record_failure(self, device: Device, exc: Exception) -> float:
        now = time.time()
        with device.lock:
            previous_status = device.status
            device.fail_streak += 1
            device.last_error = str(exc)[:200]
            device.status = "offline" if device.fail_streak >= 3 else "degraded"
            status = device.status
            streak = device.fail_streak
        if status != previous_status:
            title = f"{device.name} {'离线' if status == 'offline' else '通信降级'}"
            self.store.event(device.id, "critical" if status == "offline" else "warning", status, title, f"连续失败 {streak} 次：{str(exc)[:120]}", status != "online")
        index = min(max(streak - 1, 0), len(BACKOFF_SECONDS) - 1)
        return float(BACKOFF_SECONDS[index])

    def update_alarms(self, device: Device, data: dict) -> None:
        if data.get("profile") == "zhm22":
            current = {}
            for key, alarm in data.get("zhm22", {}).get("alarms", {}).items():
                if alarm.get("active"):
                    current[key] = alarm.get("name", key)
                for bit in alarm.get("active_bits", []):
                    current[f"{key}.{bit['bit']}"] = f"{alarm.get('name', key)} · {bit['name']}"
            previous = getattr(device, "alarm_states", {})
            for key in set(previous) | set(current):
                was, active = key in previous, key in current
                if was != active:
                    title = current[key] if active else previous[key]
                    if not active:
                        self.store.resolve_alarm(device.id, f"zhm22_{key}")
                    self.store.event(device.id, "critical" if active else "info", f"zhm22_{key}",
                                     title + ("触发" if active else "恢复"), "ZHM22 故障位变化", active)
            device.alarm_states = current
            return
        checks = [
            ("smoke", bool(data.get("smoke")), "critical", "烟雾告警", f"烟雾状态={data.get('smoke')}"),
            ("water", bool(data.get("water")), "critical", "漏水告警", f"水浸状态={data.get('water')}"),
            ("door", bool(data.get("door")), "warning", "机房门打开", f"门磁状态={data.get('door')}"),
            ("temperature", float(data.get("temperature", 0)) > self.thresholds["temperature"], "warning", "环境温度超限", f"温度 {data.get('temperature')}°C（阈值 {self.thresholds['temperature']}°C）"),
            ("humidity", float(data.get("humidity", 0)) > self.thresholds["humidity"], "warning", "环境湿度超限", f"湿度 {data.get('humidity')}%RH（阈值 {self.thresholds['humidity']}%RH）"),
            ("battery", float(data.get("battery_voltage", 99)) < self.thresholds["battery_voltage"], "critical", "后备电池电压低", f"电池 {data.get('battery_voltage')}V（阈值 {self.thresholds['battery_voltage']}V）"),
        ]
        old = getattr(device, "alarm_states", {})
        new = dict(old)
        for key, active, severity, title, detail in checks:
            was = bool(old.get(key, False))
            new[key] = active
            if active != was:
                if not active:
                    self.store.resolve_alarm(device.id, f"alarm_{key}")
                self.store.event(device.id, severity if active else "info", f"alarm_{key}", title + ("触发" if active else "恢复"), detail, active)
        device.alarm_states = new

    def set_fault(self, device: Device, fault: str, delay: float = 2.0) -> None:
        if device.kind != "simulated":
            raise ValueError("故障注入仅适用于模拟设备")
        if fault not in ("none", "offline", "delay", "timeout"):
            raise ValueError("故障类型无效")
        if not 0.1 <= delay <= 10:
            raise ValueError("延迟必须在 0.1–10 秒之间")
        with device.lock:
            before = device.fault
            device.fault = fault
            device.fault_delay = delay
            device.wake_event.set()
        if before != fault:
            self.store.event(device.id, "warning" if fault != "none" else "info", "fault_injection", f"{device.name} 故障注入{'开启' if fault != 'none' else '关闭'}", fault, False)

    def write(self, device: Device, address: int, values: list[int], multiple: bool) -> dict:
        if not device.enabled:
            raise ValueError("该设备采集已暂停，请先恢复设备")
        if device.profile == "zhm22":
            if multiple or len(values) != 1:
                raise ValueError("ZHM22 协议仅定义 FC06 单寄存器写入")
            validate_write(address, values[0])
        elif not 0 <= address or address + len(values) > 6:
            raise ValueError("可写保持寄存器范围为 0–5")
        if not values or len(values) > 123 or (device.profile != "zhm22" and address + len(values) > 6):
            raise ValueError("可写保持寄存器范围为 0–5")
        if any(value < 0 or value > 65535 for value in values):
            raise ValueError("寄存器值必须为 0–65535")
        if not device.request_lock.acquire(timeout=1.0):
            raise TimeoutError("采集通道繁忙，请稍后重试")
        try:
            telemetry_refreshed = False
            if device.kind == "simulated":
                if device.fault == "offline":
                    raise ConnectionError("模拟设备已离线，不能写入")
                write_started = time.monotonic()
                if device.fault == "delay" and device.stop_event.wait(device.fault_delay):
                    raise ModbusError("采集器正在关闭")
                if device.fault == "timeout" and device.stop_event.wait(READ_TIMEOUT + 0.2):
                    raise ModbusError("采集器正在关闭")
                with device.lock:
                    for offset, value in enumerate(values):
                        if device.profile == "zhm22":
                            device.zhm22_settings[address + offset] = value
                        else:
                            device.mock_writes[address + offset] = value
                data = self.simulated_sample(device, honor_fault=False)
                if device.fault == "timeout":
                    # Model an applied write whose response was lost; the simulator's register image is the readback.
                    with device.lock:
                        device.data = data
                        device.latency_ms = round((time.monotonic() - write_started) * 1000, 1)
                    self.update_alarms(device, data)
                    if time.time() - device.history_at >= HISTORY_MIN_PERIOD:
                        self.store.sample(device.id, data, time.time())
                        with device.lock:
                            device.history_at = time.time()
                else:
                    self.record_success(device, data, (time.monotonic() - write_started) * 1000)
                telemetry_refreshed = True
                confirmed = True
            else:
                if device.profile == "zhm22":
                    pdu = struct.pack(">BHH", 6, address, values[0])
                    expected = pdu
                elif multiple:
                    pdu = struct.pack(">BHHB", 16, address, len(values), len(values) * 2) + struct.pack(f">{len(values)}H", *values)
                    expected = struct.pack(">BHH", 16, address, len(values))
                else:
                    pdu = struct.pack(">BHH", 6, address, values[0])
                    expected = pdu
                try:
                    response = transact(device, pdu, timeout=1.5)
                    if response != expected:
                        raise ModbusError("写入响应回显不匹配")
                    confirmed = (read_words(device, 3, address, len(values)) == values) if device.profile == "zhm22" else True
                    if not confirmed:
                        raise ModbusError("FC06 响应成功但寄存器回读值不一致")
                except ModbusException:
                    raise
                except (OSError, ModbusError, TimeoutError):
                    # A lost response is ambiguous. Read back before deciding whether to retry.
                    readback = read_words(device, 3, address, len(values))
                    if readback == values:
                        confirmed = True
                    else:
                        # These register assignments are idempotent; resend once only after readback.
                        response = transact(device, pdu, timeout=1.5)
                        if response != expected:
                            raise ModbusError("重发后的写入响应回显不匹配")
                        confirmed = read_words(device, 3, address, len(values)) == values
                refresh_started = time.monotonic()
                try:
                    data = self.collect(device)
                    self.record_success(device, data, (time.monotonic() - refresh_started) * 1000)
                    telemetry_refreshed = True
                except (OSError, ModbusError, TimeoutError, ValueError) as exc:
                    self.record_failure(device, exc)
            if not confirmed:
                raise ModbusError("写入状态不确定：回读与目标值不一致")
            self.store.event(device.id, "info", "register_write", f"{device.name} 寄存器写入", f"FC{16 if multiple else 6} 地址 0x{address:04X}：{','.join(map(str, values))}", False)
            return {"ok": True, "device_id": device.id, "address": address, "values": values, "confirmed": True, "telemetry_refreshed": telemetry_refreshed}
        finally:
            device.request_lock.release()


FLEET: Fleet | None = None


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def log_message(self, fmt, *args):
        print(f"[{self.log_date_time_string()}] {fmt % args}", flush=True)

    def respond(self, status: int, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def body_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length < 0 or length > 65536:
            raise ValueError("请求体过大")
        value = json.loads(self.rfile.read(length) or b"{}")
        if not isinstance(value, dict):
            raise ValueError("JSON 请求体必须是对象")
        return value

    def do_GET(self):
        assert FLEET is not None
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/api/health":
            snap = FLEET.fleet_snapshot()
            real_online = any(d["kind"] == "real" and d["status"] == "online" for d in snap["devices"])
            return self.respond(200, {"ok": True, "connected": real_online, "online_devices": snap["counts"]["online"], "devices": len(snap["devices"]), "poll_ms": snap["poll_ms"]})
        if path == "/api/fleet":
            return self.respond(200, FLEET.fleet_snapshot())
        if path == "/api/telemetry":
            device = FLEET.get("msp-board")
            snap = FLEET.snapshot(device)
            return self.respond(200, {"ok": snap["data"] is not None, "connected": snap["status"] == "online", "data": snap["data"], "host": snap["host"], "mock": False, "device": snap})
        if path.startswith("/api/device/") and path.endswith("/history"):
            device_id = path.split("/")[3]
            device = FLEET.get(device_id)
            query = parse_qs(parsed.query)
            until = float(query.get("to", [time.time()])[0])
            since = float(query.get("from", [until - 3600])[0])
            if until - since > HISTORY_RETENTION_SECONDS or since > until:
                raise ValueError("历史查询范围最多 7 天")
            samples = FLEET.store.profile_history(device_id, since, until) if device.profile == "zhm22" else FLEET.store.history(device_id, since, until)
            return self.respond(200, {"ok": True, "device_id": device_id, "profile": device.profile, "samples": samples})
        if path == "/api/export.csv":
            query = parse_qs(parsed.query)
            kind = query.get("kind", ["telemetry"])[0]
            if kind not in ("telemetry", "events"):
                raise ValueError("导出类型必须为 telemetry 或 events")
            device_id = query.get("device", [""])[0] or None
            if device_id:
                FLEET.get(device_id)
            until = float(query.get("to", [time.time()])[0])
            since = float(query.get("from", [until - 86400])[0])
            if until - since > HISTORY_RETENTION_SECONDS or since > until:
                raise ValueError("导出范围最多 7 天")
            headers, rows = FLEET.store.export_rows(kind, device_id, since, until)
            out = io.StringIO(newline="")
            writer = csv.writer(out)
            writer.writerow(headers)
            for row in rows:
                timestamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(row[1] if kind == "events" else row[1]))
                writer.writerow((row[0], timestamp, *row[2:]))
            data = ("\ufeff" + out.getvalue()).encode("utf-8")
            filename = f"fieldlink_{kind}_{device_id or 'all'}_{time.strftime('%Y%m%d_%H%M%S')}.csv"
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8-sig")
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        return super().do_GET()

    def do_POST(self):
        assert FLEET is not None
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            body = self.body_json()
            if path == "/api/polling":
                interval = int(body["interval_ms"])
                FLEET.set_poll_ms(interval)
                return self.respond(200, {"ok": True, "poll_ms": interval})
            if path == "/api/thresholds":
                values = {"temperature": float(body["temperature"]), "humidity": float(body["humidity"]), "battery_voltage": float(body["battery_voltage"])}
                if not 0 < values["temperature"] <= 100 or not 0 < values["humidity"] <= 100 or not 0 < values["battery_voltage"] <= 60:
                    raise ValueError("温度、湿度或电池阈值超出合理范围")
                FLEET.thresholds = values
                FLEET.store.set_setting("thresholds", json.dumps(values))
                return self.respond(200, {"ok": True, "thresholds": values})
            if path == "/api/connect":
                device = FLEET.get("msp-board")
                host, port, unit = str(body.get("host", device.host)), int(body.get("port", device.port)), int(body.get("unit", device.unit))
                profile = str(body.get("profile", device.profile))
                if not host or len(host) > 253 or any(c in host for c in "/\\\r\n") or not 1 <= port <= 65535 or not 1 <= unit <= 247 or profile not in ("zhm22", "legacy"):
                    raise ValueError("主机、端口或 Unit ID 无效")
                if not device.request_lock.acquire(timeout=1.0):
                    raise TimeoutError("设备采集通道繁忙，稍后再修改连接配置")
                try:
                    with device.lock:
                        device.host, device.port, device.unit, device.profile = host, port, unit, profile
                        device.status, device.fail_streak = "connecting", 0
                        device.wake_event.set()
                finally:
                    device.request_lock.release()
                FLEET.store.set_setting("msp_endpoint", json.dumps({"host": host, "port": port, "unit": unit, "profile": profile}))
                return self.respond(200, {"ok": True, "host": host, "port": port, "unit": unit, "profile": profile})
            if path == "/api/devices":
                kind = str(body.get("kind", "simulated"))
                name = str(body.get("name", "新模拟设备"))
                host = str(body.get("host", ""))
                port = int(body.get("port", 502))
                unit = int(body.get("unit", 1))
                profile = str(body.get("profile", "legacy"))
                device = FLEET.add_device(f"{kind}-{uuid.uuid4().hex[:8]}", name, kind, host, port, unit, profile=profile)
                return self.respond(201, {"ok": True, "device": FLEET.snapshot(device)})
            if path.startswith("/api/device/"):
                parts = path.strip("/").split("/")
                if len(parts) < 3:
                    raise ValueError("设备 API 路径无效")
                device = FLEET.get(parts[2])
                action = parts[3] if len(parts) > 3 else ""
                if action == "fault":
                    FLEET.set_fault(device, str(body.get("fault", "none")), float(body.get("delay", 2)))
                    return self.respond(200, {"ok": True, "device": FLEET.snapshot(device)})
                if action == "polling":
                    interval = body.get("interval_ms")
                    FLEET.configure_device(device, interval=0 if interval is None else int(interval))
                    return self.respond(200, {"ok": True, "device": FLEET.snapshot(device)})
                if action == "enabled":
                    FLEET.configure_device(device, enabled=bool(body.get("enabled", True)))
                    return self.respond(200, {"ok": True, "device": FLEET.snapshot(device)})
                if action == "delete":
                    FLEET.remove_device(device.id)
                    return self.respond(200, {"ok": True, "removed": device.id})
                if action in ("write", "write_multiple"):
                    address = int(body["address"])
                    values = [int(body["value"])] if action == "write" else [int(v) for v in body["values"]]
                    result = FLEET.write(device, address, values, action == "write_multiple")
                    return self.respond(200, result)
                if action == "ack":
                    if device.profile != "zhm22":
                        FLEET.write(device, 0, [1], False)
                    count = FLEET.store.acknowledge(device.id)
                    return self.respond(200, {"ok": True, "acknowledged": count})
            if path == "/api/ack":
                count = FLEET.store.acknowledge()
                return self.respond(200, {"ok": True, "acknowledged": count})
            return self.respond(404, {"ok": False, "error": "Not found"})
        except KeyError as exc:
            return self.respond(404, {"ok": False, "error": str(exc).strip("'")})
        except (OSError, ModbusError, TimeoutError, ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
            return self.respond(400 if isinstance(exc, ValueError) else 502, {"ok": False, "error": str(exc)})


def main():
    global FLEET
    parser = argparse.ArgumentParser(description="FIELDLINK multi-device Modbus TCP dashboard")
    parser.add_argument("--bind", default="127.0.0.1", help="local web bind address")
    parser.add_argument("--http-port", type=int, default=8000)
    parser.add_argument("--device", default="192.168.50.10")
    parser.add_argument("--modbus-port", type=int, default=8081)
    parser.add_argument("--unit", type=int, default=1)
    parser.add_argument("--poll-ms", type=int, default=DEFAULT_POLL_MS, choices=(500, 1000, 2000, 5000, 10000))
    args = parser.parse_args()
    FLEET = Fleet(args.device, args.modbus_port, args.unit, False, args.poll_ms)
    server = ThreadingHTTPServer((args.bind, args.http_port), Handler)
    server.daemon_threads = True
    print(f"FIELDLINK at http://{args.bind}:{args.http_port}/ ; real target {args.device}:{args.modbus_port} unit={args.unit}; simulated devices=3", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
        FLEET.stop()


if __name__ == "__main__":
    main()
