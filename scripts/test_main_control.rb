#!/usr/bin/env ruby
# frozen_string_literal: true

# Focused verification suite for main-control-skill governance & scripts.
# Run:
#   ruby scripts/test_main_control.rb                 # verify repo files & scripts in isolated temp dirs
#   ruby scripts/test_main_control.rb --check-runtime # also verify ~/.dsh/skills & 5 global skill symlink roots

require "fileutils"
require "json"
require "open3"
require "tmpdir"

REPO_ROOT = File.expand_path("..", __dir__)
ROLE_SCRIPT = File.join(REPO_ROOT, "dsh/scripts/main_control_role.rb")
REG_SCRIPT = File.join(REPO_ROOT, "dsh/scripts/register_main_control.rb")
PREFLIGHT_SCRIPT = File.join(REPO_ROOT, "dsh/scripts/worktree_preflight.rb")
CHECK_RUNTIME = ARGV.include?("--check-runtime")

$passed = 0
$failed = 0

def assert(cond, msg)
  if cond
    $passed += 1
    puts "[PASS] #{msg}"
  else
    $failed += 1
    warn "[FAIL] #{msg}"
  end
end

def run_ruby(script, args = [], env = {})
  clean_env = {
    "T3CODE_THREAD_ID" => nil,
    "DSH_SESSION_ID" => nil,
    "T3_MAIN_CONTROLS_PATH" => nil,
    "DSH_MAIN_CONTROLS_PATH" => nil
  }.merge(env)
  stdout, stderr, status = Open3.capture3(clean_env, "ruby", script, *args)
  [stdout, stderr, status.exitstatus]
end

