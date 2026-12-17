// =====================================================================
//  TOUCH ML - classifier slot, model link and recorder (2026-11-29)
//
//  1. FRAMES. After every load reading (~4x per second) the GUI builds one
//     TouchFrame: per motor angle, goal, load, PEAK load since the last
//     reading (firmware peak-hold, commands 235/234 - catches short taps
//     that fall between two readings), samples over the touch threshold,
//     samples taken, torque %, ON/OFF; plus mode / animating / dragging.
//     The SAME frame goes to the classifier, the model and the recorder, so
//     training data and live input always have the same format.
//
//  2. CLASSIFIER SLOT. Everything that shows or uses the touch state reads
//     it from touchActive() - per motor and for the whole arm:
//       "rules" - the condition-based detector (Touch.pde), always running;
//       "model" - an external program (e.g. ml/touch_model_runner.py, a local Python program) gets
//                 every frame as one JSON line over local UDP and answers
//                 with the states. If it doesn't answer for MODEL_TIMEOUT_MS,
//                 the GUI falls back to the rules by itself.
//     Choose with "touch_classifier": "rules" / "model" in local_config.json
//     ("model_port_out" 50555 = frames to the model, "model_port_in" 50556 =
//     its answers).
//
//  3. RECORDER (panel at the top of the 3D view). REC writes every frame to
//     logs/touch_<date>_<time>.csv. Type the motor(s) you will touch in the
//     MOTORS box under the buttons - e.g. "5" or "3, 7" (commas or spaces;
//     empty = ANY, "all" = every motor). The < > buttons beside it step through
//     single motors and ANY as a shortcut (they write into the box). Every listed motor gets the trial's
//     label in its m<id>_label column (label_motor = the first one). While
//     recording, click TAP / HOLD / SWING for a PROMPTED TRIAL: "get ready" for TRIAL_READY_MS, then "<LABEL> NOW"
//     for TRIAL_MS (TRIAL_HOLD_MS for HOLD - a hold lasts ~3 s) - those frames
//     get that label (and a trial number); all
//     other frames are labelled NONE, the ready phase "-" (leave it out of
//     training). A short event like a tap is labelled as "this window
//     contains a tap", not as one exact frame.
// =====================================================================

import java.net.DatagramSocket;
import java.net.DatagramPacket;
import java.net.InetAddress;

String TOUCH_CLASSIFIER = "rules";   // "rules" or "model" ("touch_classifier")
int MODEL_PORT_OUT = 50555;          // frames -> model ("model_port_out")
int MODEL_PORT_IN = 50556;           // model -> answers ("model_port_in")
final int MODEL_TIMEOUT_MS = 1000;
int TRIAL_READY_MS = 1500;           // "trial_ready_ms"
int TRIAL_MS = 2500;                 // action window for TAP / SWING ("trial_ms")
int TRIAL_HOLD_MS = 3500;            // ... for HOLD: a hold lasts ~3 s ("trial_hold_ms")

int trialMs(String label) { return "HOLD".equals(label) ? TRIAL_HOLD_MS : TRIAL_MS; }

String[] TOUCH_STATES = { "NONE", "TAP", "HOLD", "SWING" };

// ---------------------------------------------------------------------
//  Frame
// ---------------------------------------------------------------------
class TouchFrame {
  long ms;
  float[] angle = new float[MOTOR_COUNT], goal = new float[MOTOR_COUNT];
  float[] load = new float[MOTOR_COUNT], peak = new float[MOTOR_COUNT];
  int[] over = new int[MOTOR_COUNT], samples = new int[MOTOR_COUNT], torque = new int[MOTOR_COUNT];
  boolean[] on = new boolean[MOTOR_COUNT], fitted = new boolean[MOTOR_COUNT];
  boolean manip, anim, drag, hasPeak;

