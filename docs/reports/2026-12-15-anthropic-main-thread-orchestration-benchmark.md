# Anthropic 官方 Claude 主线程编排体系对标分析与架构吸收清单

> **报告日期**：2026-12-15（任务 `T-261215-06`）
> **对标范围**：Anthropic 官方公开文档、工程博客与已公开验证架构（Claude Code Agent Teams / Coordinator Mode、新版 Claude Projects、*How we built our multi-agent research system*、*Building effective agents*）；不臆测未公开内部实现。

---

## 一、Anthropic 官方主线程编排四大一手支柱

### 1. Claude Code Agent Teams（Lead + Teammates 协同原语）
*来源：Anthropic Claude Code 官方文档（Agent Teams / Subagents / Hooks）*
- **Delegate Mode（委派锁）**：将 Team Lead 严格锁定在协调、拆解、派发、任务再分配与结果综合职责，防止 Lead 忍不住亲自抢写代码——对应本体系的反 `Plan → Execute` 自执行偏移硬门禁。
- **Shared Task List（共享任务板 + 依赖与认领锁）**：任务状态（`pending / in_progress / completed`）与依赖关系（`blockedBy / blocks`）落在跨会话共享状态层，天然防止多代理撞车与重复认领，前置依赖完结后自动解锁下游。
- **Mailbox（点对点异步邮箱）**：支持 Lead ↔ Teammate 及 Teammate 之间直接异步通信（`write` / `broadcast`），避免所有细节都挤爆主线程上下文。
- **用户直连任意 Teammate（零割裂双入口）**：在 `in-process` 模式按 `Shift+Up/Down` 或在 `split panes`（`tmux` / `iTerm2`）中直接切入任意 Teammate 面板对话，无需事事经由 Lead 中转传话。
- **生命周期质量门禁钩子（`TeammateIdle` / `TaskCompleted`）与高危 `plan approval`**：通过轻量确定性钩子在空闲/宣称完工时卡住缺测试、缺产物的伪完成；仅对高风险变更（如生产库 Schema/鉴权）要求先批计划再动手。

### 2. Claude Code Coordinator Mode（四阶段编排与「反懒惰转发」）
*来源：Claude Code Coordinator Mode 公开架构拆解与系统规范分析*
- **严格四阶段闭环**：`Research（只读并行调研）→ Synthesis（主线程综合规格化）→ Implementation（隔离执行）→ Verification（独立新鲜视角验真）`。
- **最核心纪律——Mandatory Synthesis（严禁懒惰转发）**：明确把 *"Based on your findings, fix it"* 或把用户模糊原话/前线原始日志原样甩给下一个 Worker 列为**反模式**。Worker 看不到主线程对话历史，Coordinator 必须自己读懂、消化并写出**自包含派发规格（Self-Contained Spec）**——明确精确文件路径、目标行为、边界约束与验收标准（DoD）。
- **上下文卫生：`Continue vs. Spawn Fresh`**：
  - **热复用（`Continue` / `SendMessage`）**：上下文高度重叠（紧接刚摸底的同批文件落地、针对刚报错的就地纠偏）；
  - **清上下文 / 新鲜视角（`Fresh`）**：从广度探索切入窄范围实现（清探索噪声）、旧路径走偏需打破锚定偏差、以及**独立验真（Fresh Eyes）**——绝不盲信实现者自己说「测试过了」。
- **信号卫生（`<task-notification>`）**：执行完成回执属于内部状态信号而非聊天对象，主线程不对回执寒暄客套，只综合高信号结论面向用户（注：这是 Anthropic 主线程内部机制；本项目主控普通单棒完成仍为零回调、不自动通知主控）。

### 3. 新版 Claude Projects（持续主线程 + 派生子线程 + 共享项目记忆）
*来源：Anthropic Claude Projects / Cowork 官方更新文档*
- **主线程作为持续项目大脑**：单一长生命周期主对话承载目标、方向纠偏、进度拼装与用户对齐，不被执行细节淹没。
- **并行子线程作为执行层**：按模块/仓库派生独立子线程并行干活，用户既可在主线程看全局，也可随时直接点进任意子线程做细粒度交互与审阅。
- **跨线程共享记忆层（`MEMORY.md` / 持久化状态文件）**：需求、架构决策、最新进展与避坑记录落盘到共享项目文件，所有线程启动即读、推进即写——因此用户在子线程直聊做出的决策会自然沉淀到共享层，彻底避免主/子线程割裂。

