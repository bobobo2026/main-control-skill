#!/usr/bin/env ruby
# frozen_string_literal: true

# Focused verification suite for main-control-skill governance, dual-runtime
# scripts, RSI Executive CEO progress calculator, and 5-root real entity copy sync.
#
# Run:
#   ruby scripts/test_main_control.rb                 # verify repo files, scripts & sandboxed entity sync
#   ruby scripts/test_main_control.rb --check-runtime # also verify live 5 global skill roots (real dirs, non-~/.dsh realpath, 100% byte-identical)

require "fileutils"
require "json"
require "open3"
require "tmpdir"

REPO_ROOT = File.expand_path("..", __dir__)
DAYAN_VERSION = JSON.parse(File.read(File.join(REPO_ROOT, "dayan-release.json"))).fetch("version")
ROLE_SCRIPT = File.join(REPO_ROOT, "dsh/scripts/main_control_role.rb")
REG_SCRIPT = File.join(REPO_ROOT, "dsh/scripts/register_main_control.rb")
PREFLIGHT_SCRIPT = File.join(REPO_ROOT, "dsh/scripts/worktree_preflight.rb")
CEO_CALC_SCRIPT = File.join(REPO_ROOT, "dsh/scripts/ceo_progress_calc.py")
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

def run_ceo_calc(state_hash, tmp_dir, filename, extra_args = [], env = {})
  path = File.join(tmp_dir, filename)
  File.write(path, JSON.pretty_generate(state_hash))
  clean_env = {
    "MAIN_CONTROL_PROACTIVE_CONFIG" => File.join(tmp_dir, "default-nonexistent-proactive-controls.json")
  }.merge(env)
  stdout, stderr, status = Open3.capture3(
    clean_env, "python3", CEO_CALC_SCRIPT, "--state", path, *extra_args
  )
  [stdout, stderr, status.exitstatus, path]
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
  v4_title_re = /\A(?:🧭|🧠|⭐(?:\s*👑)?)\s*.+?[｜|]\s*(?:大衍(?:\d+(?:\.\d+)?)?|主控)\z/
  assert(code == 0 && reg["registered"] == true && reg["runtime"] == "t3" &&
         reg["main_thread_id"] == "mcp:launch:aaa111" && reg["title"].nil? && reg["desired_title"] == "🧭 演示项目｜大衍#{DAYAN_VERSION}" &&
         reg["desired_title"].match?(v4_title_re) &&
         "🧠 演示项目｜大衍3".match?(v4_title_re) && "🧠 演示项目｜大衍4".match?(v4_title_re) &&
         "⭐ 演示项目｜大衍".match?(v4_title_re) &&
         "⭐ 演示项目｜主控".match?(v4_title_re) &&
         "⭐👑 演示项目｜主控".match?(v4_title_re) &&
         !"演示项目 ｜ 业务域".match?(v4_title_re) &&
         reg["auto_create_execution_threads"] == true && File.file?(t3_reg) && !File.exist?(dsh_reg),
         "T3 registration defers title until confirmed (backward-compatible regex) & auto_create=true")

  env = {"T3CODE_THREAD_ID"=>"mcp:launch:aaa111", "T3_MAIN_CONTROLS_PATH"=>t3_reg}
  reg_before_confirm = JSON.parse(File.read(t3_reg))
  reg_before_confirm["projects"].first["updated_at"] = "2026-12-16"
  File.write(t3_reg, JSON.pretty_generate(reg_before_confirm) + "\n")
  _, _, bad = run_ruby(REG_SCRIPT, [proj_dir, "--confirm-title", "wrong"], env)
  assert(bad != 0 && !File.read(t3_reg).include?(reg["desired_title"]), "Wrong title not registered")
  _, _, good = run_ruby(REG_SCRIPT, [proj_dir, "--confirm-title", reg["desired_title"]], env)
  reg_after_confirm = JSON.parse(File.read(t3_reg))
  assert(good == 0 && reg_after_confirm["projects"].first["title"] == reg["desired_title"] &&
         reg_after_confirm["projects"].first["updated_at"] == Time.now.strftime("%Y-%m-%d"),
         "Verified T3 title confirmed and updated_at refreshed")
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

  # 7. Legacy DSH pollution detection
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

  # 8. DSH runtime with empty main_session_id -> unconfigured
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

  # --- On-Demand Progress Calculator (`ceo_progress_calc.py`) Tests ------------
  # Default behavior is fail-closed proactive_enabled=false ("paused"); explicit
  # opt-in config (default_proactive_enabled=true) is also tested for compatibility.
  opt_in_proactive_cfg = File.join(tmp, "opt-in-proactive-controls.json")
  File.write(opt_in_proactive_cfg, JSON.pretty_generate(
    version: 1,
    default_proactive_enabled: true,
    projects: {}
  ))

  # 11. Default (no proactive config): fail-closed paused + exact on-demand metrics, lower-is-better KR, 0->0 invariant & write-back
  state_sprint_z2o = {
    schema_version: "1.0",
    project: "demo-z2o",
    week_id: "W51",
    start_date: "2026-12-14",
    end_date: "2026-12-20",
    timezone: "+08:00",
    phase: "zero_to_one",
    cadence_tier: "sprint",
    ops_health: { cron_total: 4, cron_succeeded: 4, cron_failed: 0, automation_zero_faults: true, external_guard_status: "7/7 PASS" },
    objectives: [
      {
        id: "O1",
        title: "破零转化",
        weight: 0.6,
        scoring_mode: "key_results",
        baseline: 0,
        target: 100,
        key_results: [
          { id: "O1-KR1", title: "留资破零", weight: 0.5, baseline: 0, target: 1, current: 0 },
          { id: "O1-KR2", title: "高意向互动超额测试", weight: 0.5, baseline: 0, target: 5, current: 8 }
        ],
        stagnation_tracker: {
          strategy_name: "策略A",
          last_delta_at: "2026-12-12T10:00:00+08:00",
          observation_window_hours: 48,
          delta_in_window: 0,
          pivot_plan: "切换高杠杆工具页"
        }
      },
      {
        id: "O2",
        title: "定时止血与零故障",
        weight: 0.4,
        scoring_mode: "key_results",
        baseline: 0,
        target: 100,
        key_results: [
          { id: "O2-KR1", title: "失败定时清零(降向指标)", weight: 0.5, baseline: 4, target: 0, current: 2 },
          { id: "O2-KR2", title: "零错误不变量(0->0)", weight: 0.5, baseline: 0, target: 0, current: 0 }
        ],
        stagnation_tracker: {
          strategy_name: "活跃窗口排班",
          last_delta_at: "2026-12-14T12:00:00+08:00",
          observation_window_hours: 24,
          delta_in_window: 2
        }
      }
    ],
    history: []
  }
  o_z2o, e_z2o, c_z2o, p_z2o = run_ceo_calc(
    state_sprint_z2o, tmp, "z2o.json",
    ["--as-of", "2026-12-15T12:00:00+08:00", "--strict", "--format", "json", "--write-back"]
  )
  z2o_sum = JSON.parse(o_z2o)
  # O1 = (0% * 0.5 + 100%[clamped from 160%] * 0.5) = 50%; O2 = (50% * 0.5 + 100% * 0.5) = 75%
  # Weighted = 0.6*50 + 0.4*75 = 60.0%; default proactive is OFF -> paused!
  assert(c_z2o == 0 && z2o_sum["weighted_completion_rate"] == 60.0 &&
         z2o_sum["proactive_enabled"] == false && z2o_sum["proactive_source"] == "default" &&
         z2o_sum["recommended_cadence"] == "paused" && z2o_sum["recommended_cadence_tier"] == "paused" &&
         z2o_sum["should_proactively_wake"] == false && z2o_sum["should_proactively_ask_goals"] == false &&
         z2o_sum["stagnation_breakers_tripped"].length == 1 &&
         z2o_sum["stagnation_breakers_tripped"][0]["objective_id"] == "O1",
         "ceo_progress_calc defaults to proactive_enabled=false (paused) while accurately computing lower-is-better KR, 0->0 invariant, clamping & stagnation breaker (#{e_z2o.strip})")

  wb = JSON.parse(File.read(p_z2o))
  assert(wb["summary"]["weighted_completion_rate"] == 60.0 &&
         wb["summary"]["recommended_cadence"] == "paused" &&
         wb["objectives"][0]["stagnation_tracker"]["breaker_status"] == "tripped",
         "ceo_progress_calc --write-back persists recomputed summary (paused) and tripped breaker status")

  # 12. Overachievement opt-in flag vs negative clamping
  o_over, _, c_over, _ = run_ceo_calc(
    state_sprint_z2o, tmp, "over.json",
    ["--as-of", "2026-12-15T12:00:00+08:00", "--strict", "--allow-overachievement", "--format", "json"]
  )
  # O1 = (0*0.5 + 160*0.5) = 80%; O2 = 75%; Weighted = 0.6*80 + 0.4*75 = 78.0%
  assert(c_over == 0 && JSON.parse(o_over)["weighted_completion_rate"] == 78.0,
         "ceo_progress_calc --allow-overachievement uncaps KR completion above 100%")

  # 13. Explicit top-level opt-in (default_proactive_enabled=true): schedule_delta < -15% -> sprint
  state_lag = {
    schema_version: "1.0",
    project: "demo-lag",
    week_id: "W52",
    start_date: "2026-12-14",
    end_date: "2026-12-20",
    timezone: "+08:00",
    phase: "growth",
    cadence_tier: "cruise",
    ops_health: { cron_total: 4, cron_succeeded: 4, cron_failed: 0, automation_zero_faults: true },
    objectives: [
      { id: "O1", title: "增长目标", weight: 1.0, baseline: 0, target: 100, current: 30,
        stagnation_tracker: { observation_window_hours: 48, delta_in_window: 5 } }
    ],
    history: []
  }
  o_lag, _, c_lag, _ = run_ceo_calc(
    state_lag, tmp, "lag.json",
    ["--as-of", "2026-12-18T12:00:00+08:00", "--strict", "--format", "json"],
    { "MAIN_CONTROL_PROACTIVE_CONFIG" => opt_in_proactive_cfg }
  )
  lag_sum = JSON.parse(o_lag)
  assert(c_lag == 0 && lag_sum["recommended_cadence"] == "sprint" && lag_sum["recommended_cadence_tier"] == "sprint" &&
         lag_sum["cadence_change_needed"] == true && lag_sum["schedule_delta"] < -15.0,
         "ceo_progress_calc computes sprint when explicitly opted in and schedule_delta < -15%")

  # 14. Explicit opt-in: cron_failed > 0 -> sprint
  state_cron_fail = Marshal.load(Marshal.dump(state_lag))
  state_cron_fail[:objectives][0][:current] = 95
  state_cron_fail[:ops_health][:cron_failed] = 1
  state_cron_fail[:ops_health][:cron_succeeded] = 3
  state_cron_fail[:ops_health][:automation_zero_faults] = false
  o_cf, _, c_cf, _ = run_ceo_calc(
    state_cron_fail, tmp, "cron_fail.json",
    ["--as-of", "2026-12-18T12:00:00+08:00", "--strict", "--format", "json"],
    { "MAIN_CONTROL_PROACTIVE_CONFIG" => opt_in_proactive_cfg }
  )
  assert(c_cf == 0 && JSON.parse(o_cf)["recommended_cadence_tier"] == "sprint",
         "ceo_progress_calc computes sprint when explicitly opted in and cron_failed > 0")

  # 15. Explicit opt-in: on-track -> cruise
  state_cruise = Marshal.load(Marshal.dump(state_lag))
  state_cruise[:objectives][0][:current] = 60
  o_cr, _, c_cr, _ = run_ceo_calc(
    state_cruise, tmp, "cruise.json",
    ["--as-of", "2026-12-18T12:00:00+08:00", "--strict", "--format", "json"],
    { "MAIN_CONTROL_PROACTIVE_CONFIG" => opt_in_proactive_cfg }
  )
  assert(c_cr == 0 && JSON.parse(o_cr)["recommended_cadence_tier"] == "cruise",
         "ceo_progress_calc computes cruise when explicitly opted in and on-track")

  # 16. Explicit opt-in: 2 consecutive weeks >= 85% zero-fault -> autopilot
  state_auto = Marshal.load(Marshal.dump(state_lag))
  state_auto[:objectives][0][:current] = 90
  state_auto[:history] = [
    { week_id: "W51", weighted_completion_rate: 88.5, cron_failed: 0, automation_zero_faults: true }
  ]
  o_ap, _, c_ap, _ = run_ceo_calc(
    state_auto, tmp, "auto.json",
    ["--as-of", "2026-12-20T20:00:00+08:00", "--strict", "--finalize-week", "--format", "json"],
    { "MAIN_CONTROL_PROACTIVE_CONFIG" => opt_in_proactive_cfg }
  )
  assert(c_ap == 0 && JSON.parse(o_ap)["recommended_cadence_tier"] == "autopilot",
         "ceo_progress_calc computes autopilot when explicitly opted in after 2 consecutive >=85% zero-fault weeks")

  # 17. Explicit opt-in: tripped stagnation breaker blocks downgrade to autopilot
  state_auto_tripped = Marshal.load(Marshal.dump(state_auto))
  state_auto_tripped[:objectives][0][:stagnation_tracker] = {
    strategy_name: "停滞策略",
    last_delta_at: "2026-12-17T00:00:00+08:00",
    observation_window_hours: 48,
    delta_in_window: 0
  }
  o_apt, _, c_apt, _ = run_ceo_calc(
    state_auto_tripped, tmp, "auto_tripped.json",
    ["--as-of", "2026-12-20T20:00:00+08:00", "--strict", "--finalize-week", "--format", "json"],
    { "MAIN_CONTROL_PROACTIVE_CONFIG" => opt_in_proactive_cfg }
  )
  assert(c_apt == 0 && JSON.parse(o_apt)["recommended_cadence_tier"] == "cruise" &&
         JSON.parse(o_apt)["stagnation_breakers_tripped"].length == 1,
         "ceo_progress_calc prevents autopilot downgrade when explicitly opted in and stagnation breaker tripped")

  # 18. Strict weight validation rejects non-1.0 objective weights + Markdown output renders cleanly (paused default)
  state_bad_w = Marshal.load(Marshal.dump(state_cruise))
  state_bad_w[:objectives][0][:weight] = 0.7
  _obw, ebw, cbw, _ = run_ceo_calc(state_bad_w, tmp, "bad_w.json", ["--strict", "--format", "json"])
  assert(cbw != 0 && ebw.include?("weights sum to"),
         "ceo_progress_calc --strict rejects objective weights not summing to 1.0")

  o_md, _, c_md, _ = run_ceo_calc(
    state_sprint_z2o, tmp, "md.json",
    ["--as-of", "2026-12-15T12:00:00+08:00", "--strict", "--format", "markdown"]
  )
  assert(c_md == 0 && o_md.include?("后台自主推进已关闭") && o_md.include?("weighted_completion_rate") &&
         o_md.include?("停滞熔断告警") && o_md.include?("7/7 PASS"),
         "ceo_progress_calc renders paused-by-default Markdown progress, KR & stagnation alert tables")
  assert(z2o_sum["goals_ready"] == true && z2o_sum["goal_status"] == "active" &&
         z2o_sum["needs_goal_inquiry"] == false && z2o_sum["recommended_action"] == "paused_no_proactive_action",
         "ceo_progress_calc reports goals_ready=true, active & paused_no_proactive_action by default")

  # 18b. Missing state file -> structured missing_state_file, default proactive=false suppresses auto-inquiry (no crash, no fake 0%, no file created on --write-back)
  missing_path = File.join(tmp, "nonexistent-weekly-state.json")
  missing_cfg_env = { "MAIN_CONTROL_PROACTIVE_CONFIG" => File.join(tmp, "nonexistent-proactive.json") }
  o_miss, _e_miss, c_miss = Open3.capture3(
    missing_cfg_env,
    "python3", CEO_CALC_SCRIPT, "--state", missing_path,
    "--as-of", "2026-12-14T15:00:00+08:00", "--strict", "--write-back", "--format", "json"
  )
  miss_sum = JSON.parse(o_miss)
  o_miss_md, _, c_miss_md = Open3.capture3(
    missing_cfg_env,
    "python3", CEO_CALC_SCRIPT, "--state", missing_path,
    "--as-of", "2026-12-14T15:00:00+08:00", "--strict", "--format", "markdown"
  )
  assert(c_miss == 0 && miss_sum["goals_ready"] == false && miss_sum["goal_status"] == "missing_state_file" &&
         miss_sum["needs_goal_inquiry"] == true && miss_sum["should_proactively_ask_goals"] == false &&
         miss_sum["should_proactively_wake"] == false && miss_sum["proactive_enabled"] == false &&
         miss_sum["recommended_cadence"] == "paused" && miss_sum["recommended_cadence_tier"] == "paused" &&
         miss_sum["recommended_action"] == "paused_no_proactive_action" &&
         miss_sum["weighted_completion_rate"].nil? &&
         miss_sum["current_iso_week"] == "2026-W51" && !File.exist?(missing_path) &&
         c_miss_md == 0 && o_miss_md.include?("后台自主推进已关闭") && o_miss_md.include?("missing_state_file"),
         "ceo_progress_calc handles missing state file with paused fail-closed default (no crash, no silent 0%, no auto-nag)")

  # 18c. Empty objectives / empty goals -> structured empty_goals (paused by default; pending_goals only if explicitly opted in)
  state_empty_obj = Marshal.load(Marshal.dump(state_cruise))
  state_empty_obj[:objectives] = []
  o_emp, _, c_emp, _ = run_ceo_calc(
    state_empty_obj, tmp, "empty_obj.json",
    ["--as-of", "2026-12-18T12:00:00+08:00", "--strict", "--format", "json"]
  )
  emp_sum = JSON.parse(o_emp)
  state_empty_goals = {
    schema_version: "1.0", project: "demo-empty-goals", week_id: "2026-W51",
    start_date: "2026-12-14", end_date: "2026-12-20", timezone: "+08:00", goals: []
  }
  o_eg, _, c_eg, _ = run_ceo_calc(
    state_empty_goals, tmp, "empty_goals.json",
    ["--as-of", "2026-12-18T12:00:00+08:00", "--strict", "--format", "json"]
  )
  eg_sum = JSON.parse(o_eg)
  assert(c_emp == 0 && emp_sum["goals_ready"] == false && emp_sum["goal_status"] == "empty_goals" &&
         emp_sum["needs_goal_inquiry"] == true && emp_sum["should_proactively_ask_goals"] == false &&
         emp_sum["weighted_completion_rate"].nil? && emp_sum["recommended_cadence"] == "paused" &&
         c_eg == 0 && eg_sum["goal_status"] == "empty_goals" && eg_sum["should_proactively_ask_goals"] == false,
         "ceo_progress_calc flags empty objectives/goals truthfully while suppressing auto-inquiry by default")

  # 18d. Stale week (as_of past end_date AND explicit --expected-week ahead of week_id)
  o_stale_date, _, c_sd, _ = run_ceo_calc(
    state_sprint_z2o, tmp, "stale_date.json",
    ["--as-of", "2026-12-21T10:30:00+08:00", "--strict", "--format", "json"]
  )
  sd_sum = JSON.parse(o_stale_date)
  o_stale_md, _, c_smd, _ = run_ceo_calc(
    state_sprint_z2o, tmp, "stale_date_md.json",
    ["--as-of", "2026-12-21T10:30:00+08:00", "--strict", "--format", "markdown"]
  )
  o_stale_exp, _, c_se, _ = run_ceo_calc(
    state_sprint_z2o, tmp, "stale_exp.json",
    ["--as-of", "2026-12-18T12:00:00+08:00", "--expected-week", "W52", "--strict", "--format", "json"]
  )
  se_sum = JSON.parse(o_stale_exp)
  assert(c_sd == 0 && sd_sum["goals_ready"] == false && sd_sum["goal_status"] == "stale_week" &&
         sd_sum["needs_goal_inquiry"] == true && sd_sum["should_proactively_ask_goals"] == false &&
         sd_sum["recommended_cadence"] == "paused" &&
         sd_sum["current_iso_week"] == "2026-W52" && sd_sum["weighted_completion_rate"] == 60.0 &&
         c_smd == 0 && o_stale_md.include?("stale_week") && o_stale_md.include?("60.00%") &&
         c_se == 0 && se_sum["goal_status"] == "stale_week" && se_sum["should_proactively_ask_goals"] == false,
         "ceo_progress_calc detects stale_week (past end_date or --expected-week ahead) while preserving historical rate & paused default")

  # 18e. Unconfirmed draft goals -> unconfirmed_goals (paused by default)
  state_unconf = Marshal.load(Marshal.dump(state_cruise))
  state_unconf[:goals_confirmed] = false
  o_uc, _, c_uc, _ = run_ceo_calc(
    state_unconf, tmp, "unconf.json",
    ["--as-of", "2026-12-18T12:00:00+08:00", "--strict", "--format", "json"]
  )
  uc_sum = JSON.parse(o_uc)
  state_pending = Marshal.load(Marshal.dump(state_cruise))
  state_pending[:goal_status] = "pending_confirmation"
  o_pend, _, c_pend, _ = run_ceo_calc(
    state_pending, tmp, "pending.json",
    ["--as-of", "2026-12-18T12:00:00+08:00", "--strict", "--format", "json"]
  )
  pend_sum = JSON.parse(o_pend)
  assert(c_uc == 0 && uc_sum["goals_ready"] == false && uc_sum["goal_status"] == "unconfirmed_goals" &&
         uc_sum["needs_goal_inquiry"] == true && uc_sum["should_proactively_ask_goals"] == false &&
         c_pend == 0 && pend_sum["goal_status"] == "unconfirmed_goals" && pend_sum["should_proactively_ask_goals"] == false,
         "ceo_progress_calc flags unconfirmed_goals while keeping proactive inquiry suppressed by default")

  # 18f. Negative boundary: malformed JSON still returns non-zero exit code
  bad_json_path = File.join(tmp, "corrupt.json")
  File.write(bad_json_path, "{broken json")
  _ob, eb, cb = Open3.capture3("python3", CEO_CALC_SCRIPT, "--state", bad_json_path, "--format", "json")
  assert(cb != 0 && eb.include?("Failed to evaluate"),
         "ceo_progress_calc still returns non-zero error on malformed JSON file")

  # --- Global & Per-Project Proactive Switch (`~/.t3/project-proactive-controls.json`) Tests ---

  proactive_cfg = File.join(tmp, "project-proactive-controls.json")
  real_proj_root = File.realpath(proj_dir)
  symlink_proj_root = File.join(tmp, "demo-project-symlink")
  File.symlink(real_proj_root, symlink_proj_root)
  nested_ceo_dir = File.join(real_proj_root, "ops", "ceo")
  FileUtils.mkdir_p(nested_ceo_dir)
  nested_state_path = File.join(nested_ceo_dir, "weekly-state.json")
  File.write(nested_state_path, JSON.pretty_generate(state_sprint_z2o))

  # 18g. Missing proactive controls file -> fail-closed default proactive_enabled=false (source=default, paused)
  missing_proactive_cfg = File.join(tmp, "missing-proactive-controls.json")
  o_pd, _, c_pd = Open3.capture3(
    { "MAIN_CONTROL_PROACTIVE_CONFIG" => missing_proactive_cfg },
    "python3", CEO_CALC_SCRIPT, "--state", nested_state_path,
    "--as-of", "2026-12-15T12:00:00+08:00", "--strict", "--format", "json"
  )
  pd_sum = JSON.parse(o_pd)
  assert(c_pd == 0 && pd_sum["proactive_enabled"] == false && pd_sum["default_proactive_enabled"] == false &&
         pd_sum["proactive_source"] == "default" &&
         pd_sum["should_proactively_wake"] == false && pd_sum["should_proactively_ask_goals"] == false &&
         pd_sum["project_root"] == real_proj_root &&
         pd_sum["recommended_cadence"] == "paused" && pd_sum["recommended_cadence_tier"] == "paused" &&
         pd_sum["weighted_completion_rate"] == 60.0,
         "ceo_progress_calc defaults to proactive_enabled=false (paused) & auto-derives project_root when config missing")

  # 18h. Top-level default_proactive_enabled=false & explicit per-project false (symlink + trailing slash normalized)
  File.write(proactive_cfg, JSON.pretty_generate(
    version: 1,
    default_proactive_enabled: false,
    updated_at: "2026-12-17T11:55:00+08:00",
    projects: {
      "#{real_proj_root}/" => {
        project_name: "演示项目",
        proactive_enabled: false,
        updated_at: "2026-12-17T11:55:00+08:00",
        updated_by: "goals-dashboard"
      }
    }
  ))
  o_off, _, c_off = Open3.capture3(
    { "MAIN_CONTROL_PROACTIVE_CONFIG" => proactive_cfg },
    "python3", CEO_CALC_SCRIPT,
    "--state", File.join(symlink_proj_root, "ops", "ceo", "weekly-state.json"),
    "--as-of", "2026-12-15T12:00:00+08:00", "--strict", "--format", "json"
  )
  off_sum = JSON.parse(o_off)
  o_off_md, _, c_off_md = Open3.capture3(
    { "MAIN_CONTROL_PROACTIVE_CONFIG" => proactive_cfg },
    "python3", CEO_CALC_SCRIPT,
    "--state", nested_state_path,
    "--project-root", "#{symlink_proj_root}/",
    "--as-of", "2026-12-15T12:00:00+08:00", "--strict", "--format", "markdown"
  )
  assert(c_off == 0 && off_sum["proactive_enabled"] == false && off_sum["default_proactive_enabled"] == false &&
         off_sum["proactive_source"] == "explicit" &&
         off_sum["recommended_cadence"] == "paused" && off_sum["recommended_cadence_tier"] == "paused" &&
         off_sum["should_proactively_wake"] == false && off_sum["should_proactively_ask_goals"] == false &&
         off_sum["recommended_action"] == "paused_no_proactive_action" &&
         off_sum["weighted_completion_rate"] == 60.0 && off_sum["goal_status"] == "active" &&
         c_off_md == 0 && o_off_md.include?("后台自主推进已关闭") && o_off_md.include?("60.00%"),
         "ceo_progress_calc respects top-level default_proactive_enabled=false & explicit false (symlink/slash normalized): paused, truthful rate")

  # 18i. Unregistered project under default_proactive_enabled=false + missing weekly-state.json -> paused & suppresses inquiry
  absent_proj = File.join(tmp, "paused-no-goals-proj")
  FileUtils.mkdir_p(absent_proj)
  File.write(proactive_cfg, JSON.pretty_generate(
    version: 1,
    default_proactive_enabled: false,
    updated_at: "2026-12-17T11:56:00+08:00",
    projects: {
      real_proj_root => {
        project_name: "演示项目",
        proactive_enabled: true,
        updated_at: "2026-12-17T11:56:00+08:00",
        updated_by: "goals-dashboard"
      }
    }
  ))
  o_off_mg, _, c_off_mg = Open3.capture3(
    "python3", CEO_CALC_SCRIPT,
    "--state", File.join(absent_proj, "ops", "ceo", "weekly-state.json"),
    "--proactive-config", proactive_cfg,
    "--as-of", "2026-12-15T12:00:00+08:00", "--strict", "--format", "json"
  )
  off_mg_sum = JSON.parse(o_off_mg)
  assert(c_off_mg == 0 && off_mg_sum["goal_status"] == "missing_state_file" &&
         off_mg_sum["proactive_enabled"] == false && off_mg_sum["proactive_source"] == "default" &&
         off_mg_sum["recommended_cadence"] == "paused" && off_mg_sum["recommended_cadence_tier"] == "paused" &&
         off_mg_sum["should_proactively_wake"] == false && off_mg_sum["should_proactively_ask_goals"] == false,
         "ceo_progress_calc keeps unregistered project paused under default_proactive_enabled=false while preserving missing_state_file")

  # 18j. Explicit per-project opt-in (proactive_enabled=true) -> overrides default=false with proactive_source=explicit
  o_on, _, c_on = Open3.capture3(
    "python3", CEO_CALC_SCRIPT,
    "--state", nested_state_path,
    "--proactive-config", proactive_cfg,
    "--as-of", "2026-12-15T12:00:00+08:00", "--strict", "--format", "json"
  )
  on_sum = JSON.parse(o_on)
  assert(c_on == 0 && on_sum["proactive_enabled"] == true && on_sum["proactive_source"] == "explicit" &&
         on_sum["should_proactively_wake"] == true &&
         on_sum["recommended_cadence"] == "sprint" && on_sum["recommended_cadence_tier"] == "sprint",
         "ceo_progress_calc supports explicit per-project opt-in override when proactive_enabled=true")

  # 18k. Corrupted proactive controls JSON -> fail-closed safe degradation to proactive_enabled=false (paused) + explicit warning (no crash)
  corrupt_proactive_cfg = File.join(tmp, "corrupt-proactive-controls.json")
  File.write(corrupt_proactive_cfg, "{not valid json")
  o_cor, _, c_cor = Open3.capture3(
    "python3", CEO_CALC_SCRIPT,
    "--state", nested_state_path,
    "--proactive-config", corrupt_proactive_cfg,
    "--as-of", "2026-12-15T12:00:00+08:00", "--strict", "--format", "json"
  )
  cor_sum = JSON.parse(o_cor)
  assert(c_cor == 0 && cor_sum["proactive_enabled"] == false && cor_sum["proactive_source"] == "default" &&
         cor_sum["recommended_cadence"] == "paused" && cor_sum["should_proactively_wake"] == false &&
         cor_sum["warnings"].any? { |w| w.include?("Proactive controls config") && w.include?("safely degrading") && w.include?("proactive_enabled=false") },
         "ceo_progress_calc fail-closed degrades to proactive_enabled=false (paused) with explicit warning on corrupted JSON")
