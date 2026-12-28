from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .process import console_encoding
from .version import skill_version


def _existing(configured: str | None, names: tuple[str, ...]) -> str | None:
    if configured and Path(configured).is_file():
        return str(Path(configured).resolve())
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return None


def find_uv4(configured: str | None) -> str | None:
    return _existing(configured, ("UV4.exe",))


def _windows_file_version(path: str) -> str | None:
    """读 PE 文件版本（纯标准库 ctypes）；非 Windows 或读取失败返回 None。"""
    if os.name != "nt":
        return None
    try:
        import ctypes

        size = ctypes.windll.version.GetFileVersionInfoSizeW(str(path), None)
        if not size:
            return None
        buffer = ctypes.create_string_buffer(size)
        if not ctypes.windll.version.GetFileVersionInfoW(str(path), 0, size, buffer):
            return None
        pointer = ctypes.c_void_p()
        length = ctypes.c_uint()
        if not ctypes.windll.version.VerQueryValueW(
                buffer, "\\", ctypes.byref(pointer), ctypes.byref(length)):
            return None

        class FixedFileInfo(ctypes.Structure):
            _fields_ = [
                ("dwSignature", ctypes.c_uint32), ("dwStrucVersion", ctypes.c_uint32),
                ("dwFileVersionMS", ctypes.c_uint32), ("dwFileVersionLS", ctypes.c_uint32),
                ("dwProductVersionMS", ctypes.c_uint32), ("dwProductVersionLS", ctypes.c_uint32),
                ("dwFileFlagsMask", ctypes.c_uint32), ("dwFileFlags", ctypes.c_uint32),
                ("dwFileOS", ctypes.c_uint32), ("dwFileType", ctypes.c_uint32),
                ("dwFileSubtype", ctypes.c_uint32), ("dwFileDateMS", ctypes.c_uint32),
                ("dwFileDateLS", ctypes.c_uint32),
            ]

        info = ctypes.cast(pointer, ctypes.POINTER(FixedFileInfo)).contents
        return (f"{info.dwFileVersionMS >> 16}.{info.dwFileVersionMS & 0xFFFF}."
                f"{info.dwFileVersionLS >> 16}.{info.dwFileVersionLS & 0xFFFF}")
    except (OSError, AttributeError, ValueError):
        return None


def uv4_info(uv4: str | None) -> dict[str, object]:
    """UV4 可用性 + 文件版本（project-context 第 7 节的 keil_version 来源）。"""
    return {"available": uv4 is not None, "path": uv4,
            "version": _windows_file_version(uv4) if uv4 else None}


def armcc_info(uv4: str | None) -> dict[str, object]:
    """定位 UV4 同目录下的 ARMCC 并取版本；取不到时给出原因（不编造）。"""
    armcc = None
    if uv4:
        root = Path(uv4).resolve().parent.parent
        candidate = root / "ARM" / "ARMCC" / "bin" / "armcc.exe"
        if candidate.is_file():
            armcc = str(candidate)
    if not armcc:
        return {"available": False, "path": None, "version": None,
                "reason": "未找到 <Keil>/ARM/ARMCC/bin/armcc.exe"}
    for flag in ("--vsn", "--version"):
        try:
            completed = subprocess.run([armcc, flag], capture_output=True, text=True,
                                       encoding=console_encoding(), errors="replace",
                                       timeout=10, shell=False)
        except (OSError, subprocess.TimeoutExpired):
            continue
        text = (completed.stdout or "") + (completed.stderr or "")
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        line = next((ln for ln in lines if "ARM Compiler" in ln), None)
        if line is None and lines:
            line = lines[0]
        if line:
            return {"available": True, "path": armcc,
                    "version": re.sub(r"^(Component|Product):\s*", "", line),
                    "reason": None}
    return {"available": False, "path": armcc, "version": None,
            "reason": "armcc 未返回版本（--vsn/--version 均无输出）"}


