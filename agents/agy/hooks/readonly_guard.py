#!/usr/bin/python3 -I
"""AGY PreToolUse hook: fail-closed identity verification and role authorization.

Separates Stage 1 (authoritative session identity verification) from Stage 2
(role-specific tool authorization and OS-level read-only confinement).

Session classes enforced fail-closed:
  1. Separate-session formal auditors: auditor, auditor-argon, audit-escalation
     (root-only, strictly read-only, prohibited inside Swarm or Swarm mode).
  2. Root read-only roles: researcher, planner, reviewer, orchestrator,
     orchestrator-escalation, architect, architect-argon, swarm-verifier.
  3. Root write-enabled roles: implementer, implementer-lite,
     implementer-complex, tester (delegation and Swarm tools denied).
  4. Root default conversations (non-Swarm interactive/Hydrogen-only sessions;
     still gate swarm{action:"add"} if /swarm is invoked).
  5. Native Swarm coordinators (root sessions hosting a verified roster or
     launched via agy-swarm; gate swarm{action:"add"} against formal auditors
     and unknown/ambiguous worker names; deny non-Swarm subagent delegation).
  6. Write-enabled Swarm workers: implementer, implementer-lite,
     implementer-complex, tester (plus explicit numbered <role>-<N> variants).
     Verified against DB + safe no-symlink members.json; prohibited from nested
     Swarms and unauthorized delegation.
  7. Read-only Swarm workers: swarm-verifier, reviewer, architect,
     architect-argon, researcher, planner (plus numbered <role>-<N> variants),
     and board-only platform support worker 'monitor' / 'monitor-<N>'.
     Enforces write/edit/delegation blocks + Landlock/seccomp/netns confinement.
  8. Traditional built-in subagents (non-Swarm children under an active root
     default parent): 'research' (read-only confined) and 'self'/'browser'/
     'computer'/'image_generator' (writable, Swarm tools denied).
  9. Unregistered, unidentified, terminated, symlinked, path-traversal,
     malformed, ambiguous, or contradictory conversations: FAIL CLOSED (deny).
"""

from __future__ import annotations

import errno
import json
import os
import pwd
import re
import shlex
import shutil
import sqlite3
import stat
import sys
import time
from pathlib import Path

MAX_ROSTER_BYTES = 2 * 1024 * 1024  # 2 MiB safety bound for members.json
ROSTER_JSON_RETRY_COUNT = 2
ROSTER_JSON_RETRY_DELAY_S = 0.015

FORMAL_AUDITOR_ROLES = frozenset({
    "auditor",
    "auditor-argon",
    "audit-escalation",
})

COORDINATOR_ONLY_ROLES = frozenset({
    "coordinator",
    "orchestrator",
    "orchestrator-escalation",
})

SWARM_READONLY_ROLES = frozenset({
    "swarm-verifier",
    "reviewer",
    "architect",
    "architect-argon",
    "researcher",
    "planner",
})

SWARM_SUPPORT_READONLY_ROLES = frozenset({
    "monitor",
})

SWARM_WRITE_ROLES = frozenset({
    "implementer",
    "implementer-lite",
    "implementer-complex",
    "tester",
})

RESTRICTED_ROLES = frozenset(
    SWARM_READONLY_ROLES
    | FORMAL_AUDITOR_ROLES
    | {"orchestrator", "orchestrator-escalation"}
)
UNRESTRICTED_ROLES = SWARM_WRITE_ROLES
KNOWN_ROLES = RESTRICTED_ROLES | UNRESTRICTED_ROLES

BUILTIN_TRADITIONAL_READONLY_SUBAGENTS = frozenset({
    "research",
})
BUILTIN_TRADITIONAL_WRITABLE_SUBAGENTS = frozenset({
    "self",
    "browser",
    "computer",
    "image_generator",
})
BUILTIN_TRADITIONAL_SUBAGENTS = (
    BUILTIN_TRADITIONAL_READONLY_SUBAGENTS | BUILTIN_TRADITIONAL_WRITABLE_SUBAGENTS
)

DELEGATION_TOOLS = frozenset({
    "invoke_subagent",
    "define_subagent",
    "manage_subagents",
    "run_workflow",
    "swarm",
})

NON_SWARM_DELEGATION_TOOLS = frozenset({
    "invoke_subagent",
    "define_subagent",
    "manage_subagents",
    "run_workflow",
})

FILE_MUTATION_TOOLS = frozenset({
    "write_file",
    "edit_file",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
    "sed_file",
    "notebook_edit",
})

BLOCKED_TOOLS = DELEGATION_TOOLS | FILE_MUTATION_TOOLS

COMMON_PASSTHROUGH_TOOLS = frozenset({
    "read_file",
    "manage_task",
    "send_message",
    "list_resources",
    "read_resource",
})

