#!/usr/bin/env ruby
# frozen_string_literal: true

# Bind (or unbind) the current T3 Code thread or DSH session as a project's main control.
#
# Dual-runtime namespace isolation:
#   - T3 Code ($T3CODE_THREAD_ID or --runtime t3):
#       writes to $T3_MAIN_CONTROLS_PATH (default ~/.t3/project-main-controls.json)
#       using field "main_thread_id" + "runtime": "t3".
#       Refuses DSH-shaped IDs (session-*) to prevent cross-runtime pollution.
#   - DeepSeek Harness ($DSH_SESSION_ID or --runtime dsh):
#       writes to $DSH_MAIN_CONTROLS_PATH (default ~/.dsh/project-main-controls.json)
#       using field "main_session_id".
#       Refuses T3-shaped IDs (mcp:* / thread:* / import:*) so DSH registry &
#       downstream dual-backend routers (e.g. sync_registry.py) are never polluted.
#
# Usage:
#   ruby register_main_control.rb [project_root] [--name "项目名"] [--confirm-title "读回的真实标题"]
#                                 [--runtime t3|dsh] [--thread-id ID | --session-id ID]
#                                 [--auto-create|--no-auto-create] [--allow-missing-root]
#   ruby register_main_control.rb --unbind [project_root] [--runtime t3|dsh]
#   ruby register_main_control.rb --list [--runtime t3|dsh]
#
# Writes registry atomically and keeps one .bak copy.

require "fileutils"
require "json"

UTF8 = Encoding::UTF_8
SCHEMA_VERSION = 1

def force_utf8(value)
  value.to_s.dup.force_encoding(UTF8)
end

def today
  Time.now.strftime("%Y-%m-%d")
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

def load_registry(path)
  return { "version" => SCHEMA_VERSION, "projects" => [] } unless File.file?(path)

  raw = File.read(path, encoding: UTF8)
  parsed = JSON.parse(raw)
  parsed = { "version" => SCHEMA_VERSION, "projects" => [] } unless parsed.is_a?(Hash)
  parsed["version"] ||= SCHEMA_VERSION
  parsed["projects"] = [] unless parsed["projects"].is_a?(Array)
  parsed
end

def save_registry(path, registry)
  FileUtils.mkdir_p(File.dirname(path))
  backup = "#{path}.bak"
  File.write(backup, File.read(path, encoding: UTF8), mode: "w", encoding: UTF8) if File.file?(path)
  temporary = "#{path}.tmp.#{Process.pid}"
  File.write(temporary, JSON.pretty_generate(registry) + "\n", mode: "w", encoding: UTF8)
  File.rename(temporary, path)
end

def entry_root(entry)
  File.expand_path(force_utf8(entry["root"]))
end

# --- argument parsing -------------------------------------------------------

argv = ARGV.map { |value| force_utf8(value) }
list_only = !argv.delete("--list").nil?
unbind = !argv.delete("--unbind").nil?
allow_missing_root = !argv.delete("--allow-missing-root").nil?
auto_create = if argv.delete("--auto-create")
                true
              elsif argv.delete("--no-auto-create")
                false
              end

explicit_runtime = extract_flag_value(argv, "--runtime")
explicit_thread_id = extract_flag_value(argv, "--thread-id")
explicit_session_id = extract_flag_value(argv, "--session-id")
name = extract_flag_value(argv, "--name")
title = extract_flag_value(argv, "--confirm-title") || extract_flag_value(argv, "--title")
root_argument = argv.reject { |value| value.start_with?("--") }.first

t3_id = explicit_thread_id || force_utf8(ENV.fetch("T3CODE_THREAD_ID", ""))
dsh_id = explicit_session_id || force_utf8(ENV.fetch("DSH_SESSION_ID", ""))

runtime =
  if explicit_runtime && !explicit_runtime.empty?
    explicit_runtime.downcase
  elsif !t3_id.empty?
    "t3"
  elsif !dsh_id.empty?
    "dsh"
  elsif ENV.key?("T3_MAIN_CONTROLS_PATH") && !ENV.key?("DSH_MAIN_CONTROLS_PATH")
    "t3"
  else
    "dsh"
  end

unless %w[t3 dsh].include?(runtime)
  warn "unsupported --runtime: #{runtime} (expected t3 or dsh)"
  exit 1
end

registry_path =
  if runtime == "t3"
    File.expand_path(ENV.fetch("T3_MAIN_CONTROLS_PATH", "~/.t3/project-main-controls.json"))
  else
    File.expand_path(ENV.fetch("DSH_MAIN_CONTROLS_PATH", "~/.dsh/project-main-controls.json"))
  end

current = runtime == "t3" ? t3_id : dsh_id

# --- --list -----------------------------------------------------------------

if list_only
  registry = load_registry(registry_path)
  rows = registry["projects"].map do |entry|
    bound =
      if runtime == "t3"
        force_utf8(entry["main_thread_id"] || entry["main_session_id"] || "")
      else
        force_utf8(entry["main_session_id"] || entry["main_thread_id"] || "")
      end
    row = {
      project: force_utf8(entry["project"]),
      root: entry_root(entry),
      runtime: runtime,
      enabled: entry.fetch("enabled", true),
      auto_create_execution_threads: entry["auto_create_execution_threads"] != false,
      main_session_id: bound,
      is_current_session: !current.empty? && bound == current
    }
    row[:main_thread_id] = bound if runtime == "t3"
    row[:title] = force_utf8(entry["title"]) if entry["title"]
    row
  end
  puts JSON.pretty_generate(
    runtime: runtime,
    registry: registry_path,
    current_session_id: current,
    project_count: rows.length,
    bound_count: rows.count { |row| !row[:main_session_id].to_s.empty? },
    projects: rows
  )
  exit 0
