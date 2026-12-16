"""Touch model runner for the Lineform GUI (2026-11-29; renamed 2026-12-16 from
touch_model_server.py). A small Python program on the SAME computer as the GUI -
not a remote server; the two talk through local UDP ports (127.0.0.1).

The GUI (TouchML.pde, "touch_classifier": "model" in local_config.json) sends
every frame as one JSON line to UDP 127.0.0.1:50555 and reads the answer on
UDP 127.0.0.1:50556. If this program isn't running, the GUI uses its own rules.

Frame (from the GUI):
    {"t": 123456, "manip": false, "anim": false, "drag": false, "has_peak": true,
     "motors": [{"id": 2, "fitted": true, "angle": 181.2, "goal": 180.0,
                 "load": 6.3, "peak": 14.8, "over": 2, "samples": 4,
                 "torque": 100, "on": true}, ...]}          # chain order, base first
Answer (to the GUI):
    {"t": 123456, "arm": "HOLD", "arm_motor": 5,
     "motors": ["NONE", "NONE", "HOLD", ...]}            # NONE / TAP / HOLD / SWING

Which model: set MODEL_PATH below - the trained PyTorch model (.pt, made by
train_touch_model.py), as a path RELATIVE to this file's folder (ml/), e.g.
"model_files/sample_model.pt". --model overrides it for one run. With
MODEL_PATH = None (or --model none) it uses a simple placeholder rule instead.

The model gets the last WINDOW frames (10 frames, ~2.4 s at the GUI's ~240 ms
per reading) - the window length it was trained with - and the frames are turned
into features by touch_features.py, the same code the training uses.

Run:  python ml/touch_model_runner.py                                   # the model in MODEL_PATH
      python ml/touch_model_runner.py --model model_files/touch_v2.pt   # another one, this run only
      python ml/touch_model_runner.py --model none                      # placeholder rule only
"""

import argparse
import json
import os
import socket
import sys
import time
from collections import deque

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import touch_features as tf  # noqa: E402  - feature code + window length, shared with training

# >>> Which trained model to use: path relative to this file's folder (ml/).
#     None = no model, use the placeholder rule.
MODEL_PATH = "model_files/sample_model.pt"

WINDOW = tf.WINDOW            # frames per window (10 = ~2.4 s); replaced by the loaded model's own value

FRAMES_IN = ("127.0.0.1", 50555)   # = "model_port_out" in the GUI
ANSWERS_OUT = ("127.0.0.1", 50556)  # = "model_port_in" in the GUI
STATES = ("NONE", "TAP", "HOLD", "SWING")


def arm_state(latest, states, scores=None):
    """Whole-arm state: SWING, else HOLD, else TAP (the most certain motor)."""
    for wanted in ("SWING", "HOLD", "TAP"):
        cand = [i for i, s in enumerate(states) if s == wanted]
        if cand:
            best = max(cand, key=lambda i: scores[i] if scores is not None else 0)
            return wanted, latest["motors"][best]["id"]
    return "NONE", -1


def classify_placeholder(window):
    """window: list of frames (dicts), oldest first - the last WINDOW frames
    (fewer right after starting).

    Returns (per-motor states, arm state, arm motor id or -1).
    PLACEHOLDER - a simple peak-load threshold, used when no trained model is
    loaded.
    """
    latest = window[-1]
    states = []
    for i, m in enumerate(latest["motors"]):
        if not m["fitted"] or not m["on"] or latest["manip"] or latest["anim"] or latest["drag"]:
            states.append("NONE")
            continue
        recent = [f["motors"][i]["peak"] for f in window if len(f["motors"]) > i]
        over = [p >= 10 for p in recent]
        if over[-1] and all(over[-4:]) and len(over) >= 4:   # ~1 s over the threshold
            states.append("HOLD")
        elif any(over[-3:]) and not over[-1]:
            states.append("TAP")
        else:
            states.append("NONE")
    arm, arm_motor = arm_state(latest, states)
    return states, arm, arm_motor