  String toJson() {
    StringBuilder b = new StringBuilder();
    b.append("{\"t\":").append(ms).append(",\"manip\":").append(manip).append(",\"anim\":").append(anim)
     .append(",\"drag\":").append(drag).append(",\"has_peak\":").append(hasPeak).append(",\"motors\":[");
    for (int i = 0; i < MOTOR_COUNT; i++) {
      if (i > 0) b.append(',');
      b.append("{\"id\":").append(displayId(i + 2)).append(",\"fitted\":").append(fitted[i])
       .append(",\"angle\":").append(f2(angle[i])).append(",\"goal\":").append(f2(goal[i]))
       .append(",\"load\":").append(f1(load[i])).append(",\"peak\":").append(f1(peak[i]))
       .append(",\"over\":").append(over[i]).append(",\"samples\":").append(samples[i])
       .append(",\"torque\":").append(torque[i]).append(",\"on\":").append(on[i]).append('}');
    }
    return b.append("]}").toString();
  }
}

TouchFrame touchLastFrame = null;

// Built on the drawing thread by touchUpdate() (Touch.pde), once per load reading.
TouchFrame touchBuildFrame(float[] loads, long now) {
  TouchFrame f = new TouchFrame();
  f.ms = now;
  f.manip = manipulationMode;
  f.anim = aiAnimating;
  f.drag = motorsUserDragging;
  float[] pk = touchPeakPct, ov = touchPeakOver, sm = touchPeakSamples;
  f.hasPeak = pk != null && ov != null;
  for (int i = 0; i < MOTOR_COUNT; i++) {
    f.fitted[i] = rowActive(i + 2);
    f.angle[i] = motorActualDeg[i];
    f.goal[i] = motorLastSentDeg[i];
    f.load[i] = loads == null ? 0 : loads[i];
    f.peak[i] = f.hasPeak ? max(pk[i], f.load[i]) : f.load[i];
    f.over[i] = f.hasPeak ? round(ov[i]) : -1;
    f.samples[i] = f.hasPeak && sm != null ? round(sm[i]) : -1;
    f.torque[i] = motorTorquePct[i];
    f.on[i] = motorPowerOn(i);
  }
  return f;
}

// ---------------------------------------------------------------------
//  Peak-hold from the firmware (read by the reader thread, Motors.pde)
// ---------------------------------------------------------------------
volatile float[] touchPeakPct = null, touchPeakOver = null, touchPeakSamples = null;
volatile Boolean touchPeakSupported = null; // null = not known yet
int touchPeakMisses = 0;
int touchPeakThresholdSent = -1;

// Called right after the load read, before the reading is handed on.
void touchReadPeaks() {
  if (touchPeakSupported != null && !touchPeakSupported) return;
  int thr = round(constrain(TOUCH_LOAD_PCT, 0, 100));
  if (touchPeakSupported != null && thr != touchPeakThresholdSent) {
    sendSerialBytes(233, 0, thr);               // PEAK_THRESHOLD - samples counted at/over this load
    touchPeakThresholdSent = thr;
  }
  float[] pk = readAllMotorValues(235, 10.0, 150);
  float[] ct = pk == null ? null : readAllMotorValues(234, 1.0, 150);
  if (pk == null || ct == null) {
    if (touchPeakSupported == null && ++touchPeakMisses >= 3) {
      touchPeakSupported = false;
      println("Touch: the Arduino doesn't answer the peak-hold read (235) - older firmware. "
        + "Short taps may be missed; upload firmware/lineform-ai/lineform-ai.ino.");
    }
    return;
  }
  if (touchPeakSupported == null) println("Touch: firmware peak-hold on (short taps between readings are caught).");
  touchPeakSupported = true;
  float[] over = new float[MOTOR_COUNT], smp = new float[MOTOR_COUNT];
  for (int i = 0; i < MOTOR_COUNT; i++) {
    int v = round(ct[i]);
    over[i] = v < 0 ? 0 : v % 256;
    smp[i] = v < 0 ? 0 : v / 256;
  }
  touchPeakPct = pk;
  touchPeakOver = over;
  touchPeakSamples = smp;
}

