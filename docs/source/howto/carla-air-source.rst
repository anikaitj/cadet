Use a drone camera in CARLA-Air
===============================

`CARLA-Air <https://github.com/louiszengCN/CarlaAir>`_ runs CARLA and AirSim's
multirotor stack in one Unreal process: CARLA's world API on port 2000 and
AirSim's drone API on port 41451. The ``carla_air`` source attaches to a
simulator that is already running and pulls frames from one of the drone's
AirSim cameras, each carrying the drone's pose at capture.

.. note::

   ``source.kind: carla_air`` is in the **experimental** tier: it is
   unit-tested against fakes of the ``airsim`` and ``carla`` libraries and has
   not yet been verified by a recorded run against a live simulator. Configs
   that use it set ``experiment.allow_experimental: true`` (or pass
   ``--allow-experimental``).

Config
------

.. literalinclude:: ../../snippets/carla-air-source.yaml
   :language: yaml

- Frames are RGB ``uint8`` arrays. ``frame.meta`` holds ``x``, ``y``, ``z``
  (AirSim NED metres, so ``z`` is negative above the origin), ``pitch_deg``,
  ``roll_deg``, ``yaw_deg``, ``capture_time``, ``grab_s`` (how long the
  ``simGetImages`` call took) and ``sim_time_ns``.
- The source never moves the drone. An app flies it from ``translate_action``
  through ``ctx.source``: ``take_off()``, ``fly_to(x, y, z, speed, wait=False)``,
  ``hover()``, ``set_camera_pitch(deg)``, ``pose()``, or the raw AirSim client
  as ``ctx.source.drone``.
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
