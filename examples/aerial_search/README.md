# Aerial search example (CARLA-Air drone)

A drone in [CARLA-Air](https://github.com/louiszengCN/CarlaAir) streams its
camera to a ground detector over an emulated link. It is the first app over
`source.kind: carla_air` and the starting point for language-guided aerial
search, where the server grows into matching candidates against a description
and the client into flying the drone in response.

- The **client** pulls frames from the drone's AirSim camera, JPEG-encodes each
  with Pillow and sends it.
- The **server** runs a detector (`stub`: size and brightness, no model; `yolo`:
  person boxes) and replies to every frame. With `detector_on: drone` the drone
  runs it instead and sends only the result, which is the onboard-small-model
  vs remote-big-model comparison as one switch (`drone_detect_s` in the CSV).
- The client logs each reply with its round trip, payload size, grab time and
  the drone's pose, and saves the first frame it sent as `first_frame.jpg`.

The app is built on the reference example's client and server
([`app.py`](app.py), `--app-module examples.aerial_search.app`), so latency is
measured the same way. Before the first frame the source teleports the drone
to `source.start` (40 m above AirSim's origin) and holds it in a hover, so
every run starts from the same place; nothing else moves it.

## Configs

| Config | Source | Detector | Notes |
|---|---|---|---|
| [`smoke.yaml`](smoke.yaml) | `carla_air`, 20 frames at 2 fps | stub | Needs a running CARLA-Air. 50 ms constant delay each way. |
| [`record.yaml`](record.yaml) | `carla_air`, lockstep, saved to `recordings/aerial_smoke` | stub | Render once: frames and poses saved losslessly. |
| [`replay.yaml`](replay.yaml) | the recording, no simulator | stub | Replay many: change the link or detector and rerun. |
| [`quick.yaml`](quick.yaml) | `synthetic`, 8 frames | stub | No simulator. Used by tests and CI. |

## Run

Start CARLA-Air with its own script first; CADET attaches to it.

```bash
cadet validate examples/aerial_search/smoke.yaml --app-module examples.aerial_search.app
cadet run examples/aerial_search/smoke.yaml --app-module examples.aerial_search.app
```

The client needs Python 3.10, `airsim`, CARLA-Air's `carla` package and Pillow
(see the [how-to](../../docs/source/howto/carla-air-source.rst) for the
environment). If CARLA's client library will not load, add
`--set source.carla_air.connect_world=false` to read from AirSim only.

Outputs land in `outputs/aerial_smoke/aerial_search/<run_id>/`: the per-frame
CSV (`*_latency_location_log.csv`), the link report, `first_frame.jpg` and the
role logs. Open `first_frame.jpg` before trusting a run: in CARLA-Air the
camera pitch sign has been seen reversed.

## Next steps

- `detector: yolo` with `models.model` set to person-capable weights, on the
  ground and on the drone (`detector_on`), with a different model on each.
- Fly a pattern from `translate_action` (`ctx.source.take_off()`,
  `ctx.source.fly_to(...)`) and replay the same flight across link settings.
- Swap the `delay` link for `netem` or `netwaggle` to put the drone's uplink
  on a packet-level or Wi-Fi model.