Dir.mktmpdir("mcs-test-") do |tmp|
  proj_dir = File.join(tmp, "demo-project")
  sub_dir = File.join(proj_dir, "services/api")
  FileUtils.mkdir_p(sub_dir)
  t3_reg = File.join(tmp, "t3-main-controls.json")
  dsh_reg = File.join(tmp, "dsh-main-controls.json")

  # 1. T3 runtime: unconfigured before bind, never falsely role=execution
  out, _err, code = run_ruby(ROLE_SCRIPT, [proj_dir], {
    "T3CODE_THREAD_ID" => "mcp:launch:aaa111",
    "T3_MAIN_CONTROLS_PATH" => t3_reg,
    "DSH_MAIN_CONTROLS_PATH" => dsh_reg
  })
  data = JSON.parse(out)
  assert(code == 0 && data["role"] == "unconfigured" && data["runtime"] == "t3",
         "T3 unconfigured before bind returns role=unconfigured (not execution)")

  # 2. T3 --brief banner has NO secondary confirmation prompt
  brief, _err, code = run_ruby(ROLE_SCRIPT, [proj_dir, "--brief"], {
    "T3CODE_THREAD_ID" => "mcp:launch:aaa111",
    "T3_MAIN_CONTROLS_PATH" => t3_reg,
    "DSH_MAIN_CONTROLS_PATH" => dsh_reg
  })
  assert(code == 0 && !brief.include?("先问一句") && !brief.include?("要不要顺手绑定") && brief.include?("无需向用户二次确认"),
         "T3 --brief banner instructs one-step auto-bind with zero secondary confirmation")

  # 3. T3 bind writes isolated T3 registry (never DSH registry)
  out, _err, code = run_ruby(REG_SCRIPT, [proj_dir, "--name", "演示项目"], {
    "T3CODE_THREAD_ID" => "mcp:launch:aaa111",
    "T3_MAIN_CONTROLS_PATH" => t3_reg,
    "DSH_MAIN_CONTROLS_PATH" => dsh_reg
  })
  reg = JSON.parse(out)
  assert(code == 0 && reg["registered"] == true && reg["runtime"] == "t3" &&
         reg["main_thread_id"] == "mcp:launch:aaa111" && reg["title"] == "⭐ 演示项目｜主控" &&
         reg["auto_create_execution_threads"] == true && File.file?(t3_reg) && !File.exist?(dsh_reg),
         "T3 register_main_control writes ~/.t3 registry with main_thread_id & auto_create=true, leaving DSH untouched")

  # 4. T3 role detection: main_control on bound thread (including subdir), execution on other thread
  out_mc, _, code_mc = run_ruby(ROLE_SCRIPT, [sub_dir], {
    "T3CODE_THREAD_ID" => "mcp:launch:aaa111",
    "T3_MAIN_CONTROLS_PATH" => t3_reg,
    "DSH_MAIN_CONTROLS_PATH" => dsh_reg
  })
  out_ex, _, code_ex = run_ruby(ROLE_SCRIPT, [sub_dir], {
    "T3CODE_THREAD_ID" => "mcp:launch:bbb222",
    "T3_MAIN_CONTROLS_PATH" => t3_reg,
    "DSH_MAIN_CONTROLS_PATH" => dsh_reg
  })
  assert(code_mc == 0 && JSON.parse(out_mc)["role"] == "main_control",
         "T3 bound thread in subdirectory resolves role=main_control")
  assert(code_ex == 0 && JSON.parse(out_ex)["role"] == "execution",
         "T3 other thread in same project resolves role=execution")

  # 5. Cross-runtime namespace pollution guards
  _o1, err1, c1 = run_ruby(REG_SCRIPT, [proj_dir, "--runtime", "dsh"], {
    "DSH_SESSION_ID" => "mcp:launch:aaa111",
    "DSH_MAIN_CONTROLS_PATH" => dsh_reg
  })
  assert(c1 != 0 && err1.include?("refusing to write T3 thread id"),
         "register_main_control refuses to write T3 thread id into DSH registry")

  _o2, err2, c2 = run_ruby(REG_SCRIPT, [proj_dir, "--runtime", "t3"], {
    "T3CODE_THREAD_ID" => "session-12345678",
    "T3_MAIN_CONTROLS_PATH" => t3_reg
  })
  assert(c2 != 0 && err2.include?("refusing to write DSH session id"),
         "register_main_control refuses to write DSH session id into T3 registry")

  # 6. T3 unbind -> main_control_unbound (NOT role=execution!)
  _uo, _, uc = run_ruby(REG_SCRIPT, ["--unbind", proj_dir], {
    "T3CODE_THREAD_ID" => "mcp:launch:aaa111",
    "T3_MAIN_CONTROLS_PATH" => t3_reg
  })
  after_unbind, _, auc = run_ruby(ROLE_SCRIPT, [proj_dir], {
    "T3CODE_THREAD_ID" => "mcp:launch:aaa111",
    "T3_MAIN_CONTROLS_PATH" => t3_reg,
    "DSH_MAIN_CONTROLS_PATH" => dsh_reg
  })
  au_data = JSON.parse(after_unbind)
  assert(uc == 0 && auc == 0 && au_data["role"] == "unconfigured" && au_data["reason"] == "main_control_unbound",
         "Unbound T3 entry returns role=unconfigured (main_control_unbound), never role=execution")

  # 7. Legacy DSH pollution detection (simulating Xingtu mcp:launch:... in ~/.dsh/project-main-controls.json)
  File.write(dsh_reg, JSON.pretty_generate(
    version: 1,
    projects: [
      {
        project: "演示项目",
        root: proj_dir,
        main_session_id: "mcp:launch:polluted999",
        enabled: true,
        auto_create_execution_threads: true,
        updated_at: "2026-12-08"
      }
    ]
  ))
  poll_out, _, poll_code = run_ruby(ROLE_SCRIPT, [proj_dir], {
    "T3CODE_THREAD_ID" => "mcp:launch:polluted999",
    "T3_MAIN_CONTROLS_PATH" => File.join(tmp, "missing-t3.json"),
    "DSH_MAIN_CONTROLS_PATH" => dsh_reg
  })
  poll_data = JSON.parse(poll_out)
  assert(poll_code == 0 && poll_data["role"] == "unconfigured" &&
         poll_data["namespace_pollution_detected"] == true &&
         poll_data["polluted_matches_current_thread"] == true,
         "T3 role detection flags legacy DSH registry polluted with a T3 thread id")

  # 8. DSH runtime with empty main_session_id -> unconfigured (NOT role=execution!)
  File.write(dsh_reg, JSON.pretty_generate(
    version: 1,
    projects: [
      { project: "演示项目", root: proj_dir, main_session_id: "", enabled: true, auto_create_execution_threads: true }
    ]
  ))
  dsh_empty, _, dec = run_ruby(ROLE_SCRIPT, [proj_dir], {
    "DSH_SESSION_ID" => "session-abc",
    "DSH_MAIN_CONTROLS_PATH" => dsh_reg
  })
  assert(dec == 0 && JSON.parse(dsh_empty)["role"] == "unconfigured" &&
         JSON.parse(dsh_empty)["reason"] == "main_control_unbound",
         "DSH entry with empty main_session_id returns role=unconfigured (fixes legacy false execution bug)")

  # 9. DSH normal bind & role detection
  dsh_bind, _, dbc = run_ruby(REG_SCRIPT, [proj_dir, "--name", "演示项目"], {
    "DSH_SESSION_ID" => "session-abc",
    "DSH_MAIN_CONTROLS_PATH" => dsh_reg
  })
  dsh_role, _, drc = run_ruby(ROLE_SCRIPT, [proj_dir], {
    "DSH_SESSION_ID" => "session-abc",
    "DSH_MAIN_CONTROLS_PATH" => dsh_reg
  })
  assert(dbc == 0 && JSON.parse(dsh_bind)["registered"] == true && drc == 0 && JSON.parse(dsh_role)["role"] == "main_control",
         "DSH bind & role detection works cleanly with session-* id")

  # 10. Worktree preflight on valid git repo vs non-git dir
  pf_git, _, pgc = run_ruby(PREFLIGHT_SCRIPT, [REPO_ROOT])
  pf_non, _, pnc = run_ruby(PREFLIGHT_SCRIPT, [proj_dir])
  assert(pgc == 0 && JSON.parse(pf_git)["isolated"] == true,
         "worktree_preflight reports isolated=true on main-control-skill git repo")
  assert(pnc == 0 && JSON.parse(pf_non)["isolated"] == false && JSON.parse(pf_non)["head_state"] == "not_git_work_tree",
         "worktree_preflight reports not_git_work_tree on non-git directory")
