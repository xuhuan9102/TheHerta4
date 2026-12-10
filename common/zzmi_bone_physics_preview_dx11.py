"""Run the exported bone physics shader in Blender on Windows' D3D11 WARP."""

import ctypes as ct
import hashlib
import os
import struct
import sys
import tempfile
from collections import OrderedDict
from concurrent.futures import Future
from contextlib import contextmanager, nullcontext
from functools import lru_cache
from pathlib import Path
from threading import Lock, RLock, Thread
from time import perf_counter

import numpy as np

from .zzmi_bone_physics import AIR_PARAMS_TAG, JOINT_PARAMS_TAG, SHADER, solver_shader_source


P = ct.c_void_p
U = ct.c_uint32
HR = ct.c_long
_ENTRY = b"main"
_TARGET = b"cs_5_0"
_FLAGS = 0  # Matches the game-exported optimization_level1 variant.
_CACHE_HEADER = struct.Struct("<8s32s32sI")
_CACHE_MAGIC = b"SSMTBPV1"
_MAX_BYTECODE = 16 * 1024 * 1024
_MEMORY_VARIANTS = 8
_MAX_STATIC_INPUTS = 160
_MAX_STATIC_INPUT_BYTES = 16 * 1024 * 1024
# Only these two validation limits differ between the audited source revisions.
# Any unrelated shader edit must force a fresh audit, not inherit this alias.
_RAW_SOLVER_LINEAGE = (63920, "0f667ef8d8c986e738094e3976340ddfdbc8b5bbc180e77f6bee4daba479417e",
                       "e9e0db1341a4bafe1c06276a9ac59268c4c48ab07289fa79f070586822ef06c7")

_preview_shaders = OrderedDict()
_preview_shaders_lock = Lock()


_PREVIEW_PHASES = {
    "shader_queued": "等待着色器任务",
    "cache_lookup": "读取本地着色器缓存",
    "peer_compile": "等待另一窗口编译同一着色器",
    "compiling": "首次编译着色器",
    "driver_queued": "等待预览驱动",
    "device": "建立预览设备",
    "driver_context": "等待上一次驱动任务",
    "resources": "构建预览缓冲",
    "warmup": "预热物理解算",
    "ready": "正在接入预览",
}
_WARM_TIMEOUT_S = 90.0


class _PreparationFuture(Future):
    def __init__(self, initial):
        super().__init__()
        self.stage = initial, perf_counter()
        self.shader_work = None

    def mark(self, phase):
        self.stage = phase, perf_counter()


def preview_preparation_status(work):
    """Pass one immutable phase/timestamp snapshot from worker to UI."""
    if not isinstance(work, _PreparationFuture):
        return "正在准备预览，点击取消", False
    phase, since = work.stage
    if phase == "shader_queued" and isinstance(work.shader_work, _PreparationFuture):
        phase, since = work.shader_work.stage
    seconds = max(0, int(perf_counter() - since))
    # D3DCompile can legitimately take minutes. Do not cancel a shared compile.
    expired = phase in ("device", "driver_context", "resources", "warmup") and seconds >= _WARM_TIMEOUT_S
    title = _PREVIEW_PHASES.get(phase, "正在准备预览")
    return f"{title} · {seconds} 秒（点击取消）", expired


class InitialData(ct.Structure):
    _fields_ = [("pointer", P), ("pitch", U), ("slice_pitch", U)]


class Mapping(ct.Structure):
    _fields_ = [("pointer", P), ("row_pitch", U), ("depth_pitch", U)]


def _call(obj, index, returns, types, *args):
    table = ct.cast(obj, ct.POINTER(ct.POINTER(P))).contents
    return ct.WINFUNCTYPE(returns, P, *types)(table[index])(obj, *args)


def _check(result):
    if result < 0:
        raise RuntimeError(f"DX11 物理预览失败（0x{result & 0xffffffff:08X}）")


def _release(obj):
    if obj:
        _call(obj, 2, U, ())


def _blob(blob):
    address = _call(blob, 3, P, ())
    size = _call(blob, 4, ct.c_size_t, ())
    return ct.string_at(address, size)


@lru_cache(maxsize=1)
def _compiler():
    library = ct.WinDLL("d3dcompiler_47")
    compiler = library.D3DCompile
    compiler.argtypes = [P, ct.c_size_t, ct.c_char_p, P, P, ct.c_char_p, ct.c_char_p, U, U,
                         ct.POINTER(P), ct.POINTER(P)]
    compiler.restype = HR
    return library, compiler


