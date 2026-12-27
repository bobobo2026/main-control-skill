#!/usr/bin/env bash
# Sync canonical main-control skills, references & scripts from this repository
# as real, atomically written entity directory copies across all 5 global skill
# roots (NO symlinks pointing into ~/.dsh/skills/ — prevents Antigravity
# hardcoded system protection boundary denials):
#   1. ~/.dsh/skills/            (native DSH runtime)
#   2. ~/.gemini/config/skills/  (Gemini / T3 Antigravity primary entity copy)
#   3. ~/.claude/skills/
#   4. ~/.agents/skills/
#   5. ~/.codex/skills/
# Plus bounded global AGENTS.md blocks for Codex (~/.codex/AGENTS.md) and
# T3 Code / Antigravity (~/.gemini/AGENTS.md).
#
# Usage:
#   ./scripts/sync_skills.sh --check   # Read-only byte-parity & real-dir audit
#   ./scripts/sync_skills.sh --apply   # Backup to ~/.dsh/backups/, replace symlinks, atomic sync
set -euo pipefail

MODE="${1:---check}"
REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
STAMP="$(date +%Y%m%d-%H%M%S)"

DSH_ROOT="$HOME/.dsh"
DSH_SKILLS_DIR="$DSH_ROOT/skills"
BACKUP_ROOT="$DSH_ROOT/backups/skills-sync-${STAMP}"

NON_DSH_ROOTS=(
  "$HOME/.gemini/config/skills"
  "$HOME/.claude/skills"
  "$HOME/.agents/skills"
  "$HOME/.codex/skills"
)

ALL_SKILL_ROOTS=(
  "$DSH_SKILLS_DIR"
  "${NON_DSH_ROOTS[@]}"
)

SKILL_NAMES=(
  "dsh-main-control"
  "dsh-main-control-anywhere"
)

FILES_TO_SYNC=(
  "dsh/references/project-memory.md::dsh-main-control/references/project-memory.md"
  "dsh/SKILL.md::dsh-main-control/SKILL.md"
  "dsh/references/executive-ceo-rsi.md::dsh-main-control/references/executive-ceo-rsi.md"
  "dsh/references/ceo-ledger-templates.md::dsh-main-control/references/ceo-ledger-templates.md"
  "dsh/references/ceo-task-board.md::dsh-main-control/references/ceo-task-board.md"
  "dsh/scripts/main_control_role.rb::dsh-main-control/scripts/main_control_role.rb"
  "dsh/scripts/register_main_control.rb::dsh-main-control/scripts/register_main_control.rb"
  "dsh/scripts/worktree_preflight.rb::dsh-main-control/scripts/worktree_preflight.rb"
  "dsh/scripts/ceo_progress_calc.py::dsh-main-control/scripts/ceo_progress_calc.py"
  "dsh/scripts/project_memory.py::dsh-main-control/scripts/project_memory.py"
  "dsh/scripts/ceo_gate.py::dsh-main-control/scripts/ceo_gate.py"
  "dsh/scripts/dsh_session_tail.py::dsh-main-control/scripts/dsh_session_tail.py"
  "dsh-anywhere/SKILL.md::dsh-main-control-anywhere/SKILL.md"
)

drift=0

realpath_py() {
  python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$1"
}

DSH_REAL="$(realpath_py "$DSH_ROOT")"

root_tag() {
  case "$1" in
    "$HOME/.dsh/skills")           echo "dsh-skills" ;;
    "$HOME/.gemini/config/skills") echo "gemini-config-skills" ;;
    "$HOME/.claude/skills")        echo "claude-skills" ;;
    "$HOME/.agents/skills")        echo "agents-skills" ;;
    "$HOME/.codex/skills")         echo "codex-skills" ;;
    *)                             echo "other-skills" ;;
  esac
}

path_under_dsh() {
  local target_path="$1"
  local target_real dir_part base_part dir_real
  if [[ -L "$target_path" ]]; then
    target_real="$(realpath_py "$target_path")"
  elif [[ -d "$target_path" ]]; then
    target_real="$(cd -P "$target_path" && pwd)"
  else
    dir_part="$(dirname "$target_path")"
    base_part="$(basename "$target_path")"
    dir_real="$(cd -P "$dir_part" && pwd)"
    target_real="${dir_real%/}/$base_part"
  fi
  [[ "$target_real" == "$DSH_REAL" || "$target_real" == "$DSH_REAL/"* ]]
}

