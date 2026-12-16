"""CARLA-Air source and aerial search app, against fakes of airsim and carla.

No simulator is reachable from the test machine, so the two client libraries
are replaced in ``sys.modules`` by small fakes that record what was asked of
them. What these tests prove is the source's own logic: the config it reads,
the calls it makes, how it decodes AirSim's image buffer, its frame cap and
pacing, and that it never moves the drone unless asked. What they cannot prove
is that a live CARLA-Air answers the same way; the run that showed that is
recorded in cadet/config/implemented.py.
"""

import math
import sys
import types
from types import SimpleNamespace

import numpy as np
import pytest

from cadet.config import build_config
from cadet.config.implemented import tier, unimplemented_features
from cadet.sources import build_source
from cadet.sources.carla_air import CarlaAirSource, decode_scene

W, H = 8, 6


class _Future:
    def __init__(self, log, name):
        self._log, self._name = log, name

    def join(self):
        self._log.append(("join", self._name))


class _FakeDrone:
    def __init__(self, ip="", port=41451, timeout_value=3600, channels=3, empty=False):
        self.calls = [("init", ip, port, timeout_value)]
        self.channels = channels
        self.empty = empty
        self.speed = 0.0

    def confirmConnection(self):
        self.calls.append(("confirmConnection",))

    def simGetImages(self, requests, vehicle_name=""):
        self.calls.append(("simGetImages", requests[0].camera_name, vehicle_name))
        if self.empty:
            return [SimpleNamespace(height=0, width=0, image_data_uint8=b"", time_stamp=0)]
        px = np.zeros((H, W, self.channels), dtype=np.uint8)
        px[:, :, 0] = 10  # blue in BGR(A)
        px[:, :, 2] = 200  # red
        cam = SimpleNamespace(x_val=1.5, y_val=2.0, z_val=-29.5)
        return [
            SimpleNamespace(
                height=H,
                width=W,
                image_data_uint8=px.tobytes(),
                time_stamp=7,
                camera_position=cam,
                camera_orientation=(-math.pi / 2, 0.0, 0.0),
            )
        ]

    def simGetVehiclePose(self, vehicle_name=""):
        self.calls.append(("simGetVehiclePose", vehicle_name))
        pos = SimpleNamespace(x_val=1.0, y_val=2.0, z_val=-30.0)
        return SimpleNamespace(position=pos, orientation=(0.0, 0.0, math.pi / 2))

    def simSetCameraPose(self, camera_name, pose, vehicle_name=""):
        self.calls.append(("simSetCameraPose", camera_name, pose, vehicle_name))

    def simSetVehiclePose(self, pose, ignore_collision, vehicle_name=""):
        self.calls.append(("simSetVehiclePose", pose, ignore_collision))

    def getMultirotorState(self, vehicle_name=""):
        vel = SimpleNamespace(x_val=self.speed, y_val=0.0, z_val=0.0)
        return SimpleNamespace(kinematics_estimated=SimpleNamespace(linear_velocity=vel))

    def simPause(self, on):
        self.calls.append(("simPause", on))
        self.paused = on

    def simContinueForTime(self, seconds):
        self.calls.append(("simContinueForTime", seconds))
        self.paused = True  # the fake steps instantly and pauses again

    def simIsPause(self):
        return getattr(self, "paused", False)

    def simSetCameraFov(self, camera_name, fov, vehicle_name=""):
        self.calls.append(("simSetCameraFov", camera_name, fov, vehicle_name))

    def enableApiControl(self, on, vehicle_name=""):
        self.calls.append(("enableApiControl", on))

    def armDisarm(self, on, vehicle_name=""):
        self.calls.append(("armDisarm", on))

    def takeoffAsync(self, vehicle_name=""):
        self.calls.append(("takeoffAsync",))
        return _Future(self.calls, "takeoff")

    def moveToPositionAsync(self, x, y, z, v, vehicle_name=""):
        self.calls.append(("moveToPositionAsync", x, y, z, v))
        return _Future(self.calls, "move")

    def hoverAsync(self, vehicle_name=""):
        self.calls.append(("hoverAsync",))
        return _Future(self.calls, "hover")


