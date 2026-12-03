"""Add an object-switch transition to the final ZZMI DX11 draw list."""

from dataclasses import dataclass
import re

from ..common.ttl_protocol import parse_ttl_draw_args
from ..common.zzmi_draw_calls import indexed_draw_ranges
from . import ini_scope

TTL_DRAW = r"commandlist\ttl\draw"
TTL_TEXTURE = r"Resource\TTL\TransparencyTex"
CONTROL_SLOT = "ps-t119"
CONTROL_PARAMETER = "x508"
CONTROL_FLAG = 508137
SWITCH_COMPARISON = re.compile(r"\s*(\$[a-z0-9_]+)\s*==\s*\d+\s*", re.I)
LEGACY_SWAP_VARIABLE = re.compile(r"\$swapkey[a-z0-9_]*", re.I)
RUN = re.compile(r"^\s*run\s*=\s*(\S+)\s*$", re.I)
BIND_IB = re.compile(r"^\s*ib\s*=\s*(?:ref\s+)?(Resource\S+)", re.I)


@dataclass(frozen=True)
class Draw:
    line: int
    args: tuple[int, int, int]
    is_ttl: bool
    callee: str = ""


def object_key(name):
    return str(name).casefold()


def _switch_condition(line, switch_variables):
    text = line.strip()
    if text.lower().startswith("if "):
        cond = text[3:].strip().removeprefix("(").removesuffix(")")
        matches = [SWITCH_COMPARISON.fullmatch(part) for part in re.split(r"&&|\|\|", cond)]
        if all(match and (
            match[1].lower() in switch_variables or LEGACY_SWAP_VARIABLE.fullmatch(match[1])
        ) for match in matches):
            return cond
    return ""


def _indent(line):
    return line[:len(line) - len(line.lstrip())]


def _has_branch(section, start, end):
    depths = ini_scope.line_depths(section[start:end])
    return any(depth == 1 and ini_scope.is_else_line(line)
               for line, depth in zip(section[start:end], depths))


def _inner_switch(section, unit, draws, switch_variables):
    for index in range(unit["start"] + 1, draws[0].line):
        condition = _switch_condition(section[index], switch_variables)
        if not condition:
            continue
        end = ini_scope.find_block_end(section, index)
        if end is not None and draws[-1].line < end < unit["end"]:
            if _has_branch(section, index, end):
                continue
            return index, condition
    return None


def _put_section(lines, section, body):
    for name, _, _, end in ini_scope.find_sections(lines):
        if name.lower() == section.lower():
            lines[end:end] = [*body, ""]
            return
    lines.extend(["", f"[{section}]", *body])


def _clock(tag, conditions, hide_seconds, reveal_seconds):
    base = f"$ssmt_dissolve_{tag}"
    dt, previous = f"{base}_dt", f"{base}_time"
    constants = [f"global {previous} = -1", f"global {dt} = 0"]
    tick = [
        f"{dt} = 0",
        f"if {previous} >= 0",
        f"    {dt} = time - {previous}",
        "endif",
        f"{previous} = time",
    ]
    for number, condition in enumerate(conditions):
        progress, reverse = f"{base}_p{number}", f"{base}_r{number}"
        constants.extend([f"global {progress} = -1", f"global {reverse} = 0"])
        tick.extend([
            f"if {condition}",
            f"    {reverse} = 1",
            f"    if {progress} < 0",
            f"        {progress} = 0",
            "    else",
            f"        {progress} = {progress} - {dt} / {reveal_seconds:.8f}",
            f"        if {progress} < 0",
            f"            {progress} = 0",
            "        endif",
            "    endif",
            "else",
            f"    {reverse} = 0",
            f"    if {progress} < 0",
            f"        {progress} = 1",
            "    else",
            f"        {progress} = {progress} + {dt} / {hide_seconds:.8f}",
            f"        if {progress} > 1",
            f"            {progress} = 1",
            "        endif",
            "    endif",
            "endif",
        ])
    return base, constants, tick


def _draws(section, offset, unit, ranges, ttl_wrappers):
    draws = []
    for line in range(unit["start"] + 1, unit["end"]):
        run = RUN.fullmatch(section[line])
        target = run[1].lower() if run else ""
        ttl = target == TTL_DRAW or target in ttl_wrappers
        args = ranges.get(offset + line)
        if ttl and not args:
            args = parse_ttl_draw_args(section, line, unit["start"] + 1)
        if args:
            draws.append(Draw(line, args, ttl, target if target in ttl_wrappers else ""))
    return draws


