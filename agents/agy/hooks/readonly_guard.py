#!/usr/bin/python3 -I
"""AGY PreToolUse hook: fail-closed read-only boundary with OS-level confinement.

Enforces read-only isolation for 'researcher', 'planner', and 'reviewer':
- Fail-closed role resolution: queries AGY's SQLite conversation DB first,
  deriving DB path from AGY_CONV_DB, transcriptPath, or ~/.gemini/antigravity-cli.
  Missing DB/row, unknown roles, or AGY_ROLE vs DB conflicts fail closed (deny).
- Blocks write_file, edit_file, and subagent/workflow/swarm tools.
- Allows only read-only Serena MCP tools via call_mcp_tool (excluding activate_project).
- Rewrites ('overwrite') allowed read-only run_command invocations to execute
  inside a self-contained inline Python runner (compatible with AGY's sandbox,
  where ~/.gemini/config is masked) enforcing:
  1. Network namespace isolation (unshare CLONE_NEWUSER|CLONE_NEWNET when supported).
  2. Linux Landlock LSM (read-only '/', execute only on trusted bin/venv dirs,
     write_file only on '/dev/null'; fails closed if Landlock is unavailable).
  3. Seccomp-BPF on x86_64 blocking chmod/chown/utimes/xattr metadata mutations.
  4. Direct non-shell subprocess pipeline execution (zero sh -c).
"""
import json
import os
import shlex
import shutil
import sqlite3
import sys
from pathlib import Path

RESTRICTED_ROLES = {"researcher", "planner", "reviewer"}
UNRESTRICTED_ROLES = {"implementer", "implementer-lite"}
KNOWN_ROLES = RESTRICTED_ROLES | UNRESTRICTED_ROLES

BLOCKED_TOOLS = {
    "write_file",
    "edit_file",
    "invoke_subagent",
    "define_subagent",
    "run_workflow",
    "swarm",
}

COMMON_PASSTHROUGH_TOOLS = {
    "read_file",
    "manage_task",
    "send_message",
    "list_resources",
    "read_resource",
}

ROLE_PASSTHROUGH_TOOLS = {
    "researcher": {"search_web"},
    "planner": {"update_steps", "ask_question"},
    "reviewer": set(),
}

SERENA_READONLY_TOOLS = {
    "read_file",
    "list_dir",
    "find_file",
    "search_for_pattern",
    "get_symbols_overview",
    "find_symbol",
    "find_referencing_symbols",
    "find_implementations",
    "find_declaration",
    "get_diagnostics_for_file",
    "get_diagnostics_for_symbol",
    "list_memories",
    "read_memory",
    "get_current_config",
    "check_onboarding_performed",
    "initial_instructions",
    "serena_info",
    "list_queryable_projects",
    "query_project",
}

ALLOWED_INSPECTION_CMDS = {
    "ls", "cat", "head", "tail", "wc", "grep", "egrep", "fgrep", "rg",
    "pwd", "which", "stat", "file", "realpath", "readlink", "dirname",
    "basename", "diff", "cmp", "sha256sum", "md5sum", "nl", "cut", "tr",
    "uniq", "echo", "printf", "true", "false", "test", "[", "tree",
    "uname", "date", "id", "whoami", "find", "sort", "git", "graphify",
}

GRAPHIFY_READONLY_SUBCMDS = {"query", "path", "explain", "diagnose"}