end

assert(system("python3", File.join(REPO_ROOT, "scripts/test_publication.py")), "Isolated maintainer publication, retries and redaction")
assert(system("python3", File.join(REPO_ROOT, "scripts/test_reporting.py")), "Evidence and decision examples")
assert(system("python3", File.join(REPO_ROOT, "scripts/test_speed.py")), "Delegation speed and evidence")
assert(system("python3", File.join(REPO_ROOT, "scripts/test_controller.py")), "Controller tool scope and model routing")
assert(system("python3", File.join(REPO_ROOT, "scripts/test_routing.py")), "Receipt channels, pending results and native recovery")
assert(system("python3", File.join(REPO_ROOT, "scripts/test_handoff.py")), "Dispatch proof, fast follow-up and correction")
assert(system("python3", File.join(REPO_ROOT, "scripts/test_nullable_main.py")), "Nullable Desktop controller provenance and creation checks")
assert(system("python3", File.join(REPO_ROOT, "scripts/test_continuity.py")), "Goal continuity and visible delivery")
assert(system("python3", File.join(REPO_ROOT, "scripts/test_staffing.py")), "Project work attribution and conflict guards")
assert(system("python3", File.join(REPO_ROOT, "scripts/test_unsent.py")), "Pre-claim continuity and guarded recovery")
assert(system("python3", File.join(REPO_ROOT, "scripts/test_app_server.py")), "Local project transport, creation evidence and deduplication")
assert(system("python3", File.join(REPO_ROOT, "scripts/test_grant.py")), "Standing consent isolation and revocation")
assert(system("python3", File.join(REPO_ROOT, "scripts/test_codex.py")), "Codex passive upgrades and shared project handoff")
# 19. Rule consistency, anti-Plan->Execute, one-step auto-bind & RSI module checks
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
  bad_old_rule = txt.include?("只有用户明确说「绑吧」才跑") ||
                 txt.include?("用户一句「好/可以/绑吧」→ 立刻跑") ||
                 txt.include?("在同一条回复里问一句「是否要把本项目绑定为主控会话？」")
  assert(has_plan_gate && has_auto_bind && !bad_old_rule,
         "Rule consistency verified for #{path.sub(REPO_ROOT + '/', '')}")