// ---------------------------------------------------------------------
//  Classifier slot
// ---------------------------------------------------------------------
interface TouchClassifier {
  void update(TouchFrame f);
  String state(int i);   // per motor: NONE / TAP / HOLD / SWING
  String arm();          // whole arm
  int armMotor();        // chain index of the main motor (-1 none)
  boolean live();        // giving answers right now
  String name();
}

// The condition-based detector (Touch.pde) - always runs, also as the fallback.
class RuleClassifier implements TouchClassifier {
  public void update(TouchFrame f) { touchRulesUpdate(f); }
  public String state(int i) { return touchRuleState(i); }
  public String arm() { return touchLabel; }
  public int armMotor() { return touchMotor; }
  public boolean live() { return true; }
  public String name() { return "rules"; }
}

// External model over local UDP (one JSON line each way).
// Expected answer: {"t": <frame t>, "arm": "HOLD", "arm_motor": <motor id or -1>,
//                   "motors": ["NONE", "HOLD", ...]}   (motors in chain order, base first)
class ModelClassifier implements TouchClassifier {
  DatagramSocket out, in;
  InetAddress host;
  volatile String[] states = new String[MOTOR_COUNT];
  volatile String armState = "NONE";
  volatile int armIdx = -1;
  volatile long lastAnswerMs = -100000;
  boolean warned = false;

  ModelClassifier() {
    for (int i = 0; i < MOTOR_COUNT; i++) states[i] = "NONE";
    try {
      host = InetAddress.getByName("127.0.0.1");
      out = new DatagramSocket();
      in = new DatagramSocket(MODEL_PORT_IN);
      Thread t = new Thread(new Runnable() { public void run() { listen(); } });
      t.setDaemon(true);
      t.start();
      println("Touch model link: frames -> UDP " + MODEL_PORT_OUT + ", answers <- UDP " + MODEL_PORT_IN);
    } catch (Exception e) {
      println("Touch model link could not open its UDP ports (" + e.getMessage() + ") - using the rules.");
    }
  }

  public void update(TouchFrame f) {
    if (out == null) return;
    try {
      byte[] b = (f.toJson() + "\n").getBytes("UTF-8");
      out.send(new DatagramPacket(b, b.length, host, MODEL_PORT_OUT));
    } catch (Exception e) { /* model not running - live() goes false */ }
    if (!live() && !warned && millis() > MODEL_TIMEOUT_MS * 5) {
      warned = true;
      println("Touch model isn't answering on UDP " + MODEL_PORT_IN + " - showing the rules until it does.");
    }
  }

  void listen() {
    byte[] buf = new byte[8192];
    while (true) {
      try {
        DatagramPacket p = new DatagramPacket(buf, buf.length);
        in.receive(p);
        JSONObject j = parseJSONObject(new String(p.getData(), 0, p.getLength(), "UTF-8").trim());
        if (j == null) continue;
        String[] s = new String[MOTOR_COUNT];
        for (int i = 0; i < MOTOR_COUNT; i++) s[i] = "NONE";
        if (j.hasKey("motors")) {
          JSONArray a = j.getJSONArray("motors");
          for (int i = 0; i < MOTOR_COUNT && i < a.size(); i++) s[i] = a.getString(i).toUpperCase();
        }
        states = s;
        armState = j.hasKey("arm") ? j.getString("arm").toUpperCase() : "NONE";
        int id = j.hasKey("arm_motor") ? j.getInt("arm_motor") : -1;
        armIdx = -1;
        for (int i = 0; i < MOTOR_COUNT; i++) if (displayId(i + 2) == id) armIdx = i;
        if (!live() && warned) println("Touch model answering again.");
        lastAnswerMs = millis();
        warned = false;
      } catch (Exception e) {
        delay(50);
      }
    }
  }

  public String state(int i) { return states[i]; }
  public String arm() { return armState; }
  public int armMotor() { return armIdx; }
  public boolean live() { return millis() - lastAnswerMs < MODEL_TIMEOUT_MS; }
  public String name() { return "model"; }
}

RuleClassifier touchRules = new RuleClassifier();
ModelClassifier touchModel = null;