_MOVING_CALLS = {
    "enableApiControl",
    "armDisarm",
    "takeoffAsync",
    "moveToPositionAsync",
    "simSetVehiclePose",
}


def _fake_airsim(drones, **drone_kw):
    mod = types.ModuleType("airsim")

    def make(**kw):
        d = _FakeDrone(**kw, **drone_kw)
        drones.append(d)
        return d

    mod.MultirotorClient = make
    mod.ImageType = SimpleNamespace(Scene=0)
    mod.ImageRequest = lambda cam, kind, pfm, compress: SimpleNamespace(
        camera_name=cam, image_type=kind, pixels_as_float=pfm, compress=compress
    )
    # The fake pose's orientation already *is* (pitch, roll, yaw) in radians.
    mod.to_eularian_angles = lambda q: q
    mod.to_quaternion = lambda pitch, roll, yaw: ("q", pitch, roll, yaw)
    mod.Vector3r = lambda x, y, z: ("v", x, y, z)
    mod.Pose = lambda pos, q: ("pose", pos, q)
    return mod


def _fake_carla(map_name="Carla/Maps/Town10HD"):
    mod = types.ModuleType("carla")

    class Client:
        def __init__(self, host, port):
            self.addr = (host, port)

        def set_timeout(self, t):
            pass

        def get_world(self):
            return SimpleNamespace(get_map=lambda: SimpleNamespace(name=map_name))

    mod.Client = Client
    return mod


@pytest.fixture
def drones(monkeypatch):
    made = []
    monkeypatch.setitem(sys.modules, "airsim", _fake_airsim(made))
    monkeypatch.setitem(sys.modules, "carla", _fake_carla())
    return made


def _config(**source):
    src = {"kind": "carla_air", "fps": 0.0, "limit": 3}
    src.update(source)
    raw = {
        "experiment": {"name": "t", "app": "reference"},
        "source": src,
        "nodes": [
            {"name": "c", "host": "localhost", "role": "client"},
            {"name": "s", "host": "127.0.0.1", "port": 15999, "role": "server"},
        ],
        "app": {"plugin": "reference", "params": {}},
    }
    return raw


def _load(tmp_path, raw):
    return build_config(raw)


def test_schema_defaults_and_factory(tmp_path, drones):
    cfg = _load(tmp_path, _config())
    s = cfg.source
    assert (s.carla_air.port, s.carla_air.airsim_port, s.camera.name) == (2000, 41451, "0")
    assert isinstance(build_source(cfg), CarlaAirSource)


def test_unknown_field_is_refused(tmp_path):
    with pytest.raises(Exception):
        _load(tmp_path, _config(carla_air={"airsimport": 1}))


def test_kind_is_implemented(tmp_path):
    cfg = _load(tmp_path, _config())
    assert tier("source.kind", "carla_air") == "implemented"
    assert unimplemented_features(cfg) == []


def test_frames_carry_rgb_and_pose_and_stop_at_limit(tmp_path, drones):
    src = build_source(_load(tmp_path, _config()))
    src.open()
    frames = []
    while not src.exhausted():
        frames.append(src.next_frame())
    assert src.next_frame() is None
    assert len(frames) == 3
    f = frames[0]
    assert f.image.shape == (H, W, 3)
    assert f.image.flags["C_CONTIGUOUS"]
    assert tuple(f.image[0, 0]) == (200, 0, 10)  # BGR -> RGB
    assert (f.meta["x"], f.meta["y"], f.meta["z"]) == (1.0, 2.0, -30.0)
    assert f.meta["yaw_deg"] == pytest.approx(90.0)
    assert f.meta["sim_time_ns"] == 7
    # The camera pose comes from the image response itself.
    assert (f.meta["cam_x"], f.meta["cam_z"]) == (1.5, -29.5)
    assert f.meta["cam_pitch_deg"] == pytest.approx(-90.0)
    assert [m.meta["index"] for m in frames] == [0, 1, 2]
    assert src.map_name.endswith("Town10HD")