# Self-contained OS-confined executor (no external files under ~/.gemini/config required,
# because AGY's sandbox masks ~/.gemini/config and repo roots during run_command).
CONFINED_RUNNER_CODE = "\n".join([
    "import ctypes,json,os,platform,struct,subprocess,sys",
    "ALLOWED=" + repr(sorted(ALLOWED_INSPECTION_CMDS)),
    "def main():",
    "    stages=json.loads(sys.argv[1])",
    "    if not isinstance(stages,list) or not stages: raise ValueError('empty stages')",
    "    libc=ctypes.CDLL('libc.so.6',use_errno=True)",
    "    uid,gid=os.getuid(),os.getgid()",
    "    if libc.unshare(0x50000000)==0:",
    "        for p,v in (('/proc/self/setgroups',b'deny'),('/proc/self/uid_map',f'{uid} {uid} 1\\n'.encode()),('/proc/self/gid_map',f'{gid} {gid} 1\\n'.encode())):",
    "            with open(p,'wb') as f: f.write(v)",
    "    abi=libc.syscall(444,None,0,1)",
    "    if abi<1: raise RuntimeError(f'Landlock LSM unavailable (abi={abi})')",
    "    all_fs=(1<<15)-1 if abi>=3 else ((1<<14)-1 if abi==2 else (1<<13)-1)",
    "    class R(ctypes.Structure): _fields_=[('h',ctypes.c_uint64)]",
    "    class P(ctypes.Structure):",
    "        _pack_=1",
    "        _fields_=[('a',ctypes.c_uint64),('fd',ctypes.c_int32)]",
    "    r=R(all_fs); fd=libc.syscall(444,ctypes.byref(r),ctypes.sizeof(r),0)",
    "    if fd<0: raise RuntimeError('landlock_create_ruleset failed')",
    "    def add(path,acc):",
    "        pfd=os.open(path,os.O_PATH|os.O_CLOEXEC)",
    "        try:",
    "            pb=P(acc,pfd)",
    "            if libc.syscall(445,fd,1,ctypes.byref(pb),0)!=0: raise RuntimeError(f'landlock_add_rule({path}) failed')",
    "        finally: os.close(pfd)",
    "    try:",
    "        add('/',12); add('/dev/null',6)",
    "        exec_dirs=[]",
    "        for c in ('/bin','/usr/bin','/usr/local/bin','/lib','/lib64','/usr/lib','/usr/lib64','/usr/libexec',os.path.expanduser('~/.local/bin'),os.path.expanduser('~/.local/share/uv'),os.path.expanduser('~/.local/pipx')):",
    "            if os.path.exists(c):",
    "                rc=os.path.realpath(c)",
    "                if rc not in exec_dirs: exec_dirs.append(rc); add(rc,13)",
    "        if libc.prctl(38,1,0,0,0)!=0: raise RuntimeError('PR_SET_NO_NEW_PRIVS failed')",
    "        if libc.syscall(446,fd,0)!=0: raise RuntimeError('landlock_restrict_self failed')",
    "    finally: os.close(fd)",
    "    if platform.machine()=='x86_64':",
    "        class S(ctypes.Structure): _fields_=[('l',ctypes.c_ushort),('f',ctypes.c_void_p)]",
    "        ins=[struct.pack('HBBI',0x20,0,0,4),struct.pack('HBBI',0x15,1,0,0xc000003e),struct.pack('HBBI',0x06,0,0,0x5000d),struct.pack('HBBI',0x20,0,0,0)]",
    "        for nr in (90,91,92,93,94,132,188,189,190,197,198,199,235,260,261,268,280,452):",
    "            ins+=[struct.pack('HBBI',0x15,0,1,nr),struct.pack('HBBI',0x06,0,0,0x5000d)]",
    "        ins.append(struct.pack('HBBI',0x06,0,0,0x7fff0000))",
    "        buf=ctypes.create_string_buffer(b''.join(ins)); prog=S(len(ins),ctypes.addressof(buf))",
    "        if libc.prctl(22,2,ctypes.byref(prog))!=0: raise RuntimeError('PR_SET_SECCOMP failed')",
    "    bin_roots=[os.path.realpath(c) for c in ('/usr/local/bin','/usr/bin','/bin',os.path.expanduser('~/.local/bin'),os.path.expanduser('~/.local/share/uv'),os.path.expanduser('~/.local/pipx')) if os.path.isdir(c)]",
    "    env={k:v for k,v in os.environ.items() if k in ('HOME','USER','LOGNAME','LANG','TERM','TZ') or k.startswith('LC_')}",
    "    env['PATH']=':'.join(d for d in ('/usr/local/bin','/usr/bin','/bin',os.path.expanduser('~/.local/bin')) if os.path.isdir(d))",
    "    env['GIT_PAGER']='cat'; env['PAGER']='cat'; env['GIT_TERMINAL_PROMPT']='0'",
    "    procs=[]; prev=None",
    "    for i,argv in enumerate(stages):",
    "        real=os.path.realpath(argv[0])",
    "        if not any(os.path.commonpath([real,r])==r for r in bin_roots): raise RuntimeError(f'untrusted executable {real}')",
    "        if os.path.basename(real) not in ALLOWED and os.path.basename(argv[0]) not in ALLOWED: raise RuntimeError(f'disallowed command {argv[0]}')",
    "        p=subprocess.Popen([real]+argv[1:],shell=False,stdin=prev,stdout=None if i==len(stages)-1 else subprocess.PIPE,env=env)",
    "        if prev is not None: prev.close()",
    "        prev=p.stdout; procs.append(p)",
    "    rc=0",
    "    for p in procs: rc=p.wait()",
    "    return rc",
    "try: sys.exit(main())",
    "except Exception as e: sys.stderr.write(f'readonly_guard: confined execution aborted: {e}\\n'); sys.exit(126)",
])


