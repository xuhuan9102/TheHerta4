"""Prewarm one exact TheHerta4 bone physics shader without launching Blender.

Run on Windows with Blender's bundled python.exe (numpy required).
Default is read-only (--compile opts into one bounded low-priority compile).
This never opens a .blend or changes the HLSL, game, or loader.
"""
from argparse import ArgumentParser
from datetime import datetime, timezone
from importlib import import_module
from pathlib import Path
from types import ModuleType
import ctypes as ct
import hashlib
import json
import os
import struct
import subprocess
import sys
from time import monotonic, sleep

ROOT = Path(__file__).resolve().parents[1]
CREATE_NO_WINDOW = 0x08000000
IDLE_PRIORITY_CLASS = 0x40
BACKGROUND_BEGIN = 0x00100000


def report(event, **details):
    print(json.dumps(dict(event=event, at=datetime.now(timezone.utc).isoformat(), **details)), flush=True)


def exact_native(variant):
    # Only load the production Blender-independent common modules. The
    # add-on __init__ registers Blender UI and is not needed to produce DXBC.
    prefix = "_ssmt4_exact_prewarm"
    if prefix not in sys.modules:
        module = ModuleType(prefix)
        module.__path__ = [str(ROOT)]
        sys.modules[prefix] = module
    driver = import_module(prefix + ".common.zzmi_bone_physics_preview_dx11")
    solver = import_module(prefix + ".common.zzmi_bone_physics")
    # Variant selection uses only these fields from actual packed data:
    # actor/link counts, the nonzero compound table pointer, and self footer.
    # A minimum variant selector, never fed to the solver as runtime data.
    rows = [struct.pack("<4f", 2., 0., 1., 3.)] + [bytes(16)] * 8
    if variant == "compound-self":
        start = len(rows)
        rows.extend((struct.pack("<4f", 0., 1., 0., 0.),
                     struct.pack("<4f", solver.SELF_TAG, start, 1., solver.SELF_END_TAG)))
    assets = (("bodies", bytes(2 * 80)), ("followers", b""), ("state", b""), ("drag", b""), ("joint", b"".join(rows)))
    source = driver._shader_source(assets)
    compiler = driver._compiler_digest()
    directory = driver._cache_directory()
    if driver._FLAGS != 0 or directory is None or compiler is None:
        raise RuntimeError("Exact flags=0, compiler fingerprint and local preview cache are required")
    key = driver._cache_key(source, compiler)
    return driver, source, directory / (key.hex() + ".dxbc"), key, compiler


def describe(driver, source, path, key, compiler):
    payload = driver._read_bytecode(path, key)
    return dict(source_sha256=hashlib.sha256(source).hexdigest(), compiler_sha256=compiler.hex(),
                cache_key=key.hex(), bytecode_sha256=None if payload is None else hashlib.sha256(payload).hexdigest(),
                bytes=None if payload is None else len(payload), cached=payload is not None)


class FileTime(ct.Structure):
    _fields_ = [("low", ct.c_uint32), ("high", ct.c_uint32)]

    def value(self):
        return self.low + (self.high << 32)


def get_cpu_times():
    times = FileTime(), FileTime(), FileTime()
    get = ct.WinDLL("kernel32", use_last_error=True).GetSystemTimes
    get.argtypes, get.restype = (ct.POINTER(FileTime),) * 3, ct.c_int
    if not get(*(ct.byref(t) for t in times)):
        raise OSError(ct.get_last_error(), "Can't read aggregate CPU counters")
    return tuple(t.value() for t in times)


def busy(before, after):
    idle, kernel, user = (new - old for old, new in zip(before, after))
    return (1 - idle / (kernel + user)) if kernel + user > 0 else 0.


