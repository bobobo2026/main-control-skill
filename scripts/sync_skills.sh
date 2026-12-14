#!/usr/bin/env bash
# Sync canonical main-control skills, references & scripts from this repository
# to runtime ~/.dsh/skills/ and ensure consistent symlinks across all 5 global
# skill roots:
#   1. ~/.dsh/skills/
#   2. ~/.gemini/config/skills/   (also linked by T3 Code into $GEMINI_HOME/config/skills)
#   3. ~/.claude/skills/
#   4. ~/.agents/skills/
#   5. ~/.codex/skills/
#
# Usage:
#   ./scripts/sync_skills.sh --check   # Read-only drift & symlink audit
#   ./scripts/sync_skills.sh --apply   # Backup (.bak-YYYYMMDD-HHMMSS), sync, and repair symlinks
set -euo pipefail

MODE="${1:---check}"
REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
STAMP="$(date +%Y%m%d-%H%M%S)"

DSH_SKILLS_DIR="$HOME/.dsh/skills"
MC_DIR="$DSH_SKILLS_DIR/dsh-main-control"
ANY_DIR="$DSH_SKILLS_DIR/dsh-main-control-anywhere"

SYMLINK_ROOTS=(
  "$HOME/.gemini/config/skills"
  "$HOME/.claude/skills"
  "$HOME/.agents/skills"
  "$HOME/.codex/skills"
)

ALL_SKILL_ROOTS=(
  "$DSH_SKILLS_DIR"
  "${SYMLINK_ROOTS[@]}"
)

FILES_TO_SYNC=(
  "dsh/SKILL.md::$MC_DIR/SKILL.md"
  "dsh/references/executive-ceo-rsi.md::$MC_DIR/references/executive-ceo-rsi.md"
  "dsh/references/ceo-ledger-templates.md::$MC_DIR/references/ceo-ledger-templates.md"
  "dsh/scripts/main_control_role.rb::$MC_DIR/scripts/main_control_role.rb"
  "dsh/scripts/register_main_control.rb::$MC_DIR/scripts/register_main_control.rb"
  "dsh/scripts/worktree_preflight.rb::$MC_DIR/scripts/worktree_preflight.rb"
  "dsh/scripts/ceo_progress_calc.py::$MC_DIR/scripts/ceo_progress_calc.py"
  "dsh-anywhere/SKILL.md::$ANY_DIR/SKILL.md"
)

drift=0

check_or_sync_file() {
  local src="$REPO_ROOT/$1"
  local dst="$2"
  if [[ ! -f "$src" ]]; then
    echo "[ERROR] missing source: $src" >&2
    exit 2
  fi
  if [[ -f "$dst" ]] && cmp -s "$src" "$dst"; then
    echo "[OK]   synced: $dst"
    return 0
  fi
  if [[ "$MODE" == "--check" ]]; then
    echo "[DRIFT] differs or missing: $dst (source: $src)"
    drift=1
    return 0
  fi
  mkdir -p "$(dirname "$dst")"
  if [[ -f "$dst" ]]; then
    cp -p "$dst" "${dst}.bak-${STAMP}"
    echo "[BAK]  ${dst}.bak-${STAMP}"
  fi
  cp "$src" "$dst"
  if [[ "$dst" == *.rb || "$dst" == *.py ]]; then
    chmod +x "$dst"
  fi
  echo "[SYNC] $src -> $dst"
}

check_or_fix_symlink() {
  local root_dir="$1"
  local skill_name="$2"
  local target="$3"
  local link_path="$root_dir/$skill_name"

  if [[ -L "$link_path" ]]; then
    local resolved
    resolved="$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$link_path")"
    local expected
    expected="$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$target")"
    if [[ "$resolved" == "$expected" ]]; then
      echo "[OK]   symlink: $link_path -> $target"
      return 0
    fi
  fi

  if [[ "$MODE" == "--check" ]]; then
    if [[ -e "$link_path" || -L "$link_path" ]]; then
      echo "[DRIFT] non-canonical entry: $link_path (expected symlink -> $target)"
    else
      echo "[DRIFT] missing symlink: $link_path -> $target"
    fi
    drift=1
    return 0
  fi

  mkdir -p "$root_dir"
  if [[ -L "$link_path" ]]; then
    rm "$link_path"
  elif [[ -e "$link_path" ]]; then
    mv "$link_path" "${link_path}.bak-${STAMP}"
    echo "[BAK]  ${link_path}.bak-${STAMP}"
  fi
  ln -s "$target" "$link_path"
  echo "[LINK] $link_path -> $target"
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
  --check|--apply) ;;
  *)
    echo "Usage: $0 [--check|--apply]" >&2
    exit 1
    ;;
esac

echo "=== Main-Control Skill Sync ($MODE) ==="
echo "Source repo: $REPO_ROOT"

for pair in "${FILES_TO_SYNC[@]}"; do
  src_rel="${pair%%::*}"
  dst_abs="${pair##*::}"
  check_or_sync_file "$src_rel" "$dst_abs"
done

for root_dir in "${SYMLINK_ROOTS[@]}"; do
  check_or_fix_symlink "$root_dir" "dsh-main-control" "$MC_DIR"
  check_or_fix_symlink "$root_dir" "dsh-main-control-anywhere" "$ANY_DIR"
done

for root_dir in "${ALL_SKILL_ROOTS[@]}"; do
  check_no_split_ceo_skill "$root_dir"
done

if [[ "$MODE" == "--check" && "$drift" -ne 0 ]]; then
  echo "=== RESULT: DRIFT DETECTED (run '$0 --apply' to synchronize) ==="
  exit 1
fi

echo "=== RESULT: ALL CLEAN ==="