@lru_cache(maxsize=1)
def _compiler_digest():
    """Identify the actual loaded compiler dll, not just its nominal filename."""
    module_name = ct.WinDLL("kernel32", use_last_error=True).GetModuleFileNameW
    module_name.argtypes, module_name.restype = (P, ct.c_wchar_p, U), U
    path = ct.create_unicode_buffer(32768)
    length = module_name(_compiler()[0]._handle, path, len(path))
    if not 0 < length < len(path):
        return None
    try:
        return hashlib.sha256(Path(path.value).read_bytes()).digest()
    except OSError:
        return None


@lru_cache(maxsize=_MEMORY_VARIANTS)
def _compile(source):
    compiler = _compiler()[1]
    output, errors = P(), P()
    try:
        result = compiler(source, len(source), SHADER.encode(), None, None, _ENTRY, _TARGET, _FLAGS, 0,
                          ct.byref(output), ct.byref(errors))
        if result < 0 and errors:
            raise RuntimeError(_blob(errors).decode(errors="replace").rstrip("\0"))
        _check(result)
        return _blob(output)
    finally:
        _release(output)
        _release(errors)


def _cache_directory():
    root = os.environ.get("LOCALAPPDATA")
    return (Path(root) / "SSMT4" / "Cache" / "BonePhysicsPreview") if root else None


def _cache_key(source, compiler_digest):
    # The final source includes all selected solver features and capacity defines.
    return hashlib.sha256(_CACHE_MAGIC + compiler_digest + SHADER.encode() + b"\0" +
                          _ENTRY + b"\0" + _TARGET + struct.pack("<I", _FLAGS) + source).digest()


def _valid_dxbc(code):
    """Accept complete shader model 5.0 compute containers only."""
    if len(code) < 36 or len(code) > _MAX_BYTECODE or code[:4] != b"DXBC":
        return False
    total, count = struct.unpack_from("<II", code, 24)
    if total != len(code) or not 0 < count <= (len(code) - 32) // 4:
        return False
    end_of_table = 32 + 4 * count
    compute_programs = 0
    for offset, in struct.iter_unpack("<I", code[32:end_of_table]):
        if offset < end_of_table or offset + 8 > total:
            return False
        size, = struct.unpack_from("<I", code, offset + 4)
        if offset + 8 + size > total:
            return False
        if code[offset:offset + 4] in (b"SHDR", b"SHEX"):
            if size < 8:
                return False
            version, tokens = struct.unpack_from("<II", code, offset + 8)
            if version != (5 << 16 | 0x50) or tokens * 4 != size:
                return False
            compute_programs += 1
    return compute_programs == 1


def _read_bytecode(path, key):
    try:
        if path.is_symlink():
            return None
        with path.open("rb") as file:
            header = file.read(_CACHE_HEADER.size)
            if len(header) != _CACHE_HEADER.size:
                return None
            magic, stored_key, digest, size = _CACHE_HEADER.unpack(header)
            if magic != _CACHE_MAGIC or stored_key != key or not 0 < size <= _MAX_BYTECODE:
                return None
            code = file.read(size + 1)
        if len(code) == size and hashlib.sha256(code).digest() == digest and _valid_dxbc(code):
            return code
    except OSError:
        pass
    return None


def _store_bytecode(path, key, code):
    if not _valid_dxbc(code):
        return
    staging = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".shader-", delete=False) as file:
            staging = Path(file.name)
            file.write(_CACHE_HEADER.pack(_CACHE_MAGIC, key, hashlib.sha256(code).digest(), len(code)))
            file.write(code)
        staging.replace(path)  # A second Blender process sees a complete file or no file.
    except OSError:
        pass  # A read-only/unavailable cache must not prevent preview.
    finally:
        if staging is not None:
            try:
                staging.unlink(missing_ok=True)
            except OSError:
                pass


