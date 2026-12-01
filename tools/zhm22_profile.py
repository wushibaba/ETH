"""ZHM22 Modbus register map and strict decoder shared by the web bridge."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

PROFILE_PATH = Path(__file__).resolve().parent / "protocols" / "zhm22.json"


def load_profile() -> dict[str, Any]:
    with PROFILE_PATH.open("r", encoding="utf-8") as stream:
        return json.load(stream)


PROFILE = load_profile()
POLL_BLOCKS = tuple((int(block["start"]), int(block["count"])) for block in PROFILE["poll_blocks"])


def _checked_blocks(blocks: dict[int, list[int]]) -> dict[str, list[int]]:
    parsed: dict[str, list[int]] = {}
    for start, count in POLL_BLOCKS:
        if start not in blocks:
            raise ValueError(f"缺少 ZHM22 区块 0x{start:04X}")
        values = blocks[start]
        if not isinstance(values, (tuple, list)) or len(values) != count:
            raise ValueError(f"ZHM22 区块 0x{start:04X} 应有 {count} 个寄存器")
        if any(type(value) is not int or not 0 <= value <= 65535 for value in values):
            raise ValueError(f"ZHM22 区块 0x{start:04X} 包含非 UINT16 数据")
        parsed[next(b["key"] for b in PROFILE["poll_blocks"] if int(b["start"]) == start)] = list(values)
    return parsed


def _field(key: str, name: str, unit: str, address: int, raw: int, scale: float = 1.0, enum: dict | None = None) -> dict:
    value: int | float = raw if scale == 1 else round(raw * scale, 3)
    result = {"key": key, "name": name, "unit": unit, "address": address, "raw": raw, "value": value}
    if enum is not None:
        result["enum"] = enum
        result["label"] = enum.get(str(raw), f"未知值 {raw}")
    return result


def _energy(key: str, name: str, address: int, high: int, low: int) -> dict:
    return {
        "key": key, "name": name, "unit": "kWh", "address": address,
        "high_raw": high, "low_raw": low, "value": round(high * 1000 + low / 10, 1),
    }


def _bits(raw: int, names: dict[str, str], limit: int = 16) -> dict:
    bits = [{"bit": i, "name": names.get(str(i), f"Bit{i}"), "active": bool(raw & (1 << i))}
            for i in range(limit) if (raw & (1 << i)) or str(i) in names]
    return {"raw": raw, "active": bool(raw), "bits": bits, "active_bits": [b for b in bits if b["active"]]}


def decode_zhm22(blocks: dict[int, list[int]]) -> dict:
    """Decode all five FC03 blocks; raises ValueError on incomplete or malformed data."""
    data = _checked_blocks(blocks)
    p = PROFILE
    module_words = data["modules"]
    module_cfg = p["modules"]
    modules = []
    for index in range(module_cfg["count"]):
        base = module_cfg["first_address"] + index * module_cfg["stride"]
        fields = []
        for offset, spec in enumerate(module_cfg["fields"]):
            raw = module_words[base - POLL_BLOCKS[0][0] + offset]
            fields.append(_field(spec["key"], spec["name"], spec["unit"], base + offset, raw, spec["scale"]))
        status_raw = data["module_status"][index]
        modules.append({
            "number": index + 1, "first_address": base, "fields": fields,
            "status": {"raw": status_raw, **{spec["key"]: bool(status_raw & (1 << spec["bit"])) for spec in module_cfg["status_bits"]}},
        })

    alarm_words = data["alarms"]
    alarm_cfg = p["alarms"]
    alarms: dict[str, Any] = {}
    for spec in alarm_cfg["fields"]:
        raw = alarm_words[spec["offset"]]
        if "bits" in spec:
            alarms[spec["key"]] = {"name": spec["name"], **_bits(raw, {}, spec["bits"])}
        elif "bit_names" in spec:
            alarms[spec["key"]] = {"name": spec["name"], **_bits(raw, spec["bit_names"])}
        elif "count" in spec:
            alarms[spec["key"]] = {"name": spec["name"], "raw_values": alarm_words[spec["offset"]:spec["offset"] + spec["count"]]}
        else:
            alarms[spec["key"]] = {"name": spec["name"], "raw": raw, "active": bool(raw)}

    dc_words = data["dc_and_branches"]
    dc_cfg = p["dc"]
    dc: dict[str, Any] = {}
    for spec in dc_cfg["fields"]:
        pos = spec["offset"]
        address = dc_cfg["first_address"] + pos
        if spec.get("pair"):
            dc[spec["key"]] = _energy(spec["key"], spec["name"], address, dc_words[pos], dc_words[pos + 1])
        else:
            dc[spec["key"]] = _field(spec["key"], spec["name"], spec["unit"], address, dc_words[pos], spec.get("scale", 1), spec.get("enum"))

    branches = []
    for index in range(dc_cfg["branch_count"]):
        base = dc_cfg["branch_first_address"] + index * dc_cfg["branch_stride"]
        branch = {"number": index + 1, "first_address": base, "fields": []}
        for spec in dc_cfg["branch_fields"]:
            if spec.get("pair"):
                branch["fields"].append(_energy(spec["key"], spec["name"], base + spec["offset"], dc_words[base - dc_cfg["first_address"] + spec["offset"]], dc_words[base - dc_cfg["first_address"] + spec["offset"] + 1]))
            else:
                raw = dc_words[base - dc_cfg["first_address"] + spec["offset"]]
                branch["fields"].append(_field(spec["key"], spec["name"], spec["unit"], base + spec["offset"], raw, spec.get("scale", 1)))
        branches.append(branch)

    setting_words = data["settings"]
    settings = []
    for spec in p["settings"]["fields"]:
        raw = setting_words[spec["offset"]]
        settings.append({
            **_field(spec["key"], spec["name"], spec["unit"], p["settings"]["first_address"] + spec["offset"], raw, spec.get("scale", 1), spec.get("enum")),
            "min": spec["min"], "max": spec["max"], "raw_unit": spec.get("raw_unit", ""),
        })

    active_alarm_count = sum(1 for value in alarms.values() if value.get("active") or value.get("active_bits"))
    return {
        "profile": p["id"], "modules": modules, "alarms": alarms,
        "dc": dc, "branches": branches, "settings": settings,
        "active_alarm_count": active_alarm_count,
        "raw_blocks": {str(start): data[key] for start, _, key in ((int(b["start"]), int(b["count"]), b["key"]) for b in p["poll_blocks"])},
    }


def validate_write(address: int, value: int) -> dict:
    """Validate and describe one ZHM22 FC06 setting without sending it."""
    if type(address) is not int or type(value) is not int:
        raise ValueError("寄存器地址和值必须为整数")
    for spec in PROFILE["settings"]["fields"]:
        target = PROFILE["settings"]["first_address"] + spec["offset"]
        if target == address:
            if not spec["min"] <= value <= spec["max"]:
                raise ValueError(f"{spec['name']}允许范围 {spec['min']}–{spec['max']} {spec.get('raw_unit', '')}".strip())
            return _field(spec["key"], spec["name"], spec["unit"], address, value, spec.get("scale", 1), spec.get("enum"))
    raise ValueError("ZHM22 仅允许 FC06 写入 0x5000、0x5001、0x5002")
