"""Run the shipped fluid solver on D3D11 WARP."""
import ctypes as ct
import importlib.util
from pathlib import Path
import sys

import numpy as np
import pytest

from test_fluid_probe_node_keys import node

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(sys.platform != 'win32', reason='D3D11 needs Windows')


@pytest.fixture(scope='module')
def runtime(tmp_path_factory):
    spec = importlib.util.spec_from_file_location('fluid_gpu_runtime', ROOT / 'tools/check_drag_cloth.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    gpu = module.GPU()
    directory = tmp_path_factory.mktemp('fluid-gpu')
    shaders = {}
    for phase in ('Predict', 'Density', 'Correct', 'Finalize', 'State',
                  'AssignSlots', 'SplashUpdate', 'SplashSpawn', 'Activity'):
        filename = ('Fluid' + phase) if phase in ('Predict', 'Density', 'Correct', 'Finalize', 'State', 'Activity') else phase
        path = ROOT / 'Toolset/fluid/fluid' / (filename + '.hlsl')
        source = node.SSMTNode_PostProcess_FluidProbe._remap_hlsl(module.base.load_file(
            'fluid_compiler', ROOT / 'tools/compile-hlsl.py').expand(str(path)))
        flattened = directory / path.name
        flattened.write_text(source, encoding='utf-8')
        shaders[phase] = gpu.shader(flattened)
    yield gpu, shaders, module
    gpu.release()


def bindings(gpu, requested=2, reset=False, substep=0, gravity=.25):
    params = np.zeros((128, 4), np.float32)
    for original, values in {
        238: (.012, .0000213333, 1000, .000001),
        239: (1 / 120, .05 + substep / 120, substep, 0), 237: (1, 0, 0, 0),
        241: (1, 0, 0, 0), 253: (.02, 3, 8, 1 / 60),
        42: (1, 0, 1, 0), 47: (gravity, 0, 1, 0), 65: (requested, 0, 0, 0),
    }.items():
        params[node.FLUID_INI_PARAM_MAP.get(original, original)] = values
    _, view = gpu.ini(params)
    gpu.bind(120, view)
    slots = np.zeros((8, 16, 4), np.float32)
    frames = np.zeros((8, 4, 4), np.float32)
    # Slot order deliberately differs from emitter id. Two instances of id 2
    # must both advance, while id 0 is enabled but not selected by this dispatch.
    for slot, owner in enumerate((2, 0, 1, 2)):
        slots[slot, 0, 0] = 1
        slots[slot, 1, 1] = 1
        slots[slot, 2, 2] = 1
        slots[slot, 3] = [0, .85, 0, 1]
        slots[slot, 4] = [0, owner, 0, 1]
        slots[slot, 9, 3] = 1
        slots[slot, 12, 3] = 1
        frames[slot, 0, 3] = 1
        frames[slot, 2] = [1, 0, 0, 0 if reset else 1]
    pulse = np.zeros((6, 4), np.float32)
    pulse[2] = [1, 0, 0, 1]
    pulse[3] = [.2, 0, .2, 1]
    pulse[5] = [1, 0, 0, 0]
    for register, array, stride in ((103, slots, 16), (105, frames, 16), (109, pulse, 16)):
        resource = gpu.buffer(array, structured=stride)
        gpu.bind(register, gpu.view(resource, array.nbytes // stride, 0))
    return slots, frames


def run_primary(gpu, shader, particles, phase):
    source = gpu.buffer(particles, structured=64)
    gpu.bind(100, gpu.view(source, 8192, 0))
    sentinel = np.full_like(particles, -321)
    target = gpu.buffer(sentinel, structured=64, writable=True)
    gpu.bind(0, gpu.view(target, 8192, 0, writable=True), True)
    sheet = gpu.buffer(np.zeros((8192, 4), np.float32), structured=16, writable=True)
    if phase == 'Predict':
        gpu.bind(111, None)
        gpu.bind(5, gpu.view(sheet, 8192, 0, writable=True), True)
    else:
        gpu.bind(5, None, True)
        gpu.bind(111, gpu.view(sheet, 8192, 0))
    for register, stride in ((6, 16), (7, 64)):
        resource = gpu.buffer(np.zeros((8192, stride // 4), np.float32), structured=stride, writable=True)
        gpu.bind(register, gpu.view(resource, 8192, 0, writable=True), True)
    gpu.dispatch(shader, 16)
    gpu.bind(0, None, True)
    result = gpu.read_bytes(target, particles.nbytes).view(np.float32).reshape(particles.shape)
    return result


@pytest.mark.parametrize('phase', ['Predict', 'Density', 'Correct', 'Finalize'])
@pytest.mark.parametrize('requested,changed', [(2, (0, 3)), (0, (1,)), (1, (2,))])
@pytest.mark.parametrize('reset', [False, True])
def test_only_requested_live_owner_banks_are_written(runtime, phase, requested, changed, reset):
    gpu, shaders, _ = runtime
    bindings(gpu, requested, reset)
    particles = np.zeros((8192, 4, 4), np.float32)
    for slot in range(4):
        index = slot * 1024 + 10
        particles[index, 0] = [.1, .85, 0, .1]
        particles[index, 1] = [.1, -.1, 0, 1]
        particles[index, 2] = [.1, .85, 0, 0]
        particles[index, 3] = [1000, 0, .1, 1.5]
    result = run_primary(gpu, shaders[phase], particles, phase)
    for slot in range(8):
        bank = result[slot * 1024:(slot + 1) * 1024]
        if slot in changed:
            assert not np.any(bank == -321), (phase, slot)
            assert np.isfinite(bank).all()
            if reset and phase == 'Predict':
                assert bank[10, 1, 3] == 0, 're-enabling must not revive the old stream'
        else:
            np.testing.assert_array_equal(bank, -321)


def test_new_slot_keeps_first_substep_births_during_second_substep(runtime):
    gpu, shaders, _ = runtime
    particles = np.zeros((8192, 4, 4), np.float32)
    bindings(gpu, requested=2, reset=True)
    first = run_primary(gpu, shaders['Predict'], particles, 'Predict')
    first_born = np.flatnonzero(first[:1024, 1, 3] > 0.5)
    assert len(first_born) > 0
    bindings(gpu, requested=2, reset=True, substep=1)
    second = run_primary(gpu, shaders['Predict'], first, 'Predict')
    assert np.all(second[first_born, 1, 3] > 0.5)


@pytest.mark.parametrize('age,alive', [(.1, True), (1.099, False)])
def test_closed_nozzle_preserves_existing_particles_without_new_births(runtime, age, alive):
    gpu, shaders, _ = runtime
    bindings(gpu, requested=1)
    particles = np.zeros((8192, 4, 4), np.float32)
    index = 2 * 1024 + 10
    particles[index, 0] = [.1, .85, 0, age]
    particles[index, 1] = [.1, -.1, 0, 1]
    particles[index, 2] = [.1, .85, 0, 0]
    particles[index, 3] = [1000, 0, .1, 1.5]
    result = run_primary(gpu, shaders['Predict'], particles, 'Predict')
    bank = result[2048:3072]
    assert np.flatnonzero(bank[:, 1, 3] > .5).tolist() == ([10] if alive else [])
    assert bank[10, 0, 3] > age
    if alive:
        assert bank[10, 2, 1] < .85


@pytest.mark.parametrize('phase', ['Density', 'Correct', 'Finalize'])
def test_empty_group_skip_matches_full_neighbor_traversal(runtime, tmp_path, phase):
    gpu, shaders, _ = runtime
    source = gpu.compiler.expand(str(ROOT / 'Toolset/fluid/fluid' / ('Fluid'+phase+'.hlsl')))
    source = source.replace('if(groupHasActive(active,lane)) ', '').replace('if(groupHasActive(coupled,lane)) ', '')
    path = tmp_path / 'reference.hlsl'
    path.write_text(node.SSMTNode_PostProcess_FluidProbe._remap_hlsl(source), encoding='utf-8')
    reference = gpu.shader(path)
    random = np.random.default_rng(381)
    particles = np.zeros((8192, 4, 4), np.float32)
    for slot in (0, 3):
        rows = slice(slot*1024, slot*1024+95)
        particles[rows, 0, :3] = random.uniform(-.02, .02, (95, 3)) + [0, .85, 0]
        particles[rows, 0, 3] = .1
        particles[rows, 1, :3] = [.1, -.1, .05]
        particles[rows, 1, 3] = 1
        particles[rows, 2, :3] = particles[rows, 0, :3] + [.001, -.001, 0]
        particles[rows, 2, 3] = -.01
        particles[rows, 3] = [1000, 0, .1, 1.5]
    results = []
    for shader in (reference, shaders[phase]):
        bindings(gpu, requested=2)
        results.append(run_primary(gpu, shader, particles, phase))
    np.testing.assert_array_equal(*results)


def test_activity_counts_primary_and_secondary_by_owner_and_slot(runtime):
    gpu, shaders, _ = runtime
    bindings(gpu)
    primary = np.zeros((8192, 4, 4), np.float32)
    primary[0, 1, 3] = 1  # slot 0, emitter 2
    secondary = np.zeros((6144, 4, 4), np.float32)
    secondary[1, 1, 3] = 3  # slot 2, closed emitter 1
    for register, array in ((100, primary), (101, secondary)):
        resource = gpu.buffer(array, structured=64)
        gpu.bind(register, gpu.view(resource, len(array), 0))
    output = gpu.buffer(np.zeros(2, np.float32), writable=True)
    gpu.bind(0, gpu.view(output, 2, 41, writable=True), True)
    gpu.dispatch(shaders['Activity'], 1)
    gpu.bind(0, None, True)
    np.testing.assert_array_equal(gpu.read_bytes(output, 8).view(np.float32), [6, 5])


def test_state_updates_live_slots_including_draining_owners(runtime):
    gpu, shaders, _ = runtime
    bindings(gpu)
    frames = np.full((8, 4, 4), -321, np.float32)
    target = gpu.buffer(frames, structured=16, writable=True)
    gpu.bind(1, gpu.view(target, 32, 0, writable=True), True)
    gpu.dispatch(shaders['State'], 1)
    gpu.bind(1, None, True)
    result = gpu.read_bytes(target, frames.nbytes).view(np.float32).reshape(frames.shape)
    for slot in range(8):
        if slot in (0, 1, 2, 3):
            assert np.all(result[slot, :3] != -321)
        else:
            np.testing.assert_array_equal(result[slot], -321)


@pytest.mark.parametrize('alive', [False, True])
def test_assign_slots_retires_closed_owner_only_after_its_particles_finish(runtime, alive):
    gpu, shaders, _ = runtime
    slots, frames = bindings(gpu)
    candidates = np.zeros((145, 4), np.float32)
    candidates[0, 0] = 1
    candidates[5] = [0, 1, 0, 1]  # stale capture of the disabled emitter 1
    candidates[6, 3] = 1
    for register, array in ((0, candidates), (1, np.zeros((40, 4), np.float32))):
        resource = gpu.buffer(array, structured=16)
        gpu.bind(register, gpu.view(resource, len(array), 0))
    output = gpu.buffer(slots, structured=16, writable=True)
    state = gpu.buffer(frames, structured=16, writable=True)
    activity = gpu.buffer(np.array([2 if alive else 0, 4 if alive else 0], np.float32))
    gpu.bind(104, gpu.view(activity, 2, 41))
    gpu.bind(0, gpu.view(output, 128, 0, writable=True), True)
    gpu.bind(1, gpu.view(state, 32, 0, writable=True), True)
    gpu.dispatch(shaders['AssignSlots'], 1)
    gpu.bind(0, None, True)
    gpu.bind(1, None, True)
    result = gpu.read_bytes(output, slots.nbytes).view(np.float32).reshape(slots.shape)
    result_state = gpu.read_bytes(state, frames.nbytes).view(np.float32).reshape(frames.shape)
    assert result[2, 9, 3] == int(alive)
    assert result_state[2, 2, 3] == int(alive)
    assert result[[0, 1, 3], 9, 3].tolist() == [1, 1, 1]


@pytest.mark.parametrize('phase', ['SplashUpdate', 'SplashSpawn'])
def test_unassigned_owners_splashes_are_removed_before_physics(runtime, phase):
    gpu, shaders, _ = runtime
    slots, _ = bindings(gpu)
    slots[2, 9, 3] = 0
    resource = gpu.buffer(slots, structured=16)
    gpu.bind(103, gpu.view(resource, 128, 0))
    particles = np.zeros((6144, 4, 4), np.float32)
    # A closed owner's invalid old puddle must be rejected before touching its
    # geometry. A fresh slot has the same rule through its nozzle-valid flag.
    particles[0, 0] = [np.nan, np.nan, np.nan, 0.1]
    particles[0, 1] = [1, 2, 3, 3]  # alive tag 3 = slot 2 = disabled emitter 1
    particles[0, 3, 3] = 4
    source = gpu.buffer(particles, structured=64)
    target = gpu.buffer(np.full_like(particles, -321), structured=64, writable=True)
    gpu.bind(100, gpu.view(source, 6144, 0))
    gpu.bind(0, gpu.view(target, 6144, 0, writable=True), True)
    gpu.bind(5, None, True)
    gpu.bind(6, None, True)
    gpu.bind(7, None, True)
    gpu.dispatch(shaders[phase], 96)
    gpu.bind(0, None, True)
    result = gpu.read_bytes(target, particles.nbytes).view(np.float32).reshape(particles.shape)
    np.testing.assert_array_equal(result[0], 0)


def test_new_emitter_cannot_take_another_emitters_live_bank(runtime):
    gpu, shaders, _ = runtime
    slots, frames = bindings(gpu)
    slots[:] = 0
    slots[0, 4, 1] = 0
    slots[0, 9, 3] = 1
    frames[:] = 0
    frames[0, 2, 3] = 1
    candidates = np.zeros((145, 4), np.float32)
    candidates[0, 0] = 1
    candidates[5] = [-1, 2, 0, 1]
    candidates[6, 3] = 1
    for register, array in ((0, candidates), (1, np.zeros((40, 4), np.float32))):
        resource = gpu.buffer(array, structured=16)
        gpu.bind(register, gpu.view(resource, len(array), 0))
    output = gpu.buffer(slots, structured=16, writable=True)
    state = gpu.buffer(frames, structured=16, writable=True)
    gpu.bind(0, gpu.view(output, 128, 0, writable=True), True)
    gpu.bind(1, gpu.view(state, 32, 0, writable=True), True)
    gpu.dispatch(shaders['AssignSlots'], 1)
    gpu.bind(0, None, True)
    gpu.bind(1, None, True)
    result = gpu.read_bytes(output, slots.nbytes).view(np.float32).reshape(slots.shape)
    assert result[0, 4, 1] == 0
    assert result[0, 9, 3] == 1
    assert result[1, 4, 1] == 2
    assert result[1, 9, 3] == 1


def test_multiple_instances_use_pool_capacity_not_emitter_count(runtime):
    gpu, shaders, _ = runtime
    slots, frames = bindings(gpu)
    slots[:] = 0
    for slot in range(2):
        slots[slot, 4, 1] = slot
        slots[slot, 9, 3] = 1
    params = np.zeros((128, 4), np.float32)
    params[node.FLUID_INI_PARAM_MAP[253]] = [.02, 3, 2, 1/60]
    params[node.FLUID_INI_PARAM_MAP[239]] = [.01, .05, 0, 0]
    params[42] = [1, 1, 0, 0]
    _, view = gpu.ini(params)
    gpu.bind(120, view)
    candidates = np.zeros((145, 4), np.float32)
    candidates[0, 0] = 4
    for candidate, (owner, root) in enumerate(((0, 0), (1, 0), (0, .4), (1, .4))):
        base = 1 + candidate*9
        candidates[base+4] = [-1, owner, .001, 1]
        candidates[base+5] = [root, 0, 0, 1]
    for register, array in ((0, candidates), (1, np.zeros((40, 4), np.float32))):
        resource = gpu.buffer(array, structured=16)
        gpu.bind(register, gpu.view(resource, len(array), 0))
    output = gpu.buffer(slots, structured=16, writable=True)
    state = gpu.buffer(frames, structured=16, writable=True)
    gpu.bind(0, gpu.view(output, 128, 0, writable=True), True)
    gpu.bind(1, gpu.view(state, 32, 0, writable=True), True)
    gpu.dispatch(shaders['AssignSlots'], 1)
    gpu.bind(0, None, True)
    gpu.bind(1, None, True)
    result = gpu.read_bytes(output, slots.nbytes).view(np.float32).reshape(slots.shape)
    actual = {(round(float(row[9, 0]), 1), int(row[4, 1])) for row in result if row[9, 3] > .5}
    assert actual == {(0, 0), (0, 1), (.4, 0), (.4, 1)}


def test_closed_owner_existing_surface_drop_keeps_its_lifetime(runtime):
    gpu, shaders, _ = runtime
    bindings(gpu)
    particles = np.zeros((6144, 4, 4), np.float32)
    particles[0, 0] = [.1, .85, .2, .1]
    particles[0, 1] = [.5, .1, 0, 3]  # slot 2 belongs to the closed emitter 1
    particles[0, 3, 3] = 4
    source = gpu.buffer(particles, structured=64)
    target = gpu.buffer(np.zeros_like(particles), structured=64, writable=True)
    gpu.bind(100, gpu.view(source, 6144, 0))
    gpu.bind(0, gpu.view(target, 6144, 0, writable=True), True)
    gpu.dispatch(shaders['SplashUpdate'], 96)
    gpu.bind(0, None, True)
    result = gpu.read_bytes(target, particles.nbytes).view(np.float32).reshape(particles.shape)
    assert result[0, 1, 3] == 3
    assert result[0, 0, 3] > .1
    assert np.isfinite(result).all()


def bind_wall_and_floor(gpu, wall_bottom):
    # Orthographic camera pitched down 30 degrees, facing a wall at Z=1
    # with a floor at Y=.2. Generate the visible depth for the same camera.
    sine, cosine = .5, np.sqrt(.75)
    side, far = .6, 4
    camera = np.zeros((24, 4), np.float32)
    camera[4:8] = [[1, 0, 0, 0], [0, cosine, sine, 0], [0, -sine, cosine, 0], [0, 1, 0, 1]]
    camera[12:16] = np.diag([side, side, far, 1])
    camera[16:20] = [[1/side, 0, 0, 0], [0, cosine/side, -sine/far, 0],
                     [0, sine/side, cosine/far, 0], [0, -cosine/side, sine/far, 1]]
    resource = gpu.buffer(camera, structured=16)
    gpu.bind(113, gpu.view(resource, len(camera), 0))

    size = 256
    height = side * (1 - 2 * (np.arange(size) + .5) / size)
    floor = (.8 + height * cosine) / sine
    wall = (1 - height * sine) / cosine
    wall[1 + height * cosine - wall * sine < wall_bottom] = far
    depth = np.repeat(np.minimum(wall, floor)[:, None] / far, size, axis=1).astype(np.float32)
    texture = gpu.texture2d(size, size, 41)  # R32_FLOAT
    gpu.method(gpu.context, 48, [ct.c_void_p, ct.c_uint, ct.c_void_p, ct.c_void_p, ct.c_uint, ct.c_uint],
               texture, 0, None, depth.ctypes.data, depth.strides[0], 0, result=None)
    gpu.bind(106, gpu.texture_view(texture, False))


def track_wall_impact(runtime, wall_bottom=.5, gravity=.25, frames=132):
    gpu, shaders, _ = runtime
    gpu.bind(9, None)
    bindings(gpu, gravity=gravity)
    bind_wall_and_floor(gpu, wall_bottom)
    # Finalize must generate a runoff event even for a slow head-on impact.
    event_data = np.zeros((2048, 4, 4), np.float32)
    events = gpu.buffer(event_data, structured=64, writable=True)
    counter = gpu.buffer(np.zeros(1, np.uint32), writable=True)
    gpu.bind(2, gpu.view(events, len(event_data), 0, writable=True), True)
    gpu.bind(3, gpu.view(counter, 1, 42, writable=True), True)
    primary = np.zeros((8192, 4, 4), np.float32)
    primary[0] = [[0, .76, .9967, .2], [0, 0, .12, 1], [0, .76, .9977, 0], [1000, 0, .1, 1.5]]
    result = run_primary(gpu, shaders['Finalize'], primary, 'Finalize')
    gpu.bind(2, None, True)
    gpu.bind(3, None, True)
    assert result[0, 1, 3] == 0
    assert gpu.read_bytes(counter, 4).view(np.uint32).item() == 1
    gpu.bind(107, gpu.view(counter, 1, 42))
    gpu.bind(108, gpu.view(events, len(event_data), 0))

    data = np.zeros((64, 4, 4), np.float32)
    buffers = [gpu.buffer(data, structured=64, writable=True) for _ in range(2)]
    sources = [gpu.view(resource, len(data), 0) for resource in buffers]
    targets = [gpu.view(resource, len(data), 0, writable=True) for resource in buffers]
    for register, count, stride in ((4, 1, 0), (5, len(data), 64), (6, 3, 0), (7, len(data), 0)):
        zeros = np.zeros((count, max(1, stride // 4)), np.uint32)
        resource = gpu.buffer(zeros, structured=stride, writable=True)
        gpu.bind(register, gpu.view(resource, count, 0 if stride else 42, writable=True), True)

    trace = []
    index = None
    for frame in range(frames + 1):
        phase = 'SplashSpawn' if frame == 0 else 'SplashUpdate'
        src, dst = frame % 2, 1 - frame % 2
        gpu.bind(100, sources[src])
        gpu.bind(0, targets[dst], True)
        gpu.dispatch(shaders[phase], 1)
        gpu.bind(0, None, True)
        result = gpu.read_bytes(buffers[dst], data.nbytes).view(np.float32).reshape(data.shape)
        if index is None:
            index, = np.flatnonzero(result[:, 1, 3] > .5)
        trace.append(result[index])
    for register in (100, 106, 107, 108, 113):
        gpu.bind(register, None)
    for register in (4, 5, 6, 7):
        gpu.bind(register, None, True)
    return np.array(trace)


def test_wall_impact_runs_down_as_a_drop_then_falls_to_floor(runtime):
    trace = track_wall_impact(runtime)
    assert trace[0, 3, 3] == 4, 'wall impact must deposit a 3D drop'
    assert trace[24, 0, 1] < trace[0, 0, 1] - .08, 'gravity must move the drop down the wall'
    expected_speed = .25 * 9.81 / 8 * (1 - np.exp(-8 * 24 / 60))
    assert trace[24, 1, 1] == pytest.approx(-expected_speed, abs=.002)
    assert trace[24, 2, 2] < -.99
    np.testing.assert_allclose(trace[24, 0, 2], trace[0, 0, 2], atol=.0002)
    detached = np.flatnonzero((trace[:, 2, 3] == 0) & (trace[:, 1, 3] > .5))
    assert detached.size and trace[detached[0], 0, 1] == pytest.approx(.5, abs=.02)
    assert trace[detached[0] + 4, 1, 1] < trace[detached[0], 1, 1]
    floor = np.flatnonzero(trace[:, 3, 3] == 5)
    assert floor.size and trace[floor[0], 0, 1] == pytest.approx(.2, abs=.005)


def test_runoff_reaches_floor_at_the_foot_of_the_wall(runtime):
    trace = track_wall_impact(runtime, wall_bottom=.2)
    floor = np.flatnonzero(trace[:, 3, 3] == 5)
    assert floor.size and trace[floor[0], 0, 1] == pytest.approx(.2, abs=.005)


def test_wall_drop_stays_for_3_2_seconds(runtime):
    trace = track_wall_impact(runtime, gravity=0, frames=193)
    assert trace[192, 2, 3] > .5
    np.testing.assert_array_equal(trace[:, 1, 3] > .5, np.arange(len(trace)) <= 192)


@pytest.mark.parametrize('gravity', [0, -.25])
def test_wall_runoff_uses_configured_gravity(runtime, gravity):
    trace = track_wall_impact(runtime, gravity=gravity, frames=24)
    assert trace[-1, 2, 3] > .5
    if gravity == 0:
        np.testing.assert_allclose(trace[-1, 0, 1], trace[0, 0, 1], atol=.0001)
    else:
        assert trace[-1, 0, 1] > trace[0, 0, 1] + .08


@pytest.mark.parametrize('stage,define', [('vs', 'VERTEX_SHADER'), ('ps', 'PIXEL_SHADER')])
def test_surface_shader_compiles_with_game_stage_defines(runtime, stage, define):
    gpu, _, module = runtime
    path = ROOT / 'Toolset/fluid/fluid/FluidSurface.hlsl'
    source = '#define %s 1\n' % define + gpu.compiler.expand(str(path))
    hr, error = gpu.compiler.compile_one(gpu.compile, source, str(path), stage)
    assert hr >= 0, error
