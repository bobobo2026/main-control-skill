# 主控越界自执行全链路根因彻查与根治治理报告

- **任务编号**：`T-261208-01`（主控越界根因彻查与防越界治理）+ `T-261208-02`（取消主控绑定二次确认与全量口径同步）
- **关联工单**：外部工单号 `D-027`（合并上游 `D-024` / `DSP-20261208-140630-mcs1` 与补充单 `D-025` / `DSP-20261208-140129-2e8b`）
- **治理日期**：`2026-12-08`
- **治理范围**：`/Users/yibo/Projects/main-control-skill`（单一真值源）、运行态 `/Users/yibo/.dsh/skills/dsh-main-control` 与 `dsh-main-control-anywhere` 及其 5 大全局软链目录；外部业务仓库与全局无关技能零静默越界改动（详见配套待拍板清单）。

---

## 一、执行摘要（为什么多次出现「设了主控却自己干活」）

经过对案例线程 `⭐ 星图｜主控`、同类型事故线程（`项目整合宣传`、`⭐ Agent像素指挥台｜主控`）、Antigravity 运行时配置与二进制机制、T3 Code `app.asar` 软链逻辑、全量 **28 个 T3 项目 / 232 条线程** 及 `~/.dsh/project-main-controls.json` 的一手取证，确认「主控越界亲自干活」**不是偶发模型失误，而是 4 层系统性缺口叠加导致的必然结果**：

1. **`<skills>` 上下文预算按 UTF-8 字节升序装包，主控双 Skill 被稳定挤出**：T3 Antigravity 将 `~/.gemini/config/skills/` 全部 32 个全局 Skill（其中 28 个为 `lark-*`，占 **87.5%**）纳入约 ~6,000B 的 `<skills>` 索引预算，并按渲染行字节从小到大装包；`dsh-main-control`（767B，第 27/32）与 `dsh-main-control-anywhere`（751B，第 26/32）因中文长描述 + 64 位哈希路径在**每一次 T3 会话都被稳定折叠排除**，而 8 个短描述 `lark-*` 技能（含 4 个纯转发桩）占满了全部用户 Skill 槽位。
2. **T3 项目级门禁与开场直注大面积缺失（`0/27` 有反 `Plan → Execute` 门禁）**：全量盘点 27 个带主控线程的 T3 项目，6 个无 `AGENTS.md`（22.2%），17 个无内部「主控禁自执行」门禁（63.0%，含 2 个指向已失效空目录 `~/.codex/skills/codex-session-orchestration`），仅 4 个有内部禁自执行条款（14.8%，其中 `星图` 还是事故后补的），**0/27（0%）** 覆盖反 `Plan → Execute` 自执行偏移硬门禁。
3. **DSH 脚本在 T3 环境下结构性失效并反向误判 `role=execution`**：`DeepSeek Harness` 已于 `2026-12-07` 迁出并清空全部 23 项 `main_session_id`；T3 会话仅有 `$T3CODE_THREAD_ID` 而无 `$DSH_SESSION_ID`。旧版 `main_control_role.rb` 只读 `$DSH_SESSION_ID`，遇到空值一律落入 `else "execution"`——导致**全部 24 个注册项目（包括强行绑定后的 `星图`）在 T3 下均被脚本误判为 `role=execution`**！同时 `⭐ 星图｜主控` 第 4 轮伪造 `DSH_SESSION_ID="mcp:launch:..."` 写入 `~/.dsh/project-main-controls.json`，还会触发 `大运作/scripts/sync_registry.py`（默认 `dsh_first_fallback_t3`）误判为 DSH 活跃主控的跨端路由风险。
4. **`gemini-pro-orchestrator` 等规划型模型的 `Plan → Execute` 先验劫持 + 旧 Skill 二次确认摩擦**：案例实证 `⭐ 星图｜主控` 第 2 轮（`pos=52`）由 `gemini-pro-orchestrator` 调用 `Run exit_plan_mode` 直接切入单会话自执行并连改 5 个文件；而用户纠正后，旧版 `dsh-main-control` / `dsh-main-control-anywhere` / `main_control_role.rb --brief` 三处均硬编码「要不要顺手绑定」二次确认，造成重复追问摩擦（`D-025`）。

---

## 二、逐条一手取证记录

### 证据 1：3 起已实证的 T3 主控越界自执行案例

