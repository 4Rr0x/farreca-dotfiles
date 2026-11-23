#!/usr/bin/env bash
# Claude Code Status Line: Displays the current working directory at the bottom of the CLI.

# Read JSON payload passed by Claude Code via stdin
input=$(cat)

# 1. Resolve current working directory (from JSON payload or fallback to PWD)
dir=""
if command -v jq >/dev/null 2>&1 && [ -n "$input" ]; then
    dir=$(printf '%s' "$input" | jq -r '.workspace.current_dir // .cwd // empty' 2>/dev/null)
fi
[ -z "$dir" ] && dir="$PWD"

# 2. Shorten $HOME to ~ for clean display
if [ "$dir" = "$HOME" ]; then
    display_dir="~"
elif [[ "$dir" == "$HOME/"* ]]; then
    display_dir="~${dir#$HOME}"
else
    display_dir="$dir"
fi

# 3. Optional: Git branch if inside a git repository
branch=""
if [ -d "$dir/.git" ] || git -C "$dir" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    branch=$(git -C "$dir" --no-optional-locks symbolic-ref --short HEAD 2>/dev/null || git -C "$dir" --no-optional-locks rev-parse --short HEAD 2>/dev/null)
fi

# 4. Optional: Ponytail badge if ponytail plugin is active
ponytail=""
if [ -f "$HOME/.claude/ponytail-statusline.sh" ]; then
    ponytail=$(bash "$HOME/.claude/ponytail-statusline.sh" 2>/dev/null)
fi

# 5. Assemble status line output
out=""
[ -n "$ponytail" ] && out="${ponytail} "

# Folder icon + cyan bold path
out="${out}\033[1;36m📁 ${display_dir}\033[0m"

# Git branch (magenta)
if [ -n "$branch" ]; then
    out="${out} \033[0;35m(${branch})\033[0m"
fi

printf '%b' "$out"
