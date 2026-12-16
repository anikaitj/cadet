Use a drone camera in CARLA-Air
===============================

`CARLA-Air <https://github.com/louiszengCN/CarlaAir>`_ runs CARLA and AirSim's
multirotor stack in one Unreal process: CARLA's world API on port 2000 and
AirSim's drone API on port 41451. The ``carla_air`` source attaches to a
simulator that is already running and pulls frames from one of the drone's
AirSim cameras, each carrying the drone's pose at capture.

Config
------

.. literalinclude:: ../../snippets/carla-air-source.yaml
   :language: yaml

- Frames are RGB ``uint8`` arrays. ``frame.meta`` holds ``x``, ``y``, ``z``
  (AirSim NED metres, so ``z`` is negative above the origin), ``pitch_deg``,
  ``roll_deg``, ``yaw_deg`` (the drone, read just after the image),
  ``cam_x``/``cam_y``/``cam_z``/``cam_pitch_deg``/``cam_yaw_deg`` (the camera,
  stamped on the image itself, so the pose that matches the pixels on a moving
  drone), ``capture_time``, ``grab_s`` (how long the ``simGetImages`` call
  took) and ``sim_time_ns``.
- With ``start`` set, the source takes API control, teleports the drone to
  that NED pose, starts a hover and waits ``settle_s`` before the first frame,
  then logs the drone's speed and warns if it is still above 0.5 m/s. Use it:
  a CARLA-Air drone left alone has been seen airborne with no controller,
  drifting at about 10 m/s, kilometres from where it started. Without
  ``start`` the source never moves the drone. An app flies it from ``translate_action``
  through ``ctx.source``: ``take_off()``, ``fly_to(x, y, z, speed, wait=False)``,
  ``hover()``, ``set_camera_pitch(deg)``, ``set_camera_fov(deg)`` (zoom),
  ``pose()``, or the raw AirSim client as ``ctx.source.drone``. The CARLA world
  is ``ctx.source.world`` (None with ``connect_world: false``), for ground truth
  and spawning walkers. Its coordinates are CARLA's, not AirSim's NED frame.
- Several drones: one client node per drone, and ``carla_air.vehicles`` maps
  each node name to its AirSim vehicle.
- In CARLA-Air the camera pitch sign has been observed reversed from AirSim's
  documentation (``-90`` pointed at the sky). Check the first frame before
  trusting a value; the aerial search example saves it as ``first_frame.jpg``.

Client environment
------------------

CARLA-Air is CARLA 0.9.16 with AirSim 1.8.1. Its client library needs
Python 3.10 and glibc 2.34 or newer, which is not what the CADET image
(Python 3.8, for the CARLA 0.9.10 egg) provides. Run the client role from an
environment that has ``airsim``, CARLA-Air's ``carla`` package, Pillow and
CADET installed, for example a conda env mounted into an Ubuntu 22.04
container. The server role has no simulator dependency and runs anywhere.
OpenCV's wheel needs X11 libraries that a bare container lacks; the example
encodes with Pillow for that reason.

With ``connect_world: false`` the client needs only ``airsim`` (plain Python
over msgpack-rpc) and no CARLA library, so it can run on Python 3.8, for
example inside the NetWaggle image once ``airsim`` is installed there.

Repeatable runs, render once and replay many
--------------------------------------------

- ``lockstep: true`` pauses the simulator and advances it ``1/fps`` of
  simulated time per frame (AirSim ``simContinueForTime``), so the drone moves
  the same distance between frames however slow the client or the link is.
  The simulator is unpaused when the source closes.
- ``record_dir`` saves each frame losslessly (``NNNNNN.png``) with its
  metadata, one JSON line per frame in ``frames.jsonl``. The file is rewritten
  by each run.
- ``replay_dir`` reads that folder back instead of a simulator: same images,
  same drone and camera poses, nothing connected. Sweep links and models over
  one recorded flight this way. The flight helpers raise in this mode, and
  ``start``, ``lockstep`` and ``record_dir`` are refused with it.
- ``examples/aerial_search/record.yaml`` and ``replay.yaml`` are that pair.

Known limits
------------

- Lockstep is AirSim's pause. Whether it also freezes CARLA's own actors
  (walkers, traffic) inside CARLA-Air has not been checked.
- The AirSim RPC from the client to the simulator is a second connection
  next to the emulated link. Under ``netem`` or ``netwaggle`` the client's
  namespace must still reach the simulator's port, and that traffic is not
  meant to be shaped; this has not been run yet. ``replay_dir`` avoids the
  question, since a replaying client has no simulator connection.
- A *closed-loop* search, where the next view depends on the last answer,
  cannot be replayed from one recorded flight; it needs views rendered ahead
  of time over a grid of positions, which is not built.
- CARLA world coordinates (``ctx.source.world``) and AirSim's NED frame are
  not converted into each other.

Run the example
---------------

.. code-block:: bash

   # With CARLA-Air already running on this machine:
   cadet run examples/aerial_search/smoke.yaml --app-module examples.aerial_search.app

   # No simulator: the same app over generated frames.
   cadet run examples/aerial_search/quick.yaml --app-module examples.aerial_search.app

See ``examples/aerial_search/README.md`` for the outputs and the next steps.

Related
-------

- :doc:`../howto/synthetic-source` — generated frames, no hardware
- :doc:`../howto/replay-source` — a folder of images or a video
