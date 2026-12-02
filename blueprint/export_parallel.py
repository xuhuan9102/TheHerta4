import bpy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed

from ..common.global_config import GlobalConfig
from ..common.global_properties import GlobalProterties
from ..common.logic_name import LogicName
from ..utils.log_utils import LOG
from ..utils.shapekey_utils import ShapeKeyUtils
from ..utils.timer_utils import TimerUtils
from .model import BluePrintModel
from .export_helper import BlueprintExportHelper
from .preprocess import PreProcessHelper
from .preprocess_cache import PreProcessCache
from .preprocess_parallel import ParallelPreprocessCoordinator
from ..ui.universal.efmi import ExportEFMI
from ..ui.universal.gimi import ExportGIMI
from ..ui.universal.himi import ExportHIMI
from ..ui.universal.identityv import ExportIdentityV
from ..ui.universal.snowbreak import ExportSnowBreak
from ..ui.universal.srmi import ExportSRMI
from ..ui.universal.unity import ExportUnity
from ..ui.wwmi.wwmi_export import ExportWWMI
from ..ui.universal.yysls import ExportYYSLS
from ..ui.universal.zzmi import ExportZZMI


def _raise_for_unknown_logic_name() -> None:
    raise ParallelExportError(
        "当前游戏预设未加载或不受支持，未执行任何主导出逻辑。"
        f" 当前 logic_name='{GlobalConfig.logic_name}'，请先确认全局设置中的游戏预设已正确加载。"
    )


class ParallelExportError(RuntimeError):
    pass


def _call_runtime_recorder(method_name: str, *args) -> None:
    """调用 helper 上的导出期登记方法；helper 缺该方法或实现抛错时静默跳过。

    登记只是给后处理节点用的附加信息：helper 可能来自局部升级的旧文件、测试桩或裁剪环境，
    缺方法或抛异常都不得让本轮导出失败。本函数刻意留在本模块内 —— tests 会把
    blueprint.export_helper 整体替换成桩对象，跨模块导入这个兜底函数会直接 ImportError。
    """
    recorder = getattr(BlueprintExportHelper, method_name, None)
    if not callable(recorder):
        return
    try:
        recorder(*args)
    except Exception:
        pass


def _run_exporter(exporter, method_name: str = "export"):
    """登记当前导出器后再执行导出方法。

    后处理节点在导出结束之后才运行，需要从运行时缓存拿导出器反查 DrawIB / ini 路径；
    这里只写入、不清理（清理由下一次导出的 reset_direct_export_runtime_state 负责）。
    """
    _call_runtime_recorder("set_current_exporter", exporter)
    getattr(exporter, method_name)()