### 4. Anthropic 官方工程博客（两篇基石文献）
*来源：`anthropic.com/engineering/multi-agent-research-system` & `anthropic.com/engineering/building-effective-agents`*
- **LeadResearcher + `Memory-Before-Truncation`（防压缩失忆）**：长程任务上下文容易逼近窗口上限，主代理必须在早阶段就把全局规划与真值状态持久化到外部记忆，防止上下文压缩后丢失战略目标。
- **Subagent 的核心价值是「信息压缩（Compression）」**：子代理在隔离上下文中吸收海量检索/试错噪声，只向主线程返回**提炼后的高信号摘要（Distilled Findings）**，而非原始长日志。
- **简单可组合原语（Simple, Composable Patterns）与 ACI 优先**：优先用 `Orchestrator-Workers` + `Evaluator-Optimizer` 等极简可组合原语替代厚重官僚框架；注重 **ACI（Agent-Computer Interface）**（绝对路径、明确契约、清晰报错）；多代理 Token 成本为单代理的 `5–15x`，强耦合/同文件串行任务严禁盲目并发。

---

## 二、真实差距诊断：`main-control-skill` vs. Anthropic 官方范式

| 维度 | Anthropic 官方范式 | `main-control-skill` 既有状态（`T-261215-05` 后） | 真实差距与 `T-261215-06` 吸收动作 |
| --- | --- | --- | --- |
| **主线程大脑与派发质量** | `Research → Synthesis → Implementation → Verification`；**强制综合规格化，严禁懒惰转发** | 已赋权 `t3_thread_read` 与只读看真数，但尚未明文立住「反懒惰转发 / 必须自包含规格」纪律 | **立即吸收**：将「先综合定调、写自包含派发单、严禁原样甩锅与懒惰转发」写入总纲与 RSI 手册 |
| **结果验真与防自嗨** | 独立新鲜视角验真（`Fresh Eyes` / `Evaluator-Optimizer`），不盲信实现者自评 | 强调看一手数据，但未区分「实现者自查」与「关键交付独立验真」 | **立即吸收**：明确普通任务容器自查，高风险/关键交付启用**独立新鲜视角验真**（`Fresh` 上下文或独立审查代理） |
| **上下文卫生（热复用 vs 清空）** | 明确 `Continue vs. Spawn Fresh` 分流决策准则 | 有「按业务域复用」与「不打断 `running`」，缺少何时 `Continue` / 何时 `Fresh` 清上下文的显式心法 | **立即吸收**：固化 `热复用 vs 清上下文` 决策标准（同文件紧接热复用；探索转实现/换路防锚定/独立验真用清上下文） |
| **共享任务板与跨线程记忆** | `Shared Task List`（状态+`blockedBy`依赖）+ `MEMORY.md` + `Memory-Before-Truncation` | 已有 `ops/ceo/*`、`MAIN_CONTROL.md` 与 `recent-deliverables.json`，但未上升为跨线程共享真值与防压缩落盘纪律 | **立即吸收**：将 `ops/ceo/*` + `MAIN_CONTROL.md` 明确为跨线程共享真值与依赖层，强化压缩前落盘与「压缩高信号摘要（Distilled Findings）落盘」（普通完成不主动回投主控、不自动回执） |
| **用户直连子线程零割裂** | Agent Teams `Shift+Up/Down` 直连任意 Teammate + Projects 主/子共享记忆 | 已建立强交互双入口（如税务甩直达链接 + `t3_thread_read` 对齐） | **深化对齐**：补充「共享落盘真值 + 回读对齐」双保障，让老板直连子会话的改动天然回流全局 |
| **生命周期钩子与极简原语** | `TeammateIdle` / `TaskCompleted` 轻量质量门禁；极简可组合原语 + 适度并发（禁盲目并行强耦合任务） | 已有 `t3-watchdog` 事件续力（`goal_propulsion`）与精简 `<160` 行 `SKILL.md` | **立即吸收**：补齐「适度并发原则」（强耦合/同文件串行排队，仅独立调研或写域隔离切片并行）与「压缩高信号摘要落盘」 |

---

## 三、架构边界与演进路线

1. **本轮直接跨平台落地（T3 Code / DSH / Claude Code 统一吸收）**：
   - **四阶段编排与反懒惰转发**：`dsh/SKILL.md`、`dsh/references/executive-ceo-rsi.md`、`dsh-anywhere/SKILL.md`、`claude-code/SKILL.md`、`README.md` 同步吸收「先综合再派发自包含规格」「独立新鲜视角验真」「热复用 vs 清上下文」「跨线程共享真值与防压缩落盘」「压缩高信号摘要 + 适度并发」。
   - **严守极简预算**：`dsh/SKILL.md` 维持 `<= 160` 行、frontmatter `description < 320B`，详细范式拆解沉淀在本报告与 `dsh/references/executive-ceo-rsi.md`，绝不堆砌官僚条框。
2. **中长期底座协同（不在本轮改写范围，留作独立演进项）**：
   - `t3-watchdog` 已实现近似 `TeammateIdle` 的 `goal_propulsion` 续力与阻塞穿透；后续可在 watchdog 侧探索轻量 `TaskCompleted` 声明式质量门禁（如校验必交产物路径存在），但不越界写入当前规则域。
