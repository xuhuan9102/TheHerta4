"""DX11 commands and assets shared by the two object-ablation modes."""

from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
import re

import numpy as np

from .dissolve_ini import CONTROL_FLAG, CONTROL_PARAMETER, CONTROL_SLOT, TTL_DRAW, TTL_TEXTURE, scoped_lines
from .ini_scope import find_sections, mesh_ib_key

SHADER_FOLDER = Path(__file__).resolve().parents[1] / "Toolset" / "object_dissolve"
TEX_REGISTER = CONTROL_SLOT.split("-")[1]
TTL_CONTROL = "$\\TTL\\"
GLOW_DRAW = re.compile(r"\s*run\s*=\s*CommandList(?:Geo)?GlowFXRun\S*\s*$", re.I)
GLOW_PREP = re.compile(r"\s*run\s*=\s*CommandListGeoGlowPrepareTTL\S*\s*$", re.I)
LOD_SUFFIX = re.compile(r"_lod\d+$", re.I)


def _indent(line):
    return line[:len(line) - len(line.lstrip())]


def _field(lines, field):
    prefix = re.compile(rf"\s*{re.escape(field)}\s*=\s*(.+)", re.I)
    return next((match[1].strip() for line in lines if (match := prefix.fullmatch(line))), "")


def _texture(pixel_format, size):
    return ["type = Texture2D", f"width = {size}", f"height = {size}",
            f"format = {pixel_format}", "mips = 1", "array = 1", "msaa = 1", "msaa_quality = 0",
            "bind_flags = shader_resource unordered_access"]


def _save(resource, binding):
    return [f"{resource} = ref {binding}"]


def _restore(resource, binding):
    return [f"{binding} = ref {resource}", f"{resource} = null"]


@dataclass
class PeelGeometry:
    indices: np.ndarray
    depths: np.ndarray
    outputs: list = field(default_factory=list)