class ExportRoundExecutor:
    """导出轮次执行器，管理单次导出的完整生命周期（前处理→蓝图解析→导出→清理）"""

    @classmethod
    def execute_round(cls, tree, round_plan: dict, allow_parallel_preprocess: bool = True, pose_shading=None) -> dict:
        BluePrintModel.clear_object_name_mapping()
        BlueprintExportHelper.set_runtime_blueprint_tree(tree)
        BlueprintExportHelper.calculate_max_export_count(tree)
        nested_trees = cls.collect_nested_trees(tree)
        PreProcessHelper.recover_blueprint_node_references(tree, nested_trees)
        BlueprintExportHelper.validate_object_info_references(tree)

        try:
            if pose_shading is None and getattr(tree, "use_current_pose_shading", False):
                from ..utils.current_pose_shading import capture

                pose_shading = capture(tree, BlueprintExportHelper.collect_connected_preprocess_object_names(tree))
            cls._prepare_round_state(tree, round_plan)

            object_names = cls.collect_object_names_from_tree(tree)

            TimerUtils.start_stage("前处理")
            if allow_parallel_preprocess and GlobalProterties.enable_parallel_preprocess():
                LOG.info("   ⚡ 已启用并行前处理")
                original_to_copy_map = ParallelPreprocessCoordinator.execute_preprocess(object_names)
            else:
                if not allow_parallel_preprocess and GlobalProterties.enable_parallel_preprocess():
                    LOG.info("   ℹ️ 当前轮次运行在并行导出子进程中，已禁用嵌套并行前处理，改为当前轮次独立串行前处理")
                original_to_copy_map = PreProcessHelper.execute_preprocess(object_names)

            if original_to_copy_map:
                if pose_shading:
                    from ..utils.current_pose_shading import apply_to_copies

                    apply_to_copies(original_to_copy_map, pose_shading)
                PreProcessHelper.update_blueprint_node_references(tree, nested_trees)
            TimerUtils.end_stage("前处理")

            TimerUtils.start_stage("蓝图解析")
            blueprint_model = cls._build_blueprint_model(tree)
            # 导出期缓存：后处理节点在导出结束**之后**才执行，需要本轮的蓝图模型
            # 反查「选中的物体属于哪个 DrawIB」。这里只写入不清理（见 _run_exporter 注释）。
            _call_runtime_recorder("set_current_blueprint_model", blueprint_model)
            TimerUtils.end_stage("蓝图解析")

            if round_plan.get("generate_ini"):
                cls.export_with_ini(blueprint_model)
            else:
                cls.export_buffers_only(blueprint_model)

            if round_plan.get("generate_classification_report"):
                BlueprintExportHelper.generate_shapekey_classification_report(blueprint_model)

            buffer_size = cls.get_buffer_folder_size(round_plan["buffer_folder_name"])

            return {
                "blueprint_model": blueprint_model,
                "buffer_size": buffer_size,
                "buffer_folder_name": round_plan["buffer_folder_name"],
                "object_count": len(blueprint_model.ordered_draw_obj_data_model_list),
            }
        finally:
            PreProcessHelper.cleanup_copies(silent=True)

    @classmethod
    def _prepare_round_state(cls, tree, round_plan: dict):
        shape_key_mode = round_plan.get("shapekey_mode", "unchanged")
        if shape_key_mode != "unchanged":
            BlueprintExportHelper.collect_shapekey_objects(tree)
            if shape_key_mode == "all_zero":
                LOG.info("   🎭 当前轮次形态键状态: 全部归零后再执行前处理")
                BlueprintExportHelper.set_all_shapekey_values(0)
            elif shape_key_mode == "slot":
                LOG.info(f"   🎭 当前轮次形态键状态: 槽位 {round_plan.get('shapekey_slot_index')} = 1，其余归零，然后执行前处理")
                BlueprintExportHelper.set_all_shapekey_values(0, round_plan.get("shapekey_slot_index"))

        BlueprintExportHelper.set_current_buffer_folder_name(round_plan["buffer_folder_name"])
        BlueprintExportHelper.set_current_export_index(round_plan["export_index"])

        if round_plan.get("phase") == "multifile":
            obj_info = BlueprintExportHelper.get_multi_file_export_object_info(round_plan["export_index"] - 1)
            for node_name, info in obj_info.items():
                LOG.info(f"   节点 '{node_name}' → 物体: {info.get('object_name', 'N/A')}")

    @classmethod
    def _build_blueprint_model(cls, tree):
        LOG.info("   正在解析蓝图...")
        try:
            blueprint_model = BluePrintModel(tree=tree, context=bpy.context)
        except ValueError as error:
            raise ParallelExportError(f"蓝图解析失败: {error}") from error

        cls.validate_copy_references(blueprint_model)
        LOG.info(f"📋 待导出物体: {len(blueprint_model.ordered_draw_obj_data_model_list)} 个")
        return blueprint_model

    @staticmethod
    def export_with_ini(blueprint_model):
        if GlobalConfig.logic_name == getattr(LogicName, "APMI", "APMI"):
            from ..ui.universal.apmi import ExportAPMI
            _run_exporter(ExportAPMI(blueprint_model=blueprint_model))
        elif GlobalConfig.logic_name in (LogicName.EFMI, LogicName.HTMI):
            _run_exporter(ExportEFMI(blueprint_model=blueprint_model))
        elif GlobalConfig.logic_name == LogicName.GIMI:
            _run_exporter(ExportGIMI(blueprint_model=blueprint_model))
        elif GlobalConfig.logic_name == LogicName.HIMI:
            _run_exporter(ExportHIMI(blueprint_model=blueprint_model))
        elif GlobalConfig.logic_name == LogicName.IdentityV:
            _run_exporter(ExportIdentityV(blueprint_model=blueprint_model))
        elif GlobalConfig.logic_name == LogicName.SRMI:
            _run_exporter(ExportSRMI(blueprint_model=blueprint_model))
        elif GlobalConfig.logic_name == LogicName.ZZMIDX12:
            from ..ui.universal.zzmidx12 import ExportZZMIDX12
            _run_exporter(ExportZZMIDX12(blueprint_model=blueprint_model))
        elif LogicName.is_zzmi_family(GlobalConfig.logic_name):
            _run_exporter(ExportZZMI(blueprint_model=blueprint_model))
        elif GlobalConfig.logic_name == LogicName.WWMI:
            _run_exporter(ExportWWMI(blueprint_model=blueprint_model))
        elif GlobalConfig.logic_name == LogicName.SnowBreak:
            _run_exporter(ExportSnowBreak(blueprint_model=blueprint_model))
        elif GlobalConfig.logic_name == LogicName.YYSLS:
            _run_exporter(ExportYYSLS(blueprint_model=blueprint_model))
        elif GlobalConfig.logic_name in (LogicName.Naraka, LogicName.NarakaM, LogicName.GF2, LogicName.AILIMIT):
            _run_exporter(ExportUnity(blueprint_model=blueprint_model))
        else:
            _raise_for_unknown_logic_name()

    @staticmethod
    def export_buffers_only(blueprint_model):
        if GlobalConfig.logic_name == getattr(LogicName, "APMI", "APMI"):
            from ..ui.universal.apmi import ExportAPMI
            _run_exporter(ExportAPMI(blueprint_model=blueprint_model), "export_buffers_only")
        elif GlobalConfig.logic_name in (LogicName.EFMI, LogicName.HTMI):
            _run_exporter(ExportEFMI(blueprint_model=blueprint_model), "export_buffers_only")
        elif GlobalConfig.logic_name == LogicName.GIMI:
            _run_exporter(ExportGIMI(blueprint_model=blueprint_model), "export_buffers_only")
        elif GlobalConfig.logic_name == LogicName.HIMI:
            _run_exporter(ExportHIMI(blueprint_model=blueprint_model), "export_buffers_only")
        elif GlobalConfig.logic_name == LogicName.IdentityV:
            _run_exporter(ExportIdentityV(blueprint_model=blueprint_model), "export_buffers_only")
        elif GlobalConfig.logic_name == LogicName.SRMI:
            _run_exporter(ExportSRMI(blueprint_model=blueprint_model), "export_buffers_only")
        elif GlobalConfig.logic_name == LogicName.ZZMIDX12:
            from ..ui.universal.zzmidx12 import ExportZZMIDX12
            _run_exporter(ExportZZMIDX12(blueprint_model=blueprint_model), "export_buffers_only")
        elif LogicName.is_zzmi_family(GlobalConfig.logic_name):
            _run_exporter(ExportZZMI(blueprint_model=blueprint_model), "export_buffers_only")
        elif GlobalConfig.logic_name == LogicName.WWMI:
            _run_exporter(ExportWWMI(blueprint_model=blueprint_model), "export_buffers_only")
        elif GlobalConfig.logic_name == LogicName.SnowBreak:
            _run_exporter(ExportSnowBreak(blueprint_model=blueprint_model), "export_buffers_only")
        elif GlobalConfig.logic_name == LogicName.YYSLS:
            _run_exporter(ExportYYSLS(blueprint_model=blueprint_model), "export_buffers_only")
        elif GlobalConfig.logic_name in (LogicName.Naraka, LogicName.NarakaM, LogicName.GF2, LogicName.AILIMIT):
            _run_exporter(ExportUnity(blueprint_model=blueprint_model), "export_buffers_only")
        else:
            _raise_for_unknown_logic_name()

    @staticmethod
    def collect_object_names_from_tree(tree) -> list:
        # 并行轮次和主线程轮次必须看到完全一致的连通物体集合。
        object_names = BlueprintExportHelper.collect_connected_preprocess_object_names(tree)
        LOG.info(f"Collected preprocess objects from {tree.name}: {len(object_names)}")
        for obj_name in object_names:
            LOG.info(f"   Preprocess object: {obj_name}")
        return object_names

    @staticmethod
    def collect_nested_trees(tree, visited=None) -> list:
        if visited is None:
            visited = set()

        if tree.name in visited:
            return []
        visited.add(tree.name)

        output_node = BlueprintExportHelper.get_node_from_bl_idname(tree, 'SSMTNode_Result_Output')

        nested_trees = []
        for node in tree.nodes:
            if node.bl_idname == 'SSMTNode_Blueprint_Nest' and not node.mute:
                if output_node and not BlueprintExportHelper._is_node_connected_to_output(tree, node):
                    continue
                blueprint_name = getattr(node, 'blueprint_name', '')
                if blueprint_name and blueprint_name != 'NONE':
                    nested_tree = bpy.data.node_groups.get(blueprint_name)
                    if nested_tree and nested_tree.name not in visited:
                        nested_trees.append(nested_tree)
                        nested_trees.extend(ExportRoundExecutor.collect_nested_trees(nested_tree, visited))

        return nested_trees

    @staticmethod
    def validate_copy_references(blueprint_model: BluePrintModel):
        if not PreProcessHelper.has_copies():
            return

        LOG.info("📋 验证物体引用是否为副本...")

        copy_names = set(PreProcessHelper.original_to_copy_map.values())
        reverse_rename = {v: k for k, v in BluePrintModel._object_name_mapping.items()}

        invalid_objects = []
        absent_objects = []
        for chain in blueprint_model.processing_chains:
            if chain.is_valid:
                obj_name = chain.object_name
                if obj_name in copy_names:
                    continue
                pre_rename = reverse_rename.get(obj_name)
                if pre_rename and pre_rename in copy_names:
                    continue
                if PreProcessHelper.validate_copy_suffix(obj_name):
                    continue
                if chain.original_object_name and chain.original_object_name in copy_names:
                    continue
                # 阻断修复（t80 §2.3）：**源对象根本不存在**的链路不是"副本引用没更新"
                # 的错误——生成器会给它注入极限小三角占位（部件缺席是受支持形态：
                # 蓝图声明 19 件 / 场景只有 4 个 mesh）。只有源对象真实存在的链路
                # 拿不到副本才算前处理失败。
                if not BlueprintExportHelper.scene_object_present(
                    obj_name, getattr(chain, "original_object_name", "")
                ):
                    absent_objects.append(obj_name)
                    continue
                invalid_objects.append(obj_name)

        if absent_objects:
            LOG.info(
                f"   豁免 {len(absent_objects)} 条「源对象不存在」链路"
                "（交由生成器的极限小三角占位处理）"
            )

        if invalid_objects:
            raise ParallelExportError("前处理错误：物体引用未正确更新为副本")

        LOG.info("   ✅ 所有物体引用已正确更新为副本")

    @staticmethod
    def get_buffer_folder_size(buffer_folder_name: str) -> int:
        folder_path = os.path.join(GlobalConfig.path_generate_mod_folder(), buffer_folder_name)
        total_size = 0
        try:
            for dirpath, dirnames, filenames in os.walk(folder_path):
                for filename in filenames:
                    filepath = os.path.join(dirpath, filename)
                    if os.path.isfile(filepath):
                        total_size += os.path.getsize(filepath)
        except Exception as error:
            LOG.warning(f"计算文件夹大小失败: {error}")
        return total_size