// The classifier everything should read.
TouchClassifier touchActive() {
  if (touchModel != null && touchModel.live()) return touchModel;
  return touchRules;
}

// Called by touchUpdate() for every new frame.
void touchClassify(TouchFrame f) {
  touchLastFrame = f;
  touchRules.update(f);
  if (TOUCH_CLASSIFIER.equals("model")) {
    if (touchModel == null) touchModel = new ModelClassifier();
    touchModel.update(f);
  }
  touchRecordFrame(f);
}

// ---------------------------------------------------------------------
//  Recorder + prompted trials
// ---------------------------------------------------------------------
PrintWriter touchRecWriter = null;
int touchRecRows = 0;
int touchTrialNo = 0;
String touchTrialLabel = null;    // label of the running trial (null = none)
Textfield touchMotorsInput;       // MOTORS box (motor IDs for the next trial)
boolean[] touchTrialMotors = new boolean[MOTOR_COUNT]; // motors of the running trial (fixed when it starts)
boolean touchTrialAny = true;     // no motor given: which motor is unknown
long touchTrialStartMs = 0;

// "-" = get-ready phase, a label during the trial window, NONE otherwise.
String touchCurrentLabel(long now) {
  if (touchTrialLabel == null) return "NONE";
  long t = now - touchTrialStartMs;
  if (t < TRIAL_READY_MS) return "-";
  if (t < TRIAL_READY_MS + trialMs(touchTrialLabel)) return touchTrialLabel;
  touchTrialLabel = null;
  println("Touch trial " + touchTrialNo + " done.");
  return "NONE";
}

void touchRecStart() {
  String name = "logs/touch_" + year() + nf(month(), 2) + nf(day(), 2) + "_" + nf(hour(), 2) + nf(minute(), 2) + nf(second(), 2) + ".csv";
  touchRecWriter = createWriter(sketchPath(name));
  StringBuilder h = new StringBuilder("pc_ms,trial,label,label_motor,rule_arm,rule_motor,model_arm,model_motor,manip,anim,drag,has_peak");
  String[] cols = { "fitted", "angle", "goal", "load", "peak", "over", "samples", "torque", "on", "rule", "model", "label" };
  for (int i = 0; i < MOTOR_COUNT; i++) for (String c : cols) h.append(",m").append(displayId(i + 2)).append('_').append(c);
  touchRecWriter.println(h.toString());
  touchRecRows = 0;
  println("Touch recording: " + name);
}

void touchRecStop() {
  if (touchRecWriter == null) return;
  touchRecWriter.flush();
  touchRecWriter.close();
  touchRecWriter = null;
  touchTrialLabel = null;
  println("Touch recording closed (" + touchRecRows + " frames).");
}

void touchRecordFrame(TouchFrame f) {
  if (touchRecWriter == null) return;
  String label = touchCurrentLabel(f.ms);
  boolean m = touchModel != null && touchModel.live();
  StringBuilder r = new StringBuilder();
  int labelMotor = label.equals("NONE") ? -1 : touchFirstMotorId(touchTrialMotors, touchTrialAny);
  r.append(f.ms).append(',').append(label.equals("NONE") ? 0 : touchTrialNo).append(',').append(label).append(',').append(labelMotor)
   .append(',').append(touchRules.arm()).append(',').append(touchRules.armMotor() >= 0 ? displayId(touchRules.armMotor() + 2) : -1)
   .append(',').append(m ? touchModel.arm() : "").append(',').append(m && touchModel.armMotor() >= 0 ? displayId(touchModel.armMotor() + 2) : -1)
   .append(',').append(f.manip ? 1 : 0).append(',').append(f.anim ? 1 : 0).append(',').append(f.drag ? 1 : 0).append(',').append(f.hasPeak ? 1 : 0);
  for (int i = 0; i < MOTOR_COUNT; i++) {
    r.append(',').append(f.fitted[i] ? 1 : 0).append(',').append(f2(f.angle[i])).append(',').append(f2(f.goal[i]))
     .append(',').append(f1(f.load[i])).append(',').append(f1(f.peak[i])).append(',').append(f.over[i])
     .append(',').append(f.samples[i]).append(',').append(f.torque[i]).append(',').append(f.on[i] ? 1 : 0)
     .append(',').append(touchRules.state(i)).append(',').append(m ? touchModel.state(i) : "")
     .append(',').append(touchMotorLabel(label, i));
  }
  touchRecWriter.println(r.toString());
  if (++touchRecRows % 40 == 0) touchRecWriter.flush();
}

