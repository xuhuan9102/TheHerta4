import bpy
import os
import json
import hashlib
import struct
import pickle
import numpy
import tempfile
import shutil

from ..common.global_properties import GlobalProterties
from ..utils.log_utils import LOG
from ..utils.color_attribute_utils import read_color_attribute_data
from ..common.object_prefix_helper import ObjectPrefixHelper
from ..common.mesh_attribute_names import (
    IMPORTED_NORMAL_XYZ,
    IMPORTED_TANGENT_W,
    IMPORTED_TANGENT_XYZ,
)


class PreProcessCache:
    """前处理缓存系统，基于物体哈希的缓存保存/加载，使用 .blend 库文件存储"""
    CACHE_DIR_NAME = ".ssmt_preprocess_cache"
    CACHE_INDEX_FILENAME = "cache_index.json"
    CACHE_BUNDLE_DIR_NAME = "bundles"
    CACHE_VERSION = 3
    # 继续把前处理缓存限定在“单物体副本”粒度，避免批量 bundle 把未连到输出的旧对象也一并加载回来。
    ENABLE_CACHE_BUNDLES = False
    # v2：直出形态键新增「烘焙未勾选的形态键」——副本网格与形态键数据都变了
    # （未勾选键的贡献被烘进基态、其余键重基），旧缓存里没有这份位移，
    # 命中旧缓存会让烘焙整段不执行（导出无预兆地少一段形变）。故整体失效一次。
    PIPELINE_HASH_VERSION = 2
    # 「烘焙未勾选形态键」实现版本：算法/取值口径变化时递增，让缓存随开关与勾选一起失效。
    SHAPEKEY_BAKE_REVISION = 2
    COPY_HASH_PROP = "_ssmt_preprocess_hash"
    COPY_SOURCE_PROP = "_ssmt_preprocess_source"
    COPY_REQUESTED_PROP = "_ssmt_preprocess_requested"
    _override_cache_dir: str = ""
    _override_read_cache_dirs: list[str] = []
    _index_cache_by_path: dict[str, dict] = {}
    _index_cache_mtime_by_path: dict[str, float] = {}

    @staticmethod
    def _write_mesh_cache(filepath, datablocks):
        # Local scratch cache favors avoiding repeated mesh compression. Both
        # variants remain ordinary Blender libraries and share the same hashes.
        compress = os.environ.get('HERTA_PREPROCESS_CACHE_COMPRESSION', '0') == '1'
        bpy.data.libraries.write(filepath, datablocks, compress=compress, fake_user=True)

    @classmethod
    def invalidate_index_cache(cls, cache_dir: str = ""):
        if cache_dir:
            index_path = cls.get_cache_index_path_for_dir(cache_dir)
            if index_path:
                cls._index_cache_by_path.pop(index_path, None)
                cls._index_cache_mtime_by_path.pop(index_path, None)
            return

        cls._index_cache_by_path.clear()
        cls._index_cache_mtime_by_path.clear()

    @classmethod
    def set_override_cache_dir(cls, cache_dir: str):
        cls._override_cache_dir = cache_dir
        cls._override_read_cache_dirs = []
        cls.invalidate_index_cache()

    @classmethod
    def set_override_cache_dirs(cls, write_cache_dir: str, read_cache_dirs: list[str] | None = None):
        cls._override_cache_dir = write_cache_dir or ""
        cls._override_read_cache_dirs = [cache_dir for cache_dir in (read_cache_dirs or []) if cache_dir]
        cls.invalidate_index_cache()

    @classmethod
    def clear_override_cache_dir(cls):
        cls._override_cache_dir = ""
        cls._override_read_cache_dirs = []
        cls.invalidate_index_cache()

    @classmethod
    def get_cache_index_path_for_dir(cls, cache_dir: str) -> str:
        if not cache_dir:
            return ""
        return os.path.join(cache_dir, cls.CACHE_INDEX_FILENAME)

    @classmethod
    def get_cache_search_dirs(cls) -> list[str]:
        cache_dirs = []

        write_dir = cls.get_cache_dir()
        if write_dir:
            cache_dirs.append(write_dir)

        for read_dir in cls._override_read_cache_dirs:
            if read_dir and read_dir not in cache_dirs:
                cache_dirs.append(read_dir)

        return cache_dirs

    @classmethod
    def get_cache_dir(cls) -> str:
        if cls._override_cache_dir:
            cache_dir = cls._override_cache_dir
            if not os.path.exists(cache_dir):
                os.makedirs(cache_dir)
            return cache_dir
        
        blend_filepath = bpy.data.filepath
        if not blend_filepath:
            return ""
        blend_dir = os.path.dirname(blend_filepath)
        if not blend_dir:
            return ""
        cache_dir = os.path.join(blend_dir, cls.CACHE_DIR_NAME)
        if not os.path.exists(cache_dir):
            os.makedirs(cache_dir)
        return cache_dir

    @classmethod
    def get_original_cache_dir(cls) -> str:
        blend_filepath = bpy.data.filepath
        if not blend_filepath:
            return ""
        blend_dir = os.path.dirname(blend_filepath)
        if not blend_dir:
            return ""
        return os.path.join(blend_dir, cls.CACHE_DIR_NAME)

    @classmethod
    def get_cache_index_path(cls) -> str:
        return cls.get_cache_index_path_for_dir(cls.get_cache_dir())

    @classmethod
    def get_cache_bundle_dir(cls) -> str:
        cache_dir = cls.get_cache_dir()
        if not cache_dir:
            return ""

        bundle_dir = os.path.join(cache_dir, cls.CACHE_BUNDLE_DIR_NAME)
        if not os.path.exists(bundle_dir):
            os.makedirs(bundle_dir)
        return bundle_dir

    @classmethod
    def get_cache_bundle_path(cls, cached_objects: dict[str, str]) -> str:
        if not cached_objects:
            return ""

        bundle_dir = cls.get_cache_bundle_dir()
        if not bundle_dir:
            return ""

        hasher = hashlib.sha256()
        hasher.update(f"bundle-v{cls.CACHE_VERSION}".encode("utf-8"))
        for obj_name, hash_value in sorted(cached_objects.items()):
            hasher.update(obj_name.encode("utf-8"))
            hasher.update(b"\0")
            hasher.update((hash_value or "").encode("utf-8"))
            hasher.update(b"\0")

        return os.path.join(bundle_dir, hasher.hexdigest() + ".blend")

    @classmethod
    def load_cache_index(cls, force_reload: bool = False, cache_dir: str = "") -> dict:
        if not cache_dir:
            cache_dir = cls.get_cache_dir()

        index_path = cls.get_cache_index_path_for_dir(cache_dir)
        if not index_path or not os.path.exists(index_path):
            cls.invalidate_index_cache(cache_dir)
            return {"version": cls.CACHE_VERSION, "entries": {}}
        
        try:
            current_mtime = os.path.getmtime(index_path)
            
            cached_index = cls._index_cache_by_path.get(index_path)
            cached_mtime = cls._index_cache_mtime_by_path.get(index_path)
            if not force_reload and cached_index is not None and cached_mtime == current_mtime:
                return cached_index
            
            with open(index_path, 'r', encoding='utf-8') as f:
                index = json.load(f)

            if int(index.get("version", 0) or 0) != cls.CACHE_VERSION:
                LOG.info(
                    f"ℹ️ 忽略旧版前处理缓存索引: {index_path} "
                    f"(found={index.get('version')}, expected={cls.CACHE_VERSION})"
                )
                cls.invalidate_index_cache(cache_dir)
                return {"version": cls.CACHE_VERSION, "entries": {}}
            
            cls._index_cache_by_path[index_path] = index
            cls._index_cache_mtime_by_path[index_path] = current_mtime
            return index
        except json.JSONDecodeError as e:
            LOG.warning(f"⚠️ 缓存索引文件损坏: {e}")
            return {"version": cls.CACHE_VERSION, "entries": {}}
        except Exception as e:
            LOG.warning(f"⚠️ 缓存索引文件读取失败: {e}")
            return {"version": cls.CACHE_VERSION, "entries": {}}

    @classmethod
    def _backup_and_rebuild_corrupted_index(cls, index_path: str, new_entries: list[dict]):
        try:
            backup_path = index_path + ".corrupted"
            counter = 1
            while os.path.exists(backup_path):
                backup_path = f"{index_path}.corrupted.{counter}"
                counter += 1
            shutil.copy2(index_path, backup_path)
            LOG.info(f"📦 已备份损坏的索引文件到: {backup_path}")
            os.remove(index_path)
            LOG.info("🧹 已删除损坏的索引文件，将重建缓存索引")
            
            index = {"version": cls.CACHE_VERSION, "entries": {}}
            for entry in new_entries:
                index["entries"][entry["hash_value"]] = {
                    "object_name": entry["obj_name"],
                    "cache_file": entry["cache_filename"],
                    "timestamp": entry["timestamp"],
                    "file_size": entry["file_size"],
                }
            cls._atomic_write_json(index_path, index)
        except Exception as e:
            LOG.warning(f"⚠️ 备份损坏索引文件失败: {e}")

    @classmethod
    def save_cache_index(cls, index: dict):
        index_path = cls.get_cache_index_path()
        if not index_path:
            return
        try:
            cls._atomic_write_json(index_path, index)
        except Exception as e:
            LOG.warning(f"⚠️ 缓存索引文件保存失败: {e}")

    @classmethod
    def _atomic_write_json(cls, filepath: str, data: dict):
        dir_path = os.path.dirname(filepath)
        fd, temp_path = tempfile.mkstemp(suffix='.tmp', dir=dir_path)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            if os.path.exists(filepath):
                backup_path = filepath + '.bak'
                try:
                    if os.path.exists(backup_path):
                        os.remove(backup_path)
                    os.rename(filepath, backup_path)
                except Exception:
                    os.remove(filepath)
            os.rename(temp_path, filepath)
            
            cls._index_cache_by_path[filepath] = data
            cls._index_cache_mtime_by_path[filepath] = os.path.getmtime(filepath)
        except Exception:
            if os.path.exists(temp_path):
                os.remove(temp_path)
            raise

    @classmethod
    def resolve_source_object(cls, obj_name: str):
        requested_name = obj_name or ""
        obj = bpy.data.objects.get(requested_name)
        if obj is not None:
            return obj, obj.name

        source_obj_name = ObjectPrefixHelper.resolve_source_object_name(requested_name)
        obj = bpy.data.objects.get(source_obj_name)
        if obj is not None:
            return obj, obj.name

        return None, source_obj_name

    @classmethod
    def tag_runtime_copy(cls, copy_obj, requested_name: str, source_name: str, hash_value: str = ""):
        if copy_obj is None:
            return

        try:
            copy_obj[cls.COPY_REQUESTED_PROP] = requested_name or ""
            copy_obj[cls.COPY_SOURCE_PROP] = source_name or ""
            copy_obj[cls.COPY_HASH_PROP] = hash_value or ""
        except Exception:
            pass

    @classmethod
    def runtime_copy_matches(cls, copy_obj, requested_name: str, source_name: str, hash_value: str = "") -> bool:
        if copy_obj is None:
            return False

        try:
            stored_requested = copy_obj.get(cls.COPY_REQUESTED_PROP, "")
            stored_source = copy_obj.get(cls.COPY_SOURCE_PROP, "")
            stored_hash = copy_obj.get(cls.COPY_HASH_PROP, "")
        except Exception:
            return False

        if requested_name and stored_requested != requested_name:
            return False
        if source_name and stored_source != source_name:
            return False
        if hash_value and stored_hash != hash_value:
            return False

        return bool(stored_requested or stored_source or stored_hash)

    @classmethod
    def remove_runtime_copy(cls, copy_name: str):
        if not copy_name:
            return

        existing_copy = bpy.data.objects.get(copy_name)
        if existing_copy is None:
            return

        try:
            bpy.data.objects.remove(existing_copy, do_unlink=True)
        except Exception:
            pass

    @classmethod
    def _shapekey_bake_signature(cls) -> str:
        """未勾选形态键烘焙的输入签名：开关状态 + 未勾选键名。

        前处理副本的网格与形态键数据取决于这两者，必须掺进对象哈希，
        否则切换勾选或开关后会命中按旧口径烘焙的副本。
        """
        try:
            from .export_helper import BlueprintExportHelper

            enabled = bool(BlueprintExportHelper.should_bake_disabled_shape_keys())
            names = sorted(BlueprintExportHelper.get_disabled_shape_key_export_names()) if enabled else []
        except Exception:
            return "shapekey-bake=unavailable"
        return f"shapekey-bake={'on' if enabled else 'off'}:{','.join(names)}:rev{cls.SHAPEKEY_BAKE_REVISION}"

    @classmethod
    def compute_object_hash(cls, obj_name: str, *, preserve_shapes=False) -> str:
        obj, source_obj_name = cls.resolve_source_object(obj_name)
        if obj is None:
            return ""

        hasher = hashlib.sha256()

        hasher.update(f"pipeline-v{cls.PIPELINE_HASH_VERSION}".encode('utf-8'))
        hasher.update(cls._shapekey_bake_signature().encode('utf-8'))
        hasher.update(source_obj_name.encode('utf-8'))
        hasher.update(obj.type.encode('utf-8'))
        hasher.update(struct.pack('<?', GlobalProterties.enable_non_mirror_workflow()))
        hasher.update(struct.pack('<?', GlobalProterties.apply_all_modifiers()))

        # 「导出前关闭副本修改器」会改变副本几何（不再应用修改器），必须进哈希，
        # 否则切换开关后会命中按另一种语义生成的旧缓存。未勾选时不写入任何内容，
        # 避免让既有缓存整体失效。局部 import 与本文件既有写法一致（避免循环依赖）。
        try:
            from .export_helper import BlueprintExportHelper

            if BlueprintExportHelper.should_disable_copy_modifiers_on_export():
                hasher.update(b"disable-copy-modifiers=on")
        except Exception:
            pass

        loc = numpy.array(obj.location, dtype=numpy.float32)
        rot = numpy.array(obj.rotation_euler, dtype=numpy.float32)
        scl = numpy.array(obj.scale, dtype=numpy.float32)
        hasher.update(loc.tobytes())
        hasher.update(rot.tobytes())
        hasher.update(scl.tobytes())

        if obj.type == 'MESH' and obj.data:
            mesh = obj.data
            attributes = getattr(mesh, "attributes", None)
            for attribute_name in (
                IMPORTED_NORMAL_XYZ,
                IMPORTED_TANGENT_XYZ,
                IMPORTED_TANGENT_W,
            ):
                attribute = attributes.get(attribute_name) if attributes is not None else None
                if attribute is None:
                    continue
                hasher.update(attribute_name.encode("utf-8"))
                if attribute.data_type == "FLOAT_VECTOR":
                    values = numpy.empty(len(attribute.data) * 3, dtype=numpy.float32)
                    attribute.data.foreach_get("vector", values)
                else:
                    values = numpy.empty(len(attribute.data), dtype=numpy.float32)
                    attribute.data.foreach_get("value", values)
                hasher.update(values.tobytes())
            if preserve_shapes:
                from .frame_table_cache import hash_mesh_topology

                hasher.update(b"preserved-shape-layout-v1")
                hash_mesh_topology(hasher, mesh)

            n_verts = len(mesh.vertices)
            if n_verts > 0:
                verts = numpy.empty(n_verts * 3, dtype=numpy.float32)
                mesh.vertices.foreach_get('co', verts)
                hasher.update(verts.tobytes())

            n_loops = len(mesh.loops)
            if "TEXCOORD.xy" in mesh.uv_layers or "TEXCOORD2.xy" in mesh.uv_layers:
                from ..common.global_config import GlobalConfig
                from ..common.logic_name import LogicName

                if GlobalConfig.logic_name == LogicName.ZZMI:
                    active_uv = mesh.uv_layers.active
                    active_name = active_uv.name if active_uv is not None else ""
                    hasher.update(f"zzmi-uv-primary-v2:{active_name}".encode('utf-8'))
            for uv_layer in mesh.uv_layers:
                hasher.update(uv_layer.name.encode('utf-8'))
                if n_loops > 0:
                    uv_data = numpy.empty(n_loops * 2, dtype=numpy.float32)
                    uv_layer.data.foreach_get('uv', uv_data)
                    hasher.update(uv_data.tobytes())

            color_attributes = getattr(mesh, 'color_attributes', None)
            vertex_colors = getattr(mesh, 'vertex_colors', None)
            if color_attributes:
                for color_attr in color_attributes:
                    if not cls._should_hash_color_attribute(color_attr):
                        continue
                    hasher.update(color_attr.name.encode('utf-8'))
                    color_data = read_color_attribute_data(color_attr)
                    if color_data.size > 0:
                        hasher.update(color_data.astype(numpy.float32).tobytes())
            elif vertex_colors:
                for color_attr in vertex_colors:
                    if not cls._should_hash_color_attribute(color_attr):
                        continue
                    hasher.update(color_attr.name.encode('utf-8'))
                    color_data = read_color_attribute_data(color_attr)
                    if color_data.size > 0:
                        hasher.update(color_data.astype(numpy.float32).tobytes())

        for modifier in obj.modifiers:
            hasher.update(modifier.type.encode('utf-8'))
            hasher.update(modifier.name.encode('utf-8'))
            hasher.update(struct.pack('<?', modifier.show_viewport))
            cls._hash_rna_properties(hasher, modifier)

        if obj.type == 'MESH' and obj.data and obj.data.shape_keys:
            if any(modifier.show_viewport for modifier in obj.modifiers):
                hasher.update(b"modifier-reference-shape-v1")
            key_blocks = obj.data.shape_keys.key_blocks
            hasher.update(struct.pack('<I', len(key_blocks)))
            for kb in key_blocks:
                hasher.update(kb.name.encode('utf-8'))
                hasher.update(struct.pack('<d', kb.value))
                hasher.update(struct.pack('<?', kb.mute))
                if preserve_shapes:
                    hasher.update(json.dumps([
                        kb.relative_key.name if kb.relative_key else None,
                        kb.vertex_group, kb.slider_min, kb.slider_max,
                        obj.data.shape_keys.use_relative,
                    ], ensure_ascii=False).encode("utf-8"))
                if kb.data:
                    n_sk_verts = len(kb.data)
                    if n_sk_verts > 0:
                        sk_verts = numpy.empty(n_sk_verts * 3, dtype=numpy.float32)
                        kb.data.foreach_get('co', sk_verts)
                        hasher.update(sk_verts.tobytes())

        for vg in obj.vertex_groups:
            hasher.update(vg.name.encode('utf-8'))

        if obj.type == 'MESH' and obj.data and obj.vertex_groups:
            mesh = obj.data
            weight_bytes = bytearray()
            for vert in mesh.vertices:
                for group_elem in vert.groups:
                    weight_bytes.extend(struct.pack('<If', group_elem.group, group_elem.weight))
            if weight_bytes:
                hasher.update(bytes(weight_bytes))

        for constraint in obj.constraints:
            hasher.update(constraint.type.encode('utf-8'))
            hasher.update(constraint.name.encode('utf-8'))
            cls._hash_rna_properties(hasher, constraint)

        return hasher.hexdigest()

    @classmethod
    def _should_hash_color_attribute(cls, color_attr) -> bool:
        attr_name = str(getattr(color_attr, "name", "") or "")
        return attr_name.startswith("COLOR")

    @classmethod
    def _hash_rna_properties(cls, hasher, rna_obj):
        try:
            for prop in rna_obj.bl_rna.properties:
                if prop.is_readonly:
                    continue
                try:
                    prop_identifier = prop.identifier
                    prop_value = getattr(rna_obj, prop_identifier, None)
                    if prop_value is None:
                        continue
                    hasher.update(prop_identifier.encode('utf-8'))
                    if isinstance(prop_value, (bool, int, float)):
                        hasher.update(struct.pack('<d', float(prop_value)))
                    elif isinstance(prop_value, str):
                        hasher.update(prop_value.encode('utf-8'))
                    elif hasattr(prop_value, 'name'):
                        hasher.update(prop_value.name.encode('utf-8'))
                    elif isinstance(prop_value, (tuple, list)):
                        for item in prop_value:
                            if isinstance(item, (bool, int, float)):
                                hasher.update(struct.pack('<d', float(item)))
                            elif isinstance(item, str):
                                hasher.update(item.encode('utf-8'))
                except Exception:
                    pass
        except Exception:
            pass

    @classmethod
    def has_cache(cls, hash_value: str) -> bool:
        cache_dir, entry = cls.resolve_cache_entry(hash_value)
        if not entry:
            return False

        cache_file = os.path.join(cache_dir, entry.get("cache_file", ""))
        return os.path.exists(cache_file)

    @classmethod
    def resolve_cache_entry(cls, hash_value: str) -> tuple[str, dict]:
        if not hash_value:
            return "", {}

        for cache_dir in cls.get_cache_search_dirs():
            index = cls.load_cache_index(cache_dir=cache_dir)
            entry = index.get("entries", {}).get(hash_value)
            if not entry:
                continue

            cache_file = os.path.join(cache_dir, entry.get("cache_file", ""))
            if os.path.exists(cache_file):
                return cache_dir, entry

        return "", {}

    @classmethod
    def get_sidecar_path_for_dir(cls, cache_dir: str, hash_value: str, suffix: str) -> str:
        if not cache_dir or not hash_value or not suffix:
            return ""
        return os.path.join(cache_dir, f"{hash_value}.{suffix}")

    @classmethod
    def has_sidecar(cls, hash_value: str, suffix: str) -> bool:
        if not hash_value or not suffix:
            return False

        cache_dir, _entry = cls.resolve_cache_entry(hash_value)
        if cache_dir:
            sidecar_path = cls.get_sidecar_path_for_dir(cache_dir, hash_value, suffix)
            if sidecar_path and os.path.exists(sidecar_path):
                return True

        for search_dir in cls.get_cache_search_dirs():
            sidecar_path = cls.get_sidecar_path_for_dir(search_dir, hash_value, suffix)
            if sidecar_path and os.path.exists(sidecar_path):
                return True

        return False

    @classmethod
    def save_pickle_sidecar(cls, hash_value: str, suffix: str, payload) -> bool:
        cache_dir = cls.get_cache_dir()
        if not cache_dir or not hash_value or not suffix:
            return False

        sidecar_path = cls.get_sidecar_path_for_dir(cache_dir, hash_value, suffix)
        if not sidecar_path:
            return False

        temp_path = sidecar_path + ".tmp"
        try:
            with open(temp_path, "wb") as file_obj:
                pickle.dump(payload, file_obj, protocol=pickle.HIGHEST_PROTOCOL)
            os.replace(temp_path, sidecar_path)
            return True
        except Exception as exc:
            LOG.warning(f"侧车缓存保存失败 {hash_value}.{suffix}: {exc}")
            try:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
            except Exception:
                pass
            return False

    @classmethod
    def load_pickle_sidecar(cls, hash_value: str, suffix: str):
        if not hash_value or not suffix:
            return None

        cache_dir, _entry = cls.resolve_cache_entry(hash_value)
        candidate_dirs = []
        if cache_dir:
            candidate_dirs.append(cache_dir)
        for search_dir in cls.get_cache_search_dirs():
            if search_dir and search_dir not in candidate_dirs:
                candidate_dirs.append(search_dir)

        for candidate_dir in candidate_dirs:
            sidecar_path = cls.get_sidecar_path_for_dir(candidate_dir, hash_value, suffix)
            if not sidecar_path or not os.path.exists(sidecar_path):
                continue

            try:
                with open(sidecar_path, "rb") as file_obj:
                    return pickle.load(file_obj)
            except Exception as exc:
                LOG.warning(f"侧车缓存加载失败 {hash_value}.{suffix}: {exc}")
                return None

        return None

    @classmethod
    def save_to_cache(cls, obj_name: str, copy_name: str, hash_value: str):
        copy_obj = bpy.data.objects.get(copy_name)
        if not copy_obj:
            LOG.warning(f"⚠️ 缓存保存跳过: 找不到副本物体 {copy_name}")
            return
        if copy_obj.type != 'MESH':
            LOG.warning(f"⚠️ 缓存保存跳过: {copy_name} 不是网格类型 (类型: {copy_obj.type})")
            return
        if not copy_obj.data:
            LOG.warning(f"⚠️ 缓存保存跳过: {copy_name} 没有网格数据")
            return

        cache_dir = cls.get_cache_dir()
        if not cache_dir:
            LOG.warning(f"⚠️ 缓存保存跳过: 无法获取缓存目录 (blend文件可能未保存)")
            return

        cache_filename = f"{hash_value}.blend"
        cache_filepath = os.path.join(cache_dir, cache_filename)

        saved_materials = []
        for slot in copy_obj.material_slots:
            saved_materials.append(slot.material)
            slot.material = None

        try:
            datablocks = {copy_obj, copy_obj.data}
            cls._write_mesh_cache(cache_filepath, datablocks)
        except Exception as e:
            LOG.warning(f"⚠️ 缓存文件保存失败 {obj_name}: {e}")
            for i, mat in enumerate(saved_materials):
                if i < len(copy_obj.material_slots):
                    copy_obj.material_slots[i].material = mat
            return

        for i, mat in enumerate(saved_materials):
            if i < len(copy_obj.material_slots):
                copy_obj.material_slots[i].material = mat

        file_size = os.path.getsize(cache_filepath) if os.path.exists(cache_filepath) else 0
        timestamp = int(os.path.getmtime(cache_filepath)) if os.path.exists(cache_filepath) else 0

        cls._add_entry_to_cache_index(hash_value, obj_name, cache_filename, timestamp, file_size)
        LOG.info(f"   💾 缓存已保存: {obj_name} -> {cache_filename}")

    @classmethod
    def _add_entry_to_cache_index(cls, hash_value: str, obj_name: str, cache_filename: str, timestamp: int, file_size: int):
        index_path = cls.get_cache_index_path()
        if not index_path:
            return
        
        max_retries = 5
        retry_delay = 0.1
        
        for attempt in range(max_retries):
            try:
                index = cls.load_cache_index(force_reload=True)
                
                if "entries" not in index:
                    index["entries"] = {}
                
                index["entries"][hash_value] = {
                    "object_name": obj_name,
                    "cache_file": cache_filename,
                    "timestamp": timestamp,
                    "file_size": file_size,
                }
                
                cls._atomic_write_json(index_path, index)
                return
                
            except json.JSONDecodeError as e:
                LOG.warning(f"⚠️ 缓存索引文件损坏，将备份并重建: {e}")
                entry = {
                    "hash_value": hash_value,
                    "obj_name": obj_name,
                    "cache_filename": cache_filename,
                    "timestamp": timestamp,
                    "file_size": file_size,
                }
                cls._backup_and_rebuild_corrupted_index(index_path, [entry])
                return
            except Exception as e:
                if attempt < max_retries - 1:
                    import time
                    time.sleep(retry_delay)
                    retry_delay *= 2
                else:
                    LOG.warning(f"⚠️ 缓存索引保存失败 (重试 {max_retries} 次后): {e}")

    @classmethod
    def batch_save_to_cache(cls, items: list[tuple[str, str, str]]) -> int:
        """
        批量保存缓存，减少索引文件IO次数
        items: [(obj_name, copy_name, hash_value), ...]
        返回成功保存的数量
        """
        if not items:
            return 0
        
        cache_dir = cls.get_cache_dir()
        if not cache_dir:
            LOG.warning("⚠️ 批量缓存保存跳过: 无法获取缓存目录")
            return 0
        
        cache_entries = []
        saved_count = 0
        
        for obj_name, copy_name, hash_value in items:
            copy_obj = bpy.data.objects.get(copy_name)
            if not copy_obj:
                LOG.warning(f"⚠️ 缓存保存跳过: 找不到副本物体 {copy_name}")
                continue
            if copy_obj.type != 'MESH':
                continue
            if not copy_obj.data:
                continue
            
            cache_filename = f"{hash_value}.blend"
            cache_filepath = os.path.join(cache_dir, cache_filename)
            
            saved_materials = []
            for slot in copy_obj.material_slots:
                saved_materials.append(slot.material)
                slot.material = None
            
            try:
                datablocks = {copy_obj, copy_obj.data}
                cls._write_mesh_cache(cache_filepath, datablocks)
            except Exception as e:
                LOG.warning(f"⚠️ 缓存文件保存失败 {obj_name}: {e}")
                for i, mat in enumerate(saved_materials):
                    if i < len(copy_obj.material_slots):
                        copy_obj.material_slots[i].material = mat
                continue
            
            for i, mat in enumerate(saved_materials):
                if i < len(copy_obj.material_slots):
                    copy_obj.material_slots[i].material = mat
            
            file_size = os.path.getsize(cache_filepath) if os.path.exists(cache_filepath) else 0
            timestamp = int(os.path.getmtime(cache_filepath)) if os.path.exists(cache_filepath) else 0
            
            cache_entries.append({
                "hash_value": hash_value,
                "obj_name": obj_name,
                "cache_filename": cache_filename,
                "timestamp": timestamp,
                "file_size": file_size,
            })
            saved_count += 1
        
        if cache_entries:
            cls._batch_add_entries_to_cache_index(cache_entries)
            LOG.info(f"   💾 批量缓存已保存: {saved_count} 个物体")
        
        return saved_count

    @classmethod
    def _batch_add_entries_to_cache_index(cls, entries: list[dict]):
        """批量添加条目到缓存索引，只读写一次文件"""
        if not entries:
            return
        
        index_path = cls.get_cache_index_path()
        if not index_path:
            return
        
        max_retries = 5
        retry_delay = 0.1
        
        for attempt in range(max_retries):
            try:
                index = cls.load_cache_index(force_reload=True)
                
                if "entries" not in index:
                    index["entries"] = {}
                
                for entry in entries:
                    index["entries"][entry["hash_value"]] = {
                        "object_name": entry["obj_name"],
                        "cache_file": entry["cache_filename"],
                        "timestamp": entry["timestamp"],
                        "file_size": entry["file_size"],
                    }
                
                cls._atomic_write_json(index_path, index)
                return
                
            except json.JSONDecodeError as e:
                LOG.warning(f"⚠️ 缓存索引文件损坏，将备份并重建: {e}")
                cls._backup_and_rebuild_corrupted_index(index_path, entries)
                return
            except Exception as e:
                if attempt < max_retries - 1:
                    import time
                    time.sleep(retry_delay)
                    retry_delay *= 2
                else:
                    LOG.warning(f"⚠️ 批量缓存索引保存失败 (重试 {max_retries} 次后): {e}")

    @classmethod
    def merge_cache_dir(cls, source_cache_dir: str, target_cache_dir: str = "") -> int:
        if not source_cache_dir or not os.path.exists(source_cache_dir):
            return 0

        if not target_cache_dir:
            target_cache_dir = cls.get_original_cache_dir() or cls.get_cache_dir()
        if not target_cache_dir:
            return 0

        os.makedirs(target_cache_dir, exist_ok=True)

        source_index = cls.load_cache_index(force_reload=True, cache_dir=source_cache_dir)
        source_entries = source_index.get("entries", {})
        if not source_entries:
            return 0

        target_index = cls.load_cache_index(force_reload=True, cache_dir=target_cache_dir)
        if "entries" not in target_index:
            target_index["entries"] = {}

        merged_count = 0
        target_updated = False

        for hash_value, entry in source_entries.items():
            cache_filename = entry.get("cache_file", "")
            if not cache_filename:
                continue

            source_file = os.path.join(source_cache_dir, cache_filename)
            if not os.path.exists(source_file):
                continue

            target_file = os.path.join(target_cache_dir, cache_filename)
            if not os.path.exists(target_file):
                shutil.copy2(source_file, target_file)

            normalized_entry = {
                "object_name": entry.get("object_name", ""),
                "cache_file": cache_filename,
                "timestamp": entry.get("timestamp", 0),
                "file_size": entry.get("file_size", 0),
            }

            if target_index["entries"].get(hash_value) == normalized_entry and os.path.exists(target_file):
                continue

            target_index["entries"][hash_value] = normalized_entry
            target_updated = True
            merged_count += 1

        if target_updated:
            target_index_path = cls.get_cache_index_path_for_dir(target_cache_dir)
            cls._atomic_write_json(target_index_path, target_index)

        return merged_count

    @classmethod
    def load_from_cache(cls, obj_name: str, hash_value: str) -> bool:
        cache_dir, entry = cls.resolve_cache_entry(hash_value)
        if not entry:
            return False

        cache_filepath = os.path.join(cache_dir, entry["cache_file"])

        if not os.path.exists(cache_filepath):
            return False

        copy_name = f"{obj_name}_copy"
        _, source_obj_name = cls.resolve_source_object(obj_name)

        existing_copy = bpy.data.objects.get(copy_name)
        if existing_copy:
            if cls.runtime_copy_matches(existing_copy, obj_name, source_obj_name, hash_value):
                return True
            cls.remove_runtime_copy(copy_name)

        try:
            with bpy.data.libraries.load(cache_filepath) as (data_from, data_to):
                all_cached_names = list(data_from.objects)
                LOG.debug(f"   📦 缓存文件中的物体: {all_cached_names}")
                
                target_obj_name = None
                for name in data_from.objects:
                    if name == copy_name or name == obj_name or name == f"{obj_name}_copy":
                        target_obj_name = name
                        break
                
                if not target_obj_name:
                    for name in data_from.objects:
                        if name.endswith('_copy') and name[:-5] == obj_name:
                            target_obj_name = name
                            break
                
                if not target_obj_name and data_from.objects:
                    target_obj_name = data_from.objects[0]
                    LOG.warning(f"   ⚠️ 缓存文件中未找到精确匹配的物体，使用第一个: {target_obj_name}")
                
                if target_obj_name:
                    data_to.objects = [target_obj_name]
                else:
                    LOG.warning(f"⚠️ 缓存文件中未找到物体 {obj_name}")
                    return False

            if not data_to.objects or len(data_to.objects) == 0:
                LOG.warning(f"⚠️ 缓存文件中未找到物体 {obj_name}")
                return False

            loaded_obj = data_to.objects[0]

            loaded_obj.name = copy_name
            if loaded_obj.data:
                loaded_obj.data.name = f"{copy_name}_mesh"

            bpy.context.scene.collection.objects.link(loaded_obj)
            cls.tag_runtime_copy(loaded_obj, obj_name, source_obj_name, hash_value)

            loaded_obj.location = (0, 0, 0)
            loaded_obj.rotation_euler = (0, 0, 0)
            loaded_obj.scale = (1, 1, 1)

            LOG.info(f"   📦 缓存已加载: {obj_name} <- {entry['cache_file']}")
            return True

        except Exception as e:
            LOG.warning(f"⚠️ 缓存加载失败 {obj_name}: {e}")

            if copy_name in bpy.data.objects:
                try:
                    bpy.data.objects.remove(bpy.data.objects[copy_name], do_unlink=True)
                except Exception:
                    pass

            return False

    @classmethod
    def load_batch_from_cache_bundle(cls, cached_objects: dict[str, str]) -> tuple[set[str], dict[str, str]]:
        loaded_objects: set[str] = set()
        if not cls.ENABLE_CACHE_BUNDLES or not cached_objects:
            return loaded_objects, dict(cached_objects)

        bundle_path = cls.get_cache_bundle_path(cached_objects)
        if not bundle_path or not os.path.exists(bundle_path):
            return loaded_objects, dict(cached_objects)

        requested_info: dict[str, tuple[str, str, str]] = {}
        for obj_name, hash_value in cached_objects.items():
            copy_name = f"{obj_name}_copy"
            _, source_obj_name = cls.resolve_source_object(obj_name)

            existing_copy = bpy.data.objects.get(copy_name)
            if existing_copy:
                if cls.runtime_copy_matches(existing_copy, obj_name, source_obj_name, hash_value):
                    loaded_objects.add(obj_name)
                    continue
                cls.remove_runtime_copy(copy_name)

            requested_info[copy_name] = (obj_name, source_obj_name, hash_value)

        if not requested_info:
            return loaded_objects, {}

        try:
            with bpy.data.libraries.load(bundle_path) as (data_from, data_to):
                available_names = set(data_from.objects)
                wanted_names = [
                    copy_name
                    for copy_name in requested_info.keys()
                    if copy_name in available_names
                ]
                missing_names = set(requested_info.keys()) - set(wanted_names)
                if missing_names:
                    LOG.warning(f"⚠️ 缓存 bundle 缺少 {len(missing_names)} 个物体，将回退到单对象缓存")
                    try:
                        os.remove(bundle_path)
                    except Exception:
                        pass
                    return loaded_objects, {
                        obj_name: hash_value
                        for obj_name, hash_value in cached_objects.items()
                        if obj_name not in loaded_objects
                    }
                data_to.objects = wanted_names

            for loaded_obj in data_to.objects:
                if loaded_obj is None:
                    continue

                requested_name = loaded_obj.get(cls.COPY_REQUESTED_PROP, "")
                if not requested_name:
                    loaded_name = loaded_obj.name
                    requested_name = loaded_name[:-5] if loaded_name.endswith("_copy") else loaded_name

                if requested_name not in cached_objects:
                    bpy.data.objects.remove(loaded_obj, do_unlink=True)
                    continue

                hash_value = cached_objects[requested_name]
                copy_name = f"{requested_name}_copy"
                _, source_obj_name = cls.resolve_source_object(requested_name)

                loaded_obj.name = copy_name
                if loaded_obj.data:
                    loaded_obj.data.name = f"{copy_name}_mesh"

                bpy.context.scene.collection.objects.link(loaded_obj)
                cls.tag_runtime_copy(loaded_obj, requested_name, source_obj_name, hash_value)
                loaded_obj.location = (0, 0, 0)
                loaded_obj.rotation_euler = (0, 0, 0)
                loaded_obj.scale = (1, 1, 1)
                loaded_objects.add(requested_name)

            if loaded_objects:
                LOG.info(f"   📦 缓存 bundle 已加载: {len(loaded_objects)} 个物体")

        except Exception as e:
            LOG.warning(f"⚠️ 缓存 bundle 加载失败，将回退到单对象缓存: {e}")
            for obj_name in cached_objects.keys():
                copy_name = f"{obj_name}_copy"
                existing_copy = bpy.data.objects.get(copy_name)
                if existing_copy and not cls.runtime_copy_matches(
                    existing_copy,
                    obj_name,
                    cls.resolve_source_object(obj_name)[1],
                    cached_objects[obj_name],
                ):
                    cls.remove_runtime_copy(copy_name)
            return set(), dict(cached_objects)

        pending_objects = {
            obj_name: hash_value
            for obj_name, hash_value in cached_objects.items()
            if obj_name not in loaded_objects
        }
        return loaded_objects, pending_objects

    @classmethod
    def save_cache_bundle(cls, cached_objects: dict[str, str]) -> bool:
        if not cls.ENABLE_CACHE_BUNDLES or not cached_objects:
            return False

        bundle_path = cls.get_cache_bundle_path(cached_objects)
        if not bundle_path:
            return False
        if os.path.exists(bundle_path):
            return True

        datablocks = set()
        for obj_name, hash_value in cached_objects.items():
            copy_name = f"{obj_name}_copy"
            copy_obj = bpy.data.objects.get(copy_name)
            _, source_obj_name = cls.resolve_source_object(obj_name)
            if not cls.runtime_copy_matches(copy_obj, obj_name, source_obj_name, hash_value):
                return False
            datablocks.add(copy_obj)
            if copy_obj.data:
                datablocks.add(copy_obj.data)

        if not datablocks:
            return False

        temp_path = bundle_path + ".writing.blend"
        try:
            if os.path.exists(temp_path):
                os.remove(temp_path)
            bpy.data.libraries.write(temp_path, datablocks, compress=False, fake_user=True)
            os.replace(temp_path, bundle_path)
            LOG.info(f"   📦 缓存 bundle 已保存: {len(cached_objects)} 个物体 -> {os.path.basename(bundle_path)}")
            return True
        except Exception as e:
            LOG.warning(f"⚠️ 缓存 bundle 保存失败: {e}")
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except Exception:
                    pass
            return False

    @classmethod
    def _iter_cache_files(cls, cache_dir):
        root = os.path.realpath(cache_dir)
        def inside(path):
            try:
                return os.path.normcase(os.path.commonpath((root, os.path.realpath(path)))) == os.path.normcase(root)
            except ValueError:
                return False
        is_junction = getattr(os.path, 'isjunction', lambda path: False)
        for directory, folders, files in os.walk(cache_dir, followlinks=False):
            folders[:] = [name for name in folders
                          if not os.path.islink(os.path.join(directory, name))
                          and not is_junction(os.path.join(directory, name))
                          and inside(os.path.join(directory, name))]
            for name in files:
                path = os.path.join(directory, name)
                if inside(path):
                    yield path

    @classmethod
    def clear_cache(cls) -> int:
        cache_dir = cls.get_cache_dir()
        if not cache_dir or not os.path.exists(cache_dir):
            return 0

        cleared_count = 0
        for filepath in cls._iter_cache_files(cache_dir):
            try:
                if os.path.isfile(filepath):
                    os.remove(filepath)
                    cleared_count += 1
            except Exception as e:
                LOG.warning(f"⚠️ 删除缓存文件失败 {os.path.basename(filepath)}: {e}")

        cls.invalidate_index_cache()
        LOG.info(f"🧹 缓存已清空: 删除 {cleared_count} 个文件")
        return cleared_count

    @classmethod
    def get_cache_stats(cls) -> dict:
        cache_dir = cls.get_cache_dir()
        if not cache_dir or not os.path.exists(cache_dir):
            return {"file_count": 0, "total_size": 0}

        file_count = 0
        total_size = 0

        for filepath in cls._iter_cache_files(cache_dir):
            try:
                file_count += 1
                total_size += os.path.getsize(filepath)
            except OSError:
                continue

        return {"file_count": file_count, "total_size": total_size}

    @classmethod
    def format_size(cls, size_bytes: int) -> str:
        if size_bytes < 1024:
            return f"{size_bytes} B"
        elif size_bytes < 1024 * 1024:
            return f"{size_bytes / 1024:.1f} KB"
        elif size_bytes < 1024 * 1024 * 1024:
            return f"{size_bytes / (1024 * 1024):.1f} MB"
        else:
            return f"{size_bytes / (1024 * 1024 * 1024):.2f} GB"


def register():
    pass


def unregister():
    pass
