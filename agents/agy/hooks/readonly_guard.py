#!/usr/bin/python3 -I
"""AGY PreToolUse hook: fail-closed read-only enforcement for researcher and reviewer.

- Non-read-only roles / default agent: exits 0 with empty stdout (pure pass-through).
- Read-only roles ('researcher', 'reviewer'):
  - Blocks write_file, edit_file, and subagent/workflow/swarm tools.
  - Allows only read-only Serena MCP tools via call_mcp_tool; denies all others.
  - Allows only strictly allowlisted read-only shell commands via run_command.
"""
import json
import os
import shlex
import sqlite3
import sys

READONLY_ROLES = {"researcher", "reviewer"}

BLOCKED_TOOLS = {
    "write_file",
    "edit_file",
    "invoke_subagent",
    "define_subagent",
    "run_workflow",
    "swarm",
}

PASSTHROUGH_TOOLS = {
    "read_file",
    "search_web",
    "manage_task",
    "send_message",
    "list_resources",
    "read_resource",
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
    "list_memories",
    "read_memory",
    "get_current_config",
    "check_onboarding_performed",
    "initial_instructions",
    "activate_project",
}

SIMPLE_READONLY_CMDS = {
    "ls", "cat", "head", "tail", "wc", "grep", "egrep", "fgrep", "rg",
    "pwd", "which", "stat", "file", "realpath", "readlink", "dirname",
    "basename", "diff", "cmp", "sha256sum", "md5sum", "nl", "cut", "tr",
    "uniq", "echo", "printf", "true", "false", "test", "[", "tree",
    "uname", "date", "id", "whoami",
}

GIT_READONLY_SUBCMDS = {
    "status", "diff", "log", "show", "rev-parse", "ls-files", "ls-tree",
    "grep", "blame", "cat-file", "merge-base", "describe", "shortlog",
    "symbolic-ref", "name-rev", "for-each-ref", "count-objects", "fsck",
    "verify-commit", "verify-tag", "whatchanged",
}

GRAPHIFY_READONLY_SUBCMDS = {"query", "path", "explain", "diagnose"}

FORBIDDEN_FIND_FLAGS = {
    "-exec", "-execdir", "-ok", "-okdir", "-delete",
    "-fprint", "-fprint0", "-fprintf", "-fls",
}


def deny(reason: str) -> int:
    sys.stdout.write(json.dumps({"decision": "deny", "reason": f"readonly_guard: {reason}"}))
    return 0


def detect_role(payload: dict) -> str:
    env_role = os.environ.get("AGY_ROLE", "").strip()
    if env_role:
        return env_role
    conv_id = payload.get("conversationId")
    if not isinstance(conv_id, str) or not conv_id:
        return ""
    db_path = os.environ.get(
        "AGY_CONV_DB",
        os.path.expanduser("~/.gemini/antigravity-cli/conversation_summaries.db"),
    )
    if not os.path.isfile(db_path):
        return ""
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1.0)
        try:
            row = con.execute(
                "SELECT agent_name FROM conversation_summaries WHERE conversation_id = ?",
                (conv_id,),
            ).fetchone()
            return (row[0] or "").strip() if row else ""
        finally:
            con.close()
    except Exception:
        return ""


def split_pipeline(cmdline: str):
    """Split on unquoted '|' while rejecting shell chaining, redirection, and subshells."""
    if not isinstance(cmdline, str) or not cmdline.strip():
        raise ValueError("empty command line")
    for bad in ("\x00", "\n", "\r", ";", "&", ">", "<", "`", "$("):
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


