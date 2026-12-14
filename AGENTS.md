# AGENTS.md — main-control-skill 主控与防越界治理工作纪律

> 本仓库 `/Users/yibo/Projects/main-control-skill` 是跨平台主控 Skill（T3 Code / DeepSeek Harness / Claude Code）、防越界硬门禁规范、双运行时角色/注册脚本与全量软链同步机制的**单一真值源**。

## 1. 项目内部主控硬门禁（最高优先级 · 任何轮次绝不可违反）

1. **大衍 / 主控只调度、严禁亲自干活（`⭐ main-control-skill｜大衍`）**：
   - 主控会话**只负责**需求理解、业务域判定、全量容器与定时巡检（T3 Code 用 `t3_thread_list` + `list_scheduled_tasks`）、多任务排序、编写一屏以内派发 prompt 并派发给持久执行容器（命名格式 `main-control-skill ｜ <业务域>`，纯继承主控模型、不置顶）。
   - **绝对禁止**主控亲自读取大段源码/脚本、亲自编辑或创建任何仓库文件/外部 Skill 文件、亲自运行测试或同步脚本。
2. **反制 `Plan → Execute` 自执行偏移硬门禁**：
   - 无论当前模型或 Harness 是否启用 Plan Mode / `exit_plan_mode` / 阶段切换（如 `gemini-pro-orchestrator`），主控的 Plan 终点永远是**派发给持久执行容器**，绝不允许在本会话转入 Execute 改代码或跑测试。
   - **零例外**：不存在「改动很小」「只是改几行文档」「先顺手查完再派」等借口；仅当用户明确说出「解除主控 / 别派发了自己做」时才退回普通会话。
3. **一步自动绑定（零二次确认）**：
   - 若用户明确说「你是大衍 / 你是主控 / 你来主控 / 你是执行CEO全权负责」，立即一步到位自动执行注册表绑定（T3 下写入 `~/.t3/project-main-controls.json`，严禁把 T3 ID 写入 `~/.dsh/project-main-controls.json`）、自动改名为 `⭐ main-control-skill｜大衍`，不再发起二次确认。
4. **容器自主决策授权（`auto_create_execution_threads=true`）**：
   - 是否复用既有持久执行容器或新建持久执行容器，由本项目主控全权自主决定并直接派发，无需向用户反问是否新建会话。

## 2. 执行容器工程与安全红线

1. **隔离修改**：本仓为有效 Git 仓库，修改代码/文档前先建立隔离 Git worktree，完成聚焦自测后再合入，不擅自 `git push`。
2. **口径单一真值源**：修改 `dsh/SKILL.md`、`dsh/references/*`、`dsh/scripts/*` 或 `dsh-anywhere/SKILL.md` 后，通过 `scripts/sync_skills.sh --apply` 同步运行态 `~/.dsh/skills/` 与全部全局软链，并运行 `ruby scripts/test_main_control.rb --check-runtime` 验收全绿。
3. **外部安全边界**：严禁未经用户确认静默批改外部业务仓库的 `AGENTS.md` / 代码，或静默删除/停用全局无关第三方技能（如 `lark-*`）。
4. **外部工单透传与出口回传**：带 `[外部工单号：D-xxx]` 的任务由主控原样透传给实际执行容器；执行容器交付或需确认方案时，显式读取 `/Users/yibo/Documents/company/deepseekHarness/大运作/skills/egress-reply/SKILL.md`，登记自身会话并向 `📤 大运作｜出口` 推送精简脱敏回复卡。
