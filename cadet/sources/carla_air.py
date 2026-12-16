"""CARLA-Air input source for CADET: frames from a drone camera.

What this is for:
    Implements the :class:`cadet.core.source.Source` interface against a running
    CARLA-Air simulator (CARLA with AirSim's multirotor stack in the same Unreal
    process). Frames come from an AirSim camera on the drone, pulled with
    ``simGetImages``, and each one carries the drone's pose at capture so an app
    can tell where it was looking from. It also exposes the AirSim client and a
    few flight helpers, so an app can fly the drone from ``translate_action``
    the way the braking app drives its ego.

What it contains:
    - :class:`CarlaAirSource`: prepare/await_scene/open/next_frame/close/metadata,
      plus :meth:`CarlaAirSource.pose`, :meth:`CarlaAirSource.set_camera_pitch`,
      :meth:`CarlaAirSource.set_camera_fov`, :meth:`CarlaAirSource.reset_to_start`,
      :meth:`CarlaAirSource.take_off`,
      :meth:`CarlaAirSource.fly_to` and :meth:`CarlaAirSource.hover`, the raw
      ``drone`` client and the CARLA ``world``.
    - :func:`decode_scene`: turns an uncompressed AirSim image response into an
      RGB array.

How it fits into CADET:
    Built from a ``source`` of ``kind: carla_air`` (see
    :class:`cadet.config.schema.CarlaAirSource`). The client runtime
    (:mod:`cadet.roles.client`) drives it like any other source. ``airsim`` and
    ``carla`` are imported lazily, so this module imports where neither is
    installed (unit tests, a validate-only checkout).

    The simulator is never launched here: CARLA-Air is started by its own
    script, and this source attaches to it. The CARLA world connection is
    read-only (map name, simulation time) and can be switched off with
    ``source.carla_air.connect_world: false`` for an interpreter that cannot
    load CARLA's client library. The CARLA 0.9.10 version pins in
    :mod:`cadet.sim.versions` apply to ``kind: carla`` only.

    The source moves the drone in one case only: with ``source.start`` set it
    takes control, teleports the drone there and holds it in a hover before
    the first frame (:meth:`CarlaAirSource.reset_to_start`). Otherwise nothing
    here arms it, takes off or flies unless an app calls a flight helper.

How to configure it:
    ``source.carla_air`` (CARLA and AirSim endpoints, vehicle name, and
    ``vehicles`` to give each client node its own drone),
    ``source.camera`` (AirSim camera name, expected size, optional pitch),
    ``source.start`` (fixed start pose), ``source.fps`` (pull rate),
    ``source.limit`` (frame cap) and
    ``source.record_dir`` (save frames and poses for replay).
"""

import time
from typing import Any, Dict, Optional

from cadet.core.source import Frame, Source


def decode_scene(response):
    """Return an ``(H, W, 3)`` RGB uint8 array from an uncompressed AirSim image.

    AirSim 1.8 returns an uncompressed Scene image as BGR, three bytes per pixel;
    older builds returned BGRA. The channel count is read from the buffer size
    rather than assumed, so either decodes. Raises ``ValueError`` for an empty
    response, which is what AirSim sends when the camera name is wrong.
    """
    import numpy as np

    h, w = int(response.height), int(response.width)
    buf = np.frombuffer(response.image_data_uint8, dtype=np.uint8)
    if h <= 0 or w <= 0 or buf.size == 0:
        raise ValueError(
            "AirSim returned an empty image ({}x{}, {} bytes); is the camera name right?".format(
                w, h, buf.size
            )
        )
    channels = buf.size // (h * w)
    if channels not in (3, 4) or channels * h * w != buf.size:
        raise ValueError(
            "AirSim image of {} bytes is not {}x{} with 3 or 4 channels".format(buf.size, w, h)
        )
    bgr = buf.reshape((h, w, channels))[:, :, :3]
    return np.ascontiguousarray(bgr[:, :, ::-1])


def _camera_pose(response) -> Dict[str, Any]:
    """The camera's pose as AirSim stamped it on the image itself.

    This is the pose the frame was rendered from, taken in the same call as the
    pixels. The vehicle pose in the same metadata is a second call made just
    after, so on a moving drone the two can differ; when they do, this one is
    the one that matches the image. Empty if the response carries no pose.
    """
    import math

    pos = getattr(response, "camera_position", None)
    q = getattr(response, "camera_orientation", None)
    if pos is None or q is None:
        return {}
    import airsim

    pitch, roll, yaw = airsim.to_eularian_angles(q)
    return {
        "cam_x": float(pos.x_val),
        "cam_y": float(pos.y_val),
        "cam_z": float(pos.z_val),
        "cam_pitch_deg": math.degrees(pitch),
        "cam_yaw_deg": math.degrees(yaw),
    }