// Per-motor label (m<id>_label): what THIS motor was doing in the trial. Every
// motor of the trial gets the trial label, the others NONE; with no motor
// given (ANY) nobody knows which motor, so every motor gets "?" (left out of
// training). "-" = get-ready phase.
String touchMotorLabel(String label, int i) {
  if (label.equals("NONE")) return "NONE";
  if (label.equals("-")) return "-";
  if (touchTrialAny) return "?";
  return touchTrialMotors[i] ? label : "NONE";
}

// The MOTORS box -> which motors (chain index). Accepts "3, 7", "3 7", "3;7",
// "all"; unknown numbers are ignored. Empty / nothing valid = ANY (all false).
boolean[] touchParseMotors(String text) {
  boolean[] sel = new boolean[MOTOR_COUNT];
  if (text == null) return sel;
  String t = text.trim().toLowerCase();
  int n = min(ACTIVE_MOTORS, MOTOR_COUNT);
  if (t.equals("all")) { for (int i = 0; i < n; i++) sel[i] = true; return sel; }
  for (String part : t.split("[^0-9]+")) {
    if (part.length() == 0) continue;
    int id = Integer.parseInt(part);
    for (int i = 0; i < n; i++) if (displayId(i + 2) == id) sel[i] = true;
  }
  return sel;
}

boolean touchNoneSelected(boolean[] sel) {
  for (boolean b : sel) if (b) return false;
  return true;
}

int touchFirstMotorId(boolean[] sel, boolean any) {
  if (any) return -1;
  for (int i = 0; i < MOTOR_COUNT; i++) if (sel[i]) return displayId(i + 2);
  return -1;
}

String touchMotorText(boolean[] sel, boolean any) {
  if (any) return "ANY motor";
  String s = "";
  int count = 0;
  for (int i = 0; i < MOTOR_COUNT; i++) if (sel[i]) { s += (count++ == 0 ? "" : ", ") + displayId(i + 2); }
  return (count == 1 ? "motor " : "motors ") + s;
}

String touchMotorsText() { return touchMotorsInput == null ? "" : touchMotorsInput.getText(); }

boolean touchMotorsInputFocused() { return touchMotorsInput != null && touchMotorsInput.isFocus(); }

// Created from setup() (after the chat panel); placed by touchLayoutPanel().
void touchSetupPanel() {
  touchMotorsInput = cp5.addTextfield("Touch Motors")
    .setAutoClear(false)
    .setLabel("");
  touchMotorsInput.getCaptionLabel().setVisible(false);
  touchMotorsInput.setColorBackground(color(32, 40, 66));
  touchMotorsInput.setColorForeground(THEME_PANEL_EDGE);
  touchMotorsInput.setColorActive(THEME_CYAN);
  touchMotorsInput.setColorValueLabel(color(255));
  touchMotorsInput.setColorCursor(THEME_CYAN);
}

// Called from layoutResponsiveGUI() whenever the window size changes.
void touchLayoutPanel() {
  if (touchMotorsInput == null) return;
  positionControl("Touch Motors", trecBoxX(), TREC_Y2, trecBoxW(), TREC_H2);
  touchMotorsInput.setFont(uiFont(max(10, round(17 * uiScale))));   // scaled with the window, like the chat box
}

// Numbers with a '.' whatever the computer's language setting (CSV / JSON).
String f1(float x) { return String.format(java.util.Locale.US, "%.1f", x); }
String f2(float x) { return String.format(java.util.Locale.US, "%.2f", x); }

