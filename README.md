# 主控 Skill（Main Control · T3 Code / DSH / Claude Code）

让 AI 编程助手像一个**项目主控**那样工作：一个主控会话只负责接需求、判业务域和派活，具体排查、写代码、跑测试、发版全部交给按持久业务域长期复用的执行容器，每次派发都带唯一任务编号，执行和验收直接在执行容器里完成。

## 核心规则

1. **主控只派发，严禁亲自干活**：主控负责理解需求、维护规则、做全量容器发现、多任务排串行序、写一屏以内的派发说明；读大段源码、改业务文件、跑构建/测试、启停服务和发布都交给执行容器。
2. **反制 `Plan → Execute` 自执行偏移**：无论底层模型或 Harness 是否内置 Plan Mode / `exit_plan_mode` 阶段流，主控的 Plan 终点永远是「派发给执行容器」，绝不允许进入单会话自执行流。
3. **用户明说即一步自动绑定（零二次确认）**：只要用户明确说「你是主控 / 你是这个项目的主控 / 你来主控」，立即一步到位自动写入当前运行时注册表、自动改名为 `⭐ <项目名>｜主控`、自动核查门禁，不再追问「要不要顺手绑定」。
4. **T3 Code 与 DSH 双运行时注册表硬隔离**：
   - T3 Code（`$T3CODE_THREAD_ID`）→ `~/.t3/project-main-controls.json`（字段 `main_thread_id`）
   - DeepSeek Harness（`$DSH_SESSION_ID`）→ `~/.dsh/project-main-controls.json`（字段 `main_session_id`）
   - 脚本内置命名空间硬校验，严禁将 T3 线程 ID 写入 DSH 注册表，彻底杜绝误判 `role=execution` 与跨端路由污染。
5. **防 `<skills>` 预算折叠**：主控双 Skill 的 frontmatter `description` 严格控制在 100 UTF-8 字节内（避开 Antigravity 按字节升序装包淘汰），并配套 `t3-code/GLOBAL_AGENTS.template.md`（走独立 20,000-token `defaultRulesBudget` 通道）。
6. **按持久业务域复用，忙也不开副本**：同业务域容器忙碌时照样排队续派，不建 `xxx-2` 编号副本；确实无合适容器时，主控默认全权自主新建（`auto_create_execution_threads=true`），纯继承主控模型。
7. **派完即止，无回执不轮询**：派发成功后立即结束，明确交代容器链接与任务编号，不轮询、不盯进度、不替容器验收或动手。

## 目录结构

| 路径 | 说明 |
| --- | --- |
| `dsh/` | `dsh-main-control` 唯一事实源（`SKILL.md` + 3 个双运行时 Ruby 脚本：`main_control_role.rb`、`register_main_control.rb`、`worktree_preflight.rb`） |
| `dsh-anywhere/` | `dsh-main-control-anywhere` 唯一事实源（用户明说主控一步自动绑定） |
| `claude-code/` | Claude Code 版 `SKILL.md` + `MAIN_CONTROL.template.md` |
| `t3-code/` | T3 Code 全局规则模板（`GLOBAL_AGENTS.template.md`）、项目门禁模板（`PROJECT_AGENTS_GATE.template.md`）与主控开场模板（`OPENING_PROMPT.template.md`） |
| `scripts/` | 全量同步与软链一致性脚本（`sync_skills.sh`）与自动化验证套件（`test_main_control.rb`） |
| `docs/` | 根因复盘报告（`docs/reports/`）与外部加固待拍板方案（`docs/proposals/`） |

## 快速同步与验证

```bash
# 检查运行态 Skill 与 5 大全局目录软链一致性（只读）
./scripts/sync_skills.sh --check

# 同步源仓库至 ~/.dsh/skills/ 并修复 5 大全局目录软链（自动备份 .bak）
./scripts/sync_skills.sh --apply

# 运行聚焦自动化验证（双运行时角色检测、防污染、一步绑定、预算排名、软链校验）
ruby scripts/test_main_control.rb
```

## License
MIT
