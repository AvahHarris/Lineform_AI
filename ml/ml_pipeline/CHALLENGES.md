# Touch detection – current challenges and decisions to make

State on 2026-12-16. The whole pipeline (record, train, run, show) works end to end, but **only on synthetic data**. Every accuracy number so far comes from a made-up model of the arm.

Terms used below:
- **found** (recall): of all real touches, how many the model noticed.
- **right** (precision): of all the times the model said "touch", how many were real.

---

## Challenges

### 1. No real data yet
- `sample_model` (TAP found 53%, HOLD 92%, SWING 100%) is trained and tested on synthetic data. Its numbers only show the code works.
- The simulation's physics are guesses: how far a push spreads along the chain, friction on the table, gravity of lifted parts, noise. Real recordings may behave quite differently.

### 2. Detecting several motors at once costs accuracy
- The model judges every motor on its own, so any number can be touched at once. But a push on one link also loads its neighbours, because the chain resists on both sides.
- **Being more willing to report touches** finds more real second touches, but also flags the neighbours of a single touch (false alarms).
- **Being stricter** removes those false alarms, but also misses real touches close together, especially on adjacent motors.
- Example (earlier synthetic data, short taps): with `--select recall`, multi-touch frames were fully right 86% of the time, but HOLD was right only 29% of the times it was reported. With `--select f1` the figures were 72% and 48%.
- You can't push both up at once with the current signals; better data (more channels, real examples) is what moves both.

### 3. Telling which motor is touched (free ends, alternating joints)
- Both ends are free, so force spreads both ways and the arm can slide instead of bending. A slide gives little angle change and less load.
- Joints alternate between bending flat and bending up. A push that goes against a joint's bending direction loads its neighbours more than the joint itself.
- Flipping the arm swaps which joints carry gravity, so "normal" load levels change.

### 4. Tap or hold? (working assumption: every interaction is long)
- We assume interactions last a fairly long time: a **tap** is one press of about **1 s**, a **hold** lasts about **3 s or more**, and a **swing** goes back and forth. A tap then spans 3–5 readings, so the normal load reading sees it, not only the peak-hold.
- With holds clearly longer than taps, the two separate well. On the synthetic data, across 4 training runs, HOLD is found 84–91% of the time (right 80–88%), TAP 61–66% (right 57–62%), SWING 95–100%.
- Taps are still the weakest. A tap fills about 1 s of its 2.5 s labelled window, and its start looks like the start of a hold.
- The recorder gives HOLD trials a longer action window (`trial_hold_ms`, 3.5 s) than TAP and SWING (`trial_ms`, 2.5 s).
- The placeholder rules call anything over 1 s a HOLD, so they report 1 s taps as HOLD. The rules are left as they are.
- If touches turn out to be short on the real arm, the earlier problem comes back: readings are only ~4 per second, and peak-hold catches most short taps but not all.

### 5. Labels are rough
- The recorder labels the whole 2.5 s action window, not the exact moment of contact. The model learns "this window contains a tap", which blurs timing.
- Prompted trials ("TAP NOW") are unnatural: people act differently when told to.
- A trial can now name several motors (MOTORS box, e.g. `3, 7`), but all get the same interaction. Touching a motor that isn't listed teaches it as NONE. Trials with no motor (ANY) can't be used per motor.

### 6. Things that change the readings without a touch
- Animations, slider drags, Create Shape, and the hand-move hold (which changes goals and briefly restarts motors).
- Torque and stiffness settings, motor model (M077 vs M288), temperature drift.
- Different arms: your teammate's stiffer arm will look different.

### 7. Delay
- With a 10-frame window (~2.4 s), HOLD and SWING are reported about 1.2 s after they start and linger about 1.2 s after they end.

### 8. Small test sets
- Few touches per class in a test set (e.g. 50 multi-touch frames) make the numbers jump by several percent between training runs with different random starts (multi-touch fully right: 38–48%). Many sessions are needed before small differences mean anything.

---

## Decisions to make

| # | Decision | Options | Trade-off |
|---|---|---|---|
| A | **Missed touches or false alarms – which is worse?** | `--select f1` (balanced, default) / `--select recall` (find more) / a per-class choice | Depends on what the detection will trigger. A false alarm that starts an action is worse than a missed one that does nothing. |
| B | **How many motors may be touched at once?** | unlimited (now) / at most 2–3 / one touch per region (keep the strongest, drop weaker neighbours unless clearly separate) | Limiting removes neighbour false alarms but hides real touches close together (see challenge 2). |
| C | **Window length** | 10 frames ~2.4 s (now) / longer, e.g. 14–16 frames (~3.5 s, sees a whole 1 s tap plus what comes after, helping tap against hold) / shorter (faster) | With long interactions, a longer window probably helps tell tap from hold, but makes the delay longer (challenge 7). |
| C2 | **How long is a tap / a hold?** | assumption now: tap ~1 s, hold ~3 s or more | Needs checking on real recordings. The recorder's trial length (2.5 s) and the window length should fit these. |
| D | **Reading rate** | keep ~4 per second + peak-hold (now) / faster readings (the 1M bus was tried and reverted) | More data and better taps, against the stability of everything else. |
| E | **How to label real data** | prompted trials (now) / free use + labelling afterwards from video / both | Prompted is quick but unnatural; video is realistic but slow to label. |
| F | **Different interactions on different motors in one trial** | now: several motors, one interaction (MOTORS box) / allow e.g. `HOLD 3, SWING 7` | Mixed trials would give more realistic multi-touch data, but are harder to perform on cue. |
| G | **Categories** | NONE / TAP / HOLD / SWING (now) / add e.g. PRESS, STROKE, LIFT / merge some | More categories are more useful but need more data, and are harder to tell apart. |
| H | **Arm setups to cover** | lying flat (assumed now) / also flipped / partly raised / held in the hand | Every setup the model should handle must appear in the recordings. |
| I | **IMU** | where to mount it (base / tip / several), its rate, how it enters the frame | Should help a lot with taps and sliding; frames and the recorder need new columns, and old models must be retrained. |
| J | **One model per arm or one shared model** | per arm / shared + arm settings as input | Per arm is simpler and likely more accurate; shared needs recordings from both arms. |
| K | **Where the model runs** | local Python runner (now) / inside the GUI (ONNX) / on the board | Runner is easiest to change; inside the GUI has no extra program to start; on the board only for a small, proven model. |
| L | **What a detection does** | display only (now) / reactions (e.g. HOLD switches to manipulation, TAP stops an animation) / input to the agents | Decides how bad false alarms are (decision A). |

## Suggested next steps
1. Record 2–3 real sessions (all motors, all interactions, a few poses, some animations), then retrain.
2. Compare real recordings with the synthetic data and adjust the simulation (or stop relying on it).
3. Decide A and B together, since they mostly depend on L (what detections will be used for).
4. Plan the IMU (I) and multi-motor trials (F) before collecting large amounts of data, so recordings don't need repeating.
