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

Replace `classify()` with your model. It gets the last WINDOW frames (10
frames, ~2.4 s at the GUI's ~240 ms per reading) - the same window length the
training uses (WINDOW in touch_features.py), so training and live use see the
same kind of input.

Run:  python ml/touch_model_runner.py
"""

import json
import os
import socket
import sys
import time
from collections import deque

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from touch_features import WINDOW  # noqa: E402  - frames per window, shared with training (10 = ~2.4 s)

FRAMES_IN = ("127.0.0.1", 50555)   # = "model_port_out" in the GUI
ANSWERS_OUT = ("127.0.0.1", 50556)  # = "model_port_in" in the GUI
STATES = ("NONE", "TAP", "HOLD", "SWING")


def classify(window):
    """window: list of frames (dicts), oldest first - the last WINDOW frames
    (fewer right after starting).

    Returns (per-motor states, arm state, arm motor id or -1).
    PLACEHOLDER - a simple peak-load threshold, just to show the interface
    working. Put your trained model here (e.g. features from the window ->
    sklearn / PyTorch -> one state per motor).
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
    arm, arm_motor = "NONE", -1
    for wanted in ("SWING", "HOLD", "TAP"):
        for m, s in zip(latest["motors"], states):
            if s == wanted:
                arm, arm_motor = s, m["id"]
                break
        if arm != "NONE":
            break
    return states, arm, arm_motor


def main():
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(FRAMES_IN)
    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    window = deque(maxlen=WINDOW)   # the last WINDOW frames; older ones drop out by themselves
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
