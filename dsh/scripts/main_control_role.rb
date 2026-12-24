#!/usr/bin/env ruby
# frozen_string_literal: true

# Dual-runtime (T3 Code & DeepSeek Harness) main-control role detection.
#
# Key guarantees:
#   - Auto-detects runtime from $T3CODE_THREAD_ID (T3 Code) vs $DSH_SESSION_ID (DSH),
#     or explicit --runtime t3|dsh.
#   - Isolates registries by runtime to prevent cross-runtime namespace pollution:
#       * T3 Code -> $T3_MAIN_CONTROLS_PATH  (default: ~/.t3/project-main-controls.json)
#       * DSH     -> $DSH_MAIN_CONTROLS_PATH (default: ~/.dsh/project-main-controls.json)
#   - Never falsely reports role=execution when the registry entry is unbound ("")
#     or when the current session/thread id env var is missing.
#   - Forces UTF-8 on registry content and ARGV to survive unset LANG locales.
#   - In T3 mode, performs a read-only check on ~/.dsh/project-main-controls.json
#     to surface legacy migration hints or T3-ID pollution warnings.
#
# Usage:
#   ruby main_control_role.rb [cwd] [--brief] [--runtime t3|dsh]
#                             [--thread-id ID | --session-id ID]

require "json"

UTF8 = Encoding::UTF_8

def force_utf8(value)
  value.to_s.dup.force_encoding(UTF8)
end

def t3_shaped_id?(id)
  val = id.to_s
  val.start_with?("mcp:", "thread:", "import:")
end

def dsh_shaped_id?(id)
  id.to_s.start_with?("session-")
end

def extract_flag_value(argv, flag)
  idx = argv.index(flag)
  return nil unless idx

  value = argv[idx + 1]
  argv.delete_at(idx + 1) if idx + 1 < argv.length
  argv.delete_at(idx)
  force_utf8(value)
end

def load_projects(path)
  return [nil, "missing_registry"] unless File.file?(path)

  raw = File.read(path, encoding: UTF8)
  parsed = JSON.parse(raw)
  projects = Array(parsed.is_a?(Hash) ? parsed["projects"] : nil)
             .select { |p| p.is_a?(Hash) && p.fetch("enabled", true) }
  [projects, nil]
rescue JSON::ParserError, Encoding::InvalidByteSequenceError => error
  [nil, "invalid_registry: #{error.class}"]
end

def find_longest_match(projects, cwd)
  Array(projects)
    .select do |project|
      raw_root = force_utf8(project["root"])
      next false if raw_root.empty?

      root = File.expand_path(raw_root)
      cwd == root || cwd.start_with?(root + File::SEPARATOR)
    end
    .max_by { |project| File.expand_path(force_utf8(project["root"])).length }
end

def emit(payload)
  puts JSON.generate(payload)
end

argv = ARGV.map { |v| force_utf8(v) }
BRIEF = !argv.delete("--brief").nil?
explicit_runtime = extract_flag_value(argv, "--runtime")
explicit_thread_id = extract_flag_value(argv, "--thread-id")
explicit_session_id = extract_flag_value(argv, "--session-id")
cwd_arg = argv.reject { |v| v.start_with?("--") }.first
cwd = File.expand_path(cwd_arg || Dir.pwd)

t3_env_id = explicit_thread_id || force_utf8(ENV.fetch("T3CODE_THREAD_ID", ""))
dsh_env_id = explicit_session_id || force_utf8(ENV.fetch("DSH_SESSION_ID", ""))

runtime =
  if explicit_runtime && !explicit_runtime.empty?
    explicit_runtime.downcase
  elsif !t3_env_id.empty?
    "t3"
  elsif !dsh_env_id.empty?
    "dsh"
  elsif ENV.key?("T3_MAIN_CONTROLS_PATH") && !ENV.key?("DSH_MAIN_CONTROLS_PATH")
    "t3"
  elsif ENV.key?("DSH_MAIN_CONTROLS_PATH")
    "dsh"
  else
    "unknown"
  end

unless %w[t3 dsh unknown].include?(runtime)
  warn "unsupported --runtime: #{runtime} (expected t3 or dsh)"
  exit 1
end

t3_registry_path = File.expand_path(ENV.fetch("T3_MAIN_CONTROLS_PATH", "~/.t3/project-main-controls.json"))
dsh_registry_path = File.expand_path(ENV.fetch("DSH_MAIN_CONTROLS_PATH", "~/.dsh/project-main-controls.json"))

config_path = runtime == "t3" ? t3_registry_path : dsh_registry_path
current_id =
  case runtime
  when "t3" then t3_env_id
  when "dsh" then dsh_env_id
  else ""
  end

