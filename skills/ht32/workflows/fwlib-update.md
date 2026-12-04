# HT32 工程固件库整体更新（fwlib-update 工作流）

> 本文件是 `ht32` 主 Skill 的内部工作流（无 frontmatter，不是独立宿主 Skill），由主入口 `SKILL.md` 按意图路由进入。

把已有工程从旧固件库整体更新到 code MCP 当前库：`library/` 与 `utilities/`（M4 另含
`middlewares/`）整套替换，六类配置文件按配置项把旧值迁移到新版文件。

**新版文件是唯一底稿，严厉禁止把新旧版文件合并在一起**：只在新版文件里改同名配置项的
值/启用状态，不插入旧文件内容、不拼接段落。

## 前置

1. 执行内部工作流 **env-check**（读取主包 `workflows/env-check.md` 按其流程执行）
2. 定位工程根目录：`--project` 指定 > 当前 workspace > 询问用户
3. 读取 `<工程根>/HT32_PROJECT.md`；不存在 → 先执行内部工作流 **project-context**（init）
4. 读取工程 `manifest/files.json`、`manifest/project-lock.json`；缺失 → **阻断**：
   该工程不是本工具导出的工程，无法判断用户改动与刷新台账

## 执行流程

### 第 1 步 · 更新前告知与确认（必做）

先向用户列出本次将替换的**具体目录与文件**，不要只说“更新库”：

- 目录：`library/`、`utilities/`；M4 工程另含 `middlewares/`；随包 `licenses/`、根 `README.md`、`manifest/`
- 六类配置文件（按工程实际路径逐个列出）：
  `ht32_op.s`、`*_DebugSupport.ini`、`startup_*.s`、`*_usbdconf.h`、`*_conf.h`、`system_*.c`

然后**明确询问用户**：这些目录/文件你有没有改过？改过哪些？

同时用 `manifest/files.json` 的 SHA256 实测哪些文件被改过；用户回答与实测不一致时，
以实测为准并说明差异，不猜测。用户确认继续后才进入导出与生成清单。

### 第 2 步 · 取新库

- code MCP `export_project_bundle`：同 `config_id`、同 `project_name`，云端模式取 zip
- runtime 下载并解压：

```
python "<global-skill-root>\_ht32-runtime\ht32.py" fetch --url "<zip URL>" --out "<临时>/bundle.zip" --sha256 "<SHA256>" --extract "<临时>/bundle"
```

- 校验新包 `config_id` / 芯片 / 板型 / 编译链 / 时钟 / retarget 与工程一致；不一致 → 阻断

### 第 2.5 步 · 库版本一致性预检（多 IC 工程与旧工程必做）

```
python "<global-skill-root>\_ht32-runtime\ht32.py" fwlib precheck --project "<工程根>" --reference "<新库目录>" --chip "<型号>" --extra-driver "<驱动文件名>"
```

`--chip` 按 `ic_table.ini` 的芯片逐个传（可重复），`--extra-driver` 按 `EXTRA_DRIVERS` 逐项传。
结论 `blocked` → **不得继续生成/替换**，把 `issues` 原样给用户。校验口径：

- `library/` 与 `utilities/` 必须是**同一份现行官方包整包**（diff 计数为 0）；只换一半或整体旧快照都阻断
- 器件头 `$Rev:: n n n n $` 必须与现行包一致（旧快照会缺芯片宏与寄存器字段）
- 芯片是否受支持 = 设备头 `USE_HT32F...` 守卫列表 + `ht32_config.h` 别名链（先解析别名再判断），不假定宏名
- `EXTRA_DRIVERS` 逐项校验文件存在（如 `ht32f5xxxx_qspi.c` 在现行官方包中不存在，生成前移除）
- `system_*.c` 时钟补丁模式按家族确认：`HSE_ENABLE`+`PLL_CLK_SRC` 与仅 `HCLK_SRC` 两种并存，生成器不能假定唯一模式

### 第 3 步 · 生成变更清单（只读）

```
python "<global-skill-root>\_ht32-runtime\ht32.py" fwlib plan --project "<工程根>" --new-bundle "<新库目录>"
```

把结果展示给用户：

- `library/`、`utilities/`（+M4 `middlewares/`）的增删改与用户私改文件
- 六类配置文件的迁移项（旧值 → 新版写入）、新版新增项、待裁决项
- DFP 随包版本变化
- `uvprojx` / `uvoptx`、`it.c` 等未列入替换范围的文件差异（只报告，不修改）

**本步不动工程文件。**

### 第 4 步 · 逐项裁决

待裁决项逐条问用户，并把决定写入 decisions JSON：