# ---------------------------------------------------------------- trained model
class TrainedModel:
    """A model from ml/model_files/<name>.pt (see train_touch_model.py)."""

    def __init__(self, path):
        import numpy as np
        import torch
        from train_touch_model import TouchNet
        ck = torch.load(path, map_location="cpu", weights_only=False)
        self.np, self.torch = np, torch
        name = os.path.splitext(os.path.basename(path))[0]
        self.name = name
        self.labels = ck["labels"]
        self.window = ck["window"]
        self.mean = np.array(ck["mean"], dtype=np.float32)
        self.std = np.array(ck["std"], dtype=np.float32)
        self.net = TouchNet(ck["n_features"], hidden=ck["hidden"], n_classes=len(self.labels))
        self.net.load_state_dict(ck["state_dict"])
        self.net.eval()
        if ck["n_features"] != tf.N_FEATURES:
            raise ValueError(f"{name} was trained with {ck['n_features']} features, touch_features.py now makes "
                             f"{tf.N_FEATURES} - retrain it")
        tf.WINDOW = self.window        # build windows exactly as long as the model was trained with

    def frames_to_table(self, window):
        """The GUI's JSON frames -> a table with the recorder's column names."""
        import pandas as pd
        rows = []
        for f in window:
            r = {"manip": int(f["manip"]), "anim": int(f["anim"]), "drag": int(f["drag"])}
            for m in f["motors"]:
                p = f"m{m['id']}_"
                r[p + "fitted"] = int(m["fitted"])
                for k in ("angle", "goal", "load", "peak", "over", "samples", "torque"):
                    r[p + k] = m[k]
                r[p + "on"] = int(m["on"])
            rows.append(r)
        return pd.DataFrame(rows)

    def classify(self, window):
        latest = window[-1]
        n = len(latest["motors"])
        if len(window) < self.window or latest["manip"]:
            return ["NONE"] * n, "NONE", -1          # window not full yet / Manipulation mode (not trained on)
        df = self.frames_to_table(window)
        ids = tf.motor_ids(df)
        raw = tf.per_motor_arrays(df, ids)
        anim = df["anim"].to_numpy(self.np.float32)
        drag = df["drag"].to_numpy(self.np.float32)
        end = len(df) - 1
        X = self.np.stack([tf.window_features(raw, anim, drag, end, j) for j in range(len(ids))])
        X = ((X - self.mean) / self.std).astype(self.np.float32)
        with self.torch.no_grad():
            prob = self.torch.softmax(self.net(self.torch.from_numpy(X)), dim=1).numpy()
        by_id = {mid: k for k, mid in enumerate(ids)}
        states, scores = [], []
        for m in latest["motors"]:
            k = by_id.get(m["id"])
            if k is None or not m["fitted"]:
                states.append("NONE"); scores.append(0.0)
                continue
            c = int(prob[k].argmax())
            states.append(self.labels[c]); scores.append(float(prob[k, c]))
        arm, arm_motor = arm_state(latest, states, scores)
        return states, arm, arm_motor


def model_file(arg):
    """The model file to load: --model if given, else MODEL_PATH. Relative paths
    are taken from this file's folder (ml/). None = placeholder rule."""
    rel = arg if arg is not None else MODEL_PATH
    if rel is None or str(rel).lower() == "none":
        return None
    return rel if os.path.isabs(rel) else os.path.normpath(os.path.join(HERE, rel))


def main():
    global WINDOW
    ap = argparse.ArgumentParser(description="Touch model runner (local) for the Lineform GUI")
    ap.add_argument("--model", default=None,
                    help="model file for this run, relative to ml/ (default: MODEL_PATH in this file; 'none' = placeholder rule)")
    args = ap.parse_args()

    classify = classify_placeholder
    path = model_file(args.model)
    if path:
        try:
            model = TrainedModel(path)
            classify = model.classify
            WINDOW = model.window
            print(f"Model: {os.path.relpath(path, HERE)}")
        except Exception as e:
            print(f"Could not load model '{os.path.relpath(path, HERE)}': {e}\nUsing the placeholder rule instead.")
    else:
        print("No model selected (MODEL_PATH = None or --model none): using the placeholder rule.")

    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(FRAMES_IN)
    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    # the last WINDOW frames, plus one: the first frame's angle change needs the
    # frame before it (as in training). Older frames drop out by themselves.
    window = deque(maxlen=WINDOW + 1)
    print(f"Touch model runner: frames on UDP {FRAMES_IN[1]}, answers to UDP {ANSWERS_OUT[1]}, "
          f"window {WINDOW} frames (~{WINDOW * 0.24:.1f} s)")
    while True:
        data, _ = rx.recvfrom(65536)
        try:
            frame = json.loads(data.decode("utf-8"))
        except ValueError:
            continue
        frame["_rx"] = time.time()
        window.append(frame)
        states, arm, arm_motor = classify(list(window))
        answer = {"t": frame["t"], "arm": arm, "arm_motor": arm_motor, "motors": states}
        tx.sendto(json.dumps(answer).encode("utf-8"), ANSWERS_OUT)


if __name__ == "__main__":
    main()
