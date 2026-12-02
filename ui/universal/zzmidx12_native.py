"""Keep ZZMIDX12 replacement indices in the game's GPU skinning vertex space."""

import json
from collections import defaultdict
from copy import copy
from pathlib import Path

import numpy as np

from ...common.dhash_source import frameanalysis_dir_from_workspace
from ...utils.format_utils import Fatal


class NativeFrame:
    def __init__(self, folder):
        self.folder = folder
        self.bindings = defaultdict(list)
        self.draws = defaultdict(list)
        self.buffers = {}
        with (folder / "log.jsonl").open(encoding="utf-8-sig") as log:
            for line in log:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue  # Some versions write malformed auxiliary log rows.
                if row.get("func") not in {"BindIA", "BindResource"}:
                    continue
                self.bindings[row["call_index"]].append(row)
                if row.get("role") == "IB":
                    for hash_value in {row.get("hunt_hash"), row.get("hash")} - {None, ""}:
                        self.draws[(hash_value.lower(), row["start_index"], row["index_count"])].append(row)

    def buffer_slice(self, row, offset, length):
        name = row.get("file") or ""
        if not name or Path(name).name != name:
            raise Fatal("Frame Analysis 缺少可用的缓冲区文件名。")
        if name not in self.buffers:
            for folder in (self.folder, self.folder / "deduped"):
                path = folder / name
                if path.is_file():
                    self.buffers[name] = path.read_bytes()
                    break
            else:
                raise Fatal(f"Frame Analysis 缺少缓冲区 {name}。")
        start = offset - row.get("file_offset", row.get("offset", 0))
        data = self.buffers[name]
        if start < 0 or length <= 0 or start + length > len(data):
            raise Fatal(f"缓冲区 {name} 未包含完整的绘制范围。")
        return memoryview(data)[start:start + length]

    def component(self, draw_ib, submesh, position_hash, blend_hash, texcoord_hash):
        for index in self.draws[(draw_ib, int(submesh.match_first_index), int(submesh.match_index_count))]:
            ia = {row.get("slot"): row for row in self.bindings[index["call_index"]]
                  if row.get("role") == "VB"}
            position, texcoord = ia.get(0), ia.get(1)
            if not position or not texcoord or not _has_hash(texcoord, texcoord_hash):
                continue
            producer = position.get("producer_call_index", 0)
            if not producer or position.get("producer_cs") != submesh.match_cs.lower():
                continue
            srvs = {row["reg"]: row for row in self.bindings[producer]
                    if row.get("kind") == "SRV" and row.get("space") == 0 and row.get("file")}
            if _has_hash(srvs.get(0), position_hash) and _has_hash(srvs.get(1), blend_hash):
                return index, srvs[0], srvs[1], texcoord
        raise Fatal(f"{submesh.unique_str} 的抓帧中缺少对应的 IB、VB1 或蒙皮输入。")


def _has_hash(row, hash_value):
    return bool(row) and hash_value in (row.get("hash"), row.get("hunt_hash"), row.get("descriptor_hash"))


def _vertices(frame, row, stride, resource_view):
    actual_stride = row["structure_byte_stride" if resource_view else "stride"]
    if actual_stride != stride:
        raise Fatal(f"缓冲区 {row.get('file')} 的步长为 {actual_stride}，GameType 要求 {stride}。")
    offset, size = ((row["offset"], row["bytes"]) if resource_view else
                    (row["view_offset"], row["view_bytes"]))
    return _rows(frame.buffer_slice(row, offset, size), stride)


def _rows(data, stride):
    if len(data) % stride:
        raise Fatal(f"缓冲区有 {len(data)} 字节，无法按 {stride} 字节的步长读取。")
    return np.frombuffer(data, dtype=np.uint8).reshape(-1, stride)