class DrawEffect:
    def __init__(self, root, tag, mode, settings, *, parallel=False):
        self.root = Path(root)
        self.tag = tag
        self.mode = mode
        self.settings = settings
        self.parallel = parallel
        self.sections = {}
        self.assets = {}
        self.constants = []
        self.present = []
        self.unbound = set()
        self.count = 0
        self.coverage_masks = {}
        self.peel_groups = defaultdict(dict)

    def asset(self, name, data):
        relative = f"res/object_dissolve/{self.tag}/{name}"
        self.assets[relative] = data
        return relative

    def shader(self, name, defines=""):
        return self.asset(name, defines.encode() + (SHADER_FOLDER / name).read_bytes())

    def wrap(self, block, offset, draws, ib, switch_group, section_name, sections, progress,
             reverse, active, gate_line, visible):
        block = block[:]
        if gate_line is not None:
            block[gate_line] = _indent(block[gate_line]) + f"if {visible}"
        stem = f"SSMTDissolve_{self.tag}_{self.count}"
        color_only = None
        if self.mode == "PEEL":
            if len({draw.args for draw in draws}) != 1:
                return None
            if any(draw.callee and not draw.callee.startswith("commandlist") for draw in draws):
                return None
            wrap = self._peel(stem, draws[0], ib, section_name, sections, switch_group, progress, reverse)
        else:
            ttl = any(draw.is_ttl for draw in draws)
            wrap = self._dissolve(stem, progress, ttl)
            if ttl and any(GLOW_DRAW.fullmatch(line) for line in block):
                # TTL resets its call variables before the glow replay. Keep
                # the combined mask that GlowFX captured during preparation.
                color_only = self._dissolve(stem + "Glow", progress, False)
        if wrap is None:
            return None
        self.count += 1
        before, after = wrap
        primary = {draw.line - offset: draw for draw in draws}
        sites = set(primary)
        sites.update(i for i, line in enumerate(block) if GLOW_DRAW.fullmatch(line))
        # GlowFX snapshots the TTL opacity texture during preparation. Restore that alias
        # independently before the next mesh while leaving the library's own draw in place.
        sites.update(i for i, line in enumerate(block) if GLOW_PREP.fullmatch(line))
        for site in sorted(sites, reverse=True):
            base_indent = _indent(block[site])
            draw = primary.get(site)
            if self.mode == "PEEL" and draw and draw.callee:
                name = f"CommandList{stem}TTL{site}"
                # Some generated command lists bind a live, deformed VB0 internally.
                # Expand it at the actual library call, after that binding.
                self.sections[name] = self._wrap_ttl_callee(sections[draw.callee], before, after)
                original_call = block[site].strip()
                block[site:site + 1] = [
                    f"{base_indent}if {active}", f"{base_indent}    run = {name}",
                    f"{base_indent}else", f"{base_indent}    {original_call}", f"{base_indent}endif",
                ]
                continue
            if self.mode == "PEEL" and GLOW_PREP.fullmatch(block[site]):
                continue
            bind, restore = color_only if color_only and GLOW_DRAW.fullmatch(block[site]) else (before, after)
            restore = list(restore)
            if self.mode == "DISSOLVE" and self.settings["edge_strength"] and any(
                draw.line - offset == site and not draw.is_ttl for draw in draws
            ) and block[site].strip().lower().startswith("drawindexed"):
                restore = [self._edge(stem, block[site].strip()), *restore]
            block[site:site + 1] = [
                *scoped_lines(base_indent, active, bind),
                block[site],
                *scoped_lines(base_indent, active, restore),
            ]
        return block

    @staticmethod
    def _wrap_ttl_callee(lines, before, after):
        wrapped = []
        for line in lines:
            if line.strip().lower() == f"run = {TTL_DRAW}":
                indent = _indent(line)
                wrapped.extend([*(indent + item for item in before), line,
                                *(indent + item for item in after)])
            else:
                wrapped.append(line)
        return wrapped

    def _save_params(self, *params):
        save, restore = [], []
        for param in params:
            name = f"$ssmt_dissolve_{self.tag}_save_{param}"
            declaration = f"global {name}"
            if declaration not in self.constants:
                self.constants.append(declaration)
            save.append(f"{name} = {param}")
            restore.append(f"{param} = {name}")
        return save, restore

    def _pixel_regex(self):
        name = f"ShaderRegexSSMTDissolve_{self.tag}"
        self.sections[name] = ["shader_model = ps_5_0", "temps = dissolveCtl dissolveUV dissolveSize"]
        self.sections[f"{name}.Pattern"] = [
            rf"(?m)\A(?![\s\S]*?^dcl_resource_\w+[^\r\n]*\b{TEX_REGISTER}\b)"
            r"(?=[\s\S]*?^//[ \t]+TEXCOORD[ \t]+0[ \t]+xy[zw]*[ \t]+(?<uv>\d+)"
            r"[ \t]+NONE[ \t]+float[ \t]+xy)"
            r"(?=[\s\S]*?^dcl_input_ps linear(?: \w+)* v\k<uv>\.xy[zw]*\r?$)"
            r"(?<head>[\s\S]*?^ps_5_0\r?\n(?:^dcl_[^\r\n]*\r?\n)*)",
        ]
        self.sections[f"{name}.InsertDeclarations"] = [
            "dcl_resource_texture1d (float,float,float,float) t120",
            f"dcl_resource_texture2d (float,float,float,float) {TEX_REGISTER}",
        ]
        self.sections[f"{name}.Pattern.Replace"] = ["${head}", *(line + r"\n" for line in (
            "ld_indexable(texture1d)(float,float,float,float) ${dissolveCtl}.x, l(508, 0, 0, 0), t120.xxxx",
            f"eq ${{dissolveCtl}}.x, ${{dissolveCtl}}.x, l({CONTROL_FLAG}.0)",
            "if_nz ${dissolveCtl}.x",
            f"resinfo_indexable(texture2d)(float,float,float,float)_uint ${{dissolveSize}}.xy, l(0), {TEX_REGISTER}.xyzw",
            "utof ${dissolveSize}.xy, ${dissolveSize}.xyxx",
            "frc ${dissolveUV}.xy, v${uv}.xyxx",
            "mul ${dissolveUV}.xy, ${dissolveUV}.xyxx, ${dissolveSize}.xyxx",
            "ftou ${dissolveUV}.xy, ${dissolveUV}.xyxx",
            "mov ${dissolveUV}.zw, l(0, 0, 0, 0)",
            f"ld_indexable(texture2d)(float,float,float,float) ${{dissolveCtl}}.x, ${{dissolveUV}}.xyzw, {TEX_REGISTER}.xxxx",
            "lt ${dissolveCtl}.x, ${dissolveCtl}.x, l(0.5)",
            "discard_nz ${dissolveCtl}.x",
            "endif",
        ))]

    def _coverage_mask(self, stem, progress):
        if progress in self.coverage_masks:
            return self.coverage_masks[progress]
        mask = f"Resource{stem}Mask"
        settings = self.settings
        size = settings["resolution"]
        color = settings["edge_color"]
        defines = (
            f"#define NOISE_SCALE {settings['noise_scale']:.8f}\n"
            f"#define NOISE_OCTAVES {settings['octaves']}\n"
            f"#define EDGE_WIDTH {settings['edge_width']:.8f}\n"
            f"#define EDGE_SOFTNESS {settings['softness']:.8f}\n"
            f"#define EDGE_COLOR float3({color[0]:.8f}, {color[1]:.8f}, {color[2]:.8f})\n"
            f"#define EDGE_STRENGTH {settings['edge_strength']:.8f}\n"
        )
        shader = self.shader("burn.hlsl", defines)
        generator = f"CustomShader{stem}Generate"
        saved_uav = f"Resource{stem}SavedCoverageUAV"
        self.sections[mask] = _texture("R32G32B32A32_FLOAT", size)
        self.sections[saved_uav] = []
        self.sections[generator] = [
            f"cs = {shader}", *_save(saved_uav, "cs-u0"), f"cs-u0 = {mask}",
            f"dispatch = {size // 8}, {size // 8}, 1", *_restore(saved_uav, "cs-u0"),
        ]
        save, restore = self._save_params("y508")
        self.present.extend(scoped_lines("", f"{progress} > 0 && {progress} < 1", [
            *save, f"y508 = {progress}", f"run = {generator}", *restore,
        ]))
        self.coverage_masks[progress] = mask
        return mask

    def _dissolve(self, stem, progress, ttl):
        mask = self._coverage_mask(stem, progress)
        old_ps = f"Resource{stem}SavedPS"
        self.sections[old_ps] = []
        save_params, restore_params = self._save_params(*(("x508", "z508", "w508") if ttl else ("x508",)))
        before = [
            *save_params, *_save(old_ps, CONTROL_SLOT),
            f"if @{mask}", f"    {CONTROL_SLOT} = ref {mask}",
            f"    {CONTROL_PARAMETER} = {CONTROL_FLAG}", "endif",
        ]
        after = [*_restore(old_ps, CONTROL_SLOT), *restore_params]
        if ttl:
            ttl_mask = f"Resource{stem}TTLMask"
            old_ttl = f"Resource{stem}SavedTTL"
            self.sections[old_ttl] = []
            size = self.settings["resolution"]
            self.sections[ttl_mask] = _texture("R32G32B32A32_FLOAT", size)
            combiner = f"CustomShader{stem}CombineTTL"
            saved = [(f"Resource{stem}Saved{suffix}", register) for suffix, register in (
                ("CoverageSRV", "cs-t118"), ("OpacitySRV", "cs-t119"), ("OpacityUAV", "cs-u0"),
            )]
            for resource, _ in saved:
                self.sections[resource] = []
            base_shader = f"res/object_dissolve/{self.tag}/burn.hlsl"
            shader = self.asset("burn_ttl.hlsl", b"#define COMBINE_TTL\n" + self.assets[base_shader])
            self.sections[combiner] = [
                f"cs = {shader}",
                *[line for resource, register in saved for line in _save(resource, register)],
                f"cs-t118 = ref {mask}", f"cs-t119 = ref {old_ttl}", f"cs-u0 = {ttl_mask}",
                f"dispatch = {size // 8}, {size // 8}, 1",
                *[line for resource, register in saved for line in _restore(resource, register)],
            ]
            before.extend([
                f"z508 = {TTL_CONTROL}mask_channel", f"w508 = {TTL_CONTROL}mask_invert",
                *_save(old_ttl, TTL_TEXTURE),
                f"if {TTL_CONTROL}enabled && @{mask}", f"    run = {combiner}",
                f"    if @{ttl_mask}", f"        {TTL_TEXTURE} = ref {ttl_mask}", "    endif", "endif",
            ])
            after[0:0] = [
                f"if @{ttl_mask} && @{TTL_TEXTURE} == @{ttl_mask}", f"    {TTL_TEXTURE} = ref {old_ttl}",
                "endif", f"{old_ttl} = null",
            ]
        return before, after

    def _edge(self, stem, draw):
        name = f"CustomShader{stem}Edge{len(self.sections)}"
        shader = f"res/object_dissolve/{self.tag}/burn.hlsl"
        self.sections[name] = [
            f"ps = {shader}", "depth_enable = true", "depth_func = equal", "depth_write_mask = zero",
            "blend[0] = ADD ONE ONE", "mask[0] = 7",
            *(f"mask[{target}] = 0" for target in range(1, 8)),
            f"if {CONTROL_PARAMETER} == {CONTROL_FLAG} && @o0 && @od", f"    {draw}", "endif",
        ]
        return f"run = {name}"

    def finalize(self, lines, sections):
        if self.mode == "PEEL":
            self._write_peel_groups()
            return
        if not any(name.startswith("shaderregexssmtdissolve_") for name in sections):
            self._pixel_regex()
        self._patch_glow(lines)

    def _patch_glow(self, lines):
        for name, _, start, end in find_sections(lines):
            if not name.lower().startswith("customshadergeoglowmask"):
                continue
            for index in range(start, end):
                source = _field((lines[index],), "ps").replace("\\", "/")
                if not source or Path(source).name.casefold() != "glow_fx_ps.hlsl":
                    continue
                shader = self.root / source
                if not shader.is_file():
                    continue
                text = shader.read_text(encoding="utf-8")
                hook = "    float4 parameters = IniParams[224];"
                if text.count(hook) != 1 or "register(t119)" in text:
                    continue
                text = "Texture2D<float4> SSMTDissolveMask : register(t119);\n" + text
                text = text.replace(hook, f"""    if (IniParams[508].x == {CONTROL_FLAG}.0)
    {{
        uint width, height;
        SSMTDissolveMask.GetDimensions(width, height);
        if (width && height)
            clip(SSMTDissolveMask.Load(int3(int2(frac(uv) * float2(width, height)), 0)).x - 0.5);
    }}
{hook}""")
                # Keep relative HLSL includes beside the shader that uses them.
                relative = Path(source).with_name(f"ssmt_dissolve_glow_{self.tag}.hlsl").as_posix()
                self.assets[relative] = text.encode("utf-8")
                lines[index] = _indent(lines[index]) + f"ps = {relative}"

    def _peel(self, stem, draw, ib, section_name, sections, switch_group, progress, reverse):
        count, start, base = draw.args
        if not ib or count % 3:
            return None
        identity = mesh_ib_key(ib) or mesh_ib_key(section_name)
        if not identity:
            return None
        mesh_id = identity["hex"]
        lod_match = LOD_SUFFIX.search(ib) or LOD_SUFFIX.search(section_name)
        lod = lod_match[0].lower() if lod_match else ""
        stream_names = [f"resource{mesh_id}{kind}" for kind in ("position", "texcoord", "blend")]
        streams = [sections.get(name + lod, sections.get(name, ())) for name in stream_names]
        strides = [int(_field(resource, "stride") or 0) for resource in streams]
        if any(name.startswith("resourcezzmergedskeleton_") for name in sections):
            # The merged palette has already been consumed by the deform pass.
            # The render VB2 can be absent or point at the host's local Blend.
            strides[2] = 0
        if not strides[0] or strides[0] < 12 or not strides[1] or any(stride % 4 for stride in strides):
            return None
        ib_section = sections.get(ib.lower(), ())
        if _field(ib_section, "format").upper() not in ("R32_UINT", "DXGI_FORMAT_R32_UINT"):
            return None
        filenames = [_field(ib_section, "filename"), _field(streams[0], "filename")]
        if not all(filenames):
            return None
        index_path, position_path = (self.root / path.replace("\\", "/") for path in filenames)
        if not (index_path.is_file() and position_path.is_file()):
            return None
        group = self.peel_groups[lod, switch_group]
        source = index_path, position_path, strides[0], draw.args
        geometry = group.get(source)
        if geometry is None:
            geometry = self._read_peel_geometry(index_path, position_path, strides[0] // 4, draw.args)
            if geometry is None:
                return None
            group[source] = geometry
        required_rows = int(geometry.indices.max()) + 1

        src = f"Resource{stem}Faces"
        changed_ib = f"Resource{stem}IB"
        faces_path = self.asset(stem + "_faces.buf", b"")
        self.sections[src] = ["type = StructuredBuffer", "stride = 16",
                              f"filename = {faces_path}"]
        expanded_indices = np.zeros(start + count, dtype="<u4")
        output_base = max(base, 0)
        expanded_indices[start:] = np.arange(count, dtype="<u4") + (output_base - base)
        self.sections[changed_ib] = ["type = Buffer", "format = R32_UINT",
                                     f"filename = {self.asset(stem + '_indices.buf', expanded_indices.tobytes())}"]

        defs = dict(zip(("POSITION_WORDS", "TEXCOORD_WORDS", "BLEND_WORDS"),
                        (stride // 4 for stride in strides)))
        defs.update(FACE_COUNT=count // 3, OUTPUT_BASE=output_base)
        for key in ("duration", "fall_time", "shrink_time", "fade_time", "speed", "gravity", "spin"):
            defs[key.upper()] = f"{self.settings[key]:.8f}"
        x, y, z = self.settings["direction"]
        defs["PEEL_DIRECTION"] = f"float3({x:.9f}, {y:.9f}, {z:.9f})"
        shader = self.asset(f"{stem}.hlsl", b"")
        geometry.outputs.append((faces_path, shader, defs, progress))
        name = f"CustomShader{stem}Expand"
        saved_ib = f"Resource{stem}SavedIB"
        self.sections[saved_ib] = []
        saved_faces = f"Resource{stem}SavedCSFaces"
        object_transform = f"Resource{stem}ObjectTransform"
        saved_transform = f"Resource{stem}SavedCSTransform"
        self.sections[saved_faces] = []
        self.sections[saved_transform] = []
        self.sections[object_transform] = [
            "type = Buffer", "stride = 16", "format = R32G32B32A32_FLOAT",
            "bind_flags = shader_resource", "misc_flags = none",
        ]
        cs = [
            f"cs = {shader}", *_save(saved_faces, "cs-t108"), f"cs-t108 = {src}",
            *_save(saved_transform, "cs-t112"), f"{object_transform} = copy vs-cb1",
            f"cs-t112 = ref {object_transform}",
        ]
        save_params, restore_params = self._save_params("y508", "z508")
        before = [*save_params, f"y508 = {progress}", f"z508 = {reverse}", *_save(saved_ib, "ib")]
        after = [*_restore(saved_ib, "ib"), *restore_params]
        checks = [f"@{changed_ib}"]
        swaps = [f"ib = ref {changed_ib}"]
        for slot, stride in enumerate(strides):
            if not stride:
                continue
            original, saved, expanded, view, saved_cs, saved_uav = (
                f"Resource{stem}{kind}{slot}" for kind in ("Input", "SavedVB", "Expanded", "UAV", "SavedCS", "SavedUAV")
            )
            self.sections[original] = self.sections[view] = ["type = Buffer", "stride = 4", "format = R32_UINT", "misc_flags = none"]
            self.sections[saved] = self.sections[saved_cs] = self.sections[saved_uav] = []
            self.sections[expanded] = [
                "type = Buffer", f"stride = {stride}", f"array = {output_base + count}",
                "bind_flags = unordered_access vertex_buffer", "misc_flags = none",
            ]
            before.extend([
                *_save(saved, f"vb{slot}"), f"{original} = copy vb{slot}", f"{view} = ref {expanded}",
            ])
            checks.extend((f"{original}->size >= {required_rows * stride}", f"@{expanded}"))
            swaps.append(f"vb{slot} = ref {expanded}")
            cs.extend([*_save(saved_cs, f"cs-t{109 + slot}"), f"cs-t{109 + slot} = ref {original}",
                       *_save(saved_uav, f"cs-u{slot}"),
                       f"cs-u{slot} = ref {view}"])
            after[0:0] = _restore(saved, f"vb{slot}")
        faces_per_dispatch = 64
        groups_x = min(65535, (count // 3 + faces_per_dispatch - 1) // faces_per_dispatch)
        groups_y = (count // 3 + groups_x * faces_per_dispatch - 1) // (groups_x * faces_per_dispatch)
        cs.extend([f"dispatch = {groups_x}, {groups_y}, 1"])
        for slot, stride in enumerate(strides):
            if stride:
                cs.extend([
                    *_restore(f"Resource{stem}SavedUAV{slot}", f"cs-u{slot}"),
                    *_restore(f"Resource{stem}SavedCS{slot}", f"cs-t{109 + slot}"),
                ])
        cs.extend(_restore(saved_faces, "cs-t108"))
        cs.extend(_restore(saved_transform, "cs-t112"))
        self.sections[name] = cs
        before.extend([f"if {' && '.join(checks)}",
                       f"    run = {name}", *(f"    {line}" for line in swaps), "endif"])
        return before, after

    def _read_peel_geometry(self, index_path, position_path, position_words, args):
        count, start, base = args
        indices = np.fromfile(index_path, dtype="<u4", count=count, offset=start * 4)
        if len(indices) != count:
            return None
        positions = np.fromfile(position_path, dtype="<f4")
        if len(positions) % position_words:
            return None
        positions = positions.reshape(-1, position_words)
        runtime_indices = indices.astype(np.int64) + base
        if not len(positions) or runtime_indices.min() < 0 or runtime_indices.max() > np.iinfo(np.uint32).max:
            return None
        # The live IA streams use BaseVertexLocation even when the bind-pose
        # buffer is local to the carrier.
        bind_indices = indices if indices.max() < len(positions) else runtime_indices
        if bind_indices.max() >= len(positions):
            return None
        centers = positions[bind_indices.reshape(-1, 3), :3].mean(axis=1)
        depths = centers @ self.settings["direction"]
        if not np.all(np.isfinite(depths)):
            return None
        return PeelGeometry(runtime_indices.reshape(-1, 3), depths)

    def _write_peel_groups(self):
        shader_source = (SHADER_FOLDER / "peel.hlsl").read_bytes()
        for group in self.peel_groups.values():
            if not group:
                continue
            depths = np.concatenate([geometry.depths for geometry in group.values()])
            ranks = np.empty(len(depths), dtype="<u4")
            ranks[np.argsort(depths, kind="stable")] = np.arange(len(depths), dtype="<u4")
            geometries = list(group.values())
            splits = np.cumsum([len(geometry.depths) for geometry in geometries[:-1]])
            ranks_by_geometry = list(zip(geometries, np.split(ranks, splits)))
            # Keep one spatial ordering per switch and use the rank range of the
            # faces played by each choice to set its animation endpoints.
            bounds = {}
            for geometry, face_ranks in ranks_by_geometry:
                low, high = int(face_ranks.min()), int(face_ranks.max())
                for _, _, _, progress in geometry.outputs:
                    first, last = bounds.get(progress, (low, high))
                    bounds[progress] = min(low, first), max(high, last)
            for geometry, face_ranks in ranks_by_geometry:
                faces = np.column_stack((geometry.indices, face_ranks)).astype("<u4").tobytes()
                for faces_path, shader_path, defines, progress in geometry.outputs:
                    self.assets[faces_path] = faces
                    first, last = bounds[progress]
                    definitions = {**defines, "FIRST_RANK": first, "RANK_SPAN": last - first + 1}
                    header = "".join(f"#define {key} {value}\n" for key, value in definitions.items()).encode()
                    self.assets[shader_path] = header + shader_source
