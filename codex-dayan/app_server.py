"""One foreground Codex protocol exchange for a planned, independent initialization.

Never start business work here. No daemon, retries, polling or approval responses.
Only dispatch.py --start-local may consume a main controller's reservation.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess

CLI = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex")


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


class Client:
    def __init__(self, process):
        self.process = process
        self.seq = 0
        self.completions = []

    def send(self, message):
        print(json.dumps(message), file=self.process.stdin, flush=True)

    def receive(self):
        line = self.process.stdout.readline()
        require(line, "本机协议通道提前关闭")
        event = json.loads(line)
        # This client cannot handle a host approval, auth challenge, or dynamic tool.
        require(not ("method" in event and "id" in event), "宿主请求审批或客户端操作，已停止")
        if event.get("method") == "turn/completed":
            self.completions.append(event["params"])
        return event

    def request(self, method, **params):
        self.seq += 1
        self.send(dict(id=self.seq,method=method,params=params))
        while True:
            event = self.receive()
            if "id" not in event:
                continue
            require(event["id"] == self.seq, "本机协议响应编号不一致")
            error = event.get("error") or {}
            require(not error and "result" in event,
                    f"{method} 请求失败，错误码 {error.get('code', 'unknown')}")
            return event["result"]

    def finish(self, tid, turn):
        # Consume the single subscribed event stream, including early notifications.
        while not self.completions:
            self.receive()
        event, = self.completions
        result = event["turn"]
        require(event["threadId"] == tid and result["id"] == turn
                and result["status"] == "completed" and not result.get("error"),
                "缺少对应首轮成功完成事件")


@contextmanager
def connection(root):
    def timeout(*_):
        raise TimeoutError("本机协议操作超时，禁止重建")
    require(CLI.is_file() and not CLI.is_symlink(), "本机未发现随附 Codex 协议程序")
    process = subprocess.Popen([str(CLI), "app-server", "--stdio"], cwd=root,
              env=dict(os.environ, BROWSER="/usr/bin/false"), stdin=subprocess.PIPE,
              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8")
    original = signal.signal(signal.SIGALRM, timeout)
    signal.alarm(75)
    try:
        yield Client(process)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, original)
        try:
            process.stdin.close()
            process.wait(timeout=3)
        except (BrokenPipeError, subprocess.TimeoutExpired):
            process.kill()
            process.wait()
        process.stdout.close()


def check_host(client, project, args, permissions):
    """Read-only protocol checks, including current-account visibility on this host."""
    root = str(Path(project["root"]).resolve())
    pid = args["target"]["projectId"]
    main = project["main"]
    init = client.request("initialize",clientInfo=dict(name="dayan_controller",version="1.0"),
                          capabilities=dict(experimentalApi=True))
    client.send(dict(method="initialized",params={}))
    require(Path(init["codexHome"]).resolve() == (Path.home()/".codex").resolve(),
            "本机协议状态目录不同")
    member = client.request("thread/read",threadId=main,includeTurns=False)["thread"]
    native = client.request("project/read",projectId=pid)["project"]
    visible = client.request("thread/list",cwd=root,projectId=pid,includeAttachedThreads=False,
                             includedThreadIds=[main],currentAccountOnly=True,useStateDbOnly=True)["data"]
    require(member["id"] == main and member.get("projectId") == native["id"] == pid
            and member["cwd"] == root
            and [r["path"] for r in native["roots"]] == [root]
            and [v["id"] for v in visible] == [main], "本机账号、主控或项目根目录不一致")
    access = runpy.run_path(str(Path(__file__).with_name("access.py")))
    local = access["local_project"](project, views=(member, visible[0]))
    require(local and local["projectId"] == pid, "协议与本机项目索引不一致")
    config = client.request("config/read",cwd=root,includeLayers=False)["config"]
    require(config.get("sandbox_mode") == permissions["sandbox"] == "danger-full-access"
            and config.get("approval_policy") == permissions["approval"] != "unknown",
            "本机协议默认权限与当前轮不一致或不足，禁止覆盖")
    models = client.request("model/list",limit=100)["data"]
    model, = [m for m in models if m["model"] == args["model"] and not m.get("hidden")]
    require(args["thinking"] in [r["reasoningEffort"] for r in model["supportedReasoningEfforts"]],
            "本机协议未提供所需模型档位")
    return dict(projectId=pid,cwd=root,model=args["model"],effort=args["thinking"])


def standalone(thread, scope):
    return (thread.get("projectId") == scope["projectId"] and thread["cwd"] == scope["cwd"]
            and thread.get("ephemeral") is False and not thread.get("forkedFromId")
            and not thread.get("parentThreadId") and not thread.get("attachedToThreadId")
            and thread.get("source") in ("appServer","vscode","cli")
            and thread.get("threadSource") in (None,"user"))


def active_parent(h, project, parent):
    active = None
    for event in h["host_events"](project["main"], b'turn_id'):
        if event.get("type") == "task_started":
            active = event
        elif event.get("type") in ("task_complete","turn_aborted"):
            active = None
    require(active and active["turn_id"] == parent, "本次创建计划已不属于当前主控轮")
    return (active.get("turn_attribution") or {}).get("root_turn_id") or parent


def start(h, data):
    call = data["call"]
    args = call["arguments"]
    pid = data["projectId"]
    project = h["project_for"](pid)
    root = Path(project["root"]).resolve()
    require(call["tool"] == "app_server_start" and Path.cwd().resolve() == root
            and set(data) == {"projectId","call","hostAllowed","sourceVerified","creationConditionsMet"}
            and all(data[k] is True for k in ("hostAllowed","sourceVerified","creationConditionsMet")),
            "须在主仓核对本机协议授权和创建条件")
    key = h["sha"](h["canonical"](call))
    with h["read_ledger"](project) as db:
        row = db and db.execute("""SELECT a.task,a.parent,a.mid FROM attempts a JOIN app_starts s
             USING(call_hash) WHERE a.call_hash=? AND a.kind='create' AND a.state='planned'
             AND a.standing=1 AND s.thread_id IS NULL""", (key,)).fetchone()
    require(row, "本机创建计划不存在或已使用，禁止重发")
    task, parent, mid = row
    require(h["matches_plan"](project,call,parent,before_send=True)
            and args["prompt"] == h["POLICY"]["create_prompt"](dict(taskId=task,mainTurn=parent)),
            "本机创建参数与预检不符")
    grant = runpy.run_path(str(Path(__file__).with_name("grant.py")))

    # Explicit default, never omit the field or infer Standard from an absent/null response.
    tier = {"serviceTier":"default"} if args.get("speed") == "standard" else {}

    def authorized():
        require(h["SPEED"]["preference"](h) == ("standard" if tier else "inherit"),
                "本机速度偏好已变更，停止本次创建或初始化")
        require(all(grant["permitted"](pid,op,mid,True) for op in ("create","dispatch","return")),
                "本机创建、派单或回传权限已失效")
        return active_parent(h,project,parent)

    authorized()
    permissions = h["ACCESS"]["observe"](h["session_file"],project["main"],parent)
    with connection(root) as client:
        scope = check_host(client,project,args,permissions)
        parent_root = authorized()
        require(h["claim_call"](project, call, parent), "本单已使用或创建前归属、授权变化")
        # No permission, account, source, history, custom instructions or tool overrides.
        opened = client.request("thread/start",cwd=scope["cwd"],projectId=scope["projectId"],
                                ephemeral=False,model=scope["model"],allowProviderModelFallback=False,**tier)
        thread = opened["thread"]
        tid = thread["id"]
        require(h["uuid"](tid) and tid != project["main"] and standalone(thread,scope)
                and not thread["turns"]
                and not any(tid == p["main"] or tid in p["threads"]
                            for p in json.loads(h["ROLE"]["REGISTRY"].read_text())),
                "本机创建响应不属于独立新线，禁止初始化")
        with h["ledger"](project) as db:
            since, = db.execute("SELECT planned_ms FROM creations WHERE call_hash=?", (key,)).fetchone()
            require(thread["createdAt"] >= since // 1000, "返回了既有会话")
            db.execute("UPDATE app_starts SET thread_id=? WHERE call_hash=?", (tid,key))
        require(not tier or opened.get("serviceTier") == "default",
                "新线未确认 Standard，保留该线，不启动首轮")
        require(opened["cwd"] == scope["cwd"] and opened["model"] == scope["model"]
                and opened["approvalPolicy"] == permissions["approval"]
                and opened["sandbox"]["type"] == "dangerFullAccess",
                "本机创建返回的权限或模型不符，保留该线")
        authorized()
        result = client.request("turn/start",threadId=tid,model=args["model"],effort=args["thinking"],
                                input=[dict(type="text",text=args["prompt"])],
                                parentTurnId=parent,rootTurnId=parent_root,**tier)["turn"]
        turn = result["id"]
        require(h["uuid"](turn) and not result.get("error"), "首轮启动回执缺失")
        with h["ledger"](project) as db:
            db.execute("UPDATE app_starts SET turn_id=? WHERE call_hash=?", (turn,key))
        client.finish(tid, turn)
        authorized()
        client.request("thread/name/set",threadId=tid,name=args["title"])
        saved = client.request("thread/read",threadId=tid,includeTurns=False)["thread"]
        require(saved["id"] == tid and standalone(saved,scope) and saved.get("name") == args["title"],
                "新线标题或持久归属未核实")
        with h["ledger"](project) as db:
            db.execute("UPDATE app_starts SET completed=1 WHERE call_hash=?", (key,))
    return dict(threadId=tid,turnId=turn)
