"""Report whether a RUNNING process holds the current $HERMES_HOME/.env values.

Ground truth for "did the live gateway pick up the new key?" on Windows: reads
the target process's own environment block out of its PEB. No psutil, no
admin rights against a same-user process, and it never prints a secret value —
only booleans and fingerprints.

Usage:
    python read-process-env.py                 # gateway pid from gateway.pid
    python read-process-env.py 33808
    python read-process-env.py 33808 NEBIUS_API_KEY OPENAI_API_KEY

Exit code 0 when every requested var in the target process equals the .env
value, 1 when any differs (stale key -> the process needs a restart), 2 when
the env block could not be read (wrong pid / different user / not Windows).
"""
import ctypes
import hashlib
import json
import os
import pathlib
import struct
import sys

HERMES_HOME = pathlib.Path(os.environ.get("HERMES_HOME", pathlib.Path.home() / ".hermes"))


def mask(value):
    return f"{len(value)} chars, sha256:{hashlib.sha256(value.encode()).hexdigest()[:16]}"


def read_env_file(path):
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, _, v = line.partition("=")
            out[k.strip()] = v.strip().strip('"')
    return out


def gateway_pid():
    try:
        return int(json.loads((HERMES_HOME / "gateway.pid").read_text())["pid"])
    except Exception:
        return None


def remote_env(pid):
    """Return the target process's environment as {name: value}, or None."""
    if not sys.platform.startswith("win"):
        # POSIX: /proc is authoritative and much simpler than the Windows PEB walk.
        try:
            raw = pathlib.Path(f"/proc/{pid}/environ").read_bytes()
        except Exception:
            return None
        env = {}
        for chunk in raw.split(b"\0"):
            if b"=" in chunk:
                k, _, v = chunk.partition(b"=")
                env[k.decode("utf-8", "replace")] = v.decode("utf-8", "replace")
        return env

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ntdll = ctypes.WinDLL("ntdll")
    handle = k32.OpenProcess(0x0410, False, pid)  # QUERY_INFORMATION | VM_READ
    if not handle:
        return None

    def rpm(addr, size):
        buf = ctypes.create_string_buffer(size)
        got = ctypes.c_size_t(0)
        ok = k32.ReadProcessMemory(handle, ctypes.c_void_p(addr), buf, size, ctypes.byref(got))
        return buf.raw[: got.value] if ok else None

    try:
        # PROCESS_BASIC_INFORMATION is 48 bytes on x64; PebBaseAddress sits at 8.
        pbi = ctypes.create_string_buffer(48)
        ret = ctypes.c_ulong()
        status = ntdll.NtQueryInformationProcess(handle, 0, pbi, 48, ctypes.byref(ret))
        if status != 0:
            return None
        peb = struct.unpack_from("<Q", pbi.raw, 8)[0]

        peb_blob = rpm(peb, 0x40)
        if not peb_blob:
            return None
        params = struct.unpack_from("<Q", peb_blob, 0x20)[0]  # PEB->ProcessParameters

        params_blob = rpm(params, 0x600)
        if not params_blob:
            return None

        # RTL_USER_PROCESS_PARAMETERS.Environment is an UNICODE_STRING; the exact
        # offset moves between builds, so probe the plausible window for the one
        # that actually points at an env block.
        block = None
        for off in range(0x60, 0xA0, 8):
            length = struct.unpack_from("<H", params_blob, off)[0]
            ptr = struct.unpack_from("<Q", params_blob, off + 8)[0]
            if not (0 < length < 300_000 and ptr > 0x10000):
                continue
            data = rpm(ptr, length)
            if data and (b"N\x00E\x00B\x00I\x00U\x00S" in data or b"P\x00A\x00T\x00H\x00" in data):
                block = data
                break
        if block is None:
            return None

        env = {}
        for entry in block.decode("utf-16-le", "ignore").split("\x00"):
            if "=" in entry:
                k, _, v = entry.partition("=")
                env[k] = v
        return env
    finally:
        k32.CloseHandle(handle)


def main(argv):
    pid = int(argv[1]) if len(argv) > 1 else gateway_pid()
    if not pid:
        print("no pid given and gateway.pid unreadable")
        return 2

    wanted = argv[2:] or [
        "NEBIUS_API_KEY",
        "OPENAI_API_KEY",
        "DEEPSEEK_API_KEY",
        "OPENROUTER_API_KEY",
        "ANTHROPIC_API_KEY",
        "XAI_API_KEY",
        "GOOGLE_API_KEY",
    ]
    disk = read_env_file(HERMES_HOME / ".env")
    env = remote_env(pid)
    if env is None:
        print(f"could not read the environment of pid {pid}")
        return 2

    print(f"pid {pid}")
    stale = False
    for name in wanted:
        if name not in disk:
            continue
        live = env.get(name)
        if live is None:
            print(f"{name}: absent from the live process")
            stale = True
        elif live == disk[name]:
            print(f"{name}: matches .env ({mask(live)})")
        else:
            print(f"{name}: STALE - live {mask(live)} != .env {mask(disk[name])}")
            stale = True
    print("verdict:", "STALE - restart the process" if stale else "live process holds the .env values")
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
