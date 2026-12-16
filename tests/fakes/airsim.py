"""A stand-in for the ``airsim`` client library, for end-to-end runs with no simulator.

Put this directory on ``PYTHONPATH`` and ``import airsim`` gets this module: a
``MultirotorClient`` that answers ``simGetImages`` with a small gradient image
and ``simGetVehiclePose`` with a fixed hover pose 30 m up. Used by
tests/e2e/test_carla_air_e2e.py to run the aerial search example through the
orchestrator with ``source.kind: carla_air``. It is not a simulator: the only
motion it models is the start-pose teleport, and every other flight call
raises so a test notices if one is made.
"""

from types import SimpleNamespace

ImageType = SimpleNamespace(Scene=0)

_W, _H = 64, 48


def ImageRequest(camera_name, image_type, pixels_as_float=False, compress=True):
    return SimpleNamespace(camera_name=camera_name, image_type=image_type)


def Vector3r(x, y, z):
    return SimpleNamespace(x_val=x, y_val=y, z_val=z)


def to_quaternion(pitch, roll, yaw):
    return (pitch, roll, yaw)


def Pose(position, orientation):
    return SimpleNamespace(position=position, orientation=orientation)


class _Done:
    def join(self):
        pass


def to_eularian_angles(q):
    return (0.0, 0.0, 0.0)


class MultirotorClient:
    def __init__(self, ip="", port=41451, timeout_value=3600):
        self.address = (ip, port)

    def confirmConnection(self):
        pass

    def simGetImages(self, requests, vehicle_name=""):
        row = bytes(range(_W)) * 3
        data = b"".join(row for _ in range(_H))  # 3 channels, interleaved enough
        return [SimpleNamespace(height=_H, width=_W, image_data_uint8=data, time_stamp=1)]

    def simGetVehiclePose(self, vehicle_name=""):
        return SimpleNamespace(position=self._pos, orientation=None)

    # Only what reset_to_start needs: control, a teleport, a hover.
    _pos = SimpleNamespace(x_val=0.0, y_val=0.0, z_val=-30.0)

    def enableApiControl(self, on, vehicle_name=""):
        pass

    def armDisarm(self, on, vehicle_name=""):
        pass

    def simSetVehiclePose(self, pose, ignore_collision, vehicle_name=""):
        self._pos = pose.position

    def hoverAsync(self, vehicle_name=""):
        return _Done()

    def getMultirotorState(self, vehicle_name=""):
        vel = SimpleNamespace(x_val=0.0, y_val=0.0, z_val=0.0)
        return SimpleNamespace(kinematics_estimated=SimpleNamespace(linear_velocity=vel))

    def __getattr__(self, name):
        raise AssertionError("fake airsim: {} called; this source must not fly".format(name))