@contextmanager
def _cache_compile_lock(cache_path, key, progress):
    # Preview can be open in several Blender windows. Do not have each process
    # spend minutes compiling identical source before the first writer finishes.
    # Include directory identity so independent fixture/app caches do not wait.
    key = hashlib.sha256(key + os.path.normcase(str(cache_path.parent)).encode()).hexdigest()
    kernel = ct.WinDLL("kernel32")
    create = kernel.CreateMutexW
    create.argtypes, create.restype = (P, ct.c_int, ct.c_wchar_p), P
    wait = kernel.WaitForSingleObject
    wait.argtypes, wait.restype = (P, U), U
    release = kernel.ReleaseMutex
    release.argtypes, release.restype = (P,), ct.c_int
    close = kernel.CloseHandle
    close.argtypes, close.restype = (P,), ct.c_int
    handle = create(None, False, r"Local\SSMT4-BonePhysicsPreview-" + key)
    if not handle:
        yield
        return
    owned = False
    try:
        result = wait(handle, 0)
        if result == 0x102:  # WAIT_TIMEOUT
            if progress is not None:
                progress("peer_compile")
            # This is a daemon worker, never a Blender UI thread. A peer exit
            # abandons the mutex; wait() then gives ownership to this worker.
            result = wait(handle, 0xFFFFFFFF)
        owned = result in (0, 0x80)  # WAIT_OBJECT_0, WAIT_ABANDONED
        yield
    finally:
        if owned:
            release(handle)
        close(handle)


def _legacy_compound_limits_sufficient(assets):
    """Prove against packed data, not a UI shape name or raw source estimate."""
    payload = dict(assets)
    joint = payload.get("SSMTBonePhysicsJointOptions.buf")
    if joint is None:
        return True
    if len(joint) < 16 or len(joint) % 16:
        return False
    rows = len(joint) // 16

    def values(index):
        return struct.unpack_from("<4f", joint, index * 16)

    def integral(value, minimum, maximum):
        return minimum <= value <= maximum and value == int(value)

    actors, _, _, first_table = values(0)
    if first_table == 0.0:
        return True  # The current bytecode doesn't read any compound table.
    bodies = payload.get("SSMTBonePhysicsBodies.buf", b"")
    if (not integral(actors, 1, rows) or len(bodies) != 80 * int(actors)
            or not integral(first_table, 1, rows - 3 * int(actors))):
        return False
    base = int(first_table)
    floor = base + 3 * int(actors)
    for index in range(base, floor, 3):
        first_piece, piece_count, _, _ = values(index)
        if not integral(piece_count, 0, 8):
            return False
        if piece_count and not integral(first_piece, floor, rows - 2):
            return False
        offset = int(first_piece) if piece_count else 0
        for _ in range(int(piece_count)):
            if offset + 2 > rows:
                return False
            vertices, following, edges, edge_start = values(offset + 1)
            if not integral(vertices, 4, 24) or not integral(edges, 0, 66):
                return False
            vertex_end = offset + 2 + int(vertices)
            end = vertex_end + int(edges)
            if edge_start != vertex_end or following != end or end > rows:
                return False
            offset = end
    return True


def _audited_legacy_preview_source(source, assets):
    if _FLAGS != 0:
        return None
    size, current_digest, old_digest = _RAW_SOLVER_LINEAGE
    template = source[-size:]
    if len(template) != size or hashlib.sha256(template).hexdigest() != current_digest:
        return None
    if not _legacy_compound_limits_sufficient(assets):
        return None
    former = template.replace(b"spec.x > 512.0", b"spec.x > 24.0").replace(b"spec.z > 1530.0", b"spec.z > 66.0")
    if hashlib.sha256(former).hexdigest() != old_digest:
        return None
    return source[:-size] + former


def _compile_cached(source, progress=None, *, compatible_source=None):
    def compile_source():
        if progress is not None:
            progress("compiling")
        return _compile(source)

    if progress is not None:
        progress("cache_lookup")
    directory = _cache_directory()
    fingerprint = _compiler_digest() if directory is not None else None
    if fingerprint is None:
        return compile_source()
    key = _cache_key(source, fingerprint)
    path = directory / (key.hex() + ".dxbc")
    code = _read_bytecode(path, key)
    if code is not None:
        return code
    if compatible_source is not None:
        old_key = _cache_key(compatible_source, fingerprint)
        old_code = _read_bytecode(directory / (old_key.hex() + ".dxbc"), old_key)
        if old_code is not None:
            return old_code  # Never publish older bytes under the current/export source key.
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        return compile_source()
    with _cache_compile_lock(path, key, progress):
        code = _read_bytecode(path, key)
        if code is None:
            code = compile_source()
            _store_bytecode(path, key, code)
    return code


def _shader_source(assets):
    source = (Path(__file__).resolve().parents[1] / "Toolset" / SHADER).read_bytes()
    return solver_shader_source(source, assets)