end

# 11. Rule consistency & zero leftover secondary confirmation wording across all repo skills/docs
rule_files = [
  File.join(REPO_ROOT, "dsh/SKILL.md"),
  File.join(REPO_ROOT, "dsh-anywhere/SKILL.md"),
  File.join(REPO_ROOT, "claude-code/SKILL.md"),
  File.join(REPO_ROOT, "AGENTS.md")
]
rule_files.each do |path|
  txt = File.read(path, encoding: Encoding::UTF_8)
  has_plan_gate = txt.include?("Plan → Execute") || txt.include?("Plan -> Execute")
  has_auto_bind = txt.include?("一步自动绑定") || txt.include?("一步到位自动")
  # Ensure old instruction telling the agent to ask before binding is gone
  bad_old_rule = txt.include?("只有用户明确说「绑吧」才跑") ||
                 txt.include?("用户一句「好/可以/绑吧」→ 立刻跑") ||
                 txt.include?("在同一条回复里问一句「是否要把本项目绑定为主控会话？」")
  assert(has_plan_gate && has_auto_bind && !bad_old_rule,
         "Rule consistency verified for #{path.sub(REPO_ROOT + '/', '')}")
end

# 12. Antigravity <skills> byte-budget ranking check (must beat 378B cutoff with wide margin)
path_prefix = "/Users/yibo/.t3/userdata/providers/antigravity/#{'0' * 64}/config/skills"
[
  ["dsh-main-control", File.join(REPO_ROOT, "dsh/SKILL.md")],
  ["dsh-main-control-anywhere", File.join(REPO_ROOT, "dsh-anywhere/SKILL.md")]
].each do |sname, spath|
  txt = File.read(spath, encoding: Encoding::UTF_8)
  m = txt.match(/^---\s*\n(.*?)\n---/m)
  desc = m ? m[1][/description:\s*"?(.*?)"?\s*$/, 1].to_s : ""
  rendered = "- #{sname} (#{path_prefix}/#{sname}/SKILL.md): #{desc}"
  line_bytes = rendered.bytesize
  assert(!desc.empty? && line_bytes < 320,
         "#{sname} rendered <skills> entry is #{line_bytes}B (< 320B, guaranteed inside top-8 user budget)")
end

# 13. Optional live runtime & 5-directory symlink audit
if CHECK_RUNTIME
  sync_script = File.join(REPO_ROOT, "scripts/sync_skills.sh")
  out, err, code = Open3.capture3("bash", sync_script, "--check")
  assert(code == 0, "Runtime ~/.dsh/skills & all 5 global skill symlink roots are 100% synced (#{err.strip})")
  puts out if code != 0
end

puts "\nSummary: #{$passed} passed, #{$failed} failed"
exit($failed == 0 ? 0 : 1)
