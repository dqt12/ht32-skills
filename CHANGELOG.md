# 更新说明（Changelog）

对外发布版本的用户可感变更。内部开发版本号不逐一列出，公网版本可能跳号（各节末行注明）；升级方式见 [README.md](README.md)「安装」章节。

## v1.2.0 · 2026-12-01

固件库整体更新：

- 新增 `fwlib-update` 工作流与 `fwlib` runtime 命令组：已有工程可从旧固件库整体更新到当前库，`library/`、`utilities/`（M4 另含 `middlewares/`）与随包资产整套替换，避免新旧库混用。
- 更新前先列出将被替换的具体目录与文件，并询问用户是否改过；`plan` 只读产出变更清单，`apply` 先备份再整套替换，失败自动回滚。
- 用户设置按配置项迁移到新版文件：`#define`（头文件、`system_*.c`）、`EQU`（`startup_*.s`、`ht32_op.s`）、`_WDWORD`（`DebugSupport.ini`）；无对应项逐项裁决。新版文件是唯一底稿，不会合并新旧文件。
- `uvprojx` / `uvoptx` / `it.c` 不在替换范围，差异只报告；库更新后仍走既有编译验证流程。
- runtime 命令组由八组扩为九组。

## v1.1.9 · 2026-11-27

J-Link 反馈修复批次：

- **修复探针枚举恒为空**：文档推荐的 SEGGER J-Link Software V7.56d 不支持 `JLink.exe -USBList`（旧枚举参数直接报错），此前 `env check` 的 `jlink_probes` 永远为空、`jlink probes` 列不出探针。现改经 `-CommanderScript`（`ShowEmuList`）枚举，推荐版本上可正常列出探针序列号。
- **新增 JLinkSettings.ini 器件名检查**：`keil configure` 切到 J-Link 后，检测到 Keil 把 `JLinkSettings.ini` 的 `Device` 写成 `"ARM7"`（首次烧录会报 `ARM7 is not supported via SWD` / `Target DLL has been cancelled`）时告警，并给出修正指引（按内核改 `Cortex-M0+` / `Cortex-M3` / `Cortex-M4`）。
- v1.1.8 为内部中间版，未单独发布；对外由 v1.1.7 直接跳到 v1.1.9。

## v1.1.7 · 2026-11-23

反馈修复批次：

- 宿主沙箱拦全局日志目录时不再产出全 false 的 flash 阶段摘要，避免把「拿不到日志」误读成「烧录失败」；步骤级告警上浮到流程结果。
- Keil J-Link 驱动路径修正为 `ARM\Segger\JL2CM3.dll`；`env check` 新增 Keil 侧 `JLinkARM.dll` 与独立 J-Link 软件的版本比对，过旧时提示复制覆盖。
- `env-check` / `jlink` 文档补 J-Link 官方软件与 HT32_J-Link_Plugin 下载地址；jlink 后端缺工具时错误消息直接带下载指引。
- IAP 口径明确：续开发可支持（取证走 wiki MCP），新建工程不直接导出 IAP+AP 联合工程。
- 代码风格新增多工程源码规范：每个工程独立 Source 目录、共用同一份配置头，禁止用宏条件编译拼装不同角色。
- v1.1.3–v1.1.6 为内部中间版；对外由 v1.1.2 直接跳到 v1.1.7。

## v1.1.2 · 2026-11-21

同步 wiki MCP 章节级取文与功能反查工具到工作流：规格 / 寄存器取证先定位章节再单章取文（`list_datasheet_sections` → `get_datasheet_section`，不再拉整篇被截断）；选型支持功能 → 型号反查（`find_models_with_function`）。v1.1.1 为内部中间版；对外由 v1.1.0 直接跳到 v1.1.2。

## v1.1.0 · 2026-11-20

续开发新增「版本对齐」：旧固件库工程先核对库版本，旧库代码走归档路径，禁止拿新库同名文件回答旧工程（API 有删改时会编不过）；`project-context` 记录工程实际库版本；code MCP 工具速查补 `get_knowledge_page` 与 `legacy` 参数（共 14 个工具）。

## v1.0.0 · 2026-11-13

首个公开发布版本：单主入口 Skill 覆盖 HT32 全流程（选型 → 建工程 → 写码 → 编译 → 烧录 → 调试 → 串口观测），配共享 runtime（`keil` / `jlink` / `serial` / `workflow` / `env` / `config` / `fetch` / `version` 八组命令）与 ht32-wiki / ht32-code 两个 MCP 的编排调用。
