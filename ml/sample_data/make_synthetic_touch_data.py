"""Synthetic touch recording, in the SAME format as the GUI recorder
(gui/Gui_3_0/TouchML.pde -> logs/touch_*.csv), for building and testing the
training pipeline before real recordings exist.

NOT real data: the numbers come from a simple made-up model of the arm
(gravity load per pose, a stiff motor resisting the hand, sensor noise, the
GUI reading ~every 240 ms, firmware peak-hold). Train the real model on real
recordings; use this only to get the code working.

Columns = the recorder's columns (including label_motor, the motor the trial
was done on, -1 = none), plus one at the end that the recorder does NOT write:
    scenario      what was simulated (idle, tap, hold, swing, animation, ...)

Run:  python ml/sample_data/make_synthetic_touch_data.py   -> ml/sample_data/touch_synthetic.csv
"""

import csv
import math
import os
import random

random.seed(7)

MOTOR_IDS = list(range(2, 13))     # 11 motors, IDs 2 (base) .. 12 (tip) - this arm
N = len(MOTOR_IDS)
DT = 240                           # ms between GUI readings
TOUCH_LOAD_PCT = 10                # rules threshold (GUI default)
TOUCH_HOLD_MS = 1000
SAMPLES_PER_READING = 4            # firmware peak-hold: ~18 samples/s per motor
READY_MS, TRIAL_MS = 1500, 2500    # prompted trial phases (GUI defaults)

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "touch_synthetic.csv")   # next to this script


# ---------------------------------------------------------------- arm model
class Arm:
    def __init__(self):
        self.goal = [180.0] * N
        self.angle = [180.0] * N
        self.on = [True] * N
        self.torque = [100] * N
        self.new_pose()

    def new_pose(self):
        """A random shape the arm holds (like after Create Shape)."""
        for i in range(N):
            self.goal[i] = 180 + random.uniform(-45, 45)
            self.angle[i] = self.goal[i] + random.uniform(-0.8, 0.8)   # small sag

    def gravity_load(self, i):
        """Load needed to hold the pose: more for joints near the base and for
        bent poses; odd joints bend sideways (little gravity), even ones up/down."""
        if not self.on[i]:
            return 0.0
        distal = N - i
        bend = sum(math.sin(math.radians(self.angle[j] - 180)) for j in range(i, N) if j % 2 == 1)
        plane = 1.0 if i % 2 == 1 else 0.35
        return max(0.5, 1.5 + 0.6 * distal * plane * (0.4 + abs(bend) * 0.6))


def reading(arm, extra_force, extra_dev, peak_extra=None):
    """One GUI reading. extra_force[i]: outside force on motor i (% of full
    torque, signed); extra_dev[i]: angle pushed away (deg)."""
    load, peak, over, samples, angle = [], [], [], [], []
    for i in range(N):
        a = arm.angle[i] + extra_dev[i] + random.gauss(0, 0.25)
        base = arm.gravity_load(i)
        f = extra_force[i] if arm.on[i] else 0.0
        snap = abs(base + f + random.gauss(0, 0.6)) if arm.on[i] else abs(random.gauss(0, 0.2))
        # peak-hold: the highest of ~4 board samples since the last reading
        smp = []
        for _ in range(SAMPLES_PER_READING):
            pf = f if peak_extra is None else peak_extra[i]
            smp.append(abs(base + pf * random.uniform(0.6, 1.0) + random.gauss(0, 0.6)) if arm.on[i] else abs(random.gauss(0, 0.2)))
        pk = max(smp + [snap])
        load.append(round(snap, 1))
        peak.append(round(pk, 1))
        over.append(sum(1 for s in smp if s >= TOUCH_LOAD_PCT))
        samples.append(SAMPLES_PER_READING)
        angle.append(round(a, 2))
    return angle, load, peak, over, samples


