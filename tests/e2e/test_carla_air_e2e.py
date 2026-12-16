"""The aerial search example through the orchestrator, with ``source.kind: carla_air``.

The airsim library is replaced by tests/fakes/airsim.py (put on PYTHONPATH for
the role subprocesses) and the CARLA world connection is switched off, so this
runs anywhere. It proves the wiring a live run depends on - schema, gate opt-in,
source factory, client loop, app, link report and CSV - and not that a live
CARLA-Air answers the way the fake does.
"""

import csv
import os
import socket

from cadet.orchestrator import Orchestrator

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CONFIG = os.path.join(REPO, "examples", "aerial_search", "smoke.yaml")
FAKES = os.path.join(REPO, "tests", "fakes")
APP = "examples.aerial_search.app"


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def test_smoke_config_runs_over_a_fake_airsim(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "PYTHONPATH", os.pathsep.join([FAKES, REPO, os.environ.get("PYTHONPATH", "")])
    )
    os.chdir(REPO)
    sets = [
        "outputs.root={}".format(tmp_path / "out"),
        "nodes[1].port={}".format(_free_port()),
        "source.carla_air.connect_world=false",
        "source.limit=4",
        "source.fps=0",
        "source.camera.width=64",
        "source.camera.height=48",
    ]
    res = Orchestrator(log=lambda m: None).run_one(CONFIG, sets, 0, 0, [APP], [])
    assert res.ok, res.detail
    (log,) = [f for f in os.listdir(res.out_dir) if f.endswith("latency_location_log.csv")]
    rows = list(csv.DictReader(open(os.path.join(res.out_dir, log))))
    assert len(rows) == 4
    # The config's start pose: teleported to 40 m up before the first frame.
    assert all(r["z"] == "-40.0" for r in rows)
    # 50 ms each way on a delay link: no round trip can be shorter than 100 ms.
    assert min(float(r["latency_s"]) for r in rows) >= 0.1
    assert os.path.exists(os.path.join(res.out_dir, "first_frame.jpg"))


def test_record_then_replay_through_the_orchestrator(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "PYTHONPATH", os.pathsep.join([FAKES, REPO, os.environ.get("PYTHONPATH", "")])
    )
    os.chdir(REPO)
    rec = str(tmp_path / "rec")
    base = ["outputs.root={}".format(tmp_path / "out"), "source.carla_air.connect_world=false"]
    record = os.path.join(REPO, "examples", "aerial_search", "record.yaml")
    replay = os.path.join(REPO, "examples", "aerial_search", "replay.yaml")
    orch = Orchestrator(log=lambda m: None)
    sets = base + [
        "nodes[1].port={}".format(_free_port()),
        "source.record_dir={}".format(rec),
        "source.lockstep=false",  # the fake airsim has no pause
        "source.limit=3",
        "source.fps=0",
    ]
    res = orch.run_one(record, sets, 0, 0, [APP], [])
    assert res.ok, res.detail
    assert len(os.listdir(rec)) == 4  # three frames and frames.jsonl
    sets = base + ["nodes[1].port={}".format(_free_port()), "source.replay_dir={}".format(rec)]
    res = orch.run_one(replay, sets, 0, 0, [APP], [])
    assert res.ok, res.detail
    (log,) = [f for f in os.listdir(res.out_dir) if f.endswith("latency_location_log.csv")]
    rows = list(csv.DictReader(open(os.path.join(res.out_dir, log))))
    assert len(rows) == 3 and all(r["z"] == "-40.0" for r in rows)
