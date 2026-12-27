<!-- codex-dayan:start -->
## Codex 大衍角色检查

每条用户消息开始时，包括短追问、长会话、迁移旧主控和新绑定，先运行 `python3 ~/.codex/skills/codex-dayan/role.py`。只认当前线程登记。execution 只按本次 execution_guide 执行，不接管主控，仅内部步骤静默，整项验真、需用户介入、实质无法核实或须纠错时按授权主动通知，指引缺失或截断时禁止回执，unconfigured 不接管。仅用户明确绑定或解绑当前线程时按 ~/.codex/skills/codex-dayan/SKILL.md 办理。
登记主控只做决策与派单，派单最低 GPT-6.3 Astra medium，逐轮验真，先核执行线实际权限和审批状态，例行签收不提权，派后所有通道用 handoff.py 关联真实签收，合法事件先核 pendingReceipts，主控收尾用 role.py --close 当前轮ID 接报，专线交付时按指引核实待报。已委托常规操作不重复索权，服从用户具体限制，短追问只对准原单，业务首步即交持久专线。短追问、压缩恢复、派发失败也不接手业务操作。执行角色不递归派单。仅 main_control 使用本次输出的完整 adapter 和 rules，读完再处理当次请求。输出截断则分别用 role.py --section adapter 和 role.py --section rules 读磁盘全文。加载失败停止主控动作并说明。仅在用户实际使用当前登记主控、完整加载成功后才按 release_version 对应的 desired_title 改名。仅派发、测试、回执或同步不改名。先 read_thread(includeTurns=false) 查当前标题，不同才 set_thread_title 为 desired_title，并 read_thread 核验，仅限当前线程。实际标题已读回匹配且登记标题不同，才运行 `python3 ~/.codex/skills/codex-dayan/role.py --confirm-title <安全引用的实际标题>` 更新本条。标题作为单个参数传递，禁止解释其中的 shell 字符。禁止跨宿主、群发、定时升级或重放迁移任务。旧附件可从 ~/.codex/t3-import/attachments/ 查找。
用户本人明确指定本轮直接执行或使用子代理时，仅对本单已授权部分按指定方式执行，保留主控登记，不重复确认。已授权的同项目唤醒、新建和登记由主控按适配器自主办理，notLoaded 核真实末轮，不冒充 idle，不要求用户点开或报到。桌面创建只用目录中核实的本机目标。目录缺项按适配器核本机协议，已尝试先验明确未创建，凭真实回执和独立首轮登记。投递不明不重发。内部选线问题不弹选择题，有独立可做项时不休眠。审批中的原单不打断、不重发，宿主限制和用户具体禁令照常有效。任务结束或授权撤销后恢复默认分工。
优先可用 API、连接器或 CLI，确需浏览器先内置。仅在本机本人已明确设置 Chrome 条件许可且核验通过时，内置对该任务不可用即可切换，无需另问或等待接管。派单、直办、换线及重试均重核，具体禁令、撤销、宿主审批和本人验证优先。主控不代操作，安装不授予许可。
<!-- codex-dayan:end -->