def prepare_preview_shader(configuration, *, assets=None):
    """Compile the exact formal source, for the export-ready shader as well."""
    if sys.platform != "win32":
        raise RuntimeError("实时骨骼物理预览需要 Windows DX11")
    return _prepare_shader_source(_shader_source(configuration.assets() if assets is None else assets))


def _prepare_shader_source(source, *, compatible_source=None):
    if sys.platform != "win32":
        raise RuntimeError("实时骨骼物理预览需要 Windows DX11")
    # An old cached binary valid for one preview must not become an export
    # ready result for the formal source, or be reused for a dense preview.
    request = source, compatible_source
    with _preview_shaders_lock:
        previous = _preview_shaders.get(request)
        if previous is not None and (not previous.done() or
                                     (not previous.cancelled() and previous.exception() is None)):
            _preview_shaders.move_to_end(request)
            return previous
        work = _PreparationFuture("shader_queued")
        _preview_shaders[request] = work
        _preview_shaders.move_to_end(request)
        # Never evict an in-flight compile when another solver variant is requested.
        if len(_preview_shaders) > _MEMORY_VARIANTS:
            for key, future in tuple(_preview_shaders.items()):
                if key != request and future.done():
                    del _preview_shaders[key]
                    if len(_preview_shaders) <= _MEMORY_VARIANTS:
                        break

    def compile_shader():
        if work.set_running_or_notify_cancel():
            try:
                result = _compile_cached(source, work.mark, compatible_source=compatible_source)
                work.mark("ready")
                work.set_result(result)
            except Exception as error:
                work.set_exception(error)

    Thread(target=compile_shader, name="SSMT physics shader", daemon=True).start()
    return work


def _create_device():
    device, context = P(), P()
    dll = ct.WinDLL("d3d11").D3D11CreateDevice
    dll.argtypes = [P, U, P, U, P, U, U, ct.POINTER(P), ct.POINTER(U), ct.POINTER(P)]
    dll.restype = HR
    try:
        _check(dll(None, 5, None, 0, None, 0, 7, ct.byref(device), None, ct.byref(context)))
    except BaseException:
        _release(context)
        _release(device)
        raise
    return device, context


class _PreviewBackend:
    """One WARP device and serial immediate context; physics resources are per solver."""

    def __init__(self):
        self.lock = RLock()
        self.device, self.context = _create_device()
        self.active = None
        self.shaders = OrderedDict()
        self.static_inputs = OrderedDict()
        self.static_input_bytes = 0

    def retain_shader(self, bytecode):
        digest = hashlib.sha256(bytecode).digest()
        with self.lock:
            shader = self.shaders.get(digest)
            if shader is None:
                shader = P()
                _check(_call(self.device, 18, HR, (P, ct.c_size_t, P, ct.POINTER(P)),
                             bytecode, len(bytecode), None, ct.byref(shader)))
                self.shaders[digest] = shader
                if len(self.shaders) > _MEMORY_VARIANTS:
                    _release(self.shaders.popitem(last=False)[1])
            else:
                self.shaders.move_to_end(digest)
            _call(shader, 1, U, ())  # Solver owns a ref, even after cache eviction.
            return shader

    def retain_input(self, payload, count, fmt, allocate):
        # Exact immutable bytes and view ABI; never state, write palette or controls.
        key = (fmt, count, payload)
        with self.lock:
            view = self.static_inputs.get(key)
            if view is not None:
                self.static_inputs.move_to_end(key)
                _call(view, 1, U, ())
                return view
            view = allocate(payload, count, fmt)
            if len(payload) <= _MAX_STATIC_INPUT_BYTES:
                self.static_inputs[key] = view
                self.static_input_bytes += len(payload)
                while (len(self.static_inputs) > _MAX_STATIC_INPUTS
                       or self.static_input_bytes > _MAX_STATIC_INPUT_BYTES):
                    old_key, old_view = self.static_inputs.popitem(last=False)
                    self.static_input_bytes -= len(old_key[2])
                    _release(old_view)
                _call(view, 1, U, ())  # Cache and solver own independent references.
            return view

    def __del__(self):
        for view in getattr(self, "static_inputs", {}).values():
            _release(view)
        for shader in getattr(self, "shaders", {}).values():
            _release(shader)
        _release(getattr(self, "context", None))
        _release(getattr(self, "device", None))


_backend = None
_backend_lock = Lock()


