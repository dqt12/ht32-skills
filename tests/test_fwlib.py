import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ht32_runtime.fwlib import FwlibError, apply_plan, build_plan


CONFIG_ID = "ht32f52352.ht32f52352-sk.ac5.hsi-safe.retarget"
OLD_PACKAGE = "HT32_STD_5xxxx_FWLib_V1.21.1"
NEW_PACKAGE = "HT32_STD_5xxxx_FWLib_V1.22.1"

OLD_FILES = {
    "README.md": "# old readme\n",
    "library/HT32F5xxxx_Driver/inc/a.h": "/* old lib */\n",
    "utilities/common/u.h": "#define LED1_GPIO_PIN (GPIO_PIN_15)\n",
    "project/Src_USER/ht32f5xxxx_conf.h": "#define RETARGET_PORT 14\n#define AUTO_RETURN\n",
    "project/Src_USER/system_ht32f5xxxx_01.c":
        "#define HSE_ENABLE (1) /*!< 0: DISABLE, 1: ENABLE */\n#define VCO_MIN 96000000UL\n",
    "project/MDK_ARMv5/startup_ht32f5xxxx_01.s":
        "USE_HT32_CHIP_SET EQU 1\nStack_Size EQU 1024\nHeap_Size EQU 0\nHT32F52220_30 EQU 1\n",
    "project/MDK_ARMv5/ht32_op.s": "FLASH_OPT EQU 1\nOB_PP0 EQU 0x00000000\n",
    "project/MDK_ARMv5/HT32F5xxxx_01_DebugSupport.ini":
        "FUNC void DebugSupport (void)\n{\n  _WDWORD(0x40088304, 0xFFFFFFFF);\n}\n",
}

NEW_FILES = {
    "README.md": "# new readme\n",
    "library/HT32F5xxxx_Driver/inc/a.h": "/* new lib */\n",
    "utilities/common/u.h": "#define LED1_GPIO_PIN (GPIO_PIN_15)\n",
    "project/Src_USER/ht32f5xxxx_conf.h":
        "#define RETARGET_PORT 14\n#define AUTO_RETURN\n#define NEW_FLAG 1\n",
    "project/Src_USER/system_ht32f5xxxx_01.c":
        "#define HSE_ENABLE (1) /*!< 0: DISABLE, 1: ENABLE */\n#define VCO_MIN 96000000UL\n",
    "project/MDK_ARMv5/startup_ht32f5xxxx_01.s":
        "USE_HT32_CHIP_SET EQU 1\nStack_Size EQU 1024\nHeap_Size EQU 0\nHT32F52220_30 EQU 2\n",
    "project/MDK_ARMv5/ht32_op.s": "FLASH_OPT EQU 1\nOB_PP0 EQU 0x00000000\n",
    "project/MDK_ARMv5/HT32F5xxxx_01_DebugSupport.ini":
        "FUNC void DebugSupport (void)\n{\n  _WDWORD(0x40088304, 0xFFFFFFFF);\n}\n",
}

USER_EDITS = {
    "project/Src_USER/ht32f5xxxx_conf.h": "#define RETARGET_PORT 10\n#define AUTO_RETURN\n",
    "project/Src_USER/system_ht32f5xxxx_01.c":
        "#define HSE_ENABLE (0) /*!< 0: DISABLE, 1: ENABLE */\n#define VCO_MIN 96000000UL\n",
    "project/MDK_ARMv5/startup_ht32f5xxxx_01.s":
        "USE_HT32_CHIP_SET EQU 1\nStack_Size EQU 512\nHeap_Size EQU 0\nHT32F52220_30 EQU 1\n",
    "project/MDK_ARMv5/ht32_op.s": "FLASH_OPT EQU 0\nOB_PP0 EQU 0x00000000\n",
    "project/MDK_ARMv5/HT32F5xxxx_01_DebugSupport.ini":
        "FUNC void DebugSupport (void)\n{\n  _WDWORD(0x40088304, 0x00000000);\n}\n",
    "utilities/common/u.h": "#define LED1_GPIO_PIN (GPIO_PIN_14)\n",
}


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_tree(root: Path, package: str, files: dict[str, str]) -> None:
    for relative, text in files.items():
        _write(root / relative, text)
    entries = []
    for relative in sorted(files):
        path = root / relative
        entries.append({
            "path": relative,
            "bytes": path.stat().st_size,
            "sha256": _sha(path),
            "classification": "official",
            "origin": f"{package}/{relative}",
        })
    _write(root / "manifest" / "files.json", json.dumps({
        "file_count": len(entries),
        "bytes": sum(entry["bytes"] for entry in entries),
        "tree_sha256": "fixture",
        "files": entries,
    }, ensure_ascii=False, indent=1))
    _write(root / "manifest" / "project-lock.json", json.dumps({
        "contract_version": 2,
        "config_id": CONFIG_ID,
        "device": "HT32F52352",
        "board": {"id": "ht32f52352-sk", "variant": "default"},
        "compiler": {"id": "armcc5", "abi": "soft"},
        "profiles": {"clock": "hsi-safe", "retarget": "retarget"},
        "origin": {"kind": "official-per-ic-project", "package": package},
        "pack": {"id": "Holtek.HT32_DFP.1.0.81", "version": "1.0.81"},
        "requires": {"pack": "Holtek.HT32_DFP.1.0.81"},
    }, ensure_ascii=False, indent=1))
    _write(root / "manifest" / "deviations.json",
           json.dumps({"deviation_count": 0, "deviations": []}, ensure_ascii=False, indent=1))


class FwlibTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.project = self.root / "project"
        self.bundle = self.root / "bundle"
        self.home = self.root / "home"
        _make_tree(self.project, OLD_PACKAGE, OLD_FILES)
        _make_tree(self.bundle, NEW_PACKAGE, NEW_FILES)
        for relative, text in USER_EDITS.items():
            _write(self.project / relative, text)
        self.env = patch.dict(os.environ, {"HT32_SKILLS_HOME": str(self.home)}, clear=False)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def plan(self):
        return build_plan(self.project, self.bundle)

    def decisions(self, mapping):
        path = self.root / "decisions.json"
        _write(path, json.dumps({"decisions": mapping}, ensure_ascii=False))
        return path

    def test_plan_migrates_config_items_without_merging_files(self):
        plan = self.plan()
        self.assertFalse(plan["up_to_date"])
        self.assertEqual(plan["old"]["package"], OLD_PACKAGE)
        self.assertEqual(plan["new"]["package"], NEW_PACKAGE)
        self.assertEqual(plan["unresolved"], [])
        migrated = {(row["path"], row["item"]): row for row in
                    (item for info in plan["config_files"] for item in info["migrated"])}
        self.assertEqual(migrated[("project/Src_USER/ht32f5xxxx_conf.h", "RETARGET_PORT")]["old"], "10")
        self.assertEqual(migrated[("project/Src_USER/system_ht32f5xxxx_01.c", "HSE_ENABLE")]["old"], "(0)")
        self.assertEqual(migrated[("project/MDK_ARMv5/startup_ht32f5xxxx_01.s", "Stack_Size")]["old"], "512")
        self.assertEqual(migrated[("project/MDK_ARMv5/ht32_op.s", "FLASH_OPT")]["old"], "0")
        self.assertEqual(migrated[("project/MDK_ARMv5/HT32F5xxxx_01_DebugSupport.ini", "0x40088304")]["old"], "0x00000000")
        self.assertEqual(migrated[("utilities/common/u.h", "LED1_GPIO_PIN")]["old"], "(GPIO_PIN_14)")
        conf = next(info for info in plan["config_files"]
                    if info["path"].endswith("ht32f5xxxx_conf.h"))
        self.assertIn("NEW_FLAG", conf["new_only"])

    def test_apply_replaces_whole_set_and_keeps_new_library_constants(self):
        plan = self.plan()
        outcome = apply_plan(self.project, plan["plan_path"])
        self.assertTrue(Path(outcome["backup"]).is_file())
        self.assertEqual((self.project / "library/HT32F5xxxx_Driver/inc/a.h").read_text(encoding="utf-8"),
                         "/* new lib */\n")
        conf = (self.project / "project/Src_USER/ht32f5xxxx_conf.h").read_text(encoding="utf-8")
        self.assertIn("#define RETARGET_PORT 10", conf)
        self.assertIn("#define NEW_FLAG 1", conf)
        system = (self.project / "project/Src_USER/system_ht32f5xxxx_01.c").read_text(encoding="utf-8")
        self.assertIn("#define HSE_ENABLE (0)", system)
        self.assertIn("#define VCO_MIN 96000000UL", system)          # 库内常量不迁移
        startup = (self.project / "project/MDK_ARMv5/startup_ht32f5xxxx_01.s").read_text(encoding="utf-8")
        self.assertIn("Stack_Size EQU 512", startup)
        self.assertIn("HT32F52220_30 EQU 2", startup)                # 设备映射不迁移
        self.assertIn("FLASH_OPT EQU 0",
                      (self.project / "project/MDK_ARMv5/ht32_op.s").read_text(encoding="utf-8"))
        self.assertIn("_WDWORD(0x40088304, 0x00000000);",
                      (self.project / "project/MDK_ARMv5/HT32F5xxxx_01_DebugSupport.ini").read_text(encoding="utf-8"))
        self.assertIn("#define LED1_GPIO_PIN (GPIO_PIN_14)",
                      (self.project / "utilities/common/u.h").read_text(encoding="utf-8"))
        lock = json.loads((self.project / "manifest/project-lock.json").read_text(encoding="utf-8"))
        self.assertEqual(lock["library_update"]["to"], NEW_PACKAGE)
        files = json.loads((self.project / "manifest/files.json").read_text(encoding="utf-8"))
        library = next(entry for entry in files["files"]
                       if entry["path"] == "library/HT32F5xxxx_Driver/inc/a.h")
        self.assertEqual(library["sha256"], _sha(self.project / "library/HT32F5xxxx_Driver/inc/a.h"))

    def test_old_only_item_requires_decision_and_is_never_inserted(self):
        _write(self.project / "project/Src_USER/ht32f5xxxx_conf.h",
               "#define RETARGET_PORT 10\n#define AUTO_RETURN\n#define OLD_ONLY 1\n")
        plan = self.plan()
        item = next(row for row in plan["unresolved"] if row["item"] == "OLD_ONLY")
        with self.assertRaises(FwlibError):
            apply_plan(self.project, plan["plan_path"])
        outcome = apply_plan(self.project, plan["plan_path"],
                             self.decisions({item["id"]: "accept_new"}))
        self.assertEqual(outcome["decisions"][item["id"]], "accept_new")
        conf = (self.project / "project/Src_USER/ht32f5xxxx_conf.h").read_text(encoding="utf-8")
        self.assertNotIn("OLD_ONLY", conf)

    def test_abort_decision_leaves_project_untouched(self):
        _write(self.project / "project/Src_USER/ht32f5xxxx_conf.h",
               "#define RETARGET_PORT 10\n#define AUTO_RETURN\n#define OLD_ONLY 1\n")
        plan = self.plan()
        item = next(row for row in plan["unresolved"] if row["item"] == "OLD_ONLY")
        before = _sha(self.project / "library/HT32F5xxxx_Driver/inc/a.h")
        with self.assertRaises(FwlibError):
            apply_plan(self.project, plan["plan_path"],
                       self.decisions({item["id"]: "abort"}))
        self.assertEqual(_sha(self.project / "library/HT32F5xxxx_Driver/inc/a.h"), before)

    def test_ambiguous_item_can_use_new_value(self):
        _write(self.project / "project/Src_USER/ht32f5xxxx_conf.h",
               "#define RETARGET_PORT 10\n#define AUTO_RETURN\n#define DUP 1\n#define DUP 2\n")
        _write(self.bundle / "project/Src_USER/ht32f5xxxx_conf.h",
               "#define RETARGET_PORT 14\n#define AUTO_RETURN\n#define NEW_FLAG 1\n#define DUP 3\n")
        plan = self.plan()
        item = next(row for row in plan["unresolved"] if row["item"] == "DUP")
        self.assertEqual(item["kind"], "ambiguous")
        apply_plan(self.project, plan["plan_path"],
                   self.decisions({item["id"]: "use_new"}))
        conf = (self.project / "project/Src_USER/ht32f5xxxx_conf.h").read_text(encoding="utf-8")
        self.assertIn("#define DUP 3", conf)

    def test_apply_handles_non_header_and_extra_file_items(self):
        """反馈 20：plan 含 non_header_modified / extra_files 时 apply/refresh 不能因键名不一致 KeyError。"""
        files = dict(OLD_FILES)
        files["utilities/common/u.c"] = "/* old impl */\n"
        _make_tree(self.project, OLD_PACKAGE, files)
        for relative, text in USER_EDITS.items():
            _write(self.project / relative, text)
        _write(self.project / "utilities/common/u.c", "/* user impl */\n")
        _write(self.project / "utilities/USER_NOTE.txt", "note\n")
        plan = self.plan()
        self.assertEqual([row["file"] for row in plan["non_header_modified"]],
                         ["utilities/common/u.c"])
        self.assertEqual([row["file"] for row in plan["extra_files"]],
                         ["utilities/USER_NOTE.txt"])
        decisions = self.decisions({
            plan["non_header_modified"][0]["id"]: "keep",
            plan["extra_files"][0]["id"]: "keep",
        })
        outcome = apply_plan(self.project, plan["plan_path"], decisions)
        self.assertTrue(Path(outcome["backup"]).is_file())
        self.assertEqual((self.project / "utilities/common/u.c").read_text(encoding="utf-8"),
                         "/* user impl */\n")
        self.assertEqual((self.project / "utilities/USER_NOTE.txt").read_text(encoding="utf-8"),
                         "note\n")

    def test_apply_staging_lives_in_writable_global_dir(self):
        """反馈 21：staging 建在全局可写目录（<home>/staging），不用系统临时目录的 0700 目录。"""
        plan = self.plan()
        seen = {}
        real_mkdtemp = tempfile.mkdtemp

        def recording_mkdtemp(*args, **kwargs):
            seen["dir"] = kwargs.get("dir")
            return real_mkdtemp(*args, **kwargs)

        with patch("ht32_runtime.fwlib.tempfile.mkdtemp", recording_mkdtemp):
            apply_plan(self.project, plan["plan_path"])
        self.assertEqual(Path(seen["dir"]), self.home / "staging")
        self.assertEqual(list((self.home / "staging").glob("ht32-fwlib-*")), [])  # 用完即删

    def test_apply_staging_failure_is_blocked_not_crash(self):
        """反馈 21：staging 创建失败要变成 blocked（FwlibError，带 HT32_SKILLS_HOME 指引），不是 exit 4。"""
        plan = self.plan()
        with patch("ht32_runtime.fwlib.tempfile.mkdtemp", side_effect=OSError("denied")):
            with self.assertRaises(FwlibError) as caught:
                apply_plan(self.project, plan["plan_path"])
        self.assertIn("HT32_SKILLS_HOME", str(caught.exception))

    def test_plan_reports_project_file_diff_without_modifying(self):
        """反馈 22：plan 要列出 uvprojx/uvoptx/it.c 的差异（只报告，不改工程文件）。"""
        relative = "project/MDK_ARMv5/demo.uvprojx"
        old = "<Project><Target><Device>HT32F52352</Device></Target></Project>"
        new = "<Project><Target><Device>HT32F52352</Device><!-- new --></Target></Project>"
        _write(self.project / relative, old)
        _write(self.bundle / relative, new)
        _write(self.project / "project/MDK_ARMv5/demo_it.c", "int main(void){return 0;}\n")
        plan = self.plan()
        rows = {row["path"]: row for row in plan["project_files_diff"]}
        self.assertEqual(rows[relative]["status"], "differs")
        self.assertGreater(rows[relative]["changed_lines"], 0)
        self.assertEqual(rows["project/MDK_ARMv5/demo_it.c"]["status"], "only_in_project")
        self.assertEqual((self.project / relative).read_text(encoding="utf-8"), old)
        self.assertTrue(any("只报告、不修改" in item for item in plan["warnings"]))

    def test_plan_is_invalidated_when_project_changes(self):
        plan = self.plan()
        _write(self.project / "library/HT32F5xxxx_Driver/inc/a.h", "/* changed after plan */\n")
        with self.assertRaises(FwlibError):
            apply_plan(self.project, plan["plan_path"])

    def test_same_package_is_up_to_date_and_apply_refuses(self):
        _make_tree(self.bundle, OLD_PACKAGE, NEW_FILES)
        plan = self.plan()
        self.assertTrue(plan["up_to_date"])
        with self.assertRaises(FwlibError):
            apply_plan(self.project, plan["plan_path"])

    def test_missing_manifest_is_blocked(self):
        (self.project / "manifest" / "files.json").unlink()
        with self.assertRaises(FwlibError):
            build_plan(self.project, self.bundle)

    def test_bundle_must_match_config_id(self):
        lock_path = self.bundle / "manifest/project-lock.json"
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
        lock["config_id"] = "other.config"
        _write(lock_path, json.dumps(lock, ensure_ascii=False))
        with self.assertRaises(FwlibError):
            build_plan(self.project, self.bundle)


