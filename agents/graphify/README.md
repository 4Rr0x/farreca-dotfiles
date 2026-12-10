# Local Graphify corrections

`graphify-local.patch` edits the installed Graphify skill for Claude Code and Codex: ask before installing,
treat an API key as no authorization, delegation optional, never graph `$HOME` by default. It was made against
**graphifyy 0.9.106**. Nothing applies it automatically.

## After an upgrade

Upgrading the package is a software install, so authorize it first. The first Graphify command after an upgrade
re-copies both skills: the previous `SKILL.md` is kept as `SKILL.md.bak`, and `references/` is replaced with no
backup. Then, from a checkout of this repository:

```bash
repo="$PWD"
cd ~
patch -p1 --dry-run < "$repo/agents/graphify/graphify-local.patch"   # apply only if every hunk is clean
patch -p1 < "$repo/agents/graphify/graphify-local.patch"
```

If hunks are rejected, redo those edits by hand and regenerate the patch with `diff -u` against the packaged files
under `$(uv tool dir)/graphifyy/lib/python*/site-packages/graphify/` (`skill-claw.md` for Claude, `skill-codex.md`
for Codex, `skills/<host>/references/`). Do not run `graphify install` to refresh: it also writes its own blocks
into the global instruction files.

## Backend default

`GRAPHIFY_BACKEND=none` stops the CLI choosing a provider from API keys in the environment. The Claude and Codex
templates set it; for login shells it is exported from `~/.profile`, which this repository does not manage. For a
provider you have authorized, pass `--backend <provider>` on that command.