# ------------------------------------------------------- rules (as the GUI)
class Rules:
    def __init__(self):
        self.on = [False] * N
        self.start = [0] * N
        self.tap_ms, self.tap_motor = -10 ** 9, -1

    def update(self, t, load, peak, active):
        for i in range(N):
            over = active[i] and (load[i] >= TOUCH_LOAD_PCT or peak[i] >= TOUCH_LOAD_PCT)
            if over and not self.on[i]:
                self.on[i], self.start[i] = True, t
            elif not over and self.on[i]:
                self.on[i] = False
                if active[i] and t - self.start[i] < TOUCH_HOLD_MS:
                    self.tap_ms, self.tap_motor = t, i
        states = []
        for i in range(N):
            if self.on[i] and t - self.start[i] >= TOUCH_HOLD_MS:
                states.append("HOLD")
            elif i == self.tap_motor and t - self.tap_ms < 1000:
                states.append("TAP")
            else:
                states.append("NONE")
        arm_state, arm_motor = "NONE", -1
        for want in ("HOLD", "TAP"):
            for i, s in enumerate(states):
                if s == want:
                    arm_state, arm_motor = want, MOTOR_IDS[i]
                    break
            if arm_state != "NONE":
                break
        return states, arm_state, arm_motor


# ------------------------------------------------------------- the session
rows = []
t = 100000
trial_no = 0
arm = Arm()
rules = Rules()


def emit(label, trial, label_motor, scenario, force, dev, peak_extra=None, manip=0, anim=0, drag=0):
    global t
    angle, load, peak, over, samples = reading(arm, force, dev, peak_extra)
    active = [arm.on[i] and arm.torque[i] > 0 and not (manip or anim or drag) for i in range(N)]
    states, r_arm, r_motor = rules.update(t, load, peak, active)
    row = {"pc_ms": t, "trial": trial, "label": label, "label_motor": label_motor, "rule_arm": r_arm, "rule_motor": r_motor,
           "model_arm": "", "model_motor": -1, "manip": manip, "anim": anim, "drag": drag, "has_peak": 1}
    for i, mid in enumerate(MOTOR_IDS):
        p = f"m{mid}_"
        row[p + "fitted"] = 1
        row[p + "angle"] = angle[i]
        row[p + "goal"] = round(arm.goal[i], 2)
        row[p + "load"] = load[i]
        row[p + "peak"] = peak[i]
        row[p + "over"] = over[i]
        row[p + "samples"] = samples[i]
        row[p + "torque"] = arm.torque[i]
        row[p + "on"] = 1 if arm.on[i] else 0
        row[p + "rule"] = states[i]
        row[p + "model"] = ""
    row["scenario"] = scenario
    rows.append(row)
    t += DT + random.randint(-15, 25)


def zeros():
    return [0.0] * N


def spread(k, amount, frac=0.25):
    """Force on motor k also shows up a little on its neighbours."""
    f = zeros()
    f[k] = amount
    if k > 0:
        f[k - 1] = amount * frac * random.uniform(0.5, 1.0)
    if k < N - 1:
        f[k + 1] = amount * frac * random.uniform(0.5, 1.0)
    return f