def find_jlink_tools(tools: dict[str, str | None]) -> dict[str, str | None]:
    return {
        "commander": _existing(tools.get("jlink_exe"), ("JLink.exe",)),
        "gdb_server": _existing(tools.get("jlink_gdb_server_exe"), ("JLinkGDBServerCL.exe", "JLinkGDBServerCLExe")),
        "rtt_client": _existing(tools.get("jlink_rtt_client_exe"), ("JLinkRTTClient.exe",)),
    }


def keil_jlink_dll(uv4: str | None, jlink_commander: str | None) -> dict[str, object]:
    """Keil `ARM\\Segger\\JLinkARM.dll` 与独立 J-Link 软件的版本是否匹配。

    HT32_J-Link_Plugin 只装 `JL2CM3.dll`，不会更新 Keil 里的 `JLinkARM.dll`；
    旧版 DLL 不认识新探针固件，Keil 调试/烧录会报
    `SWD interface is not supported` / `Unable to retrieve firmware info`。
    这里只做检测与提示，不自动覆盖文件（改 Keil 安装目录需用户确认）。
    """
    keil_dll = None
    if uv4:
        candidate = Path(uv4).resolve().parent.parent / "ARM" / "Segger" / "JLinkARM.dll"
        if candidate.is_file():
            keil_dll = candidate
    segger_dll = None
    if jlink_commander:
        candidate = Path(jlink_commander).resolve().parent / "JLinkARM.dll"
        if candidate.is_file():
            segger_dll = candidate
    keil_version = _windows_file_version(str(keil_dll)) if keil_dll else None
    segger_version = _windows_file_version(str(segger_dll)) if segger_dll else None
    status = "unknown"
    if keil_version and segger_version:
        status = "outdated" if _version_key(keil_version) < _version_key(segger_version) else "ok"
    elif keil_version:
        status = "keil-only"
    return {"keil_path": str(keil_dll) if keil_dll else None,
            "keil_version": keil_version,
            "segger_path": str(segger_dll) if segger_dll else None,
            "segger_version": segger_version,
            "status": status}


def _keil_root_from_uv4(uv4_exe: str | None) -> Path | None:
    """由 uv4_exe（.../UV4/UV4.exe）推出 Keil 根目录。"""
    if not uv4_exe:
        return None
    p = Path(uv4_exe)
    return p.parent.parent if p.parent.name.upper() == "UV4" else p.parent


def _rtepath_dirs(keil_root: Path) -> list[Path]:
    """读 <Keil 根>/TOOLS.INI 的 RTEPATH（Keil 自定义 Packs 存放目录）。"""
    out: list[Path] = []
    for ini in (keil_root / "TOOLS.INI", keil_root / "UV4" / "TOOLS.INI"):
        if not ini.is_file():
            continue
        try:
            text = ini.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        m = re.search(r'^\s*RTEPATH\s*=\s*"?([^"\r\n]+)"?', text, re.I | re.M)
        if not m:
            continue
        raw = m.group(1).strip()
        for var in ("$TOOLS$", "$TOOLS", "%TOOLS%"):
            raw = raw.replace(var, str(keil_root))
        if raw:
            out.append(Path(raw))
    return out


