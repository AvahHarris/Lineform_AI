"""Synthetic touch recording, in the SAME format as the GUI recorder
(gui/Gui_3_0/TouchML.pde -> logs/touch_*.csv), for building and testing the
training pipeline before enough real recordings exist.

NOT real data: the numbers come from a made-up model of the arm. Train the real
model on real recordings; use this to get the code working and to test ideas.

Version 3 (2026-12-16) - the arm LIES ON A TABLE, both ends free (the base is
only held by its data cable), motors mounted in alternating directions:
  * every other joint bends FLAT along the table (no gravity, only friction);
    the joints between them bend UP and carry the weight of the shorter part
    they lift. Which set bends flat changes when the arm is flipped - the
    session flips it between rounds.
  * a push on one link is resisted by the rest of the chain on BOTH sides, so
    the load fades with distance in both directions; mostly the joints bending
    in the push's direction feel it
  * sometimes the whole arm slides instead of bending: less load, little angle
    change (an IMU will help here later)
  * every interaction is fairly LONG: a tap is one press of ~0.7-1.2 s (3-5
    readings, rising and falling), a hold lasts ~3-4 s (its own 3.5 s action
    window, like the recorder's trial_hold_ms) - so taps and holds clearly
    differ in length - and a swing goes back and forth
  * HOLD: the load keeps building while held (the motor's I term) and
    overshoots the other way for a moment when let go
  * noise: random scatter, occasional current spikes, slow drift per motor
  * some parts at reduced torque (loads capped by the torque setting)
  * the action doesn't start exactly with the trial window
  * MULTI-TOUCH: two or three motors at the same time (two taps, hold + swing,
    two swings, ...)

Labels: per motor, in m<id>_label (what THAT motor was doing: NONE / TAP / HOLD
/ SWING, "-" = get-ready). Like the recorder, the whole action window of a
trial carries the label. The arm-level columns are filled as the recorder
would: label = the interaction (or "MULTI"), label_motor = the first motor.
One extra column the recorder does not write: scenario.

Run:  python ml/sample_data/make_synthetic_touch_data.py   -> ml/sample_data/touch_synthetic.csv
"""

import csv
import math
import os
import random
from collections import Counter

random.seed(11)

MOTOR_IDS = list(range(2, 13))     # 11 motors, IDs 2 (base) .. 12 (tip) - this arm
N = len(MOTOR_IDS)
DT = 240                           # ms between GUI readings
TOUCH_LOAD_PCT = 10                # rules threshold (GUI default)
TOUCH_HOLD_MS = 1000
SAMPLES_PER_READING = 4            # firmware peak-hold: ~18 samples/s per motor
READY_MS, TRIAL_MS = 1500, 2500    # prompted trial phases (GUI defaults): get ready, action window (TAP / SWING)
TRIAL_HOLD_MS = 3500               # action window for HOLD (GUI default): a hold lasts ~3 s or more
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "touch_synthetic.csv")


# ---------------------------------------------------------------- arm model
class Arm:
    def __init__(self):
        self.flat = 0                # joints with i % 2 == flat bend flat along the table
        self.goal = [180.0] * N
        self.angle = [180.0] * N
        self.on = [True] * N
        self.torque = [100] * N
        self.drift = [0.0] * N       # slow per-motor drift (warming up etc.)
        self.new_pose()

    def bends_flat(self, i):
        return i % 2 == self.flat

    def new_pose(self):
        """A shape on the table: flat joints bend freely, upward joints only a
        little (most of the arm stays on the table)."""
        for i in range(N):
            spread = 45 if self.bends_flat(i) else random.choice([5, 10, 25])
            self.goal[i] = 180 + random.uniform(-spread, spread)
            self.angle[i] = self.goal[i] + random.uniform(-0.8, 0.8)

    def gravity_load(self, i):
        """Load needed to hold the pose. Flat joints: only a little friction.
        Upward joints: the weight of the part they lift - the SHORTER side of the
        chain (the longer side stays on the table) - more the more it is bent."""
        if not self.on[i]:
            return 0.0
        if self.bends_flat(i):
            return 0.6
        lifted_links = min(i + 1, N - i)
        lift = abs(math.sin(math.radians(self.angle[i] - 180)))
        return 0.8 + 2.0 * lifted_links * lift

    def step_drift(self):
        for i in range(N):
            self.drift[i] = max(-1.5, min(1.5, self.drift[i] + random.gauss(0, 0.03)))


SPREAD = 1.6   # how far a push is felt along the chain (links)


