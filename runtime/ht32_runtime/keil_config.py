"""Keil 工程调试器配置的读与写（Options for Target → Debug 的落盘形态）。

调试器选择在 Keil 工程里同时落在两个文件：

- ``.uvprojx``：``<DebugOption><TargetDlls><Driver>``（调试驱动）与
  ``<Utilities><Flash2>``（烧录驱动）
- ``.uvoptx``：``<DebugOpt><pMon>``（调试 DLL）与 ``<TargetDriverDllRegistry>`` 里
  对应驱动的参数串（探针序列号 ``-U``、速率 ``-TC``、Flash 算法 ``-FO/-FF/-FS/-FL/-FP``）

本模块只做**定向改写**（正则命中这几处后替换），不重排整个 XML——uvoptx 由 uVision
生成，整体重写容易把用户其它选项弄乱。改写前自动留 ``.bak-<时间戳>`` 备份。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import re
import shutil

import xml.etree.ElementTree as ET


class KeilConfigError(Exception):
    """工程配置不满足改写前提（缺 uvoptx / 缺可复用调试参数 / 驱动不可用）。"""


@dataclass(frozen=True)
class Driver:
    name: str
    label: str
    pmon: str            # uvoptx <pMon> / uvprojx <Driver>、<Flash2>
    key: str             # TargetDriverDllRegistry 里的 <Key>
    dll_names: tuple[str, ...]
    head: str            # 驱动专属参数前缀（到 -N00(...) 之前）
    any_probe: str       # 不指定序列号时驱动接受的占位（CMSIS-DAP 用 -UAny，J-Link 留空）


DRIVERS: dict[str, Driver] = {
    "cmsis-dap": Driver(
        name="cmsis-dap",
        label="CMSIS-DAP（e-Link32 / e-Link32 Pro / 其它 CMSIS-DAP 探针）",
        pmon=r"BIN\CMSIS_AGDI.dll",
        key="CMSIS_AGDI",
        dll_names=("CMSIS_AGDI.dll",),
        head='-X"Any" -UAny -O206 -S0 -C0 -P00',
        any_probe="-UAny",
    ),
    "jlink": Driver(
        name="jlink",
        label="J-Link（Keil 的 J-LINK / J-TRACE Cortex 驱动）",
        # Keil 的 J-Link 驱动装在 ARM\Segger\，pMon 是相对 ARM\ 的路径；
        # 写成 BIN\JL2CM3.dll 会让 UV4 报 Cannot load driver。
        pmon=r"Segger\JL2CM3.dll",
        key="JL2CM3",
        dll_names=("JL2CM3.dll",),
        head="-O78 -S0 -A0 -C0 -JU1 -JI127.0.0.1 -JP0 -RST0",
        any_probe="",
    ),
}

# 用户口径 -> 规范名（elink32 就是 CMSIS-DAP，不单列驱动）
ALIASES = {
    "cmsis-dap": "cmsis-dap", "cmsis_dap": "cmsis-dap", "cmsisdap": "cmsis-dap",
    "cmsis": "cmsis-dap", "elink": "cmsis-dap", "e-link": "cmsis-dap",
    "elink32": "cmsis-dap", "e-link32": "cmsis-dap", "e-link32-pro": "cmsis-dap",
    "jlink": "jlink", "j-link": "jlink", "segger": "jlink",
}

_N00_RE = re.compile(r"-N00\(")
_TC_RE = re.compile(r"-TC(\d+)")
_U_RE = re.compile(r"-U(\S+)")
_PMON_RE = re.compile(r"<pMon>.*?</pMon>", re.S)
_FLASH2_RE = re.compile(r"<Flash2>.*?</Flash2>", re.S)
_DRIVER_RE = re.compile(r"<Driver>.*?</Driver>", re.S)
_REGISTRY_RE = re.compile(r"<TargetDriverDllRegistry>.*?</TargetDriverDllRegistry>", re.S)


def normalize(name: str) -> str:
    key = "-".join(name.strip().lower().replace("_", "-").split())
    if key in ALIASES:
        return ALIASES[key]
    # 宽松匹配：用户常说「J-Link」「SEGGER 那个 JLink」「e-Link32 Pro 仿真器」
    if "jlink" in key or "j-link" in key or "segger" in key:
        return "jlink"
    if "cmsis" in key or "elink" in key or "e-link" in key or "htlink" in key:
        return "cmsis-dap"
    raise KeilConfigError(f"未知调试器 {name!r}；可选 cmsis-dap（含 e-Link32 Pro）或 jlink")


def _read(path: Path) -> tuple[str, bool]:
    raw = path.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    return text, bom


def _write(path: Path, text: str, bom: bool) -> None:
    data = text.encode("utf-8")
    if bom:
        data = b"\xef\xbb\xbf" + data
    path.write_bytes(data)


def uvoptx_for(uvprojx: Path) -> Path:
    return uvprojx.with_suffix(".uvoptx")


def _registry_name(text: str, key: str) -> str:
    """取 uvoptx 里某个驱动的参数串（<SetRegEntry> ... <Key>K</Key> ... <Name>N</Name>）。"""
    pattern = re.compile(
        r"<SetRegEntry>\s*<Number>\d+</Number>\s*<Key>" + re.escape(key) + r"</Key>\s*<Name>(.*?)</Name>",
        re.S)
    match = pattern.search(text)
    return match.group(1) if match else ""


def _first_registry_name(text: str) -> tuple[str, str]:
    """任一驱动的参数串（用来复用 Flash 算法与 SWD 目标参数）。"""
    match = re.search(
        r"<SetRegEntry>\s*<Number>\d+</Number>\s*<Key>(.*?)</Key>\s*<Name>(.*?)</Name>", text, re.S)
    return (match.group(1), match.group(2)) if match else ("", "")


def _parse_info(project_text: str, option_text: str, uvprojx: Path, uvoptx: Path) -> dict[str, object]:
    info: dict[str, object] = {
        "uvprojx": str(uvprojx), "uvoptx": str(uvoptx) if uvoptx.is_file() else None,
        "pmon": None, "driver": None, "flash_driver": None,
        "registry_keys": [], "speed_khz": None, "probe_serial": None,
    }
    if match := _FLASH2_RE.search(project_text or ""):
        info["flash_driver"] = match.group(0)[len("<Flash2>"):-len("</Flash2>")]
    # <Driver> 在 TargetDlls 里；工程里可能还有别的 <Driver>，取第一个即可（Keil 只写一个）
    if match := _DRIVER_RE.search(project_text or ""):
        info["driver"] = match.group(0)[len("<Driver>"):-len("</Driver>")]
    if match := _PMON_RE.search(option_text or ""):
        info["pmon"] = match.group(0)[len("<pMon>"):-len("</pMon>")]
    if registry := _REGISTRY_RE.search(option_text or ""):
        info["registry_keys"] = re.findall(r"<Key>(.*?)</Key>", registry.group(0))
    name = _registry_name(option_text, "CMSIS_AGDI") or _registry_name(option_text, "JL2CM3") or _first_registry_name(option_text)[1]
    if speed := _TC_RE.search(name):
        info["speed_khz"] = int(speed.group(1)) // 1000
    if serial := _U_RE.search(name):
        info["probe_serial"] = None if serial.group(1).lower() == "any" else serial.group(1)
    return info


def read_config(uvprojx: Path) -> dict[str, object]:
    """读当前工程里的调试器配置（不修改任何文件）。"""
    return _parse_info(
        _read(uvprojx)[0] if uvprojx.is_file() else "",
        _read(uvoptx_for(uvprojx))[0] if uvoptx_for(uvprojx).is_file() else "",
        uvprojx, uvoptx_for(uvprojx))


def _build_name(driver: Driver, tail: str, *, speed_khz: int | None, probe_serial: str | None) -> str:
    head = driver.head
    if probe_serial:
        if driver.any_probe and driver.any_probe in head:
            head = head.replace(driver.any_probe, f"-U{probe_serial}")
        else:
            head = f"-U{probe_serial} {head}"
    elif driver.any_probe and "-U" not in head:
        head = f"{driver.any_probe} {head}"
    if speed_khz:
        if _TC_RE.search(tail):
            tail = _TC_RE.sub(lambda _m: f"-TC{speed_khz * 1000}", tail, count=1)
        else:
            tail = f"-TC{speed_khz * 1000} {tail}"
    return f"{head} {tail}".strip()


_CONTAINERS: dict[str, tuple[str, ...]] = {
    "Driver": ("TargetDlls", "DebugOption"),
    "Flash2": ("Utilities",),
    "pMon": ("DebugOpt",),
}


def _insert_block(text: str, tag: str, block: str) -> str:
    """缺失节点时按 Keil 的父子结构插入（下次 Keil 保存会补齐顺序）。"""
    containers = _CONTAINERS.get(tag, ())
    for container in containers:
        close_tag = f"</{container}>"
        if close_tag in text:
            return text.replace(close_tag, block + close_tag, 1)
        open_tag = f"<{container}>"
        if open_tag in text:
            return text.replace(open_tag, open_tag + block, 1)
    if containers and "</TargetOption>" in text:
        wrapped = f"<{containers[0]}>{block}</{containers[0]}>"
        return text.replace("</TargetOption>", wrapped + "</TargetOption>", 1)
    return text + block


def _set_block(text: str, pattern: re.Pattern[str], tag: str,
               value: str) -> tuple[str, bool]:
    """写入 ``<tag>value</tag>``：命中则替换，缺失则插入。返回 (text, 是否本来就有)。"""
    block = f"<{tag}>{value}</{tag}>"
    if pattern.search(text):
        return pattern.sub(lambda _m: block, text, count=1), True
    return _insert_block(text, tag, block), False


def _first_block(pattern: re.Pattern[str], text: str) -> str:
    match = pattern.search(text)
    return match.group(0) if match else ""


def _replace_registry(text: str, driver: Driver, name: str) -> tuple[str, bool]:
    """把 driver.key 的参数串换成 name；没有该条目就在注册表末尾插一条。"""
    pattern = re.compile(
        r"(<SetRegEntry>\s*<Number>\d+</Number>\s*<Key>" + re.escape(driver.key) +
        r"</Key>\s*<Name>)(.*?)(</Name>)", re.S)
    if pattern.search(text):
        return pattern.sub(lambda m: m.group(1) + name + m.group(3), text, count=1), True
    entry = (f"        <SetRegEntry>\n          <Number>0</Number>\n"
             f"          <Key>{driver.key}</Key>\n          <Name>{name}</Name>\n"
             f"        </SetRegEntry>\n")
    if registry := _REGISTRY_RE.search(text):
        block = registry.group(0)
        patched = block.replace("</TargetDriverDllRegistry>", entry + "      </TargetDriverDllRegistry>")
        return text[:registry.start()] + patched + text[registry.end():], True
    # 连注册表都没有：插在 </DebugOpt> 之后（Keil 接受这种结构，下次保存会补齐）
    if "</DebugOpt>" in text:
        return text.replace("</DebugOpt>",
                            "</DebugOpt>\n      <TargetDriverDllRegistry>\n"
                            + entry + "      </TargetDriverDllRegistry>", 1), True
    return text, False


def switch(uvprojx: Path, debugger: str, *, speed_khz: int | None = None,
           probe_serial: str | None = None, dry_run: bool = False) -> dict[str, object]:
    """把工程的调试器切换为指定驱动，返回改动前后的关键字段。

    只改「调试驱动 / 烧录驱动 / pMon / 该驱动的参数串」四处，其余选项原样保留；
    探针序列号与速率会写进参数串，但 Keil 的 Debug → Settings 仍是最终确认点。
    """
    driver = DRIVERS[normalize(debugger)]
    uvoptx = uvoptx_for(uvprojx)
    if not uvprojx.is_file():
        raise KeilConfigError(f"工程文件不存在: {uvprojx}")
    if not uvoptx.is_file():
        raise KeilConfigError(
            f"工程没有 {uvoptx.name}：先在 Keil 里打开工程、按 Options for Target → OK 保存一次"
            "（.uvoptx 由 Keil 生成），再切换调试器")
    before = read_config(uvprojx)
    project_text, project_bom = _read(uvprojx)
    option_text, option_bom = _read(uvoptx)

    key, existing = _first_registry_name(option_text)
    if not existing:
        raise KeilConfigError(
            f"{uvoptx.name} 里没有可复用的调试参数（缺 <TargetDriverDllRegistry>）："
            "在 Keil 里打开 Options for Target → Debug 选一次驱动并保存后再试")
    # 只复用 -N00(...) 之后的目标/Flash 算法参数；驱动前缀由目标驱动自己的格式给
    tail = existing[existing.index("-N00("):] if "-N00(" in existing else existing
    name = _build_name(driver, tail, speed_khz=speed_khz, probe_serial=probe_serial)

    new_project, _ = _set_block(project_text, _DRIVER_RE, "Driver", driver.pmon)
    new_project, _ = _set_block(new_project, _FLASH2_RE, "Flash2", driver.pmon)
    new_option, _ = _set_block(option_text, _PMON_RE, "pMon", driver.pmon)
    new_option, _ = _replace_registry(new_option, driver, name)

    changed: list[str] = []
    if _first_block(_DRIVER_RE, project_text) != _first_block(_DRIVER_RE, new_project):
        changed.append("uvprojx:<DebugOption><TargetDlls><Driver>")
    if _first_block(_FLASH2_RE, project_text) != _first_block(_FLASH2_RE, new_project):
        changed.append("uvprojx:<Utilities><Flash2>")
    if _first_block(_PMON_RE, option_text) != _first_block(_PMON_RE, new_option):
        changed.append("uvoptx:<pMon>")
    if _registry_name(option_text, driver.key) != name:
        changed.append(f"uvoptx:<TargetDriverDllRegistry>[{driver.key}]")

    for text, label in ((new_project, uvprojx.name), (new_option, uvoptx.name)):
        try:
            ET.fromstring(text)
        except ET.ParseError as error:  # 理论上不会发生；宁可拒绝写坏工程
            raise KeilConfigError(f"改写后的 {label} 不是合法 XML（{error}），已放弃写入") from error

    backup = None
    if not dry_run and changed:
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        backup = uvoptx.with_name(f"{uvoptx.name}.bak-{stamp}")
        shutil.copy2(uvoptx, backup)
        shutil.copy2(uvprojx, backup.with_name(f"{uvprojx.name}.bak-{stamp}"))
        _write(uvprojx, new_project, project_bom)
        _write(uvoptx, new_option, option_bom)

    after = _parse_info(new_project, new_option, uvprojx, uvoptx)
    return {
        "debugger": driver.name,
        "label": driver.label,
        "dry_run": dry_run,
        "changed": changed,
        "before": before,
        "after": after,
        "backup": str(backup) if backup else None,
        "registry_name": name,
    }


def missing_driver_files(uv4_exe: str | Path | None, debugger: str) -> list[str]:
    """Keil 安装目录里缺哪些驱动 DLL（J-Link 的 JL2CM3.dll 不在 ARM\\BIN 而在 ARM\\Segger）。"""
    driver = DRIVERS[normalize(debugger)]
    if not uv4_exe:
        return []
    root = Path(uv4_exe).resolve().parent.parent
    search_dirs = (root / "ARM" / "BIN", root / "ARM" / "Segger", root / "BIN")
    found = {name.lower() for directory in search_dirs if directory.is_dir()
             for name in (path.name for path in directory.iterdir() if path.is_file())}
    return [name for name in driver.dll_names if name.lower() not in found]


def available(uv4_exe: str | Path | None) -> dict[str, object]:
    """本机 Keil 里可用于切换的驱动（装没装 DLL）。没配 uv4_exe 时 installed=None（未知，不谎报已装）。"""
    report: dict[str, object] = {}
    for name, driver in DRIVERS.items():
        if not uv4_exe:
            report[name] = {"label": driver.label, "pmon": driver.pmon, "installed": None, "missing": [],
                            "hint": "未配置 tools.uv4_exe，无法校验 Keil 驱动是否安装"}
            continue
        missing = missing_driver_files(uv4_exe, name)
        report[name] = {"label": driver.label, "pmon": driver.pmon,
                        "installed": not missing, "missing": missing}
    return report


_JI_DEVICE_RE = re.compile(r'(Device\s*=\s*)("?)ARM7\2', re.I)
_TARGET_DEVICE_RE = re.compile(r"<Device>(.*?)</Device>", re.S)

# 器件名 → Cortex 内核名（J-Link 的 [FLASH] Device 要写内核名而不是 ARM7）。
# 依据 ht32-wiki 的芯片页：M4=F49x；M3=F123xx 与旧款 F165x/F1755/F1765/F2755；
# F675x 为 Cortex-M33；其余 HT32F/HT32L 均为 M0+。无法识别时返回 None（不猜）。
_CORTEX_BY_PREFIX: tuple[tuple[str, str], ...] = (
    ("HT32F490", "Cortex-M4"), ("HT32F491", "Cortex-M4"), ("HT32F493", "Cortex-M4"),
    ("HT32F12345", "Cortex-M3"), ("HT32F12364", "Cortex-M3"), ("HT32F12365", "Cortex-M3"),
    ("HT32F12366", "Cortex-M3"), ("HT32F22366", "Cortex-M3"),
    ("HT32F165", "Cortex-M3"), ("HT32F1755", "Cortex-M3"), ("HT32F1765", "Cortex-M3"),
    ("HT32F2755", "Cortex-M3"),
    ("HT32F675", "Cortex-M33"),
)
_CORTEX_M0P_PREFIXES = ("HT32F", "HT32L")


def _kernel_for_device(device: str) -> str | None:
    """按器件名推断 J-Link 应写的 Cortex 内核名；识别不了返回 None。"""
    name = (device or "").strip().upper()
    for prefix, kernel in _CORTEX_BY_PREFIX:
        if name.startswith(prefix):
            return kernel
    if name.startswith(_CORTEX_M0P_PREFIXES):
        return "Cortex-M0+"
    return None


def _target_device(uvprojx: Path) -> str:
    try:
        text = uvprojx.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    match = _TARGET_DEVICE_RE.search(text)
    return match.group(1).strip() if match else ""


def repair_jlink_settings(uvprojx: Path) -> dict[str, object]:
    """把 JLinkSettings.ini 里被 Keil 写坏的 ``Device="ARM7"`` 改回内核名（幂等）。

    保留原文件的引号风格与行尾；改写前留 ``.bak-<时间戳>`` 备份。
    返回 ``{"fixed", "device", "kernel", "path", "backup", "reason"}``，reason 说明为何未改。
    """
    ini = uvprojx.parent / "JLinkSettings.ini"
    report: dict[str, object] = {"fixed": False, "device": None, "kernel": None,
                                 "path": str(ini), "backup": None, "reason": ""}
    if not ini.is_file():
        report["reason"] = "无 JLinkSettings.ini"
        return report
    try:
        text = ini.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        report["reason"] = f"读不了 {ini.name}：{error}"
        return report
    if not _JI_DEVICE_RE.search(text):
        report["reason"] = "Device 不是 ARM7，无需修正"
        return report
    device = _target_device(uvprojx)
    kernel = _kernel_for_device(device)
    report["device"] = device or None
    report["kernel"] = kernel
    if not kernel:
        report["reason"] = f"无法从器件名 {device or '(空)'} 推断内核，请手动把 Device 改为内核名"
        return report
    fixed = _JI_DEVICE_RE.sub(lambda m: f'{m.group(1)}"{kernel}"', text, count=1)
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    backup = ini.with_name(f"{ini.name}.bak-{stamp}")
    try:
        shutil.copy2(ini, backup)
        ini.write_text(fixed, encoding="utf-8")
    except OSError as error:
        report["reason"] = f"写 {ini.name} 失败：{error}"
        return report
    report.update(fixed=True, backup=str(backup))
    return report


def jlink_settings_ini_issue(uvprojx: Path) -> str | None:
    """检查 JLinkSettings.ini 是否被 Keil 写坏了 [FLASH] Device（HT32 器件被写成 ARM7）。

    实测：Keil 的 JL2CM3.dll 生成 JLinkSettings.ini 时把 HT32F50452 写成
    Device="ARM7"，J-Link 首次烧录即报 ARM7 is not supported via SWD /
    Target DLL has been cancelled；手改成内核名（如 Cortex-M0+）后立即通过。
    返回告警文案；无文件或未见 ARM7 时返回 None。
    """
    ini = uvprojx.parent / "JLinkSettings.ini"
    if not ini.is_file():
        return None
    try:
        text = ini.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    if not re.search(r'Device\s*=\s*"?ARM7"?', text, re.I):
        return None
    return (f"{ini.name} 的 [FLASH] Device 被写成 \"ARM7\"（Keil 的 JL2CM3.dll 给 HT32 "
            "器件生成的错误值，首次烧录会报 ARM7 is not supported via SWD / "
            "Target DLL has been cancelled）：请把该文件的 Device 改为内核名"
            "（M0+ 系列写 Cortex-M0+，M3 写 Cortex-M3，M4 写 Cortex-M4）后重试；"
            f"文件位于 {ini}")
