"""静态校验规则。

核心思想：DRC 只看几何，理解不了电气含义。这里补上三类 DRC 抓不到、
却一定会让板子报废的错误：

  R1 电平域冲突   —— 5V 器件接到 3.3V 引脚，ESD 二极管灌流抬高电源轨
  R2 复用功能冲突 —— 外设要的功能引脚不支持；SWD/BOOT 被当普通 IO
  R3 缺上拉/悬空  —— I2C 无上拉、NC 脚被连

每条问题都必须带：位置、网络、违反依据、建议改法。
没有证据的告警等于噪音。
"""
from __future__ import annotations

from .knowledge import (
    OPEN_DRAIN_ROLES,
    ROLE_TO_FAMILY,
    KnowledgeBase,
    family_of_function,
)
from .model import ERROR, WARN, FrozenNetlist, Issue, Pin

# 能够主动驱动网络的引脚角色 —— 用于估算信号网络的电压
DRIVING_ROLES = {
    "uart_tx",
    "spi_sck",
    "spi_mosi",
    "spi_cs",
    "gpio_out",
    "indicator",
    "pwm_in",
    "bus_a",
    "bus_b",
    "analog_out",
}

# 可穿透的无源器件。
# 只允许电阻：串联电阻两端确实是同一个信号。
# 晶振/电容不能穿透 —— 晶振两脚分别接 OSC_IN 与 OSC_OUT，
# 穿透会把这两个网络错误地短接成一片，进而让整块板子串味。
PASSIVE_ROLES = {"resistor"}


# ---------------------------------------------------------------- 公共


def infer_net_voltage(net: str, nl: FrozenNetlist, kb: KnowledgeBase) -> tuple[float | None, str]:
    """估算一个网络的电压，返回 (电压, 依据)。

    电源网络直接查表；信号网络取「该网络上所有可能驱动它的器件的 VDD 最大值」。
    这是校验电平域冲突的前提 —— 不知道电压就没法判断会不会灌流。
    """
    v = kb.net_voltage(net)
    if v is not None:
        return v, f"电源网络表 {net}={v}V"

    drivers: list[tuple[str, float]] = []
    for p in nl.nets().get(net, []):
        dev = nl.device_by_ref.get(p.ref)
        if dev is None or not dev.part:
            continue
        info = kb.device(dev.part)
        if info is None:
            continue
        role = info.role_of(p.number)
        if role in DRIVING_ROLES:
            drivers.append((f"{p.ref}({dev.part})", info.vdd))

    if not drivers:
        return None, "无驱动源，电压未知"
    top = max(drivers, key=lambda x: x[1])
    detail = "、".join(f"{n} VDD={v}V" for n, v in drivers)
    return top[1], f"最高驱动源 {top[0]} → {top[1]}V（{detail}）"


# ---------------------------------------------------------------- R1 电平域


def check_power_domain(nl: FrozenNetlist, kb: KnowledgeBase) -> list[Issue]:
    """R1：网络电压 vs 器件引脚绝对最大额定 / VDD 域。"""
    issues: list[Issue] = []

    for net, pins in sorted(nl.nets().items()):
        if net.upper().startswith(("GND", "VSS")):
            continue
        v, why = infer_net_voltage(net, nl, kb)
        if v is None:
            continue

        for p in pins:
            dev = nl.device_by_ref.get(p.ref)
            if dev is None or not dev.part:
                continue
            try:
                info = kb.require_device(dev.part)
            except KeyError:
                issues.append(
                    Issue(
                        rule="R1.unknown_device",
                        severity=WARN,
                        message=f"器件 {dev.part} 未在知识库登记，无法校验电平域",
                        ref=p.ref,
                        pin=p.number,
                        pin_name=p.name,
                        net=net,
                        evidence=[f"网络 {net} ≈ {v}V", "知识库 devices 表无此型号"],
                        suggestion=f"在 device_library.json 补录 {dev.part} 的 vdd / abs_max",
                        table_ref="device_library.json:devices",
                    )
                )
                continue

            # 电源脚接自己的电源轨是正常的，不参与判断
            if info.role_of(p.number) in ("power",):
                continue

            pin_limit = (info.pin_abs_max or {}).get(p.number, info.abs_max)
            limit_ref = (
                f"device_library.json:devices.{dev.part}.pin_abs_max.{p.number}"
                if pin_limit != info.abs_max
                else f"device_library.json:devices.{dev.part}.abs_max"
            )

            if v > pin_limit + 1e-9 and not info.tolerant(p.number):
                issues.append(
                    Issue(
                        rule="R1.abs_max",
                        severity=ERROR,
                        message=(
                            f"网络 {net} ({v}V) 超过 {dev.part} 引脚 {p.number} "
                            f"绝对最大额定 {pin_limit}V"
                        ),
                        ref=p.ref,
                        pin=p.number,
                        pin_name=p.name,
                        net=net,
                        evidence=[
                            why,
                            f"{dev.part} 引脚 {p.number} abs_max = {pin_limit}V",
                            f"该脚角色 = {info.role_of(p.number)}",
                            "超过 abs_max 时，电流经引脚上侧 ESD 二极管灌入 VDD 轨，"
                            "会把整条低压电源抬起来",
                        ],
                        suggestion="加电平转换器，或改用与 MCU 同电压域的同功能器件",
                        table_ref=limit_ref,
                    )
                )
            elif v > info.vdd + 1e-9 and not info.tolerant(p.number):
                issues.append(
                    Issue(
                        rule="R1.vdd_domain",
                        severity=ERROR,
                        message=(
                            f"网络 {net} ({v}V) 高于 {dev.part} 的 VDD 域 {info.vdd}V，"
                            "且该引脚非 5V 容忍"
                        ),
                        ref=p.ref,
                        pin=p.number,
                        pin_name=p.name,
                        net=net,
                        evidence=[
                            why,
                            f"{dev.part} VDD = {info.vdd}V",
                            f"引脚 {p.number} 不在 5V 容忍列表中",
                        ],
                        suggestion="加电平转换，或串联限流电阻并钳位到 VDD",
                        table_ref=f"device_library.json:devices.{dev.part}.vdd",
                    )
                )

    return issues