def set_background():
    dll = ct.WinDLL("kernel32", use_last_error=True)
    current = dll.GetCurrentProcess
    current.argtypes, current.restype = (), ct.c_void_p
    change = dll.SetPriorityClass
    change.argtypes, change.restype = (ct.c_void_p, ct.c_uint32), ct.c_int
    query = dll.GetPriorityClass
    query.argtypes, query.restype = (ct.c_void_p,), ct.c_uint32
    handle = current()
    if not change(handle, IDLE_PRIORITY_CLASS) or not change(handle, BACKGROUND_BEGIN):
        raise OSError(ct.get_last_error(), "Can't guarantee low-priority background compilation")
    if query(handle) not in (IDLE_PRIORITY_CLASS, 0x4000):  # idle or below-normal process class
        raise RuntimeError("Other software raised the compiler process priority; not compiling")


def worker(args):
    set_background()
    native, source, path, key, compiler = exact_native(args.variant)
    previous = describe(native, source, path, key, compiler)
    if previous["cached"]:
        report("cache_hit", **previous)
        return 0
    begin = monotonic()
    calls = []
    def status(phase):
        if phase == "compiling":
            calls.append(phase)
        report(phase)
    result = native._compile_cached(source, status)
    after = describe(native, source, path, key, compiler)
    if not after["cached"] or hashlib.sha256(result).hexdigest() != after["bytecode_sha256"]:
        raise RuntimeError("Compiler returned a shader but exact disk cache was not verified")
    report("cache_ready", compile_calls=len(calls), elapsed_s=round(monotonic()-begin, 3), **after)
    return 0


def supervise(args):
    native, source, path, key, compiler = exact_native(args.variant)
    exact = describe(native, source, path, key, compiler)
    report("cache_status", variant=args.variant, flags=0, target="cs_5_0", **exact)
    if exact["cached"] or not args.compile:
        return 0 if exact["cached"] else 2
    samples = []
    previous = get_cpu_times()
    for _ in range(3):
        sleep(1.)
        now = get_cpu_times()
        samples.append(busy(previous, now))
        previous = now
    report("contention_preflight", cpu_pct=[round(x*100, 1) for x in samples])
    if min(samples) >= .85:
        report("not_started", reason="host CPU busy for three samples")
        return 3

    env = os.environ.copy()
    env["OPENBLAS_NUM_THREADS"] = env["OMP_NUM_THREADS"] = "1"
    started = monotonic()
    child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--variant", args.variant, "--worker"],
                             creationflags=CREATE_NO_WINDOW | IDLE_PRIORITY_CLASS, env=env,
                             stdout=sys.stdout, stderr=sys.stderr)
    report("worker_started", pid=child.pid, timeout_s=args.timeout)
    samples = []
    previous = get_cpu_times()
    reason = None
    deadline = started + args.timeout
    try:
        while child.poll() is None:
            remaining = deadline - monotonic()
            if remaining <= 0:
                reason = "hard timeout"
                break
            sleep(min(4., remaining))
            now = get_cpu_times()
            samples = (samples + [busy(previous, now)])[-4:]
            previous = now
            if len(samples) == 4 and min(samples) >= .85:
                reason = "host CPU busy for four samples"
                break
    except BaseException:
        reason = "supervisor interrupted"
        raise
    finally:
        if child.poll() is None:
            # End only the dedicated compiler process we launched ourselves.
            child.terminate()
            child.wait(timeout=10)
        if reason:
            report("worker_stopped", reason=reason, elapsed_s=round(monotonic()-started, 3),
                   cpu_pct=[round(x*100, 1) for x in samples])
    if reason:
        return 4
    if child.returncode:
        return child.returncode
    final = describe(native, source, path, key, compiler)
    if not final["cached"]:
        raise RuntimeError("Verified formal on-disk cache missing")
    report("verified_on_disk", variant=args.variant, **final)
    return 0


def main():
    if sys.platform != "win32":
        raise SystemExit("This requires Windows Direct3D 11.")
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--variant", choices=("compound", "compound-self"), default="compound")
    parser.add_argument("--compile", action="store_true", help="Start one exact low-priority cache build if missing")
    parser.add_argument("--timeout", type=int, default=720, choices=range(30, 1201), metavar="30..1200",
                        help="maximum supervised work in seconds (default 720)")
    parser.add_argument("--worker", action="store_true", help="internal worker")
    args = parser.parse_args()
    if args.worker:
        return worker(args)
    return supervise(args)


if __name__ == "__main__":
    raise SystemExit(main())
