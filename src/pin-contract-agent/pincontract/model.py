"""数据模型：引脚、网络、冻结网表、问题条目。

全部使用标准库，无第三方依赖，便于在 Jenkins agent / 树莓派上直接跑。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Iterable

# 严重级别
ERROR = "ERROR"
WARN = "WARN"
INFO = "INFO"

SEVERITY_ORDER = {ERROR: 0, WARN: 1, INFO: 2}


@dataclass
class Pin:
    """一个物理引脚。net 为 None 表示未连接（NC）。"""

    ref: str
    package: str
    number: int
    name: str
    net: str | None = None

    @property
    def key(self) -> str:
        return f"{self.ref}.{self.number}"

    @property
    def is_nc(self) -> bool:
        return self.net is None


@dataclass
class Device:
    ref: str
    part: str
    package: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Issue:
    """一条校验结果。必须自带证据与建议，否则人工无法复核。"""

    rule: str
    severity: str
    message: str
    ref: str = ""
    pin: int | None = None
    pin_name: str = ""
    net: str = ""
    evidence: list[str] = field(default_factory=list)
    suggestion: str = ""
    table_ref: str = ""

    @property
    def location(self) -> str:
        if not self.ref:
            return "-"
        if self.pin is None:
            return f"{self.ref} ({self.pin_name})"
        return f"{self.ref}.{self.pin} ({self.pin_name})"

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["location"] = self.location
        return d


@dataclass
class FrozenNetlist:
    """冻结网表：不可变快照。所有下游环节只读这一份。"""

    schema: str
    frozen_at: str
    source: str
    sha256: str
    signed_by: str | None
    devices: list[Device]
    pins: list[Pin]
    meta: dict[str, Any] = field(default_factory=dict)

    # ---- 索引 ----
    @property
    def device_by_ref(self) -> dict[str, Device]:
        return {d.ref: d for d in self.devices}

    def nets(self) -> dict[str, list[Pin]]:
        out: dict[str, list[Pin]] = {}
        for p in self.pins:
            if p.net:
                out.setdefault(p.net, []).append(p)
        return out

    def pins_of(self, ref: str) -> list[Pin]:
        return sorted((p for p in self.pins if p.ref == ref), key=lambda p: p.number)

    def pin_of(self, ref: str, number: int) -> Pin | None:
        for p in self.pins:
            if p.ref == ref and p.number == number:
                return p
        return None

    @property
    def is_signed(self) -> bool:
        return bool(self.signed_by)

    # ---- 序列化 ----
    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "frozen_at": self.frozen_at,
            "source": self.source,
            "sha256": self.sha256,
            "signed_by": self.signed_by,
            "meta": self.meta,
            "devices": [d.to_dict() for d in self.devices],
            "pins": [
                {
                    "ref": p.ref,
                    "package": p.package,
                    "number": p.number,
                    "name": p.name,
                    "net": p.net,
                }
                for p in self.pins
            ],
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "FrozenNetlist":
        devices = [Device(**x) for x in d.get("devices", [])]
        pins = [Pin(**x) for x in d.get("pins", [])]
        return cls(
            schema=d.get("schema", ""),
            frozen_at=d.get("frozen_at", ""),
            source=d.get("source", ""),
            sha256=d.get("sha256", ""),
            signed_by=d.get("signed_by"),
            devices=devices,
            pins=pins,
            meta=d.get("meta", {}) or {},
        )

    def save(self, path: Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return path

    @classmethod
    def load(cls, path: Path) -> "FrozenNetlist":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


def sort_issues(issues: Iterable[Issue]) -> list[Issue]:
    return sorted(
        issues,
        key=lambda i: (
            SEVERITY_ORDER.get(i.severity, 9),
            i.rule,
            i.ref,
            i.pin if i.pin is not None else 0,
        ),
    )


def count_by_severity(issues: Iterable[Issue]) -> dict[str, int]:
    out = {ERROR: 0, WARN: 0, INFO: 0}
    for i in issues:
        out[i.severity] = out.get(i.severity, 0) + 1
    return out