def validate_git(tokens):
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--":
            i += 1
            break
        if tok in ("-C", "--git-dir", "--work-tree", "--namespace"):
            i += 2
            continue
        if tok.startswith(("--git-dir=", "--work-tree=", "--namespace=")) or tok in (
            "--no-pager", "-p", "--paginate", "--bare", "--literal-pathspecs",
            "--glob-pathspecs", "--noglob-pathspecs", "--icase-pathspecs",
        ):
            i += 1
            continue
        if tok.startswith("-"):
            raise ValueError(f"disallowed git global flag {tok!r}")
        break
    if i >= len(tokens):
        raise ValueError("missing git subcommand")
    sub = tokens[i]
    rest = tokens[i + 1:]

    for arg in rest:
        if arg in ("-o", "--ext-diff") or arg.startswith(("--output=", "--exec=", "--upload-pack=")):
            raise ValueError(f"disallowed git flag {arg!r}")

    if sub in GIT_READONLY_SUBCMDS:
        return
    if sub == "branch":
        bad_branch = {"-d", "-D", "-m", "-M", "-c", "-C", "--delete", "--move", "--copy",
                      "--edit-description", "--set-upstream-to", "--unset-upstream"}
        for arg in rest:
            if arg in bad_branch or arg.startswith(("--set-upstream-to=", "-u")):
                raise ValueError(f"disallowed git branch flag {arg!r}")
        return
    if sub == "tag":
        for arg in rest:
            if arg in ("-l", "--list", "--sort", "--merged", "--no-merged", "--contains", "--no-contains") or arg.startswith(("--sort=", "--contains=", "--no-contains=")):
                continue
            raise ValueError(f"disallowed git tag argument {arg!r}")
        return
    if sub == "remote":
        if not rest or rest == ["-v"] or rest[0] == "show":
            return
        raise ValueError("only 'git remote [-v|show]' is permitted")
    if sub == "worktree":
        if rest and rest[0] == "list":
            return
        raise ValueError("only 'git worktree list' is permitted")
    raise ValueError(f"disallowed git subcommand {sub!r}")


def validate_stage(stage: str):
    tokens = shlex.split(stage)
    if not tokens:
        raise ValueError("empty stage")
    raw_cmd = tokens[0]
    if raw_cmd.startswith("./") or raw_cmd.startswith("../") or ("/" in raw_cmd and not raw_cmd.startswith(("/bin/", "/usr/bin/", "/usr/local/bin/"))):
        # Allow ~/.local/bin/graphify or /home/.../.local/bin/graphify explicitly
        if os.path.basename(raw_cmd) != "graphify":
            raise ValueError(f"disallowed executable path {raw_cmd!r}")
    cmd = os.path.basename(raw_cmd)

    if cmd == "git":
        validate_git(tokens)
        return
    if cmd == "graphify":
        if len(tokens) < 2 or tokens[1] not in GRAPHIFY_READONLY_SUBCMDS:
            raise ValueError("only graphify query|path|explain|diagnose are permitted")
        return
    if cmd == "find":
        for tok in tokens[1:]:
            if tok in FORBIDDEN_FIND_FLAGS or tok.startswith("-fprint"):
                raise ValueError(f"disallowed find flag {tok!r}")
        return
    if cmd == "sort":
        for tok in tokens[1:]:
            if tok == "-o" or tok.startswith("--output"):
                raise ValueError("sort output flag disallowed")
        return
    if cmd in SIMPLE_READONLY_CMDS:
        return
    raise ValueError(f"command {cmd!r} is not on read-only allowlist")


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            return deny("invalid hook payload")
    except Exception as e:
        return deny(f"failed to parse stdin JSON: {e}")

    role = detect_role(payload)
    if role not in READONLY_ROLES:
        return 0  # pure pass-through for non-read-only roles

    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        return deny("missing toolCall")
    tool_name = tool_call.get("name", "")
    args = tool_call.get("args")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return deny("invalid toolCall.args")

    if tool_name in BLOCKED_TOOLS:
        return deny(f"tool '{tool_name}' is forbidden for read-only role '{role}'")
    if tool_name in PASSTHROUGH_TOOLS:
        return 0

    if tool_name == "call_mcp_tool":
        server = args.get("ServerName")
        mcp_tool = args.get("ToolName")
        if server == "serena" and mcp_tool in SERENA_READONLY_TOOLS:
            return 0
        return deny(f"MCP tool '{server}/{mcp_tool}' is forbidden for read-only role '{role}'")

    if tool_name == "run_command":
        cmdline = args.get("CommandLine")
        try:
            stages = split_pipeline(cmdline)
            for st in stages:
                validate_stage(st)
            return 0
        except Exception as e:
            return deny(f"run_command rejected for '{role}': {e}")

    return deny(f"unknown or unapproved tool '{tool_name}' for read-only role '{role}'")


if __name__ == "__main__":
    sys.exit(main())
