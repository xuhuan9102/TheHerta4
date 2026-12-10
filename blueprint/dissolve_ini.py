"""Add an object-switch transition to the final ZZMI DX11 draw list."""

from collections import defaultdict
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
SWITCH_VARIABLE = re.compile(r"\$[a-z0-9_]+", re.I)
CONDITIONAL = re.compile(r"^\s*(?:if|else\s*if|elif)\b", re.I)
LEGACY_SWAP_VARIABLE = re.compile(r"\$swapkey[a-z0-9_]*", re.I)
RUN = re.compile(r"^\s*run\s*=\s*(\S+)\s*$", re.I)
BIND_IB = re.compile(r"^\s*ib\s*=\s*(?:ref\s+)?(Resource\S+)", re.I)


@dataclass(frozen=True)
class Draw:
    line: int
    args: tuple[int, int, int]
    is_ttl: bool
    callee: str = ""


@dataclass(frozen=True)
class DrawSite:
    target: str
    start: int
    end: int
    draws: list[Draw]
    ib: str
    condition: str
    gate: str
    switch_line: int
    inner: bool


def object_key(name):
    return str(name).casefold()


def _switch_condition(line, switch_variables):
    text = line.strip()
    if text.lower().startswith("if "):
        cond = text[3:].strip()
        matches = [SWITCH_COMPARISON.fullmatch(part.strip().strip("()")) for part in re.split(r"&&|\|\|", cond)]
        if all(match and (
            match[1].lower() in switch_variables or LEGACY_SWAP_VARIABLE.fullmatch(match[1])
        ) for match in matches):
            return re.sub(r"\s*(==|&&|\|\|)\s*", r" \1 ", cond.lower())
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


def _switch_names(condition):
    return set(SWITCH_VARIABLE.findall(condition.lower()))


def _membership(choices):
    return choices[0] if len(choices) == 1 else " || ".join(f"({choice})" for choice in choices)


def _placement_variables(progress, choices):
    if len(choices) == 1:
        return {}
    variables = _switch_names(_membership(choices))
    return {variable: f"{progress}_last_{variable[1:]}" for variable in sorted(variables)}


def _shown_condition(condition, displays, *, before_present=False):
    def replace(match):
        original = match[0]
        shown = displays.get(original.lower())
        if not shown:
            return original
        if before_present:
            return f"(({shown} >= 0) * {shown} + ({shown} < 0) * {original})"
        return shown

    return SWITCH_VARIABLE.sub(replace, condition)