def _trusted_bin_roots() -> list[str]:
    candidates = [
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
        os.path.expanduser("~/.local/bin"),
        os.path.expanduser("~/.local/share/uv"),
        os.path.expanduser("~/.local/pipx"),
    ]
    roots = []
    for c in candidates:
        if os.path.isdir(c):
            real = os.path.realpath(c)
            if real not in roots:
                roots.append(real)
    return roots


def _trusted_path_str() -> str:
    candidates = [
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
        os.path.expanduser("~/.local/bin"),
    ]
    return ":".join(d for d in candidates if os.path.isdir(d))


def deny(reason: str) -> int:
    sys.stdout.write(json.dumps({"decision": "deny", "reason": f"readonly_guard: {reason}"}))
    return 0


def allow_overwrite(cmdline: str) -> int:
    sys.stdout.write(
        json.dumps({"decision": "allow", "overwrite": {"CommandLine": cmdline}})
    )
    return 0


def _locate_conv_db(payload: dict) -> str:
    env_db = os.environ.get("AGY_CONV_DB", "").strip()
    if env_db:
        return env_db
    tpath = payload.get("transcriptPath")
    if isinstance(tpath, str) and "/brain/" in tpath:
        candidate = os.path.join(tpath.split("/brain/", 1)[0], "conversation_summaries.db")
        if os.path.isfile(candidate):
            return candidate
    return os.path.expanduser("~/.gemini/antigravity-cli/conversation_summaries.db")


def resolve_role(payload: dict) -> tuple[str, str]:
    """Return ('ok', effective_role) or ('error', reason), failing closed on uncertainty."""
    conv_id = payload.get("conversationId")
    if not isinstance(conv_id, str) or not conv_id.strip():
        return "error", "missing conversationId (fail-closed)"

    db_path = _locate_conv_db(payload)
    if not os.path.isfile(db_path):
        return "error", f"conversation DB unavailable at {db_path!r} (fail-closed)"

    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1.0)
        try:
            row = con.execute(
                "SELECT agent_name FROM conversation_summaries WHERE conversation_id = ?",
                (conv_id,),
            ).fetchone()
        finally:
            con.close()
    except Exception as e:
        return "error", f"conversation DB lookup failed: {e} (fail-closed)"

    if row is None:
        return "error", f"conversationId {conv_id!r} absent from DB (fail-closed)"

    db_role = (row[0] or "").strip()
    env_role = os.environ.get("AGY_ROLE", "").strip()

    if db_role and db_role not in KNOWN_ROLES:
        return "error", f"unknown DB agent role {db_role!r} (fail-closed)"
    if env_role and env_role not in KNOWN_ROLES:
        return "error", f"unknown AGY_ROLE {env_role!r} (fail-closed)"
    if env_role and db_role and env_role != db_role:
        return "error", f"conflicting role metadata AGY_ROLE={env_role!r} vs DB={db_role!r} (fail-closed)"

    return "ok", (db_role or env_role)


def parse_pipeline(cmdline: str) -> list[str]:
    """Split on unquoted '|' while rejecting shell chaining, redirection, and expansion."""
    if not isinstance(cmdline, str) or not cmdline.strip():
        raise ValueError("empty command line")
    for bad in ("\x00", "\n", "\r", ";", "&", ">", "<", "`", "$(", "${"):
        if bad in cmdline:
            raise ValueError(f"forbidden shell construct {bad!r}")

    stages = []
    buf = []
    in_s = False
    in_d = False
    esc = False
    for ch in cmdline:
        if esc:
            buf.append(ch)
            esc = False
            continue
        if ch == "\\" and not in_s:
            buf.append(ch)
            esc = True
            continue
        if ch == "'" and not in_d:
            in_s = not in_s
            buf.append(ch)
            continue
        if ch == '"' and not in_s:
            in_d = not in_d
            buf.append(ch)
            continue
        if ch == "|" and not in_s and not in_d:
            stage = "".join(buf).strip()
            if not stage:
                raise ValueError("empty pipeline stage")
            stages.append(stage)
            buf = []
            continue
        buf.append(ch)
    if esc or in_s or in_d:
        raise ValueError("unterminated quote or escape")
    tail = "".join(buf).strip()
    if not tail:
        raise ValueError("trailing pipe")
    stages.append(tail)
    return stages


