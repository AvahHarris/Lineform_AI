"""Shared feature code for the touch model (2026-12-16).

Used by train_touch_model.py and touch_model_runner.py, so the model sees
exactly the same kind of input in training and in live use.

Input = the GUI recorder's CSV rows (logs/touch_*.csv, one row per GUI
reading, ~4 per second). The model looks at one motor at a time, over a
window of the last WINDOW frames, and says what is happening to THAT motor:
NONE / TAP / HOLD / SWING. Every motor is judged on its own, so several
motors can be touched at the same time.

Labels per motor
  Newer recordings have one label column per motor (m<id>_label). Older ones
  only have the trial's label + label_motor; then that motor gets the label
  and all others NONE.
  "-" = get-ready phase, "?" = unknown (e.g. a trial on ANY motor): windows
  of a motor that contain either are left out of training.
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
# Per frame, the rest of the chain. A push on one link also loads the joints
# around it (both ends of this arm are free, so the chain resists on both
# sides), so whether a motor is the touched one depends on how its load
# compares with the motors on each side - the model learns that from data.
CHAIN = [
    "tipward_max_peak_rel",     # largest peak_rel of the motors between this one and the tip
    "baseward_max_peak_rel",    # largest peak_rel of the motors between this one and the base
    "tipward_max_dangle",       # largest |angle change| toward the tip
    "baseward_max_dangle",      # largest |angle change| toward the base
    "share_peak_rel",           # this motor's share of the whole chain's positive peak_rel
]
GLOBAL = ["anim", "drag", "motor_pos"]   # animation playing, slider dragged, position in the chain (0 = base, 1 = tip)
FEATURES = (
    [f"self_{f}" for f in PER_MOTOR]
    + [f"below_{f}" for f in PER_MOTOR]
    + [f"above_{f}" for f in PER_MOTOR]
    + CHAIN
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

    prel = w[:, :, 3]
    dang = np.abs(w[:, :, 6])
    zcol = np.zeros(WINDOW, np.float32)
    tip_p = prel[:, j + 1:].max(axis=1) if j < m - 1 else zcol
    base_p = prel[:, :j].max(axis=1) if j > 0 else zcol
    tip_d = dang[:, j + 1:].max(axis=1) if j < m - 1 else zcol
    base_d = dang[:, :j].max(axis=1) if j > 0 else zcol
    pos = np.clip(prel, 0, None)
    share = pos[:, j] / np.maximum(pos.sum(axis=1), 1.0)
    chain = np.stack([tip_p, base_p, tip_d, base_d, share], axis=1)

    g = np.stack([anim[end - WINDOW + 1:end + 1], drag[end - WINDOW + 1:end + 1],
                  np.full(WINDOW, j / max(1, m - 1), np.float32)], axis=1)
    return np.concatenate([w[:, j], below, above, chain, g], axis=1).astype(np.float32)


def per_motor_labels(df, ids):
    """(frames, motors) array of labels. Uses the m<id>_label columns if there
    are any, else the trial's label + label_motor (older recordings)."""
    n = len(df)
    out = np.full((n, len(ids)), "NONE", dtype=object)
    if any(f"m{mid}_label" in df.columns for mid in ids):
        for j, mid in enumerate(ids):
            c = f"m{mid}_label"
            if c in df.columns:
                out[:, j] = df[c].fillna("NONE").astype(str).to_numpy()
        return out
    labels = df["label"].astype(str).to_numpy()
    lmotor = df["label_motor"].fillna(-1).astype(int).to_numpy()
    for j, mid in enumerate(ids):
        out[:, j] = np.where(labels == "NONE", "NONE",
                     np.where(labels == "-", "-",
                      np.where(lmotor == mid, labels,
                       np.where(lmotor < 0, "?", "NONE"))))   # ANY motor: unknown for every motor
    return out


def build_windows(df):
    """All (window, motor) samples of one session.
    Returns X (samples, WINDOW, N_FEATURES), y (samples,), info (list of dicts).

    Target for motor j = its most common label in the window. Left out: windows
    with Manipulation-mode rows, and - per motor - windows that contain a
    get-ready ("-") or unknown ("?") label for that motor.
    """
    ids = motor_ids(df)
    raw = per_motor_arrays(df, ids)
    lab = per_motor_labels(df, ids)
    manip = df["manip"].to_numpy() if "manip" in df else np.zeros(len(df))
    anim = df["anim"].to_numpy(np.float32) if "anim" in df else np.zeros(len(df), np.float32)
    drag = df["drag"].to_numpy(np.float32) if "drag" in df else np.zeros(len(df), np.float32)

    X, y, info = [], [], []
    for end in range(WINDOW - 1, len(df)):
        lo = end - WINDOW + 1
        if manip[lo:end + 1].any():
            continue
        for j, mid in enumerate(ids):
            per = lab[lo:end + 1, j]
            if ((per == "-") | (per == "?")).any():
                continue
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