end

# 20. Claude main-thread orchestration + on-demand progress tooling in dsh/SKILL.md + references
dsh_skill_txt = File.read(File.join(REPO_ROOT, "dsh/SKILL.md"), encoding: Encoding::UTF_8)
rsi_ref_txt = File.read(File.join(REPO_ROOT, "dsh/references/executive-ceo-rsi.md"), encoding: Encoding::UTF_8)
tpl_ref_txt = File.read(File.join(REPO_ROOT, "dsh/references/ceo-ledger-templates.md"), encoding: Encoding::UTF_8)
assert(dsh_skill_txt.include?("Claude 主线程") &&
       dsh_skill_txt.include?("list_scheduled_tasks") &&
       dsh_skill_txt.include?("ceo_progress_calc.py") &&
       dsh_skill_txt.include?("ops/ceo/truth-board.md") &&
       dsh_skill_txt.include?("egress-reply"),
       "dsh/SKILL.md focuses on Claude main-thread orchestration while preserving on-demand tooling & baselines")
assert(rsi_ref_txt.include?("Measure") && rsi_ref_txt.include?("Diagnose") &&
       rsi_ref_txt.include?("Mutate") && rsi_ref_txt.include?("Codify") &&
       tpl_ref_txt.include?("ops/ceo/truth-board.md") &&
       tpl_ref_txt.include?("weekly-state.json") && tpl_ref_txt.include?("self-evolution-log.md"),
       "dsh/references/ contains on-demand 4-step review reference & truth-board/ledger templates")