end

# --- bind / unbind ----------------------------------------------------------

root = File.expand_path(root_argument || Dir.pwd)

if !unbind && current.empty?
  expected_env = runtime == "t3" ? "T3CODE_THREAD_ID" : "DSH_SESSION_ID"
  warn "#{expected_env} is empty (runtime=#{runtime}); refusing to bind an unidentified session."
  exit 1
end

# Cross-runtime namespace guard: never allow T3 thread IDs into DSH registry or vice versa.
if !unbind && runtime == "dsh" && t3_shaped_id?(current)
  warn "refusing to write T3 thread id (#{current}) into DSH registry (#{registry_path})."
  warn "use T3 runtime instead: T3CODE_THREAD_ID=#{current} ruby #{$PROGRAM_NAME} --runtime t3 ..."
  exit 1
end

if !unbind && runtime == "t3" && dsh_shaped_id?(current)
  warn "refusing to write DSH session id (#{current}) into T3 registry (#{registry_path})."
  warn "use DSH runtime instead: DSH_SESSION_ID=#{current} ruby #{$PROGRAM_NAME} --runtime dsh ..."
  exit 1
end

if !unbind && !allow_missing_root && !File.directory?(root)
  warn "root does not exist: #{root}"
  warn "refusing to bind; pass --allow-missing-root to register it anyway."
  exit 1
end

registry = load_registry(registry_path)
exact = registry["projects"].find { |entry| entry_root(entry) == root }
parents = registry["projects"].select do |entry|
  candidate = entry_root(entry)
  candidate != root && root.start_with?(candidate + File::SEPARATOR)
end

if unbind
  if exact.nil?
    puts JSON.generate(unbound: false, runtime: runtime, registry: registry_path, reason: "no_entry_for_root", root: root)
    exit 0
  end
  previous = force_utf8(exact["main_thread_id"] || exact["main_session_id"] || "")
  if runtime == "t3"
    exact.delete("main_session_id")
    exact["main_thread_id"] = ""
  else
    exact.delete("main_thread_id")
    exact["main_session_id"] = ""
  end
  exact["updated_at"] = today
  save_registry(registry_path, registry)
  puts JSON.generate(
    unbound: true,
    runtime: runtime,
    registry: registry_path,
    project: force_utf8(exact["project"]),
    root: root,
    previous_main_session_id: previous,
    updated_at: exact["updated_at"]
  )
  exit 0
end

project_name = force_utf8(name && !name.empty? ? name : (exact ? exact["project"] : File.basename(root)))
rules = File.read(File.expand_path("../SKILL.md", __dir__), encoding: "UTF-8")
markers = rules.scan(/^<!-- dayan-title: (🧭 <项目名>｜大衍[0-9]+\.[0-9]+) -->$/).flatten
abort "incomplete rules" unless markers.size == 1 && rules.rstrip.end_with?("<!-- dayan:end -->")
canonical_title = markers.first.sub("<项目名>") { project_name }
if title
  id = runtime == "t3" ? "main_thread_id" : "main_session_id"
  env_id = ENV[runtime == "t3" ? "T3CODE_THREAD_ID" : "DSH_SESSION_ID"]
  abort "not bound or unexpected title" unless exact && exact[id] == current && current == env_id &&
    project_name == exact["project"] && title == canonical_title
  unless exact["title"] == title
    exact["title"] = title
    exact["updated_at"] = today
    save_registry(registry_path, registry)
  end
  puts JSON.generate(confirmed: true, title: title)
  exit 0
end

entry =
  if exact
    exact
  else
    created = {
      "project" => project_name,
      "root" => root,
      "enabled" => true,
      "auto_create_execution_threads" => true,
      "updated_at" => today
    }
    if runtime == "t3"
      created["runtime"] = "t3"
      created["main_thread_id"] = ""
    else
      created["main_session_id"] = ""
    end
    registry["projects"] << created
    created
  end

entry["project"] = project_name
entry["root"] = root
if runtime == "t3"
  previous = force_utf8(entry["main_thread_id"] || entry["main_session_id"] || "")
  entry.delete("main_session_id")
  entry["runtime"] = "t3"
  entry["main_thread_id"] = current
else
  previous = force_utf8(entry["main_session_id"] || entry["main_thread_id"] || "")
  entry.delete("main_thread_id")
  entry["main_session_id"] = current
end
entry.delete("title") if previous != current
entry["enabled"] = entry.fetch("enabled", true)
if !auto_create.nil?
  entry["auto_create_execution_threads"] = auto_create
elsif !entry.key?("auto_create_execution_threads") || entry["auto_create_execution_threads"].nil?
  entry["auto_create_execution_threads"] = true
end
entry["updated_at"] = today

save_registry(registry_path, registry)

result = {
  registered: true,
  desired_title: canonical_title,
  runtime: runtime,
  project: entry["project"],
  root: root,
  main_session_id: current,
  previous_main_session_id: previous,
  auto_create_execution_threads: entry["auto_create_execution_threads"] != false,
  enabled: entry["enabled"],
  updated_at: entry["updated_at"],
  registry: registry_path,
  shadowed_parent_entries: parents.map { |item| force_utf8(item["project"]) }
}
if runtime == "t3"
  result[:main_thread_id] = current
  result[:title] = entry["title"]
end

puts JSON.generate(result)
