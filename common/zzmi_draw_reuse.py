"""Reuse identical ZZMI DX11 work within one native TextureOverride call.

Run after every postprocessor. User command lists, TTL, partial texture sets,
slot changes and writes to non-generated resources end a reuse interval.
"""
import re
from collections import defaultdict
from pathlib import Path

from .safe_write import write_bytes_if_changed_atomic


_SECTION = re.compile(r"^\s*\[([^\]]+)\]\s*(?:;.*)?$")
_MAP = re.compile(r"resource\\zzmi\\(\w+) = ref (resource[\w.-]+)")
_SLOTS = ("diffuse", "normalmap", "lightmap", "materialmap")
_SET = r"run = commandlist\zzmi\settextures"
_UPDATE = "run = commandlistssmtbonematrixupdatelayers"
_SKIN = re.compile(r"run = commandlistssmtbonematrixskin(\d+)")
_OUTPUT = "resourcessmtbonematrixrender"
_PREFIX = "$ssmt_draw_reuse_"
_GENERATED = re.compile(
    r"(?:commandlist|customshader)(?:ssmtbonematrix|ssmtbonephysics|ssmtcloth|"
    r"ssmtdissolve|drag(?:bonedraw_|clearviewhits_|bake|detect|jiggle|publish|seed|collision))"
)


def _code(line):
    return line.partition(";")[0].strip().casefold()


def _resources(sections):
    """Only file-backed, unmodified texture sources are material identities."""
    result = {name for name, body in sections.items() if name.startswith("resource")
              and any(line.startswith("filename = ") for line in body)}
    for body in sections.values():
        for line in body:
            line = line.removeprefix("pre ").removeprefix("post ")
            if line.startswith("resource"):
                result.discard(line.partition("=")[0].strip())
    return result


def _material(lines, pos, sources):
    if pos + 4 >= len(lines) or lines[pos + 4] != _SET:
        return None
    if pos and lines[pos - 1].startswith("resource\\zzmi\\"):
        return None
    names = []
    for offset, slot in enumerate(_SLOTS):
        match = _MAP.fullmatch(lines[pos + offset])
        if not match or match[1] != slot or match[2] not in sources:
            return None
        names.append(match[2])
    return tuple(names)


def _pure_skin(index, sections):
    """Only independent layer resolution and skinning, no pose history or CB1."""
    root = _OUTPUT + index
    resolve = "customshaderssmtbonematrixresolvelayers" + index
    skin = "customshaderssmtbonematrixskin" + index
    if sections.get("commandlistssmtbonematrixskin" + index) != [
        f"{root}resolvedpalettewrite = ref {root}resolvedpalette", "run = " + resolve,
        f"{root}write = ref {root}output", "run = " + skin,
    ]:
        return False
    for shader, mode, output in ((resolve, "2", root + "resolvedpalettewrite"), (skin, "4", root + "write")):
        body = sections.get(shader, ())
        if ("cs = res/zzmi_bone_matrix_override.hlsl" not in body or "y41 = " + mode not in body
                or "cs-u7 = ref " + output not in body
                or sum(line.startswith("dispatch = ") for line in body) != 1
                or any("objectcb" in cmd or "vs-cb" in cmd or cmd.startswith(
                    ("run ", "if ", "max_executions_per_frame", "cs-t96 ", "cs-t97 ", "post ")
                ) for cmd in body)):
            return False
    return True