# 20b. On-demand missing-goal draft rule (only when boss asks to review/set goals, NEVER background auto-nag)
[
  "dsh/SKILL.md",
  "dsh/references/executive-ceo-rsi.md",
  "dsh/references/ceo-ledger-templates.md",
  "dsh-anywhere/SKILL.md",
  "claude-code/SKILL.md",
  "README.md"
].each do |rel|
  txt = File.read(File.join(REPO_ROOT, rel), encoding: Encoding::UTF_8)
  has_on_demand_goal_rule = txt.include?("尚未设定") && txt.include?("建议草案") &&
                            (txt.include?("老板主动") || txt.include?("老板在当前消息")) &&
                            (txt.include?("自动催问") || txt.include?("绝不主动催问"))
  assert(has_on_demand_goal_rule, "On-demand goal-draft rule (zero background auto-nag) verified in #{rel}")
end

# 20c. Core Executive CEO Doctrine consistency (owner sets goal, CEO owns all execution)
[
  "dsh/SKILL.md",
  "dsh/references/executive-ceo-rsi.md",
  "dsh-anywhere/SKILL.md",
  "claude-code/SKILL.md",
  "README.md",
  "t3-code/GLOBAL_AGENTS.template.md",
  "t3-code/PROJECT_AGENTS_GATE.template.md",
  "t3-code/OPENING_PROMPT.template.md"
].each do |rel|
  txt = File.read(File.join(REPO_ROOT, rel), encoding: Encoding::UTF_8)
  has_core_doctrine = txt.include?("随时复盘") && txt.include?("灵活变通") &&
                      (txt.include?("果断凌厉") || txt.include?("decisively")) &&
                      (txt.include?("全权定夺") || txt.include?("owns 100% of execution"))
  assert(has_core_doctrine, "Core Executive CEO doctrine verified in #{rel}")
end

# 20d. Background proactive propulsion permanently disabled & ban on propulsion cron creation
[
  "dsh/SKILL.md",
  "dsh/references/executive-ceo-rsi.md",
  "dsh/references/ceo-ledger-templates.md",
  "dsh-anywhere/SKILL.md",
  "claude-code/SKILL.md",
  "t3-code/PROJECT_AGENTS_GATE.template.md",
  "t3-code/OPENING_PROMPT.template.md",
  "README.md",
  "AGENTS.md"
].each do |rel|
  txt = File.read(File.join(REPO_ROOT, rel), encoding: Encoding::UTF_8)
  has_proactive_disabled = txt.include?("后台自主推进") &&
                           (txt.include?("严禁擅自") || txt.include?("严禁")) &&
                           txt.include?("定时任务") &&
                           txt.include?("主控响应用户请求或已授权的委托回执")
  no_active_propulsion = !txt.include?("双轮持续自推进") &&
                         !txt.include?("双轮静默自推进") &&
                         !txt.include?("真·持续静默自推进") &&
                         !txt.include?("goal_propulsion") &&
                         !txt.include?("每周自动汇报总进度") &&
                         !txt.include?("ceo_wakeup_tasks")
  assert(has_proactive_disabled && no_active_propulsion,
         "Background proactive propulsion disabled & propulsion-cron ban verified in #{rel}")
end

global_tpl_pre = File.read(File.join(REPO_ROOT, "t3-code/GLOBAL_AGENTS.template.md"), encoding: Encoding::UTF_8)
assert(global_tpl_pre.include?("Background Proactive Propulsion Permanently Disabled") &&
       global_tpl_pre.include?("NEVER auto-create propulsion") &&
       global_tpl_pre.include?("Operate only on user requests or authorized task receipts") &&
       !global_tpl_pre.include?("schedule_task cadence management"),
       "Background proactive propulsion disabled & propulsion-cron ban aligned in t3-code/GLOBAL_AGENTS.template.md")

[
  "dsh/SKILL.md",
  "dsh/references/executive-ceo-rsi.md",
  "dsh/references/ceo-ledger-templates.md",
  "claude-code/SKILL.md",
  "README.md"
].each do |rel|
  txt = File.read(File.join(REPO_ROOT, rel), encoding: Encoding::UTF_8)
  has_default_false_ref = txt.include?("project-proactive-controls.json") &&
                          txt.include?("default_proactive_enabled") &&
                          txt.include?("recommended_cadence")
  assert(has_default_false_ref, "Default proactive_enabled=false / default_proactive_enabled / recommended_cadence contract verified in #{rel}")
end

# 20e. Identity-driven framing, ultra-lean SKILL.md (< 120 lines) & cross-module relay/deliverables contracts
[
  "dsh/SKILL.md",
  "dsh/references/executive-ceo-rsi.md",
  "dsh-anywhere/SKILL.md",
  "claude-code/SKILL.md",
  "README.md"
].each do |rel|
  txt = File.read(File.join(REPO_ROOT, rel), encoding: Encoding::UTF_8)
  has_ceo_identity = txt.include?("执行 CEO") && txt.include?("老板") &&
                     (txt.include?("独立判断") || txt.include?("独立思考")) &&
                     (txt.include?("不背死板模板") || txt.include?("不搞死板话术模板") || txt.include?("不是把 CEO 变成复读机") || txt.include?("而非死板模板"))
  assert(has_ceo_identity, "Identity-driven Executive CEO framing (principles over rigid templates) verified in #{rel}")
end

dsh_lines = dsh_skill_txt.lines.length
has_micromanage = dsh_skill_txt.include?("压缩至 3 行以内") ||
                  dsh_skill_txt.include?("严控 3 行以内") ||
                  dsh_skill_txt.include?("第 1 行：")
assert(dsh_lines < 120 && !has_micromanage,
       "dsh/SKILL.md stays ultra-lean & purified (#{dsh_lines} lines < 120, no rigid line-count micromanagement)")