def test_reading_frames_never_moves_the_drone(tmp_path, drones):
    src = build_source(_load(tmp_path, _config()))
    src.open()
    while src.next_frame() is not None:
        pass
    src.close()
    names = {c[0] for c in drones[0].calls}
    assert not names & _MOVING_CALLS
    assert "simSetCameraPose" not in names  # no pitch configured, camera left alone


def test_camera_pitch_applied_when_configured(tmp_path, drones):
    src = build_source(_load(tmp_path, _config(camera={"name": "bottom", "pitch_deg": -45})))
    src.open()
    (call,) = [c for c in drones[0].calls if c[0] == "simSetCameraPose"]
    assert call[1] == "bottom"
    assert call[2][2][1] == pytest.approx(math.radians(-45))


def test_world_connection_can_be_skipped(tmp_path, monkeypatch, drones):
    monkeypatch.delitem(sys.modules, "carla")
    monkeypatch.setitem(sys.modules, "carla", None)  # import would fail
    src = build_source(_load(tmp_path, _config(carla_air={"connect_world": False})))
    src.open()
    assert src.next_frame() is not None
    assert src.map_name is None


def test_map_mismatch_is_refused(tmp_path, drones):
    src = build_source(_load(tmp_path, _config(map="Town03")))
    with pytest.raises(RuntimeError, match="Town03"):
        src.open()


def test_endpoints_reach_the_clients(tmp_path, drones):
    raw = _config(carla_air={"airsim_host": "10.1.2.3", "airsim_port": 41500, "vehicle_name": "d1"})
    src = build_source(_load(tmp_path, raw))
    src.open()
    src.next_frame()
    assert drones[0].calls[0][1:3] == ("10.1.2.3", 41500)
    assert ("simGetImages", "0", "d1") in drones[0].calls


def test_each_client_node_reads_its_own_drone(tmp_path, drones):
    raw = _config(carla_air={"vehicle_name": "d0", "vehicles": {"drone_2": "d2"}})
    cfg = _load(tmp_path, raw)
    for node, expected in (("drone_2", "d2"), ("drone_1", "d0"), (None, "d0")):
        src = build_source(cfg, node_name=node)
        src.open()
        src.next_frame()
        assert ("simGetImages", "0", expected) in drones[-1].calls


def test_record_dir_saves_frames_and_poses(tmp_path, drones):
    import json

    rec = tmp_path / "rec"
    src = build_source(_load(tmp_path, _config(record_dir=str(rec), limit=2)))
    src.open()
    while src.next_frame() is not None:
        pass
    src.close()
    assert sorted(p.name for p in rec.glob("*.png")) == ["000000.png", "000001.png"]
    lines = [json.loads(x) for x in (rec / "frames.jsonl").read_text().splitlines()]
    assert [x["file"] for x in lines] == ["000000.png", "000001.png"]
    assert lines[0]["z"] == -30.0
    from PIL import Image

    assert np.asarray(Image.open(rec / "000000.png"))[0, 0].tolist() == [200, 0, 10]


def test_start_pose_teleports_and_hovers_before_the_first_frame(tmp_path, drones):
    logs = []
    raw = _config(start={"x": 5.0, "y": -3.0, "z": -40.0, "yaw_deg": 90.0, "settle_s": 0})
    src = CarlaAirSource(_load(tmp_path, raw), logger=logs.append)
    src.open()
    src.next_frame()
    names = [c[0] for c in drones[0].calls]
    order = ["enableApiControl", "armDisarm", "simSetVehiclePose", "hoverAsync", "simGetImages"]
    assert [n for n in names if n in order] == order
    (call,) = [c for c in drones[0].calls if c[0] == "simSetVehiclePose"]
    _, (_, pos, q), ignore_collision = call
    assert pos == ("v", 5.0, -3.0, -40.0)
    assert q[3] == pytest.approx(math.pi / 2)
    assert ignore_collision is True
    assert any("drone reset to" in m for m in logs)
    assert not any("still moving" in m for m in logs)


