// =====================================================================
//  TOUCH - simple TAP / HOLD detection from the motor loads (2026-11-29)
//
//  This is the "rules" classifier of the classifier slot (TouchML.pde). It
//  uses the live load readings (READ_ALL_LOAD - the "load NN%" under each bar,
//  % of the motor's full torque) plus the firmware's PEAK load since the last
//  reading, so a short tap between two readings is still seen.
//
//   * a motor whose load or peak load is at or above TOUCH_LOAD_PCT is touched;
//   * still touched after TOUCH_HOLD_MS          -> HOLD (shown while it lasts);
//   * load back below the threshold before that  -> TAP;
//   * SWING: the arm is pushed back and forth - a joint's angle changes
//     direction at least SWING_REVERSALS times within SWING_WINDOW_MS, each
//     time by at least SWING_MIN_DEG. (The load reading has no direction -
//     it is the size of the force only - so "back and forth" is seen in the
//     live angles.) Works for powered and limp joints. Readings come ~4x per
//     second, so swings faster than ~2 per second may be missed.
//  SWING is shown first, then HOLD, then TAP.
//
//  Only powered motors count, and nothing is detected in Manipulation mode,
//  during an animation or while a slider is dragged (the motors' own motion
//  loads them then).
//  Settings in local_config.json: "touch_load_pct" (default 10),
//  "touch_hold_ms" (default 1000), "swing_min_deg" (default 4),
//  "swing_window_ms" (default 3000), "swing_reversals" (default 3).
// =====================================================================

float TOUCH_LOAD_PCT = 10;
int TOUCH_HOLD_MS = 1000;
final int TOUCH_TAP_SHOW_MS = 1000; // how long "TAP" stays in the info box
float SWING_MIN_DEG = 4;
int SWING_WINDOW_MS = 3000;
int SWING_REVERSALS = 3;
final int SWING_IGNORE_AFTER_SEND_MS = 1000; // a motor's own commanded move isn't a swing

int[] swingDir = new int[MOTOR_COUNT];          // +1 / -1 = current direction, 0 = not moving yet
float[] swingExtreme = new float[MOTOR_COUNT];  // furthest angle in the current direction
long[][] swingRevMs = new long[MOTOR_COUNT][8]; // times of the last direction changes
int[] swingRevHead = new int[MOTOR_COUNT];
boolean[] swingOn = new boolean[MOTOR_COUNT];

int swingRecentReversals(int i, long now) {
  int n = 0;
  for (int k = 0; k < 8; k++) if (swingRevMs[i][k] > 0 && now - swingRevMs[i][k] <= SWING_WINDOW_MS) n++;
  return n;
}

// Called from motorsTick() with every new live angle reading.
void touchSwingReading(float[] r, long now) {
  boolean blocked = manipulationMode || aiAnimating || motorsUserDragging;
  for (int i = 0; i < MOTOR_COUNT; i++) {
    boolean skip = blocked || !rowActive(i + 2) || now - motorLastSendMs[i] < SWING_IGNORE_AFTER_SEND_MS;
    if (skip) {
      swingDir[i] = 0;
      swingExtreme[i] = r[i];
      for (int k = 0; k < 8; k++) swingRevMs[i][k] = 0;
      swingOn[i] = false;
      continue;
    }
    float a = r[i];
    if (swingDir[i] == 0) {
      if (abs(a - swingExtreme[i]) >= SWING_MIN_DEG) { swingDir[i] = a > swingExtreme[i] ? 1 : -1; swingExtreme[i] = a; }
    } else if (swingDir[i] > 0) {
      if (a > swingExtreme[i]) swingExtreme[i] = a;
      else if (swingExtreme[i] - a >= SWING_MIN_DEG) { swingDir[i] = -1; swingExtreme[i] = a; swingNoteReversal(i, now); }
    } else {
      if (a < swingExtreme[i]) swingExtreme[i] = a;
      else if (a - swingExtreme[i] >= SWING_MIN_DEG) { swingDir[i] = 1; swingExtreme[i] = a; swingNoteReversal(i, now); }
    }
    swingOn[i] = swingRecentReversals(i, now) >= SWING_REVERSALS;
  }
}

void swingNoteReversal(int i, long now) {
  swingRevMs[i][swingRevHead[i]] = now;
  swingRevHead[i] = (swingRevHead[i] + 1) % 8;
}

boolean[] touchOn = new boolean[MOTOR_COUNT];
long[] touchStartMs = new long[MOTOR_COUNT];
int touchLastSeq = -1;
long touchTapMs = -100000;
int touchTapMotor = -1;
String touchLabel = "NONE";
int touchMotor = -1;

