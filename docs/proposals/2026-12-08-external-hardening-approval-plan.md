# 外部加固与全局技能治理待拍板清单（工单 D-027）

> **红线声明**：以下 4 项变更涉及**全局 Antigravity 规则启用**、**26 个外部业务项目 `AGENTS.md` 加固**、**全局无关第三方技能（`lark-*`）软链裁剪**及**跨项目注册表迁移清理**。按范围红线要求，本次**零静默改动**；您只需回复批准的项编号（如「批准 A+D」或「全部批准 A+B+C1+D」），执行容器即可按下方一键方案原子落地并留存完整回滚备份。

---

## 拍板项 A（强烈推荐 · 收益最高）：启用全局防越界规则 `~/.gemini/AGENTS.md`

- **解决什么问题**：从架构底层**100% 免疫 `<skills>` 上下文预算折叠**，并利用 Antigravity 独立的 `20,000`-token `defaultRulesBudget` 与高于内置指令的优先级，在**所有 28 个项目、任何新旧会话**全局强制生效「反 `Plan → Execute` 自执行偏移 + 一步自动绑定 + 主控/出口 Skill 显式路径」。
- **底层依据**：已核实 T3 Code `linkAntigravityUserConfig` 自动将 `~/.gemini/AGENTS.md` 软链至隔离 `$GEMINI_HOME/AGENTS.md`。
- **影响面**：仅新增单个用户级规则文件 `~/.gemini/AGENTS.md`（当前不存在，零覆盖风险）；下一次新开/唤醒 T3 会话生效。
- **一键落地方案**：
  ```bash
  ln -s /Users/yibo/Projects/main-control-skill/t3-code/GLOBAL_AGENTS.template.md ~/.gemini/AGENTS.md
  ```
- **回滚方式**：`rm -f ~/.gemini/AGENTS.md`

---

## 拍板项 B（推荐）：批量加固 26 个外部业务项目 `AGENTS.md` 主控硬门禁

> 注：`main-control-skill` 本仓（第 27 个）已在本次直接补齐；`No project`（scratch）排除；`星图` 在 `http://127.0.0.1:8793` 已生效成果保持绝对不动。

按风险与缺口优先级分为 3 档，可按档或全量批准：

### B1 · P0 紧急补齐（7 个项目：5 个完全缺失 `AGENTS.md` + 2 个引用已失效 Codex 脚本）

| # | 项目 | 路径 | 当前缺口 | 建议动作 |
| --- | --- | --- | --- | --- |
| 1 | `Claude视频中国风` | `/Users/yibo/Projects/Claude视频中国风` | 无 `AGENTS.md` | 新建最小 `AGENTS.md`（写入标准硬门禁） |
| 2 | `亚马逊森林` | `/Users/yibo/Documents/company/deepseekHarness/亚马逊森林` | 无 `AGENTS.md` | 新建最小 `AGENTS.md` |
| 3 | `AISite` | `/Users/yibo/Documents/company/IdeaProjects/AISite` | 无 `AGENTS.md` | 新建最小 `AGENTS.md` |
| 4 | `腾讯会议纪要助手` | `/Users/yibo/Projects/meeting-scribe` | 无 `AGENTS.md`（且用 `gemini-pro-orchestrator`） | 新建最小 `AGENTS.md` |
| 5 | `Agent像素指挥台` | `/Users/yibo/Projects/agent-pixel-command` | 无 `AGENTS.md`（曾发生 Run 2 自执行） | 新建最小 `AGENTS.md` |
| 6 | `Zenvara` | `/Users/yibo/Documents/company/IdeaProjects/Zenvara/AGENTS.md` | 引用已删空的 `~/.codex/skills/codex-session-orchestration` 与过时 `gpt-5.6-sol` | 替换顶部主控段落为 T3/DSH 标准门禁 |
| 7 | `xmcp` | `/Users/yibo/Documents/company/deepseekHarness/xmcp/AGENTS.md` | 引用已删空的 `~/.codex/skills/codex-session-orchestration` | 替换顶部主控段落为 T3/DSH 标准门禁 |

### B2 · P1 补齐主控门禁（10 个项目：有 `AGENTS.md` 但零主控条款）

- `网球进化`（`/Users/yibo/Documents/company/deepseekHarness/网球进化/AGENTS.md`）
- `项目整合宣传`（`/Users/yibo/.t3/projects/project/AGENTS.md` —— 曾发生 `4ecc5857` 全流程越界自执行）
- `玄清`（`/Users/yibo/Documents/玄清/AGENTS.md`）
- `雷达台灯项目`（`/Users/yibo/Documents/company/deepseekHarness/雷达台灯项目/AGENTS.md`）
- `南京铁路项目`（`/Users/yibo/Documents/company/IdeaProjects/南京铁路项目/AGENTS.md`）
- `Spacebit Sub2API`（`/Users/yibo/Documents/company/IdeaProjects/spacebit-sub2api/AGENTS.md`）
- `MyCuppaMate`（`/Users/yibo/Documents/ChatGPT/MyCuppaMate/AGENTS.md`）
- `矢向 BMS`（`/Users/yibo/Documents/失向bms/AGENTS.md`）
- `nailCare`（`/Users/yibo/Documents/company/IdeaProjects/nailCare/AGENTS.md`）
- `合肥恒力`（`/Users/yibo/Documents/ChatGPT/合肥恒力/AGENTS.md`）