def _clock(tag, conditions, hide_seconds, reveal_seconds, displays):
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
    enter = []
    for number, choices in enumerate(conditions):
        condition = _membership(choices)
        progress, reverse = f"{base}_p{number}", f"{base}_r{number}"
        shown = _shown_condition(condition, displays)
        reveal = condition if shown == condition else f"({condition}) && ({shown})"
        constants.extend([f"global {progress} = -1", f"global {reverse} = 0"])
        tick.extend([
            f"if !({reveal})",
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
        enter.extend([
            f"if {reveal}",
            f"    {reverse} = 1",
            f"    if {progress} < 0",
            f"        {progress} = 0",
            "    else",
            f"        {progress} = {progress} - {dt} / {reveal_seconds:.8f}",
            f"        if {progress} < 0",
            f"            {progress} = 0",
            "        endif",
            "    endif",
            "endif",
        ])
    return constants, tick, enter


def _apply_switch_transitions(text, transitions):
    if not transitions:
        return text
    variable_groups = [(effect, set().union(*(_switch_names(_membership(choices)) for choices in conditions)))
                       for effect, conditions, _, _ in transitions]
    parallel = set().union(*(variables for effect, variables in variable_groups if effect.parallel))
    serial = set().union(*(variables for _, variables in variable_groups)) - parallel
    displays = {variable: f"$ssmt_dissolve_shown_{variable[1:]}" for variable in sorted(serial)}
    constants = [f"global {shown} = -1" for shown in displays.values()]
    tick = []
    for variable, shown in displays.items():
        tick.extend([f"if {shown} < 0", f"    {shown} = {variable}", "endif"])
    blockers = defaultdict(list)
    after_commit = []
    for effect, conditions, hide, reveal in transitions:
        node_constants, node_tick, enter = _clock(effect.tag, conditions, hide, reveal, displays)
        constants.extend([f"; SSMT object dissolve {effect.tag}", *node_constants, *effect.constants])
        tick.extend(node_tick)
        after_commit.extend([*enter, *effect.present])
        # The remaining peel time renders detached fragments after the switch.
        handoff = effect.settings["duration"] / hide if effect.mode == "PEEL" else 1.0
        for number, choices in enumerate(conditions):
            condition = _membership(choices)
            shown = _shown_condition(condition, displays)
            progress = f"$ssmt_dissolve_{effect.tag}_p{number}"
            for variable in _switch_names(condition) & serial:
                blockers[variable].append(f"(({shown}) && !({condition}) && {progress} < {handoff:.8f})")
            placement = _placement_variables(progress, choices)
            if placement:
                constants.extend(f"global {last} = -1" for last in placement.values())
                # Once an object has left the displayed choices, its debris
                # still uses the last matching draw placement.
                after_commit.extend([
                    f"if {shown}",
                    *(f"    {last} = {displays.get(variable, variable)}" for variable, last in placement.items()),
                    "endif",
                ])

    # Evaluate the outgoing gates against the same displayed choices before
    # committing any of the requested choices for the next draw.
    for variable in displays:
        tick.append(f"local $ssmt_dissolve_hold_{variable[1:]} = " + " || ".join(blockers[variable]))
    for variable, shown in displays.items():
        tick.extend([f"if !$ssmt_dissolve_hold_{variable[1:]}", f"    {shown} = {variable}", "endif"])
    tick.extend(after_commit)

    bom = "\ufeff" if text.startswith("\ufeff") else ""
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text[len(bom):].splitlines()
    for name, _, start, end in ini_scope.find_sections(lines):
        if name.lower().startswith(("textureoverride", "commandlist")):
            for index in range(start, end):
                if CONDITIONAL.match(lines[index]):
                    lines[index] = _shown_condition(lines[index], displays, before_present=True)
    _put_section(lines, "Constants", constants)
    _put_section(lines, "Present", tick)
    return bom + newline.join(lines) + newline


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
        if match and not match[1].lower().startswith("resourcessmtdissolve_"):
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


def _target_draws(section, offset, targets, ranges, ttl_wrappers, switch_variables, effect, unsupported):
    units = list(ini_scope.iter_draw_units(section))
    _include_glow_replay(section, units)
    previous_gates = defaultdict(list)
    for unit in units:
        key = object_key(unit["mesh"])
        target = targets.get(key) or targets.get(key.removesuffix("_copy"))
        if target is None:
            continue
        draws = _draws(section, offset, unit, ranges, ttl_wrappers)
        if not draws:
            continue
        inner = _inner_switch(section, unit, draws, switch_variables)
        chain = unit["chain"]
        outer = chain[-1] if chain else None
        condition = inner[1] if inner else _switch_condition(outer[2], switch_variables) if outer else ""
        if not condition:
            effect.unbound.add(target)
            continue
        if outer and not inner and _has_branch(section, outer[0], outer[1]):
            unsupported.add(target)
            continue

        first, stop = unit["start"], unit["end"]
        switch_line = inner[0] if inner else outer[0]
        ib = _live_ib(section, draws[0].line)
        # Equivalent draw placements can both match a combined switch gate.
        # Keep the first matching copy in this section and enclosing scope.
        body = tuple(section[i].strip() for i in range(first, stop) if i != switch_line and section[i].strip())
        parents = chain if inner else chain[:-1]
        signature = target, ib.casefold(), tuple(draw.args for draw in draws), parents, body
        earlier = previous_gates[signature]
        other_choices = [choice for choice in earlier if choice != condition]
        gate = f"({condition}) && !({_membership(other_choices)})" if other_choices else condition
        if condition not in earlier:
            earlier.append(condition)
        yield DrawSite(target, first, stop, draws, ib, condition, gate, switch_line, inner is not None)


def _rewrite_effect(text, targets, effect, hide_seconds, reveal_seconds, switch_variables, transitions):
    if not targets:
        return text, set(), set()
    tag = effect.tag
    marker = f"; SSMT object dissolve {tag}"
    if marker in text.splitlines():
        return text, set(targets.values()), set()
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
    membership_by_target = defaultdict(set)
    draw_sections = []
    for name, _, start, end in sections:
        if not name.lower().startswith(("textureoverride", "commandlist")):
            continue
        original = lines[start:end]
        draws = list(_target_draws(original, start, targets, ranges, ttl_wrappers, switch_variables, effect, unsupported))
        if draws:
            draw_sections.append((name, start, end, original, draws))
            for draw in draws:
                membership_by_target[draw.target].add(draw.condition)

    for name, start, end, original, draws in reversed(draw_sections):
        section = original[:]
        for draw in reversed(draws):
            choices = tuple(sorted(membership_by_target[draw.target]))
            number = conditions.setdefault(choices, len(conditions))
            progress = f"$ssmt_dissolve_{tag}_p{number}"
            reverse = f"$ssmt_dissolve_{tag}_r{number}"
            active = f"{progress} > 0 && {progress} < 1"
            placement = _placement_variables(progress, choices)
            playing = f"{progress} >= 0 && {progress} < 1"
            if placement:
                playing += f" && ({_shown_condition(draw.gate, placement)})"
            visible = f"(({progress} < 0 && ({draw.gate})) || ({playing}))"
            first, stop = draw.start, draw.end
            block = original[first:stop]
            result = effect.wrap(
                block, first, draw.draws, draw.ib, tuple(sorted(_switch_names(_membership(choices)))),
                name, by_name, progress, reverse, active,
                draw.switch_line - first if draw.inner else None, visible,
            )
            if result is None:
                unsupported.add(draw.target)
                continue
            if not draw.inner:
                # Split a shared if at the mesh boundaries without moving sibling draws.
                gate = original[draw.switch_line]
                indent = _indent(gate)
                result = [f"{indent}endif", f"{indent}if {visible}", *result,
                          f"{indent}endif", gate]
            section[first:stop] = result
            supported.add(draw.target)
        lines[start:end] = section

    if not supported:
        return text, supported, unsupported
    effect.finalize(lines, by_name)
    transitions.append((effect, conditions, hide_seconds, reveal_seconds))
    for name, body in effect.sections.items():
        lines.extend(["", f"[{name}]", *body])
    return bom + newline.join(lines) + newline, supported, unsupported


def rewrite_effects(text, requests, *, switch_variables=()):
    """Apply the effects in one INI and coordinate the switches they share."""
    switch_variables = {name.lower() for name in switch_variables}
    transitions = []
    results = []
    for effect, targets, hide_seconds, reveal_seconds in requests:
        text, applied, unsupported = _rewrite_effect(
            text, targets, effect, hide_seconds, reveal_seconds, switch_variables, transitions,
        )
        results.append((applied, unsupported))
    return _apply_switch_transitions(text, transitions), results


def scoped_lines(indent, active, body):
    return [f"{indent}if {active}", *(f"{indent}    {line}" for line in body), f"{indent}endif"]
