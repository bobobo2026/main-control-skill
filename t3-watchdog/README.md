# T3 Code 零轮询中间服务区（异常自愈 + 阶段汇流秘书 `t3-watchdog`）

为跨项目「大衍3 / 主控 / 执行 CEO」体系提供 **0 常态 LLM 轮询、内核事件驱动（macOS `kqueue`）** 的双向闭环基础设施：既解决 `Provider error / Antigravity timed out` 断连自愈与告警，也把各业务执行容器的交付成果按项目 **All-Settled 栅栏微批汇流** 呈报给 `🧠 <项目名>｜大衍3`（100% 向下兼容旧版 `⭐ <项目名>｜大衍` / `⭐ <项目名>｜主控` 及通用 `｜大衍\d*` / `｜主控`），保护战略上下文不被零碎消息冲刷。

## 架构概览

1. **前层（本地零 Token 收发室 · `launchd` + `select.kqueue`）**
   - `O_EVTONLY` 监听 `~/.t3/userdata/statev2.sqlite-wal`，空闲时内核阻塞休眠（`0% CPU`、`0 Token`）。
   - WAL 写入后经 `500ms` 去抖，用 `mode=ro` 只读增量扫描 `orchestration_events (sequence > cursor)`（单次 `< 1ms`，零写锁竞争）。
2. **后层（无状态路由秘书 · `🏛️ 全局异常与回执收发秘书`）**
   - 全局仅 1 个 T3 `schedule_task(type:"webhook", freshSession:true)` 线程，仅在前层汇流闸门放行时由 HMAC-SHA256 验签唤醒，二次调用 `t3_thread_read` 零信任校验后执行 `t3_thread_send`。

## 三车道分流与防风暴熔断

| 车道 | 触发条件 | 动作与熔断保护 |
| --- | --- | --- |
| **🚧 P0 阻塞/缺信息秒级穿透（`blocked_escalation`）** | 原生 `waitingForInput` / 未决 `runtime_requests`（ask/secret/approval）、行首显式阻塞标识（`【阻塞上报】`/`【需主控介入】`/`[BLOCKED_NEED_CEO]`/`[NEEDS_INFO]`）或高置信语义卡死/要凭据/扫码/验证码（自动排除风险提示与指标表） | **最高优先级，无条件绕过单棒静默闸、`proactive_enabled: false` 与 90s 栅栏**，秒级唤醒本项目 `🧠 <项目名>｜大衍3`（兼容旧版 `⭐` 主控）单口解阻或转达老板（子容器本轮已自发上报则自动去重） |
| **🚨 P0 瞬态自愈与致命告警（`error_exhausted`）** | `STREAM_IDLE_TIMEOUT` / `NETWORK_ERROR`（含 `transport_error`） / 15m 静默断开 / 会话启动失败等瞬态错误 | 冷却 `20s` 后双重核验仍为同一 `failed` 轮次（若人工已点重试进入 `running` 则自动放弃），自动续跑 **最多 1 次**；休眠离线队列支持唤醒后宽限重投；若续跑仍挂或属地域/配额/参数等不可重试错误，推 **macOS 系统弹窗 + 飞书私聊卡片** 并以 `error_exhausted` 上报项目主控 |
| **🌐 全局断网熔断** | `5 分钟` 内 `≥ 3` 个不同线程异常失败 | 立即撤回待发自动重试、暂停全局自动续跑 `10 分钟`，合并发送 **1 条**全局熔断告警 |
| **🚀 P1 目标驱动事件自推进（`goal_propulsion`）** | 非阻塞单棒完工后满足 4 条件：① `proactive_enabled == true`；② 本自然周 `ops/ceo/weekly-state.json` 目标非空且完成率 `< 100%`；③ 项目前线全空（0 个 `running` 容器）；④ 通过 `15m` 冷却、单日/连续上限与无进展熔断 | 推送轻量 `goal_propulsion` 唤醒 CEO 静默续派下一棒（不向老板刷屏过程）；若连续 `N` 次推进无完成率/新交付链接增量，自动熔断原地自推进并推送 1 次换打法破局提醒 |
| **⚡ P1 显式接力汇流（`relay_complete`）** | 派发消息**独立指令行/任务头显式含 `[接力回执：relay]` 或 `回调模式：relay`**（拒绝正文引用示例误触发）且 `proactive_enabled != false` | 等同项目活跃容器全部收口（**All-Settled 静默 90s**，或超长线并行满 **10min** 防饿死）且主控空闲时，以 `relay_complete` 打包呈报 `🧠 <项目名>｜大衍3`（兼容旧版 `⭐` 主控；上限 `3 棒/2h`，主人发言即重置） |
| **📋 P2 静默收口与最近交付落盘** | 普通单棒任务正常 `completed`（无需自推进或未达触发条件）、`proactive_enabled: false` 下的非异常接力、定时/人工对话轮次、`Provider recovered` | **不唤醒主控 LLM 复读**；任何非主控执行容器正常完工时零 Token 提取首段精简摘要（`<=140字`）与真实 `https://` 交付链接，原子写入 `~/.t3/recent-deliverables.json`（每项目保留最新 5 条，支持 `MAIN_CONTROL_DELIVERABLES_PATH` 覆盖）供看板实时展示 |

## 常用运维命令（一键启停与零残留回滚）

```bash
# 1. 运行全链路单元测试与防风暴回归测试
python3 t3-watchdog/test_watchdog.py

# 2. 安装并启动 macOS launchd 常驻守护进程
./t3-watchdog/manage_launchd.sh install

# 3. 查看守护进程、游标与各项目待汇流桶实时状态
./t3-watchdog/manage_launchd.sh status

# 4. 立即导出/刷新零服务实时可视化作战看板（守护进程亦会在 WAL 变更时自动秒级热更）
./t3-watchdog/manage_launchd.sh dashboard
# 浏览器直接打开 file:///Users/yibo/.t3-watchdog/dashboard.html 即可每 2 秒无服务热刷新

# 5. 验证与 T3「🏛️ 全局异常与回执收发秘书」的验签 Webhook 连通性
python3 t3-watchdog/t3_watchdog.py --ping-hub

# 6. 暂停或彻底卸载回滚（对 ~/.t3/userdata 运行态零入侵、零残留）
./t3-watchdog/manage_launchd.sh stop
./t3-watchdog/manage_launchd.sh uninstall
```

配置文件位于 `~/.t3-watchdog/config.json`（参考模板 `t3-watchdog/config.example.json`），可随时按全局或按 `project_id / thread_id` 独立开关自动续跑、完结汇流、飞书与系统通知。