def transmitted(k, force, plane):
    """Force on link k (signed, % of full torque at joint k) -> torque felt by
    every joint. Both ends are free, so the rest of the chain on BOTH sides
    resists: the load fades with distance in both directions. Joints bending
    in the push's direction (plane = their i % 2) feel it fully, the others
    much less."""
    f = [0.0] * N
    for j in range(N):
        fade = math.exp(-abs(j - k) / SPREAD)
        in_plane = 1.0 if (j % 2) == plane else 0.25
        f[j] = force * fade * in_plane
    return f


def spread_dev(k, dev, plane):
    """Angle change: mostly at the touched joint, a little at nearby joints
    bending the same way."""
    d = [0.0] * N
    for j in range(N):
        if j == k:
            d[j] = dev
        else:
            d[j] = dev * 0.15 * math.exp(-abs(j - k) / SPREAD) * (1 if (j % 2) == plane else 0.2)
    return d


def add(a, b):
    return [x + y for x, y in zip(a, b)]


def reading(arm, force, dev, peak_force=None):
    """One GUI reading. force[i]: outside torque on motor i (% of its full
    torque, signed); dev[i]: angle pushed away (deg); peak_force: the strongest
    force since the last reading (what the firmware peak-hold catches)."""
    pf = peak_force if peak_force is not None else force
    load, peak, over, samples, angle = [], [], [], [], []
    for i in range(N):
        a = arm.angle[i] + dev[i] + random.gauss(0, 0.25)
        cap = arm.torque[i] if arm.on[i] else 0.0
        if not arm.on[i]:
            snap = abs(random.gauss(0, 0.2)); smp = [abs(random.gauss(0, 0.2)) for _ in range(SAMPLES_PER_READING)]
        else:
            base = arm.gravity_load(i) + arm.drift[i]
            spike = random.uniform(3, 8) if random.random() < 0.01 else 0.0     # occasional current spike
            snap = min(cap, abs(base + force[i] + random.gauss(0, 0.6)) + spike)
            smp = [min(cap, abs(base + pf[i] * random.uniform(0.6, 1.0) + random.gauss(0, 0.6))
                       + (random.uniform(3, 8) if random.random() < 0.01 else 0.0))
                   for _ in range(SAMPLES_PER_READING)]
        load.append(round(snap, 1))
        peak.append(round(max(smp + [snap]), 1))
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
        for want in ("HOLD", "TAP"):
            for i, s in enumerate(states):
                if s == want:
                    return states, want, MOTOR_IDS[i]
        return states, "NONE", -1


# ------------------------------------------------------------- the session
rows = []
t = 100000
trial_no = 0
arm = Arm()
rules = Rules()


def zeros():
    return [0.0] * N


