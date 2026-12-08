"""网表抽取：把 EDA 工程变成 Pin 列表。

两条入口，一个出口：

  A. netlist.json 中间格式（稳定）
     —— 手工整理，或由嘉立创 EDA 导出的 .enet 转换而来。schema 见 docs/netlist_schema.md。
  B. .eprj3 工程直接解析（v0.2 起支持真实文件夹工程）
     —— .eprj3 是工程索引；真正的引脚-网络关系在工程目录里的 .enet 网表。
        也兼容早期 zip 容器和通用 JSON 探测。
        适配器失败时**显式抛错**，绝不静默返回空网表
        （静默失败会让整个流水线在演示当天变成绿灯生成器）。

冻结前必须过一遍完整性自检，见 selfcheck()。
"""
from __future__ import annotations

import hashlib
import json
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from .model import Device, FrozenNetlist, Pin


class ExtractError(Exception):
    """抽取失败。必须是显式错误，不允许降级成空数据。"""


INTERMEDIATE_SCHEMA = "pincontract.netlist/1"

# ---------------------------------------------------------------- 中间格式


def load_intermediate(path: Path) -> dict[str, Any]:
    """读 netlist.json 中间格式。"""
    path = Path(path)
    if not path.is_file():
        raise ExtractError(f"网表文件不存在: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ExtractError(f"网表 JSON 解析失败: {path} -> {e}") from e

    # v0.2：也接受嘉立创 EDA 导出的官方网表结构（器件 ID -> props/pins）。
    official = _try_official_netlist(data, path.name)
    if official is not None:
        return official

    for key in ("devices", "pins"):
        if key not in data:
            raise ExtractError(f"网表缺少必需字段 '{key}': {path}")
    if not data["pins"]:
        raise ExtractError(
            f"网表引脚列表为空: {path} —— 这几乎一定是解析器出错，而非板子没有引脚"
        )
    return data


# ---------------------------------------------------------------- eprj3 适配器


def _sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _decode_json(raw: bytes, label: str) -> Any:
    """兼容 UTF-8 BOM 与 UTF-16 的工程文件，不让编码问题变成空网表。"""
    for enc in ("utf-8-sig", "utf-16"):
        try:
            return json.loads(raw.decode(enc))
        except UnicodeDecodeError:
            continue
        except json.JSONDecodeError as e:
            raise ExtractError(f"{label} JSON 解析失败: {e}") from e
    raise ExtractError(f"{label} 不是可识别的 UTF-8/UTF-16 JSON")


def _prop(props: dict[str, Any], *keys: str) -> str:
    """取属性；兼容 v4 的 JSON 字符串三元组 {uuid,name,source}。"""
    for k in keys:
        v = props.get(k)
        if v is None:
            continue
        if isinstance(v, dict):
            v = v.get("name") or v.get("value") or ""
        elif isinstance(v, str):
            s = v.strip()
            if s.startswith("{"):
                try:
                    obj = json.loads(s)
                    v = obj.get("name") or obj.get("value") or s
                except (ValueError, AttributeError):
                    pass
        s = str(v).strip()
        if s and s.lower() not in ("null", "undefined"):
            return s
    return ""


def _normalize_net(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    if not s or s.upper() in ("NC", "N/C", "NONE", "NULL", "UNCONNECTED", "未连接"):
        return None
    return s


def _af_index(af_path: Path | None) -> dict[str, tuple[dict[str, int], dict[int, str]]]:
    """读 MCU 复用表，建立 引脚名<->物理脚号 索引。"""
    if not af_path or not Path(af_path).is_file():
        return {}
    try:
        af = json.loads(Path(af_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    out: dict[str, tuple[dict[str, int], dict[int, str]]] = {}
    for part, table in (af.get("mcus") or {}).items():
        n2num: dict[str, int] = {}
        num2n: dict[int, str] = {}
        for name, info in (table.get("pins") or {}).items():
            n = info.get("number") if isinstance(info, dict) else None
            if isinstance(n, bool) or not isinstance(n, (int, str)):
                continue
            try:
                ni = int(n)
            except (TypeError, ValueError):
                continue
            n2num[str(name)] = ni
            num2n[ni] = str(name)
        out[part] = (n2num, num2n)
    return out


def _resolve_pin_key(key: Any, part: str, af: dict) -> tuple[int, str]:
    """把网表里的引脚键解析为整数物理脚号，并尽力补出引脚名。"""
    s = str(key).strip()
    if s.isdigit():
        n = int(s)
        name = af.get(part, ({}, {}))[1].get(n, "")
        return n, name

    n2num, _ = af.get(part, ({}, {}))
    candidates = [s, s.rsplit(".", 1)[-1] if "." in s else s]
    for cand in candidates:
        for name, num in n2num.items():
            if name.lower() == cand.lower():
                return num, name
    if "." in s and s.rsplit(".", 1)[-1].isdigit():
        return int(s.rsplit(".", 1)[-1]), ""

    raise ExtractError(
        f"引脚键 '{key}'（器件 {part}）无法映射为整数物理脚号。\n"
        "本中间格式要求 number 为整数物理脚号（LQFP48 的 PA9 应写 30），"
        "暂不接受 BGA 字母球号或任意字符串。\n"
        "若是官方网表用的是引脚名，请先在 --af 指向的 MCU 表中登记该引脚号；"
        "BGA 器件需要把中间格式扩展到字符串脚号后再接入。"
    )


def _try_official_netlist(
    doc: Any, label: str, af_path: Path | None = None
) -> dict[str, Any] | None:
    """识别嘉立创 EDA 官方网表：{器件ID: {props: {...}, pins: {脚号: 网络名}}}。

    识别不出返回 None（让调用方继续尝试别的解析器）；
    识别出但字段不合法则抛 ExtractError —— 不允许降级成空表。
    """
    if not isinstance(doc, dict) or not doc:
        return None

    entries: Any = None
    for key in ("components", "parts", "devices"):
        if isinstance(doc.get(key), (dict, list)):
            entries = doc[key]
            break
    if entries is None:
        values = [v for v in doc.values() if isinstance(v, dict)]
        shaped = [v for v in values if "pins" in v or "props" in v]
        if shaped and len(values) >= max(1, len(doc) * 0.8):
            entries = {k: v for k, v in doc.items() if isinstance(v, dict)}

    if entries is None:
        return None

    af = _af_index(af_path)
    devices: list[dict[str, Any]] = []
    pins: list[dict[str, Any]] = []
    iterable = entries.items() if isinstance(entries, dict) else enumerate(entries)

    for cid, spec in iterable:
        if not isinstance(spec, dict):
            continue
        props = spec.get("props") if isinstance(spec.get("props"), dict) else spec
        ref = _prop(props, "Designator", "Ref", "Reference", "ref") or str(cid)
        if "." in ref and ref.rsplit(".", 1)[-1].isdigit():
            ref = ref.rsplit(".", 1)[0]  # 多部件器件 U1.1 -> U1
        part = _prop(
            props,
            "DeviceName",
            "Value",
            "Manufacturer Part",
            "Supplier Part",
            "Part",
            "Model",
            "Name",
        ) or str(cid)
        package = _prop(props, "Footprint", "FootprintName", "Package", "package")

        pinmap = spec.get("pins") or {}
        if isinstance(pinmap, list):
            pinmap = {
                p.get("number") or p.get("pin") or p.get("id"):
                p.get("net") or p.get("netName")
                for p in pinmap
                if isinstance(p, dict)
            }
        if not isinstance(pinmap, dict):
            continue

        for pkey, netval in pinmap.items():
            num, pname = _resolve_pin_key(pkey, part, af)
            pins.append(
                {
                    "ref": ref,
                    "package": package,
                    "number": num,
                    "name": pname,
                    "net": _normalize_net(netval),
                }
            )
        devices.append({"ref": ref, "part": part, "package": package})

    if not pins:
        return None

    seen_pins: set[tuple[str, int]] = set()
    uniq_pins: list[dict[str, Any]] = []
    for p in pins:
        k = (p["ref"], p["number"])
        if k in seen_pins:
            raise ExtractError(f"{label}: 同一器件同一物理脚号重复出现: {k}")
        seen_pins.add(k)
        uniq_pins.append(p)

    dmap: dict[str, dict[str, Any]] = {}
    for d in devices:
        old = dmap.get(d["ref"])
        if old and old["part"] != d["part"]:
            raise ExtractError(
                f"{label}: 器件 {d['ref']} 在同一次抽取中出现两个型号 "
                f"({old['part']} / {d['part']})，请先人工确认"
            )
        dmap.setdefault(d["ref"], d)

    return {
        "schema": INTERMEDIATE_SCHEMA,
        "devices": sorted(dmap.values(), key=lambda x: x["ref"]),
        "pins": sorted(uniq_pins, key=lambda x: (x["ref"], x["number"])),
    }


def _scan_sch_components(paths: list[Path]) -> list[str]:
    """只做元数据扫描，用于在缺少 .enet 时给出可执行的提示。"""
    comp_ids: set[str] = set()
    refs: set[str] = set()
    for p in paths:
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict):
                continue
            if rec.get("type") == "COMPONENT" and rec.get("id") is not None:
                comp_ids.add(str(rec["id"]))
            elif rec.get("type") == "ATTR" and rec.get("key") == "Designator":
                if str(rec.get("parentId")) in comp_ids and rec.get("value"):
                    refs.add(str(rec["value"]))
    return sorted(refs)


def load_eprj3(path: Path, af_path: Path | None = None) -> dict[str, Any]:
    """从嘉立创 EDA 工程抽取网表（支持真实 .eprj3 文件夹工程）。

    解析优先级：
      1. 工程目录（或 .eprj3 索引所在目录）里的官方 .enet / 网表 JSON
      2. zip 容器里的 .enet / 网表 JSON
      3. 旧版通用 JSON 结构探测（兼容 v0.1 行为）

    图页 .esch2 里没有落盘的引脚-网络关系（引脚由符号模板运行时派生），
    所以只有原理图而没有导出网表时会显式报错，绝不返回空表。
    """
    path = Path(path)
    if not path.exists():
        raise ExtractError(f"工程文件不存在: {path}")

    # ---------- zip 容器（旧版/迁移数据） ----------
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            net_names = [
                n for n in names
                if n.lower().endswith(".enet")
                or (n.lower().endswith(".json") and "netlist" in n.lower())
            ]
            official: list[tuple[str, dict[str, Any]]] = []
            for n in net_names:
                try:
                    doc = _decode_json(z.read(n), n)
                except ExtractError:
                    continue
                try:
                    raw = _try_official_netlist(doc, n, af_path)
                except ExtractError as e:
                    raise ExtractError(f"{path.name} -> {n}: {e}") from e
                if raw is not None:
                    official.append((n, raw))
            if len(official) > 1:
                raise ExtractError(
                    f"{path.name} 内发现 {len(official)} 份官方网表: "
                    f"{', '.join(n for n, _ in official)}。请只保留一份后重试。"
                )
            if official:
                return official[0][1]

            json_names = [n for n in names if n.lower().endswith(".json")]
            candidates: list[str] = []
            for n in json_names:
                try:
                    doc = _decode_json(z.read(n), n)
                except ExtractError:
                    continue
                if _looks_like_netlist(doc):
                    candidates.append(n)
            if not candidates:
                raise ExtractError(
                    f"{path.name} 内 {len(json_names)} 个 JSON 均未识别为网表。\n"
                    "这不是板子没引脚，而是适配器不认识该版本格式。\n"
                    "请用嘉立创 EDA 导出 .enet 后重试。"
                    f"\n可识别的 JSON: {', '.join(json_names[:8])}"
                )
            doc = _decode_json(z.read(candidates[0]), candidates[0])
            return _normalize_eprj3_doc(doc)

    # ---------- 文件夹工程：.eprj3 索引或工程目录 ----------
    root = path if path.is_dir() else path.parent
    net_files = sorted(
        p for p in root.rglob("*")
        if p.is_file()
        and (
            p.suffix.lower() == ".enet"
            or (p.suffix.lower() == ".json" and "netlist" in p.name.lower())
        )
    )
    official = []
    for p in net_files:
        try:
            doc = _decode_json(p.read_bytes(), p.name)
        except ExtractError:
            continue
        try:
            raw = _try_official_netlist(doc, str(p.relative_to(root)), af_path)
        except ExtractError as e:
            raise ExtractError(f"{p.name}: {e}") from e
        if raw is not None:
            official.append((p, raw))

    if len(official) > 1:
        raise ExtractError(
            f"工程目录发现 {len(official)} 份官方网表: "
            f"{', '.join(str(p.relative_to(root)) for p, _ in official)}。"
            "请只保留一份后重试，避免冻结到错误版本。"
        )
    if official:
        return official[0][1]

    # 没有 .enet 时，仍尝试通用 JSON（例如早期导出的 netlist.json）
    for p in net_files:
        try:
            doc = _decode_json(p.read_bytes(), p.name)
        except ExtractError:
            continue
        if _looks_like_netlist(doc):
            return _normalize_eprj3_doc(doc)

    sch_files = sorted(root.rglob("*.esch2"))
    if sch_files:
        refs = _scan_sch_components(sch_files)
        raise ExtractError(
            f"识别到 {len(sch_files)} 张原理图、{len(refs)} 个元件，"
            "但未找到 .enet / 网表 JSON。\n"
            ".esch2 的图页引脚由符号模板运行时派生，盘上没有落盘的引脚-网络表，"
            "无法仅靠原理图静态推导。\n"
            "解决：在嘉立创 EDA 中导出网表（.enet），放到工程目录后重试；"
            "或转成 netlist.json 中间格式。"
            + (f"\n已识别位号: {', '.join(refs[:8])}" if refs else "")
        )

    raise ExtractError(
        f"{path.name} 中未找到 .enet / 网表 JSON / .esch2 原理图。\n"
        "这不是板子没引脚，而是工程结构不在本适配器支持范围内。"
    )


def _looks_like_netlist(doc: Any) -> bool:
    """粗判：出现成组的 pin number/net 字段。"""
    if not isinstance(doc, dict):
        return False

    def walk_size(node: Any, depth: int = 0) -> int:
        if depth > 6:
            return 0
        if isinstance(node, dict):
            keys = {str(k).lower() for k in node}
            if {"pin", "net"} <= keys or {"pinnumber", "net"} <= keys:
                return 1
            return sum(walk_size(v, depth + 1) for v in node.values())
        if isinstance(node, list):
            return sum(walk_size(v, depth + 1) for v in node)
        return 0

    return walk_size(doc) > 0


def _normalize_eprj3_doc(doc: dict[str, Any]) -> dict[str, Any]:
    """把探测到的 eprj3 结构尽力映射成中间格式。

    映射不出来时抛错，不猜。
    """
    devices: list[dict[str, Any]] = []
    pins: list[dict[str, Any]] = []

    def harvest(node: Any, depth: int = 0) -> None:
        if depth > 8:
            return
        if isinstance(node, dict):
            low = {str(k).lower(): v for k, v in node.items()}
            ref = low.get("designator") or low.get("ref") or low.get("refdes")
            num = low.get("pinnumber", low.get("pin"))
            net = low.get("net", low.get("netname"))
            if ref and isinstance(num, (int, str)) and net is not None:
                try:
                    n = int(num)
                except (TypeError, ValueError):
                    n = None
                if n is not None:
                    pins.append(
                        {
                            "ref": str(ref),
                            "package": str(low.get("package", "")),
                            "number": n,
                            "name": str(low.get("pinname", low.get("name", ""))),
                            "net": str(net) if net not in ("", "NC", "nc") else None,
                        }
                    )
            for v in node.values():
                harvest(v, depth + 1)
        elif isinstance(node, list):
            for v in node:
                harvest(v, depth + 1)

    harvest(doc)
    if not pins:
        raise ExtractError(
            "eprj3 适配器未能从文档中提取到任何引脚，需要针对该格式更新适配器"
        )

    seen: set[tuple[str, int]] = set()
    uniq: list[dict[str, Any]] = []
    for p in pins:
        k = (p["ref"], p["number"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(p)
        if p["package"]:
            devices.append({"ref": p["ref"], "part": p["package"], "package": p["package"]})

    # 去重器件
    dmap: dict[str, dict[str, Any]] = {}
    for d in devices:
        dmap.setdefault(d["ref"], d)

    return {"schema": INTERMEDIATE_SCHEMA, "devices": list(dmap.values()), "pins": uniq}


# ---------------------------------------------------------------- 组装与冻结


def build_frozen(
    raw: dict[str, Any],
    source: str,
    device_parts: dict[str, str] | None = None,
) -> FrozenNetlist:
    """把中间格式组装成 FrozenNetlist。

    device_parts: ref -> 型号 的覆盖表。网表里通常只有 ref 和 package，
    型号是校验必需的（要查电气属性），所以允许外部补录。
    """
    devices: dict[str, Device] = {}
    for d in raw.get("devices", []):
        part = (device_parts or {}).get(d["ref"]) or d.get("part", "")
        devices[d["ref"]] = Device(ref=d["ref"], part=part, package=d.get("package", ""))

    pins: list[Pin] = []
    for p in raw["pins"]:
        pins.append(
            Pin(
                ref=str(p["ref"]),
                package=str(p.get("package", "")),
                number=int(p["number"]),
                name=str(p.get("name", "")),
                net=(str(p["net"]) if p.get("net") not in (None, "", "NC", "nc") else None),
            )
        )
    # 补齐只在 device_parts 里出现的器件
    for ref, part in (device_parts or {}).items():
        if ref not in devices:
            devices[ref] = Device(ref=ref, part=part, package="")

    return FrozenNetlist(
        schema=INTERMEDIATE_SCHEMA,
        frozen_at=datetime.now().isoformat(timespec="seconds"),
        source=source,
        sha256="",
        signed_by=None,
        devices=sorted(devices.values(), key=lambda d: d.ref),
        pins=sorted(pins, key=lambda p: (p.ref, p.number)),
    )


def selfcheck(nl: FrozenNetlist, packages: dict[str, int]) -> list[str]:
    """冻结前的完整性自检。返回问题描述列表，空表示通过。

    这些检查是「人签核」的依据：人不可能逐个看 48 个脚，
    但可以确认这 6 条证据成立。
    """
    problems: list[str] = []

    # 1. 引脚条数 == 封装脚数
    by_ref: dict[str, list[Pin]] = {}
    for p in nl.pins:
        by_ref.setdefault(p.ref, []).append(p)

    for ref, plist in sorted(by_ref.items()):
        dev = nl.device_by_ref.get(ref)
        pkg = (dev.package if dev else "") or (plist[0].package if plist else "")
        expected = packages.get(pkg)
        if expected is None:
            problems.append(f"{ref}: 未知封装 '{pkg}'，无法校验引脚数（请在 packages 表补录）")
        elif len(plist) != expected:
            problems.append(
                f"{ref} ({pkg}): 实际 {len(plist)} 脚，封装应为 {expected} 脚 "
                f"—— 解析可能漏脚"
            )

    # 2. 脚号不重复
    for ref, plist in by_ref.items():
        nums = [p.number for p in plist]
        dup = sorted({n for n in nums if nums.count(n) > 1})
        if dup:
            problems.append(f"{ref}: 脚号重复 {dup}")

    # 3. 脚号连续（1..N 无缺口）
    for ref, plist in by_ref.items():
        nums = sorted(p.number for p in plist)
        if nums and nums != list(range(1, len(nums) + 1)):
            missing = sorted(set(range(1, len(nums) + 1)) - set(nums))
            extra = sorted(set(nums) - set(range(1, len(nums) + 1)))
            problems.append(f"{ref}: 脚号不连续，缺 {missing[:8]}，多 {extra[:8]}")

    # 4. 每个器件必须有型号
    for d in nl.devices:
        if not d.part:
            problems.append(f"{d.ref}: 缺少型号（part），无法查电气属性")

    # 5. 至少存在电源与地网络
    nets = nl.nets()
    if not any("GND" in n.upper() for n in nets):
        problems.append("未找到任何 GND 网络 —— 严重可疑")
    if not any(any(k in n.upper() for k in ("VDD", "3V3", "5V", "VCC")) for n in nets):
        problems.append("未找到任何电源网络 —— 严重可疑")

    # 6. 全网引脚数与器件数非零
    if not nl.pins:
        problems.append("引脚列表为空")
    if not nl.devices:
        problems.append("器件列表为空")

    return problems