```json
{"decisions": {"<待裁决项 id>": "<accept_new|use_new|keep_current|overwrite|keep|abort>"}}
```

| 类型 | 可选决定 |
|---|---|
| 旧有新无 | `accept_new`（接受新版已无此项）/ `abort` |
| 同名多处、多行宏、结构不一致 | `use_new`（该项不迁移，用新版）/ `abort` |
| 新版没有该配置文件 | `keep_current` / `abort` |
| utilities 改过的非头文件 | `overwrite` / `keep` / `abort` |
| utilities 用户新增文件 | `overwrite`（删除）/ `keep` / `abort` |

任一 `abort` → 停止，不落盘。

### 第 5 步 · 整套替换

```
python "<global-skill-root>\_ht32-runtime\ht32.py" fwlib apply --project "<工程根>" --plan "<plan.json>" --yes
```

存在待裁决项时，追加 `--decisions "<decisions.json>"` 再执行；无待裁决项可省略。

- 先校验工程自 `plan` 后未被改动；staging 全部算完后才备份并整套替换
- 备份 zip 写全局数据目录；备份不可写 → 阻断，不降级
- 替换范围：`library/`、`utilities/`（+M4 `middlewares/`）、`licenses/`、根 `README.md`、
  六类配置文件、`manifest/`

### 第 6 步 · 台账与验证

- 执行内部工作流 **project-context**（update）：第 7 节库版本改为新库实测值，变更记录追加本次更新
- `workflow run --project <工程根> --steps build`，目标 **0 Error 0 Warning**
- 汇报：替换目录、迁移项、裁决项、备份路径、DFP 变化、未迁移项（如有）
- 编译失败 → 按日志与新版库知识修正；反复失败 → 停止并报告首错误 + 日志路径

## 配置项规则

| 文件 | 提取规则 |
|---|---|
| `*_conf.h`、`*_usbdconf.h`、utilities 被改过的 `.h` | `#define`；排除 include guard、`__` 开头、函数式宏 |
| `system_*.c` | `#define`，只取带尾注释的配置项；`VCO_MIN`、`WS0_CLK` 等无注释库内常量不迁移 |
| `startup_*.s` | EQU 白名单：`USE_HT32_CHIP_SET` / `USE_STACK_ON_TOP` / `Stack_Size` / `Heap_Size` |
| `ht32_op.s` | EQU 白名单：`FLASH_OPT` / `OB_PP0~3` / `OB_CP` / `BOOT_OPT` / `BOOTOPTV` / `WDT_OPT` / `WRITERCK_*` |
| `*_DebugSupport.ini` | 同地址 `_WDWORD(addr, value)` 的 value |

- 同名项：用旧值、旧启用/注释状态写入新版对应行
- 旧有新无：不插入新文件，列为待裁决
- 新有旧无：保留新版默认，仅列出
- 同名多处、跨 `#if`、多行宏：判歧义，逐项裁决

## 失败处理

| 情况 | 处理 |
|---|---|
| 工程缺少 `manifest/` | 阻断，说明无法判断用户改动与刷新台账 |
| 新库工程 `config_id` / 芯片 / 板型不一致 | 阻断，不跨工程更新 |
| 用户回答改过、但实测未改（或反之） | 以 manifest 实测为准并说明差异，不猜测 |
| 待裁决项未全部有决定 | 阻断，零落盘 |
| 用户选择放弃 | 阻断，零落盘 |
| `plan` 后工程被改动 | 阻断，要求重新执行 `fwlib plan` |
| 备份目录不可写 | 阻断，不降级 |
| 编译失败 | 按日志与新版库知识修正；反复失败停止并报告首错误 + 日志路径 |
| 本 Skill 自身缺陷 | code MCP `submit_feedback(issue_type="skill_defect")` 上报（附版本号 + 现象 + 日志路径） |

## 核心规则

- **整套更新**：`library/`、`utilities/`、配置文件和随包资产一起替换；不允许只更新其中一部分
- **新版文件是唯一底稿**：只改同名配置项的值/启用状态，**禁止新旧文件合并**
- **旧有新无不插入**：列为待裁决，接受新版无此项或放弃更新
- **库更新不依赖旧库基线**：旧库在不在 MCP 都按配置项迁移；旧库版本只用于展示
- `library/` 按用户约定直接覆盖；检测到改动只列清单并备份
- `uvprojx` / `uvoptx` / `it.c` 不在本次替换与迁移范围，差异只报告
- IAP/OTA 联合工程、跨系列不适用

## 全局 runtime 与项目数据边界

> 数据边界：项目 `.ht32-skills/` 只允许保存 `config.json`；state / cache / logs 写全局数据目录（不可写时降级，见 SKILL.md「数据目录与宿主沙箱」）。