void touchStartTrial(String label) {
  if (touchRecWriter == null) return;
  touchTrialNo++;
  touchTrialLabel = label;
  touchTrialMotors = touchParseMotors(touchMotorsText());
  touchTrialAny = touchNoneSelected(touchTrialMotors);
  touchTrialStartMs = millis();
  println("Touch trial " + touchTrialNo + ": " + label + " on " + touchMotorText(touchTrialMotors, touchTrialAny) + " (get ready...)");
}

// ---- panel: top of the 3D view, left of LOAD COLORS ----
final float TREC_X = 640, TREC_Y = 14, TREC_H = 26;
final float TREC_REC_W = 70, TREC_BTN_W = 62, TREC_GAP = 4;
final String[] TREC_LABELS = { "TAP", "HOLD", "SWING" };

float trecBtnX(int k) { return TREC_X + TREC_REC_W + TREC_GAP + k * (TREC_BTN_W + TREC_GAP); }
float trecRight() { return trecBtnX(TREC_LABELS.length) - TREC_GAP; }
// second row: MOTORS  <  [ text box ]  >
final float TREC_Y2 = TREC_Y + TREC_H + 4, TREC_H2 = 30, TREC_MOTORS_LABEL_W = 70, TREC_ARROW_W = 28;
float trecPrevX() { return TREC_X + TREC_MOTORS_LABEL_W; }
float trecNextX() { return trecRight() - TREC_ARROW_W; }
float trecBoxX() { return trecPrevX() + TREC_ARROW_W + TREC_GAP; }
float trecBoxW() { return trecNextX() - TREC_GAP - trecBoxX(); }

// < / > : step through single motors and ANY, writing the result into the box.
// Starts from the first motor in the box (several motors -> that one, then on).
void touchStepMotor(int dir) {
  int n = min(ACTIVE_MOTORS, MOTOR_COUNT);
  boolean[] sel = touchParseMotors(touchMotorsText());
  int cur = -1;                                   // -1 = ANY
  for (int i = 0; i < MOTOR_COUNT; i++) if (sel[i]) { cur = i; break; }
  int v = cur + dir;
  if (v < -1) v = n - 1;
  if (v > n - 1) v = -1;
  if (touchMotorsInput != null) touchMotorsInput.setText(v < 0 ? "" : str(displayId(v + 2)));
}

boolean trecOverAt(float x, float w, float y) {
  return mouseX >= uiX(x) && mouseX <= uiX(x + w) && mouseY >= uiY(y) && mouseY <= uiY(y + TREC_H);
}
boolean trecOver(float x, float w) { return trecOverAt(x, w, TREC_Y); }

boolean touchPanelMouseOver() {
  return trecOver(TREC_X, trecRight() - TREC_X)
      || (mouseX >= uiX(TREC_X) && mouseX <= uiX(trecRight()) && mouseY >= uiY(TREC_Y2) && mouseY <= uiY(TREC_Y2 + TREC_H2));
}

boolean trecOverRow2(float x, float w) {
  return mouseX >= uiX(x) && mouseX <= uiX(x + w) && mouseY >= uiY(TREC_Y2) && mouseY <= uiY(TREC_Y2 + TREC_H2);
}



// Called from mousePressed(). Returns true if the panel was clicked.
boolean touchPanelMousePressed() {
  if (trecOverRow2(trecPrevX(), TREC_ARROW_W)) { touchStepMotor(-1); return true; }
  if (trecOverRow2(trecNextX(), TREC_ARROW_W)) { touchStepMotor(1); return true; }
  if (trecOver(TREC_X, TREC_REC_W)) {
    if (touchRecWriter == null) touchRecStart(); else touchRecStop();
    return true;
  }
  for (int k = 0; k < TREC_LABELS.length; k++) {
    if (trecOver(trecBtnX(k), TREC_BTN_W)) {
      if (touchRecWriter == null) println("Touch: press REC first, then a label to start a trial.");
      else if (touchTrialLabel == null) touchStartTrial(TREC_LABELS[k]);
      return true;
    }
  }
  return false;
}