class CarlaAirSource(Source):
    """Frame source backed by a drone camera in a running CARLA-Air simulator."""

    def __init__(self, config, logger=None, node_name=None):
        src = config.source
        s = src.carla_air
        self._host = s.host
        self._port = s.port
        self._timeout = s.timeout
        self._connect_world = bool(s.connect_world)
        self._airsim_host = s.airsim_host
        self._airsim_port = s.airsim_port
        self._airsim_timeout = s.airsim_timeout
        self._vehicle = s.vehicles.get(node_name, s.vehicle_name) if node_name else s.vehicle_name
        self._cam = src.camera
        self._fps = float(src.fps or 0.0)
        self._limit = src.limit
        self._expected_map = src.map
        self._start = src.start
        self._record_dir = src.record_dir
        self._record_fh = None
        self._log = logger or (lambda m: None)

        self._carla_client = None
        self._world = None
        self.map_name: Optional[str] = None
        self.drone = None  # airsim.MultirotorClient once prepared
        self._airsim = None  # the airsim module, kept for request/pose types
        self._i = 0
        self._last = None
        self._warned_size = False

    # --- Source interface ---------------------------------------------------
    def prepare(self) -> None:
        """Connect to AirSim (and, unless switched off, to the CARLA world)."""
        if self.drone is not None:
            return
        if self._connect_world:
            import carla  # lazy: only needed at run time

            self._carla_client = carla.Client(self._host, self._port)
            self._carla_client.set_timeout(float(self._timeout))
            self._world = self._carla_client.get_world()
            self.map_name = self._world.get_map().name
            self._log("[carla_air] CARLA world connected, map {}".format(self.map_name))
            if self._expected_map and not self.map_name.endswith(self._expected_map):
                raise RuntimeError(
                    "CARLA-Air is running map {!r}, but the config asks for {!r}".format(
                        self.map_name, self._expected_map
                    )
                )
        import airsim  # lazy

        self._airsim = airsim
        self.drone = airsim.MultirotorClient(
            ip=self._airsim_host, port=self._airsim_port, timeout_value=self._airsim_timeout
        )
        self.drone.confirmConnection()
        self._log(
            "[carla_air] AirSim connected on {}:{}".format(self._airsim_host, self._airsim_port)
        )

    def await_scene(self, timeout_s: float) -> bool:
        """The drone exists as soon as AirSim answers, so there is nothing to wait on."""
        self.prepare()
        return True

    def open(self) -> None:
        """Connect, point the camera if a pitch is configured, and reset the count."""
        self.prepare()
        if self._start is not None:
            self.reset_to_start()
        if self._cam.pitch_deg is not None:
            self.set_camera_pitch(self._cam.pitch_deg)
        self._i = 0
        self._last = None

    def next_frame(self) -> Optional[Frame]:
        if self._limit is not None and self._i >= self._limit:
            return None
        if self._fps > 0 and self._last is not None:
            dt = 1.0 / self._fps - (time.time() - self._last)
            if dt > 0:
                time.sleep(dt)
        a = self._airsim
        req = a.ImageRequest(self._cam.name, a.ImageType.Scene, False, False)
        capture_time = time.time()
        responses = self.drone.simGetImages([req], vehicle_name=self._vehicle)
        self._last = time.time()
        image = decode_scene(responses[0])
        self._check_size(image)
        meta = {
            "index": self._i,
            "capture_time": capture_time,
            "grab_s": self._last - capture_time,
            "sim_time_ns": int(getattr(responses[0], "time_stamp", 0) or 0),
        }
        meta.update(self.pose())
        meta.update(_camera_pose(responses[0]))
        if self._record_dir:
            self._record(image, meta)
        self._i += 1
        return Frame(image=image, meta=meta)

    def _record(self, image, meta) -> None:
        """Save the frame losslessly and append its metadata (see ``record_dir``)."""
        import json
        import os

        from PIL import Image

        if self._record_fh is None:
            os.makedirs(self._record_dir, exist_ok=True)
            self._record_fh = open(os.path.join(self._record_dir, "frames.jsonl"), "a")
        name = "{:06d}.png".format(self._i)
        Image.fromarray(image).save(os.path.join(self._record_dir, name))
        self._record_fh.write(json.dumps(dict(meta, file=name)) + "\n")
        self._record_fh.flush()

    def exhausted(self) -> bool:
        """Only once ``limit`` frames are out; a simulator does not run dry."""
        return self._limit is not None and self._i >= self._limit

    def close(self) -> None:
        # Nothing is spawned, so nothing is destroyed. The drone is left where
        # the app put it; landing it is the app's call.
        if self._record_fh is not None:
            self._record_fh.close()
            self._record_fh = None
        self.drone = None
        self._world = None
        self._carla_client = None

    def metadata(self) -> Dict[str, Any]:
        return {
            "kind": "carla_air",
            "camera": self._cam.name,
            "width": self._cam.width,
            "height": self._cam.height,
            "fov": self._cam.fov,
            "map": self.map_name or self._expected_map,
            "vehicle": self._vehicle,
        }

    def _check_size(self, image) -> None:
        """Warn once when the camera's size differs from what the config states.

        The size is the simulator's to set (settings.json); a mismatch means the
        config describes a different camera than the one being read, which is
        worth knowing but not worth failing a run over.
        """
        h, w = image.shape[:2]
        if self._warned_size or (w, h) == (self._cam.width, self._cam.height):
            return
        self._warned_size = True
        self._log(
            "[carla_air] WARNING: camera {} gives {}x{}, config says {}x{}; the config "
            "does not set the size, the simulator's settings.json does".format(
                self._cam.name, w, h, self._cam.width, self._cam.height
            )
        )

    # --- Drone helpers for apps ----------------------------------------------
    def pose(self) -> Dict[str, float]:
        """The drone's pose: NED position in metres and Euler angles in degrees."""
        import math

        p = self.drone.simGetVehiclePose(vehicle_name=self._vehicle)
        pitch, roll, yaw = self._airsim.to_eularian_angles(p.orientation)
        return {
            "x": float(p.position.x_val),
            "y": float(p.position.y_val),
            "z": float(p.position.z_val),
            "pitch_deg": math.degrees(pitch),
            "roll_deg": math.degrees(roll),
            "yaw_deg": math.degrees(yaw),
        }

    def set_camera_pitch(self, pitch_deg: float) -> None:
        """Point the configured camera to ``pitch_deg`` (see the sign note in the schema)."""
        import math

        a = self._airsim
        pose = a.Pose(a.Vector3r(0, 0, 0), a.to_quaternion(math.radians(pitch_deg), 0, 0))
        self.drone.simSetCameraPose(self._cam.name, pose, vehicle_name=self._vehicle)
        self._log("[carla_air] camera {} pitch set to {}".format(self._cam.name, pitch_deg))

    @property
    def world(self):
        """The CARLA world (read it for ground truth, spawn walkers), or None.

        None when ``connect_world`` is off. CARLA's world coordinates are not
        AirSim's NED frame: positions from the two APIs must be converted
        before they are compared.
        """
        return self._world

    def set_camera_fov(self, fov_deg: float) -> None:
        """Change the configured camera's field of view (a zoom)."""
        self.drone.simSetCameraFov(self._cam.name, float(fov_deg), vehicle_name=self._vehicle)

    def reset_to_start(self) -> None:
        """Take control, teleport the drone to ``source.start`` and hold it there.

        A drone left to itself in CARLA-Air has been seen airborne with no
        controller holding it, drifting at about 10 m/s, so a run that reads
        wherever the drone happens to be starts somewhere new each time. This
        puts it at the configured pose, starts a hover so the flight controller
        holds it, waits ``settle_s`` and logs how fast it is still moving.
        """
        import math

        a, st, v = self._airsim, self._start, self._vehicle
        self.drone.enableApiControl(True, vehicle_name=v)
        self.drone.armDisarm(True, vehicle_name=v)
        pose = a.Pose(a.Vector3r(st.x, st.y, st.z), a.to_quaternion(0, 0, math.radians(st.yaw_deg)))
        self.drone.simSetVehiclePose(pose, True, vehicle_name=v)
        self.drone.hoverAsync(vehicle_name=v).join()
        if st.settle_s > 0:
            time.sleep(st.settle_s)
        vel = self.drone.getMultirotorState(vehicle_name=v).kinematics_estimated.linear_velocity
        speed = math.sqrt(vel.x_val**2 + vel.y_val**2 + vel.z_val**2)
        p = self.pose()
        self._log(
            "[carla_air] drone reset to ({:.1f}, {:.1f}, {:.1f}); now at ({:.1f}, {:.1f}, "
            "{:.1f}), speed {:.2f} m/s".format(st.x, st.y, st.z, p["x"], p["y"], p["z"], speed)
        )
        if speed > 0.5:
            self._log(
                "[carla_air] WARNING: the drone is still moving at {:.2f} m/s after "
                "{:.1f}s of hover".format(speed, st.settle_s)
            )

    def take_off(self) -> None:
        """Take API control, arm and take off. Blocks until AirSim reports done."""
        self.drone.enableApiControl(True, vehicle_name=self._vehicle)
        self.drone.armDisarm(True, vehicle_name=self._vehicle)
        self.drone.takeoffAsync(vehicle_name=self._vehicle).join()

    def fly_to(self, x: float, y: float, z: float, speed: float, wait: bool = True):
        """Fly to an NED position (z negative is up). Returns the AirSim future.

        With ``wait`` False the call returns at once and the drone keeps moving
        while frames are pulled, which is what a client loop that must not stall
        wants; ``.join()`` the returned future to wait later.
        """
        fut = self.drone.moveToPositionAsync(x, y, z, speed, vehicle_name=self._vehicle)
        if wait:
            fut.join()
        return fut

    def hover(self) -> None:
        """Stop and hold position."""
        self.drone.hoverAsync(vehicle_name=self._vehicle).join()