# ---------------------------------------------------------------- R2 复用冲突


def infer_roles(pin: Pin, nl: FrozenNetlist, kb: KnowledgeBase, _depth: int = 0) -> set[str]:
    """推断某引脚所在网络承担的全部接口角色。

    不能只看网络名（可能叫 NET_12）。做法：看网络上每个对端的器件引脚角色，
    遇到电阻/电容这类无源器件时穿透到另一侧。

    两条硬约束，否则会串味：
      · 电源/地网络不推断角色（电源脚不是信号脚）
      · 无源器件另一侧若是电源网，说明这是上拉/限流，到此为止 ——
        继续往电源网里走，会把同一电源上的所有信号网络串成一片
    """
    if pin.net is None or _depth > 3:
        return set()
    if kb.is_power_net(pin.net) or pin.net.upper().startswith(("GND", "VSS")):
        return set()

    roles: set[str] = set()
    for q in nl.nets().get(pin.net, []):
        if q.ref == pin.ref and q.number == pin.number:
            continue
        dev = nl.device_by_ref.get(q.ref)
        if dev is None or not dev.part:
            continue
        info = kb.device(dev.part)
        if info is None:
            continue
        role = info.role_of(q.number)
        if role is None:
            continue
        if role in PASSIVE_ROLES:
            for r2 in nl.pins_of(q.ref):
                if r2.number == q.number or r2.net is None:
                    continue
                # 另一侧是电源网 → 这是上拉/限流，不继续穿透
                if kb.is_power_net(r2.net) or r2.net.upper().startswith(("GND", "VSS")):
                    continue
                roles |= infer_roles(r2, nl, kb, _depth + 1)
            continue
        if role in ("nc", "power", "ground"):
            continue
        roles.add(role)
    return roles


# 只有这些「受限脚」才参与 R2.debug_pin 判断。
# 复用表里其它说明性文字（如 ADC 量程）不是限制，不能当误用抓。
RESTRICTED_SPECIAL_MARKERS = (
    "复位", "RESET", "使能", "ENABLE", "启动", "BOOT",
    "SWD", "JTAG", "调试", "下载",
)


def _is_restricted_special(special: str) -> bool:
    up = special.upper()
    return any(m.upper() in up for m in RESTRICTED_SPECIAL_MARKERS)


def _special_use_ok(p: Pin, special: str) -> bool:
    """判断特殊脚是否被「正常使用」而不是「误用」。

    NRST 接到复位网络、BOOT0 接到启动配置网络，都是正确设计，
    不能因为它是特殊脚就一律报错 —— 否则真问题会被假告警淹没。
    """
    net = (p.net or "").upper()
    name = (p.name or "").upper()
    if "复位" in special or "RESET" in special.upper():
        return "RST" in net or "RESET" in net
    if "使能" in special or "ENABLE" in special.upper():
        # 使能脚接电源/使能网络是正确设计（如 ESP8266 CHIP_EN 必须拉高）
        return net.startswith(("VDD", "VCC", "3V3", "PWR")) or "EN" in net
    if "启动" in special or "BOOT" in special.upper():
        # 启动配置脚接自己的配置网络、上拉/下拉或配置按键都是正确设计。
        # 只有接到无关功能网络（LED_STATUS / MOTOR_PWM 等）才算误用。
        return (
            "BOOT" in net
            or "STRAP" in net
            or net.startswith(("GPIO0", "GPIO2", "GPIO15"))
        )
    if "SWD" in special.upper() or "调试" in special:
        # 调试口只能是空置或接调试排针，绝不能接普通功能网络
        return net.startswith(("SWD", "SWCLK", "SWDIO", "JTAG")) or net in (
            "NC",
            "",
        )
    return False