def _safe_runs(sections):
    """Verify nested generated calls too. An opaque callback is a barrier."""
    known = {"builtincommandlistunbindallrendertargets": True}
    # Bind positions and blends may use DrawIB-specific resource names. Derive
    # them from the actual shader bindings so a nested callback rewriting one
    # cannot leave a stale cached skin output.
    skin_inputs = set()
    for name, body in sections.items():
        if re.fullmatch(r"customshaderssmtbonematrix(?:skin|resolvelayers)\d+", name):
            for line in body:
                match = re.fullmatch(r"cs-t\d+\s*=\s*(?:ref\s+)?(resource[\w.-]+)", line)
                if match and not match[1].startswith(_OUTPUT + "saved"):
                    skin_inputs.add(match[1])

    def safe(name):
        if name in known:
            return known[name]
        if not _GENERATED.match(name) or not sections.get(name):
            return False
        known[name] = False  # cycles are opaque
        for command in sections[name]:
            line = command.removeprefix("pre ").removeprefix("post ")
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip()
            if key == "run":
                if not safe(value):
                    return False
            elif re.fullmatch(r"store = \$ssmtcloth_\w+_intent, resourcessmtcloth_\w+_intent, 0", line):
                continue  # The gesture result only selects the cloth solver.
            elif line.startswith(("ps-t", "ps-s", "ps-u", "vs-cb", "checktextureoverride",
                                  "handling", "store", "preset", "abort", "resource\\", "$\\",
                                  "resourcezzmerged", "resourcezzpalette", "resourcezzskinout",
                                  "resourcessmtbonematrixbind", "resourcessmtbonematrixtracks",
                                  "resourcessmtbonematrixclip", "resourcessmtbonematrixslotmap")):
                return False
            elif key in skin_inputs or key in ("ps", "vs"):
                return False
            elif re.fullmatch(r"(?:cs|ps)-u\d+", key) and value.removeprefix("ref ") in skin_inputs:
                return False
            elif re.fullmatch(r"resourcessmtbonematrixrender\d+(?:resolvedpalette|output|morphedposition)",
                              key):
                return False
        known[name] = True
        return True

    return safe


def _transparent(line, safe):
    if not line or line.startswith(("if ", "elif ", "else if ", "drawindexed = ", "drawindexedinstanced = ")):
        return True
    if line in ("else", "endif", "handling = skip"):
        return True
    if line.startswith("run = "):
        return safe(line[6:])
    key, sep, _ = line.partition(" = ")
    return bool(sep) and (
        key in ("ib", "vb0", "vb1", "vb2", _OUTPUT + "originalvb", _OUTPUT + "originaluv")
        or key.startswith(("local $", "$ssmtdrag_", "$ssmtcloth_", "$ssmt_dissolve_",
                           "$ssmt_native_batch_skin_", "resourcessmtdissolve_", "resourcedragsavedvb",
                           "resourcessmtcloth_"))
        or bool(re.fullmatch(r"resourcessmtbonematrixrender\d+objectcb", key))
        or key in ("y508", "z508")
    )


def _plan(body, sections, sources, safe):
    """A tag is valid only between two barriers, including skipped branches."""
    material_groups = []
    skin_groups = defaultdict(list)
    layer_moves = {}
    batch_vars = {match[1] for line in body
                  if (match := re.fullmatch(r"local (\$ssmt_native_batch_skin_\d+) = 0", line))}
    update = sections.get(_UPDATE[6:], ())
    once = (update[:2] == ["if $ssmt_bm_layers_seen_frame != frame_number",
                           "$ssmt_bm_layers_seen_frame = frame_number"] and update[-1] == "endif"
            and safe(_UPDATE[6:]))
    region = 0
    last_material = None
    pos = 0
    while pos < len(body):
        line = body[pos]
        if line.startswith(r"resource\zzmi\diffuse "):
            signature = _material(body, pos, sources)
            if signature:
                if last_material != signature:
                    material_groups.append([])
                last_material = signature
                material_groups[-1].append(pos)
                pos += 5
                continue
        if not _transparent(line, safe):
            region += 1
            last_material = None
        elif once and line == _UPDATE and pos + 2 < len(body) and body[pos + 1] == _OUTPUT + "originalvb = ref vb0":
            # Existing hand-batched draws still call UpdateLayers before each
            # cache hit. Its entire body only runs on the first call per frame.
            gate = re.fullmatch(r"if !(\$ssmt_native_batch_skin_\d+) \|\| \$bone_physics_debug != 0"
                                r" \|\| @vs-cb1 != \$ssmt_native_batch_cb1", body[pos + 2])
            if gate and gate[1] in batch_vars:
                layer_moves[pos] = pos + 2
        elif (match := _SKIN.fullmatch(line)) and not batch_vars and once:
            index = match[1]
            if (pos >= 2 and body[pos - 2:pos] == [_UPDATE, _OUTPUT + "originalvb = ref vb0"]
                    and pos + 1 < len(body) and body[pos + 1] == f"vb0 = ref {_OUTPUT}{index}output"
                    and _pure_skin(index, sections)):
                skin_groups[region, index].append(pos)
        pos += 1
    return material_groups, skin_groups, layer_moves


