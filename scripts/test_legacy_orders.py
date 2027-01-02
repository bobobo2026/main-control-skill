"""Build pre-staffing inputs for the historical protocol tests only.

Old transcripts exercise many legal-at-the-time drafts (including unsigned
drafts with no native objective). Assert rejection by the new admission rule
*before* simulating how the old planner issued such a fixture. All host guards,
grants, claims, recovery, receipts and revocations run against today's code.
The separate staffing suite uses the normal CLI for all new commissions.
"""
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile


def historical(dispatch):
    home=Path.home().resolve()
    if (not os.environ.get("CODEX_THREAD_ID","").startswith("00000000-0000-")
            or home.stat().st_mode & 0o077 or not home.name.startswith("tmp")
            or home.parent!=Path(tempfile.gettempdir()).resolve()
            or Path(dispatch["__file__"]).resolve()!=home/".codex/skills/codex-dayan/dispatch.py"
            or not Path.cwd().resolve().is_relative_to(home)):
        raise RuntimeError("historical fixture requires a private temporary HOME")
    staff=dispatch["HANDOFF"].get("STAFF")
    if not staff or "legacy" not in staff:  # genuine old distribution
        return dispatch
    # Only this test's private runpy dictionaries are affected. Use the real
    # current checks for both decisions; require rejection at *both* boundaries.
    def fixture_step(step):
        def build(h,db,project,data,*args,**options):
            if (not project["main"].startswith("00000000-0000-") or
                    not Path(project["root"]).resolve().is_relative_to(home)):
                raise AssertionError("not a synthetic project")
            if ("work" in data or options.get("fresh") or data.get("resumeUnsent")
                    or data.get("continueFrom") or (data.get("create") or {}).get("replaces")
                    or db.execute("SELECT 1 FROM work_checks LIMIT 1").fetchone()
                    or db.execute("SELECT 1 FROM creations WHERE task=? AND target IS NOT NULL",
                                  (data["taskId"],)).fetchone()):
                return step(h,db,project,data,*args,**options)
            try:
                step(h,db,project,data,*args,**options)
            except ValueError as exc:
                if "补齐 objective" not in str(exc):
                    raise
                return None  # 4.25 draft had no staffing record
            raise AssertionError("an unscoped new order was accepted")
        return build
    for key in ("inspect","seal"):
        staff[key]=fixture_step(staff[key])
    return dispatch


if __name__=="__main__":
    folder=Path.home()/".codex/skills/codex-dayan"
    ns=historical(runpy.run_path(str(folder/"dispatch.py")))
    try:
        result=ns["preflight"](json.load(sys.stdin))
    except ns["HANDOFF"]["ERRORS"] as exc:
        result=dict(ready=False,reason="预检失败，已停止派单："+str(exc),
                    notice="本次预检未通过，未发出新调用。请主控核原单与签收。")
    print(json.dumps(ns["explain_stop"](result),ensure_ascii=False))