SWARM_BOARD_TOOLS = frozenset({
    "read_board",
    "post_message",
    "swarm_wait",
})

MONITOR_ALLOWED_TOOLS = SWARM_BOARD_TOOLS | frozenset({
    "schedule",
    "manage_task",
})

ROLE_PASSTHROUGH_TOOLS = {
    "researcher": frozenset({"search_web"}),
    "research": frozenset({"search_web"}),
    "planner": frozenset({"update_steps", "ask_question"}),
    "orchestrator": frozenset({"update_steps", "ask_question"}),
    "orchestrator-escalation": frozenset({"update_steps", "ask_question"}),
    "architect": frozenset({"update_steps", "ask_question"}),
    "architect-argon": frozenset({"update_steps", "ask_question"}),
    "reviewer": frozenset(),
    "swarm-verifier": frozenset(),
    "auditor": frozenset(),
    "auditor-argon": frozenset(),
    "audit-escalation": frozenset(),
}

SERENA_READONLY_TOOLS = frozenset({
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
})

ALLOWED_INSPECTION_CMDS = frozenset({
    "ls", "cat", "head", "tail", "wc", "grep", "egrep", "fgrep", "rg",
    "pwd", "which", "stat", "file", "realpath", "readlink", "dirname",
    "basename", "diff", "cmp", "sha256sum", "md5sum", "nl", "cut", "tr",
    "uniq", "echo", "printf", "true", "false", "test", "[", "tree",
    "uname", "date", "id", "whoami", "find", "sort", "git", "graphify",
})

GRAPHIFY_READONLY_SUBCMDS = frozenset({"query", "path", "explain", "diagnose"})

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_NUMBERED_ROLE_RE = re.compile(r"^([a-z][a-z0-9-]*)-([1-9][0-9]{0,2})$")
_TERMINATED_STATE_WORDS = frozenset({"killed", "terminated", "dead", "exited"})

