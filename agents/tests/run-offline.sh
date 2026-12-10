#!/usr/bin/env bash
# Runs every suite with no network, a read-only filesystem except /tmp, and stubs over the agent CLIs,
# so no suite can start a real agent or make a model call. Needs bubblewrap.
set -u

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
command -v bwrap >/dev/null || { echo "run-offline: bwrap (bubblewrap) is required" >&2; exit 2; }

if [ "${1:-}" != "--inside" ]; then
  work="$(mktemp -d /tmp/run-offline.XXXXXX)" || exit 2
  trap 'rm -rf "$work"' EXIT
  mkdir "$work/bin" "$work/home"
  : > "$work/calls.log"
  binds=()
  for name in agy codex claude opencode; do
    printf '#!/bin/sh\necho "%s $*" >> "%s/calls.log"\n' "$name" "$work" > "$work/bin/$name"
    # test_agy_installer_b3 asks `agy agents` for the roles installed in its temporary HOME
    [ "$name" = agy ] && echo '[ "$1" = agents ] && ls "$HOME/.gemini/config/agents"' >> "$work/bin/$name"
    echo 'exit 0' >> "$work/bin/$name"
    chmod +x "$work/bin/$name"
    real="$(command -v "$name")" && real="$(readlink -f "$real")" && [ -f "$real" ] &&
      binds+=(--ro-bind "$work/bin/$name" "$real")
  done
  PATH="$work/bin:$PATH" bwrap --ro-bind / / --dev /dev --proc /proc --bind /tmp /tmp --unshare-net \
    "${binds[@]}" bash "$repo/agents/tests/run-offline.sh" --inside "$work"
  exit $?
fi

work="$2"
failed=0
total=0
cd "$repo" || exit 2
export PYTHONDONTWRITEBYTECODE=1 TMPDIR=/tmp
for suite in agents/tests/test_*.py agents/tests/test_*.sh tests/test_*.sh; do
  total=$((total + 1))
  home="$HOME"
  # This suite snapshots all of $HOME and does not finish on a populated one
  [ "${suite##*/}" = test_agent_sync_publication.py ] && home="$work/home"
  case "$suite" in *.py) run=python3 ;; *) run=bash ;; esac
  if HOME="$home" timeout 600 "$run" "$suite" > "$work/suite.log" 2>&1; then
    echo "PASS $suite"
  else
    echo "FAIL $suite (exit $?)"
    tail -n 30 "$work/suite.log"
    failed=$((failed + 1))
  fi
done
echo "$((total - failed))/$total suites passed"
[ "$failed" -eq 0 ]
