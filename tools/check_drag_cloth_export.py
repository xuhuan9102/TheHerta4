"""Audit exported INI/resources without Blender; optionally compile active cloth CS.

    python tools/check_drag_cloth_export.py MOD --compile --report audit.json

This checks the generated package contract. It does not certify collision-free
geometry or replace an in-game test or a replay of the generated command lists.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _audit_cross_geometry(root, sections, commands, require, prefix, visible, stride, *, cloth):
    geometry = prefix + "Geometry"
    if geometry not in sections:
        return
    total = int(require(geometry, type="RWStructuredBuffer", stride=stride)["array"])
    if total <= visible:
        raise ValueError(f"Missing cross-hash body rows: {geometry}")
    if cloth:
        component = prefix.removesuffix("Cross")
        suffix = component.removeprefix("ResourceSSMTCloth_").removesuffix("_")
        require(prefix + "Bind", type="RWStructuredBuffer", stride=stride, array=total)
        owner = "CommandListSSMTClothBind_" + suffix
        blend = component + "Blend"
    else:
        suffix = prefix.removeprefix("ResourceDragCollisionCross_").removesuffix("_")
        owner = "CustomShaderDragJiggle" + suffix
        blend = "ResourceDragJiggleBlendTyped_" + suffix
    if (root / require(blend)["filename"]).stat().st_size != total * 32:
        raise ValueError(f"Invalid cross-hash blend size: {blend}")
    require(owner)
    passes = []
    start = visible
    while start < total:
        index = len(passes)
        rows = f"{prefix}Rows{index}"
        position = f"{prefix}Position{index}"
        require(position, type="StructuredBuffer", stride=stride)
        ids = np.fromfile(root / require(rows, format="R32_UINT")["filename"], "<u4")
        if not len(ids) or start + len(ids) > total:
            raise ValueError(f"Invalid cross-hash row count: {rows}")
        name = "CustomShader" + prefix.removeprefix("Resource") + f"Gather{index}"
        dispatch = ((0 if index else visible) + len(ids) + 255) // 256
        shader = require(name, dispatch=f"{dispatch}, 1, 1")
        source = shader.get(position.lower(), "").split()
        if len(source) != 2 or source[0] != "copy":
            raise ValueError(f"Missing cross-hash Position copy: {name}")
        body = require(source[1], stride=stride)
        if "filename" in body and ids.max() >= (root / body["filename"]).stat().st_size // int(stride):
            raise ValueError(f"Cross-hash row outside Position: {rows}")
        bindings = {"cs-t28": position, "cs-t29": rows, "cs-u0": geometry}
        if cloth:
            bindings.update({"cs-u1": prefix + "Bind", "cs-t111": component + "BindInput"})
        if not all(f"{slot} = ref {ref}" in commands[name] for slot, ref in bindings.items()):
            raise ValueError(f"Invalid cross-hash binding: {name}")
        passes.append("run = " + name)
        start += len(ids)
    lines = commands[owner]
    starts = [i for i, line in enumerate(lines) if line == passes[0]]
    if len(starts) != (2 if cloth else 1) or any(lines[i:i + len(passes)] != passes for i in starts):
        raise ValueError(f"Missing cross-hash gather: {owner}")
    if cloth:
        for slot, index in enumerate(starts, 1):
            if lines[index - 3:index - 1] != [f"cs-t24 = ref {component}NativeInput", f"cs-t86 = ref {blend}"]:
                raise ValueError(f"Missing cross-hash inputs for slot {slot}: {owner}")
            if lines[index - 1] not in (f"cs-t88 = ref {component}{kind}Palette_s{slot}"
                                        for kind in ("Skin", "Effective")):
                raise ValueError(f"Invalid cross-hash palette for slot {slot}: {owner}")
    else:
        after = starts[0] + len(passes)
        if after >= len(lines) or lines[after] != f"cs-t24 = ref {geometry}":
            raise ValueError(f"Missing cross-hash collision geometry: {owner}")


def _audit_live_proxy(root, section_commands, require, component, group, rows, vertex_count):
    prefix = f"{component}_G{group}_"
    suffix = component.removeprefix("ResourceSSMTCloth_")

    def buffer(name):
        fields = require(prefix + name, format="R32G32B32A32_FLOAT")
        return np.fromfile(root / fields["filename"], "<f4")

    shader = require(f"CustomShaderSSMTClothG{group}ProxySolve_s1_{suffix}")
    source = (root / shader["cs"]).read_text("utf8")
    extra = re.search(r"(?m)^#define CROSS_BODY_COUNT (\d+)$", source)
    remote = int(extra[1]) if extra else 0
    geometry = component + ("_CrossGeometry" if remote else "_NativeInput")
    if remote:
        for resource in (geometry, component + "_CrossBind"):
            require(resource, type="RWStructuredBuffer", array=vertex_count + remote)
    definitions = dict(re.findall(r"(?m)^#define PROXY_(\w+) (\d+)$", source))
    branches, count, sides, levels = (int(definitions.get(k, 0)) for k in ("BRANCHES", "COUNT", "SIDES", "LEVELS"))
    if (branches not in (1, 2) or not 8 <= sides <= 32 or count % sides
            or not sides * 4 <= count <= 768 or levels < 2):
        raise ValueError(f"Invalid live proxy dimensions: {prefix}")
    nodes = buffer("ProxyNodes").reshape(branches, count, 2, 4)
    cuts = buffer("ProxyBody").reshape(branches, levels, sides, 3, 4)
    followers = buffer("ProxyFollowers").reshape(branches, len(rows), 3, 4)
    ids = cuts[..., 0, :].view("<u4")
    weights = cuts[..., 1, :]
    binding = followers[:, :, 0]
    if (ids.max() >= vertex_count + remote or not np.isfinite(cuts[..., 1:, :]).all()
            or weights.min() < 0 or not np.allclose(weights.sum(-1), 1, atol=2e-5)):
        raise ValueError(f"Invalid proxy body cuts: {prefix}")
    if (not np.isfinite(nodes).all() or not np.isfinite(followers).all()
            or np.any(binding[..., 0] != np.floor(binding[..., 0]))
            or np.any((binding[..., 0] < 0) | (binding[..., 0] >= count - sides))
            or np.any((binding[..., 1:] < 0) | (binding[..., 1:] > 1))
            or not np.allclose(binding[..., 3].sum(0), 1, atol=2e-5)):
        raise ValueError(f"Invalid proxy node or follower data: {prefix}")
    for slot in (1, 2):
        pose = f"{prefix}ProxyPose_s{slot}"
        contact = f"{prefix}ProxyContact_s{slot}"
        require(pose, array=branches*count*5, format="R32G32B32A32_FLOAT", type="RWBuffer")
        require(contact, array=len(rows), format="R32G32B32A32_FLOAT", type="RWBuffer")
        solve = f"CustomShaderSSMTClothG{group}ProxySolve_s{slot}_{suffix}"
        apply = f"CustomShaderSSMTClothG{group}Apply_s{slot}_{suffix}"
        require(solve, dispatch=f"{branches}, 1, 1", cs=shader["cs"])
        require(apply, dispatch=f"{(len(rows)+127)//128}, 1, 1")
        for name, bindings in (
            (solve, {"cs-t24": geometry, "cs-t28": prefix + "ProxyNodes",
                     "cs-t29": prefix + "ProxyBody", "cs-u0": pose}),
            (apply, {"cs-t24": geometry, "cs-t28": prefix + "ProxyRows", "cs-t29": prefix + "ProxyFollowers",
                     "cs-t30": pose, "cs-t82": prefix + "Config", "cs-u1": contact,
                     "cs-u0": f"{component}_Write_s{slot}"}),
        ):
            if not all(f"{key} = ref {value}" in section_commands[name] for key, value in bindings.items()):
                raise ValueError(f"Invalid live proxy binding: {name}")
        commands = section_commands[f"CommandListSSMTClothG{group}Simulate_s{slot}_{suffix}"]
        if commands[-2:] != ["run = " + solve, "run = " + apply]:
            raise ValueError(f"Missing live proxy solve before display: {prefix}")
    return {"proxy_rows": len(rows), "proxy_particles": branches*count, "proxy_branches": branches}


def _audit_proxy(root, sections, section_commands, require, component, group, vertex_count):
    prefix = f"{component}_G{group}_"
    if prefix + "ProxyTrack" not in sections and prefix + "ProxyRows" not in sections:
        return {}
    rows = np.fromfile(root / require(prefix + "ProxyRows", format="R32_UINT")["filename"], "<u4")
    if not len(rows) or rows.max() >= vertex_count or len(np.unique(rows)) != len(rows):
        raise ValueError(f"Invalid proxy display rows: {prefix}")
    if prefix + "ProxyNodes" in sections:
        if prefix + "ProxyTrack" in sections:
            raise ValueError(f"Mixed live and sampled proxies: {prefix}")
        return _audit_live_proxy(root, section_commands, require, component, group, rows, vertex_count)
    track = np.fromfile(root / require(prefix + "ProxyTrack", format="R32G32B32A32_FLOAT")["filename"], "<f4")
    entries = len(rows) * 16
    samples, remainder = divmod(len(track), entries)
    if remainder or samples < 2:
        raise ValueError(f"Invalid proxy track size: {prefix}")
    track = track.reshape(samples, len(rows), 4, 4)
    skin_weights = track[:, :, 3]
    if (not np.isfinite(track[:, :, :2]).all() or not np.isfinite(skin_weights).all()
            or np.any(skin_weights < 0) or not np.allclose(skin_weights.sum(axis=2), 1, atol=2e-5)):
        raise ValueError(f"Invalid proxy track coordinates or weights: {prefix}")
    bones = track[:, :, 2].view("<u4")
    count = min(int(require(f"{component}_SkinPalette_s{slot}")["array"]) for slot in (1, 2)) // 3
    if np.any(bones >= count):
        raise ValueError(f"Proxy track uses bones outside the skin palette: {prefix}")
    component_suffix = component.removeprefix("ResourceSSMTCloth_")
    for slot in (1, 2):
        apply = f"CustomShaderSSMTClothG{group}Apply_s{slot}_{component_suffix}"
        fields = require(apply, dispatch=f"{(len(rows) + 127) // 128}, 1, 1")
        bindings = {f"cs-t28 = ref {prefix}ProxyRows", f"cs-t29 = ref {prefix}ProxyTrack"}
        if not bindings.issubset(section_commands[apply]):
            raise ValueError(f"Proxy track shader missing input binding: {apply}")
        shader = (root / fields["cs"]).read_text("utf-8")
        if not re.search(rf"(?m)^#define PROXY_SAMPLES {samples}\s*$", shader):
            raise ValueError(f"Proxy track sample count disagrees with its shader: {prefix}")
    return {"proxy_rows": len(rows), "proxy_samples": samples}


def audit(root, *, compile_shaders=False, cloth_only=False):
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError(f"Mod directory does not exist: {root}")
    sections, commands, shaders, section_commands = {}, [], set(), {}
    inis = [p for p in root.rglob("*.ini") if "Backups" not in p.relative_to(root).parts]
    if not inis:
        raise ValueError("No exported INI found")
    files = 0
    for ini in sorted(inis):
        current = None
        text = ini.read_text("utf-8-sig")
        if cloth_only and not re.search(r"(?m)^\[(?:Resource|CustomShader)SSMTCloth", text):
            continue
        for raw in text.splitlines():
            line = raw.strip()
            if line.startswith(";"):
                continue
            if re.fullmatch(r"\[.+\]", line):
                current = line[1:-1]
                if current in sections and current.casefold() not in {"constants", "present"}:
                    raise ValueError(f"Duplicate INI section: {current}")
                sections.setdefault(current, {})
                section_commands.setdefault(current, [])
                continue
            if current is None or "=" not in line:
                continue
            key, value = (v.strip() for v in line.split("=", 1))
            sections[current][key.lower()] = value
            commands.append(line)
            section_commands[current].append(line)
            if key.lower() not in ("filename", "cs") or value.lower() == "null":
                continue
            if cloth_only and not re.match(r"(?:Resource|CustomShader)(?:SSMTCloth|Drag)", current):
                continue
            path = Path(value.strip('"'))
            path = path if path.is_absolute() else ini.parent / path
            path = path.resolve()
            if not path.is_file():
                raise ValueError(f"Missing {key} file: {path}")
            files += 1
            if key.lower() == "cs" and ("drag_cloth" in path.parts or current.startswith("CustomShaderDragCollisionCross_")):
                shaders.add(path)

    assets = 0
    for manifest in (root / "res/drag_cloth").glob("*/manifest.json"):
        data = json.loads(manifest.read_text("utf8"))
        for name, wanted in data["files"].items():
            path = (manifest.parent / name).resolve()
            if not path.is_relative_to(manifest.parent.resolve()):
                raise ValueError(f"Manifest path escapes its directory: {name}")
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != wanted:
                raise ValueError(f"Manifest hash mismatch: {path}")
            assets += 1
    command_text = "\n".join(commands)
    declared = {name.casefold() for name in sections}
    cloth_references = set()
    for line in commands:
        if re.match(r"(?:filename|cs)\s*=", line, re.IGNORECASE):
            continue
        cloth_references.update(re.findall(r"\b(?:Resource|CommandList|CustomShader)SSMTCloth\w+", line))
    undefined = sorted(ref for ref in cloth_references if ref.casefold() not in declared)
    if undefined:
        raise ValueError("Undefined cloth reference: " + ", ".join(undefined))

    def require(name, **fields):
        if name not in sections:
            raise ValueError(f"Missing resource: {name}")
        for field, wanted in fields.items():
            if sections[name].get(field) != str(wanted):
                raise ValueError(f"Resource {name}: expected {field} = {wanted}")
        return sections[name]

    garments, components, shorts = [], set(), 0
    for name, fields in sections.items():
        if not name.startswith("ResourceDragJiggleTempVB0_"):
            continue
        require(name, type="Buffer", bind_flags="unordered_access vertex_buffer", misc_flags="none")
        suffix = name.removeprefix("ResourceDragJiggleTempVB0_")
        visible = int(fields.get("array", "0"))
        if visible <= 0:
            raise ValueError("Jiggle draw buffer must declare its seeded visible capacity: " + name)
        _audit_cross_geometry(root, sections, section_commands, require,
                              f"ResourceDragCollisionCross_{suffix}_", visible, fields["stride"], cloth=False)
        native = "ResourceDragJiggleNative_" + suffix
        raw = require(native, type="Buffer", stride=4, format="R32_UINT", misc_flags="none")
        if any(field in raw for field in ("array", "byte_width", "filename")):
            raise ValueError("Jiggle native snapshot must inherit native capacity: " + native)
        seed_writer = "ResourceDragJiggleSeedWrite_" + suffix
        require(seed_writer, stride=4, format="R32_UINT")
        seed = "CustomShaderDragSeed" + suffix
        require(seed, x115=visible*int(fields["stride"])//4)
        for binding in ("cs-t0 = ref " + native, "cs-u0 = ref " + seed_writer):
            if binding not in section_commands[seed]:
                raise ValueError("Jiggle seed missing binding: " + binding)
        solved = "ResourceDragJiggleSolved_" + suffix
        writer = "ResourceDragJiggleWrite_" + suffix
        require(solved, type="RWStructuredBuffer", stride=fields["stride"], array=visible, bind_flags="shader_resource unordered_access")
        require(writer, stride=4, format="R32_FLOAT")
        publisher = "CustomShaderDragPublish" + suffix
        require(publisher)
        for binding in ("cs-t24 = ref " + solved, "cs-u0 = ref " + writer):
            if binding not in section_commands[publisher]:
                raise ValueError(f"Jiggle publisher missing binding: {binding}")
        if not re.search(rf"(?im)^{re.escape(writer)}\s*=\s*ref\s+{re.escape(name)}\s*$", command_text):
            raise ValueError("Jiggle publisher must write the draw buffer: " + name)
    for name, fields in list(sections.items()):
        match = re.fullmatch(r"(ResourceSSMTCloth_.+)_G(\d+)_Config", name)
        if not match:
            continue
        component, group = match.groups()
        prefix = f"{component}_G{group}_"
        path = Path(fields["filename"])
        path = path if path.is_absolute() else root / path
        config = np.fromfile(path, "<f4").reshape(-1, 4)
        if len(config) < 16 or not np.isfinite(config).all():
            raise ValueError(f"Invalid garment config: {name}")
        p, v = (int(x) for x in config[0, :2])
        if not (0 < p <= 2450 and v > 0) or (v < p and prefix + "ProxyNodes" not in sections):
            raise ValueError(f"Invalid proxy/display counts: {name}")
        sliding = bool(config[14, 3] == 2)
        shorts += int(sliding)
        proxy = _audit_proxy(root, sections, section_commands, require, component, group, v)
        if proxy.get("proxy_particles", p) != p:
            raise ValueError(f"Live proxy count disagrees with config: {name}")
        if "proxy_particles" not in proxy:
            mix = require(prefix + "SkinMix", format="R32_FLOAT")
            mix_path = Path(mix["filename"])
            mix_path = mix_path if mix_path.is_absolute() else root / mix_path
            values = np.fromfile(mix_path, "<f4")
            if len(values) != p or not np.isfinite(values).all() or np.any((values < 0) | (values > 1)):
                raise ValueError(f"Invalid leg mix field: {prefix}")
            for slot in (1, 2):
                for tag, count in (("FrozenMesh", p), ("FrozenDisplay", v)):
                    require(prefix + f"{tag}_s{slot}", array=count, format="R32G32B32A32_FLOAT")
                if sliding:
                    require(prefix + f"ShortsBinding_s{slot}", array=p*17, format="R32G32B32A32_FLOAT")
                for tag in ("Particles", "Weights"):
                    require(prefix + f"{tag}_s{slot}", array=p, stride=32, type="RWStructuredBuffer")
        garments.append(dict(group=int(group), particles=p, vertices=v, shorts=sliding, **proxy))
        if component in components:
            continue
        components.add(component)
        _audit_cross_geometry(root, sections, section_commands, require,
                              component + "_Cross", v, require(component + "_NativeInput")["stride"], cloth=True)
        for slot in (1, 2):
            output = component + f"_Output_s{slot}"
            fields = require(output, array=v, bind_flags="unordered_access vertex_buffer", misc_flags="none")
            stride = int(fields["stride"])
            require(component + "_NativeInput", type="StructuredBuffer", stride=stride)
            require(component + "_DetectInput", type="StructuredBuffer", stride=16)
            for tag, fmt in (("Write", "R32_FLOAT"), ("SeedWrite", "R32_UINT")):
                alias = component + f"_{tag}_s{slot}"
                require(alias, stride=4, format=fmt)
                pattern = rf"(?im)^{re.escape(alias)}\s*=\s*(\w+)\s+{re.escape(output)}\s*$"
                modes = re.findall(pattern, command_text)
                assignments = re.findall(rf"(?im)^{re.escape(alias)}\s*=\s*(\w+)\b", command_text)
                if not modes or any(mode.lower() != "ref" for mode in assignments):
                    raise ValueError(f"Output alias must reference the draw buffer: {alias}")
    if garments and not assets:
        raise ValueError("Cloth resources have no ownership manifest")
    compiled = 0
    if compile_shaders:
        if sys.platform != "win32":
            raise ValueError("D3D11 shader compilation requires Windows")
        from tools.check_drag_cloth import GPU

        gpu = GPU()
        try:
            for path in sorted(shaders):
                gpu.shader(path)
                compiled += 1
        finally:
            gpu.release()
    return dict(
        passed=True, ini_files=len(inis), referenced_files=files,
        owned_assets=assets, components=len(components), garments=garments,
        cloth_references=len(cloth_references),
        shorts=shorts, active_cloth_shaders=len(shaders), compiled_shaders=compiled,
        geometry_certified=False,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mod", type=Path)
    parser.add_argument("--compile", action="store_true", dest="compile_shaders")
    parser.add_argument("--cloth-only", action="store_true", help="Check cloth and drag paths in the host INI")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    try:
        result = audit(args.mod, compile_shaders=args.compile_shaders, cloth_only=args.cloth_only)
    except (ValueError, OSError, KeyError, RuntimeError) as error:
        result = dict(passed=False, error=str(error))
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.report:
        args.report.write_text(text + "\n", "utf8")
    print(text)
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
