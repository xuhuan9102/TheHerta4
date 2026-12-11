"""Compatibility for UI panels exported with the old mode-one click guard."""

import re


_ZONE_VISIBILITY_MODE = re.compile(
    r"(?m)(^[ \t]*;[ \t]*模型区域显示[:：][^\r\n]*\r?\n[ \t]*if[ \t]+)"
    r"(\$ssmtdrag_drag_enabled(?:_\w+)?)[ \t]*==[ \t]*1(?=[ \t]*&&)"
)


def normalize_zone_visibility_modes(text: str) -> str:
    return _ZONE_VISIBILITY_MODE.sub(
        lambda match: f"{match[1]}({match[2]} == 1 || {match[2]} == 2)", text,
    )