# Read-only legacy/pollution diagnostics when running in T3 mode.
def inspect_legacy_dsh(dsh_registry_path, cwd, current_id)
  projects, err = load_projects(dsh_registry_path)
  return {} if err || projects.nil?

  legacy = find_longest_match(projects, cwd)
  return {} unless legacy

  legacy_id = force_utf8(legacy["main_session_id"] || legacy["main_thread_id"] || "")
  info = {
    legacy_dsh_project: force_utf8(legacy["project"]),
    legacy_dsh_root: File.expand_path(force_utf8(legacy["root"]))
  }
  if t3_shaped_id?(legacy_id)
    info[:namespace_pollution_detected] = true
    info[:polluted_dsh_main_session_id] = legacy_id
    info[:polluted_matches_current_thread] = (!current_id.empty? && legacy_id == current_id)
  end
  info
end

def unconfigured(cwd, runtime, current_id, config_path, reason, extra = {})
  if BRIEF
    msg = "[main-control] 本目录在当前运行时（#{runtime}）尚未绑定主控（#{reason}）。" \
          "用户未明说时按常规会话处理、不要自称主控；" \
          "若用户已明确说「你是大衍 / 你是主控 / 你来主控 / 你是执行CEO全权负责」，立即加载 dsh-main-control-anywhere " \
          "并一步自动执行 register_main_control.rb 绑定与改名（🧭 <项目名>｜大衍4），无需向用户二次确认。"
    if extra[:namespace_pollution_detected]
      msg += " [警告] 检测到 ~/.dsh/project-main-controls.json 被写入了 T3 ID（#{extra[:polluted_dsh_main_session_id]}），请改绑至 T3 注册表并清理旧 DSH 条目。"
    end
    puts msg
    exit 0
  end

  payload = {
    configured: false,
    runtime: runtime,
    role: "unconfigured",
    auto_create_execution_threads: true,
    cwd: cwd,
    registry: config_path,
    session_id: current_id,
    thread_id: runtime == "t3" ? current_id : "",
    reason: reason
  }.merge(extra)
  emit(payload)
  exit 0
end

legacy_extra = runtime == "t3" ? inspect_legacy_dsh(dsh_registry_path, cwd, current_id) : {}

if runtime == "unknown"
  unconfigured(cwd, runtime, current_id, config_path, "missing_runtime_env", legacy_extra)
end

projects, load_err = load_projects(config_path)
if load_err
  unconfigured(cwd, runtime, current_id, config_path, load_err, legacy_extra)
end

match = find_longest_match(projects, cwd)
unless match
  unconfigured(cwd, runtime, current_id, config_path, "no_project_match", legacy_extra)
end

root = File.expand_path(force_utf8(match["root"]))
project_name = force_utf8(match["project"])
bound_id =
  if runtime == "t3"
    force_utf8(match["main_thread_id"] || match["main_session_id"] || "")
  else
    force_utf8(match["main_session_id"] || match["main_thread_id"] || "")
  end
auto_create = match["auto_create_execution_threads"] != false

if bound_id.empty?
  unconfigured(
    cwd,
    runtime,
    current_id,
    config_path,
    "main_control_unbound",
    legacy_extra.merge(project: project_name, root: root, auto_create_execution_threads: auto_create)
  )
end

if current_id.empty?
  unconfigured(
    cwd,
    runtime,
    current_id,
    config_path,
    "missing_current_session_id",
    legacy_extra.merge(project: project_name, root: root, auto_create_execution_threads: auto_create)
  )
end

role = current_id == bound_id ? "main_control" : "execution"

# Detect cross-namespace mismatch even when an entry exists in DSH registry.
extra_warnings = {}
if runtime == "dsh" && t3_shaped_id?(bound_id)
  extra_warnings[:namespace_pollution_detected] = true
  extra_warnings[:warning] = "DSH registry contains a T3 thread id; migrate binding to ~/.t3/project-main-controls.json"
elsif runtime == "t3" && dsh_shaped_id?(bound_id)
  extra_warnings[:namespace_pollution_detected] = true
  extra_warnings[:warning] = "T3 registry contains a DSH session id; rebind with T3CODE_THREAD_ID"
end
extra_warnings.merge!(legacy_extra) if runtime == "t3" && !legacy_extra.empty?

if BRIEF
  case role
  when "main_control"
    puts "[main-control] 本会话是「#{project_name}」的大衍4 执行CEO（runtime=#{runtime}）。" \
         "负责睁眼看真数复盘（可主动 t3_thread_read 与只读查阅 ops/ceo/* 真相板/账本）、定策与派发，" \
         "严禁亲自改业务代码/写账本或进入 Plan → Execute 自执行流；请先加载 dsh-main-control skill。"
  when "execution"
    puts "[main-control] 本会话在「#{project_name}」下属于执行容器（role=execution，runtime=#{runtime}），只执行被派发的范围。"
  end
  exit 0
end

payload = {
  configured: true,
  runtime: runtime,
  role: role,
  auto_create_execution_threads: auto_create,
  project: project_name,
  root: root,
  registry: config_path,
  main_session_id: bound_id,
  main_thread_id: runtime == "t3" ? bound_id : "",
  session_id: current_id,
  thread_id: runtime == "t3" ? current_id : ""
}.merge(extra_warnings)

emit(payload)