[
  "dsh/SKILL.md",
  "dsh/references/executive-ceo-rsi.md",
  "dsh/references/ceo-ledger-templates.md",
  "dsh-anywhere/SKILL.md",
  "claude-code/SKILL.md",
  "README.md"
].each do |rel|
  txt = File.read(File.join(REPO_ROOT, rel), encoding: Encoding::UTF_8)
  has_relay_contract = txt.include?("普通交付留原会话") && txt.include?("验真后主动通知一次") && txt.include?("[接力回执：relay]")
  assert(has_relay_contract, "Internal silence vs final notification and explicit [接力回执：relay] contract verified in #{rel}")
end
[
  "dsh/SKILL.md",
  "dsh/references/executive-ceo-rsi.md",
  "claude-code/SKILL.md",
  "README.md"
].each do |rel|
  txt = File.read(File.join(REPO_ROOT, rel), encoding: Encoding::UTF_8)
  assert(txt.include?("recent-deliverables.json"),
         "Cross-module recent-deliverables.json contract referenced in #{rel}")
end

# 20f. Act-first autonomous decision rule & strict escalation gate
[
  "dsh/SKILL.md",
  "dsh/references/executive-ceo-rsi.md",
  "dsh-anywhere/SKILL.md",
  "claude-code/SKILL.md",
  "README.md"
].each do |rel|
  txt = File.read(File.join(REPO_ROOT, rel), encoding: Encoding::UTF_8)
  has_act_first = txt.include?("先干再报") &&
                  (txt.include?("严禁讨授权式反问") || txt.include?("讨授权式反问")) &&
                  txt.include?("硬卡死") && txt.include?("已决策并开跑") &&
                  (txt.include?("客观缺少必须由老板提供的信息") || txt.include?("客观缺必须由老板提供的信息"))
  assert(has_act_first, "Act-first autonomous decision & strict escalation rule verified in #{rel}")
end

# 20g. Background blocked escalation & dual-entry direct link handoff (zero goal_propulsion)
[
  "dsh/SKILL.md",
  "dsh/references/executive-ceo-rsi.md",
  "dsh/references/ceo-ledger-templates.md",
  "dsh-anywhere/SKILL.md",
  "claude-code/SKILL.md",
  "README.md"
].each do |rel|
  txt = File.read(File.join(REPO_ROOT, rel), encoding: Encoding::UTF_8)
  has_blocked_handoff = txt.include?("【阻塞上报｜需主控介入】") &&
                        txt.include?("[BLOCKED_NEED_CEO]") &&
                        txt.include?("直达链接") &&
                        !txt.include?("goal_propulsion")
  assert(has_blocked_handoff, "Blocked escalation & dual-entry direct link verified (zero goal_propulsion) in #{rel}")
end

# 20h. Default full autonomy (incl. web/browser ops), danger-only escalation & CEO shield
[
  "dsh/SKILL.md",
  "dsh/references/executive-ceo-rsi.md",
  "dsh-anywhere/SKILL.md",
  "claude-code/SKILL.md",
  "README.md"
].each do |rel|
  txt = File.read(File.join(REPO_ROOT, rel), encoding: Encoding::UTF_8)
  has_full_autonomy = txt.include?("操作网页") &&
                      txt.include?("要花钱") &&
                      txt.include?("重大决策") &&
                      txt.include?("当场自主放行") &&
                      (txt.include?("绝不转抛") || txt.include?("不转抛"))
  assert(has_full_autonomy, "Default full autonomy (incl. web ops), danger-only gate & CEO shield verified in #{rel}")
end

[
  "dsh/references/ceo-ledger-templates.md",
  "t3-code/GLOBAL_AGENTS.template.md",
  "t3-code/OPENING_PROMPT.template.md"
].each do |rel|
  txt = File.read(File.join(REPO_ROOT, rel), encoding: Encoding::UTF_8)
  has_autonomy_ref = (txt.include?("操作网页") || txt.include?("web pages/browsers")) &&
                     (txt.include?("要花钱") || txt.include?("spending real money")) &&
                     (txt.include?("重大决策") || txt.include?("major strategic decisions"))
  assert(has_autonomy_ref, "Full autonomy & danger-only escalation aligned in #{rel}")
end

[
  "dsh/SKILL.md",
  "dsh/references/executive-ceo-rsi.md",
  "dsh/references/ceo-ledger-templates.md",
  "dsh-anywhere/SKILL.md",
  "claude-code/SKILL.md",
  "README.md",
  "t3-code/GLOBAL_AGENTS.template.md",
  "t3-code/OPENING_PROMPT.template.md"
].each do |rel|
  txt = File.read(File.join(REPO_ROOT, rel), encoding: Encoding::UTF_8)
  no_blanket_gate = !txt.include?("不发布、不推送、不碰生产")
  assert(no_blanket_gate, "No residual blanket conservative gate ('不发布、不推送、不碰生产') in #{rel}")
end

# 20i. CEO Brain (open-eyed real data review, goal/result-oriented) & seamless dual-entry
[
  "dsh/SKILL.md",
  "dsh/references/executive-ceo-rsi.md",
  "dsh/references/ceo-ledger-templates.md",
  "dsh-anywhere/SKILL.md",
  "claude-code/SKILL.md",
  "README.md",
  "AGENTS.md",
  "t3-code/PROJECT_AGENTS_GATE.template.md",
  "t3-code/OPENING_PROMPT.template.md"
].each do |rel|
  txt = File.read(File.join(REPO_ROOT, rel), encoding: Encoding::UTF_8)
  has_ceo_brain = txt.include?("自己的大脑") &&
                  txt.include?("以目标为导向") &&
                  txt.include?("以结果为导向") &&
                  txt.include?("t3_thread_read") &&
                  %w[主控只派活 业务首步 验收执行 不递归派单].all? { |term| txt.include?(term) }
  has_dual_entry = (txt.include?("强交互") || txt.include?("强人机交互")) &&
                   txt.include?("税务") &&
                   txt.include?("不当笨拙传话筒") &&
                   txt.include?("直达链接")
  assert(has_ceo_brain && has_dual_entry,
         "CEO Brain (open-eyed data/result review) & dual-entry direct-chat fusion verified in #{rel}")
end

global_tpl_txt = File.read(File.join(REPO_ROOT, "t3-code/GLOBAL_AGENTS.template.md"), encoding: Encoding::UTF_8)
assert(global_tpl_txt.include?("own brain") &&
       global_tpl_txt.include?("t3_thread_read") &&
       global_tpl_txt.include?("read-only") &&
       global_tpl_txt.include?("dual-entry") &&
       global_tpl_txt.include?("税务") &&
       global_tpl_txt.include?("telephone game"),
       "CEO Brain & dual-entry direct-chat fusion aligned in t3-code/GLOBAL_AGENTS.template.md")

[
  "dsh/SKILL.md",
  "dsh/references/executive-ceo-rsi.md",
  "dsh/references/ceo-ledger-templates.md",
  "dsh-anywhere/SKILL.md",
  "claude-code/SKILL.md",
  "README.md",
  "AGENTS.md",
  "t3-code/GLOBAL_AGENTS.template.md",
  "t3-code/PROJECT_AGENTS_GATE.template.md",
  "t3-code/OPENING_PROMPT.template.md"
].each do |rel|
  txt = File.read(File.join(REPO_ROOT, rel), encoding: Encoding::UTF_8)
  no_blind_router_dogma = !txt.include?("不看子 Agent") &&
                          !txt.include?("老板不看子会话") &&
                          !txt.include?("绝不 t3_thread_wait 轮询或替容器验收") &&
                          !txt.include?("不替容器验收动手") &&
                          !txt.include?("账本读写、代码修改与线上巡检一律派发") &&
                          !txt.include?("严禁亲自查源码、改账本或跑脚本")
  assert(no_blind_router_dogma, "No residual blind-router or rigid no-subthread-read dogma in #{rel}")
end

# 20j. Anthropic official main-thread orchestration benchmark & universal pattern absorption
bench_path = File.join(REPO_ROOT, "docs/reports/2026-12-15-anthropic-main-thread-orchestration-benchmark.md")
assert(File.exist?(bench_path), "Anthropic main-thread orchestration benchmark report exists")
if File.exist?(bench_path)
  bench_txt = File.read(bench_path, encoding: Encoding::UTF_8)
  has_anthropic_pillars = bench_txt.include?("Delegate Mode") &&
                          bench_txt.include?("Shared Task List") &&
                          bench_txt.include?("TeammateIdle") &&
                          bench_txt.include?("TaskCompleted") &&
                          bench_txt.include?("Coordinator Mode") &&
                          bench_txt.include?("Mandatory Synthesis") &&
                          bench_txt.include?("Claude Projects") &&
                          bench_txt.include?("MEMORY.md") &&
                          bench_txt.include?("Memory-Before-Truncation") &&
                          bench_txt.include?("Orchestrator-Workers")
  assert(has_anthropic_pillars, "Benchmark report covers Agent Teams, Coordinator Mode, Claude Projects & Anthropic engineering blogs")
end

[
  "dsh/SKILL.md",
  "dsh/references/executive-ceo-rsi.md",
  "dsh-anywhere/SKILL.md",
  "claude-code/SKILL.md",
  "README.md"
].each do |rel|
  txt = File.read(File.join(REPO_ROOT, rel), encoding: Encoding::UTF_8)
  has_anthropic_primitives = txt.include?("反懒惰转发") &&
                             txt.include?("自包含") &&
                             (txt.include?("独立新鲜视角验真") || txt.include?("独立验真")) &&
                             txt.include?("清上下文") &&
                             txt.include?("Fresh") &&
                             txt.include?("共享") &&
                             txt.include?("落盘")
  assert(has_anthropic_primitives, "Anthropic orchestration primitives (no lazy forwarding, fresh-eyes verify, Continue vs Fresh, shared truth) verified in #{rel}")
end

