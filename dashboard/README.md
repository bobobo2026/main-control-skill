# 跨项目周目标与推进度实时看板（`dashboard/`）

零重依赖、零 LLM Token 消耗的本机**纯净只读观测看板**，聚焦展示所有受管项目的主控代际（`🧭 大衍4+` / `🧠 大衍3` / `⭐ 旧版`）、本周目标与推进度、真相板（`ops/ceo/truth-board.md` Outcome / 卡点）及最近交付摘要与安全链接。

## 核心能力

1. **自动发现并合并去重项目（严格只读）**：
   - 自动读取 `~/.t3/project-main-controls.json`、`~/.dsh/project-main-controls.json`、`~/.t3/userdata/statev2.sqlite`（只读 `mode=ro`，纳入含 `ops/ceo/weekly-state.json`、`ops/ceo/truth-board.md`、`🧭 <项目名>｜大衍4+` 或 `🧠 <项目名>｜大衍3` 的 T3 项目）以及 `~/Projects/*`；
   - 按 `os.path.realpath(root)` 规范化去重，看板进程严格只读，绝不修改任何外部业务仓或后台定时任务。
2. **口径单一真值源**：
   - 直接只读导入本仓 [`dsh/scripts/ceo_progress_calc.py`](../dsh/scripts/ceo_progress_calc.py) 计算：当前自然周 `week_id`、各目标与 KR 完成率 `%`、周加权总完成率 `%`、时间进度偏差、停滞熔断状态、调频档位（`sprint` / `cruise` / `autopilot`）及「本周未设目标」状态（缺失账本 / 滞后旧周 / 目标为空 / 未确认 / 损坏 JSON）。
   - 同时只读提取各项目 `ops/ceo/weekly-ledger.md` 最新一节摘要。
3. **自主推进全局关闭与只读锁定**：
   - 读取 `~/.t3/project-proactive-controls.json` 顶层 `default_proactive_enabled`（缺省默认 `false`），未显式配置的项目默认 `proactive_enabled: false`；
   - 看板已移除会产生“页面切换却不同步后台 cron”错觉的伪主动推进开关，`POST /api/proactive` 显式锁定返回 `405 Method Not Allowed`（只读态），顶部总览统一标注「自主推进：已全局关闭」。
4. **最近交付摘要与产物直达链接（零 Token 直读）**：
   - 按 `os.path.realpath(project_root)` 只读聚合 `~/.t3/recent-deliverables.json`（支持 `MAIN_CONTROL_DELIVERABLES_PATH` 覆盖）与项目 `ops/ceo/weekly-state.json` 内可选的 `recent_deliverables`，合并去重后在项目卡片底部紧凑展示最新 3 条（无记录时自动隐藏）；
   - 所有外部链接均经后端与前端双重校验，严格仅放行 `http://` 与 `https://`（拦截 `javascript:` / `data:` 等危险协议），并在新标签页安全打开。
5. **大衍主控代际识别（`🧭 大衍4+` / `🧠 大衍3` / `⭐ 旧版`）与一页纸真相板只读展示**：
   - 自动识别 `~/.t3/project-main-controls.json` 及只读 T3 SQLite 线程标题中的主控代际（`🧭 <项目名>｜大衍4+` 高亮展示精确版本号如 `🧭 大衍4.2`，`🧠 <项目名>｜大衍3` 展示为 `🧠 大衍3`，旧版 `⭐ <项目名>｜大衍` / `⭐ <项目名>｜主控` 展示为 `⭐ 旧版`，未标注时优雅降级），支持按代际筛选与总览计数；
   - 只读解析各项目可选的 `ops/ceo/truth-board.md`，提取「真实结果 Outcome」「卡点 / 已否决雷区」紧凑纯文本摘要并严格防 XSS 转义展示；文件缺失或为空时安静隐藏零报错。

## 快速启停

默认仅监听 `127.0.0.1:8795`：

```bash
# 启动后台服务并校验健康检查
./dashboard/manage_dashboard.sh start

# 查看状态与健康检查
./dashboard/manage_dashboard.sh status

# 查看最近日志
./dashboard/manage_dashboard.sh logs

# 停止 / 重启
./dashboard/manage_dashboard.sh stop
./dashboard/manage_dashboard.sh restart
```

浏览器直接访问：<http://127.0.0.1:8795/>

如需更换端口：

```bash
GOALS_DASHBOARD_PORT=8796 ./dashboard/manage_dashboard.sh start
```

### 可选：macOS `launchd` 开机常驻与一键卸载

与 `com.t3code.error-watchdog` 完全隔离，使用独立标签 `com.t3code.weekly-goals-dashboard`：

```bash
# 安装并拉起常驻 LaunchAgent
./dashboard/manage_dashboard.sh install-launchd

# 一键停止并卸载 LaunchAgent
./dashboard/manage_dashboard.sh uninstall-launchd
```

## 本地 API

| 路由 | 方法 | 说明 |
| :--- | :--- | :--- |
| `/` | `GET` | 单页实时看板界面（前端默认每 8 秒自动刷新，支持手动立即刷新） |
| `/api/health` | `GET` | 服务健康状态（含 `readonly: true` 与 `proactive_mode`） |
| `/api/dashboard` | `GET` | 实时直读磁盘返回总览统计与全量项目目标/真相板/交付快照（`Cache-Control: no-store`） |
| `/api/proactive` | `POST` | 已锁定只读态，统一返回 `HTTP 405`（`proactive_toggle_disabled`），拒绝前端伪开关写入 |

## 自动化测试

```bash
python3 -m unittest discover -s dashboard -p "test_*.py" -v
```
