"""Shared feature code for the touch model (2026-12-16).

Used by train_touch_model.py and - later - by touch_model_runner.py, so the
model sees exactly the same kind of input in training and in live use.

Input = the GUI recorder's CSV rows (logs/touch_*.csv, one row per GUI
reading, ~4 per second). The model looks at one motor at a time, over a
window of the last WINDOW frames, and says what is happening to THAT motor:
NONE / TAP / HOLD / SWING.
"""

import glob
import os

import numpy as np
import pandas as pd

LABELS = ["NONE", "TAP", "HOLD", "SWING"]
LABEL_INDEX = {name: i for i, name in enumerate(LABELS)}
WINDOW = 10            # frames per window (~2.4 s at the GUI's ~240 ms per reading)

# Per frame, for the motor itself and for each neighbour (motor below / above):
PER_MOTOR = [
    "load",            # load %, as read
    "peak",            # firmware peak-hold load % since the previous reading
    "load_rel",        # load minus this motor's median load in the window (removes gravity / pose)
    "peak_rel",        # peak minus the same median
    "over_frac",       # share of firmware samples at/over the touch threshold
    "dev",             # angle - goal (deg): how far it is pushed away
    "dangle",          # angle change since the previous frame (deg)
    "on",              # 1 = torque on (0 = limp / off)
]
GLOBAL = ["anim", "drag", "motor_pos"]   # animation playing, slider dragged, position in the chain (0 = base, 1 = tip)
FEATURES = (
    [f"self_{f}" for f in PER_MOTOR]
    + [f"below_{f}" for f in PER_MOTOR]
    + [f"above_{f}" for f in PER_MOTOR]
    + GLOBAL
)
N_FEATURES = len(FEATURES)


def motor_ids(df):
    """Motor IDs in chain order, from the column names (m2_load ... m12_load)."""
    ids = sorted(int(c[1:-5]) for c in df.columns if c.startswith("m") and c.endswith("_load"))
    return [m for m in ids if f"m{m}_fitted" not in df.columns or df[f"m{m}_fitted"].max() > 0]


def load_recordings(patterns):
    """Read every CSV matching the patterns. Each file is one session."""
    paths = []
    for p in patterns:
        paths += sorted(glob.glob(p))
    sessions = []
    for path in paths:
        df = pd.read_csv(path)
        if "label" not in df.columns:
            continue
        if "label_motor" not in df.columns:      # recordings from before the motor selector
            df["label_motor"] = -1
        df["session"] = os.path.basename(path)
        sessions.append(df)
    return sessions


def per_motor_arrays(df, ids):
    """(frames, motors, len(PER_MOTOR)) array of the raw per-motor values."""
    n, m = len(df), len(ids)
    out = np.zeros((n, m, len(PER_MOTOR)), dtype=np.float32)
    for j, mid in enumerate(ids):
        p = f"m{mid}_"
        load = df[p + "load"].to_numpy(np.float32)
        peak = df[p + "peak"].to_numpy(np.float32) if p + "peak" in df else load
        over = df[p + "over"].to_numpy(np.float32) if p + "over" in df else np.zeros(n, np.float32)
        smp = df[p + "samples"].to_numpy(np.float32) if p + "samples" in df else np.zeros(n, np.float32)
        angle = df[p + "angle"].to_numpy(np.float32)
        goal = df[p + "goal"].to_numpy(np.float32)
        on = df[p + "on"].to_numpy(np.float32)
        over_frac = np.where(smp > 0, np.clip(over, 0, None) / np.maximum(smp, 1), 0)
        dangle = np.concatenate([[0], np.diff(angle)])
        out[:, j, 0] = load
        out[:, j, 1] = peak
        out[:, j, 4] = over_frac
        out[:, j, 5] = angle - goal
        out[:, j, 6] = dangle
        out[:, j, 7] = on
    return out


def window_features(raw, anim, drag, end, j):
    """Features for motor j over the window ending at frame `end` (inclusive).
    raw: per_motor_arrays(); returns (WINDOW, N_FEATURES)."""
    m = raw.shape[1]
    w = raw[end - WINDOW + 1:end + 1].copy()            # (WINDOW, motors, PER_MOTOR)
    med = np.median(w[:, :, 0], axis=0)                 # each motor's typical load in this window
    w[:, :, 2] = w[:, :, 0] - med
    w[:, :, 3] = w[:, :, 1] - med
    zeros = np.zeros((WINDOW, len(PER_MOTOR)), np.float32)
    below = w[:, j - 1] if j > 0 else zeros
    above = w[:, j + 1] if j < m - 1 else zeros
    g = np.stack([anim[end - WINDOW + 1:end + 1], drag[end - WINDOW + 1:end + 1],
                  np.full(WINDOW, j / max(1, m - 1), np.float32)], axis=1)
    return np.concatenate([w[:, j], below, above, g], axis=1).astype(np.float32)


def build_windows(df):
    """All (window, motor) samples of one session.
    Returns X (samples, WINDOW, N_FEATURES), y (samples,), info (list of dicts).

    Target for motor j = the most common per-frame label of THAT motor in the
    window, where a frame's label counts for motor j only if the trial was on
    motor j (label_motor) - other motors are NONE in those frames.
    Left out: windows with get-ready rows ("-"), Manipulation-mode rows, or a
    trial on ANY motor (label_motor -1 with a label - motor unknown).
    """
    ids = motor_ids(df)
    raw = per_motor_arrays(df, ids)
    labels = df["label"].astype(str).to_numpy()
    lmotor = df["label_motor"].fillna(-1).astype(int).to_numpy()
    manip = df["manip"].to_numpy() if "manip" in df else np.zeros(len(df))
    anim = df["anim"].to_numpy(np.float32) if "anim" in df else np.zeros(len(df), np.float32)
    drag = df["drag"].to_numpy(np.float32) if "drag" in df else np.zeros(len(df), np.float32)

    X, y, info = [], [], []
    for end in range(WINDOW - 1, len(df)):
        lo = end - WINDOW + 1
        lab = labels[lo:end + 1]
        if (lab == "-").any() or manip[lo:end + 1].any():
            continue
        if ((lab != "NONE") & (lmotor[lo:end + 1] < 0)).any():
            continue                                    # trial on ANY motor: can't assign it
        for j, mid in enumerate(ids):
            per = np.where((lab != "NONE") & (lmotor[lo:end + 1] == mid), lab, "NONE")
            vals, counts = np.unique(per, return_counts=True)
            target = vals[np.argmax(counts)]
            if target not in LABEL_INDEX:
                continue
            X.append(window_features(raw, anim, drag, end, j))
            y.append(LABEL_INDEX[target])
            info.append({"session": df["session"].iloc[0], "end": end, "motor": mid})
    if not X:
        return np.zeros((0, WINDOW, N_FEATURES), np.float32), np.zeros(0, np.int64), []
    return np.stack(X), np.array(y, np.int64), info
