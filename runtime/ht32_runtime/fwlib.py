"""固件库整体更新（fwlib plan / apply）。

设计口径（用户确认）：

- 整套更新：library/ + utilities/（+ M4 middlewares/）+ 六类配置文件一起替换，
  任何未决项未处理完就整套不落盘。
- 新版文件是唯一底稿：只改新版文件里同名配置项的值/启用状态，**禁止把新旧文件合并**。
- 不依赖旧库基线：旧库在不在 MCP 都不影响；旧库版本只用于展示。
- 配置项按文件类型提取：
  * C 头/源：``#define``（排除 include guard、``__`` 开头、函数式宏）；
    ``system_*.c`` 只取带尾注释的配置项（排除 VCO_MIN 等库内常量）。
  * 汇编：``NAME EQU value`` 白名单。
  * DebugSupport.ini：同地址 ``_WDWORD(addr, value)`` 的 value。
- 旧有新无 → 待裁决（接受新版无此项 / 放弃更新），不往新文件里加；
  新有旧无 → 保留新版默认，仅列出；同名多处/多行宏 → 歧义，逐项裁决。
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .models import OperationResult
from .paths import RuntimePaths, writable_dir


class FwlibError(ValueError):
    """可预期的阻断（CLI 统一转 blocked / 退出码 2）。"""


MANAGED_DIRS = ("library", "utilities", "middlewares", "licenses")

CONFIG_PATTERNS = (
    re.compile(r"^project/.*/ht32_op\.s$", re.I),
    re.compile(r"^project/.*/[^/]*_DebugSupport\.ini$", re.I),
    re.compile(r"^project/.*/startup_[^/]*\.s$", re.I),
    re.compile(r"^project/.*/[^/]*_usbdconf\.h$", re.I),
    re.compile(r"^project/.*/[^/]*_conf\.h$", re.I),
    re.compile(r"^project/.*/system_[^/]*\.c$", re.I),
)

ASM_STARTUP_ITEMS = {"USE_HT32_CHIP_SET", "USE_STACK_ON_TOP", "STACK_SIZE", "HEAP_SIZE"}
ASM_OPTION_ITEMS = {
    "FLASH_OPT", "OB_PP0", "OB_PP1", "OB_PP2", "OB_PP3", "OB_CP",
    "BOOT_OPT", "BOOTOPTV", "WDT_OPT",
    "WRITERCK_OPT", "WRITERCK_CODE", "WRITERCK_DATA", "WRITERCK_CODEOP",
}

_C_DEFINE = re.compile(
    r"^(?P<indent>[ \t]*)(?P<off>//[ \t]*)?#define[ \t]+(?P<name>[A-Za-z_]\w*)(?P<rest>.*)$")
_C_COMMENT = re.compile(r"/\*|//")
_ASM_EQU = re.compile(
    r"^(?P<indent>[ \t]*)(?P<name>[A-Za-z_]\w*)[ \t]+EQU[ \t]+(?P<value>[^;]*)(?P<comment>[ \t]*;.*)?$")
_WDWORD = re.compile(r"_WDWORD\(\s*(?P<addr>0x[0-9A-Fa-f]+|\d+)\s*,\s*(?P<value>[^)]*)\)")


@dataclass(frozen=True)
class Item:
    name: str
    value: str
    enabled: bool
    line: int
    comment: str
    multiline: bool = False


# --------------------------------------------------------------------------- 基础工具

def _sha(path: Path) -> str | None:
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_text(path: Path) -> tuple[str, str, bool]:
    raw = path.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    for encoding in ("utf-8-sig", "gbk"):
        try:
            return raw.decode(encoding), encoding, bom
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8", bom


def _write_text(path: Path, text: str, encoding: str, bom: bool) -> None:
    data = text.encode("utf-8" if encoding == "utf-8-sig" else encoding)
    if bom:
        data = b"\xef\xbb\xbf" + data
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _load_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FwlibError(f"无法读取 {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise FwlibError(f"{path} 根节点必须是对象")
    return data


def _load_manifest(root: Path) -> tuple[dict[str, dict], dict, dict]:
    manifest_dir = root / "manifest"
    for name in ("files.json", "project-lock.json"):
        if not (manifest_dir / name).is_file():
            raise FwlibError(
                f"缺少 {manifest_dir / name}：该工程不是本工具导出的工程，"
                "无法判断用户改动与刷新台账；请先确认工程来源")
    files = _load_json(manifest_dir / "files.json")
    lock = _load_json(manifest_dir / "project-lock.json")
    deviations = (_load_json(manifest_dir / "deviations.json")
                  if (manifest_dir / "deviations.json").is_file()
                  else {"deviations": []})
    entries = files.get("files")
    if not isinstance(entries, list):
        raise FwlibError(f"{manifest_dir / 'files.json'} 缺少 files 数组")
    mapping = {entry["path"]: entry for entry in entries
               if isinstance(entry, dict) and isinstance(entry.get("path"), str)}
    return mapping, lock, deviations


def _package(lock: dict) -> str:
    package = (lock.get("origin") or {}).get("package")
    if not isinstance(package, str) or not package:
        raise FwlibError("manifest/project-lock.json 缺少 origin.package")
    return package


def _current_package(lock: dict) -> str:
    update = lock.get("library_update") or {}
    if isinstance(update, dict) and isinstance(update.get("to"), str) and update["to"]:
        return update["to"]
    return _package(lock)


def _validate_bundle(old_lock: dict, new_lock: dict) -> None:
    for key in ("config_id", "device"):
        if old_lock.get(key) != new_lock.get(key):
            raise FwlibError(
                f"新库工程与当前工程不一致（{key}: {old_lock.get(key)!r} != {new_lock.get(key)!r}）；"
                "库更新必须使用同一 config_id / 芯片")
    for key in ("board", "compiler", "profiles"):
        if (old_lock.get(key) or {}) != (new_lock.get(key) or {}):
            raise FwlibError(
                f"新库工程与当前工程不一致（{key}）；库更新必须使用同一板型/编译链/时钟/retarget")


def _is_managed(path: str) -> bool:
    return path == "README.md" or any(path.startswith(f"{name}/") for name in MANAGED_DIRS)


# --------------------------------------------------------------------------- 配置项解析

def _config_kind(path: str) -> str:
    low = path.lower()
    if low.endswith("ht32_op.s"):
        return "asm_option"
    if low.endswith("_debugsupport.ini"):
        return "ini_wdword"
    if re.search(r"/startup_[^/]*\.s$", low):
        return "asm_startup"
    if low.endswith(".c"):
        return "c_define_comment"
    return "c_define"


def _parse_c_defines(text: str, require_comment: bool) -> dict[str, list[Item]]:
    items: dict[str, list[Item]] = {}
    for index, line in enumerate(text.splitlines()):
        match = _C_DEFINE.match(line)
        if not match:
            continue
        name = match.group("name")
        rest = match.group("rest")
        if rest.startswith("("):          # 函数式宏
            continue
        if name.startswith("__"):         # 内部宏 / include guard
            continue
        comment_match = _C_COMMENT.search(rest)
        value = (rest[:comment_match.start()] if comment_match else rest).strip()
        comment = (rest[comment_match.start():] if comment_match else "").strip()
        if require_comment and not comment:
            continue
        item = Item(name, value, not bool(match.group("off")), index, comment,
                    value.endswith("\\"))
        items.setdefault(name, []).append(item)
    return items


def _parse_asm(text: str, whitelist: set[str]) -> dict[str, list[Item]]:
    items: dict[str, list[Item]] = {}
    for index, line in enumerate(text.splitlines()):
        if line.lstrip().startswith(";"):
            continue
        match = _ASM_EQU.match(line)
        if not match:
            continue
        name = match.group("name")
        if name.upper() not in whitelist:
            continue
        items.setdefault(name, []).append(
            Item(name, match.group("value").strip(), True, index,
                 (match.group("comment") or "").strip()))
    return items


def _parse_ini(text: str) -> dict[str, list[Item]]:
    items: dict[str, list[Item]] = {}
    for index, line in enumerate(text.splitlines()):
        for match in _WDWORD.finditer(line):
            key = hex(int(match.group("addr"), 0))
            items.setdefault(key, []).append(
                Item(key, match.group("value").strip(), True, index, ""))
    return items


def _parse_items(text: str, kind: str) -> dict[str, list[Item]]:
    if kind == "c_define":
        return _parse_c_defines(text, require_comment=False)
    if kind == "c_define_comment":
        return _parse_c_defines(text, require_comment=True)
    if kind == "asm_startup":
        return _parse_asm(text, ASM_STARTUP_ITEMS)
    if kind == "asm_option":
        return _parse_asm(text, ASM_OPTION_ITEMS)
    if kind == "ini_wdword":
        return _parse_ini(text)
    raise FwlibError(f"未知配置项类型: {kind}")


def _rewrite_line(line: str, kind: str, old: Item, new: Item) -> str:
    if kind in {"c_define", "c_define_comment"}:
        indent = re.match(r"^[ \t]*", line).group(0)
        prefix = "" if old.enabled else "//"
        body = f"#define {old.name}"
        if old.value:
            body += f" {old.value}"
        if new.comment:
            body += f" {new.comment}"
        return indent + prefix + body
    if kind in {"asm_startup", "asm_option"}:
        indent = re.match(r"^[ \t]*", line).group(0)
        body = f"{old.name} EQU {old.value}"
        if new.comment:
            body += new.comment
        return indent + body
    if kind == "ini_wdword":
        match = _WDWORD.search(line)
        if not match:
            return line
        return line[:match.start("value")] + old.value + line[match.end("value"):]
    return line


def _unresolved(uid: str, kind: str, path: str, item: str,
                old: Item | None, new: Item | None) -> dict:
    options = {
        "old_only": ["accept_new", "abort"],
        "ambiguous": ["use_new", "abort"],
        "missing_in_new": ["keep_current", "abort"],
        "modified_without_config_items": ["accept_new", "abort"],
        "non_header_modified": ["overwrite", "keep", "abort"],
        "extra_file": ["overwrite", "keep", "abort"],
    }[kind]
    return {
        "id": uid,
        "kind": kind,
        "file": path,
        "item": item,
        "old": None if old is None else {"value": old.value, "enabled": old.enabled},
        "new": None if new is None else {"value": new.value, "enabled": new.enabled},
        "options": options,
    }


def _merge_text(old_text: str, new_text: str, kind: str, path: str,
                skip_ids: set[str]) -> tuple[str, list[dict], list[str], list[dict]]:
    """以新版文本为底稿，只改同名配置项；返回 (merged, migrated, new_only, unresolved)。"""
    old_items = _parse_items(old_text, kind)
    new_items = _parse_items(new_text, kind)
    lines = new_text.splitlines()
    newline = "\r\n" if "\r\n" in new_text else "\n"
    trailing = new_text.endswith(("\n", "\r"))
    migrated: list[dict] = []
    unresolved: list[dict] = []

    for name, old_occurrences in old_items.items():
        uid = f"{path}::{name}"
        if name not in new_items:
            if uid not in skip_ids:
                unresolved.append(_unresolved(uid, "old_only", path, name,
                                              old_occurrences[0], None))
            continue
        new_occurrences = new_items[name]
        if len(old_occurrences) != 1 or len(new_occurrences) != 1:
            if uid not in skip_ids:
                unresolved.append(_unresolved(uid, "ambiguous", path, name,
                                              old_occurrences[0], new_occurrences[0]))
            continue
        old, new = old_occurrences[0], new_occurrences[0]
        if old.multiline or new.multiline:
            if uid not in skip_ids:
                unresolved.append(_unresolved(uid, "ambiguous", path, name, old, new))
            continue
        if old.value == new.value and old.enabled == new.enabled:
            continue
        if uid in skip_ids:
            continue
        lines[new.line] = _rewrite_line(lines[new.line], kind, old, new)
        migrated.append({
            "path": path,
            "item": name,
            "old": old.value,
            "new": new.value,
            "old_enabled": old.enabled,
            "new_enabled": new.enabled,
        })

    new_only = sorted(set(new_items) - set(old_items))
    merged = newline.join(lines) + (newline if trailing else "")
    return merged, migrated, new_only, unresolved


# --------------------------------------------------------------------------- 目录比对

def _dir_report(project_root: Path, new_root: Path, dirname: str,
                old_files: dict[str, dict], new_files: dict[str, dict]) -> dict:
    prefix = f"{dirname}/"
    old_map = {path: entry for path, entry in old_files.items() if path.startswith(prefix)}
    new_map = {path: entry for path, entry in new_files.items() if path.startswith(prefix)}
    report = {
        "present": (project_root / dirname).is_dir() or (new_root / dirname).is_dir(),
        "added": [], "removed": [], "changed": [], "user_modified": [], "extra": [],
    }
    for path, entry in sorted(old_map.items()):
        actual = _sha(project_root / path)
        if actual is None:
            report["user_modified"].append({"path": path, "reason": "missing"})
        elif actual != entry.get("sha256"):
            report["user_modified"].append({"path": path, "reason": "modified"})
    for path in sorted(new_map):
        if path not in old_map:
            report["added"].append(path)
        elif new_map[path].get("sha256") != old_map[path].get("sha256"):
            report["changed"].append(path)
    report["removed"] = sorted(set(old_map) - set(new_map))
    base = project_root / dirname
    if base.is_dir():
        for file in base.rglob("*"):
            if file.is_file():
                relative = file.relative_to(project_root).as_posix()
                if relative not in old_map:
                    report["extra"].append(relative)
    return report


def _config_paths(old_files: dict[str, dict]) -> list[str]:
    paths = [path for path in old_files
             if path.startswith("project/") and any(rx.match(path) for rx in CONFIG_PATTERNS)]
    return sorted(set(paths))


def _fingerprint(project_root: Path, config_paths: list[str]) -> dict[str, str | None]:
    files: dict[str, str | None] = {}
    for dirname in MANAGED_DIRS:
        base = project_root / dirname
        if base.is_dir():
            for file in base.rglob("*"):
                if file.is_file():
                    relative = file.relative_to(project_root).as_posix()
                    files[relative] = _sha(file)
    for path in config_paths:
        files[path] = _sha(project_root / path)
    for path in ("README.md", "manifest/files.json", "manifest/project-lock.json",
                 "manifest/deviations.json"):
        files[path] = _sha(project_root / path)
    return files


# --------------------------------------------------------------------------- plan

def build_plan(project_root: Path | str, new_bundle: Path | str) -> dict:
    project_root = Path(project_root).resolve()
    new_root = Path(new_bundle).resolve()
    if not project_root.is_dir():
        raise FwlibError(f"工程目录不存在: {project_root}")
    if not new_root.is_dir():
        raise FwlibError(f"新库工程目录不存在: {new_root}")
    if project_root == new_root:
        raise FwlibError("新库工程目录不能与当前工程相同")

    old_files, old_lock, _ = _load_manifest(project_root)
    new_files, new_lock, _ = _load_manifest(new_root)
    _validate_bundle(old_lock, new_lock)

    old_package = _current_package(old_lock)
    new_package = _package(new_lock)
    up_to_date = old_package == new_package

    warnings: list[str] = []
    replace = {dirname: _dir_report(project_root, new_root, dirname, old_files, new_files)
               for dirname in MANAGED_DIRS}
    readme_old = _sha(project_root / "README.md")
    readme_new = _sha(new_root / "README.md")
    replace["README.md"] = {
        "changed": readme_old != readme_new,
        "user_modified": readme_old != (old_files.get("README.md") or {}).get("sha256"),
    }

    config_paths = _config_paths(old_files)
    for path, entry in old_files.items():
        if path.startswith("utilities/") and path.lower().endswith(".h"):
            actual = _sha(project_root / path)
            if actual and actual != entry.get("sha256") and path not in config_paths:
                config_paths.append(path)

    config_files: list[dict] = []
    unresolved: list[dict] = []
    for path in sorted(config_paths):
        entry = old_files.get(path) or {}
        actual = _sha(project_root / path)
        if actual is None:
            raise FwlibError(f"工程内缺少配置文件: {path}")
        modified = actual != entry.get("sha256")
        kind = _config_kind(path)
        info = {"path": path, "kind": kind, "modified": modified,
                "migrated": [], "new_only": [], "unresolved": []}
        if not (new_root / path).is_file():
            item = _unresolved(f"{path}::__file__", "missing_in_new", path, "__file__", None, None)
            info["unresolved"].append(item)
            unresolved.append(item)
        elif modified:
            old_text, _, _ = _read_text(project_root / path)
            new_text, _, _ = _read_text(new_root / path)
            if not _parse_items(old_text, kind):
                item = _unresolved(f"{path}::__file__", "modified_without_config_items",
                                   path, "__file__", None, None)
                info["unresolved"].append(item)
                unresolved.append(item)
            else:
                _, migrated, new_only, items = _merge_text(
                    old_text, new_text, kind, path, set())
                info["migrated"] = migrated
                info["new_only"] = new_only
                info["unresolved"] = items
                unresolved.extend(items)
        config_files.append(info)

    non_header_modified: list[dict] = []
    extra_files: list[dict] = []
    for item in replace["utilities"]["user_modified"]:
        path = item["path"]
        if not path.lower().endswith(".h"):
            entry = _unresolved(f"{path}::__file__", "non_header_modified",
                                path, "__file__", None, None)
            non_header_modified.append(entry)
            unresolved.append(entry)
    for path in replace["utilities"]["extra"]:
        entry = _unresolved(f"{path}::__file__", "extra_file", path, "__file__", None, None)
        extra_files.append(entry)
        unresolved.append(entry)

    for item in replace["library"]["user_modified"]:
        warnings.append(f"library 内文件被改动，将按整套更新覆盖：{item['path']}")
    for item in replace["middlewares"]["user_modified"]:
        warnings.append(f"middlewares 内文件被改动，将按整套更新覆盖：{item['path']}")
    if any(info["new_only"] for info in config_files):
        warnings.append("新版新增配置项保留新版默认值（不迁移旧值），详见 config_files[].new_only")
    new_configs = sorted(
        path for path in new_files
        if path.startswith("project/") and any(rx.match(path) for rx in CONFIG_PATTERNS)
        and path not in old_files)
    if new_configs:
        warnings.append("新版新增配置文件未自动加入（工程文件不改）：" + ", ".join(new_configs))
    warnings.append("仅迁移配置项；配置文件中的非配置内容以新版为准（禁止新旧文件合并）")

    plan = {
        "schema_version": 1,
        "project_root": str(project_root),
        "new_bundle": str(new_root),
        "old": {"package": old_package, "config_id": old_lock.get("config_id")},
        "new": {"package": new_package, "config_id": new_lock.get("config_id")},
        "up_to_date": up_to_date,
        "replace": replace,
        "config_files": config_files,
        "non_header_modified": non_header_modified,
        "extra_files": extra_files,
        "unresolved": unresolved,
        "warnings": warnings,
        "fingerprint": _fingerprint(project_root, [info["path"] for info in config_files]),
    }

    paths = RuntimePaths.for_project(project_root)
    plan_dir = writable_dir(paths.global_root / "plans" / paths.project_id)
    if plan_dir is None:
        raise FwlibError(
            f"全局计划目录不可写（{paths.global_root / 'plans'}）："
            "请用 HT32_SKILLS_HOME 指向可写目录后重试")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    plan_path = plan_dir / f"fwlib-{stamp}.json"
    plan["plan_path"] = str(plan_path)
    plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    return plan


# --------------------------------------------------------------------------- apply

def _load_decisions(path: Path | None) -> dict[str, str]:
    if path is None:
        return {}
    data = _load_json(Path(path))
    decisions = data.get("decisions")
    if not isinstance(decisions, dict):
        raise FwlibError("decisions 文件缺少 decisions 对象")
    return {str(key): str(value) for key, value in decisions.items()}


def _backup(project_root: Path, plan: dict, zip_path: Path) -> None:
    added: set[str] = set()

    def add(path: Path, arcname: str) -> None:
        if arcname in added or not path.is_file():
            return
        added.add(arcname)
        archive.write(path, arcname)

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for dirname in MANAGED_DIRS:
            base = project_root / dirname
            if base.is_dir():
                for file in base.rglob("*"):
                    if file.is_file():
                        add(file, file.relative_to(project_root).as_posix())
        for info in plan["config_files"]:
            add(project_root / info["path"], info["path"])
        add(project_root / "README.md", "README.md")
        manifest_dir = project_root / "manifest"
        if manifest_dir.is_dir():
            for file in manifest_dir.rglob("*"):
                if file.is_file():
                    add(file, file.relative_to(project_root).as_posix())


def _restore_backup(zip_path: Path, project_root: Path) -> None:
    for dirname in MANAGED_DIRS:
        target = project_root / dirname
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
    with zipfile.ZipFile(zip_path) as archive:
        archive.extractall(project_root)


def _refresh_manifest(project_root: Path, new_root: Path, plan: dict,
                      decisions: dict[str, str], zip_path: Path) -> None:
    old_files, old_lock, old_deviations = _load_manifest(project_root)
    new_files, new_lock, _ = _load_manifest(new_root)

    final: dict[str, dict] = {}
    for path, entry in old_files.items():
        if _is_managed(path):
            continue
        final[path] = dict(entry)
    for path, entry in new_files.items():
        if _is_managed(path):
            final[path] = dict(entry)

    for info in plan["config_files"]:
        path = info["path"]
        actual = project_root / path
        if not actual.is_file():
            continue
        entry = dict(final.get(path) or old_files.get(path) or {})
        entry.update({"path": path, "bytes": actual.stat().st_size, "sha256": _sha(actual)})
        entry.setdefault("classification", "official")
        entry.setdefault("origin", None)
        final[path] = entry

    for item in plan.get("extra_files", []):
        if decisions.get(item["id"]) != "keep":
            continue
        path = item["path"]
        actual = project_root / path
        if actual.is_file():
            final[path] = {"path": path, "bytes": actual.stat().st_size,
                           "sha256": _sha(actual), "classification": "project-owned",
                           "origin": None}

    files = sorted(final.values(), key=lambda entry: entry["path"])
    total_bytes = sum(int(entry.get("bytes") or 0) for entry in files)
    tree_hash = hashlib.sha256(
        "\n".join(f"{entry['path']}\0{entry['sha256']}" for entry in files).encode()
    ).hexdigest()
    manifest_dir = project_root / "manifest"
    (manifest_dir / "files.json").write_text(json.dumps(
        {"file_count": len(files), "bytes": total_bytes, "tree_sha256": tree_hash,
         "files": files}, ensure_ascii=False, indent=1), encoding="utf-8")

    lock = dict(old_lock)
    if isinstance(new_lock.get("pack"), dict):
        lock["pack"] = new_lock["pack"]
    if isinstance(new_lock.get("requires"), dict):
        lock["requires"] = new_lock["requires"]
    lock["library_update"] = {
        "from": plan["old"]["package"],
        "to": plan["new"]["package"],
        "updated_at": datetime.now().astimezone().isoformat(),
        "config_files": [info["path"] for info in plan["config_files"]],
        "backup": str(zip_path),
    }
    (manifest_dir / "project-lock.json").write_text(
        json.dumps(lock, ensure_ascii=False, indent=1), encoding="utf-8")

    deviations = dict(old_deviations)
    rows = list(deviations.get("deviations") or [])
    rows.append({
        "kind": "library-update",
        "from": plan["old"]["package"],
        "to": plan["new"]["package"],
        "reason": "fwlib-update：整体替换 library/utilities，并按配置项迁移用户设置",
    })
    deviations["deviations"] = rows
    deviations["deviation_count"] = len(rows)
    (manifest_dir / "deviations.json").write_text(
        json.dumps(deviations, ensure_ascii=False, indent=1), encoding="utf-8")


def apply_plan(project_root: Path | str, plan_path: Path | str,
               decisions_path: Path | str | None = None) -> dict:
    project_root = Path(project_root).resolve()
    plan = _load_json(Path(plan_path))
    if Path(plan.get("project_root", "")).resolve() != project_root:
        raise FwlibError("plan 文件与 --project 不匹配")
    if plan.get("up_to_date"):
        raise FwlibError("当前库已是最新版本，无需更新")
    new_root = Path(plan["new_bundle"]).resolve()
    if not new_root.is_dir():
        raise FwlibError(f"新库工程目录不存在: {new_root}")

    config_paths = [info["path"] for info in plan["config_files"]]
    current = _fingerprint(project_root, config_paths)
    if current != plan.get("fingerprint"):
        changed = sorted(set(current) ^ set(plan.get("fingerprint") or {}))
        changed += sorted(path for path in current
                          if path in (plan.get("fingerprint") or {})
                          and current[path] != plan["fingerprint"][path])
        raise FwlibError(
            "工程在 plan 之后发生变化，拒绝按旧清单落盘；请重新执行 fwlib plan。"
            f"变化文件（前 5 个）：{changed[:5]}")

    decisions = _load_decisions(Path(decisions_path) if decisions_path else None)
    for item in plan["unresolved"]:
        action = decisions.get(item["id"])
        if action not in item["options"]:
            raise FwlibError(
                f"待裁决项未决定：{item['id']}（可选：{', '.join(item['options'])}）")
        if action == "abort":
            raise FwlibError(f"用户选择放弃本次更新：{item['id']}")

    skip_ids = {uid for uid, action in decisions.items()
                if action in {"use_new", "accept_new"}}

    paths = RuntimePaths.for_project(project_root)
    backup_dir = writable_dir(paths.global_root / "backups" / paths.project_id)
    if backup_dir is None:
        raise FwlibError(
            f"备份目录不可写（{paths.global_root / 'backups'}）："
            "库更新必须先备份，请用 HT32_SKILLS_HOME 指向可写目录后重试")

    staging = Path(tempfile.mkdtemp(prefix="ht32-fwlib-"))
    try:
        for dirname in ("library", "utilities", "licenses", "middlewares"):
            source = new_root / dirname
            if source.is_dir():
                shutil.copytree(source, staging / dirname)
        if (new_root / "README.md").is_file():
            shutil.copy2(new_root / "README.md", staging / "README.md")

        for info in plan["config_files"]:
            path = info["path"]
            destination = staging / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            file_id = f"{path}::__file__"
            action = decisions.get(file_id)
            if action == "keep_current":
                shutil.copy2(project_root / path, destination)
                continue
            if action == "accept_new" or not info["modified"]:
                shutil.copy2(new_root / path, destination)
                continue
            old_text, _, _ = _read_text(project_root / path)
            new_text, encoding, bom = _read_text(new_root / path)
            merged, _, _, unresolved = _merge_text(
                old_text, new_text, info["kind"], path, skip_ids)
            if unresolved:
                raise FwlibError(
                    f"配置项迁移仍有未决项：{[item['id'] for item in unresolved][:5]}")
            _write_text(destination, merged, encoding, bom)

        for item in plan.get("non_header_modified", []):
            if decisions.get(item["id"]) == "keep":
                shutil.copy2(project_root / item["path"], staging / item["path"])
        for item in plan.get("extra_files", []):
            if decisions.get(item["id"]) == "keep":
                shutil.copy2(project_root / item["path"], staging / item["path"])

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        safe_from = re.sub(r"[^A-Za-z0-9_.-]+", "_", plan["old"]["package"])
        safe_to = re.sub(r"[^A-Za-z0-9_.-]+", "_", plan["new"]["package"])
        zip_path = backup_dir / f"fwlib-{safe_from}-to-{safe_to}-{stamp}.zip"
        try:
            _backup(project_root, plan, zip_path)
        except OSError as exc:
            raise FwlibError(f"备份失败（未改动工程）：{exc}") from exc

        try:
            for dirname in MANAGED_DIRS:
                target = project_root / dirname
                if target.exists():
                    shutil.rmtree(target)
                source = staging / dirname
                if source.is_dir():
                    shutil.copytree(source, target)
            if (staging / "README.md").is_file():
                shutil.copy2(staging / "README.md", project_root / "README.md")
            for info in plan["config_files"]:
                source = staging / info["path"]
                destination = project_root / info["path"]
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)
            _refresh_manifest(project_root, new_root, plan, decisions, zip_path)
        except Exception:
            _restore_backup(zip_path, project_root)
            raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    return {
        "from": plan["old"]["package"],
        "to": plan["new"]["package"],
        "backup": str(zip_path),
        "replaced": [dirname for dirname in MANAGED_DIRS
                     if (project_root / dirname).is_dir()],
        "config_files": config_paths,
        "migrated": [row for info in plan["config_files"] for row in info["migrated"]],
        "decisions": decisions,
        "warnings": plan.get("warnings") or [],
    }


# --------------------------------------------------------------------------- CLI 入口

def run_plan(project_root: Path | str, new_bundle: Path | str) -> OperationResult:
    plan = build_plan(project_root, new_bundle)
    result = OperationResult.start(
        "fwlib-plan", None, RuntimePaths.for_project(Path(project_root)).project_id)
    result.observations = plan
    result.artifacts["plan"] = plan["plan_path"]
    status = "warn" if plan["unresolved"] or plan["warnings"] else "ok"
    return result.finish(status)


def run_apply(project_root: Path | str, plan_path: Path | str,
              decisions_path: Path | str | None = None) -> OperationResult:
    outcome = apply_plan(project_root, plan_path, decisions_path)
    result = OperationResult.start(
        "fwlib-apply", None, RuntimePaths.for_project(Path(project_root)).project_id)
    result.observations = outcome
    result.artifacts = {"backup": outcome["backup"], "plan": str(plan_path)}
    return result.finish("warn" if outcome["warnings"] else "ok")