# Self-contained OS-confined executor (no external files under ~/.gemini/config required,
# because AGY's sandbox masks ~/.gemini/config and repo roots during run_command).
CONFINED_RUNNER_CODE = "\n".join([
    "import ctypes,json,os,platform,pwd,struct,subprocess,sys",
    "ALLOWED=" + repr(sorted(ALLOWED_INSPECTION_CMDS)),
    "def _homes():",
    "    hs=[]",
    "    for h in (os.path.expanduser('~'),os.environ.get('AGY_REAL_HOME',''),pwd.getpwuid(os.getuid()).pw_dir):",
    "        if h and os.path.isdir(h) and h not in hs: hs.append(h)",
    "    return hs",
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
    "    homes=_homes()",
    "    user_exec=[os.path.join(h,sub) for h in homes for sub in ('.local/bin','.local/share/uv','.local/pipx')]",
    "    try:",
    "        add('/',12); add('/dev/null',6)",
    "        exec_dirs=[]",
    "        for c in ('/bin','/usr/bin','/usr/local/bin','/lib','/lib64','/usr/lib','/usr/lib64','/usr/libexec',*user_exec):",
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
    "    bin_roots=[os.path.realpath(c) for c in ('/usr/local/bin','/usr/bin','/bin',*user_exec) if os.path.isdir(c)]",
    "    env={k:v for k,v in os.environ.items() if k in ('HOME','USER','LOGNAME','LANG','TERM','TZ','AGY_REAL_HOME') or k.startswith('LC_')}",
    "    path_dirs=[]",
    "    for d in ('/usr/local/bin','/usr/bin','/bin',*[os.path.join(h,'.local/bin') for h in homes]):",
    "        if os.path.isdir(d) and d not in path_dirs: path_dirs.append(d)",
    "    env['PATH']=':'.join(path_dirs)",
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


def _candidate_homes() -> list[str]:
    homes: list[str] = []
    for h in (
        os.path.expanduser("~"),
        os.environ.get("AGY_REAL_HOME", "").strip(),
        pwd.getpwuid(os.getuid()).pw_dir,
    ):
        if h and os.path.isdir(h) and h not in homes:
            homes.append(h)
    return homes


def _trusted_bin_roots() -> list[str]:
    candidates = ["/usr/local/bin", "/usr/bin", "/bin"]
    for h in _candidate_homes():
        candidates.extend((
            os.path.join(h, ".local", "bin"),
            os.path.join(h, ".local", "share", "uv"),
            os.path.join(h, ".local", "pipx"),
        ))
    roots = []
    for c in candidates:
        if os.path.isdir(c):
            real = os.path.realpath(c)
            if real not in roots:
                roots.append(real)
    return roots


def _trusted_path_str() -> str:
    candidates = ["/usr/local/bin", "/usr/bin", "/bin"]
    for h in _candidate_homes():
        candidates.append(os.path.join(h, ".local", "bin"))
    seen = []
    for d in candidates:
        if os.path.isdir(d) and d not in seen:
            seen.append(d)
    return ":".join(seen)


def deny(reason: str) -> int:
    sys.stdout.write(json.dumps({"decision": "deny", "reason": f"readonly_guard: {reason}"}))
    return 0


def allow_overwrite(cmdline: str) -> int:
    sys.stdout.write(
        json.dumps({"decision": "allow", "overwrite": {"CommandLine": cmdline}})
    )
    return 0


def _is_safe_id(val: object) -> bool:
    if not isinstance(val, str) or not val:
        return False
    if val in (".", "..") or ".." in val:
        return False
    return bool(_SAFE_ID_RE.match(val))


def parse_swarm_worker_role(raw_name: object) -> tuple[str | None, str]:
    """Classify a Swarm worker name into (canonical_base_role, kind).

    Explicitly supports canonical role names and numbered '<role>-<N>' variants
    (N in 1..999, no leading zeros). Unknown or ambiguous names return (None, 'unknown').
    """
    if not isinstance(raw_name, str) or not raw_name or raw_name != raw_name.strip():
        return None, "unknown"

    candidates = [raw_name]
    m = _NUMBERED_ROLE_RE.match(raw_name)
    if m:
        candidates.append(m.group(1))

    for idx, cand in enumerate(candidates):
        if cand in FORMAL_AUDITOR_ROLES:
            return cand, "forbidden_auditor"
        if cand in COORDINATOR_ONLY_ROLES:
            return cand, "forbidden_coordinator"
        if cand in SWARM_WRITE_ROLES:
            return cand, "write"
        if cand in SWARM_READONLY_ROLES:
            return cand, "readonly"
        if cand in SWARM_SUPPORT_READONLY_ROLES:
            return cand, "monitor"
        if idx == 0 and m is None:
            break

    return None, "unknown"


def _is_truthy_killed(val: object) -> bool:
    if val is None or val is False:
        return False
    if val is True:
        return True
    if isinstance(val, (int, float)):
        return val != 0
    if isinstance(val, str):
        norm = val.strip().lower()
        return norm not in ("", "0", "false", "no")
    return True


def _is_terminated_status(val: object) -> bool:
    if not isinstance(val, str):
        return False
    low = val.strip().lower()
    if not low:
        return False
    return low in _TERMINATED_STATE_WORDS or "killed" in low or "terminated" in low


def _locate_conv_db(payload: dict, conv_id: str) -> tuple[str | None, str | None]:
    """Locate and validate the SQLite conversation DB path without symlink/traversal escapes."""
    env_db = os.environ.get("AGY_CONV_DB", "").strip()
    if env_db:
        if "\x00" in env_db:
            return None, "invalid AGY_CONV_DB path (fail-closed)"
        db_path = env_db
    else:
        tpath = payload.get("transcriptPath")
        db_path = ""
        if tpath is not None:
            if not isinstance(tpath, str) or not tpath or "\x00" in tpath:
                return None, "malformed transcriptPath (fail-closed)"
            if not os.path.isabs(tpath) or ".." in Path(tpath).parts:
                return None, "unsafe transcriptPath traversal rejected (fail-closed)"
            if "/brain/" in tpath:
                prefix, rest = tpath.split("/brain/", 1)
                first_seg = rest.split("/", 1)[0]
                if not _is_safe_id(first_seg) or first_seg != conv_id:
                    return None, "transcriptPath conversationId mismatch (fail-closed)"
                candidate = os.path.join(prefix, "conversation_summaries.db")
                if os.path.lexists(candidate):
                    db_path = candidate
        if not db_path:
            db_path = os.path.expanduser("~/.gemini/antigravity-cli/conversation_summaries.db")

    try:
        st = os.lstat(db_path)
    except OSError:
        return None, f"conversation DB unavailable at {db_path!r} (fail-closed)"
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return None, f"conversation DB {db_path!r} is not a regular non-symlink file (fail-closed)"
    return db_path, None


def _open_sqlite_ro(db_path: str) -> sqlite3.Connection:
    uri = Path(os.path.abspath(db_path)).as_uri() + "?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=1.0)


def _fetch_conv_row(con: sqlite3.Connection, cols: set[str], conv_id: str) -> dict | None:
    select_cols = ["agent_name"]
    has_parent = "parent_conversation_id" in cols
    has_depth = "nesting_depth" in cols
    has_killed = "killed" in cols
    has_status = "status" in cols
    if has_parent:
        select_cols.append("parent_conversation_id")
    if has_depth:
        select_cols.append("nesting_depth")
    if has_killed:
        select_cols.append("killed")
    if has_status:
        select_cols.append("status")

    sql = f"SELECT {', '.join(select_cols)} FROM conversation_summaries WHERE conversation_id = ?"
    row = con.execute(sql, (conv_id,)).fetchone()
    if row is None:
        return None

    idx = 0
    raw_agent = row[idx]
    idx += 1
    agent_name = raw_agent.strip() if isinstance(raw_agent, str) else ""

    parent_id = ""
    if has_parent:
        raw_parent = row[idx]
        idx += 1
        parent_id = raw_parent.strip() if isinstance(raw_parent, str) else ""

    nesting_depth: int | None = None
    if has_depth:
        raw_depth = row[idx]
        idx += 1
        nesting_depth = raw_depth if isinstance(raw_depth, int) and not isinstance(raw_depth, bool) else -1

    killed = False
    if has_killed:
        killed = _is_truthy_killed(row[idx])
        idx += 1

    status_str = ""
    if has_status:
        raw_status = row[idx]
        status_str = raw_status.strip() if isinstance(raw_status, str) else ""

    return {
        "agent_name": agent_name,
        "parent_id": parent_id,
        "has_parent_col": has_parent,
        "nesting_depth": nesting_depth,
        "killed": killed,
        "status": status_str,
    }


def _walk_no_symlink_dir(base_dir: str, rel_dirs: tuple[str, ...]) -> tuple[str, int | None, str]:
    """Open nested directory relative to base_dir rejecting symlinks at EVERY segment."""
    try:
        cur_fd = os.open(base_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError as exc:
        return "error", None, f"cannot open appData dir {base_dir!r}: {exc.strerror or exc}"

    for comp in rel_dirs:
        if not comp or "/" in comp or "\\" in comp or comp in (".", "..") or "\x00" in comp:
            os.close(cur_fd)
            return "error", None, f"invalid path component {comp!r}"
        try:
            next_fd = os.open(
                comp,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                dir_fd=cur_fd,
            )
        except OSError as exc:
            os.close(cur_fd)
            if exc.errno == errno.ENOENT:
                return "absent", None, f"directory component {comp!r} absent"
            if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                return "error", None, f"symlink or non-directory rejected at {comp!r} (fail-closed)"
            return "error", None, f"failed traversing {comp!r}: {exc.strerror or exc}"
        os.close(cur_fd)
        cur_fd = next_fd

    return "ok", cur_fd, ""


def _read_roster_no_symlink(app_data_dir: str, coord_id: str) -> tuple[str, object | None, str]:
    """Safely open and parse <appData>/brain/<coord_id>/.system_generated/swarm/members.json.

    Returns one of:
      ('ok', parsed_json, '')
      ('absent', None, reason)       -> no .system_generated/swarm directory exists
      ('missing_file', None, reason) -> swarm directory exists, but members.json is absent
      ('error', None, reason)        -> symlink escape, traversal, unreadable, oversized, or malformed JSON
    """
    if not _is_safe_id(coord_id):
        return "error", None, f"unsafe coordinator id {coord_id!r} (fail-closed)"

    w_status, swarm_fd, w_err = _walk_no_symlink_dir(
        app_data_dir, ("brain", coord_id, ".system_generated", "swarm")
    )
    if w_status != "ok" or swarm_fd is None:
        return w_status, None, w_err

    try:
        last_json_err = ""
        for attempt in range(ROSTER_JSON_RETRY_COUNT + 1):
            try:
                file_fd = os.open(
                    "members.json",
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC,
                    dir_fd=swarm_fd,
                )
            except OSError as exc:
                if exc.errno == errno.ENOENT:
                    return "missing_file", None, "members.json absent in swarm directory (fail-closed)"
                if exc.errno == errno.ELOOP:
                    return "error", None, "symlink rejected at members.json (fail-closed)"
                return "error", None, f"cannot open members.json: {exc.strerror or exc}"

            try:
                st = os.fstat(file_fd)
                if not stat.S_ISREG(st.st_mode):
                    return "error", None, "members.json is not a regular file (fail-closed)"
                if st.st_size > MAX_ROSTER_BYTES:
                    return "error", None, "members.json exceeds maximum allowed size (fail-closed)"
                with os.fdopen(file_fd, "rb") as f:
                    file_fd = -1  # ownership transferred to file object
                    raw = f.read(MAX_ROSTER_BYTES + 1)
            finally:
                if file_fd >= 0:
                    os.close(file_fd)

            if len(raw) > MAX_ROSTER_BYTES:
                return "error", None, "members.json exceeds maximum allowed size (fail-closed)"

            try:
                parsed = json.loads(raw.decode("utf-8"))
                return "ok", parsed, ""
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                last_json_err = str(exc)
                if attempt < ROSTER_JSON_RETRY_COUNT:
                    time.sleep(ROSTER_JSON_RETRY_DELAY_S)
                    continue
                return "error", None, f"malformed members.json: {last_json_err} (fail-closed)"
    finally:
        os.close(swarm_fd)

    return "error", None, "failed reading members.json (fail-closed)"


def _validate_roster(roster: object, expected_coord_id: str) -> tuple[str, dict[str, dict] | None, str]:
    """Validate Swarm members.json structure, coordinator identity, and uniqueness."""
    if not isinstance(roster, dict):
        return "error", None, "members.json root is not a JSON object (fail-closed)"
    members = roster.get("members")
    if not isinstance(members, dict) or not members:
        return "error", None, "members.json missing non-empty 'members' map (fail-closed)"

    seen_cids: dict[str, str] = {}
    coordinator_names: list[str] = []

    for mname, entry in members.items():
        if not isinstance(mname, str) or not mname or mname != mname.strip():
            return "error", None, f"invalid member name {mname!r} in members.json (fail-closed)"
        if not isinstance(entry, dict):
            return "error", None, f"malformed member entry for {mname!r} in members.json (fail-closed)"

        mcid = entry.get("conversation_id")
        if not _is_safe_id(mcid):
            return "error", None, f"invalid conversation_id for member {mname!r} in members.json (fail-closed)"
        if mcid in seen_cids:
            return (
                "error",
                None,
                f"duplicate conversation_id {mcid!r} shared by {seen_cids[mcid]!r} and {mname!r} (fail-closed)",
            )
        seen_cids[mcid] = mname

        mrole = entry.get("role")
        if not isinstance(mrole, str) or mrole not in ("coordinator", "worker"):
            return "error", None, f"invalid roster role {mrole!r} for member {mname!r} (fail-closed)"
        if mrole == "coordinator":
            coordinator_names.append(mname)

        if "killed" in entry and type(entry["killed"]) is not bool:
            return "error", None, f"non-boolean killed flag for member {mname!r} (fail-closed)"
        for st_key in ("state", "status"):
            if st_key in entry and entry[st_key] is not None and not isinstance(entry[st_key], str):
                return "error", None, f"non-string {st_key} for member {mname!r} (fail-closed)"

    if coordinator_names != ["coordinator"]:
        return "error", None, "members.json must have exactly one 'coordinator' entry with role='coordinator' (fail-closed)"

    coord_entry = members["coordinator"]
    if coord_entry["conversation_id"] != expected_coord_id:
        return (
            "error",
            None,
            f"coordinator conversation_id mismatch: expected {expected_coord_id!r}, got {coord_entry['conversation_id']!r} (fail-closed)",
        )
    if coord_entry.get("killed", False) is True or _is_terminated_status(coord_entry.get("state")) or _is_terminated_status(coord_entry.get("status")):
        return "error", None, "Swarm coordinator is terminated/killed in members.json (fail-closed)"

    return "ok", members, ""


def verify_session_identity(payload: dict) -> tuple[str, dict | None, str]:
    """Stage 1: Verify authoritative identity & session class (fail-closed).

    Strictly separates identity verification from tool permission assignment.
    """
    conv_id = payload.get("conversationId")
    if not _is_safe_id(conv_id):
        return "error", None, "missing or invalid conversationId (fail-closed)"

    db_path, db_err = _locate_conv_db(payload, conv_id)
    if db_err or not db_path:
        return "error", None, db_err or "conversation DB unavailable (fail-closed)"
    app_data_dir = os.path.dirname(os.path.abspath(db_path))

    row: dict | None = None
    parent_row: dict | None = None
    parents_table_parent: str | None = None
    try:
        con = _open_sqlite_ro(db_path)
        try:
            cols = {r[1] for r in con.execute("PRAGMA table_info(conversation_summaries)").fetchall()}
            if "conversation_id" not in cols or "agent_name" not in cols:
                return "error", None, "conversation_summaries schema invalid (fail-closed)"

            row = _fetch_conv_row(con, cols, conv_id)
            if row is None:
                return "error", None, f"conversationId {conv_id!r} absent from DB (initialization incomplete; fail-closed)"

            # Cross-check optional conversation_parents table if present
            tables = {
                r[0]
                for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "conversation_parents" in tables:
                prow = con.execute(
                    "SELECT parent_id FROM conversation_parents WHERE conversation_id = ?",
                    (conv_id,),
                ).fetchone()
                if prow is not None and isinstance(prow[0], str):
                    parents_table_parent = prow[0].strip()

            if row["parent_id"]:
                if not _is_safe_id(row["parent_id"]):
                    return "error", None, f"unsafe parent_conversation_id {row['parent_id']!r} (fail-closed)"
                parent_row = _fetch_conv_row(con, cols, row["parent_id"])
        finally:
            con.close()
    except Exception as exc:
        return "error", None, f"conversation DB lookup failed: {exc} (fail-closed)"

    if row["killed"] or _is_terminated_status(row["status"]):
        return "error", None, f"conversation {conv_id!r} is terminated/killed in DB (fail-closed)"

    db_role = row["agent_name"]
    parent_id = row["parent_id"]

    if parents_table_parent and parents_table_parent != parent_id:
        return "error", None, "contradictory parent_conversation_id between tables (fail-closed)"

    # Cross-check optional native HookArgsCommon fields when provided in payload
    payload_agent = payload.get("agentName")
    if payload_agent is not None:
        if not isinstance(payload_agent, str):
            return "error", None, "malformed agentName in hook payload (fail-closed)"
        pa = payload_agent.strip()
        if pa and pa != db_role:
            return "error", None, f"contradictory agentName payload={pa!r} vs DB={db_role!r} (fail-closed)"

    payload_parent = payload.get("parentConversationId")
    if payload_parent is not None:
        if not isinstance(payload_parent, str):
            return "error", None, "malformed parentConversationId in hook payload (fail-closed)"
        pp = payload_parent.strip()
        if pp:
            if not row["has_parent_col"] or pp != parent_id:
                return "error", None, f"contradictory parentConversationId payload={pp!r} vs DB={parent_id!r} (fail-closed)"

    payload_root = payload.get("rootConversationId")
    if payload_root is not None and not isinstance(payload_root, str):
        return "error", None, "malformed rootConversationId in hook payload (fail-closed)"
    pr = (payload_root or "").strip()

    env_role = os.environ.get("AGY_ROLE", "").strip()
    exec_mode = os.environ.get("AGY_EXECUTION_MODE", "").strip().lower()

    # --- Branch A: Child conversation (Swarm worker or traditional subagent) ---
    if parent_id:
        if parent_id == conv_id:
            return "error", None, "self-parenting conversation cycle rejected (fail-closed)"
        if env_role:
            return "error", None, f"AGY_ROLE={env_role!r} prohibited on child conversation (fail-closed)"
        if parent_row is None:
            return "error", None, f"parent conversation {parent_id!r} absent from DB (fail-closed)"
        if parent_row["killed"] or _is_terminated_status(parent_row["status"]):
            return "error", None, f"parent conversation {parent_id!r} is terminated/killed (fail-closed)"
        if parent_row["parent_id"]:
            return "error", None, "multi-level/nested child conversation rejected (fail-closed)"
        if parent_row["agent_name"]:
            return "error", None, f"role-bound parent {parent_row['agent_name']!r} cannot sponsor child sessions (fail-closed)"
        if row["nesting_depth"] is not None and row["nesting_depth"] < 1:
            return "error", None, f"contradictory nesting_depth={row['nesting_depth']} on child conversation (fail-closed)"

        r_status, raw_roster, r_err = _read_roster_no_symlink(app_data_dir, parent_id)
        if r_status == "error":
            return "error", None, r_err
        if r_status == "missing_file":
            return "error", None, r_err

        if r_status == "ok":
            # Parent is a Swarm coordinator -> child MUST pass strict Swarm worker verification
            if row["nesting_depth"] is not None and row["nesting_depth"] != 1:
                return "error", None, f"nested Swarm depth {row['nesting_depth']} rejected (fail-closed)"
            if pr and pr != parent_id:
                return "error", None, f"contradictory rootConversationId {pr!r} vs coordinator {parent_id!r} (fail-closed)"

            v_status, members, v_err = _validate_roster(raw_roster, parent_id)
            if v_status != "ok" or members is None:
                return "error", None, v_err

            if not db_role:
                return "error", None, "Swarm worker missing agent_name in DB (fail-closed)"

            entry = members.get(db_role)
            if entry is None:
                return "error", None, f"worker {db_role!r} not registered in Swarm roster (fail-closed)"
            if entry["conversation_id"] != conv_id:
                return (
                    "error",
                    None,
                    f"worker {db_role!r} conversation_id mismatch in roster (fail-closed)",
                )
            if entry["role"] != "worker":
                return "error", None, f"Swarm member {db_role!r} has non-worker role {entry['role']!r} (fail-closed)"
            if (
                entry.get("killed", False) is True
                or _is_terminated_status(entry.get("state"))
                or _is_terminated_status(entry.get("status"))
            ):
                return "error", None, f"Swarm worker {db_role!r} is terminated/killed in roster (fail-closed)"

            # Separate role permission classification from membership verification
            base_role, role_kind = parse_swarm_worker_role(db_role)
            if role_kind == "forbidden_auditor":
                return (
                    "error",
                    None,
                    f"formal independent auditor role {db_role!r} cannot execute inside Swarm; "
                    f"launch a separate fresh session via agy01-role {base_role}",
                )
            if role_kind == "forbidden_coordinator":
                return (
                    "error",
                    None,
                    f"coordinator/orchestrator role {db_role!r} cannot execute as a Swarm worker (fail-closed)",
                )
            if role_kind == "unknown" or not base_role:
                return "error", None, f"unknown or ambiguous Swarm worker role {db_role!r} (fail-closed)"

            class_map = {
                "write": "swarm_worker_write",
                "readonly": "swarm_worker_readonly",
                "monitor": "swarm_worker_monitor",
            }
            return (
                "ok",
                {
                    "session_class": class_map[role_kind],
                    "effective_role": base_role,
                    "raw_role": db_role,
                    "conv_id": conv_id,
                    "parent_id": parent_id,
                    "is_swarm": True,
                },
                "",
            )

        # r_status == "absent": parent has no Swarm directory
        if exec_mode == "swarm":
            return "error", None, "missing Swarm roster in AGY_EXECUTION_MODE=swarm (fail-closed)"
        if db_role in BUILTIN_TRADITIONAL_READONLY_SUBAGENTS:
            return (
                "ok",
                {
                    "session_class": "traditional_subagent_readonly",
                    "effective_role": db_role,
                    "raw_role": db_role,
                    "conv_id": conv_id,
                    "parent_id": parent_id,
                    "is_swarm": False,
                },
                "",
            )
        if db_role in BUILTIN_TRADITIONAL_WRITABLE_SUBAGENTS:
            return (
                "ok",
                {
                    "session_class": "traditional_subagent_writable",
                    "effective_role": db_role,
                    "raw_role": db_role,
                    "conv_id": conv_id,
                    "parent_id": parent_id,
                    "is_swarm": False,
                },
                "",
            )
        return (
            "error",
            None,
            f"unregistered child conversation (agent_name={db_role!r}) without verified Swarm roster (fail-closed)",
        )

    # --- Branch B: Root conversation (parent_id == "") ---
    if row["nesting_depth"] is not None and row["nesting_depth"] != 0:
        return "error", None, f"contradictory nesting_depth={row['nesting_depth']} on root conversation (fail-closed)"
    if db_role and db_role not in KNOWN_ROLES:
        return "error", None, f"unknown DB agent role {db_role!r} (fail-closed)"
    if env_role and env_role not in KNOWN_ROLES:
        return "error", None, f"unknown AGY_ROLE {env_role!r} (fail-closed)"
    if env_role and db_role and env_role != db_role:
        return "error", None, f"conflicting role metadata AGY_ROLE={env_role!r} vs DB={db_role!r} (fail-closed)"

    effective_role = db_role or env_role

    # Check whether this root conversation hosts a Swarm roster
    r_status, raw_roster, r_err = _read_roster_no_symlink(app_data_dir, conv_id)
    if r_status == "error":
        return "error", None, r_err
    if r_status == "ok":
        v_status, _, v_err = _validate_roster(raw_roster, conv_id)
        if v_status != "ok":
            return "error", None, v_err
        if effective_role:
            return (
                "error",
                None,
                f"role-bound session {effective_role!r} cannot host a Swarm roster (fail-closed)",
            )
        return (
            "ok",
            {
                "session_class": "swarm_coordinator",
                "effective_role": "coordinator",
                "raw_role": "",
                "conv_id": conv_id,
                "parent_id": "",
                "is_swarm": True,
            },
            "",
        )

    if effective_role in FORMAL_AUDITOR_ROLES:
        if exec_mode == "swarm" or r_status == "missing_file":
            return (
                "error",
                None,
                f"formal independent auditor role {effective_role!r} cannot run in Swarm mode (fail-closed)",
            )
        return (
            "ok",
            {
                "session_class": "formal_auditor",
                "effective_role": effective_role,
                "raw_role": effective_role,
                "conv_id": conv_id,
                "parent_id": "",
                "is_swarm": False,
            },
            "",
        )

    if effective_role in RESTRICTED_ROLES:
        if r_status == "missing_file":
            return "error", None, f"read-only role {effective_role!r} cannot host a Swarm directory (fail-closed)"
        return (
            "ok",
            {
                "session_class": "root_readonly",
                "effective_role": effective_role,
                "raw_role": effective_role,
                "conv_id": conv_id,
                "parent_id": "",
                "is_swarm": False,
            },
            "",
        )

    if effective_role in UNRESTRICTED_ROLES:
        if r_status == "missing_file":
            return "error", None, f"single-role session {effective_role!r} cannot host a Swarm directory (fail-closed)"
        return (
            "ok",
            {
                "session_class": "root_write",
                "effective_role": effective_role,
                "raw_role": effective_role,
                "conv_id": conv_id,
                "parent_id": "",
                "is_swarm": False,
            },
            "",
        )

    if exec_mode == "swarm":
        return (
            "ok",
            {
                "session_class": "swarm_coordinator",
                "effective_role": "coordinator",
                "raw_role": "",
                "conv_id": conv_id,
                "parent_id": "",
                "is_swarm": True,
            },
            "",
        )

    return (
        "ok",
        {
            "session_class": "root_default",
            "effective_role": "",
            "raw_role": "",
            "conv_id": conv_id,
            "parent_id": "",
            "is_swarm": False,
        },
        "",
    )


COORDINATOR_SWARM_ACTIONS = frozenset({
    "status",
    "models",
    "add",
    "model",
    "kill",
    "title",
    "channel",
})


def _validate_coordinator_swarm_call(args: dict) -> str | None:
    """Validate coordinator swarm tool calls; returns denial reason or None if allowed."""
    action = args.get("action")
    if not isinstance(action, str) or not action.strip():
        return "swarm call missing valid action string (fail-closed)"
    norm_action = action.strip().lower()
    if norm_action not in COORDINATOR_SWARM_ACTIONS:
        return f"unsupported swarm action {action!r} (fail-closed)"
    if norm_action != "add":
        return None

    names_to_check: list[object] = []
    if "members" in args and isinstance(args["members"], list):
        for m in args["members"]:
            if isinstance(m, dict):
                names_to_check.append(m.get("name"))
            else:
                names_to_check.append(None)
    else:
        names_to_check.append(args.get("name"))

    if not names_to_check:
        return "swarm add requires an explicit supported worker role name"

    for raw_name in names_to_check:
        base_role, kind = parse_swarm_worker_role(raw_name)
        if kind == "forbidden_auditor":
            return (
                f"formal independent auditor role {raw_name!r} cannot be spawned inside Swarm; "
                f"run a separate fresh session via agy01-role {base_role}"
            )
        if kind == "forbidden_coordinator":
            return f"coordinator/orchestrator role {raw_name!r} cannot be spawned as a Swarm worker"
        if kind == "unknown":
            return (
                f"unsupported or ambiguous Swarm worker name {raw_name!r}; "
                "use an explicit supported role (implementer, implementer-lite, implementer-complex, "
                "tester, swarm-verifier, reviewer, architect, architect-argon, researcher, planner, monitor) "
                "or numbered '<role>-<N>' variant"
            )
    return None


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


def authorize_tool_call(session: dict, tool_name: str, args: dict) -> int:
    """Stage 2: Enforce role-specific tool authorization for a verified session."""
    sclass = session["session_class"]
    role = session["effective_role"]

    if sclass == "swarm_coordinator":
        if tool_name in NON_SWARM_DELEGATION_TOOLS:
            return deny(f"tool '{tool_name}' is forbidden for Swarm coordinator (use native /swarm)")
        if tool_name == "swarm":
            err = _validate_coordinator_swarm_call(args)
            if err:
                return deny(err)
        return 0

    if sclass == "root_default":
        if tool_name == "swarm":
            err = _validate_coordinator_swarm_call(args)
            if err:
                return deny(err)
        return 0

    if sclass == "root_write":
        if tool_name in DELEGATION_TOOLS or tool_name in SWARM_BOARD_TOOLS:
            return deny(f"tool '{tool_name}' is forbidden for single-role session '{role}'")
        return 0

    if sclass == "swarm_worker_write":
        if tool_name in DELEGATION_TOOLS:
            return deny(
                f"tool '{tool_name}' is forbidden for Swarm worker '{session['raw_role']}' "
                "(no nested Swarms or unauthorized delegation)"
            )
        return 0

    if sclass == "traditional_subagent_writable":
        if tool_name == "swarm" or tool_name in SWARM_BOARD_TOOLS:
            return deny(f"tool '{tool_name}' is forbidden for traditional subagent '{role}'")
        return 0

    if sclass == "swarm_worker_monitor":
        if tool_name in MONITOR_ALLOWED_TOOLS:
            return 0
        return deny(
            f"tool '{tool_name}' is forbidden for Swarm support role '{session['raw_role']}' (board/timer only)"
        )

    # Read-only confined classes:
    # formal_auditor, root_readonly, swarm_worker_readonly, traditional_subagent_readonly
    if sclass not in (
        "formal_auditor",
        "root_readonly",
        "swarm_worker_readonly",
        "traditional_subagent_readonly",
    ):
        return deny(f"unrecognized session class {sclass!r} (fail-closed)")

    if tool_name in BLOCKED_TOOLS:
        return deny(f"tool '{tool_name}' is forbidden for read-only role '{role}'")

    allow_board = sclass == "swarm_worker_readonly"
    if (
        tool_name in COMMON_PASSTHROUGH_TOOLS
        or tool_name in ROLE_PASSTHROUGH_TOOLS.get(role, ())
        or (allow_board and tool_name in SWARM_BOARD_TOOLS)
    ):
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


def handle_hook() -> int:
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            return deny("invalid hook payload")
    except Exception as e:
        return deny(f"failed to parse stdin JSON: {e}")

    status, session, err = verify_session_identity(payload)
    if status != "ok" or session is None:
        return deny(err or "identity verification failed (fail-closed)")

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

    return authorize_tool_call(session, tool_name, args)


def main() -> int:
    return handle_hook()


if __name__ == "__main__":
    sys.exit(main())