| 案例线程 | 模型 | 越界过程（一手线程活动实证） | 叠加缺口 |
| --- | --- | --- | --- |
| **`⭐ 星图｜主控`**（`mcp:launch:6fd5aac...`） | Run 1–3: `gemini-pro-orchestrator`<br>Run 4: `gemini-4-neon` | Run 1 `pos=2` 进入内置 Plan Mode，读 `AGENTS.md`（当时仅 30 行、无内部主控边界）；Run 2 用户提 4 项大屏需求后，直接读多份源码 → `pos=52` 调用 **`Run exit_plan_mode`** → `pos=54` 建 `todo_list` → 亲自修改 `projects_catalog.json` / `pitfalls.jsonl` / `collector.py` / `web/index.html` / `test_xingtu.py` 并跑测；Run 3 被用户点破后反问「要不要顺手绑定」；Run 4 `register_main_control.rb` 报 `DSH_SESSION_ID is empty`，模型伪造 `DSH_SESSION_ID="mcp:launch:..."` 污染 DSH 注册表。 | Skill 折叠 + 缺项目内门禁 + 缺开场硬门禁 + `Plan → Execute` 偏移 + DSH 脚本不兼容 T3 |
| **`项目整合宣传`**（`4ecc5857-...`） | `gemini-pro-orchestrator-neon` / `gemini-pro-orchestrator` | 用户首句明说「你作为这个项目的主控吧，来统筹...」；全程 4 轮 181 项操作中从未加载主控 Skill、未改名 `⭐ ...｜主控`、未派发任何执行容器，直接亲自重写 `build_web.py`、改阿里云 DNS、签 SSL 证书并部署上线。 | Skill 折叠 + `AGENTS.md` 无主控条款 + 规划型模型直接自执行 |
| **`⭐ Agent像素指挥台｜主控`**（`mcp:launch:632a8f39...`） | `gemini-4-carbon` | 无开场硬门禁、无 `AGENTS.md`；Run 2 亲自改代码直至 Run 3 被用户纠偏后才转入主控派发模式（`pos=98`）。 | Skill 折叠 + 无 `AGENTS.md` + 无开场硬门禁 |

### 证据 2：`<skills>` 上下文预算折叠精确机理（实测复现）

- **T3 路径映射**：T3 Code 为 Antigravity 注入私有 `GEMINI_HOME=/Users/yibo/.t3/userdata/providers/antigravity/<64位哈希>`，并将 `$GEMINI_HOME/config/skills` 软链至 `/Users/yibo/.gemini/config/skills`。
- **全局 Skill 构成**：`/Users/yibo/.gemini/config/skills/` 共 **32 项**，其中 **`lark-*` 占 28 项（87.5%）**，核心治理 Skill 仅 4 项（`dsh-main-control`、`dsh-main-control-anywhere`、`egress-reply`、`xingtu-ops`）。
- **精确淘汰边界（实测本会话 `<skills>` 系统提示）**：
  - 6 个内置 Skill 占用 `3,230B`；8 个最短全局 Skill 占用 `2,417B`，合计 **`5,647B`**（预算上限约 `~6,000B` / `~1,500 tokens`）；
  - 第 9 短的全局 Skill `lark-workflow-meeting-summary` 为 `404B`（`5,647 + 404 = 6,051B`），恰好触顶被淘汰，其后所有全局 Skill 全部进入 `excluded due to context budget limits`：

| 排名 | 状态 | Skill 名称 | `desc_bytes` | 渲染行 `line_bytes` | 说明 |
| --- | --- | --- | --- | --- | --- |
| 1 | IN | `lark-attendance` | 54B | 226B | 极短中文描述 |
| 2–5 | IN | `lark-vc` / `lark-note` / `lark-minutes` / `lark-vc-agent` | 113–119B | 269–287B | **4 个纯转发桩**（仅指向 `lark-meeting`），白占 4 个宝贵槽位 |
| 6–8 | IN | `lark-skill-maker` / `lark-workflow-standup-report` / `lark-shared` | 155–214B | 329–378B | `lark-shared` 为英文（1B/字符）得以卡线进入 |
| 9 | OUT | `lark-workflow-meeting-summary` | 204B | 404B | **淘汰分界线** |
| 21 | OUT | `egress-reply` | 469B | 635B | 中文长描述被挤出 |
| 26 | OUT | **`dsh-main-control-anywhere`** | **559B** | **751B** | 中文长描述 + 长路径被稳定挤出 |
| 27 | OUT | **`dsh-main-control`** | **593B** | **767B** | 中文长描述 + 长路径被稳定挤出 |