def check_af_conflict(nl: FrozenNetlist, kb: KnowledgeBase) -> list[Issue]:
    """R2：调试口/启动脚被占 + 复用功能不支持 + 一引脚多用途。"""
    issues: list[Issue] = []

    for dev in nl.devices:
        if not dev.part:
            continue
        if not kb.mcu_table(dev.part):
            continue

        for p in nl.pins_of(dev.ref):
            # ---- 先查特殊脚：与是否推断出角色无关 ----
            # 顺序很重要：PA13 被接成 GPIO_SPARE1 时推断不出角色，
            # 若先按角色过滤就会漏掉最严重的一条。
            special = kb.mcu_pin_special(dev.part, p.name)
            if (
                special
                and _is_restricted_special(special)
                and p.net is not None
                and not _special_use_ok(p, special)
            ):
                issues.append(
                    Issue(
                        rule="R2.debug_pin",
                        severity=ERROR,
                        message=f"{p.name} 是 {special}，但被接成 {p.net}",
                        ref=p.ref,
                        pin=p.number,
                        pin_name=p.name,
                        net=p.net,
                        evidence=[
                            f"{dev.part} 的 {p.name} 标记为：{special}",
                            f"当前网络 = {p.net}",
                            "后果：板子焊好后无法下载程序 / 无法调试 / 无法进入下载模式",
                        ],
                        suggestion=f"把 {p.net} 挪到普通 GPIO；{p.name} 保持空置或按手册处理",
                        table_ref=f"mcu_af_table.json:mcus.{dev.part}.pins.{p.name}.special",
                    )
                )
                continue

            roles = infer_roles(p, nl, kb)
            # MCU 自己的电源/地脚不参与复用校验
            if p.name.upper().startswith(("VDD", "VSS", "VBAT", "VDDA", "VSSA", "VCC")):
                continue
            if not roles:
                continue

            # ---- 一个引脚被多个功能族要求 ----
            fams: dict[str, list[str]] = {}
            for r in roles:
                fam, _sig = ROLE_TO_FAMILY.get(r, (None, None))
                if fam:
                    fams.setdefault(fam, []).append(r)
            if len(fams) > 1:
                issues.append(
                    Issue(
                        rule="R2.af_conflict",
                        severity=ERROR,
                        message=(
                            f"{p.name} 所在网络 {p.net} 同时被 "
                            f"{' / '.join(sorted(roles))} 要求"
                        ),
                        ref=p.ref,
                        pin=p.number,
                        pin_name=p.name,
                        net=p.net,
                        evidence=[
                            f"该网络上的对端角色: {', '.join(sorted(roles))}",
                            f"涉及功能族: {', '.join(sorted(fams))}",
                            "同一时刻一个引脚只能承载一个复用功能",
                        ],
                        suggestion="把其中一个外设改到别的引脚，或确认网络是否画错",
                        table_ref=f"mcu_af_table.json:mcus.{dev.part}.pins.{p.name}",
                    )
                )
                continue

            # ---- 功能族在此引脚上是否可用 ----
            funcs = kb.mcu_pin_functions(dev.part, p.name)
            for r in sorted(roles):
                fam, sig = ROLE_TO_FAMILY.get(r, (None, None))
                if fam is None:
                    continue
                if not funcs:
                    issues.append(
                        Issue(
                            rule="R2.af_unknown",
                            severity=WARN,
                            message=f"{p.name} 在复用功能表中无记录，无法校验 {fam}",
                            ref=p.ref,
                            pin=p.number,
                            pin_name=p.name,
                            net=p.net or "",
                            evidence=[f"角色 {r} → 需要 {fam}/{sig}"],
                            suggestion=f"在 mcu_af_table.json 补录 {p.name} 的功能列表",
                            table_ref=f"mcu_af_table.json:mcus.{dev.part}.pins.{p.name}",
                        )
                    )
                    continue

                ok = False
                for f in funcs:
                    ff, fs = family_of_function(f)
                    if ff == fam and (sig is None or fs == sig):
                        ok = True
                        break
                if not ok:
                    cands = [f for f in funcs if family_of_function(f)[0] == fam]
                    issues.append(
                        Issue(
                            rule="R2.af_unsupported",
                            severity=ERROR,
                            message=f"{p.name} 不支持 {fam}/{sig}，但被用作 {r}",
                            ref=p.ref,
                            pin=p.number,
                            pin_name=p.name,
                            net=p.net or "",
                            evidence=[
                                f"网络 {p.net} 对端要求 {r} → 需要 {fam}/{sig}",
                                f"{dev.part}.{p.name} 可用: {', '.join(funcs)}",
                                (
                                    f"该脚上可用的 {fam} 功能只有: {', '.join(cands)}"
                                    if cands
                                    else f"该脚完全没有 {fam} 功能"
                                ),
                            ],
                            suggestion=f"换到支持 {fam}/{sig} 的引脚",
                            table_ref=f"mcu_af_table.json:mcus.{dev.part}.pins.{p.name}.functions",
                        )
                    )

    return issues


