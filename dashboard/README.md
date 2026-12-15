# 跨项目周目标与推进度实时看板（`dashboard/`）

零重依赖、零 LLM Token 消耗的本机实时 Web 看板，用于一眼查看所有受管项目本周的目标、各子目标/KR 推进度，并一键控制每个项目是否开启主动推进。

## 核心能力

1. **自动发现并合并去重项目（只读外部仓）**：
   - 自动读取 `~/.t3/project-main-controls.json`、`~/.dsh/project-main-controls.json`、`~/.t3/userdata/statev2.sqlite`（只读 `mode=ro`，纳入含 `ops/ceo/weekly-state.json` 的 T3 项目）以及 `~/Projects/*/ops/ceo/weekly-state.json`；
   - 按 `os.path.realpath(root)` 规范化去重，绝不修改任何外部业务仓库文件。
2. **口径单一真值源**：
   - 直接只读导入本仓 [`dsh/scripts/ceo_progress_calc.py`](../dsh/scripts/ceo_progress_calc.py) 计算：当前自然周 `week_id`、各目标与 KR 完成率 `%`、周加权总完成率 `%`、时间进度偏差、停滞熔断状态、调频档位（`sprint` / `cruise` / `autopilot`）及「本周未设目标」状态（缺失账本 / 滞后旧周 / 目标为空 / 未确认 / 损坏 JSON）。
   - 同时只读提取各项目 `ops/ceo/weekly-ledger.md` 最新一节摘要。
3. **每项目主动推进开关（共享原子持久化）**：
   - 看板每张项目卡片提供即点即生效的「主动推进」开关（`开启 / 已暂停`），通过 `POST /api/proactive` 原子写入 `~/.t3/project-proactive-controls.json`（支持 `MAIN_CONTROL_PROACTIVE_CONFIG` 环境变量覆盖）；
   - 未显式登记的项目默认 `proactive_enabled: true`（`proactive_source: "default"`），切换后记为 `explicit`；
   - 暂停主动推进的项目仍完整保留展示其本周目标与推进度，并醒目标示「已暂停主动推进」。
4. **最近交付摘要与产物直达链接（零 Token 直读）**：
   - 按 `os.path.realpath(project_root)` 只读聚合 `~/.t3/recent-deliverables.json`（支持 `MAIN_CONTROL_DELIVERABLES_PATH` 覆盖）与项目 `ops/ceo/weekly-state.json` 内可选的 `recent_deliverables`，合并去重后在项目卡片底部紧凑展示最新 3 条（无记录时自动隐藏）；
   - 所有外部链接均经后端与前端双重校验，严格仅放行 `http://` 与 `https://`（拦截 `javascript:` / `data:` 等危险协议），并在新标签页安全打开。
5. **大衍 3.0 主控代际识别与一页纸真相板只读展示**：
   - 自动识别 `~/.t3/project-main-controls.json` 及只读 T3 SQLite 线程标题中的主控代际（`🧠 <项目名>｜大衍3` 高亮展示为 `🧠 大衍3`，旧版 `⭐ <项目名>｜大衍` / `⭐ <项目名>｜主控` 展示为 `⭐ 旧版`，未标注时优雅降级），支持按代际筛选与总览计数；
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
| `/api/health` | `GET` | 服务健康状态与共享控制文件路径 |
| `/api/dashboard` | `GET` | 实时直读磁盘返回总览统计与全量项目目标/进度快照（`Cache-Control: no-store`） |
| `/api/proactive` | `POST` | 切换受管项目主动推进开关，Body: `{"project_root": "...", "proactive_enabled": true\|false}` |

## 自动化测试

```bash
python3 -m unittest discover -s dashboard -p "test_*.py" -v
```