### B3 · P2 升级反 `Plan → Execute` + 一步自动绑定条款（9 个项目：已有部分主控条款）

- `大运作`、`本地网络优化`、`Spacebit统一监控`、`倪师中医`、`本机健康与磁盘管理`、`XiMa`、`Xigfor`、`harness自进化`、`星图`（仅在末尾增量追加反 `Plan → Execute` 与 T3 注册表口径，保留现有全部业务条款与运行态服务不动）。

- **安全落地方式**：全部采用**先留 `.bak-20261208` 备份 + 幂等标记块追加（`<!-- MAIN-CONTROL-GATE:START/END -->`）**，仅改 `AGENTS.md`，绝不触碰任何业务代码；Git 仓库保持可 `git diff` 逐项复核与回滚。

---

## 拍板项 C（可选 · 释放 `<skills>` 预算）：裁剪 `~/.gemini/config/skills/` 冗余 `lark-*` 软链 + 压缩 `egress-reply` 描述

> 说明：本次已压缩 `dsh-main-control`（实测 `272B`，第 3/32）与 `dsh-main-control-anywhere`（实测 `302B`，第 7/32）的渲染字节，两者无需删除 `lark-*` 即可稳定进入 `<skills>` 前 8 位。但 `egress-reply`（635B，归属 `大运作`）与 `xingtu-ops`（521B，归属 `星图`）仍会被 28 个 `lark-*` 挤出。

提供 3 个渐进选项（真实文件均保留在 `~/.agents/skills/lark-*`，仅移除 `~/.gemini/config/skills/` 下的软链，100% 可逆）：

- **C1（最小无损 · 推荐）**：仅移除 4 个纯转发桩软链（`lark-vc`、`lark-vc-agent`、`lark-note`、`lark-minutes`，其正文仅指向 `lark-meeting`），并顺手压缩 `大运作/skills/egress-reply/SKILL.md` 的 `description` 至 90B 内，让 `egress-reply` 也稳定常驻 `<skills>`。
  ```bash
  rm -f ~/.gemini/config/skills/lark-{vc,vc-agent,note,minutes}
  ```
- **C2（保留高频飞书）**：仅保留高频飞书技能（如 `lark-doc`、`lark-base`、`lark-im`、`lark-meeting`、`lark-shared`），移出其余 23 个低频 `lark-*` 软链。
- **C3（全面解耦）**：移除 `~/.gemini/config/skills/` 下全部 28 个 `lark-*` 软链（需要飞书能力时再按需读取 `~/.agents/skills/lark-*/SKILL.md`），让业务核心 Skill 100% 无竞争。
- **回滚方式**：`ln -s ../../../.agents/skills/<name> ~/.gemini/config/skills/<name>`

---

## 拍板项 D（推荐）：清理 `星图` 在 DSH 注册表的污染条目并初始化 T3 专属注册表

- **当前问题**：
  1. `/Users/yibo/.dsh/project-main-controls.json` 第 189–195 行 `星图` 的 `main_session_id` 被写入了 T3 ID `mcp:launch:6fd5aac336fa71c43a161b8513a3dd9e87caac09931dcbf862e73a6492625451`，存在误导 `大运作/scripts/sync_registry.py` 切回已关停 DSH 运行时的隐患；
  2. 新设计的 T3 专属注册表 `~/.t3/project-main-controls.json` 尚未初始化全量 27 个现有 T3 主控映射。
- **一键落地方案**（批准后执行）：
  1. 备份 `~/.dsh/project-main-controls.json` → 执行 `register_main_control.rb --unbind --runtime dsh /Users/yibo/Projects/xingtu` 清空 DSH 侧的 T3 污染 ID；
  2. 基于 `大运作/config/projects.registry.json`（或实时 `t3_thread_list`），将现有全部 27 个 `⭐ <项目>｜主控` 一次性写入隔离的 `~/.t3/project-main-controls.json`（均带 `auto_create_execution_threads: true`）。
- **回滚方式**：`cp ~/.dsh/project-main-controls.json.bak ~/.dsh/project-main-controls.json && rm -f ~/.t3/project-main-controls.json`

---

## 推荐一键组合

- **最省心闭环组合**：**批准 `A + B1 + C1 + D`**（1 分钟内全局免疫折叠 + 7 个高危项目补门禁 + 释放 4 个转发桩并保活 `egress-reply` + 清理 `星图` 注册表污染并初始化 27 个 T3 主控表）。
- **全量彻底加固组合**：**批准 `A + B(B1+B2+B3) + C1 + D`**。
