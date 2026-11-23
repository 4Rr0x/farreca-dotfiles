#!/usr/bin/python3 -I
"""PreToolUse guard for mcp__serena__.* tools. Fails closed: any error => exit 2."""
import json, os, re, subprocess, shutil, sys, time

LOG = os.environ.get("SERENA_GUARD_LOG") or os.path.expanduser("~/.claude/logs/serena-guard.log")
ALWAYS_DENY = {"rename_symbol", "replace_in_files", "safe_delete_symbol", "serena_repl",
               "execute_shell_command", "delete_memory", "rename_memory"}
EDIT = {"replace_content", "replace_symbol_body", "insert_after_symbol", "insert_before_symbol",
        "create_text_file"}
MEM = {"write_memory", "edit_memory", "read_memory"}
READ = {"find_symbol", "get_symbols_overview", "find_referencing_symbols", "find_implementations",
        "find_declaration", "get_diagnostics_for_file", "find_file", "list_dir", "search_for_pattern",
        "read_file"}
NOROOT_OK = {"list_memories", "initial_instructions", "get_current_config"}
OTHER_OK = {"list_memories", "initial_instructions", "get_current_config", "onboarding",
            "activate_project", "check_onboarding_performed"}
PROT = {".git", ".claude", ".ssh", ".gnupg", ".serena"}
MEM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*(/[A-Za-z0-9][A-Za-z0-9_.-]*)*$")


class Deny(Exception):
    pass


def inside(p, root):
    try:
        return os.path.commonpath([p, root]) == root
    except ValueError:
        return False


def find_root(start):
    if not isinstance(start, str) or not start or "\0" in start:
        return None
    d = os.path.realpath(start)
    while True:
        if os.path.exists(os.path.join(d, ".serena", "project.yml")) or os.path.exists(os.path.join(d, ".git")):
            return d
        up = os.path.dirname(d)
        if up == d:
            return None
        d = up


def other_worktree(real, root):
    try:
        out = subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=root, capture_output=True,
                             text=True, timeout=5).stdout
    except Exception:
        return None
    for line in out.splitlines():
        if line.startswith("worktree "):
            w = os.path.realpath(line[9:])
            if w != root and inside(real, w):
                return w
    return None


def resolve(rel, root):
    if not isinstance(rel, str) or "\0" in rel:
        raise Deny("invalid path argument")
    real = os.path.realpath(os.path.join(root, rel))
    if not inside(real, root):
        w = other_worktree(real, root)
        raise Deny("path is inside another git worktree: %s" % w if w else "path escapes project root: %s" % rel)
    return real


def protected(real, root, write):
    parts = [x.lower() for x in os.path.relpath(real, root).split(os.sep)]
    bad = PROT if write else {".git"}
    if any(x in bad for x in parts):
        raise Deny("protected path: %s" % os.path.relpath(real, root))
    if write:
        home = os.path.realpath(os.path.expanduser("~"))
        for h in (".claude", ".ssh", ".gnupg", ".serena"):
            if inside(real, os.path.join(home, h)):
                raise Deny("protected home path")


def gateguard(payload, tool, ti, real, create):
    ecc_base = os.path.expanduser("~/.claude/plugins/cache/ecc/ecc")
    ecc = os.environ.get("SERENA_GUARD_ECC_DIR")
    if not ecc:
        vers = sorted((v for v in os.listdir(ecc_base) if os.path.isdir(os.path.join(ecc_base, v))),
                      key=lambda v: [int(x) if x.isdigit() else 0 for x in re.split(r"[.\-]", v)])
        ecc = os.path.join(ecc_base, vers[-1])
    node = os.environ.get("SERENA_GUARD_NODE") or shutil.which("node") or "/usr/bin/node"
    script = os.path.join(ecc, "scripts/hooks/run-with-flags.js")
    if not os.path.isfile(script):
        raise Deny("ECC GateGuard not found")
    if create:
        t, inp = "Write", {"file_path": real, "content": ti.get("content", "")}
    else:
        t = "Edit"
        inp = {"file_path": real, "old_string": ti.get("needle") or ti.get("name_path") or "",
               "new_string": ti.get("repl") or ti.get("body") or ""}
    syn = {k: payload[k] for k in ("session_id", "transcript_path", "cwd", "agent_id", "agent_type") if k in payload}
    syn.update(hook_event_name="PreToolUse", tool_name=t, tool_input=inp)
    env = dict(os.environ, CLAUDE_PLUGIN_ROOT=ecc)
    try:
        r = subprocess.run([node, script, "pre:edit-write:gateguard-fact-force",
                            "scripts/hooks/gateguard-fact-force.js", "standard,strict"],
                           input=json.dumps(syn), capture_output=True, text=True, env=env,
                           timeout=float(os.environ.get("SERENA_GUARD_TIMEOUT") or 12))
    except Exception as e:
        raise Deny("GateGuard failed: %s" % type(e).__name__)
    if r.returncode != 0:
        raise Deny("GateGuard exit %s" % r.returncode)
    try:
        out = json.loads(r.stdout)
    except Exception:
        raise Deny("GateGuard returned unparseable output")
    if isinstance(out, dict) and "hookSpecificOutput" in out:
        return r.stdout
    if isinstance(out, dict) and "tool_name" in out:
        return None
    raise Deny("GateGuard returned unexpected output")


