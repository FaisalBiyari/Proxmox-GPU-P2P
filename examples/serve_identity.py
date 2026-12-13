# SPDX-License-Identifier: MIT
"""Linux process/socket identity checks for the local readiness probe.

A trusted launcher/supervisor supplies the identity out of band. This is
not cryptographic authentication or isolation against root/the serving UID.
"""
import os
from pathlib import Path
import re
import socket
import sys
import time
import uuid

PROC = Path("/proc")


class Refuse(RuntimeError):
    pass


def require(ok, reason):
    if not ok:
        raise Refuse(reason)


def boot_id(proc=PROC):
    value = (proc / "sys/kernel/random/boot_id").read_text().strip()
    try:
        parsed = uuid.UUID(value)
    except ValueError as exc:
        raise Refuse("invalid Linux boot identity") from exc
    require(str(parsed) == value and parsed.int != 0, "invalid Linux boot identity")
    return value


def identity(value):
    require(isinstance(value, str) and len(value) <= 80, "invalid server identity")
    match = re.fullmatch(r"([0-9a-f-]{36}):([1-9][0-9]{0,9}):([1-9][0-9]{0,19})", value)
    require(match is not None, "invalid server identity; expected boot-id:pid:start-ticks")
    boot, pid, ticks = match.groups()
    try:
        parsed = uuid.UUID(boot)
    except ValueError as exc:
        raise Refuse("invalid server boot identity") from exc
    require(str(parsed) == boot and parsed.int != 0 and int(pid) <= 0x7fffffff
            and int(ticks) <= 0xffffffffffffffff, "invalid server identity")
    return boot, int(pid), int(ticks)


def start_ticks(stat_text, pid):
    # comm can contain spaces, parentheses, or newlines. The final ') '
    # terminates it; the remaining fields start at field 3 (state).
    head, sep, tail = stat_text.rpartition(") ")
    fields = tail.split()
    require(sep and head.startswith(f"{pid} (") and len(fields) >= 20
            and len(fields[0]) == 1 and fields[0] not in ("Z", "X", "x")
            and re.fullmatch(r"[1-9][0-9]{0,19}", fields[19]),
            "invalid or exited server process")
    ticks = int(fields[19])
    require(ticks <= 0xffffffffffffffff, "invalid server start ticks")
    return ticks


def process_identity(pid, uid, proc=PROC):
    require(type(pid) is int and 0 < pid <= 0x7fffffff and type(uid) is int and uid > 0,
            "require a dedicated unprivileged server process")
    root = proc / str(pid)
    first = start_ticks((root / "stat").read_text(), pid)
    status = (root / "status").read_text()
    uids = [line.split()[1:] for line in status.splitlines() if line.startswith("Uid:")]
    require(len(uids) == 1 and uids[0] == [str(uid)] * 4,
            "server process does not have the expected real/effective/saved/filesystem UID")
    require(os.readlink(root / "ns/net") == os.readlink(proc / "self/ns/net"),
            "server is not in this network namespace")
    boot = boot_id(proc)
    require(start_ticks((root / "stat").read_text(), pid) == first,
            "server process changed while checking identity")
    return f"{boot}:{pid}:{first}"


def assert_process(expected, uid, proc=PROC):
    _, pid, _ = identity(expected)
    require(process_identity(pid, uid, proc) == expected,
            "server process identity changed (PID, start ticks or boot)")
    return pid


def tcp_endpoint(address):
    host, port = address
    require(host == "127.0.0.1" and type(port) is int and 0 < port <= 65535,
            "readiness check requires IPv4 loopback")
    packed = int.from_bytes(socket.inet_aton(host), sys.byteorder)
    return f"{packed:08X}:{port:04X}"


def established_inode(lines, local, remote):
    matches = []
    for index, line in enumerate(lines):
        require(index < 100000, "TCP table exceeds readiness inspection bound")
        fields = line.split()
        if len(fields) < 4 or fields[1:3] != [local, remote] or fields[3] != "01":
            continue
        require(len(fields) >= 10 and re.fullmatch(r"[0-9]{1,20}", fields[9]),
                "malformed established TCP record")
        inode = int(fields[9])
        if inode:
            matches.append(inode)
    require(len(matches) <= 1, "ambiguous established server socket")
    return matches[0] if matches else None


def socket_inode(pid, local, remote, proc):
    with (proc / str(pid) / "net/tcp").open(encoding="ascii") as table:
        return established_inode(table, local, remote)


def owns_socket(pid, inode, proc):
    target = f"socket:[{inode}]"
    for index, fd in enumerate((proc / str(pid) / "fd").iterdir()):
        require(index < 65536, "server descriptor table exceeds readiness inspection bound")
        try:
            if os.readlink(fd) == target:
                return True
        except FileNotFoundError:
            # Unrelated descriptors can close during the enumeration.
            continue
    return False


def verify_connected(sock, expected, uid, *, proc=PROC, timeout=5.0):
    """Check the exact accepted TCP socket before sending any HTTP bytes.

    A connected but not yet accepted socket may have inode zero; allow a
    bounded wait without writing to it. Never reconnect inside this check.
    """
    require(sock.family == socket.AF_INET, "require IPv4 TCP")
    local = tcp_endpoint(sock.getpeername())  # server endpoint
    remote = tcp_endpoint(sock.getsockname())  # this connection's client endpoint
    deadline = time.monotonic() + timeout
    while True:
        pid = assert_process(expected, uid, proc)
        inode = socket_inode(pid, local, remote, proc)
        if inode and owns_socket(pid, inode, proc):
            require(socket_inode(pid, local, remote, proc) == inode,
                    "server socket changed during verification")
            assert_process(expected, uid, proc)
            return
        require(time.monotonic() < deadline,
                "connected socket not owned by the independently identified server")
        time.sleep(0.025)
