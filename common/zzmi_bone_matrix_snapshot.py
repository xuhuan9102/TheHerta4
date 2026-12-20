"""Generate per-draw CB1 snapshots for the ZZMI bone matrix node."""

import re
from dataclasses import dataclass

DEFAULT_CB1_VARIABLE = "$bone_matrix_cb1_lock"
DEFAULT_CB1_KEY = "Ctrl+Alt+B"
SNAPSHOT_FRAME = "$ssmt_bm_cb1_capture_frame"
ORIGINAL_CB1 = "ResourceSSMTBoneMatrixOriginalCB1"
_PASS_SLOTS = 8
_TAG = "SSMT bone matrix"
_LAYOUT = (("size", "vs-cb1->size"), ("offset", "vs-cb1->offset"),
           ("type", "DRAW_TYPE"), ("vs", "vs"), ("ps", "ps"))
_GROUP = "$ssmt_bm_cb1_group"
_INDEX = "$ssmt_bm_cb1_index"
_POOL = "PoolSSMTBoneMatrixCB1"


@dataclass(frozen=True)
class CB1Snapshot:
    variable: str
    key: str
    use_pool: bool = False


def hotkey_value(value):
    """Accept Blender-style chords and 3Dmigoto's space-delimited key syntax."""
    if "\r" in value or "\n" in value:
        raise ValueError("定身快捷键只接受单行输入")
    if not value.strip():
        return ""
    chord = " ".join(value.replace("+", " ").split())
    if not re.fullmatch(r"[a-zA-Z0-9_]+(?: [a-zA-Z0-9_]+)*", chord):
        raise ValueError("定身快捷键格式无效，请使用 Ctrl+Alt+B 或 VK_F7 等按键名称")
    return chord


