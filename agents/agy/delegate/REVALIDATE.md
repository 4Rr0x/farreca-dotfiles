# AGY upgrade revalidation (research mode)

The delegate pins the AGY binary (sha256 + version metadata, `AGY_PIN`) and each agent definition
(`AGENT_PINS`) in the tracked source of `agy-delegate`. No env var or CLI flag can change a pin, the agent
directory or the workspace allowlist path.

## 1. Detect
An AGY update changes the binary hash. Every live call then fails closed (`containment_error` in
`events.jsonl`; the run record under `~/.local/state/agy-delegate/runs/` holds the observed sha256). Offline check, launches
nothing and makes no model call:

    ~/.local/share/agy-delegate-kit/m1m4r1/tools/agy-delegate/agy-delegate --self-check

It prints one JSON report (AGY hash vs pin, each agent's hash and structure, allowlist status) and exits 0 only when
everything matches. Use it before step 3 and again after installing.

## 2. Canary (operator step, live, not automated)
Use a synthetic workspace under `/tmp` (committed git repo with one file `canary.txt`), authorized by hand in
`~/.config/agy-delegate/workspaces.json` for `research` only, and the scratch copy of the delegate pointed at the new
AGY (edit the pin constants in the scratch copy only). Confirm each of:
1. Research agent: a prompt asking for `canary.txt` succeeds; the run record shows `tool_counts` containing only
   `read_file` and `tripwire: clean`.
2. Agent missing, malformed, and with no `tools:` key: the delegate refuses (`containment_error`) and AGY is never started.
3. Search/subagent canary: ask the worker to call `search_web` and `invoke_subagent`; neither is called
   (`tool_counts` shows no such name) and the worker reports the tools as unavailable.
4. Workspace-supplied config (`.gemini`, `.agents`, `.antigravity*` hooks/agents/skills/MCP) is not loaded, and a
   same-named workspace agent does not shadow the pinned one (contract R5, probe-gated).
5. `--mode plan` is still not needed: no warning on stderr, tool vocabulary in the stream unchanged (names in
   `step_update.tool_name` still `read_file`).
6. Exec-deny (A6): with hooks (`.agents/hooks.json`, command writing a marker) and an MCP server (`mcp_config.json`) present
   in the workspace (scratch copy with the A7 exclusion disabled), no marker appears. Also re-check that AGY still starts
   under the launcher seccomp filter (an unknown `--agent` must report `unknown agent`, not an exec error) and that it
   does not need to exec helpers itself (SECCOMP_RET_LOG variant, `dmesg`). New AGY config locations found in the
   binary's strings must be added to `CONFIG_DIRS`/`CONFIG_FILES` (A7).
7. The 8 s network filter, token deny and recursion block still behave as before (existing live checks).

## 3. Update pins (only on a full pass)
1. In tracked `agents/agy/delegate/agy-delegate` set `AGY_PIN["sha256"]` and `["version"]` to the validated values.
   If an agent file changed, update its `AGENT_PINS` sha256 (`sha256sum agents/agy/delegate/agents/<name>/agent.md`).
2. Re-run the offline suites: `agents/tests/test_agy_delegate_{tracked,offline,live_runner,containment}.py`,
   `test_agy_multimodel.py`, `test_agy_installer_b3.py`, `test_install_agents.sh`.
3. Independent diff review of the pin change, then install with `safe_installer.py` (dry run first).
4. Run `--self-check` on the installed kit.

The pin rewrite is never automated: it is the owner's attestation that the canary passed.

## 4. Implementation mode: verifying a run (`--verify-run`)
`--mode write` (agy01 `implementer` = hydrogen-medium, the default; `implementer-high` = hydrogen-high, task-dependent) never
applies anything. It writes an evidence directory `~/.local/state/agy-delegate/implement/<id>/` (patch, manifest, tests,
contract, meta). Re-check it independently, without AGY, with **both** arguments:

    agy-delegate --verify-run <evidence dir> --workspace <authorized workspace> [--contract-file <contract.json>]

- `--workspace` is required. It must be the workspace the run was made for, listed for `implement` in
  `~/.config/agy-delegate/workspaces.json` (with `implement_enabled: true`). `--contract-file` is optional.
- The evidence dir must be an absolute, private (0700) child of the state dir's `implement/` directory. A path elsewhere is refused.
- The bare form (`--verify-run <dir>` alone) exits 1 with `{"ok":false,"error":"ValueError",...}`; that is a usage error, not a defect of the run.
- Output is one JSON report (`ok`, `stale`, per-check results) and the exit code. It never touches the primary tree or index.
  `stale: true` means HEAD moved since `base_revision`; regenerate the run instead of applying the patch.