def test_start_pose_warns_when_the_drone_keeps_moving(tmp_path, drones):
    logs = []
    src = CarlaAirSource(_load(tmp_path, _config(start={"settle_s": 0})), logger=logs.append)
    src.prepare()
    drones[0].speed = 3.0
    src.open()
    assert any("still moving at 3.00" in m for m in logs)


def test_zoom_and_world_handle(tmp_path, drones):
    src = build_source(_load(tmp_path, _config()))
    src.open()
    src.set_camera_fov(30)
    assert ("simSetCameraFov", "0", 30.0, "") in drones[0].calls
    assert src.world is not None


def test_flight_helpers_call_airsim(tmp_path, drones):
    src = build_source(_load(tmp_path, _config()))
    src.open()
    src.take_off()
    src.fly_to(5.0, 0.0, -40.0, 3.0)
    src.hover()
    names = [c[0] for c in drones[0].calls]
    assert names.index("enableApiControl") < names.index("takeoffAsync")
    assert ("moveToPositionAsync", 5.0, 0.0, -40.0, 3.0) in drones[0].calls
    assert ("join", "move") in drones[0].calls


def test_decode_scene_handles_bgra_and_refuses_empty():
    px = np.zeros((2, 3, 4), dtype=np.uint8)
    px[..., 2] = 9
    img = decode_scene(SimpleNamespace(height=2, width=3, image_data_uint8=px.tobytes()))
    assert img.shape == (2, 3, 3) and img[0, 0, 0] == 9
    with pytest.raises(ValueError, match="camera name"):
        decode_scene(SimpleNamespace(height=0, width=0, image_data_uint8=b""))
    with pytest.raises(ValueError):
        decode_scene(SimpleNamespace(height=2, width=3, image_data_uint8=b"\0" * 7))


def test_fps_paces_pulls(tmp_path, drones, monkeypatch):
    import cadet.sources.carla_air as mod

    slept = []
    monkeypatch.setattr(mod.time, "sleep", lambda s: slept.append(s))
    src = build_source(_load(tmp_path, _config(fps=4.0)))
    src.open()
    src.next_frame()
    src.next_frame()
    assert slept and 0.2 < slept[0] <= 0.25


# --- the example app ---------------------------------------------------------


def test_aerial_app_round_trip_logs_pose(tmp_path, drones):
    import csv

    from cadet.core.source import Frame
    from examples.aerial_search.app import AerialSearchApp

    cfg = _load(
        tmp_path,
        dict(
            _config(),
            experiment={"name": "t", "app": "aerial_search"},
            app={"plugin": "aerial_search", "params": {"detector": "stub"}},
        ),
    )
    server = AerialSearchApp.build_server(cfg, [])
    server.setup()
    csv_path = str(tmp_path / "log.csv")
    client = AerialSearchApp.build_client(cfg, "r", 0, csv_path)
    img = np.full((H, W, 3), 128, dtype=np.uint8)
    frame = Frame(image=img, meta={"x": 1.0, "y": 2.0, "z": -30.0, "grab_s": 0.01})
    payload = client.process_frame(frame, None)
    client.on_frame_sent(frame, None)
    from cadet.core.codec import decode

    reply = decode(server.handle(payload))
    assert reply["result"]["shape"] == [H, W, 3]
    assert abs(reply["result"]["brightness"] - 128) < 3  # JPEG is lossy
    client._replies.put((reply, client._sent[0] + 0.1))
    client.translate_action(frame, client.poll_reply(None), None)
    client.finish(None)
    rows = list(csv.DictReader(open(csv_path)))
    assert rows[0]["z"] == "-30.0" and float(rows[0]["latency_s"]) == pytest.approx(0.1)
    assert (tmp_path / "first_frame.jpg").exists()


# --- lockstep, replay, placement ---------------------------------------------