def find_ht32_dfp(uv4_exe: str | None = None) -> list[str]:
    """查找已安装的 HT32 DFP（`HT32*DFP*`）。

    候选按优先级：配置的 uv4_exe 所在 Keil 根下的 `Arm/Packs` 与 `ARM/PACK`
    （覆盖非默认安装路径 / 多版本共存机）→ 该 Keil 根 `TOOLS.INI` 的 RTEPATH
    （Keil 自定义 Packs 目录）→ 用户目录 `%LOCALAPPDATA%/Arm/Packs/Holtek`
    → 默认 `C:/Keil_v5/ARM/PACK/Holtek`。
    """
    candidates: list[Path] = []
    keil_root = _keil_root_from_uv4(uv4_exe)
    if keil_root is not None:
        candidates += [
            keil_root / "Arm" / "Packs" / "Holtek",
            keil_root / "ARM" / "PACK" / "Holtek",
            keil_root / "ARM" / "Packs" / "Holtek",
        ]
        candidates += [rte / "Holtek" for rte in _rtepath_dirs(keil_root)]
    candidates += [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Arm" / "Packs" / "Holtek",
        Path("C:/Keil_v5/ARM/PACK/Holtek"),
    ]
    found: list[str] = []
    seen: set[str] = set()
    for cand in candidates:
        try:
            if not cand.is_dir():
                continue
            for path in sorted(cand.glob("HT32*DFP*")):
                key = str(path).lower()
                if key not in seen:
                    seen.add(key)
                    found.append(str(path))
        except OSError:
            continue
    return found


VERSION_ONLY_RE = re.compile(r"^\d+(?:\.\d+){1,3}$")
# 只锚定结尾（配 search）：允许 <Vendor>. 前缀，取名称里最后一个 *DFP（+可选版本）
DFP_NAME_RE = re.compile(r"(?P<pack>[A-Za-z0-9_]*DFP)(?:[.\-_]?(?P<version>\d+(?:\.\d+){1,3}))?$")
PDSC_RELEASE_RE = re.compile(r"<release[^>]*\bversion=\"(?P<version>\d+(?:\.\d+){1,3})\"", re.I)


def _dfp_version_from_dir(p: Path) -> str:
    """Keil 展开目录 `<Pack>/` 本身不带版本：取版本子目录（1.0.78）或 pdsc 的 release 版本。"""
    try:
        versions = [c.name for c in p.iterdir() if c.is_dir() and VERSION_ONLY_RE.match(c.name)]
    except OSError:
        versions = []
    if versions:
        return max(versions, key=_version_key)
    try:
        pdsc = next(iter(p.glob("*.pdsc")), None)
        if pdsc is not None:
            m = PDSC_RELEASE_RE.search(pdsc.read_text(encoding="utf-8", errors="replace"))
            if m:
                return m.group("version")
    except OSError:
        pass
    return ""


def parse_dfp_pack(path: str) -> dict[str, str]:
    """把 Keil pack 目录/文件名解析为 {pack, version}（拿不到版本则 version=""）。

    兼容四种形态：Keil 展开目录 `<...>/Holtek/<Pack>/<x.y.z>`、
    展开目录但版本在子目录里 `<...>/Holtek/<Pack>/1.0.78/`（本机 Keil 的 DFP 就是这种）、
    版本嵌在名称里 `<...>/Holtek/<Pack>.<x.y.z>`、以及 `.Download` 缓存文件
    `<Vendor>.<Pack>.<x.y.z>.pack`（去掉 vendor 前缀与 .pack 后缀）。
    """
    p = Path(path)
    name, version = p.name, ""
    if VERSION_ONLY_RE.match(name) and p.parent.name:
        name, version = p.parent.name, name
    name = re.sub(r"\.pack$", "", name, flags=re.I)
    m = DFP_NAME_RE.search(name)          # search：允许 <Vendor>. 前缀
    if not m:
        return {"pack": name, "version": version}
    version = version or (m.group("version") or "")
    if not version and p.is_dir():
        version = _dfp_version_from_dir(p)
    return {"pack": m.group("pack"), "version": version}