def _live_ib(section, draw):
    for line in reversed(section[:draw]):
        match = BIND_IB.match(line)
        if match:
            return match[1]
    return ""


def _include_glow_replay(section, units):
    # A GlowFX switch may open a same-depth if after the primary draw.
    for index, unit in enumerate(units):
        start, end = unit["start"], unit["end"]
        body = [line.strip() for line in section[start:end]]
        if "; === GlowFX Call ===" not in body or "; === End GlowFX Call ===" in body:
            continue
        following = units[index + 1]["start"] if index + 1 < len(units) else len(section)
        if unit["chain"]:
            following = min(following, unit["chain"][-1][1])
        for i in range(end, following):
            if section[i].strip() == "; === End GlowFX Call ===":
                unit["end"] = i + 1
                break


def rewrite_ini(text, targets, tag, effect, hide_seconds, reveal_seconds, *, switch_variables=()):
    """Return the generated INI, processed draw names, and unsupported draw names."""
    if not targets:
        return text, set(), set()
    marker = f"; SSMT object dissolve {tag}"
    if marker in text.splitlines():
        return text, set(targets.values()), set()
    switch_variables = {name.lower() for name in switch_variables}
    bom = "\ufeff" if text.startswith("\ufeff") else ""
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text[len(bom):].splitlines()
    ranges = indexed_draw_ranges(lines)
    sections = ini_scope.find_sections(lines)
    by_name = {name.lower(): lines[start:end] for name, _, start, end in sections}
    ttl_wrappers = {name for name, body in by_name.items()
                    if name.startswith(("commandlist", "customshader"))
                    and any(line.strip().lower() == f"run = {TTL_DRAW}" for line in body)}
    conditions = {}
    supported = set()
    unsupported = set()

    for name, _, start, end in reversed(sections):
        if not name.lower().startswith(("textureoverride", "commandlist")):
            continue
        section = lines[start:end]
        units = list(ini_scope.iter_draw_units(section))
        _include_glow_replay(section, units)
        for unit in reversed(units):
            key = object_key(unit["mesh"])
            target = targets.get(key) or targets.get(key.removesuffix("_copy"))
            if target is None:
                continue
            # Keep indices from the original section when adjacent targets share an if.
            original = by_name[name.lower()]
            draws = _draws(original, start, unit, ranges, ttl_wrappers)
            if not draws:
                continue
            inner = _inner_switch(original, unit, draws, switch_variables)
            outer = unit["chain"][-1] if unit["chain"] else None
            condition = inner[1] if inner else _switch_condition(outer[2], switch_variables) if outer else ""
            if not condition:
                effect.unbound.add(target)
                continue
            if outer and not inner and _has_branch(original, outer[0], outer[1]):
                unsupported.add(target)
                continue
            current = len(conditions)
            number = conditions.setdefault(condition, current)
            progress = f"$ssmt_dissolve_{tag}_p{number}"
            reverse = f"$ssmt_dissolve_{tag}_r{number}"
            active = f"{progress} > 0 && {progress} < 1"
            visible = f"(({progress} < 0 && ({condition})) || ({progress} >= 0 && {progress} < 1))"
            first, stop = unit["start"], unit["end"]
            block = original[first:stop]
            result = effect.wrap(
                block, first, draws, _live_ib(original, draws[0].line),
                name, by_name, progress, reverse, active,
                inner[0] - first if inner else None, visible,
            )
            if result is None:
                unsupported.add(target)
                continue
            if not inner:
                # Split a shared if at the mesh boundaries without moving sibling draws.
                indent = _indent(original[outer[0]])
                result = [f"{indent}endif", f"{indent}if {visible}", *result,
                          f"{indent}endif", original[outer[0]]]
            section[first:stop] = result
            supported.add(target)
        lines[start:end] = section

    if not supported:
        return text, supported, unsupported
    effect.patch_glow(lines)
    _, constants, tick = _clock(tag, conditions, hide_seconds, reveal_seconds)
    _put_section(lines, "Constants", [marker, *constants, *effect.constants])
    _put_section(lines, "Present", tick)
    for name, body in effect.sections.items():
        lines.extend(["", f"[{name}]", *body])
    return bom + newline.join(lines) + newline, supported, unsupported


def scoped_lines(indent, active, body):
    return [f"{indent}if {active}", *(f"{indent}    {line}" for line in body), f"{indent}endif"]
