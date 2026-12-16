"""Aerial search app: a drone camera in CARLA-Air, streamed to a detector.

What this is for:
    The first CADET app over ``source.kind: carla_air``. The client pulls frames
    from the drone's AirSim camera, JPEG-encodes each one and sends it with the
    drone's pose; the server runs a detector and replies to every frame; the
    client logs each reply with its round trip, its payload size and where the
    drone was. It is the starting point for language-guided aerial search: the
    server side grows into candidate matching, and ``translate_action`` into
    flying the drone in response to what came back.

What it contains:
    - :class:`AerialSearchParams`: ``detector`` (``stub`` for tests and smoke
      runs, ``yolo`` for a person count), ``detector_on`` (``ground``: send
      frames; ``drone``: detect on the drone and send only results),
      ``jpeg_quality`` (0 sends raw pixels) and ``save_first_frame``.
    - :class:`AerialServerApp`: decodes a frame, runs the detector, replies.
    - :class:`AerialClientApp`: encodes and sends frames, logs replies with pose.
    - :class:`AerialSearchApp`: the plugin (``--app-module examples.aerial_search.app``).

How it fits into CADET:
    Built on the reference example's client and server: the reply bookkeeping,
    drain window and link report are the same, so per-frame latency is measured
    the same way. JPEG encoding uses Pillow rather than OpenCV because the
    CARLA-Air client runs in an Ubuntu 22.04 container where OpenCV's X11
    libraries are absent and its import fails.

    The app runs over any source. With ``carla_air`` each frame carries the
    drone pose; over ``synthetic`` or ``replay`` the pose columns are empty, which
    is what the unit tests use.

How to configure it:
    ``app.params`` (see :class:`AerialSearchParams`); for ``detector: yolo``,
    ``models.model`` names the weights the model registry resolves.
"""

import csv
import io
import os
import time
from typing import List, Optional

from pydantic import BaseModel, ConfigDict
from typing_extensions import Literal

from cadet.core.apps import register_app
from cadet.core.codec import decode as wire_decode
from cadet.core.codec import encode as wire_encode
from cadet.core.model_registry import ModelRegistry, device_for_models, torch_device_for
from examples.reference.app import RefClientApp, ReferenceApp, RefServerApp

# Pose fields a carla_air frame carries, logged per reply: the drone's, then the
# camera's as stamped on the image (the one that matches the pixels).
POSE_FIELDS = (
    "x",
    "y",
    "z",
    "pitch_deg",
    "roll_deg",
    "yaw_deg",
    "cam_x",
    "cam_y",
    "cam_z",
    "cam_pitch_deg",
    "cam_yaw_deg",
)
# COCO class index of "person", which is what the search looks for.
_PERSON_CLASS = 0


class AerialSearchParams(BaseModel):
    """Parameters of the aerial search app (``app.params``)."""

    model_config = ConfigDict(extra="forbid")
    plugin: Literal["aerial_search"] = "aerial_search"
    detector: Literal["stub", "yolo"] = "stub"
    # Where the detector runs. ground: the drone sends the frame and the server
    # detects. drone: the drone detects and sends only the result, so the link
    # carries a few hundred bytes instead of a frame; the server records it.
    # This is the onboard-small-model vs remote-big-model axis, as one switch.
    detector_on: Literal["ground", "drone"] = "ground"
    # JPEG quality of the frame on the wire; 0 sends the raw RGB array.
    jpeg_quality: int = 85
    # Write the first frame the client sends next to its CSV, to check by eye
    # where the camera points before trusting a run.
    save_first_frame: bool = True
    conf_threshold: float = 0.25


def encode_jpeg(image, quality: int) -> bytes:
    """Encode an RGB uint8 array as JPEG bytes with Pillow."""
    from PIL import Image

    buf = io.BytesIO()
    Image.fromarray(image).save(buf, format="JPEG", quality=int(quality))
    return buf.getvalue()


def decode_jpeg(data: bytes):
    """Decode JPEG bytes to an RGB uint8 array with Pillow."""
    import numpy as np
    from PIL import Image

    return np.asarray(Image.open(io.BytesIO(data)).convert("RGB"))


class _StubDetector:
    """No model: reports the frame's size and mean brightness."""

    def predict(self, image):
        return {"shape": list(image.shape), "brightness": round(float(image.mean()), 3)}


class _YoloPersonDetector:
    """YOLO, keeping person boxes only."""

    def __init__(self, path, device, conf):
        from ultralytics import YOLO

        self._m = YOLO(path)
        self._device = device
        self._conf = conf

    def predict(self, image):
        det = self._m.predict(
            image, verbose=False, device=self._device, conf=self._conf, classes=[_PERSON_CLASS]
        )[0]
        boxes = [[round(float(v), 1) for v in b] for b in det.boxes.xyxy.tolist()]
        return {"persons": len(boxes), "boxes": boxes}