// Called every frame from motorsTick(); acts once per new load reading:
// builds the frame and hands it to the classifier slot (TouchML.pde).
void touchUpdate() {
  int seq = motorLoadSeq;
  if (seq == touchLastSeq) return;
  touchLastSeq = seq;
  float[] loads = motorLoadPct;
  if (loads == null) return;
  touchClassify(touchBuildFrame(loads, millis()));
}

// Per-motor state from the rules.
String touchRuleState(int i) {
  if (swingOn[i]) return "SWING";
  if (touchOn[i] && millis() - touchStartMs[i] >= TOUCH_HOLD_MS) return "HOLD";
  if (i == touchTapMotor && millis() - touchTapMs < TOUCH_TAP_SHOW_MS) return "TAP";
  return "NONE";
}

// The rules, for one frame.
void touchRulesUpdate(TouchFrame f) {
  long now = f.ms;
  boolean blocked = f.manip || f.anim || f.drag;

  for (int i = 0; i < MOTOR_COUNT; i++) {
    boolean active = !blocked && f.fitted[i] && f.on[i] && f.torque[i] > 0;
    boolean over = active && (f.load[i] >= TOUCH_LOAD_PCT || f.peak[i] >= TOUCH_LOAD_PCT);
    if (over && !touchOn[i]) {
      touchOn[i] = true;
      touchStartMs[i] = now;
    } else if (!over && touchOn[i]) {
      touchOn[i] = false;
      long dur = now - touchStartMs[i];
      if (active && dur < TOUCH_HOLD_MS && !swingOn[i]) { // ended normally and short -> TAP (not part of a swing)
        touchTapMs = now;
        touchTapMotor = i;
        println("Touch: TAP on motor " + displayId(i + 2));
      }
    }
  }

  // Arm-level label: SWING (most direction changes), else the longest
  // current HOLD, else a recent TAP.
  String label = "NONE";
  int who = -1;
  int most = 0;
  for (int i = 0; i < MOTOR_COUNT; i++) {
    if (!swingOn[i] || blocked) continue;
    int n = swingRecentReversals(i, now);
    if (n > most) { most = n; who = i; }
  }
  if (who >= 0) label = "SWING";
  long longest = -1;
  for (int i = 0; i < MOTOR_COUNT && who < 0; i++) {
    if (!touchOn[i]) continue;
    long dur = now - touchStartMs[i];
    if (dur >= TOUCH_HOLD_MS && dur > longest) { longest = dur; who = i; }
  }
  if (who >= 0 && label.equals("NONE")) label = "HOLD";
  else if (who < 0 && now - touchTapMs < TOUCH_TAP_SHOW_MS) { label = "TAP"; who = touchTapMotor; }
  if ((label.equals("HOLD") || label.equals("SWING")) && !touchLabel.equals(label)) println("Touch: " + label + " on motor " + displayId(who + 2));
  touchLabel = label;
  touchMotor = who;
}

// One line for the info box (Theme.pde drawInfoBox()), while live loads come in.
// Shows whatever the classifier slot says (rules or model).
// Lists EVERY motor that isn't NONE, e.g. "TOUCH: HOLD m3, SWING m7", from the
// per-motor states of whichever classifier is active (model or rules), so
// several motors touched at once all show.
void touchInfoLines(ArrayList<String> texts, ArrayList<Integer> colors) {
  if (manipulationMode || !serialConnected() || motorLoadPct == null) return;
  TouchClassifier c = touchActive();
  String list = "";
  String strongest = "NONE";               // colour of the line: SWING > HOLD > TAP
  int rank = 0;
  for (int i = 0; i < MOTOR_COUNT; i++) {
    if (!rowActive(i + 2)) continue;
    String s = c.state(i);
    if (s == null || s.equals("NONE")) continue;
    list += (list.length() == 0 ? "" : ", ") + s + " m" + displayId(i + 2);
    int r = s.equals("SWING") ? 3 : s.equals("HOLD") ? 2 : s.equals("TAP") ? 1 : 0;
    if (r > rank) { rank = r; strongest = s; }
  }
  String text = "TOUCH: " + (list.length() == 0 ? "NONE" : list);
  text += "   [" + c.name() + (TOUCH_CLASSIFIER.equals("model") && c == touchRules ? " - model not answering" : "")
    + (c == touchRules ? ", load >= " + round(TOUCH_LOAD_PCT) + "%" : "") + "]";
  texts.add(text);
  colors.add(strongest.equals("SWING") ? color(255, 90, 210)
    : strongest.equals("HOLD") ? color(255, 170, 40)
    : strongest.equals("TAP") ? color(255) : color(150, 160, 175));
}