backup_entry() {
  local root_dir="$1"
  local rel_path="$2"
  local src_path="$3"
  local tag
  tag="$(root_tag "$root_dir")"
  local bak_dst="$BACKUP_ROOT/$tag/$rel_path"
  mkdir -p "$(dirname "$bak_dst")"
  if [[ -d "$src_path" && ! -L "$src_path" ]]; then
    cp -Rp "$src_path" "$bak_dst"
  else
    cp -p "$src_path" "$bak_dst"
  fi
  echo "[BAK]  $src_path -> $bak_dst"
}

ensure_real_skill_dir() {
  local root_dir="$1"
  local skill_name="$2"
  local is_non_dsh="$3"
  local dir_path="$root_dir/$skill_name"

  if [[ -L "$dir_path" ]]; then
    if [[ "$MODE" == "--check" ]]; then
      echo "[DRIFT] symlink must be a real directory (not ~/.dsh symlink): $dir_path -> $(readlink "$dir_path")"
      drift=1
      return 1
    fi
    echo "[UNLINK] replacing symlink $dir_path (-> $(readlink "$dir_path")) with real directory"
    rm "$dir_path"
    mkdir -p "$dir_path"
    return 0
  fi

  if [[ -e "$dir_path" && ! -d "$dir_path" ]]; then
    if [[ "$MODE" == "--check" ]]; then
      echo "[DRIFT] expected real directory but found non-directory: $dir_path"
      drift=1
      return 1
    fi
    backup_entry "$root_dir" "$skill_name" "$dir_path"
    rm -f "$dir_path"
    mkdir -p "$dir_path"
    return 0
  fi

  if [[ ! -d "$dir_path" ]]; then
    if [[ "$MODE" == "--check" ]]; then
      echo "[DRIFT] missing real skill directory: $dir_path"
      drift=1
      return 1
    fi
    mkdir -p "$dir_path"
    echo "[MKDIR] $dir_path"
    return 0
  fi

  if [[ "$is_non_dsh" -eq 1 ]] && path_under_dsh "$dir_path"; then
    echo "[DRIFT] non-DSH skill directory resolves into ~/.dsh: $dir_path -> $(realpath_py "$dir_path")"
    drift=1
    return 1
  fi

  return 0
}

check_or_sync_file() {
  local root_dir="$1"
  local src_rel="$2"
  local dst_rel="$3"
  local is_non_dsh="$4"
  local src="$REPO_ROOT/$src_rel"
  local dst="$root_dir/$dst_rel"

  if [[ ! -f "$src" ]]; then
    echo "[ERROR] missing source: $src" >&2
    exit 2
  fi

  local need_exec=0
  if [[ "$dst" == *.rb || "$dst" == *.py ]]; then
    need_exec=1
  fi

  if [[ ! -L "$dst" && -f "$dst" ]] && cmp -s "$src" "$dst"; then
    if [[ "$is_non_dsh" -eq 1 ]] && path_under_dsh "$dst"; then
      echo "[DRIFT] non-DSH skill file resolves into ~/.dsh: $dst -> $(realpath_py "$dst")"
      drift=1
      return 0
    fi
    if [[ "$need_exec" -eq 1 && ! -x "$dst" ]]; then
      if [[ "$MODE" == "--check" ]]; then
        echo "[DRIFT] missing +x permission: $dst"
        drift=1
        return 0
      fi
      chmod 0755 "$dst"
      echo "[CHMOD] +x $dst"
      return 0
    fi
    echo "[OK]   synced: $dst"
    return 0
  fi

  if [[ "$MODE" == "--check" ]]; then
    if [[ -L "$dst" ]]; then
      echo "[DRIFT] symlink file not allowed (must be real copy): $dst -> $(readlink "$dst")"
    else
      echo "[DRIFT] differs or missing: $dst (source: $src)"
    fi
    drift=1
    return 0
  fi

  mkdir -p "$(dirname "$dst")"
  if [[ -L "$dst" ]]; then
    echo "[UNLINK] replacing symlink file $dst (-> $(readlink "$dst"))"
    rm "$dst"
  elif [[ -f "$dst" ]]; then
    backup_entry "$root_dir" "$dst_rel" "$dst"
  fi

  local tmp="${dst}.tmp.$$.${RANDOM}"
  cp "$src" "$tmp"
  if [[ "$need_exec" -eq 1 ]]; then
    chmod 0755 "$tmp"
  else
    chmod 0644 "$tmp"
  fi
  mv -f "$tmp" "$dst"
  echo "[SYNC] $src -> $dst"
}