def idle(ms, scenario="idle"):
    for _ in range(max(1, ms // DT)):
        emit("NONE", 0, -1, scenario, zeros(), zeros())


def trial(kind, k):
    """Prompted trial: get-ready phase ("-"), then the interaction window."""
    global trial_no
    trial_no += 1
    mid = MOTOR_IDS[k]
    for _ in range(READY_MS // DT):
        emit("-", trial_no, mid, kind.lower() + "_ready", zeros(), zeros())
    n = TRIAL_MS // DT
    sign = random.choice([-1, 1])
    if kind == "TAP":
        taps = random.choice([1, 1, 2])                  # sometimes a double tap
        at = sorted(random.sample(range(1, n - 1), taps))
        for j in range(n):
            if j in at:
                strength = random.uniform(15, 45) * sign
                seen = random.random() < 0.4                 # snapshot catches it only sometimes
                f = spread(k, strength if seen else 0.0, 0.2)
                pk = spread(k, strength, 0.2)                # the peak-hold always sees it
                dev = zeros(); dev[k] = sign * random.uniform(0.0, 1.0)
                emit("TAP", trial_no, mid, "tap", f, dev, peak_extra=pk)
            else:
                emit("TAP", trial_no, mid, "tap", zeros(), zeros())
    elif kind == "HOLD":
        strength = random.uniform(12, 35)
        start = random.randint(0, 2)
        for j in range(n):
            if j < start:
                emit("HOLD", trial_no, mid, "hold", zeros(), zeros())
                continue
            ramp = min(1.0, (j - start + 1) / 3)             # the motor's I term builds up
            f = spread(k, sign * strength * ramp * random.uniform(0.9, 1.1), 0.3)
            dev = zeros(); dev[k] = sign * random.uniform(0.5, 3.0) * ramp
            emit("HOLD", trial_no, mid, "hold", f, dev)
        if random.random() < 0.3:                            # sometimes the GUI keeps the new angle
            arm.goal[k] += sign * random.uniform(1.5, 3.0)
            arm.angle[k] = arm.goal[k]
    elif kind == "SWING":
        amp = random.uniform(5, 12)
        period = random.uniform(800, 2000)
        ph = random.uniform(0, 2 * math.pi)
        for j in range(n):
            s = math.sin(2 * math.pi * j * DT / period + ph)
            dev = zeros(); dev[k] = amp * s
            if k > 0: dev[k - 1] = amp * 0.2 * s
            if k < N - 1: dev[k + 1] = amp * 0.2 * s
            f = spread(k, 30 * s * random.uniform(0.8, 1.1), 0.25)
            pk = spread(k, 30 * max(abs(s), 0.5), 0.25)
            emit("SWING", trial_no, mid, "swing", f, dev, peak_extra=pk)
    idle(random.randint(1500, 3000))


def animation(ms):
    """The arm moving by itself: loads change, but nobody touches it."""
    n = ms // DT
    base = list(arm.goal)
    for j in range(n):
        for i in range(N):
            arm.goal[i] = base[i] + 15 * math.sin(j * 0.5 + i * 0.6)
            arm.angle[i] = arm.goal[i] - 2 * math.cos(j * 0.5 + i * 0.6)
        f = [random.uniform(-8, 8) for _ in range(N)]
        emit("NONE", 0, -1, "animation", f, zeros(), anim=1)
    arm.goal = base
    arm.angle = [g + random.uniform(-0.8, 0.8) for g in base]


def slider_drag(k, ms):
    n = ms // DT
    start = arm.goal[k]
    for j in range(n):
        arm.goal[k] = start + 20 * j / n
        arm.angle[k] = arm.goal[k] - 1.5
        f = zeros(); f[k] = random.uniform(5, 18)
        emit("NONE", 0, -1, "slider_drag", f, zeros(), drag=1)
    arm.angle[k] = arm.goal[k]


def manipulation(ms):
    """Manipulation mode: all motors limp, posed by hand (no loads)."""
    saved = list(arm.on)
    arm.on = [False] * N
    k = random.randrange(N)
    for j in range(ms // DT):
        arm.angle[k] += random.uniform(-3, 3)
        emit("NONE", 0, -1, "manipulation", zeros(), zeros(), manip=1)
    arm.on = saved
    arm.goal = [a for a in arm.angle]


# Build the session: every interaction on every motor, several times, in
# different poses, mixed with things that are NOT touches.
idle(6000)
for rep in range(3):
    arm.new_pose()
    idle(3000, "idle_new_pose")
    order = [(kind, k) for kind in ("TAP", "HOLD", "SWING") for k in range(N)]
    random.shuffle(order)
    for n_done, (kind, k) in enumerate(order):
        trial(kind, k)
        if n_done % 8 == 7:
            animation(random.randint(3000, 6000))
            idle(2000, "idle_after_animation")
        if n_done % 11 == 5:
            slider_drag(random.randrange(N), 1500)
            idle(1500)
    # a motor switched OFF for a while (no load from it)
    off = random.randrange(N)
    arm.on[off] = False; arm.torque[off] = 0
    idle(4000, "motor_off")
    trial("TAP", (off + 3) % N)
    arm.on[off] = True; arm.torque[off] = 100
    manipulation(5000)
    idle(3000)

# write
cols = ["pc_ms", "trial", "label", "label_motor", "rule_arm", "rule_motor", "model_arm", "model_motor",
        "manip", "anim", "drag", "has_peak"]
for mid in MOTOR_IDS:
    for c in ("fitted", "angle", "goal", "load", "peak", "over", "samples", "torque", "on", "rule", "model"):
        cols.append(f"m{mid}_{c}")
cols += ["scenario"]
os.makedirs(os.path.dirname(OUT), exist_ok=True)
with open(OUT, "w", newline="") as fh:
    w = csv.DictWriter(fh, fieldnames=cols)
    w.writeheader()
    w.writerows(rows)

from collections import Counter
print(f"{len(rows)} frames ({len(rows) * DT / 60000:.1f} min), {trial_no} trials -> {OUT}")
print("labels:", dict(Counter(r["label"] for r in rows)))
print("scenarios:", dict(Counter(r["scenario"] for r in rows)))