class FwlibPrecheckTest(unittest.TestCase):
    """反馈 19：多 IC 生成前的库版本一致性校验。"""

    HEADER = ("/**\n * @file ht32f5xxxx_01.h\n"
              " * @version $Rev:: {rev}        $\n"
              " * @date    $Date:: {date} #$\n */\n"
              "#if !defined(USE_HT32F52342_52) && !defined(USE_HT32F50220_30)\n"
              "#error Please add \"USE_HT32Fxxxxx_xx\" define\n"
              "#endif\n")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.project = self.root / "project"
        self.reference = self.root / "reference"
        self.build(self.reference, rev="10034", date="2026-10-06")
        self.build(self.project, rev="10034", date="2026-10-06")

    def tearDown(self):
        self.temp.cleanup()

    def build(self, root: Path, *, rev: str, date: str):
        _write(root / "library/Device/Holtek/HT32F5xxxx/Include/ht32f5xxxx_01.h",
               self.HEADER.format(rev=rev, date=date))
        _write(root / "library/HT32F5xxxx_Driver/inc/ht32_config.h",
               "#ifdef USE_HT32F52352_SK\n  #define USE_HT32F52342_52\n#endif\n")
        _write(root / "utilities/ht32_board.h", "/* board */\n")
        _write(root / "utilities/ht32f5xxxx_usbd.c", "/* usbd */\n")
        _write(root / "project_template/IP/Template/system_ht32f5xxxx_01.c",
               "#define HSE_ENABLE (1)\n#define PLL_CLK_SRC (1)\n")

    def test_current_snapshot_passes_with_alias_resolution(self):
        from ht32_runtime.fwlib import precheck
        report = precheck(self.project, self.reference,
                          chips=["HT32F52352"], extra_drivers=["ht32f5xxxx_usbd.c"])
        self.assertEqual(report["status"], "ok", report["issues"])
        self.assertTrue(report["chips"][0]["supported"])
        self.assertIn("USE_HT32F52342_52", report["chips"][0]["resolved"])
        self.assertTrue(report["extra_drivers"][0]["exists"])

    def test_half_replaced_snapshot_is_blocked(self):
        from ht32_runtime.fwlib import precheck
        _write(self.project / "utilities/ht32_board.h", "/* old board */\n")
        report = precheck(self.project, self.reference)
        self.assertEqual(report["status"], "blocked")
        self.assertTrue(any("版本不一致" in issue for issue in report["issues"]))

    def test_old_snapshot_is_blocked(self):
        from ht32_runtime.fwlib import precheck
        self.build(self.project, rev="6189", date="2022-09")
        report = precheck(self.project, self.reference)
        self.assertEqual(report["status"], "blocked")
        joined = " ".join(report["issues"])
        self.assertIn("Rev 6189", joined)
        self.assertIn("10034", joined)

    def test_unsupported_chip_and_missing_driver_are_blocked(self):
        from ht32_runtime.fwlib import precheck
        report = precheck(self.project, self.reference,
                          chips=["HT32F99999"], extra_drivers=["ht32f5xxxx_qspi.c"])
        self.assertEqual(report["status"], "blocked")
        joined = " ".join(report["issues"])
        self.assertIn("HT32F99999", joined)
        self.assertIn("ht32f5xxxx_qspi.c", joined)

    def test_mixed_clock_patch_modes_only_warn(self):
        from ht32_runtime.fwlib import precheck
        _write(self.reference / "project_template/IP/Template_B/system_ht32f5xxxx_13.c",
               "#define HCLK_SRC (1)\n")
        report = precheck(self.project, self.reference)
        self.assertEqual(report["status"], "warn")
        self.assertTrue(any("时钟补丁模式不唯一" in item for item in report["warnings"]))


if __name__ == "__main__":
    unittest.main()
