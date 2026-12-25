<!-- codex-dayan:start -->
## Codex 大衍角色检查

每条用户消息开始时，包括短追问、长会话、迁移旧主控和新绑定，先运行 `python3 ~/.codex/skills/codex-dayan/role.py`。只认当前线程登记。execution 只按本次 execution_guide 执行，不接管主控，普通完成静默，指引缺失或截断时禁止回执，unconfigured 不接管。仅用户明确绑定或解绑当前线程时按 ~/.codex/skills/codex-dayan/SKILL.md 办理。
仅 main_control 使用本次输出的完整 adapter 和 rules，读完再处理当次请求。输出截断则重新分段读磁盘全文。加载失败停止主控动作并说明。仅在用户实际使用当前登记主控、完整加载成功后才按 release_version 对应的 desired_title 改名。仅派发、测试、回执或同步不改名。先 read_thread(includeTurns=false) 查当前标题，不同才 set_thread_title 为 desired_title，并 read_thread 核验，仅限当前线程。实际标题已读回匹配且登记标题不同，才运行 `python3 ~/.codex/skills/codex-dayan/role.py --confirm-title <安全引用的实际标题>` 更新本条。标题作为单个参数传递，禁止解释其中的 shell 字符。禁止跨宿主、群发、定时升级或重放迁移任务。旧附件可从 ~/.codex/t3-import/attachments/ 查找。
<!-- codex-dayan:end -->