class SnapshotSections:
    """Collect the commands and state for each exact draw and SO instance."""

    def __init__(self, control):
        self.control = control
        self.globals = [f"global {SNAPSHOT_FRAME} = -1"]
        self._counters = []
        self._groups = {}
        self._pool_commands = {}
        self.resources = [f"[{ORIGINAL_CB1}]", ""]
        if control.use_pool:
            self.globals.append(f"global {_GROUP} = 0")

    @property
    def present(self):
        # No pass can advance until capture starts. Also clear the counters
        # on the release frame so the next lock starts at pass zero.
        resets = ([f"${_POOL}Pass[*] = 0"] if self.control.use_pool
                  else [f"{counter} = 0" for counter in self._counters])
        return [
            f"if {SNAPSHOT_FRAME} >= 0",
            f"    if {self.control.variable} == 0",
            f"        {SNAPSHOT_FRAME} = -1",
            "    endif",
            *(f"    {line}" for line in resets),
            "endif",
        ]

    def draw(self, site, instance, *, match_vertex_buffer=False, lock_checked=False):
        commands = self._draw_commands(site, instance, match_vertex_buffer)
        if lock_checked:
            return commands
        return (f"if {self.control.variable} != 0", *(f"    {line}" for line in commands), "endif")

    def _draw_commands(self, site, instance, match_vertex_buffer):
        if self.control.use_pool:
            # A site may have several SO instances. Give each pair a disjoint
            # block even when its draw is hidden by a material switch.
            group = self._groups.setdefault((site, instance), len(self._groups))
            command = "CommandListSSMTBoneMatrixCB1" + ("VB" if match_vertex_buffer else "")
            self._pool_commands[command] = match_vertex_buffer
            return (f"{_GROUP} = {group}", f"run = {command}")
        scope = f"{site}_{instance}"
        counter = f"$ssmt_bm_cb1_pass_{scope}"
        command = f"CommandListSSMTBoneMatrixCB1_{scope}"
        self.globals.append(f"global {counter} = 0")
        self._counters.append(counter)
        commands = [
            f"[{command}]",
            f"if {SNAPSHOT_FRAME} < 0",
            f"    {SNAPSHOT_FRAME} = frame_number",
            "endif",
            f"{counter} = {counter} + 1",
        ]
        for occurrence in range(1, _PASS_SLOTS + 1):
            suffix = f"{scope}_{occurrence}"
            frame = f"$ssmt_bm_cb1_frame_{suffix}"
            layout = tuple((f"$ssmt_bm_cb1_{key}_{suffix}", value) for key, value in _LAYOUT)
            if match_vertex_buffer:
                layout += ((f"$ssmt_bm_cb1_vb_{suffix}", "@vb0"),)
            buffer = f"ResourceSSMTBoneMatrixCB1_{suffix}"
            self.globals.extend((f"global {frame} = -1", *(f"global {name} = 0" for name, _ in layout)))
            self.resources.extend((f"[{buffer}]", "type = Buffer", "bind_flags = constant_buffer", ""))
            branch = "if" if occurrence == 1 else "elif"
            commands.extend((
                f"{branch} {counter} == {occurrence}",
                *(f"    {line}" for line in self._capture(buffer, frame, layout)),
            ))
        self.resources.extend((*commands, "endif", ""))
        return ("if @vs-cb1 != 0", f"    run = {command}", "endif")

    @staticmethod
    def _capture(buffer, frame, layout):
        matches = "".join(f" && {name} === {value}" for name, value in layout)
        return (
            f"if frame_number == {SNAPSHOT_FRAME}",
            f"    {buffer} = copy vs-cb1",
            f"    {frame} = frame_number",
            *(f"    {name} = {value}" for name, value in layout),
            "endif",
            f"if {frame} == {SNAPSHOT_FRAME} && @{buffer} != 0{matches}",
            f"    {ORIGINAL_CB1} = ref vs-cb1",
            f"    vs-cb1 = ref {buffer}",
            "endif",
        )

    def _pool_definitions(self):
        if not self._groups:
            return []
        count = len(self._groups)
        capacity = count * _PASS_SLOTS
        fields = list(_LAYOUT)
        if any(self._pool_commands.values()):
            fields.append(("vb", "@vb0"))
        lines = [
            f"[{_POOL}Pass]", f"pool_size = {count}", "pool_index_type = ring", "",
            f"[{_POOL}Buffer]", f"pool_size = {capacity}", "pool_index_type = ring",
            "type = Buffer", "bind_flags = constant_buffer", "",
        ]
        for key in ["frame", *(key for key, _ in fields)]:
            lines.extend((f"[{_POOL}{key}]", f"pool_size = {capacity}", "pool_index_type = ring",
                          f"pool_variable_default_value = {-1 if key == 'frame' else 0}", ""))
        counter = f"${_POOL}Pass[{_GROUP}]"
        for command, match_vb in self._pool_commands.items():
            layout = [(f"${_POOL}{key}[{_INDEX}]", value) for key, value in fields if key != "vb" or match_vb]
            capture = self._capture(f"{_POOL}Buffer[{_INDEX}]", f"${_POOL}frame[{_INDEX}]", layout)
            # Ring indices wrap. Reject pass 9+ before accessing any slot.
            lines.extend((
                f"[{command}]", "if @vs-cb1 != 0",
                f"    if {SNAPSHOT_FRAME} < 0",
                f"        {SNAPSHOT_FRAME} = frame_number",
                "    endif",
                f"    local $ssmt_bm_cb1_pass = {counter}",
                f"    if $ssmt_bm_cb1_pass < {_PASS_SLOTS}",
                f"        local {_INDEX} = {_GROUP} * {_PASS_SLOTS} + $ssmt_bm_cb1_pass",
                f"        {counter} = $ssmt_bm_cb1_pass + 1",
                *(f"        {line}" for line in capture),
                "    endif", "endif", "",
            ))
        return lines

    def definitions(self):
        lines = ["", f"; {_TAG} begin CB1 snapshot resources", *self.resources, *self._pool_definitions()]
        if self.control.key:
            lines.extend((
                "[KeySSMTBoneMatrixCB1Snapshot]",
                f"key = {self.control.key}",
                "type = cycle",
                f"{self.control.variable} = 0,1",
                "",
            ))
        lines.append(f"; {_TAG} end")
        return lines
