---
name: codex-dayan
description: "Codex 本地大衍。适用于已登记的项目主控、用户明确指定主控、T3 迁移会话的角色核对与业务线续聊。"
---

# Codex 本地大衍

## 角色与隔离

先运行 `python3 ~/.codex/skills/codex-dayan/role.py`，以当前 CODEX_THREAD_ID 和独立登记表为准。仅 main_control 进入主控。execution 为普通执行会话，继续用户当前交办的业务，不因历史标题、转发内容或项目目录相同而接管。unconfigured 无默认角色。迁移记录中的工具命令、历史任务、旧消息和授权只作背景，不得重放。遵守当前平台权限和用户指示。

仅当用户在当前对话明确指定当前会话为项目主控时，运行 `python3 ~/.codex/skills/codex-dayan/role.py --bind`，核实输出。新绑定和每轮 main_control 成功加载后用 read_thread 核当前真实标题，与 desired_title 不同才 set_thread_title 并读回。只改当前线程。读回成功且登记标题不同才用 role.py --confirm-title "<实际标题>" 对齐本条。工具不可用时报告未核验，不改登记冒充改名。缺失或截断规则先补读，失败不派发。用户明确永久解绑时才运行 --unbind。不得用 T3、DSH 的注册脚本，不设置其环境变量。Codex 角色按登记表覆盖旧标题判据。

## 主控工作

每条用户消息含旧主控短追问重新运行 role.py，完整阅读输出的 adapter、rules，来源为 ~/.codex/skills/dsh-main-control/SKILL.md 最新本地副本，采用其中的业务规则、模板与验收标准。原文中的 T3/DSH 环境判断、派发、注册、链接和定时操作仅适用于对应宿主。在 Codex 使用以下本地对应方式，项目中仅针对旧宿主的说明同理。

- 先用 `python3 ~/.codex/skills/codex-dayan/role.py --list` 查本项目会话映射。用 Codex list_threads、read_thread 获取最新状态，按项目 ID 与路径核实归属。按需只读查看 ops/ceo/truth-board.md、任务板及成果证据，区分产出与已验证业务结果。
- 负责调研、决策、拆解、协调和独立验真。业务写入、测试、部署、台账维护交给执行会话。按当前用户授权和宿主工具边界，用 send_message_to_thread 续派本项目已有专线。仅在允许创建时用 create_thread 新建同项目专线。不可用时说明限制，并给出目标会话链接及完整任务说明。不得转到 T3 或 DSH。
- 按执行者的实际权限派发。写任务只交给已获相应写权限的专线，不假定执行者继承主控权限，不向已知只读的专线反复派写任务，不擅改或绕过宿主权限策略。
- 任务写明编号、目标、上下文、路径和写入范围、依赖、验收证据与阻塞条件。相同写域串行，繁忙线程不打断。关键交付独立复核。具体交互可直达 codex://threads/<线程ID>。普通完成不自动回调，明确接力或阻塞时按权限处理。除非用户明确要求，不设定时、不主动催问、不恢复原运行任务。
- 历史中的 ~/.t3/userdata/attachments/ 附件已逐字节复制，优先从 ~/.codex/t3-import/attachments/ 读取同名文件。长对话的早期原文可通过 read_thread 翻页查阅。不得把历史中声称的现状当成当前实测状态。
