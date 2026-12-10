"""Audit an exported ZZMI mod folder: physics shader pairing and buffer layout."""

import struct
import sys
from pathlib import Path

SECTION = "["
FLAG = "flags = optimization_level1"


def sections(text):
    """Split an ini into {name: body} with the bracketed headers removed."""
    found, name, lines = {}, None, []
    for line in text.splitlines():
        if line.startswith(SECTION) and line.rstrip().endswith("]"):
            if name is not None:
                found[name] = "\n".join(lines)
            name, lines = line.strip()[1:-1], []
        elif name is not None:
            lines.append(line)
    if name is not None:
        found[name] = "\n".join(lines)
    return found


def setting(body, key):
    for line in body.splitlines():
        if line.strip().startswith(key + " ="):
            return line.split("=", 1)[1].strip()
    return None


def compute_bytecode(blob):
    if len(blob) < 32 or blob[:4] != b"DXBC" or struct.unpack_from("<I", blob, 24)[0] != len(blob):
        return False, "not a DXBC blob"
    chunks = struct.unpack_from("<I", blob, 28)[0]
    if chunks > (len(blob) - 32) // 4:
        return False, "chunk table out of range"
    for offset in struct.unpack_from(f"<{chunks}I", blob, 32):
        if offset + 12 <= len(blob) and blob[offset:offset + 4] in (b"SHEX", b"SHDR"):
            token = struct.unpack_from("<I", blob, offset + 8)[0]
            if (token >> 16) == 5 and (token & 0xFF) == 0x50:
                return True, "cs_5_0"
            return False, f"unexpected token 0x{token:08x}"
    return False, "no SHEX/SHDR chunk"


def check_shader(ini, root, problems, report):
    for name, body in sections(ini).items():
        if not name.startswith("CustomShaderSSMTBonePhysics") or name.endswith("Preview0"):
            continue
        target = setting(body, "cs")
        if not target:
            problems.append(f"{name}: missing cs")
            continue
        source = root / target
        if not source.exists():
            problems.append(f"{name}: {target} missing")
            continue
        cache = source.with_suffix(".cs_5_0.0.bin")
        if not cache.exists():
            problems.append(f"{name}: {cache.name} missing (game would compile in-process)")
            continue
        if cache.stat().st_mtime_ns != source.stat().st_mtime_ns:
            problems.append(f"{name}: {cache.name} mtime differs from the shader source")
        ok, detail = compute_bytecode(cache.read_bytes())
        if not ok:
            problems.append(f"{name}: {cache.name} invalid ({detail})")
        elif FLAG not in body:
            problems.append(f"{name}: flags must be optimization_level1 to match the cache")
        else:
            report.append(f"{name}: {source.name} + {cache.name} {detail} {cache.stat().st_size} bytes")


def check_joints(ini, root, problems, report):
    body = sections(ini).get("ResourceSSMTBonePhysicsJointOptions")
    if body is None:
        return
    path = root / (setting(body, "filename") or "")
    if not path.is_file():
        problems.append(f"JointOptions buffer missing: {path.name}")
        return
    blob = path.read_bytes()
    if len(blob) % 16:
        problems.append(f"JointOptions buffer is {len(blob)} bytes, not a whole float4 row")
        return
    rows = struct.unpack_from(f"<{len(blob) // 16 * 4}f", blob)
    count, links, stride, table = (int(round(v)) for v in rows[:4])
    report.append(f"JointOptions: {len(blob) // 16} rows, {count} bodies, {links} links, stride {stride}")
    if stride not in (4, 6):
        problems.append(f"JointOptions stride {stride} is neither 4 nor 6")
    if 2 + count * stride > len(blob) // 16:
        problems.append("JointOptions header promises more body rows than the buffer holds")
    for index in range(count):
        base = (2 + index * stride) * 4
        twist, gap, deep, groups = rows[base:base + 4]
        static, sliding, bounce, collide = rows[base + 4:base + 8]
        lower, upper = rows[base + 8:base + 12], rows[base + 12:base + 16]
        if not 1.0 <= groups <= 65535.0:
            problems.append(f"body {index}: group mask {groups} outside 1..65535")
        if not 1.0 <= collide <= 65535.0:
            problems.append(f"body {index}: collision mask {collide} outside 1..65535")
        if not 0.0 <= bounce <= 1.0:
            problems.append(f"body {index}: restitution {bounce} outside 0..1")
        if sliding < 0.0 or static < 0.0:
            problems.append(f"body {index}: negative friction {static}/{sliding}")
        if any(lo > hi for lo, hi in zip(lower[:3], upper[:3])):
            problems.append(f"body {index}: linear limit lower {lower[:3]} above upper {upper[:3]}")
    if table and table * 4 + 12 * count > len(rows):
        problems.append(f"compound table {table} does not fit {count} body records")


def main(argv):
    root = Path(argv[1] if len(argv) > 1 else ".").resolve()
    ini_paths = sorted(root.glob("*.ini"))
    if not ini_paths:
        print(f"no ini under {root}")
        return 2
    failures = 0
    for ini_path in ini_paths:
        ini = ini_path.read_text(encoding="utf-8", errors="replace")
        if "SSMTBonePhysics" not in ini:
            continue
        problems, report = [], []
        check_shader(ini, root, problems, report)
        check_joints(ini, root, problems, report)
        if "sweep =" in ini or "SSMT_PHYSICS_COMPOUND" in ini:
            problems.append("stale continuous-collision or compound marker in the ini")
        print(f"\n=== {ini_path.name} ===")
        for line in report:
            print("  ok   " + line)
        for line in problems:
            print("  FAIL " + line)
        print("  result:", "clean" if not problems else f"{len(problems)} problem(s)")
        failures += len(problems)
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