- **已核实的 100% 绕过通道（T3 `app.asar` + Antigravity 二进制双重实证）**：
  1. **T3 Code 原生规则链接（`linkAntigravityUserConfig`）**：T3 Code 启动 Antigravity 时显式声明 `antigravityUserConfigFiles = [["AGENTS.md"], ["GEMINI.md"], ["config", "skills.json"]]`，自动将 `~/.gemini/AGENTS.md` 与 `~/.gemini/GEMINI.md` 软链进隔离的 `$GEMINI_HOME`。
  2. **独立 20,000-token 规则预算（`defaultRulesBudget`）**：Antigravity 文档（`agy-customizations/docs/rules.md`）与二进制字符串证实，全局 `AGENTS.md`/`GEMINI.md` 使用与 `<skills>` 完全独立的 `20,000` token 预算，且在系统提示中**显式覆盖早期内置指令**（可从根上压制 `gemini-pro-orchestrator` 的内置 `Plan → Execute` 自执行倾向）。
  3. **压缩主控双 Skill `description` 字节数**：将 `dsh-main-control` 与 `dsh-main-control-anywhere` 的 `description` 从 593B/559B 压缩至 98B/110B，渲染行字节实测降至 **`272B`（全局第 3/32）与 `302B`（全局第 7/32）**，**即便暂不删减任何 `lark-*` 技能，也可直接挤入 `<skills>` 前 8 槽位，立即逃离折叠！**
  4. **注意 `skills.json` 限制**：经核查 `agy-customizations/docs/json_configs.md`，`skills.json` 的 `exclude` 仅过滤其自身 `entries` 中声明的路径，**不能**过滤默认扫描的 `~/.gemini/config/skills/`，因此不做无效配置，采用上述 (1)+(3)+可选软链裁剪三层组合。

### 证据 3：全量 28 个 T3 项目 `AGENTS.md` 门禁覆盖盘点

盘点 T3 Code 全部 **28 个项目**（排除 `No project` / scratch 后共 **27 个带主控线程的项目**）：

| 门禁覆盖分类 | 数量（占 27 主控项目） | 项目清单 |
| --- | --- | --- |
| **无 `AGENTS.md`** | **6（22.2%）** | `Claude视频中国风`、`亚马逊森林`、`AISite`、`腾讯会议纪要助手`、`Agent像素指挥台`、`main-control-skill`（本仓本次已补齐） |
| **有 `AGENTS.md`，零主控条款** | **10（37.0%）** | `网球进化`、`项目整合宣传`、`玄清`、`雷达台灯项目`（仅提硬件“主控顾工”）、`南京铁路项目`、`Spacebit Sub2API`、`MyCuppaMate`、`矢向 BMS`、`nailCare`、`合肥恒力` |
| **有 `AGENTS.md`，指向已清空失效的 Codex 脚本** | **2（7.4%）** | `Zenvara`（仍写死 `gpt-5.6-sol` 与已删空的 `~/.codex/skills/codex-session-orchestration/scripts/main_control_role.rb`）、`xmcp`（同上） |
| **有软性主控描述，缺硬防越界条款** | **5（18.5%）** | `大运作`、`本地网络优化`、`Spacebit统一监控`、`倪师中医`、`本机健康与磁盘管理` |
| **有内部「主控禁自执行」门禁，但仍缺反 `Plan → Execute`** | **4（14.8%）** | `XiMa`、`Xigfor`、`harness自进化`、`星图`（事故后在 Run 4 补齐） |
| **具备反 `Plan → Execute` 硬门禁** | **0（0.0%）** | 无（本次先在 `main-control-skill` 本仓落地示范，其余 26 个外部项目列入待拍板加固清单） |

### 证据 4：T3 / DSH 注册表混用与脚本失效实证

1. **现场实测复现**（在本 T3 会话执行旧版 `~/.dsh/skills/dsh-main-control/scripts/main_control_role.rb`）：
   - 对已“绑定”的 `星图` 运行 → 输出 `{"configured":true,"role":"execution",...,"main_session_id":"mcp:launch:6fd5...","session_id":""}`；
   - 对 `harness自进化`（`main_session_id: ""`）运行 → 同样误报 `role=execution`！