def _is_within_any(path_real: str, roots: list[str]) -> bool:
    for root in roots:
        try:
            if os.path.commonpath([path_real, root]) == root:
                return True
        except ValueError:
            continue
    return False


def resolve_stage_argv(stage: str) -> list[str]:
    """Resolve stage tokens to an executable inside trusted roots without shell expansion."""
    tokens = shlex.split(stage)
    if not tokens:
        raise ValueError("empty stage")
    raw_cmd = tokens[0]
    if ".." in Path(raw_cmd).parts:
        raise ValueError(f"path traversal rejected in executable {raw_cmd!r}")

    bin_roots = _trusted_bin_roots()
    if "/" in raw_cmd:
        resolved = os.path.realpath(raw_cmd)
    else:
        found = shutil.which(raw_cmd, path=_trusted_path_str())
        if not found:
            raise ValueError(f"command {raw_cmd!r} not found in trusted PATH")
        resolved = os.path.realpath(found)

    if not os.path.isfile(resolved) or not os.access(resolved, os.X_OK):
        raise ValueError(f"executable not found or not executable: {raw_cmd!r}")
    if not _is_within_any(resolved, bin_roots):
        raise ValueError(f"untrusted executable path {raw_cmd!r} -> {resolved!r}")

    cmd_name = os.path.basename(raw_cmd)
    if cmd_name not in ALLOWED_INSPECTION_CMDS:
        raise ValueError(f"command {cmd_name!r} is not on read-only inspection allowlist")
    if cmd_name == "graphify":
        if len(tokens) < 2 or tokens[1] not in GRAPHIFY_READONLY_SUBCMDS:
            raise ValueError("only graphify query|path|explain|diagnose are permitted")

    expanded_args = [
        os.path.expanduser(tok) if (tok == "~" or tok.startswith("~/")) else tok
        for tok in tokens[1:]
    ]
    return [resolved] + expanded_args


def build_confined_command(stages_argv: list[list[str]]) -> str:
    return (
        f"/usr/bin/python3 -I -c {shlex.quote(CONFINED_RUNNER_CODE)} "
        f"{shlex.quote(json.dumps(stages_argv, separators=(',', ':')))}"
    )


def handle_hook() -> int:
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            return deny("invalid hook payload")
    except Exception as e:
        return deny(f"failed to parse stdin JSON: {e}")

    status, role_or_err = resolve_role(payload)
    if status != "ok":
        return deny(role_or_err)
    role = role_or_err
    if role not in RESTRICTED_ROLES:
        return 0  # pure pass-through for verified unrestricted roles

    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        return deny("missing toolCall")
    tool_name = tool_call.get("name")
    if not isinstance(tool_name, str) or not tool_name:
        return deny("invalid toolCall.name")
    args = tool_call.get("args")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return deny("invalid toolCall.args")

    if tool_name in BLOCKED_TOOLS:
        return deny(f"tool '{tool_name}' is forbidden for read-only role '{role}'")
    if tool_name in COMMON_PASSTHROUGH_TOOLS or tool_name in ROLE_PASSTHROUGH_TOOLS.get(role, ()):
        return 0

    if tool_name == "call_mcp_tool":
        server = args.get("ServerName")
        mcp_tool = args.get("ToolName")
        if not isinstance(server, str) or not isinstance(mcp_tool, str):
            return deny(f"invalid MCP tool identifiers for read-only role '{role}'")
        if server == "serena" and mcp_tool in SERENA_READONLY_TOOLS:
            return 0
        return deny(f"MCP tool '{server}/{mcp_tool}' is forbidden for read-only role '{role}'")

    if tool_name == "run_command":
        cmdline = args.get("CommandLine")
        try:
            stages_argv = [resolve_stage_argv(st) for st in parse_pipeline(cmdline)]
            return allow_overwrite(build_confined_command(stages_argv))
        except Exception as e:
            return deny(f"run_command rejected for '{role}': {e}")

    return deny(f"unknown or unapproved tool '{tool_name}' for read-only role '{role}'")


def main() -> int:
    return handle_hook()


if __name__ == "__main__":
    sys.exit(main())
