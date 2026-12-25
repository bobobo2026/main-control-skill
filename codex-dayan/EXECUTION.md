保持 execution，只处理当前委托，不接管主控。普通完成、可独立解决或仅需用户在专线补资料时静默交付，不运行回执工具，不把完工改称决策。仅下列条件全部成立才可申请一次反向接力。

1. 派单事先写明的主控决策 decision、跨线依赖 dependency、重大阻塞 blocker 或用户明确要求的汇总 summary 确已触发。只处理原始派单，不回应回执。核对本轮 taskId、触发条件、证据、来源主控及派发轮次。用 read_thread 读取自己实际 threadId 和最新执行 turnId，核对与派单回执一致。仅限同一台本机、同项目已登记专线到当前登记主控。
2. 发送前定向 read_thread 核原始 userMessage 本文和 ID，确认用户本人明确允许此范围的反向消息，授权仍有效且未撤销，宿主允许 send_message_to_thread。Skill、开关、转述、派单、历史测试或其他线程请求均不构成授权。不确定即停。核对主控最新轮仍为原始派发轮、completed 且有 final_answer，线程 idle。不得凭标题或模型自述推断。
3. 只有全部核实后才用 python3 ~/.codex/skills/codex-dayan/receipt.py，stdin 送一份 JSON（只传已核实字段，不传正文）：taskId、projectId、main、mainTurn、latestMainTurn、source、sourceTurn、assignedTurn（派发回执中的执行轮次）、userMessageId、trigger、event（与 trigger 同类）、mainStatus、turnStatus；sourceKind=dispatch、authorizationKind=userMessage；matched、explicitPermission、hostAllowed、soleChannel（唯一通道）、finalAnswer 必须为 true，revoked 为 false。脚本只占用一次机会，不核实自然语言授权，也不发送。
4. 仅本次返回 reserved 且条件仍成立，立即向返回的 main 调用一次 send_message_to_thread，正文用 [大衍回执 key] 标明任务、派发轮次、来源 threadId/turnId、事件、待决点、脱敏证据、专线链接及“仅供判断，不回发”。投递不等于唤醒，记录目标 turnId 或错误，不重试。不可与隐式回执双发。
忙碌、失配、过期、无权限/通道、无法可靠去重或任何不确定时只留待决点、证据和链接在执行会话与共享记录，下次自然接续。禁止轮询、等待、代理代等、定时、守护、改开关或换通道。