[
  "dsh/SKILL.md",
  "dsh/references/executive-ceo-rsi.md",
  "dsh/references/ceo-ledger-templates.md",
  "dsh-anywhere/SKILL.md",
  "claude-code/SKILL.md",
  "README.md",
  "docs/reports/2026-12-15-anthropic-main-thread-orchestration-benchmark.md"
].each do |rel|
  txt = File.read(File.join(REPO_ROOT, rel), encoding: Encoding::UTF_8)
  no_vertical_leak = !txt.include?("小红书") && !txt.include?("抖音") && !txt.include?("视频号") && !txt.include?("短视频")
  assert(no_vertical_leak, "Zero business-vertical leakage (小红书/抖音/视频号/短视频) in universal doc #{rel}")
end

# 20k. Dayan 4.0 naming (🧭 <项目名>｜大衍4 + legacy compat), one-page truth-board & Output/Outcome separation
[
  "dsh/SKILL.md",
  "dsh/references/executive-ceo-rsi.md",
  "dsh-anywhere/SKILL.md",
  "README.md",
  "AGENTS.md",
  "t3-code/GLOBAL_AGENTS.template.md",
  "t3-code/PROJECT_AGENTS_GATE.template.md",
  "t3-code/OPENING_PROMPT.template.md"
].each do |rel|
  txt = File.read(File.join(REPO_ROOT, rel), encoding: Encoding::UTF_8)
  has_v4_title = txt.include?("🧭") && txt.include?("｜大衍#{DAYAN_VERSION}")
  assert(has_v4_title, "Dayan #{DAYAN_VERSION} canonical title verified in #{rel}")
end

[
  "dsh/SKILL.md",
  "dsh/references/executive-ceo-rsi.md",
  "dsh/references/ceo-ledger-templates.md",
  "dsh-anywhere/SKILL.md",
  "claude-code/SKILL.md",
  "README.md",
  "AGENTS.md"
].each do |rel|
  txt = File.read(File.join(REPO_ROOT, rel), encoding: Encoding::UTF_8)
  has_truth_board = txt.include?("ops/ceo/truth-board.md") &&
                    txt.include?("Output") &&
                    txt.include?("Outcome") &&
                    (txt.include?("Fresh Eyes") || txt.include?("独立验真"))
  assert(has_truth_board, "One-page shared truth-board & Output/Outcome hard separation verified in #{rel}")
end

assert(tpl_ref_txt.include?("ops/ceo/truth-board.md") &&
       tpl_ref_txt.include?("本周目标与真实 Outcome 快照") &&
       tpl_ref_txt.include?("在跑 / 阻塞事项与所属业务线") &&
       tpl_ref_txt.include?("已验证有效打法") &&
       tpl_ref_txt.include?("已否决雷区与教训"),
       "ceo-ledger-templates.md provides complete 4-box one-page truth-board template")

# 20l. Antigravity read-boundary fix: explicit non-~/.dsh read paths & sandboxed 5-root entity sync verification
[
  "dsh/SKILL.md",
  "dsh-anywhere/SKILL.md",
  "t3-code/GLOBAL_AGENTS.template.md",
  "t3-code/PROJECT_AGENTS_GATE.template.md",
  "t3-code/OPENING_PROMPT.template.md"
].each do |rel|
  txt = File.read(File.join(REPO_ROOT, rel), encoding: Encoding::UTF_8)
  has_safe_path = txt.include?("~/.gemini/config/skills/dsh-main-control/SKILL.md") &&
                  txt.include?("~/Projects/main-control-skill/dsh/SKILL.md")
  no_stale_dsh_read = !txt.include?("~/.dsh/skills/dsh-main-control/SKILL.md")
  assert(has_safe_path && no_stale_dsh_read,
         "Safe non-~/.dsh read_file path guidance verified in #{rel}")
end

# Real events release idle turns. Business schedules require separate evidence.
%w[dsh/SKILL.md dsh-anywhere/SKILL.md dsh/references/executive-ceo-rsi.md
   dsh/references/ceo-ledger-templates.md dsh/references/ceo-task-board.md
   claude-code/SKILL.md claude-code/MAIN_CONTROL.template.md t3-code/GLOBAL_AGENTS.template.md
   t3-code/PROJECT_AGENTS_GATE.template.md t3-code/OPENING_PROMPT.template.md
   README.md AGENTS.md codex-dayan/SKILL.md].each do |rel|
  text = File.read(File.join(REPO_ROOT, rel), encoding: Encoding::UTF_8)
  assert(%w[无独立工作即结束本轮 真实回执 独立业务定时 查重 时区 下次时间 启用状态 代理代等 只认领一次 有界前台].all? { |word| text.include?(word) },
         "Event release and verified scheduling boundary in #{rel}")
end
%w[AGENTS.fragment.md EXECUTION.md].each do |rel|
  text = File.read(File.join(REPO_ROOT, "codex-dayan", rel), encoding: Encoding::UTF_8)
  assert(%w[无独立工作即结束本轮 真实回执 独立 持续模式].all? { |word| text.include?(word) },
         "No idle keepalive in Codex entry #{rel}")
end

# 20m. Release immediately, including for conditional handoffs.
%w[dsh/SKILL.md dsh-anywhere/SKILL.md dsh/references/executive-ceo-rsi.md
   dsh/references/ceo-ledger-templates.md dsh/references/ceo-task-board.md
   claude-code/SKILL.md README.md AGENTS.md codex-dayan/SKILL.md].each do |rel|
  txt = File.read(File.join(REPO_ROOT, rel), encoding: Encoding::UTF_8)
  terms = %w[独立并行分项分会话 只报状态和链接 同批合并 仅明确委托汇报 不主动派返工 当轮实际派发 仅征求意见不派 只凭对应投递回执 只凭业务实证 任务直达链接 任务号 立即结束主控轮次 不等待 执行会话直聊 普通交付留原会话 用户最终目标 责任线 验真后主动通知一次 最小动作 保留约定的后续交付 触发条件 重大阻塞 获授权的异步事件 去重防循环 不能保证离线通知 派发失败]
  missing = terms.reject { |term| txt.include?(term) }
  assert(missing.empty? && !txt.match?(/无需逐单要求|介入后仍通知最终成功|本轮等待|全部必要步骤结束才汇总|续等原生事件/),
         "Immediate release and conditional handoff in #{rel} (missing=#{missing.join(', ')})")