def test_lockstep_pauses_steps_and_unpauses(tmp_path, drones):
    src = build_source(_load(tmp_path, _config(lockstep=True, fps=4.0, limit=3)))
    src.open()
    while src.next_frame() is not None:
        pass
    src.close()
    calls = [c for c in drones[0].calls if c[0] in ("simPause", "simContinueForTime")]
    assert calls[0] == ("simPause", True)
    # One step between frames, none before the first: 3 frames, 2 steps of 1/fps.
    assert [c for c in calls if c[0] == "simContinueForTime"] == [("simContinueForTime", 0.25)] * 2
    assert calls[-1] == ("simPause", False)


@pytest.mark.parametrize(
    "bad",
    [
        {"lockstep": True, "fps": 0.0},
        {"replay_dir": "x", "lockstep": True, "fps": 2.0},
        {"replay_dir": "x", "start": {}},
        {"replay_dir": "x", "record_dir": "y"},
    ],
)
def test_modes_that_cannot_hold_together_are_refused(tmp_path, bad):
    with pytest.raises(Exception):
        _load(tmp_path, _config(**bad))


def test_record_then_replay_gives_the_same_frames_and_poses(tmp_path, drones, monkeypatch):
    rec = tmp_path / "rec"
    live = build_source(_load(tmp_path, _config(record_dir=str(rec), limit=3)))
    live.open()
    originals = []
    while not live.exhausted():
        originals.append(live.next_frame())
    live.close()

    # Replay must not touch the simulator at all.
    monkeypatch.setitem(sys.modules, "airsim", None)
    monkeypatch.setitem(sys.modules, "carla", None)
    replay = build_source(_load(tmp_path, _config(replay_dir=str(rec), limit=None)))
    replay.open()
    again = []
    while not replay.exhausted():
        again.append(replay.next_frame())
    assert replay.next_frame() is None
    assert len(again) == 3
    for a, b in zip(originals, again):
        assert np.array_equal(a.image, b.image)
        for k in ("x", "y", "z", "cam_x", "cam_pitch_deg", "sim_time_ns"):
            assert a.meta[k] == b.meta[k]
        assert b.meta["recorded_capture_time"] == a.meta["capture_time"]
    with pytest.raises(RuntimeError, match="live simulator"):
        replay.fly_to(0, 0, -10, 1)


def test_replay_dir_without_an_index_is_refused(tmp_path, drones):
    src = build_source(_load(tmp_path, _config(replay_dir=str(tmp_path))))
    with pytest.raises(RuntimeError, match="frames.jsonl"):
        src.open()


def test_detector_on_the_drone_sends_results_not_frames(tmp_path, drones):
    import csv

    from cadet.core.codec import decode
    from cadet.core.source import Frame
    from examples.aerial_search.app import AerialSearchApp

    raw = dict(
        _config(),
        experiment={"name": "t", "app": "aerial_search"},
        app={"plugin": "aerial_search", "params": {"detector_on": "drone"}},
    )
    cfg = _load(tmp_path, raw)
    server = AerialSearchApp.build_server(cfg, [])
    server.setup()
    server.warmup()  # no model on the ground: must not fail
    csv_path = str(tmp_path / "log.csv")
    client = AerialSearchApp.build_client(cfg, "r", 0, csv_path)
    client.setup(SimpleNamespace(transport=SimpleNamespace(recv=lambda: None)))
    img = np.full((480, 640, 3), 50, dtype=np.uint8)
    payload = client.process_frame(Frame(image=img, meta={}), None)
    assert len(payload) < 1000  # a result, not a 640x480 frame
    client.on_frame_sent(None, None)
    reply = decode(server.handle(payload))
    assert reply["result"]["brightness"] == 50.0
    client._replies.put((reply, client._sent[0] + 0.05))
    client.translate_action(None, client.poll_reply(None), None)
    client.finish(None)
    row = next(csv.DictReader(open(csv_path)))
    assert float(row["drone_detect_s"]) >= 0