def _native_indices(frame, row):
    dtype = {"DXGI_FORMAT_R16_UINT": "<u2", "DXGI_FORMAT_R32_UINT": "<u4"}.get(row.get("fmt_name"))
    if not dtype:
        raise Fatal(f"不支持的 DX12 索引格式 {row.get('fmt_name')}。")
    size = row["index_count"] * np.dtype(dtype).itemsize
    data = frame.buffer_slice(row, row["draw_offset"], size)
    return np.frombuffer(data, dtype=dtype).astype(np.int64) + row["base_vertex"]


def _weight_values(data):
    weights = np.frombuffer(data[:16], dtype="<f4")
    bones = np.frombuffer(data[16:], dtype="<u4")
    values = defaultdict(float)
    for bone, weight in zip(bones, weights):
        values[int(bone)] += float(weight)
    return values


def _same_weights(a, b):
    if np.array_equal(a, b):
        return True
    if len(a) != 32:
        return False
    # The 32-byte format stores four float32 weights and four uint32 IDs.
    # Export can reorder or renormalize the same bone influences.
    left, right = _weight_values(a), _weight_values(b)
    return sum(abs(left[k] - right[k]) for k in left.keys() | right.keys()) <= 2e-7


def _texcoord_dtype(game_type):
    full = game_type.get_total_structured_dtype()
    fields = [(element.ElementName, full.fields[element.ElementName][0], element.AlignedByteOffset)
              for element in game_type.D3D11ElementList if element.Category == "Texcoord"]
    return np.dtype({"names": [name for name, _, _ in fields],
                     "formats": [dtype for _, dtype, _ in fields],
                     "offsets": [offset for _, _, offset in fields],
                     "itemsize": game_type.CategoryStrideDict["Texcoord"]})


def _pick_vertex(candidates, native_uv, exported_uv, dtype, label):
    if len(candidates) == 1:
        return candidates[0]
    source_rows = native_uv[candidates].copy()
    exact = np.flatnonzero(np.all(source_rows == exported_uv, axis=1))
    if len(exact):
        return candidates[exact[0]]
    source = source_rows.view(dtype).ravel()
    target = exported_uv.view(dtype)[0]
    distance = np.zeros(len(candidates))
    for field in dtype.names:
        if field.startswith("COLOR"):
            # The game uses some COLOR lanes as packed bits even in a float slot.
            distance += np.count_nonzero(source[field].copy().view(np.uint8) !=
                                         target[field].copy().view(np.uint8), axis=1)
            continue
        a = source[field].astype(np.float64)
        b = target[field].astype(np.float64)
        finite = np.isfinite(a) & np.isfinite(b)
        delta = np.zeros_like(a)
        np.subtract(a, b, out=delta, where=finite)
        # Some auxiliary UV channels carry opaque bits in a float layout.
        itemsize = source[field].dtype.itemsize
        bits = np.dtype(f"u{itemsize}")
        delta[~finite] = (source[field].copy().view(bits) != target[field].copy().view(bits))[~finite]
        distance += np.abs(delta).sum(axis=1)
    best = np.flatnonzero(distance == distance.min())
    if not len(best) or any(not np.array_equal(source_rows[i], source_rows[best[0]]) for i in best[1:]):
        raise Fatal(f"{label} 的顶点无法唯一对应到原始 UV 接缝。")
    return candidates[best[0]]


