#!/usr/bin/env bash
set -euo pipefail

# 跨项目周目标与推进度实时看板 · 一键启停与可选 launchd 常驻管理脚本
# 用法: ./manage_dashboard.sh {start|stop|restart|status|logs|install-launchd|uninstall-launchd}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
SERVER_PY="${SCRIPT_DIR}/server.py"

HOST="${GOALS_DASHBOARD_HOST:-127.0.0.1}"
PORT="${GOALS_DASHBOARD_PORT:-8795}"
RUNTIME_DIR="${GOALS_DASHBOARD_RUNTIME_DIR:-${HOME}/.t3/goals-dashboard}"
PID_FILE="${RUNTIME_DIR}/dashboard.pid"
LOG_FILE="${RUNTIME_DIR}/dashboard.log"

LABEL="com.t3code.weekly-goals-dashboard"
PLIST_PATH="${HOME}/Library/LaunchAgents/${LABEL}.plist"
UID_NUM="$(id -u)"

PYTHON_BIN="/opt/homebrew/bin/python3"
if [[ ! -x "${PYTHON_BIN}" ]]; then
  PYTHON_BIN="$(command -v python3)"
fi

ACTION="${1:-status}"

ensure_runtime_dir() {
  mkdir -p "${RUNTIME_DIR}"
}

is_pid_running() {
  local pid="$1"
  [[ -n "${pid}" ]] && kill -0 "${pid}" >/dev/null 2>&1
}

read_pid() {
  if [[ -f "${PID_FILE}" ]]; then
    tr -d '[:space:]' < "${PID_FILE}"
  fi
}

health_check() {
  curl -fsS --max-time 2 "http://${HOST}:${PORT}/api/health" >/dev/null 2>&1
}

start_bg() {
  ensure_runtime_dir
  local existing_pid
  existing_pid="$(read_pid || true)"
  if [[ -n "${existing_pid}" ]] && is_pid_running "${existing_pid}"; then
    if health_check; then
      echo "[goals-dashboard] 已在运行中 (PID=${existing_pid}) -> http://${HOST}:${PORT}/"
      return 0
    fi
  fi

  if lsof -nP -iTCP:"${PORT}" -sTCP:LISTEN >/dev/null 2>&1; then
    echo "[goals-dashboard] 错误：端口 ${PORT} 已被其他进程占用，请设置 GOALS_DASHBOARD_PORT 更换端口。" >&2
    lsof -nP -iTCP:"${PORT}" -sTCP:LISTEN >&2 || true
    return 1
  fi

  nohup "${PYTHON_BIN}" -u "${SERVER_PY}" --host "${HOST}" --port "${PORT}" \
    >> "${LOG_FILE}" 2>&1 </dev/null &
  local new_pid=$!
  echo "${new_pid}" > "${PID_FILE}"

  for _ in $(seq 1 25); do
    if health_check; then
      echo "[goals-dashboard] 启动成功 (PID=${new_pid})"
      echo "[goals-dashboard] 访问地址: http://${HOST}:${PORT}/"
      echo "[goals-dashboard] 日志文件: ${LOG_FILE}"
      return 0
    fi
    if ! is_pid_running "${new_pid}"; then
      break
    fi
    sleep 0.2
  done

  echo "[goals-dashboard] 启动失败，请检查日志: ${LOG_FILE}" >&2
  tail -n 20 "${LOG_FILE}" >&2 || true
  rm -f "${PID_FILE}"
  return 1
}

stop_bg() {
  local pid
  pid="$(read_pid || true)"
  if [[ -z "${pid}" ]]; then
    echo "[goals-dashboard] 未发现运行中的 PID 文件 (${PID_FILE})"
    return 0
  fi

  if is_pid_running "${pid}"; then
    kill "${pid}" >/dev/null 2>&1 || true
    for _ in $(seq 1 20); do
      if ! is_pid_running "${pid}"; then
        break
      fi
      sleep 0.15
    done
    if is_pid_running "${pid}"; then
      kill -9 "${pid}" >/dev/null 2>&1 || true
    fi
    echo "[goals-dashboard] 已停止进程 (PID=${pid})"
  else
    echo "[goals-dashboard] PID=${pid} 已不在运行，清理残留 PID 文件"
  fi
  rm -f "${PID_FILE}"
}

status_cmd() {
  local pid
  pid="$(read_pid || true)"
  echo "=== 周目标进度看板状态 ==="
  echo "URL: http://${HOST}:${PORT}/"
  if [[ -n "${pid}" ]] && is_pid_running "${pid}"; then
    echo "PID: ${pid} (running)"
  else
    echo "PID: 未通过 PID 文件运行"
  fi
  if health_check; then
    echo "Health: OK -> $(curl -fsS --max-time 2 "http://${HOST}:${PORT}/api/health")"
  else
    echo "Health: 未监听或无响应"
  fi
  if [[ -f "${PLIST_PATH}" ]]; then
    echo "LaunchAgent: 已安装 (${PLIST_PATH})"
    launchctl print "gui/${UID_NUM}/${LABEL}" 2>&1 | grep -E "state =|pid =" || true
  else
    echo "LaunchAgent: 未安装（按需运行 $0 install-launchd 开启开机自启）"
  fi
}

install_launchd() {
  ensure_runtime_dir
  stop_bg >/dev/null 2>&1 || true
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
    <string>-u</string>
    <string>${SERVER_PY}</string>
    <string>--host</string>
    <string>${HOST}</string>
    <string>--port</string>
    <string>${PORT}</string>
  </array>
  <key>WorkingDirectory</key>
  <string>${REPO_ROOT}</string>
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
  <string>${RUNTIME_DIR}/launchd.out.log</string>
  <key>StandardErrorPath</key>
  <string>${RUNTIME_DIR}/launchd.err.log</string>
</dict>
</plist>
EOF
  launchctl bootout "gui/${UID_NUM}" "${PLIST_PATH}" >/dev/null 2>&1 || true
  launchctl bootstrap "gui/${UID_NUM}" "${PLIST_PATH}"
  launchctl kickstart -k "gui/${UID_NUM}/${LABEL}"
  sleep 0.6
  echo "[goals-dashboard] 已安装并启动 LaunchAgent: ${LABEL}"
  echo "[goals-dashboard] plist: ${PLIST_PATH}"
  echo "[goals-dashboard] 访问地址: http://${HOST}:${PORT}/"
}

uninstall_launchd() {
  launchctl bootout "gui/${UID_NUM}" "${PLIST_PATH}" >/dev/null 2>&1 || true
  rm -f "${PLIST_PATH}"
  echo "[goals-dashboard] 已卸载 LaunchAgent (${PLIST_PATH})"
}

case "${ACTION}" in
  start)
    start_bg
    ;;
  stop)
    stop_bg
    ;;
  restart)
    stop_bg
    start_bg
    ;;
  status)
    status_cmd
    ;;
  logs)
    ensure_runtime_dir
    tail -n 50 "${LOG_FILE}" 2>/dev/null || echo "暂无日志 (${LOG_FILE})"
    ;;
  install-launchd)
    install_launchd
    ;;
  uninstall-launchd)
    uninstall_launchd
    ;;
  *)
    echo "用法: $0 {start|stop|restart|status|logs|install-launchd|uninstall-launchd}" >&2
    exit 1
    ;;
esac