def _indent(line):
    return line[:len(line) - len(line.lstrip())]


def _optimize_section(lines, sections, sources, safe):
    if any(_PREFIX in line.casefold() for line in lines):
        return lines
    body = [_code(line) for line in lines]
    groups, skins, moves = _plan(body, sections, sources, safe)
    edits = {}
    declarations = []
    material = _PREFIX + "material"
    for tag, group in enumerate(groups, 1):
        if len(group) < 2:
            continue
        if not declarations:
            declarations.append(f"local {material} = 0")
        # Keep the branch and the original SetTextures call together. A hidden
        # first mesh must not suppress the first visible use of this material.
        for ordinal, pos in enumerate(group):
            pad = _indent(lines[pos])
            if not ordinal:
                edits[pos] = (5, [*lines[pos:pos + 5], f"{pad}{material} = {tag}"])
                continue
            edits[pos] = (5, [
                f"{pad}if {material} != {tag}",
                *("    " + line for line in lines[pos:pos + 5]),
                f"{pad}    {material} = {tag}",
                pad + "endif",
            ])
    for (region, index), group in skins.items():
        if len(group) < 2:
            continue
        var = f"{_PREFIX}skin_{index}_{region}"
        declarations.append(f"local {var} = 0")
        for pos in group:
            pad = _indent(lines[pos])
            # Keep saving the original VB and binding the output at every
            # draw. Only the two compute dispatches and layer sync are reused.
            edits[pos - 2] = (3, [
                lines[pos - 1], f"{pad}if !{var}", "    " + lines[pos - 2],
                "    " + lines[pos], f"{pad}    {var} = 1", pad + "endif",
            ])
    for pos, guard in moves.items():
        edits[pos] = (3, [lines[pos + 1], lines[guard], "    " + lines[pos]])
    if not edits:
        return lines
    result = list(declarations)
    cursor = 0
    for pos, (count, replacement) in sorted(edits.items()):
        result.extend(lines[cursor:pos])
        result.extend(replacement)
        cursor = pos + count
    result.extend(lines[cursor:])
    return result


def optimize_draws(text):
    """Apply the final pass to generated indexed draw overrides only."""
    lines = text.splitlines()
    headers = [(i, match[1].casefold()) for i, line in enumerate(lines)
               if (match := _SECTION.fullmatch(line))]
    sections = {}
    overrides = []
    for (start, name), stop in zip(headers, [i for i, _ in headers[1:]] + [len(lines)]):
        if name in sections:
            # Duplicate sections can be merged by the runtime. Never infer
            # effects from just one of their definitions.
            sections[name] = []
            continue
        body = lines[start + 1:stop]
        sections[name] = [cmd for line in body if (cmd := _code(line))]
        if name.startswith("textureoverride") and (
            any(line.lstrip().startswith(("; [mesh:", "; SSMT bone matrix begin draw|")) for line in body)
            or any(_SKIN.fullmatch(cmd) for cmd in sections[name])
        ):
            overrides.append((start + 1, stop, name))
    if not overrides or any(_PREFIX in cmd for cmd in sections.get("constants", ())):
        return text
    sources = _resources(sections)
    safe = _safe_runs(sections)
    changed = False
    for start, stop, name in reversed(overrides):
        if not sections[name]:
            continue
        body = lines[start:stop]
        result = _optimize_section(body, sections, sources, safe)
        if result != body:
            lines[start:stop] = result
            changed = True
    if not changed:
        return text
    newline = "\r\n" if "\r\n" in text else "\n"
    return newline.join(lines) + (newline if text.endswith("\n") else "")


def optimize_export(mod_export_path):
    from .global_config import GlobalConfig
    from .logic_name import LogicName

    if GlobalConfig.logic_name != LogicName.ZZMI or not mod_export_path:
        return
    path = Path(mod_export_path) / f"{GlobalConfig.get_generate_mod_name()}.ini"
    if not path.is_file():
        return
    data = path.read_bytes()
    text = data.decode("utf-8-sig")
    result = optimize_draws(text)
    if result != text:
        encoding = "utf-8-sig" if data.startswith(b"\xef\xbb\xbf") else "utf-8"
        write_bytes_if_changed_atomic(str(path), result.encode(encoding))