# ---------------------------------------------------------------- R3 上拉/悬空


def check_pullup(nl: FrozenNetlist, kb: KnowledgeBase) -> list[Issue]:
    """R3：开漏网络必须有上拉；明确标为 NC 的脚不得接网络。"""
    issues: list[Issue] = []

    for net, pins in sorted(nl.nets().items()):
        od: list[tuple[Pin, str]] = []
        has_pullup = False

        for p in pins:
            dev = nl.device_by_ref.get(p.ref)
            if dev is None or not dev.part:
                continue
            info = kb.device(dev.part)
            if info is None:
                continue
            role = info.role_of(p.number)
            if role in OPEN_DRAIN_ROLES:
                od.append((p, role))
            if role == "resistor":
                for q in nl.pins_of(p.ref):
                    if q.number != p.number and q.net and kb.is_power_net(q.net):
                        has_pullup = True

        if od and not has_pullup:
            p0 = od[0][0]
            names = sorted({r for _, r in od})
            issues.append(
                Issue(
                    rule="R3.missing_pullup",
                    severity=ERROR,
                    message=f"网络 {net} 承载开漏信号 ({', '.join(names)}) 但未找到上拉电阻",
                    ref=p0.ref,
                    pin=p0.number,
                    pin_name=p0.name,
                    net=net,
                    evidence=[
                        "开漏/双向引脚: "
                        + ", ".join(f"{p.ref}.{p.number}" for p, _ in od),
                        "全网络未找到任何一端接电源的电阻",
                        "开漏输出无上拉时无法输出高电平 → 通信必然失败或偶发失败",
                    ],
                    suggestion=f"为 {net} 增加上拉到对应电源轨的电阻，I²C 典型 2.2k~4.7k",
                    table_ref="device_library.json:devices.*.pin_roles",
                )
            )

    for p in nl.pins:
        dev = nl.device_by_ref.get(p.ref)
        if dev is None or not dev.part:
            continue
        info = kb.device(dev.part)
        if info is None or p.net is None:
            continue
        if info.role_of(p.number) == "nc":
            issues.append(
                Issue(
                    rule="R3.nc_connected",
                    severity=WARN,
                    message=f"{dev.part} 的 {p.number} 脚在知识库标为 NC，但接入了 {p.net}",
                    ref=p.ref,
                    pin=p.number,
                    pin_name=p.name,
                    net=p.net,
                    evidence=[
                        f"知识库: {dev.part} pin {p.number} → nc",
                        f"实际网表: 接了网络 {p.net}",
                    ],
                    suggestion="确认是知识库标错、还是画图多连了一根线",
                    table_ref=f"device_library.json:devices.{dev.part}.pin_roles",
                )
            )

    return issues


# ---------------------------------------------------------------- 汇总


ALL_RULES = (
    ("R1.power_domain", check_power_domain),
    ("R2.af_conflict", check_af_conflict),
    ("R3.pullup", check_pullup),
)


def run_all(nl: FrozenNetlist, kb: KnowledgeBase) -> list[Issue]:
    out: list[Issue] = []
    for _, fn in ALL_RULES:
        out.extend(fn(nl, kb))
    return out


def coverage(nl: FrozenNetlist, kb: KnowledgeBase) -> dict[str, int]:
    """知识库覆盖率 —— 用来避免「没数据所以没告警」的假绿灯。"""
    known = unknown = 0
    for p in nl.pins:
        dev = nl.device_by_ref.get(p.ref)
        if dev is None or not dev.part:
            unknown += 1
            continue
        info = kb.device(dev.part)
        if info is None or info.role_of(p.number) is None:
            unknown += 1
        else:
            known += 1
    return {"known": known, "unknown": unknown, "total": known + unknown}