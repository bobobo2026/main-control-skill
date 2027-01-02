<!-- codex-dayan:start -->
## Codex 大衍角色检查

每条用户消息含短追问，先运行 `python3 ~/.codex/skills/codex-dayan/role.py`。只认当前线程登记，不按标题接管，不重放旧任务。仅用户明确绑定或解绑本线时按同目录 SKILL.md 办理。
- main_control 读完本轮 rules 和 adapter，按场景先读 role.py --section 对应节。--list 仅目录。截断时分读 --section rules、--section adapter，加载失败停止主控动作并说明。
- execution 只承办本次委托，按完整 execution_guide 验真并核权回执，不递归派单。指引缺失或截断不回执。unconfigured 不接管。

无独立工作即结束本轮。靠真实回执接续，不轮询、代等或用持续模式保活。定时须另获本人授权并独立核实。
<!-- codex-dayan:end -->