def prepare_native_draws(models, workspace):
    frames = {}
    prepared = []
    for model in models:
        if model.shapekey_name_bytelist_dict:
            raise Fatal(f"{model.draw_ib} 的形态键需要 DX12 蒙皮输入替换。")
        if model.combine_ib:
            raise Fatal("ZZMIDX12 原始蒙皮导出要求分别输出各 Component 的索引。")
        game_type = model.d3d11GameType
        layouts = game_type.CategoryStrideDict
        if not {"Position", "Blend", "Texcoord"} <= layouts.keys():
            raise Fatal(f"{model.draw_ib} 缺少 Position、Blend 或 Texcoord 的 GameType 布局。")
        exported = {name: _rows(model.category_buffer_dict[name], layouts[name])
                    for name in ("Position", "Blend", "Texcoord")}
        hashes = {name: str(model.category_hash_dict.get(name) or "").lower() for name in exported}
        if not all(hashes.values()):
            raise Fatal(f"{model.draw_ib} 缺少蒙皮输入或 Texcoord 的资源 Hash。")
        dtype = _texcoord_dtype(game_type)
        remapped = {}
        written_vertices = {}
        native_buffers = {}
        for part in model.submesh_model_list:
            indices = model.submesh_ib_dict.get(part.unique_str, ())
            if not len(indices):
                remapped[part.unique_str] = []
                continue
            lod = (part.workspace_unique_str or part.unique_str).split(".", 1)[0]
            if lod not in frames:
                folder = frameanalysis_dir_from_workspace(workspace, lod, log_name="log.jsonl")
                if not folder:
                    raise Fatal(f"{lod} 缺少原始 DX12 Frame Analysis，无法验证替换索引使用的顶点编号。")
                frames[lod] = NativeFrame(Path(folder))
            frame = frames[lod]
            ib, pos, blend, uv = frame.component(model.draw_ib.lower(), part,
                                                 hashes["Position"], hashes["Blend"], hashes["Texcoord"])
            position = _vertices(frame, pos, layouts["Position"], True)
            blending = _vertices(frame, blend, layouts["Blend"], True)
            uv_rows = _vertices(frame, uv, layouts["Texcoord"], False)
            if len(position) != len(blending) or len(position) != len(uv_rows):
                raise Fatal(f"{part.unique_str} 的原始蒙皮输入和 VB1 的顶点数量不一致。")
            source_buffers = {"Position": position, "Blend": blending, "Texcoord": uv_rows}
            if not native_buffers:
                native_buffers = source_buffers
            elif any(not np.array_equal(native_buffers[name], rows) for name, rows in source_buffers.items()):
                raise Fatal(f"{part.unique_str} 的蒙皮输入或 VB1 与同一 DrawIB 的其它 Component 不一致。")

            native_by_position = defaultdict(list)
            for index in np.unique(_native_indices(frame, ib)):
                if not 0 <= index < len(position):
                    raise Fatal(f"{part.unique_str} 的原始索引 {index} 越界。")
                native_by_position[position[index].tobytes()].append(int(index))

            vertex_map = {}
            for index in set(indices):
                candidates = [native for native in native_by_position[exported["Position"][index].tobytes()]
                              if _same_weights(blending[native], exported["Blend"][index])]
                if not candidates:
                    raise Fatal(f"{part.unique_str} 的顶点 {index} 无法对应到原始蒙皮。移动顶点、修改权重或新增顶点需要 DX12 蒙皮输入替换。")
                target_uv = exported["Texcoord"][index]
                native = _pick_vertex(candidates, native_buffers["Texcoord"], target_uv, dtype, part.unique_str)
                previous = written_vertices.setdefault(native, index)
                if not np.array_equal(exported["Texcoord"][previous], target_uv):
                    raise Fatal(f"{part.unique_str} 在原始顶点 {native} 上创建了新的 UV 接缝，需要 DX12 蒙皮输入替换。")
                vertex_map[index] = native
            remapped[part.unique_str] = [vertex_map[index] for index in indices]

        clone = copy(model)
        clone.submesh_ib_dict = remapped
        clone.category_buffer_dict = {}
        clone.d3d11_game_type = copy(game_type)
        clone.d3d11_game_type.OrderedCategoryNameList = []
        if native_buffers:
            # Keep the editable streams in the same vertex space as the IB.
            # Rows omitted by a cut retain their source values and can still
            # be addressed by the other Components of this DrawIB.
            native_indices = list(written_vertices)
            export_indices = list(written_vertices.values())
            for category, rows in native_buffers.items():
                buffer = rows.copy()
                buffer[native_indices] = exported[category][export_indices]
                clone.category_buffer_dict[category] = buffer.ravel()
            clone.d3d11_game_type.OrderedCategoryNameList = list(native_buffers)
        prepared.append(clone)
    return prepared