def _preview_backend():
    global _backend
    with _backend_lock:
        if _backend is None:
            _backend = _PreviewBackend()
        return _backend


class PreviewSolver:
    def __init__(self, configuration, *, bytecode=None, assets=None, backend=None):
        if sys.platform != "win32":
            raise RuntimeError("实时骨骼物理预览需要 Windows DX11")
        self._owned = []
        self._backend = backend
        self.device, self.context = P(), P()
        try:
            assets = tuple(configuration.assets()) if assets is None else assets
            if bytecode is None:
                bytecode = _compile_cached(_shader_source(assets))
            if backend is None:
                self.device, self.context = _create_device()
                self.shader = self._create(18, (P, ct.c_size_t, P), bytecode, len(bytecode), None)
            else:
                self.device, self.context = backend.device, backend.context
                self.shader = backend.retain_shader(bytecode)
                self._owned.append(self.shader)
            bodies, followers, state, air_drag, *joint_options = (payload for _, payload in assets)
            self.capacity = len(configuration.followers)
            self.size = self.capacity * 48
            self.palette = self._buffer(bytes(self.size), flags=8 | 128)
            self.staging = self._buffer(None, size=self.size, usage=3, access=0x20000)
            self.state = self._buffer(state, flags=8 | 128)
            # Z-up Blender world to the Y-up frame the in-game solver uses.
            space = np.array(((1, 0, 0, 0), (0, 0, -1, 0), (0, 1, 0, 0), (0, 0, 0, 1)), "<f4")
            self.inputs = (P * 4)(
                self._static_input(space.tobytes(), 4, 2),
                self._static_input(bodies, len(bodies) // 16, 2),
                self._static_input(followers, self.capacity, 43),
                self._static_input(air_drag, len(air_drag) // 4, 41),
            )
            self.uavs = (P * 2)(self._view(self.state, len(state) // 16, 2, True),
                                self._view(self.palette, self.size // 4, 41, True))
            self.controls = np.zeros((64, 4), "<f4")
            self.controls[47, 1] = 1
            self.controls[47, 3] = AIR_PARAMS_TAG
            self.joint_input = None
            if joint_options:
                data = joint_options[0]
                self.joint_input = (P * 1)(self._static_input(data, len(data) // 16, 2))
                self.controls[47, 3] = JOINT_PARAMS_TAG
            self.controls[48] = configuration.solver_params
            descriptor = (U * 8)(64, 1, 1, 2, 0, 8, 0, 0)
            data = InitialData(self.controls.ctypes.data, self.controls.nbytes, self.controls.nbytes)
            self.texture = self._create(4, (P, P), descriptor, ct.byref(data))
            self.control_input = (P * 1)(self._create(7, (P, P), self.texture, None))
        except BaseException:
            self.close()
            raise

    def _create(self, index, types, *args):
        obj = P()
        _check(_call(self.device, index, HR, (*types, ct.POINTER(P)), *args, ct.byref(obj)))
        self._owned.append(obj)
        return obj

    def _buffer(self, payload, *, size=None, flags=0, usage=0, access=0):
        desc = (U * 6)(len(payload) if size is None else size, usage, flags, access, 0, 0)
        blob = ct.create_string_buffer(payload) if payload is not None else None
        data = InitialData(ct.addressof(blob), 0, 0) if blob is not None else None
        return self._create(3, (P, P), desc, ct.byref(data) if data else None)

    def _view(self, buffer, count, fmt, write=False):
        desc = (U * (5 if write else 6))(fmt, 1, 0, count, 0)
        return self._create(8 if write else 7, (P, P), buffer, desc)

    def _static_input(self, payload, count, fmt):
        if self._backend is None:
            return self._view(self._buffer(payload, flags=8, usage=1), count, fmt)

        def allocate(data, elements, format_id):
            buffer = self._buffer(data, flags=8, usage=1)
            view = self._view(buffer, elements, format_id)
            # The SRV retains its buffer. Ownership transfers to retain_input.
            del self._owned[-2:]
            _release(buffer)
            return view

        view = self._backend.retain_input(payload, count, fmt, allocate)
        self._owned.append(view)
        return view

    def step(self, matrices, time, frame, reset, gravity, force):
        backend = self._backend
        with backend.lock if backend is not None else nullcontext():
            return self._step(matrices, time, frame, reset, gravity, force)

    def _step(self, matrices, time, frame, reset, gravity, force):
        matrices = np.ascontiguousarray(matrices, dtype="<f4")
        if matrices.shape != (self.capacity, 3, 4):
            raise ValueError("预览矩阵与胶囊配置的骨骼范围不一致")
        self.controls[46] = (time, frame, reset, gravity)
        self.controls[47, 0] = force
        for target, data in ((self.palette, matrices), (self.texture, self.controls)):
            _call(self.context, 48, None, (P, U, P, P, U, U), target, 0, None, data.ctypes.data, 0, 0)
        backend = self._backend
        if backend is None or backend.active != id(self):
            _call(self.context, 67, None, (U, U, P), 96, len(self.inputs), self.inputs)
            # Another preview using the shared context might have a joint table.
            _call(self.context, 67, None, (U, U, P), 108, 1,
                  self.joint_input if self.joint_input is not None else (P * 1)())
            _call(self.context, 67, None, (U, U, P), 120, 1, self.control_input)
            _call(self.context, 69, None, (P, P, U), self.shader, None, 0)
            if backend is not None:
                backend.active = id(self)
        _call(self.context, 68, None, (U, U, P, P), 6, 2, self.uavs, None)
        _call(self.context, 41, None, (U, U, U), 1, 1, 1)
        _call(self.context, 68, None, (U, U, P, P), 6, 2, (P * 2)(), None)
        _call(self.context, 47, None, (P, P), self.staging, self.palette)
        mapped = Mapping()
        _check(_call(self.context, 14, HR, (P, U, U, U, P), self.staging, 0, 1, 0, ct.byref(mapped)))
        try:
            return np.frombuffer(ct.string_at(mapped.pointer, self.size), "<f4").reshape(-1, 3, 4)
        finally:
            _call(self.context, 15, None, (P, U), self.staging, 0)

    def close(self):
        backend = self._backend
        if backend is None:
            self._dispose()
        elif backend.lock.acquire(blocking=False):
            try:
                self._dispose()
            finally:
                backend.lock.release()
        else:
            # Stopping preview from the UI must not wait on a different solver's
            # warm-up Map. Release these independent resources after it leaves.
            def dispose_after_warmup():
                with backend.lock:
                    self._dispose()
            Thread(target=dispose_after_warmup, name="SSMT physics preview disposal", daemon=True).start()

    def _dispose(self):
        backend = self._backend
        if backend is not None and self.context and backend.active == id(self):
            # The shared context must not retain this session's buffers after close.
            for slot, count in ((96, 4), (108, 1), (120, 1)):
                _call(self.context, 67, None, (U, U, P), slot, count, (P * count)())
            _call(self.context, 69, None, (P, P, U), None, None, 0)
            backend.active = None
        for obj in reversed(self._owned):
            _release(obj)
        self._owned.clear()
        if backend is None:
            _release(self.context)
            _release(self.device)
        self.context, self.device = P(), P()


def prepare_preview_solver(configuration):
    """Prepare and warm the native driver before handing it to Blender's UI thread."""
    assets = tuple(configuration.assets())
    source = _shader_source(assets)
    shader = _prepare_shader_source(source, compatible_source=_audited_legacy_preview_source(source, assets))
    work = _PreparationFuture("shader_queued")
    work.shader_work = shader

    def warm_driver():
        if not work.set_running_or_notify_cancel():
            return
        driver = None
        try:
            bytecode = shader.result()
            work.mark("device")
            backend = _preview_backend()
            work.mark("driver_context")
            with backend.lock:
                work.mark("resources")
                driver = PreviewSolver(configuration, bytecode=bytecode, assets=assets, backend=backend)
                bind = np.repeat(np.eye(4, dtype="<f4")[None, :3], driver.capacity, axis=0)
                work.mark("warmup")
                driver.step(bind, 0., 0, -1, 0., 0.)
                driver.step(bind, 1 / 30., 1, -1, 0., 0.)
            work.mark("ready")
            work.set_result(driver)
        except Exception as error:
            if driver is not None:
                driver.close()
            work.set_exception(error)

    def schedule_warmup(_done):
        if not work.cancelled():
            work.mark("driver_queued")
            Thread(target=warm_driver, name="SSMT physics preview warmup", daemon=True).start()

    shader.add_done_callback(schedule_warmup)
    return work


def discard_preview_solver(work):
    """Close a canceled preview's driver when its worker is finished."""
    def discard(done):
        if not done.cancelled() and done.exception() is None:
            done.result().close()

    if not work.cancel():
        work.add_done_callback(discard)
