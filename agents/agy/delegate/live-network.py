#!/usr/bin/python3 -I
"""Start one Bubblewrap worker behind a private, filtered network namespace."""

from __future__ import annotations

import fcntl
import ctypes
import os
import selectors
import signal
import subprocess
import sys
import time


NETWORK_SCRIPT = r"""
set -eu
/usr/bin/ip link set lo up
/usr/sbin/nft -f - <<'NFT'
table inet agy_delegate {
 chain input {
  type filter hook input priority 0; policy drop;
  iifname "lo" accept
  ct state established,related accept
 }
 chain output {
  type filter hook output priority 0; policy drop;
  oifname "lo" accept
  ip daddr 10.0.2.3 udp dport 53 accept
  ip daddr 10.0.2.3 tcp dport 53 accept
  ip daddr { 0.0.0.0/8, 10.0.0.0/8, 100.64.0.0/10, 127.0.0.0/8, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16, 198.18.0.0/15, 224.0.0.0/3 } drop
  meta nfproto ipv4 tcp dport 443 accept
 }
}
NFT
ready_fd=$1
go_fd=$2
shift 3
printf '%s\n' "$$" >&"$ready_fd"
IFS= read -r -N 1 go <&"$go_fd"
[ "$go" = 1 ] || exit 1
exec {ready_fd}>&-
exec {go_fd}<&-
exec "$@"
"""

UNSHARE = "/usr/bin/unshare"
BASH = "/usr/bin/bash"
SLIRP = "/usr/bin/slirp4netns"
TIMEOUT_SECONDS = 8


def terminate(process: subprocess.Popen[bytes] | None) -> None:
    if process is None or process.poll() is not None:
        return
    try:
        process.terminate()
        process.wait(timeout=0.2)
    except (OSError, subprocess.TimeoutExpired):
        try:
            process.kill()
            process.wait(timeout=1)
        except (OSError, subprocess.TimeoutExpired):
            pass


def readiness_line(fd: int, child: subprocess.Popen[bytes], deadline: float) -> bytes | None:
    data = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(fd, selectors.EVENT_READ)
        while len(data) < 16 and time.monotonic() < deadline:
            if child.poll() is not None or not selector.select(min(0.1, deadline - time.monotonic())):
                continue
            chunk = os.read(fd, 16 - len(data))
            if not chunk:
                return None
            data.extend(chunk)
            if data.endswith(b"\n"):
                return bytes(data)
    return None


def readiness_byte(fd: int, process: subprocess.Popen[bytes], deadline: float) -> bool:
    with selectors.DefaultSelector() as selector:
        selector.register(fd, selectors.EVENT_READ)
        while time.monotonic() < deadline:
            if process.poll() is not None:
                return False
            if selector.select(min(0.1, deadline - time.monotonic())):
                return os.read(fd, 1) == b"1"
    return False


def main(argv: list[str]) -> int:
    if len(argv) < 3 or argv[1] != "/usr/bin/bwrap":
        return 125
    try:
        info_fd = int(argv[0])
        os.fstat(info_fd)
    except (ValueError, OSError):
        return 125
    if info_fd <= 2 or not ("--unshare-all" in argv and "--share-net" in argv):
        return 125
    try:  # fds the wrapper hands to bwrap for verified binds (AGY binary, agent definition)
        bind_fds = tuple(int(argv[i + 1]) for i, a in enumerate(argv) if a in ("--ro-bind-fd", "--ro-bind-data"))
        for fd in bind_fds:
            os.fstat(fd)
    except (ValueError, IndexError, OSError):
        return 125

    resolver_fd = os.memfd_create("agy-delegate-resolver", os.MFD_ALLOW_SEALING)
    resolver = b"nameserver 10.0.2.3\n"
    os.write(resolver_fd, resolver)
    os.lseek(resolver_fd, 0, os.SEEK_SET)
    fcntl.fcntl(resolver_fd, fcntl.F_ADD_SEALS,
                fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL)
    ns_read, ns_write = os.pipe()
    go_read, go_write = os.pipe()
    exit_read, exit_write = os.pipe()
    child: subprocess.Popen[bytes] | None = None
    slirp: subprocess.Popen[bytes] | None = None
    signaled = False
    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}

    def on_signal(signum: int, _frame: object) -> None:
        nonlocal signaled
        signaled = True
        for process in (child, slirp):
            if process is not None and process.poll() is None:
                try:
                    process.send_signal(signum)
                except OSError:
                    pass

    for sig in previous:
        signal.signal(sig, on_signal)

    parent_pid = os.getpid()

    def parent_death_signal() -> None:
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(1, signal.SIGTERM, 0, 0, 0) != 0 or os.getppid() != parent_pid:
            os._exit(125)

    try:
        command = [argv[1], "--ro-bind-data", str(resolver_fd), "/etc/resolv.conf", *argv[2:]]
        child = subprocess.Popen(
            [UNSHARE, "--user", "--map-root-user", "--net", BASH, "-c", NETWORK_SCRIPT,
             "agy-network", str(ns_write), str(go_read), "--", *command],
            stdin=None, stdout=None, stderr=None, close_fds=True,
            pass_fds=(info_fd, resolver_fd, ns_write, go_read, *bind_fds), start_new_session=False,
            preexec_fn=parent_death_signal,
        )
        os.close(ns_write)
        ns_write = -1
        os.close(go_read)
        go_read = -1
        deadline = time.monotonic() + TIMEOUT_SECONDS
        line = readiness_line(ns_read, child, deadline)
        if signaled or line is None or not line.endswith(b"\n"):
            return 125
        try:
            pid_text = line[:-1].decode("ascii")
        except UnicodeError:
            return 125
        if not pid_text.isdecimal() or int(pid_text) != child.pid:
            return 125

        ready_read, ready_write = os.pipe()
        try:
            slirp = subprocess.Popen(
                [SLIRP, "--configure", "--disable-host-loopback", "--enable-sandbox",
                 "--enable-seccomp", "--ready-fd", str(ready_write), "--exit-fd", str(exit_read),
                 pid_text, "tap0"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                close_fds=True, pass_fds=(ready_write, exit_read), start_new_session=False,
            )
        finally:
            os.close(ready_write)
        os.close(exit_read)
        exit_read = -1
        if signaled or not readiness_byte(ready_read, slirp, deadline):
            return 125
        os.close(ready_read)
        ready_read = -1
        if child.poll() is not None or slirp.poll() is not None or os.write(go_write, b"1") != 1:
            return 125
        os.close(go_write)
        go_write = -1
        return child.wait()
    except (OSError, ValueError, subprocess.SubprocessError):
        return 125
    finally:
        for fd in (ns_read, ns_write, go_read, go_write, exit_read, exit_write):
            if fd >= 0:
                os.close(fd)
        if 'ready_read' in locals() and ready_read >= 0:
            os.close(ready_read)
        os.close(resolver_fd)
        if child is not None and child.poll() is None:
            terminate(child)
        terminate(slirp)
        for sig, handler in previous.items():
            signal.signal(sig, handler)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