def decide(payload, name):
    """Return None to allow, a str to print verbatim (GateGuard passthrough); raise Deny to block."""
    ti = payload.get("tool_input")
    if not isinstance(ti, dict):
        raise Deny("missing tool_input")
    if name in ALWAYS_DENY:
        raise Deny("tool %s is denied by policy" % name)
    if name not in EDIT | MEM | READ | OTHER_OK:
        raise Deny("unknown serena tool %s" % name)

    root = None
    env_dir, cwd = os.environ.get("CLAUDE_PROJECT_DIR"), payload.get("cwd")
    r_env = find_root(env_dir) if env_dir else None
    r_cwd = find_root(cwd) if cwd else None
    if r_env and r_cwd and r_env != r_cwd:
        raise Deny("project identity mismatch: cwd root %s != project root %s" % (r_cwd, r_env))
    root = r_env or r_cwd
    if root is None:
        if name in NOROOT_OK:
            return None
        raise Deny("no project root found")

    if name in ("list_memories", "initial_instructions", "get_current_config", "onboarding"):
        if name == "list_memories":
            topic = ti.get("topic") or ""
            if topic and not (isinstance(topic, str) and len(topic) <= 128 and MEM_RE.match(topic)):
                raise Deny("invalid memory topic")
        return None
    if name == "check_onboarding_performed":
        return None
    if name == "activate_project":
        p = ti.get("project")
        if not isinstance(p, str) or not p or "\0" in p:
            raise Deny("invalid project argument")
        if not os.path.isabs(p) or os.path.realpath(p) != root:
            raise Deny("activate_project target is not the current project root")
        return None

    if name in MEM:
        m = ti.get("memory_name")
        if not (isinstance(m, str) and len(m) <= 128 and MEM_RE.match(m)) or ".." in m.split("/"):
            raise Deny("invalid memory name")
        if name != "read_memory" and m.startswith("global/"):
            raise Deny("global memories are protected")
        memdir = os.path.realpath(os.path.join(root, ".serena", "memories"))
        if not inside(memdir, root):
            raise Deny("memory dir escapes project root")
        if not inside(os.path.realpath(os.path.join(memdir, m + ".md")), memdir):
            raise Deny("memory file escapes memory dir")
        return None

    rel = ti.get("relative_path", "")
    if name in READ:
        if rel in ("", None):
            return None
        real = resolve(rel, root)
        protected(real, root, False)
        return None

    # edit tools
    if not isinstance(rel, str) or not rel:
        raise Deny("relative_path required")
    real = resolve(rel, root)
    protected(real, root, True)
    create = False
    if os.path.lexists(real):
        st = os.stat(real)
        if not os.path.isfile(real):
            raise Deny("not a regular file")
        if st.st_nlink != 1:
            raise Deny("hardlinked file denied")
    elif name == "create_text_file":
        create = True
    else:
        raise Deny("file does not exist")
    return gateguard(payload, name, ti, real, create)


def log(tool, decision, reason, agent):
    try:
        path = os.environ.get("SERENA_GUARD_LOG") or LOG
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a") as f:
            f.write(json.dumps({"ts": time.time(), "tool": tool, "decision": decision,
                                "reason": reason, "agent": agent}) + "\n")
    except Exception:
        pass


def main():
    tool, agent = "?", None
    try:
        payload = json.loads(sys.stdin.read())
        if not isinstance(payload, dict):
            raise Deny("payload not an object")
        tool = payload.get("tool_name")
        agent = {k: payload.get(k) for k in ("agent_id", "agent_type") if payload.get(k)} or None
        if not isinstance(tool, str):
            raise Deny("missing tool_name")
        if not tool.startswith("mcp__serena__"):
            return 0
        out = decide(payload, tool[len("mcp__serena__"):])
        log(tool, "deny" if out and '"permissionDecision":"deny"' in out else "allow",
            "gateguard passthrough" if out else "ok", agent)
        if out:
            sys.stdout.write(out)
        return 0
    except Deny as e:
        log(tool, "deny", str(e), agent)
        sys.stderr.write("serena-guard: %s\n" % e)
    except BaseException as e:  # fail closed
        log(tool, "deny", "crash: %r" % e, agent)
        sys.stderr.write("serena-guard: internal error: %r\n" % e)
    return 2


if __name__ == "__main__":
    sys.exit(main())