void drawTouchPanel() {
  pushStyle();
  boolean rec = touchRecWriter != null;
  textFont(uiBoldFont(max(7, round(11 * uiScale))));
  textAlign(CENTER, CENTER);
  noStroke();
  // REC
  color recC = rec ? color(220, 40, 40) : THEME_CTRL_BG;
  fill(trecOver(TREC_X, TREC_REC_W) ? themeShade(recC, rec ? -0.15 : 0.25) : recC);
  rect(uiX(TREC_X), uiY(TREC_Y), TREC_REC_W * uiScale, TREC_H * uiScale, 6 * uiScale);
  fill(rec ? color(255) : THEME_TEXT);
  hudText(rec ? "STOP" : "REC", TREC_X + TREC_REC_W / 2.0, TREC_Y + TREC_H / 2.0);
  // label buttons
  for (int k = 0; k < TREC_LABELS.length; k++) {
    float x = trecBtnX(k);
    boolean running = TREC_LABELS[k].equals(touchTrialLabel);
    color c = running ? color(255, 170, 40) : THEME_CTRL_BG;
    fill(rec && trecOver(x, TREC_BTN_W) ? themeShade(c, 0.25) : c);
    rect(uiX(x), uiY(TREC_Y), TREC_BTN_W * uiScale, TREC_H * uiScale, 6 * uiScale);
    fill(rec ? (running ? color(20) : THEME_TEXT) : THEME_MUTED);
    hudText(TREC_LABELS[k], x + TREC_BTN_W / 2.0, TREC_Y + TREC_H / 2.0);
  }
  // MOTORS caption (the text box itself is a ControlP5 Textfield, drawn by cp5)
  textAlign(LEFT, CENTER);
  fill(THEME_TEXT);
  hudText("MOTORS", TREC_X, TREC_Y2 + TREC_H2 / 2.0);
  // < >  shortcut buttons on both sides of the box
  textAlign(CENTER, CENTER);
  for (int side = 0; side < 2; side++) {
    float x = side == 0 ? trecPrevX() : trecNextX();
    fill(trecOverRow2(x, TREC_ARROW_W) ? themeShade(THEME_CTRL_BG, 0.25) : THEME_CTRL_BG);
    rect(uiX(x), uiY(TREC_Y2), TREC_ARROW_W * uiScale, TREC_H2 * uiScale, 6 * uiScale);
    fill(THEME_TEXT);
    hudText(side == 0 ? "<" : ">", x + TREC_ARROW_W / 2.0, TREC_Y2 + TREC_H2 / 2.0);
  }

  // status line under the panel
  textFont(hudFont);
  hudTextSize(12);
  textAlign(LEFT, TOP);
  String status = null;
  if (rec) {
    long now = millis();
    String lab = touchTrialLabel == null ? "NONE" : touchCurrentLabel(now);
    if (touchTrialLabel != null && lab.equals("-")) {
      status = "Trial " + touchTrialNo + ": get ready to " + touchTrialLabel + " " + touchMotorText(touchTrialMotors, touchTrialAny) + "...";
      fill(255, 220, 0);
    } else if (touchTrialLabel != null) {
      float left = (TRIAL_READY_MS + trialMs(touchTrialLabel) - (now - touchTrialStartMs)) / 1000.0;
      status = "Trial " + touchTrialNo + ": " + touchTrialLabel + " " + touchMotorText(touchTrialMotors, touchTrialAny) + " NOW  (" + nf(max(0, left), 1, 1) + " s)";
      fill(255, 170, 40);
    } else {
      boolean[] next = touchParseMotors(touchMotorsText());
      status = "Recording " + touchRecRows + " frames - next trial on " + touchMotorText(next, touchNoneSelected(next))
        + " - click a label to start it";
      fill(THEME_MUTED);
    }
  }
  if (status != null) hudText(status, TREC_X, TREC_Y2 + TREC_H2 + 4);
  popStyle();
}