end
adapter = File.read(File.join(REPO_ROOT, "codex-dayan/SKILL.md"))
assert(%w[`wait_threads` threadId turnId 旧轮 重复 中间态 codex://threads/ 代理代等].all? { |term| adapter.include?(term) } && adapter.include?("禁止 `wait_threads`"),
       "Codex prohibits waiting and retains real links and turn correlation")
zero_callback_dsh_txt = File.read(File.join(REPO_ROOT, "dsh/SKILL.md"), encoding: Encoding::UTF_8)
assert(zero_callback_dsh_txt.include?("不得要求内部步骤完成时用 `session_send`") &&
       zero_callback_dsh_txt.include?("【阻塞上报｜需主控介入】") &&
       zero_callback_dsh_txt.include?("不是普通完成回执") &&
       !zero_callback_dsh_txt.include?("主控见到 `review` 就"),
       "dsh/SKILL.md forbids internal progress receipts while keeping blocked escalation distinct & on-demand gate")
zero_callback_board_txt = File.read(File.join(REPO_ROOT, "dsh/references/ceo-task-board.md"), encoding: Encoding::UTF_8)
assert(zero_callback_board_txt.include?("仅当老板明确要求验收时") &&
       !zero_callback_board_txt.include?("每次执行层宣称完成（设为 `review`）都**立即**跑一次"),
       "ceo-task-board reference only runs closure gate on explicit owner acceptance request, never auto-triggered by review/completion")

CANONICAL_SYNC_PAIRS = [
  ["dsh/SKILL.md", "dsh-main-control/SKILL.md"],
  ["dsh/references/executive-ceo-rsi.md", "dsh-main-control/references/executive-ceo-rsi.md"],
  ["dsh/references/ceo-ledger-templates.md", "dsh-main-control/references/ceo-ledger-templates.md"],
  ["dsh/references/project-memory.md", "dsh-main-control/references/project-memory.md"],
  ["dsh/references/ceo-task-board.md", "dsh-main-control/references/ceo-task-board.md"],
  ["dsh/scripts/main_control_role.rb", "dsh-main-control/scripts/main_control_role.rb"],
  ["dsh/scripts/register_main_control.rb", "dsh-main-control/scripts/register_main_control.rb"],
  ["dsh/scripts/worktree_preflight.rb", "dsh-main-control/scripts/worktree_preflight.rb"],
  ["dsh/scripts/ceo_progress_calc.py", "dsh-main-control/scripts/ceo_progress_calc.py"],
  ["dsh/scripts/project_memory.py", "dsh-main-control/scripts/project_memory.py"],
  ["dsh/scripts/ceo_gate.py", "dsh-main-control/scripts/ceo_gate.py"],
  ["dsh/scripts/dsh_session_tail.py", "dsh-main-control/scripts/dsh_session_tail.py"],
  ["dsh-anywhere/SKILL.md", "dsh-main-control-anywhere/SKILL.md"]
].freeze

SYNC_SCRIPT = File.join(REPO_ROOT, "scripts/sync_skills.sh")
Dir.mktmpdir("mcs-sync-sandbox-") do |fake_home|
  fake_dsh = File.join(fake_home, ".dsh")
  fake_dsh_skills = File.join(fake_dsh, "skills")
  FileUtils.mkdir_p(File.join(fake_dsh_skills, "dsh-main-control"))
  FileUtils.mkdir_p(File.join(fake_dsh_skills, "dsh-main-control-anywhere"))
  File.write(File.join(fake_dsh_skills, "dsh-main-control/SKILL.md"), "stale")

  non_dsh_rel_roots = %w[.gemini/config/skills .claude/skills .agents/skills .codex/skills]
  non_dsh_rel_roots.each do |rel_root|
    rdir = File.join(fake_home, rel_root)
    FileUtils.mkdir_p(rdir)
    File.symlink(File.join(fake_dsh_skills, "dsh-main-control"), File.join(rdir, "dsh-main-control"))
    File.symlink(File.join(fake_dsh_skills, "dsh-main-control-anywhere"), File.join(rdir, "dsh-main-control-anywhere"))
  end

  out_pre, _err_pre, code_pre = Open3.capture3({ "HOME" => fake_home }, "bash", SYNC_SCRIPT, "--check")
  assert(code_pre != 0 && out_pre.include?("symlink must be a real directory"),
         "sync_skills.sh --check rejects legacy ~/.dsh symlinks in non-DSH global skill roots")

  out_app, err_app, code_app = Open3.capture3({ "HOME" => fake_home }, "bash", SYNC_SCRIPT, "--apply")
  out_post, err_post, code_post = Open3.capture3({ "HOME" => fake_home }, "bash", SYNC_SCRIPT, "--check")
  assert(code_app == 0 && code_post == 0,
         "sync_skills.sh --apply converts symlinks to real entity copies & passes --check (#{err_app.strip} #{err_post.strip})")

  fake_dsh_real = File.realpath(fake_dsh)
  all_sandbox_ok = non_dsh_rel_roots.all? do |rel_root|
    rdir = File.join(fake_home, rel_root)
    dirs_real = %w[dsh-main-control dsh-main-control-anywhere].all? do |sn|
      p = File.join(rdir, sn)
      File.directory?(p) && !File.symlink?(p)
    end
    files_ok = CANONICAL_SYNC_PAIRS.all? do |src_rel, dst_rel|
      dst = File.join(rdir, dst_rel)
      src = File.join(REPO_ROOT, src_rel)
      rp = File.realpath(dst)
      !File.symlink?(dst) && File.file?(dst) &&
        !rp.start_with?("#{fake_dsh_real}/") && rp != fake_dsh_real &&
        File.binread(dst) == File.binread(src)
    end
    dirs_real && files_ok
  end
  assert(all_sandbox_ok,
         "Sandbox 4 non-DSH skill roots are real non-symlink directories outside ~/.dsh & 100% byte-identical")

  # Drift detection & backup preservation under ~/.dsh/backups/ (skills + ~/.gemini/AGENTS.md)
  gemini_skill = File.join(fake_home, ".gemini/config/skills/dsh-main-control/SKILL.md")
  File.write(gemini_skill, "tampered-drift")
  _od, _ed, code_drift = Open3.capture3({ "HOME" => fake_home }, "bash", SYNC_SCRIPT, "--check")
  _or, _er, code_resync = Open3.capture3({ "HOME" => fake_home }, "bash", SYNC_SCRIPT, "--apply")
  bak_files = Dir.glob(File.join(fake_dsh, "backups/skills-sync-*/gemini-config-skills/dsh-main-control/SKILL.md"))
  assert(code_drift != 0 && code_resync == 0 && !bak_files.empty? &&
         File.binread(gemini_skill) == File.binread(File.join(REPO_ROOT, "dsh/SKILL.md")),
         "sync_skills.sh detects byte drift, archives backup under ~/.dsh/backups/ & restores 100% parity")

  gemini_agents = File.join(fake_home, ".gemini/AGENTS.md")
  expected_global = File.read(File.join(REPO_ROOT, "t3-code/GLOBAL_AGENTS.template.md"), encoding: Encoding::UTF_8).strip
  gemini_txt = File.file?(gemini_agents) ? File.read(gemini_agents, encoding: Encoding::UTF_8) : ""
  assert(File.file?(gemini_agents) && !File.symlink?(gemini_agents) &&
         gemini_txt.include?("<!-- t3-dayan:start -->") && gemini_txt.include?("<!-- t3-dayan:end -->") &&
         gemini_txt.include?(expected_global),
         "sync_skills.sh --apply installs bounded real-file ~/.gemini/AGENTS.md block")

  # Preserve custom user content outside managed markers while restoring block drift & archiving backup
  File.write(gemini_agents, "# User custom rule\n\n<!-- t3-dayan:start -->\nstale\n<!-- t3-dayan:end -->\n\n# Tail note\n")
  _ogd, _egd, code_gd = Open3.capture3({ "HOME" => fake_home }, "bash", SYNC_SCRIPT, "--check")
  _oga, _ega, code_ga = Open3.capture3({ "HOME" => fake_home }, "bash", SYNC_SCRIPT, "--apply")
  _ogc, _egc, code_gc = Open3.capture3({ "HOME" => fake_home }, "bash", SYNC_SCRIPT, "--check")
  restored_gemini = File.read(gemini_agents, encoding: Encoding::UTF_8)
  gemini_baks = Dir.glob(File.join(fake_dsh, "backups/skills-sync-*/gemini-entry/AGENTS.md"))
  assert(code_gd != 0 && code_ga == 0 && code_gc == 0 && !gemini_baks.empty? &&
         restored_gemini.include?("# User custom rule") && restored_gemini.include?("# Tail note") &&
         restored_gemini.include?(expected_global),
         "sync_skills.sh detects ~/.gemini/AGENTS.md drift, backs up, restores managed block & preserves user notes")
end

# 21. Antigravity <skills> byte-budget ranking check (strictly compact frontmatter descriptions, no cadence/proactive wording)
path_prefix = "/Users/demo/.t3/userdata/providers/antigravity/#{'0' * 64}/config/skills"
[
  ["dsh-main-control", File.join(REPO_ROOT, "dsh/SKILL.md")],
  ["dsh-main-control-anywhere", File.join(REPO_ROOT, "dsh-anywhere/SKILL.md")]
].each do |sname, spath|
  txt = File.read(spath, encoding: Encoding::UTF_8)
  m = txt.match(/^---\s*\n(.*?)\n---/m)
  desc = m ? m[1][/description:\s*"?(.*?)"?\s*$/, 1].to_s : ""
  rendered = "- #{sname} (#{path_prefix}/#{sname}/SKILL.md): #{desc}"
  line_bytes = rendered.bytesize
  no_proactive_pitch = !desc.include?("调频") && !desc.include?("主动推进") && !desc.include?("全权推进")
  assert(!desc.empty? && line_bytes < 320 && no_proactive_pitch,
         "#{sname} rendered <skills> entry is #{line_bytes}B (< 320B, no cadence/proactive wording)")
end

# 22a. Runtime-local dispatch hard boundary (never delegate from DSH to T3 or another harness)
[
  "dsh/SKILL.md",
  "dsh-anywhere/SKILL.md"
].each do |rel|
  txt = File.read(File.join(REPO_ROOT, rel), encoding: Encoding::UTF_8)
  required_runtime_terms = [
    "绝不跨 harness",
    "$DSH_SESSION_ID",
    "$T3CODE_THREAD_ID",
    "DSH 本地",
    "session_spawn",
    "session_send",
    "t3_thread_",
    "被动升级",
    "不得为升级向主控会话群发/主动推送"
  ]
  missing_terms = required_runtime_terms.reject { |term| txt.include?(term) }
  assert(missing_terms.empty? && !txt.include?("T3 Code（默认）"),
         "Runtime-local dispatch boundary: DSH stays in local session_* tools, T3 stays in t3_thread_*, no cross-harness delegation in #{rel} (missing=#{missing_terms.join(', ')})")
end

agents_txt = File.read(File.join(REPO_ROOT, "AGENTS.md"), encoding: Encoding::UTF_8)
assert(agents_txt.include?("主控规则升级必须被动触发") &&
       agents_txt.include?("不得为升级向各主控会话群发/主动推送通知") &&
       agents_txt.include?("DSH 主控只能在本 harness 本地派发，严禁跨 harness"),
       "AGENTS.md locks passive main-control upgrades & DSH-local dispatch boundary")

%w[dsh/SKILL.md dsh-anywhere/SKILL.md README.md].each do |rel|
  txt = File.read(File.join(REPO_ROOT, rel), encoding: Encoding::UTF_8)
  assert(txt.include?("/main-control") && txt.include?("session-id"),
         "DSH /main-control command documentation present in #{rel}")
end

# 22b. Shared task board, outcome scorecard & closure gate
GATE_SCRIPT = File.join(REPO_ROOT, "dsh/scripts/ceo_gate.py")
SESSION_TAIL_SCRIPT = File.join(REPO_ROOT, "dsh/scripts/dsh_session_tail.py")
taskboard_ref_txt = File.read(File.join(REPO_ROOT, "dsh/references/ceo-task-board.md"), encoding: Encoding::UTF_8)
assert(taskboard_ref_txt.include?("ops/ceo/task-board.json") &&
       taskboard_ref_txt.include?("ops/ceo/outcome-scorecard.json") &&
       taskboard_ref_txt.include?("depends_on") &&
       taskboard_ref_txt.include?("verified_by") &&
       taskboard_ref_txt.include?("GATE: PASS"),
       "ceo-task-board reference documents task board, outcome scorecard & gate contract")
dsh_review_txt = File.read(File.join(REPO_ROOT, "dsh/SKILL.md"), encoding: Encoding::UTF_8)
assert(dsh_review_txt.include?("ceo_gate.py") &&
       dsh_review_txt.include?("dsh_session_tail.py") &&
       !dsh_review_txt.include?("`session_status`/会话页") &&
       !dsh_review_txt.include?("等其空闲再 `session_send`") &&
       dsh_review_txt.include?("list_agents` 只是 subagent 树"),
       "dsh-main-control now has executable read path + closure gate and no stale session_status/wait wording")
Dir.mktmpdir("mcs-gate-test-") do |gate_tmp|
  gate_board_path = File.join(gate_tmp, "task-board.json")
  gate_score_path = File.join(gate_tmp, "outcome-scorecard.json")
  File.write(File.join(gate_tmp, "report.md"), "evidence")
  base_board = {
    "schema_version" => "1.0",
    "project" => "gate-demo",
    "updated_at" => "2026-12-18T12:00:00+08:00",
    "tasks" => [{
      "id" => "T-261218-01",
      "title" => "可验收任务",
      "owner" => "gate-demo ｜ 交付",
      "status" => "done",
      "depends_on" => [],
      "acceptance" => ["report.md 存在且有实测数据"],
      "evidence" => [{"kind" => "artifact", "ref" => "report.md"}],
      "verification" => {
        "verdict" => "pass",
        "verified_by" => "独立验真",
        "verified_at" => "2026-12-18T12:05:00+08:00"
      }
    }]
  }
  File.write(gate_board_path, JSON.pretty_generate(base_board))
  gate_out, gate_err, gate_code = Open3.capture3(
    "python3", GATE_SCRIPT, "--board", gate_board_path, "--project-root", gate_tmp
  )
  assert(gate_code.exitstatus == 0 && gate_out.include?("GATE: PASS"),
         "ceo_gate passes a done task with artifact evidence + independent verification (#{gate_err.strip})")

  no_evidence = JSON.parse(JSON.generate(base_board))
  no_evidence["tasks"][0]["evidence"] = []
  File.write(gate_board_path, JSON.pretty_generate(no_evidence))
  gate_out, gate_err, gate_code = Open3.capture3(
    "python3", GATE_SCRIPT, "--board", gate_board_path, "--project-root", gate_tmp
  )
  assert(gate_code.exitstatus == 1 && gate_out.include?("missing_evidence"),
         "ceo_gate blocks done task without evidence (#{gate_err.strip})")

  self_verified = JSON.parse(JSON.generate(base_board))
  self_verified["tasks"][0]["verification"]["verified_by"] = "gate-demo ｜ 交付"
  File.write(gate_board_path, JSON.pretty_generate(self_verified))
  gate_out, _gate_err, gate_code = Open3.capture3(
    "python3", GATE_SCRIPT, "--board", gate_board_path, "--project-root", gate_tmp
  )
  assert(gate_code.exitstatus == 1 && gate_out.include?("self_verification"),
         "ceo_gate blocks owner self-verification")

  missing_artifact = JSON.parse(JSON.generate(base_board))
  missing_artifact["tasks"][0]["evidence"] = [{"kind" => "artifact", "ref" => "not-there.md"}]
  File.write(gate_board_path, JSON.pretty_generate(missing_artifact))
  gate_out, _gate_err, gate_code = Open3.capture3(
    "python3", GATE_SCRIPT, "--board", gate_board_path, "--project-root", gate_tmp
  )
  assert(gate_code.exitstatus == 1 && gate_out.include?("artifact_not_found"),
         "ceo_gate checks that a referenced artifact path exists")

  dependency_board = JSON.parse(JSON.generate(base_board))
  dependency_board["tasks"] << {
    "id" => "T-261218-02", "title" => "尚未完成的依赖", "owner" => "gate-demo ｜ 依赖",
    "status" => "in_progress", "depends_on" => [], "acceptance" => ["做完了"], "evidence" => []
  }
  dependency_board["tasks"][0]["depends_on"] = ["T-261218-02"]
  File.write(gate_board_path, JSON.pretty_generate(dependency_board))
  gate_out, _gate_err, gate_code = Open3.capture3(
    "python3", GATE_SCRIPT, "--board", gate_board_path, "--project-root", gate_tmp
  )
  assert(gate_code.exitstatus == 1 && gate_out.include?("dependency_not_done"),
         "ceo_gate blocks a task whose dependency is not done")

  scorecard = {
    "schema_version" => "1.0", "project" => "gate-demo", "as_of" => "2026-12-18",
    "outcomes" => [{
      "id" => "O1", "title" => "真实付费订单", "metric" => "paid_orders_30d",
      "direction" => "increase", "baseline" => 0, "target" => 10, "current" => 3, "unit" => "单",
      "evidence" => [{"source" => "production db", "ref" => "logs/orders.json",
                      "sampled_at" => "2026-12-18T11:00:00+08:00"}],
      "verified_by" => "独立验真", "verified_at" => "2026-12-18T11:05:00+08:00"
    }]
  }
  File.write(gate_score_path, JSON.pretty_generate(scorecard))
  gate_out, gate_err, gate_code = Open3.capture3(
    "python3", GATE_SCRIPT, "--scorecard", gate_score_path, "--format", "json"
  )
  gate_json = JSON.parse(gate_out)
  assert(gate_code.exitstatus == 0 && gate_json["ok"] && gate_json["scorecard"]["outcomes"][0]["measured_state"] == "not_met",
         "ceo_gate reports outcome scorecard state from target/current (#{gate_err.strip})")
  scorecard["outcomes"][0].delete("evidence")
  File.write(gate_score_path, JSON.pretty_generate(scorecard))
  _gate_out, _gate_err, gate_code = Open3.capture3("python3", GATE_SCRIPT, "--scorecard", gate_score_path)
  assert(gate_code.exitstatus == 1, "ceo_gate rejects an outcome without first-hand evidence")
end

Dir.mktmpdir("mcs-session-tail-") do |tail_home|
  tail_sid = "session-test-11111111-2222-3333-4444-555555555555"
  tail_dir = File.join(tail_home, "sessions", "--tmp-gate-demo--", tail_sid)
  FileUtils.mkdir_p(tail_dir)
  tail_events = [
    {"type" => "session/title", "time" => 1_765_000_000_000, "data" => {"title" => "测试会话"}},
    {"type" => "user/message", "seq" => 1, "time" => 1_765_000_001_000,
     "data" => {"content" => [{"type" => "text", "text" => "请开始"}]}},
    {"type" => "assistant/message", "seq" => 2, "time" => 1_765_000_002_000,
     "data" => {"message" => {"content" => [{"type" => "text", "text" => "旧回复"}]}}},
    {"type" => "assistant/message", "seq" => 3, "time" => 1_765_000_003_000,
     "data" => {"message" => {"content" => [{"type" => "text", "text" => "最新实测：完成 3 笔订单"}]}}}
  ]
  File.write(File.join(tail_dir, "session.v4.jsonl"), tail_events.map { |x| JSON.generate(x) }.join("\n"))
  tail_out, tail_err, tail_code = Open3.capture3(
    {"DSH_HOME" => tail_home}, "python3", SESSION_TAIL_SCRIPT, tail_sid, "--limit", "1", "--role", "assistant"
  )
  assert(tail_code.exitstatus == 0 && tail_out.include?("最新实测：完成 3 笔订单") && !tail_out.include?("旧回复"),
         "dsh_session_tail reads the latest assistant output from a local DSH transcript (#{tail_err.strip})")
  tail_json_out, _err, tail_code = Open3.capture3(
    {"DSH_HOME" => tail_home}, "python3", SESSION_TAIL_SCRIPT, tail_sid, "--limit", "3", "--json"
  )
  tail_data = JSON.parse(tail_json_out)
  assert(tail_code.exitstatus == 0 && tail_data["messages"].length == 3 &&
         tail_data["messages"].any? { |m| m["role"] == "user" },
         "dsh_session_tail --json returns filtered local transcripts")
end

# 22. Optional live runtime & 5-directory real-entity audit (+ non-~/.dsh realpath & no split dsh-executive-ceo-rsi)
if CHECK_RUNTIME
  out, err, code = Open3.capture3("bash", SYNC_SCRIPT, "--check")
  assert(code == 0, "Runtime sync_skills.sh --check passes across all 5 global skill roots (#{err.strip})")
  puts out if code != 0

  dsh_real = File.realpath(File.expand_path("~/.dsh"))
  live_non_dsh_roots = [
    File.expand_path("~/.gemini/config/skills"),
    File.expand_path("~/.claude/skills"),
    File.expand_path("~/.agents/skills"),
    File.expand_path("~/.codex/skills")
  ]
  live_all_roots = [File.expand_path("~/.dsh/skills")] + live_non_dsh_roots

  live_non_dsh_roots.each do |root_dir|
    %w[dsh-main-control dsh-main-control-anywhere].each do |sname|
      sdir = File.join(root_dir, sname)
      is_real_dir = File.directory?(sdir) && !File.symlink?(sdir)
      skill_md = File.join(sdir, "SKILL.md")
      rp = File.exist?(skill_md) ? File.realpath(skill_md) : ""
      outside_dsh = !rp.empty? && !rp.start_with?("#{dsh_real}/") && rp != dsh_real
      assert(is_real_dir && !File.symlink?(skill_md) && outside_dsh,
             "Live #{root_dir}/#{sname} is a real directory (not symlink) & SKILL.md realpath never points to ~/.dsh/")
    end
  end

  live_all_roots.each do |root_dir|
    all_identical = CANONICAL_SYNC_PAIRS.all? do |src_rel, dst_rel|
      src = File.join(REPO_ROOT, src_rel)
      dst = File.join(root_dir, dst_rel)
      File.file?(dst) && !File.symlink?(dst) && File.binread(dst) == File.binread(src)
    end
    assert(all_identical,
           "Live #{root_dir} has 100% byte-identical real copies of all #{CANONICAL_SYNC_PAIRS.length} canonical skill files")
  end

  live_gemini_agents = File.expand_path("~/.gemini/AGENTS.md")
  expected_live_global = File.read(File.join(REPO_ROOT, "t3-code/GLOBAL_AGENTS.template.md"), encoding: Encoding::UTF_8).strip
  live_gemini_txt = File.file?(live_gemini_agents) ? File.read(live_gemini_agents, encoding: Encoding::UTF_8) : ""
  assert(File.file?(live_gemini_agents) && !File.symlink?(live_gemini_agents) &&
         live_gemini_txt.include?("<!-- t3-dayan:start -->") &&
         live_gemini_txt.include?("<!-- t3-dayan:end -->") &&
         live_gemini_txt.include?(expected_live_global),
         "Live ~/.gemini/AGENTS.md is a real file synced with the bounded T3 global rule block")
end

puts "\nSummary: #{$passed} passed, #{$failed} failed"
exit($failed == 0 ? 0 : 1)
