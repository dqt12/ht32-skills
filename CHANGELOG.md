# 更新说明（Changelog）

对外发布版本的用户可感变更。内部开发版本号不逐一列出，公网版本可能跳号（各节末行注明）；升级方式见 [README.md](README.md)「安装」章节。

## v1.2.4 · 2026-12-28

环境检测修复：

- **Holtek CMSIS-DAP 探针漏检**：`env check` 的 USB 探针检测改为按 VID/PID 与名称过滤的 CIM 查询（不再一次拉取全量 PnP 设备），PowerShell 冷启动超时从 10s 放宽到 30s；CIM 查询失败或超时时回退注册表并输出 `probe_limited` 与诊断原因，不再静默漏报在用的合泰探针（`VID_04D9&PID_802F` / `807C`）。

## v1.2.3 · 2026-12-23

环境检测与 MCP 调用提示修复批次：

- **自定义 Keil 路径下的 DFP 探测**：`env check` 的 HT32 DFP 检测现在从实际 Keil 安装位置出发（`uv4_exe` 所在 Keil 根的 `Arm/Packs` 等目录、该根 `TOOLS.INI` 的 `RTEPATH`），再回退到旧的 `%LOCALAPPDATA%` / `C:/Keil_v5` 路径；Keil 装在非默认路径时也能找到 DFP。
- **Wiki MCP 调用提示补齐**：`references/mcp-tools.md` 与 `workflows/dev-assist.md` 补充说明——`get_wiki_page(path, section)` 没有 `max_length` 参数；`get_file` 路径必须来自检索返回，不得自行拼接；`export_project_bundle` 报 `UNKNOWN_DEVICE` 时会列出该器件可用的 `config_id`。

v1.2.2 为内部中间版本（主入口瘦身，未单独对外发布）；对外由 v1.2.1 直接到 v1.2.3。

## v1.2.1 · 2026-12-04

反馈 16–22 的修复批次，集中在固件库更新与 Keil 调试器配置：

- **更新前先校验库版本**：新增 `fwlib precheck`，更新前比对工程实际库版本与目标库，版本对不上或文件缺失时提前报出来，不用等替换到一半才发现。
- **更新清单增加工程文件差异**：`fwlib plan` 的产出新增 `project_files_diff`，把 `uvprojx` / `uvoptx` / `it.c` 与导出包的差异逐项列出。这三个文件本来就不替换、只报告，现在能直接看到差在哪，便于判断要不要手工对齐。
- **受限沙箱下不再中断**：更新用的临时目录（staging）改到全局数据目录并放宽权限——系统临时目录建成 0700 时，带文件沙箱的宿主上连自己都写不进；确实建不出来时降级为 `blocked` 并给出可操作提示。
- **待裁决项路径统一**：`fwlib apply` 遇到多处同名待裁决配置项时不再抛 `KeyError`，按统一路径键逐项裁决，不会因为路径写法差异漏掉一项。
- **Keil 工程节点缺失自愈**：工程缺 `<Driver>` / `<Flash2>` / `<pMon>` 节点时按型号补齐，不再直接崩溃。
- **J-Link 调试器配置自愈**：`JLinkSettings.ini` 的 `[FLASH] Device` 被 Keil 写成 `"ARM7"`（首次烧录会报 `ARM7 is not supported via SWD`）时，自动改回对应内核名（`Cortex-M0+` / `Cortex-M3` / `Cortex-M4`），重复执行结果一致。
- **烧录失败可诊断**：正确识别 `JL2CM3` 这类 J-Link 驱动名（此前被当成异常参数）；烧录失败时改读 J-Link 日志并过滤噪声告警，只留真正导致失败的信息。

v1.2.0 之后无对外中间版本。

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
