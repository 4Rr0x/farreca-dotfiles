#!/usr/bin/python3 -I
"""PreToolUse hook for the Agent tool: force interactive approval before any Opus sub-agent.

Asks (permissionDecision "ask") when the call targets a named Opus agent, requests an
Opus model, or targets an agent whose definition declares `model: opus`.
Fails closed with ask for unresolvable names, unreadable/odd definitions and unknown models.
Exit 2 (block) on malformed input or any error. Exit 0 with no output = no opinion.
"""
import glob
import json
import os
import re
import sys

NAMED = {"ecc:architect", "ecc:planner", "ecc:healthcare-reviewer", "ecc:spec-miner", "auditor"}
# OPUS_GATE_HOME overrides the home dir used to locate ~/.claude (agents/plugins); used by tests.
HOME = os.environ.get("OPUS_GATE_HOME") or os.path.expanduser("~")
NAME = r"[A-Za-z0-9][A-Za-z0-9._-]*"
SAFE_MODEL = re.compile(r"(inherit|(claude-)?(sonnet|haiku|fable)([-.\w\[\]]*))", re.I)
MAX_DEF = 65536


def is_opus(model):
    return isinstance(model, str) and "opus" in model.lower()


def model_ok(model):
    """True when a model value is clearly safe: absent/empty, inherit, or a sonnet/haiku/fable alias."""
    if model is None or model == "":
        return True
    return isinstance(model, str) and not is_opus(model) and bool(SAFE_MODEL.fullmatch(model.strip()))


def def_problem(f, roots):
    """None if definition file f is safe; else a reason string (fail closed)."""
    real = os.path.realpath(f)
    if not any(real == r or real.startswith(r + os.sep) for r in roots):
        return f"definition {f} resolves outside allowed roots"
    try:
        with open(real, errors="replace") as fh:
            text = fh.read(MAX_DEF)
    except OSError as e:
        return f"definition {f} unreadable ({e.__class__.__name__})"
    lines = text.lstrip("\ufeff").splitlines()
    if not lines or lines[0].strip() != "---":
        return f"definition {f} has no frontmatter"
    try:
        end = next(i for i, ln in enumerate(lines[1:], 1) if ln.strip() == "---")
    except StopIteration:
        return f"definition {f} has unterminated frontmatter"
    fm = lines[1:end]
    if re.search("opus", "\n".join(fm), re.I):  # fail closed on any mention, whatever the YAML form
        return f"definition {f} mentions opus in its frontmatter"
    for i, ln in enumerate(fm):
        m = re.match(r"\s*model\s*:\s*(.*?)\s*$", ln, re.I)
        if not m:
            continue
        val = m.group(1)
        if not val and i + 1 < len(fm) and fm[i + 1][:1] in " \t":  # value on a continuation line
            val = fm[i + 1].strip()
        if not model_ok(val.strip("'\"")):
            return f"agent is defined with model '{val}'"
    return None


def project_dirs(cwd):
    """$CLAUDE_PROJECT_DIR plus every ancestor of cwd (below HOME) that has .claude/agents."""
    out = [os.environ["CLAUDE_PROJECT_DIR"]] if os.environ.get("CLAUDE_PROJECT_DIR") else []
    if isinstance(cwd, str) and cwd:
        d = os.path.realpath(cwd)
        while d != os.path.dirname(d) and d != os.path.realpath(HOME):
            if os.path.isdir(os.path.join(d, ".claude", "agents")):
                out.append(d)
            d = os.path.dirname(d)
    return out


def installed_path(plugin, P):
    """installPath of an installed plugin named `plugin` (inside the plugins dir), else a nonexistent path."""
    try:
        with open(f"{P}/installed_plugins.json") as fh:
            for key, entries in json.load(fh)["plugins"].items():
                if key.split("@")[0] == plugin:
                    for e in entries:
                        p = os.path.realpath(e["installPath"])
                        if p.startswith(os.path.realpath(P) + os.sep):
                            return p
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return "/nonexistent"


def definition_problem(name, cwd):
    """Reason to ask about the agent's definition, or None. A missing definition = no opinion."""
    parts = name.split(":")
    if not (re.fullmatch(NAME, parts[0]) if len(parts) == 1 else
            len(parts) == 2 and all(re.fullmatch(NAME, p) for p in parts)):
        return f"agent name '{name}' cannot be resolved to a definition"
    base = parts[-1]
    P = f"{HOME}/.claude/plugins"
    A = f"agents/**/{base}.md"  # recursive: agents may live in subdirectories
    pats = [f"{HOME}/.claude/agents/**/{base}.md", f"{P}/cache/*/*/*/{A}", f"{P}/marketplaces/**/{A}",
            f"{P}/synced/**/{A}"]
    roots = [os.path.realpath(f"{HOME}/.claude/agents"), os.path.realpath(P)]
    for d in project_dirs(cwd):
        pats.append(os.path.join(d, ".claude", "agents", "**", base + ".md"))
        roots.append(os.path.realpath(os.path.join(d, ".claude", "agents")))
    found = [f for pat in pats for f in glob.glob(pat, recursive=True)]
    if len(parts) == 2:
        # An installed plugin's own agents dir is authoritative for `prefix:name`; if the plugin is not
        # installed or lacks that agent, every same-basename definition is checked (fail closed).
        mine = glob.glob(os.path.join(installed_path(parts[0], P), "agents", "**", base + ".md"), recursive=True)
        if mine:
            found = [f for f in found if not f.startswith(P + "/")] + mine
    for f in found:
        if (why := def_problem(f, roots)):
            return why
    return None


def main():
    data = json.load(sys.stdin)
    if not isinstance(data, dict):
        raise ValueError("not an object")
    if data.get("tool_name") not in ("Agent", "Task"):
        return
    ti = data.get("tool_input")
    if not isinstance(ti, dict):
        raise ValueError("tool_input missing")
    sub = ti.get("subagent_type")
    model = ti.get("model")
    if sub is not None and not isinstance(sub, str):
        raise ValueError("bad subagent_type")
    why = None
    if isinstance(sub, str) and sub.strip().casefold() in NAMED:
        why = f"named Opus agent '{sub}'"
    elif not model_ok(model):
        why = f"explicit non-safe model override '{model}'"
    elif sub and (m := definition_problem(sub, data.get("cwd"))):
        why = f"agent '{sub}': {m}"
    if why:
        json.dump({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": f"Opus escalation gate: {why}. Approve only if you authorised this Opus use."}},
            sys.stdout)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # fail closed
        print(f"opus-gate: {e}", file=sys.stderr)
        sys.exit(2)