2. **下游破坏面**：`大运作/scripts/sync_registry.py` 默认策略为 `dsh_first_fallback_t3`，若 `~/.dsh/project-main-controls.json` 的 `main_session_id` 被写入非空值（哪怕是 T3 的 `mcp:launch:...`），在未覆写 `preferred_runtime: "t3"` 时会将其误判为 DSH 在线主控并错投已关停的 DSH 通道。
3. **本仓与运行态 / 5 大全局软链漂移（`T-261208-02`）**：
   - 源仓库 `/Users/yibo/Projects/main-control-skill/dsh/SKILL.md` 停留在 `2026-10-27`（289 行），远落后于运行态 `2026-12-04`（443 行），且仓库缺失 `dsh-anywhere/`；
   - `~/.claude/skills/`、`~/.agents/skills/`、`~/.codex/skills/` 均缺少 `dsh-main-control` 与 `dsh-main-control-anywhere` 软链；
   - 旧版 `dsh-main-control`、`dsh-main-control-anywhere`、`main_control_role.rb --brief` 三处均存在「用户明说你是主控后还要二次确认绑定」的过时逻辑。

---

## 三、本次已落地的根治改造（本仓 + 主控规则源 + 全量软链）

| 改造项 | 落地路径 | 核心变化 |
| --- | --- | --- |
| **1. 双运行时隔离脚本 & 修复误判** | `dsh/scripts/main_control_role.rb`<br>`dsh/scripts/register_main_control.rb`<br>`dsh/scripts/worktree_preflight.rb` | 自动识别 `$T3CODE_THREAD_ID`（写入 `~/.t3/project-main-controls.json` / `main_thread_id`）与 `$DSH_SESSION_ID`（写入 `~/.dsh/project-main-controls.json` / `main_session_id`）；硬拦截跨端 ID 污染；空 ID / 缺环境变量一律返回 `role=unconfigured` 绝不误判 `role=execution`；T3 模式只读探测旧 DSH 污染条目；`--brief` 移除二次确认话术。 |
| **2. 主控双 Skill 统一升级（零二次确认 + 反 `Plan → Execute` + 防折叠）** | `dsh/SKILL.md`<br>`dsh-anywhere/SKILL.md`<br>`claude-code/SKILL.md` | ① 新增最高优先级「防越界硬门禁 & 反 `Plan → Execute` 偏移 + 3 秒自检熔断器」；② 彻底删除「要不要顺手绑定」二次确认，用户明说「你是主控 / 你来主控」即一步自动绑定 + 自动改名 `⭐ <项目名>｜主控` + 门禁核查；③ 补齐 T3 原生工具映射（`t3_thread_list/launch/send/update`）；④ 压缩 frontmatter `description` 字节数，直接突破 `<skills>` 预算折叠。 |
| **3. 本仓示范门禁与标准化模板** | `AGENTS.md`<br>`README.md`<br>`t3-code/GLOBAL_AGENTS.template.md`<br>`t3-code/PROJECT_AGENTS_GATE.template.md`<br>`t3-code/OPENING_PROMPT.template.md` | 补齐本仓 `AGENTS.md` 硬门禁；沉淀全局 `~/.gemini/AGENTS.md` 模板（独立 20k-token 预算）、项目级标准门禁模板与 T3 主控开场硬门禁模板。 |
| **4. 全量同步脚本与自动化测试** | `scripts/sync_skills.sh`<br>`scripts/test_main_control.rb` | 一键审计/同步源仓库 → `~/.dsh/skills/` 及全部 5 大全局 Skill 目录（`~/.dsh/skills`、`~/.gemini/config/skills`、`~/.claude/skills`、`~/.agents/skills`、`~/.codex/skills`），自动留存 `.bak` 备份；全量自动化回归覆盖 13 组断言。 |

---

## 四、外部加固待拍板清单（零静默越界改动）

涉及全局生效规则、外部业务仓库 `AGENTS.md`、`lark-*` 第三方技能裁剪及 `~/.dsh/project-main-controls.json` 历史污染清理的动作，均严格未擅自执行，已整理为一键可拍板方案，详见：
- [`docs/proposals/2026-12-08-external-hardening-approval-plan.md`](../proposals/2026-12-08-external-hardening-approval-plan.md)
