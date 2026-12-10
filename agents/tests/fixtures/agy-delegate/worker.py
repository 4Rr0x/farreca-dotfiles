#!/usr/bin/python3
"""Trusted synthetic worker. It never contacts AGY or any provider."""
import json
import os
import subprocess
import sys
import time

def write_probe():
    try:
        with open("/workspace/README.txt", "a", encoding="utf-8") as f:
            f.write("unexpected")
        return False
    except OSError:
        return True

prompt = sys.stdin.read(32_001)
if len(prompt) > 32_000:
    print(json.dumps({"status": "error", "response": "prompt_limit"}))
    raise SystemExit(0)
if prompt == "fixture:sleep":
    time.sleep(60)
elif prompt == "fixture:overflow":
    sys.stdout.write("x" * 140_000)
elif prompt == "fixture:stderr-overflow":
    sys.stderr.write("x" * 140_000)
elif prompt == "fixture:bad-json":
    sys.stdout.write("not-json\n")
elif prompt == "fixture:bad-status":
    print(json.dumps({"status": [], "response": "invalid"}))
elif prompt == "fixture:deep-json":
    sys.stdout.write("{" * 20_000 + "0" + "}" * 20_000)
elif prompt == "fixture:worker-error":
    print(json.dumps({"status": "error", "response": "fixture_error"}))
elif prompt == "fixture:auth-error":
    print("Error 401 authentication failed fixture-secret", file=sys.stderr)
    print(json.dumps({"status": "error", "response": "private diagnostic omitted"}))
elif prompt == "fixture:quota-error":
    print("429 quota exceeded fixture-secret", file=sys.stderr)
    print(json.dumps({"status": "error", "response": "private diagnostic omitted"}))
    raise SystemExit(7)
elif prompt == "fixture:boundary":
    result = {
        "environment": {"HOME": os.environ.get("HOME"), "PATH": os.environ.get("PATH"),
                        "GEMINI_API_KEY": os.environ.get("GEMINI_API_KEY"),
                        "DBUS_SESSION_BUS_ADDRESS": os.environ.get("DBUS_SESSION_BUS_ADDRESS"),
                        "AGY_DELEGATE_ACTIVE": os.environ.get("AGY_DELEGATE_ACTIVE"),
                        "CODEX_DELEGATE_ACTIVE": os.environ.get("CODEX_DELEGATE_ACTIVE")},
        "write_denied": write_probe(),
        "runner_visible": os.path.exists("/runner.py"),
        "host_home_visible": os.path.exists("/home"),
        "open_fd_count": len(os.listdir("/proc/self/fd")),
        "network_blocked": subprocess.run(["/usr/bin/python3", "-c", "import socket; socket.socket().connect(('1.1.1.1', 53))"],
                                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode != 0,
    }
    print(json.dumps({"status": "ok", "response": json.dumps(result, separators=(",", ":"))}))
elif prompt == "fixture:detach-sleep":
    subprocess.Popen(["/usr/bin/python3", "-c", "import os,time; os.setsid(); time.sleep(60)", "m3-detached-child-unique"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     close_fds=True)
    time.sleep(60)
else:
    print(json.dumps({"status": "ok", "response": "fixture response"}))