check_or_clean_extra_files() {
  local root_dir="$1"
  local extra_list
  extra_list="$(python3 - "$root_dir" "${FILES_TO_SYNC[@]}" <<'PY'
import os, sys

root_dir = sys.argv[1]
expected = set()
for pair in sys.argv[2:]:
    _, dst_rel = pair.split("::", 1)
    expected.add(os.path.normpath(dst_rel))

for skill in ("dsh-main-control", "dsh-main-control-anywhere"):
    sdir = os.path.join(root_dir, skill)
    if not os.path.isdir(sdir) or os.path.islink(sdir):
        continue
    for dirpath, dirnames, filenames in os.walk(sdir):
        for name in filenames:
            full = os.path.join(dirpath, name)
            rel = os.path.normpath(os.path.relpath(full, root_dir))
            if rel not in expected:
                print(rel)
        for name in dirnames:
            full = os.path.join(dirpath, name)
            if os.path.islink(full):
                rel = os.path.normpath(os.path.relpath(full, root_dir))
                print(rel)
PY
)"
  if [[ -z "$extra_list" ]]; then
    return 0
  fi
  while IFS= read -r extra_rel; do
    [[ -z "$extra_rel" ]] && continue
    local extra_abs="$root_dir/$extra_rel"
    if [[ "$MODE" == "--check" ]]; then
      echo "[DRIFT] unexpected extra file in entity copy: $extra_abs"
      drift=1
    else
      if [[ -L "$extra_abs" ]]; then
        rm "$extra_abs"
        echo "[PRUNE] removed stray symlink: $extra_abs"
      else
        backup_entry "$root_dir" "$extra_rel" "$extra_abs"
        rm -f "$extra_abs"
        echo "[PRUNE] archived and removed stray file: $extra_abs"
      fi
    fi
  done <<< "$extra_list"
}

check_no_split_ceo_skill() {
  local root_dir="$1"
  local stale="$root_dir/dsh-executive-ceo-rsi"
  if [[ -e "$stale" || -L "$stale" ]]; then
    echo "[WARN] deprecated split skill detected: $stale (merged in-place into dsh-main-control)"
    drift=1
  fi
}

case "$MODE" in
  --release)
    [[ "$#" -eq 1 ]] || exit 1
    exec python3 "$REPO_ROOT/scripts/dayan_release.py" --finalize
    ;;
  --check|--apply) ;;
  *)
    echo "Usage: $0 [--check|--apply|--release]" >&2
    exit 1
    ;;
esac

if [[ "$MODE" == "--apply" && -f "$REPO_ROOT/.git/dayan-publication/authorization.json" ]]; then
  python3 "$REPO_ROOT/scripts/dayan_release.py" --sync-check
else
  python3 "$REPO_ROOT/scripts/dayan_release.py"
fi

echo "=== Main-Control Skill Entity Sync ($MODE) ==="
echo "Source repo: $REPO_ROOT"

for root_dir in "${ALL_SKILL_ROOTS[@]}"; do
  is_non_dsh=1
  if [[ "$root_dir" == "$DSH_SKILLS_DIR" ]]; then
    is_non_dsh=0
  fi

  dir_ok=1
  for skill_name in "${SKILL_NAMES[@]}"; do
    if ! ensure_real_skill_dir "$root_dir" "$skill_name" "$is_non_dsh"; then
      dir_ok=0
    fi
  done

  if [[ "$dir_ok" -eq 1 || "$MODE" == "--apply" ]]; then
    for pair in "${FILES_TO_SYNC[@]}"; do
      src_rel="${pair%%::*}"
      dst_rel="${pair##*::}"
      check_or_sync_file "$root_dir" "$src_rel" "$dst_rel" "$is_non_dsh"
    done
    if [[ "$is_non_dsh" -eq 1 ]]; then
      check_or_clean_extra_files "$root_dir"
    fi
  fi

  check_no_split_ceo_skill "$root_dir"
done

if [[ "$MODE" == "--check" && "$drift" -ne 0 ]]; then
  echo "=== RESULT: DRIFT DETECTED (run '$0 --apply' to synchronize) ==="
  exit 1
fi

python3 "$REPO_ROOT/scripts/sync_codex.py" "$MODE" "$BACKUP_ROOT"
python3 "$REPO_ROOT/scripts/sync_gemini.py" "$MODE" "$BACKUP_ROOT"
echo "=== RESULT: ALL CLEAN ==="