def build_detector(config, params, search_dirs, log):
    """The detector ``params.detector`` names, on this node's device."""
    if params.detector == "stub":
        log("aerial_search: stub detector")
        return _StubDetector()
    device = torch_device_for(config)
    registry = ModelRegistry.from_config(config.models, device_for_models(config))
    res = registry.resolve(config.models.model, search_dirs)
    if res.path is None:
        raise RuntimeError("model artifact not found: {}".format(res.artifact))
    log("aerial_search: yolo {} on {}".format(res.path, device))
    return _YoloPersonDetector(res.path, device, params.conf_threshold)


class AerialServerApp(RefServerApp):
    """Decodes each frame, runs the detector, replies to every frame."""

    def __init__(self, config, model_search_dirs: List[str], logger=None):
        self.cfg = config
        self.params = AerialSearchParams.model_validate(config.app.params)
        self.search_dirs = model_search_dirs
        self._log = logger or (lambda m: None)
        self._model = None

    def setup(self, ctx=None) -> None:
        if self.params.detector_on == "drone":
            self._log("[server] aerial_search: detector runs on the drone; recording results")
            return
        self._model = build_detector(
            self.cfg, self.params, self.search_dirs, lambda m: self._log("[server] " + m)
        )

    def warmup(self) -> None:
        if self._model is not None:
            super().warmup()

    def handle(self, payload: bytes, ctx=None) -> Optional[bytes]:
        msg = wire_decode(payload)
        t0 = time.time()
        if "result" in msg:  # detected on the drone; nothing to run here
            result = msg["result"]
        else:
            image = decode_jpeg(msg["jpeg"]) if "jpeg" in msg else msg["image"]
            result = self._model.predict(image)
        return wire_encode(
            {
                "frame_id": msg["frame_id"],
                "result": result,
                "server_processing_time": time.time() - t0,
            }
        )


class AerialClientApp(RefClientApp):
    """Sends drone frames with their pose, logs each reply with latency and pose."""

    def __init__(self, config, run_id: str, rep: int, csv_path: str, logger=None):
        super().__init__(config, run_id, rep, csv_path, logger=logger)
        self.params = AerialSearchParams.model_validate(config.app.params)
        self._frame_info = {}  # frame_id -> pose, grab time and payload size
        self._saved_first = False
        self._detector = None
        self._search_dirs = []

    def setup(self, ctx) -> None:
        super().setup(ctx)
        if self.params.detector_on == "drone":
            # The client role takes no --model-dir, so use the rest of the
            # server's search path: $CADET_MODEL_DIR, then the working directory.
            dirs = [d for d in os.environ.get("CADET_MODEL_DIR", "").split(os.pathsep) if d]
            self._detector = build_detector(
                self.cfg,
                self.params,
                dirs + [os.getcwd()],
                lambda m: self._log("[client] " + m),
            )

    def process_frame(self, frame, ctx) -> bytes:
        fid = self._fid
        self._fid += 1
        self._cur_fid = fid
        meta = frame.meta or {}
        msg = {"frame_id": fid}
        detect_s = None
        if self._detector is not None:
            t0 = time.time()
            msg["result"] = self._detector.predict(frame.image)
            detect_s = time.time() - t0
        elif self.params.jpeg_quality > 0:
            jpeg = encode_jpeg(frame.image, self.params.jpeg_quality)
            msg["jpeg"] = jpeg
            if self.params.save_first_frame and not self._saved_first:
                path = os.path.join(os.path.dirname(self.csv_path) or ".", "first_frame.jpg")
                with open(path, "wb") as fh:
                    fh.write(jpeg)
                self._saved_first = True
                self._log("[client] first frame saved to {}".format(path))
        else:
            msg["image"] = frame.image
        payload = wire_encode(msg)
        info = {k: meta.get(k) for k in POSE_FIELDS}
        info["grab_s"] = meta.get("grab_s")
        info["payload_bytes"] = len(payload)
        info["drone_detect_s"] = detect_s
        self._frame_info[fid] = info
        return payload

    def finish(self, ctx) -> None:
        fields = [
            "frame_id",
            "latency_s",
            "server_processing_time",
            "drone_detect_s",
            "payload_bytes",
            "grab_s",
        ]
        fields += list(POSE_FIELDS) + ["result"]
        with open(self.csv_path, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=fields)
            w.writeheader()
            for r in sorted(self._rows, key=lambda x: x["frame_id"]):
                row = dict(r)
                row.update(self._frame_info.get(r["frame_id"], {}))
                w.writerow({k: row.get(k) for k in fields})
        sent, got = len(self._sent), len(self._rows)
        self._log("[client] aerial_search replies={}/{} csv={}".format(got, sent, self.csv_path))


@register_app
class AerialSearchApp(ReferenceApp):
    """Drone-camera frames to a detector, one reply per frame."""

    name = "aerial_search"
    params_model = AerialSearchParams

    @staticmethod
    def build_server(config, model_search_dirs, logger=None) -> AerialServerApp:
        return AerialServerApp(config, model_search_dirs, logger=logger)

    @staticmethod
    def build_client(config, run_id, rep, csv_path, logger=None, node_name=None) -> AerialClientApp:
        return AerialClientApp(config, run_id, rep, csv_path, logger=logger)