class ParallelExportCoordinator:
    SESSION_VERSION = 1

    @classmethod
    def execute_middle_rounds(cls, tree, middle_rounds: list[dict]) -> list[dict]:
        if not middle_rounds:
            return []

        issues = ParallelPreprocessCoordinator.validate_runtime_requirements()
        if issues:
            raise ParallelExportError("；".join(issues))

        blender_path = ParallelPreprocessCoordinator.get_effective_blender_executable()
        instance_count = max(1, min(GlobalProterties.parallel_preprocess_instances(), len(middle_rounds)))
        timeout_seconds = GlobalProterties.parallel_preprocess_timeout_seconds()
        keep_temp = GlobalProterties.parallel_preprocess_keep_temp_files()

        session_dir = tempfile.mkdtemp(prefix="ssmt_parallel_export_")
        LOG.info(f"📁 创建并行导出会话目录: {session_dir}")

        try:
            snapshot_path = os.path.join(session_dir, "snapshot.blend")
            ShapeKeyUtils.save_as_mainfile_with_shape_key_recovery(
                filepath=snapshot_path,
                copy=True,
                check_existing=False,
            )

            cache_dir = PreProcessCache.get_original_cache_dir()
            jobs = cls._build_jobs(session_dir, snapshot_path, tree.name, middle_rounds, cache_dir)
            cls._run_jobs(jobs, blender_path, instance_count, timeout_seconds)
            results = cls._load_results(jobs)
            cls._merge_job_caches(jobs, cache_dir)
        except Exception:
            if not keep_temp:
                shutil.rmtree(session_dir, ignore_errors=True)
            raise

        if keep_temp:
            LOG.info(f"📁 并行导出临时目录已保留: {session_dir}")
        else:
            shutil.rmtree(session_dir, ignore_errors=True)

        return results

    @classmethod
    def _build_jobs(cls, session_dir: str, snapshot_path: str, tree_name: str, middle_rounds: list[dict], cache_dir: str) -> list[dict]:
        jobs = []
        for index, round_plan in enumerate(middle_rounds, start=1):
            job_dir = os.path.join(session_dir, f"job_{index:03d}")
            os.makedirs(job_dir, exist_ok=True)
            job_cache_dir = os.path.join(job_dir, "preprocess_cache")

            manifest_path = os.path.join(job_dir, "manifest.json")
            result_path = os.path.join(job_dir, "result.json")
            log_path = os.path.join(job_dir, "worker.log")

            manifest = {
                "version": cls.SESSION_VERSION,
                "snapshot_path": snapshot_path,
                "tree_name": tree_name,
                "round_plan": round_plan,
                "result_path": result_path,
                "log_path": log_path,
                "cache_read_dir": cache_dir,
                "cache_write_dir": job_cache_dir,
            }

            with open(manifest_path, "w", encoding="utf-8") as file:
                json.dump(manifest, file, ensure_ascii=False, indent=2)

            jobs.append({
                "index": index,
                "manifest_path": manifest_path,
                "result_path": result_path,
                "log_path": log_path,
                "snapshot_path": snapshot_path,
                "round_plan": round_plan,
                "cache_write_dir": job_cache_dir,
            })

        LOG.info(f"⚡ 并行导出任务数: {len(jobs)}")
        for job in jobs:
            round_plan = job["round_plan"]
            LOG.info(f"   Job {job['index']:03d}: 第 {round_plan['round_index']} 轮 -> {round_plan['buffer_folder_name']}")
        return jobs

    @classmethod
    def _merge_job_caches(cls, jobs: list[dict], cache_dir: str):
        if not cache_dir:
            return

        merged_count = 0
        for job in jobs:
            merged_count += PreProcessCache.merge_cache_dir(job.get("cache_write_dir", ""), cache_dir)

        if merged_count > 0:
            LOG.info(f"[ParallelExportCache] merged staged cache entries: {merged_count}")

    @classmethod
    def _run_jobs(cls, jobs: list[dict], blender_path: str, instance_count: int, timeout_seconds: int):
        addon_name = __package__.split('.')[0]
        LOG.info(f"🚀 启动并行导出子进程: {instance_count} 个")

        with ThreadPoolExecutor(max_workers=instance_count) as executor:
            future_map = {
                executor.submit(cls._run_single_job, job, blender_path, timeout_seconds, addon_name): job
                for job in jobs
            }

            for future in as_completed(future_map):
                job = future_map[future]
                future.result()
                LOG.info(f"   ✅ Job {job['index']:03d} 完成")

    @classmethod
    def _run_single_job(cls, job: dict, blender_path: str, timeout_seconds: int, addon_name: str):
        from ..utils.process_log import run_logged_process

        command = [
            blender_path,
            "--factory-startup",
            "--background",
            job["snapshot_path"],
            "--addons",
            addon_name,
            "--python-expr",
            # 插件目录名可能含连字符（如 TheHerta4-main），不能写 `import 名字...`，
            # 必须用 importlib.import_module（2026-10-21 实测：语法错误会让子进程静默无结果）
            "import importlib; ep = importlib.import_module('"
            + addon_name
            + ".blueprint.export_parallel'); ep.run_worker_cli()",
            "--",
            "--manifest",
            job["manifest_path"],
        ]

        try:
            result = run_logged_process(
                command, job["log_path"], timeout_seconds,
                lambda text: LOG._write_stdout_text(text, flush=True),
            )
        except subprocess.TimeoutExpired as error:
            raise ParallelExportError(f"Job {job['index']:03d} 超时") from error

        if result.returncode != 0:
            raise ParallelExportError(f"Job {job['index']:03d} 启动失败，退出码 {result.returncode}")

    @classmethod
    def _load_results(cls, jobs: list[dict]) -> list[dict]:
        results = []
        for job in jobs:
            if not os.path.exists(job["result_path"]):
                raise ParallelExportError(f"Job {job['index']:03d} 未生成结果清单")

            with open(job["result_path"], "r", encoding="utf-8") as file:
                result = json.load(file)

            if result.get("status") != "success":
                raise ParallelExportError(f"Job {job['index']:03d} 执行失败: {result.get('error', '未知错误')}")

            results.append(result)
        return results

    @staticmethod
    def _write_text(file_path: str, content: str):
        with open(file_path, "w", encoding="utf-8") as file:
            file.write(content)