def emit(motor_labels, trial, scenario, force, dev, peak_force=None, manip=0, anim=0, drag=0):
    """One row. motor_labels: per-motor labels (list of N)."""
    global t
    arm.step_drift()
    angle, load, peak, over, samples = reading(arm, force, dev, peak_force)
    active = [arm.on[i] and arm.torque[i] > 0 and not (manip or anim or drag) for i in range(N)]
    states, r_arm, r_motor = rules.update(t, load, peak, active)
    touched = [(MOTOR_IDS[i], l) for i, l in enumerate(motor_labels) if l not in ("NONE",)]
    kinds = sorted(set(l for _, l in touched))
    if not touched:
        label, lmotor = "NONE", -1
    elif kinds == ["-"]:
        label, lmotor = "-", touched[0][0]
    else:
        real = [(m, l) for m, l in touched if l != "-"]
        label = real[0][1] if len(set(l for _, l in real)) == 1 and len(real) == 1 else "MULTI"
        lmotor = real[0][0]
    row = {"pc_ms": t, "trial": trial, "label": label, "label_motor": lmotor, "rule_arm": r_arm, "rule_motor": r_motor,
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
        row[p + "label"] = motor_labels[i]
    row["scenario"] = scenario
    rows.append(row)
    t += DT + random.randint(-15, 25)


def idle(ms, scenario="idle"):
    for _ in range(max(1, ms // DT)):
        emit(["NONE"] * N, 0, scenario, zeros(), zeros())


class Action:
    """One interaction on one link, over the frames of a trial window."""

    def __init__(self, kind, k, n):
        self.kind, self.k, self.n = kind, k, n
        self.sign = random.choice([-1, 1])
        # most people push the joint they touch in the direction it bends
        self.plane = self.k % 2 if random.random() < 0.7 else 1 - self.k % 2
        self.slide = kind != "TAP" and random.random() < 0.3   # the whole arm slides instead of bending
        self.slide_f = 0.45 if self.slide else 1.0
        self.slide_d = 0.3 if self.slide else 1.0
        self.start = random.randint(0, 1) if kind == "HOLD" else random.randint(0, 2)   # doesn't start exactly with the window
        self.stop = n if kind != "HOLD" else min(n + random.randint(0, 2), n + 2)
        if kind == "TAP":
            self.dur = random.randint(3, 5)                  # one press of ~0.7-1.2 s
            self.start = random.randint(0, n - self.dur)
            self.strength = random.uniform(10, 30)
        elif kind == "HOLD":
            self.strength = random.uniform(8, 20)
            self.dev = random.uniform(0.5, 3.0)
        else:  # SWING
            self.amp = random.uniform(5, 12)
            self.period = random.uniform(800, 2000)
            self.phase = random.uniform(0, 2 * math.pi)
            self.strength = random.uniform(12, 25)

    def at(self, j):
        """(force, peak_force, dev) contribution at frame j of the window (j may run past n: release)."""
        f, pf, d = zeros(), zeros(), zeros()
        k = self.k
        if self.kind == "TAP":
            if self.start <= j < self.start + self.dur:
                # press and release: rises, peaks in the middle, falls
                x = (j - self.start + 0.5) / self.dur
                shape = math.sin(math.pi * x)
                f = transmitted(k, self.sign * self.strength * shape * random.uniform(0.9, 1.1), self.plane)
                pf = transmitted(k, self.sign * self.strength * min(1.0, shape + 0.25), self.plane)
                d = spread_dev(k, self.sign * random.uniform(0.3, 1.5) * shape, self.plane)
            return f, pf, d
        if self.kind == "HOLD":
            if self.start <= j < self.stop:
                held_s = (j - self.start + 1) * DT / 1000
                build = min(2.2, 0.5 + 0.6 * held_s)          # I term: keeps building while held
                f = transmitted(k, self.sign * self.strength * build * random.uniform(0.92, 1.08) * self.slide_f, self.plane)
                d = spread_dev(k, self.sign * self.dev * min(1.0, held_s / 0.7) * self.slide_d, self.plane)
            elif self.stop <= j < self.stop + 2:              # let go: short overshoot the other way
                f = transmitted(k, -self.sign * self.strength * 0.5 * self.slide_f * (1 if j == self.stop else 0.4), self.plane)
            return f, f, d
        # SWING
        if self.start <= j < self.stop:
            s = math.sin(2 * math.pi * (j - self.start) * DT / self.period + self.phase)
            f = transmitted(k, self.strength * s * self.slide_f, self.plane)
            pf = transmitted(k, self.strength * max(abs(s), 0.5) * self.slide_f, self.plane)
            d = spread_dev(k, self.amp * s * self.slide_d, self.plane)
            return f, pf, d
        return f, pf, d


def trial(actions_spec, scenario):
    """Prompted trial with one or more simultaneous actions [(kind, k), ...]."""
    global trial_no
    trial_no += 1
    for _ in range(READY_MS // DT):
        lab = ["NONE"] * N
        for _, k in actions_spec:
            lab[k] = "-"
        emit(lab, trial_no, scenario + "_ready", zeros(), zeros())
    # each action has its own window length (as in the recorder): HOLD 3.5 s, others 2.5 s
    acts = [Action(kind, k, (TRIAL_HOLD_MS if kind == "HOLD" else TRIAL_MS) // DT) for kind, k in actions_spec]
    n = max(a.n for a in acts)
    extra = 2                                                # a HOLD may end a little after its window
    for j in range(n + extra):
        f, pf, d = zeros(), zeros(), zeros()
        for a in acts:
            af, apf, ad = a.at(j)
            f, pf, d = add(f, af), add(pf, apf), add(d, ad)
        lab = ["NONE"] * N
        for a in acts:
            if j < a.n:
                lab[a.k] = a.kind
        emit(lab, trial_no if j < n else 0, scenario, f, d, peak_force=pf)
    for a in acts:                                           # sometimes the GUI keeps a held angle
        if a.kind == "HOLD" and random.random() < 0.3:
            arm.goal[a.k] += a.sign * random.uniform(1.5, 3.0)
            arm.angle[a.k] = arm.goal[a.k]
    idle(random.randint(1500, 3000))


def animation(ms):
    n = ms // DT
    base = list(arm.goal)
    for j in range(n):
        for i in range(N):
            arm.goal[i] = base[i] + 15 * math.sin(j * 0.5 + i * 0.6)
            arm.angle[i] = arm.goal[i] - 2 * math.cos(j * 0.5 + i * 0.6)
        f = [random.uniform(-8, 8) for _ in range(N)]
        emit(["NONE"] * N, 0, "animation", f, zeros(), anim=1)
    arm.goal = base
    arm.angle = [g + random.uniform(-0.8, 0.8) for g in base]


def slider_drag(k, ms):
    n = ms // DT
    start = arm.goal[k]
    for j in range(n):
        arm.goal[k] = start + 20 * j / n
        arm.angle[k] = arm.goal[k] - 1.5
        f = zeros(); f[k] = random.uniform(5, 18)
        emit(["NONE"] * N, 0, "slider_drag", f, zeros(), drag=1)
    arm.angle[k] = arm.goal[k]


def manipulation(ms):
    saved = list(arm.on)
    arm.on = [False] * N
    k = random.randrange(N)
    for _ in range(ms // DT):
        arm.angle[k] += random.uniform(-3, 3)
        emit(["NONE"] * N, 0, "manipulation", zeros(), zeros(), manip=1)
    arm.on = saved
    arm.goal = list(arm.angle)


def two_motors(far=True):
    a = random.randrange(N)
    while True:
        b = random.randrange(N)
        if b != a and (abs(a - b) >= 3 if far else abs(a - b) <= 2):
            return a, b


# Build the session: every interaction on every motor (single touches), plus
# multi-touch trials and things that are not touches, in several poses.
KINDS = ("TAP", "HOLD", "SWING")
MULTI = [("TAP", "TAP"), ("HOLD", "HOLD"), ("SWING", "SWING"), ("TAP", "HOLD"), ("HOLD", "SWING"), ("TAP", "SWING")]
idle(6000)
for rep in range(3):
    arm.flat = rep % 2                                       # the arm is flipped between rounds
    arm.new_pose()
    if rep == 2:                                             # one round at reduced torque
        for i in range(N):
            arm.torque[i] = 60
    idle(3000, "idle_new_pose")
    plan = [([(kind, k)], kind.lower()) for kind in KINDS for k in range(N)]
    for combo in MULTI:
        for _ in range(2):
            a, b = two_motors(far=random.random() < 0.7)
            plan.append(([(combo[0], a), (combo[1], b)], "multi"))
    for _ in range(2):                                       # three motors at once
        ks = random.sample(range(N), 3)
        plan.append(([(random.choice(KINDS), k) for k in ks], "multi3"))
    random.shuffle(plan)
    for n_done, (spec, scen) in enumerate(plan):
        trial(spec, scen)
        if n_done % 9 == 8:
            animation(random.randint(3000, 6000))
            idle(2000, "idle_after_animation")
        if n_done % 13 == 6:
            slider_drag(random.randrange(N), 1500)
            idle(1500)
    off = random.randrange(N)
    arm.on[off] = False; arm.torque[off] = 0
    idle(4000, "motor_off")
    trial([("TAP", (off + 3) % N)], "tap_with_motor_off")
    arm.on[off] = True; arm.torque[off] = 100 if rep < 2 else 60
    manipulation(5000)
    idle(3000)
    for i in range(N):
        arm.torque[i] = 100

# write (columns = the recorder's, + scenario)
cols = ["pc_ms", "trial", "label", "label_motor", "rule_arm", "rule_motor", "model_arm", "model_motor",
        "manip", "anim", "drag", "has_peak"]
for mid in MOTOR_IDS:
    for c in ("fitted", "angle", "goal", "load", "peak", "over", "samples", "torque", "on", "rule", "model", "label"):
        cols.append(f"m{mid}_{c}")
cols += ["scenario"]
with open(OUT, "w", newline="") as fh:
    w = csv.DictWriter(fh, fieldnames=cols)
    w.writeheader()
    w.writerows(rows)

per_motor = Counter(r[f"m{m}_label"] for r in rows for m in MOTOR_IDS)
multi_frames = sum(1 for r in rows if sum(r[f"m{m}_label"] in KINDS for m in MOTOR_IDS) >= 2)
print(f"{len(rows)} frames ({len(rows) * DT / 60000:.1f} min), {trial_no} trials -> {OUT}")
print("per-motor labels:", dict(per_motor))
print("frames with 2+ motors touched at once:", multi_frames)
print("scenarios:", dict(Counter(r["scenario"] for r in rows)))
