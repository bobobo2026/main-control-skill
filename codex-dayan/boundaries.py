"""Local dispatch boundaries. No target is opened for writing or searched for content."""
from pathlib import Path
import os
import re
import stat
import unicodedata


def require(ok, message):
    if not ok:
        raise ValueError(message)


def fold(text):
    return unicodedata.normalize("NFKC", text).casefold()


def relative(value):
    require(isinstance(value,str) and value.isprintable() and 0 < len(value) <= 512,
            "写域必须是项目内相对路径或资源键")
    # Preserve the actual spelling for filesystem lookup. Folding first can
    # miss a symlink even though it is useful for conservative string locks.
    require("\\" not in value,"用规范正斜杠，不能把本机文件名误作目录")
    parts=value.rstrip("/").split("/")
    for part in parts:
        norm=fold(part)
        require(norm not in ("",".","..") and norm==norm.strip() and
                not re.search(r'[/\\:*?\[\]]',norm),"写域不确定，核实规范相对路径")
    return "/".join(parts)


def node(info):
    require(info.st_ino>0,"文件身份未知")
    return f"{info.st_dev}:{info.st_ino}"


def footprint(root, spelling):
    """Seal both names and physical identities including a missing suffix.

    Walk links explicitly. Do not follow an out-of-root, dangling or cyclic
    link, even if its eventual target would appear to be inside the project.
    """
    start=root.stat()
    require(stat.S_ISDIR(start.st_mode),"项目根不是目录")
    names=set()
    anchors=set()
    chain=[]
    limit=40

    def visit(base, parts, missing, rest=()):
        nonlocal limit
        path=base
        info=path.lstat()
        for index, part in enumerate(parts):
            require(stat.S_ISDIR(info.st_mode),"写域父级不是目录")
            suffix=(*parts[index:],*rest)
            names.add(fold("/".join((*path.relative_to(root).parts,*suffix))))
            anchors.add((node(info),fold("/".join(suffix))))
            if part=="..":
                require(path!=root,"链接越出本项目")
                path=path.parent
                info=path.lstat()
                continue
            child=path/part
            try:
                here=child.lstat()
            except FileNotFoundError:
                require(missing,"链接指向不存在的目标")
                return None,None
            require(here.st_dev==start.st_dev,"写域跨设备，无法确认别名")
            chain.append(node(here))
            if stat.S_ISLNK(here.st_mode):
                limit-=1
                require(limit>=0,"链接循环或层级过深")
                dest=Path(os.readlink(child))
                if dest.is_absolute():
                    require(dest.is_relative_to(root),"链接越出本项目")
                    base,tail=root,dest.relative_to(root).parts
                else:
                    base,tail=path,dest.parts
                path,info=visit(base,tail,False,suffix[1:])
                require(node(child.lstat())==node(here),"链接检查期间有变化")
            else:
                path,info=child,here
            require(stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode),"非常规写入目标")
        return path,info

    path,info=visit(root,spelling.split("/"),True)
    if path is not None:
        require(path!=root,"写域不得指向项目根")
        names.add(fold(path.relative_to(root).as_posix()))
        anchors.add((node(info),""))
    kind=("absent" if info is None else "dir" if stat.S_ISDIR(info.st_mode)
          else "multi" if info.st_nlink>1 else "file")
    return dict(names=sorted(names),anchors=[list(pair) for pair in sorted(anchors)],
                chain=chain,kind=kind)


def lock_paths(project,paths):
    try:
        root=Path(project["root"]).resolve(strict=True)
        return [footprint(root,path) for path in paths]
    except (OSError,RuntimeError) as exc:
        raise ValueError("无法安全核实写域，保留原单") from exc


def related(a,b):
    return (not a or not b or (a+"/").startswith(b+"/") or (b+"/").startswith(a+"/"))


def overlap(left,right):
    for a in left:
        for b in right:
            if any(related(x,y) for x in a["names"] for y in b["names"]):
                return True
            if any(i==j and related(x,y) for i,x in a["anchors"] for j,y in b["anchors"]):
                return True
            # A directory could contain an unlisted hard link. Do not scan
            # its contents. Ask the controller to narrow the directory lock.
            if {a["kind"],b["kind"]}=={"dir","multi"}:
                return True
    return False