def run_worker_cli():
    manifest_path = _parse_manifest_argument(sys.argv)
    if not manifest_path:
        raise RuntimeError("未提供并行导出 manifest 路径")
    _run_worker(manifest_path)


def _parse_manifest_argument(argv: list[str]) -> str:
    if "--" not in argv:
        return ""
    extra_args = argv[argv.index("--") + 1:]
    for index, value in enumerate(extra_args):
        if value == "--manifest" and index + 1 < len(extra_args):
            return extra_args[index + 1]
    return ""


def _clear_export_section_registry() -> None:
    """worker 进程内清空 DrawIB→ini 段登记表（与其它导出入口保持一致）。

    登记表由 ``common/export_section_registry.py`` 提供，可能尚未落地（精简加载 /
    测试桩），因此软导入：拿不到模块或清理失败都只留一条提示，绝不让并行导出失败。
    """
    try:
        from ..common import export_section_registry as _section_registry
    except Exception:
        return
    try:
        _section_registry.clear()
    except Exception as error:
        print(f"⚠️ 清理导出段登记表失败（已忽略）: {error}")

def _run_worker(manifest_path: str):
    from ..utils.process_log import configure_worker_output, REDIRECTED_LOG_ENV

    with open(manifest_path, "r", encoding="utf-8") as file:
        manifest = json.load(file)

    # worker 与主进程内存隔离：这里再清一次，保证后处理节点只看到本次导出的 ini 段。
    _clear_export_section_registry()

    result = {
        "status": "error",
        "round_index": manifest["round_plan"].get("round_index", 0),
        "buffer_folder_name": manifest["round_plan"].get("buffer_folder_name", ""),
        "buffer_size": 0,
        "error": "",
    }

    try:
        configure_worker_output()
        LOG.start_collecting()
        GlobalConfig.read_from_main_json_ssmt4()
        
        cache_read_dir = manifest.get("cache_read_dir", "")
        cache_write_dir = manifest.get("cache_write_dir", "")
        if cache_write_dir or cache_read_dir:
            read_dirs = [cache_read_dir] if cache_read_dir else []
            PreProcessCache.set_override_cache_dirs(cache_write_dir or cache_read_dir, read_dirs)

        tree = bpy.data.node_groups.get(manifest["tree_name"])
        if not tree:
            raise ParallelExportError(f"未找到蓝图树: {manifest['tree_name']}")

        round_result = ExportRoundExecutor.execute_round(
            tree=tree,
            round_plan=manifest["round_plan"],
            allow_parallel_preprocess=False,
        )

        result["status"] = "success"
        result["buffer_size"] = round_result["buffer_size"]
    except Exception as error:
        result["error"] = str(error)
        traceback.print_exc()
    finally:
        PreProcessCache.clear_override_cache_dir()
        
        if os.environ.get(REDIRECTED_LOG_ENV) != "1":
            with open(manifest["log_path"], "w", encoding="utf-8") as file:
                file.write(LOG.get_log_content(strip_ansi=True))

        with open(manifest["result_path"], "w", encoding="utf-8") as file:
            json.dump(result, file, ensure_ascii=False, indent=2)

        LOG.stop_collecting()


def register():
    pass


def unregister():
    pass
