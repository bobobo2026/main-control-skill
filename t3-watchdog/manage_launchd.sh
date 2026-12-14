#!/usr/bin/env bash
set -euo pipefail

# T3 Code 中间服务区守护进程（launchd）一键启停与卸载脚本
# 用法: ./manage_launchd.sh [install|start|stop|restart|status|uninstall]

LABEL="com.t3code.error-watchdog"
PLIST_PATH="${HOME}/Library/LaunchAgents/${LABEL}.plist"
RUNTIME_DIR="${HOME}/.t3-watchdog"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WATCHDOG_PY="${SCRIPT_DIR}/t3_watchdog.py"
CONFIG_EXAMPLE="${SCRIPT_DIR}/config.example.json"
ACTIVE_CONFIG="${RUNTIME_DIR}/config.json"

PYTHON_BIN="/opt/homebrew/bin/python3"
if [[ ! -x "${PYTHON_BIN}" ]]; then
  PYTHON_BIN="$(command -v python3)"
fi

UID_NUM="$(id -u)"
ACTION="${1:-status}"

ensure_runtime_dir() {
  mkdir -p "${RUNTIME_DIR}/logs" "${RUNTIME_DIR}/ledger"
  chmod 700 "${RUNTIME_DIR}"
  if [[ ! -f "${ACTIVE_CONFIG}" ]]; then
    cp "${CONFIG_EXAMPLE}" "${ACTIVE_CONFIG}"
    chmod 600 "${ACTIVE_CONFIG}"
    echo "[t3-watchdog] 已生成默认配置: ${ACTIVE_CONFIG}"
  fi
}

write_plist() {
  mkdir -p "${HOME}/Library/LaunchAgents"
  cat > "${PLIST_PATH}" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${PYTHON_BIN}</string>
    <string>${WATCHDOG_PY}</string>
    <string>--config</string>
    <string>${ACTIVE_CONFIG}</string>
    <string>--daemon</string>
  </array>
  <key>WorkingDirectory</key>
  <string>${RUNTIME_DIR}</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>PYTHONUNBUFFERED</key>
    <string>1</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ThrottleInterval</key>
  <integer>5</integer>
  <key>ProcessType</key>
  <string>Background</string>
  <key>StandardOutPath</key>
  <string>${RUNTIME_DIR}/logs/watchdog.out.log</string>
  <key>StandardErrorPath</key>
  <string>${RUNTIME_DIR}/logs/watchdog.err.log</string>
</dict>
</plist>
EOF
}

case "${ACTION}" in
  install|start|restart)
    chmod +x "${WATCHDOG_PY}"
    ensure_runtime_dir
    write_plist
    launchctl bootout "gui/${UID_NUM}" "${PLIST_PATH}" >/dev/null 2>&1 || true
    launchctl bootstrap "gui/${UID_NUM}" "${PLIST_PATH}"
    launchctl kickstart -k "gui/${UID_NUM}/${LABEL}"
    echo "[t3-watchdog] 已启动 launchd 服务: ${LABEL}"
    echo "[t3-watchdog] plist: ${PLIST_PATH}"
    "${PYTHON_BIN}" "${WATCHDOG_PY}" --config "${ACTIVE_CONFIG}" --status
    ;;
  stop)
    launchctl bootout "gui/${UID_NUM}" "${PLIST_PATH}" >/dev/null 2>&1 || true
    echo "[t3-watchdog] 已停止服务: ${LABEL}"
    ;;
  status)
    echo "=== launchctl 状态 ==="
    launchctl print "gui/${UID_NUM}/${LABEL}" 2>&1 | grep -E "state =|pid =|last exit code =" || echo "服务当前未加载"
    echo "=== 引擎游标与汇流桶状态 ==="
    "${PYTHON_BIN}" "${WATCHDOG_PY}" --config "${ACTIVE_CONFIG}" --status
    ;;
  dashboard)
    ensure_runtime_dir
    "${PYTHON_BIN}" "${WATCHDOG_PY}" --config "${ACTIVE_CONFIG}" --export-dashboard
    ;;
  uninstall)
    launchctl bootout "gui/${UID_NUM}" "${PLIST_PATH}" >/dev/null 2>&1 || true
    rm -f "${PLIST_PATH}"
    echo "[t3-watchdog] 已卸载 LaunchAgent (${PLIST_PATH})。运行态目录 ${RUNTIME_DIR} 已保留（如需彻底清理可手动 rm -rf ~/.t3-watchdog）。"
    ;;
  *)
    echo "用法: $0 {install|start|stop|restart|status|dashboard|uninstall}" >&2
    exit 1
    ;;
esac