def _version_key(text: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", text or "")[:3])


def dfp_name(pack_id: str) -> str:
    """从 pack id 取纯 DFP 名：`Holtek.HT32F490x1_DFP.1.0.1` → `HT32F490x1_DFP`。

    工程 manifest 的 `pack.id` 带 vendor 前缀、甚至把版本号也缀在名字后面，
    而 Keil 安装目录只有 `<Vendor>/<Pack>`；直接按第一个点切会留下
    `HT32F490x1_DFP.1.0.1`，和目录名 `HT32F490x1_DFP` 永远比不上（已装也报 missing）。
    """
    text = re.sub(r"\.pack$", "", str(pack_id or "").strip(), flags=re.I)
    m = DFP_NAME_RE.search(text)
    return m.group("pack") if m else text


def dfp_requirement_status(installed: list[dict[str, str]],
                           requirement: dict[str, str] | None) -> dict[str, str] | None:
    """已装 DFP 是否满足工程要求（用户口径 2026-10-18：同版本或更高即可）。

    status：ok / below-minimum（装了但低于要求）/ missing（没装）。
    """
    if not requirement:
        return None
    pack = str(requirement.get("pack") or "")
    name = dfp_name(pack)
    minimum = str(requirement.get("min_version") or "")
    matched = [i for i in installed
               if i.get("version") and dfp_name(i.get("pack", "")).lower() == name.lower()]
    best = max(matched, key=lambda i: _version_key(i["version"]), default=None)
    if best is None:
        status = "missing"
    elif minimum and _version_key(best["version"]) < _version_key(minimum):
        status = "below-minimum"
    else:
        status = "ok"
    return {"pack": pack, "name": name, "min_version": minimum, "status": status,
            "installed": best["version"] if best else "",
            "bundled": str(requirement.get("bundled_file") or ""),
            "note": "同版本或更高均可；安装包随工程提供（见工程 README「前置条件」）"}


def read_dfp_requirement(project) -> dict[str, str] | None:
    """从工程 manifest/project-lock.json 读随包 DFP 要求（pack / 最低版本 / 随包文件）。"""
    if not project:
        return None
    lock = Path(project) / "manifest" / "project-lock.json"
    try:
        data = json.loads(lock.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    pack = data.get("pack") or {}
    requires = data.get("requires") or {}
    pack_id = pack.get("id") or requires.get("pack") or ""
    if not pack_id:
        return None
    return {"pack": pack_id,
            "min_version": pack.get("min_version") or requires.get("pack_min_version") or "",
            "bundled_file": pack.get("file") or ""}


# Holtek 自家调试器（e-Link32 Pro / e-Link 的 CMSIS-DAP 接口）。
# VID_04D9 是合泰通用 VID（键鼠等外设也用），故按「VID+PID」精确匹配，
# 避免把合泰键鼠误判成调试器；这两个 PID 的 WinUSB 接口在 Windows 里
# 显示为 "Holtek(WinUSB) CMSIS-DAP"，但 HID 固件模式下接口名是通用的
# "USB 输入设备 / HID-compliant vendor-defined device + USB 串行设备"。
HOLTEK_DAP_IDS = ("vid_04d9&pid_802f", "vid_04d9&pid_807c")

_MARKERS = ("cmsis-dap", "daplink", "dap-link", "e-link", "ulink",
            "vid_0d28", "vid_c251", "vid_1241") + HOLTEK_DAP_IDS

# 探测专用的 WQL 过滤：只取 DAP 候选，避免一次拉全量 Win32_PnPEntity。
# 实机反馈：机器上 PnP 设备多或 PowerShell 冷启动时，全量查询会超过原来的
# 10s 超时；超时后又静默回退注册表、回退未产出，于是把在用的合泰探针
# （VID_04D9&PID_802F）误报为未检测到。探测查询只筛候选并把超时放宽到 30s，
# 失败原因由 diagnostics/probe_limited 带回（串口枚举仍走全量查询）。
_CMSIS_DAP_PNP_FILTER = (
    "PNPDeviceID LIKE '%VID_04D9&PID_802F%' OR PNPDeviceID LIKE '%VID_04D9&PID_807C%' "
    "OR PNPDeviceID LIKE '%VID_0D28%' OR PNPDeviceID LIKE '%VID_C251%' "
    "OR PNPDeviceID LIKE '%VID_1241%' OR Name LIKE '%CMSIS-DAP%' "
    "OR Name LIKE '%DAPLink%' OR Name LIKE '%DAP-Link%' OR Name LIKE '%e-Link%' "
    "OR Name LIKE '%ULINK%' OR Name LIKE '%DAP%'"
)
_PNP_PROJECTION = " | Select-Object Name,FriendlyName,PNPDeviceID | ConvertTo-Json -Compress"
PNP_QUERY_TIMEOUT = 30


def _classify_cmsis_dap(descriptions) -> dict[str, list[str]]:
    confirmed: list[str] = []
    suspected: list[str] = []
    for description in descriptions:
        lowered = description.lower()
        if any(marker in lowered for marker in _MARKERS):
            confirmed.append(description)
        elif re.search(r"(?:^|[^a-z])dap(?:[^a-z]|$)", lowered):
            suspected.append(description)
    return {"confirmed": confirmed, "suspected": suspected}


def _decode_console_bytes(raw: bytes) -> str:
    """子进程控制台输出解码：UTF-8 优先，退回 ANSI（中文 Windows 的 mbcs/GBK）。

    PowerShell 5.1 重定向到管道时，输出编码取决于宿主控制台状态（本机实测 UTF-8，
    旧环境可能是 GBK）；只有按字节收、两种编码都试，才不会把「串行设备」解成
    「涓茶尪」或替换字符。
    """
    for encoding in ("utf-8-sig", "mbcs"):
        try:
            return raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


def _powershell_pnp_instances(timeout: float = PNP_QUERY_TIMEOUT,
                              filter_expr: str = "") -> list[dict[str, object]]:
    query = "Get-CimInstance Win32_PnPEntity"
    if filter_expr:
        query += f' -Filter "{filter_expr}"'
    command = [
        "powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
        query + _PNP_PROJECTION,
    ]
    completed = subprocess.run(command, capture_output=True, timeout=timeout, shell=False)
    if completed.returncode != 0 or not completed.stdout or not completed.stdout.strip():
        return []
    payload = json.loads(_decode_console_bytes(completed.stdout))
    return payload if isinstance(payload, list) else [payload]


def _registry_usb_descriptions(registry) -> list[str]:
    root = registry.OpenKey(registry.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Enum\USB")
    descriptions: list[str] = []

    def visit(key, path: str) -> None:
        texts = [path]
        child_count, value_count, *_ = registry.QueryInfoKey(key)
        for index in range(value_count):
            name, value, *_ = registry.EnumValue(key, index)
            texts.extend((str(name), str(value)))
        if texts[1:] or child_count == 0:
            descriptions.append(" | ".join(texts))
        for index in range(child_count):
            name = registry.EnumKey(key, index)
            visit(registry.OpenKey(key, name), path + "\\" + name)

    visit(root, r"USB")
    return descriptions


def enumerate_cmsis_dap(*, pnp_provider=None, registry=None,
                        platform: str | None = None) -> dict[str, object]:
    if (platform or os.name) != "nt":
        return {"confirmed": [], "suspected": [], "probe_limited": False, "diagnostics": []}
    diagnostics: list[str] = []
    pnp_error = ""
    instances: list[dict[str, object]] = []
    if pnp_provider is not None:
        instances = pnp_provider()
    elif registry is None:
        try:
            # 探测时用按 VID/PID/名称过滤的 CIM 查询，并给 PowerShell 冷启动留足 30s。
            instances = _powershell_pnp_instances(filter_expr=_CMSIS_DAP_PNP_FILTER)
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
            pnp_error = f"{type(exc).__name__}: {exc}".strip().rstrip(":")
            diagnostics.append(f"CIM/PowerShell 枚举失败：{pnp_error}")
            instances = []
    if instances:
        descriptions = [
            " | ".join(f"{key}={item.get(key)}" for key in ("Name", "FriendlyName", "PNPDeviceID") if item.get(key))
            for item in instances
        ]
        found = _classify_cmsis_dap(descriptions)
        return {"confirmed": found["confirmed"], "suspected": found["suspected"],
                "probe_limited": False, "diagnostics": []}
    try:
        if registry is None:
            import winreg as registry
        found = _classify_cmsis_dap(_registry_usb_descriptions(registry))
    except OSError as exc:
        diagnostics.append(f"注册表回退失败：{type(exc).__name__}: {exc}")
        found = {"confirmed": [], "suspected": []}
    if pnp_error:
        diagnostics.append("已回退注册表枚举")
    return {"confirmed": found["confirmed"], "suspected": found["suspected"],
            "probe_limited": bool(pnp_error), "diagnostics": diagnostics}


def enumerate_serial_ports() -> list[str]:
    if os.name != "nt":
        return glob.glob("/dev/tty*")
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM")
        return [winreg.EnumValue(key, index)[1] for index in range(winreg.QueryInfoKey(key)[1])]
    except OSError:
        return []


def _registry_serial_descriptions(registry) -> dict[str, str]:
    """从注册表读 COM 口友好名（Unicode 原生，完全不经过控制台代码页）。

    路径：HKLM\\SYSTEM\\CurrentControlSet\\Enum\\USB\\<instance>\\Device Parameters\\PortName
    友好名优先 FriendlyName，其次 DeviceDesc（`@inf,%..%` 形式的占位描述跳过）。
    """
    try:
        root = registry.OpenKey(registry.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Enum\USB")
    except OSError:
        return {}

    def value(key, name: str) -> str | None:
        try:
            return str(registry.QueryValueEx(key, name)[0])
        except OSError:
            return None

    names: dict[str, str] = {}

    def visit(key, depth: int) -> None:
        friendly = value(key, "FriendlyName")
        if not friendly or friendly.startswith("@"):
            device_desc = value(key, "DeviceDesc") or ""
            friendly = device_desc.split(";", 1)[-1].strip() or None
        try:
            params = registry.OpenKey(key, "Device Parameters")
        except OSError:
            params = None
        if params is not None:
            port = value(params, "PortName")
            if port and friendly and re.fullmatch(r"COM\d+", port, re.I):
                names.setdefault(port.upper(), friendly)
        if depth >= 6:
            return
        try:
            child_count = registry.QueryInfoKey(key)[0]
        except OSError:
            return
        for index in range(child_count):
            try:
                visit(registry.OpenKey(key, registry.EnumKey(key, index)), depth + 1)
            except OSError:
                continue

    visit(root, 0)
    return names


def _serial_port_descriptions() -> dict[str, str]:
    """COM 口号 -> PnP 设备名（尽力而为：查不到时返回空 dict，调用方用端口名兜底）。"""
    if os.name != "nt":
        return {}
    descriptions: dict[str, str] = {}
    try:
        import winreg
        descriptions.update(_registry_serial_descriptions(winreg))
    except (ImportError, OSError):
        pass
    try:
        instances = _powershell_pnp_instances()
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return descriptions
    for item in instances:
        if not isinstance(item, dict):
            continue
        name = item.get("Name") or item.get("FriendlyName") or ""
        match = re.search(r"\((COM\d+)\)", str(name))
        if match:
            descriptions.setdefault(match.group(1), str(name))
    return descriptions


def enumerate_serial_port_details() -> list[dict[str, str]]:
    """串口清单：[{port, name}]；name 为设备友好名，查不到时回落为端口名本身。"""
    descriptions = _serial_port_descriptions()
    return [{"port": port, "name": descriptions.get(port, port)} for port in sorted(enumerate_serial_ports())]


def parse_jlink_probe_serials(text: str) -> list[str]:
    """从 J-Link Commander 输出解析探针序列号（S/N 行带不带冒号都认），保序去重。"""
    return list(dict.fromkeys(re.findall(r"(?:S/N|Serial number)\s*:?\s*(\d+)", text, re.I)))


def enumerate_jlink_probes(jlink_exe: str | None) -> list[str]:
    """经 J-Link Commander 的 -CommanderScript 执行 ShowEmuList 枚举 USB 探针序列号。

    不用 `-USBList`：文档建议的 V756d 不认识该参数（Unknown command line option
    -USBList，退出码 1），探针永远枚举不到（env check 的 jlink_probes 恒空）。
    S/N 行同时来自 ShowEmuList 的枚举结果与会话 banner 的已连探针信息；
    无探针、输出不可解析或工具执行失败都返回空列表，不误报也不抛错。
    """
    if not jlink_exe:
        return []
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".jlink", delete=False,
                                         encoding="ascii", newline="\n") as created:
            created.write("ShowEmuList\nexit\n")
            script_path = Path(created.name)
    except OSError:
        return []
    try:
        completed = subprocess.run([jlink_exe, "-CommanderScript", str(script_path)],
                                   capture_output=True, text=True,
                                   encoding=console_encoding(), errors="replace",
                                   timeout=10, shell=False)
    except (OSError, subprocess.TimeoutExpired):
        return []
    finally:
        try:
            script_path.unlink()
        except OSError:
            pass
    return parse_jlink_probe_serials(completed.stdout)


def find_clang_format() -> dict[str, object]:
    """定位 clang-format（写码后的格式校验依赖它）：PATH → LLVM 默认目录。

    取不到版本就留空，不编造；缺失只影响格式校验，不阻断构建 / 烧录。
    """
    candidates: list[str] = []
    found = shutil.which("clang-format")
    if found:
        candidates.append(found)
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if base:
            candidates.append(str(Path(base) / "LLVM" / "bin" / "clang-format.exe"))
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            version = None
            try:
                completed = subprocess.run([candidate, "--version"], capture_output=True,
                                           text=True, timeout=10, errors="replace")
                version = (completed.stdout or "").strip() or None
            except (OSError, subprocess.SubprocessError):
                version = None
            return {"available": True, "path": candidate, "version": version}
    return {"available": False, "path": None, "version": None,
            "reason": "未找到 clang-format（PATH 与 LLVM 默认目录）"}


def check_environment(tools: dict[str, str | None],
                      requirement: dict[str, str] | None = None) -> dict[str, object]:
    uv4 = find_uv4(tools.get("uv4_exe")); jlink = find_jlink_tools(tools); dfp = find_ht32_dfp(uv4 or tools.get("uv4_exe")); cmsis = enumerate_cmsis_dap(); probes = enumerate_jlink_probes(jlink["commander"]); serial = enumerate_serial_ports()
    dfp_packs = [parse_dfp_pack(p) for p in dfp]
    version, version_source = skill_version()
    return {
        "python": {"available": True},
        "skill": {"version": version, "source": version_source},
        "uv4": uv4_info(uv4),
        "armcc": armcc_info(uv4),
        "dfp": {"available": bool(dfp), "items": dfp, "packs": dfp_packs,
                "requirement": dfp_requirement_status(dfp_packs, requirement)},
        "cmsis_dap": {"available": bool(cmsis["confirmed"]), "items": cmsis["confirmed"],
                      "suspected": cmsis["suspected"],
                      "probe_limited": bool(cmsis.get("probe_limited")),
                      "diagnostics": cmsis.get("diagnostics") or []},
        "jlink_tools": {"available": bool(jlink["commander"] and jlink["gdb_server"]), "items": jlink},
        "keil_jlink_dll": keil_jlink_dll(uv4, jlink["commander"]),
        "jlink_probes": {"available": bool(probes), "items": probes},
        "serial_ports": {"available": bool(serial), "items": serial},
        "clang_format": find_clang_format(),
    }