def conflict(project,work,other):
    if not work["writes"] or not other["writes"]:
        return False
    # Active writers can replace a file, create a missing leaf or repoint
    # an alias. Protect both the original reservation and today's targets.
    previous=other.get("identities",[])
    if previous and overlap(work["identities"],previous):
        return True
    first=lock_paths(project,other["writes"])
    require(first==lock_paths(project,other["writes"]),"在途写域身份发生变化")
    return overlap(work["identities"],first)


def legacy_scope(project,prompt):
    """Only accept an unambiguous single project path in the pinned 4.25 envelope.

    Old plans do not persist scope. Never guess one from the task name, the
    deliverable, a new declaration or free-form prose. Unknown means exclusive.
    """
    fields=prompt.splitlines()
    if (len(fields)<5 or not fields[1].startswith("目标 ") or not fields[3].startswith("验收 ")
            or not fields[4].startswith("权限 ") or sum(s.startswith("范围 ") for s in fields)!=1):
        return None
    match=re.fullmatch(r"范围 (?:只|仅)写 +([\w.-]+(?:/[\w.-]+)*/?)",fields[2])
    if not match:
        return None
    paths=[relative(match[1])]
    return dict(writes=paths,identities=lock_paths(project,paths))


# Negative evidence only. A label can exclude a target but can never select one.
THREAD=re.compile(r"(?<![a-f0-9])[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}(?![a-f0-9])")
VETO=re.compile(r"不要|不用|无需|不得|不许|不能|不可|禁止|(?<!分)别|勿|免|不再|不准|避免|严禁|别再|不应|不动|不碰|不影响|不改|不向|不让"
                r"|排除|避开|跳过|绕开|留着|搁置|除外|保持原状|不参与|停用|不派|不分配|不打扰|勿扰|别碰|不调用|不使用|不联系|不安排|不唤醒|不打断|不干扰|不调速|暂停|暂缓|暂停使用|保留不动|不选|不启用|不找|不惊动|不通知|不叫|不唤起|不来打扰|谢绝"
                r"|\b(?:do not|don't|don’t|never|avoid|skip|exclude|leave|no|without|except|keep off|hands off|dnd|untouched)\b")
CONTACT=re.compile(r"打扰|打搅|扰动|干扰|勿扰|免扰|打断|唤醒|惊动|联络|联系|通知|叫醒|唤起|调速|调整速度|改速|碰它|调度"
                   r"|派给|派到|派单|转派|转给|指派|分派|选用|复用|调用|再用|安排给|发给|拉起|动用|参与|拉进来|找那|找他|找她|占用|烦他|烦她"
                   r"|\b(?:disturb|interrupt|wake|message|assign|route|ping|contact)\b")
ACTIVE=re.compile(r"(?:正在|还在|在途|忙碌|运行中|进行中|执行中|已有任务|待审批|审批中|active|busy|running|in[- ]flight)")


def labels(project):
    for tid,title in project["threads"].items():
        if tid!=project["main"] and isinstance(title,str) and title.strip():
            value=fold(title).strip()
            yield tid,{value,value.rsplit("|",1)[-1].strip()}-{""}


# The name itself can contain a verb (e.g. a notification service). Treat
# labels and UUIDs as indivisible references before looking for predicates.
def references(project,part):
    spans={(m.start(),m.end()):{m[0]} for m in THREAD.finditer(part)}
    for tid,aliases in labels(project):
        for alias in aliases:
            if alias not in part:
                continue
            pattern=re.escape(alias)
            if alias.isascii():
                pattern=r"(?<![a-z0-9])"+pattern+r"(?![a-z0-9])"
            for m in re.finditer(pattern,part):
                spans.setdefault(m.span(),set()).add(tid)
    # A full registered name takes precedence over a substring.
    end=0
    for start,stop in sorted(spans,key=lambda k:(k[0],-k[1])):
        if start>=end:
            yield start,stop,spans[start,stop]
            end=stop


EXCLUSIVE=re.compile(r"(?:仅由|只由|只让|只能让|必须由|只交给|只派给|仅限)\s*")
EXCLUDE=re.compile(r"排除|避开|跳过|绕开|停用|不选|不启用|不派|不让|不找|不安排|不使用|不分配|勿扰|除外"
                   r"|\b(?:skip|exclude|except|dnd|hands off|untouched)\b")
DIRECT=re.compile(r"(?:让|给|派|找|用|叫|动|碰|选|扰|向|拉|影响|安排|暂停|暂缓|\buse|\btouch)\s*$")
JOIN=re.compile(r"(?:\W|和|与|及|或|以及|and|or)*")
UNCLEAR="禁扰对象不明或与指定人选冲突，主控先核原文，勿调速或触达"


def named(project,text,*,specified=None):
    """Bind a negative action to its own clause. A content veto names no worker."""
    result=set()
    workers=set(project["threads"])-{project["main"]}
    for part in re.split(r"[。？！；;,\n!?]",fold(text)):
        if not VETO.search(part) and (specified is None or not EXCLUSIVE.search(part)):
            continue
        pinned={m.end() for m in EXCLUSIVE.finditer(part)}
        refs=list(references(project,part))
        for start,stop,ids in refs:
            if specified is not None and start in pinned:
                require(len(ids)==1 and ids<=workers,UNCLEAR)
                specified.update(ids)
            part=part[:start]+" "*(stop-start)+part[stop:]
        vetoes=list(VETO.finditer(part))
        for i,neg in enumerate(vetoes):
            end=vetoes[i+1].start() if i+1<len(vetoes) else len(part)
            action=part[neg.start():end]
            # Prefer the object of the prohibition to a name in an earlier
            # positive instruction. A subject may also be named before it.
            after=[r for r in refs if neg.end()<=r[0]<end]
            targets=after or [r for r in refs if r[1]<=neg.start()]
            # Without a named object only a negated predicate can apply to a
            # previous subject. A verb embedded in the deliverable is not one.
            contact=CONTACT.search(action)
            if contact and targets and not after and contact.start()>=len(neg[0]):
                modifiers=action[len(neg[0]):contact.start()].strip()
                if not re.fullmatch(r"[再去来先被给把]*",modifiers):
                    continue
            if not (contact or (after and EXCLUDE.search(action)) or
                    (targets and EXCLUDE.fullmatch(action.strip())) or
                    (after and DIRECT.search(part[neg.start():after[0][0]]))):
                continue
            if not targets and ACTIVE.search(part) and not re.search("那|这个|这位|上一|原先|之前|the other",part):
                continue
            require(targets,UNCLEAR)
            for left,right in zip(targets,targets[1:]):
                require(JOIN.fullmatch(part[left[1]:right[0]]),UNCLEAR)
            for _,_,ids in targets:
                require(len(ids)==1 and ids<=workers,UNCLEAR)
                result.update(ids)
    return result


def messages(h,p,origin,*,blocked=()):
    """Hash only direct controller input, starting at the real commission."""
    seen=False
    events=[]
    exclusions=set()
    specified=set()
    for event in h["host_events"](p["main"],b"UserMessage"):
        text=h["BROWSER"]["request"](event,p["main"])
        if text is None:
            continue
        pair=[event.get("turn_id"),event["item"].get("id")]
        if pair==origin:
            require(not seen,"原始委托有歧义")
            seen=True
        if seen:
            require(text and all(h["uuid"](field) for field in pair),"新用户约束未核清")
            events.append([*pair,h["sha"](text)])
            exclusions.update(named(p,text,specified=specified))
    require(seen,"缺少原始用户委托")
    require(not specified.intersection(exclusions.union(blocked)),UNCLEAR)
    return h["sha"](h["canonical"](events)),exclusions


def declared(p,d):
    ids=(d.get("work") or {}).get("exclude",[])
    require(isinstance(ids,list) and all(isinstance(t,str) and t in p["threads"] and t!=p["main"]
                                         for t in ids),"排除清单只用本项目真实执行线 ID")
    result=set(ids)
    for field in ("scope","goal"):
        result.update(named(p,d[field]))
    result.update(row["threadId"] for row in d["lines"] if row.get("denied") is True
                  and row["threadId"] in p["threads"])
    return result


def watch(h,p,d):
    origin=[d["objective"]["turnId"],d["objective"]["userMessageId"]]
    stamp,excluded=messages(h,p,origin)
    return dict(origin=origin,stamp=stamp,exclude=sorted(excluded|declared(p,d)))


def recheck(h,p,work):
    stamp,blocked=messages(h,p,work["origin"],blocked=work["exclude"])
    require(stamp==work["stamp"] and blocked<=set(work["exclude"]),
            "原单新增或变更用户约束，先核原意，旧票不再有效")
    paths=lock_paths(p,work["writes"])
    require(paths==work["identities"],"写域指向已变，旧票失效，先复核原单")
