# Touch detection – how it works

Simplified overview (`flowchart_simple.png`):

![Simplified flowchart](flowchart_simple.png)

Detailed version below. Two diagrams: **1** is what runs today, **2** is the planned machine-learning pipeline. They render on GitHub, or in VS Code with a Mermaid preview extension.

## 1. Today

```mermaid
flowchart TD
    subgraph ARM["Arm"]
        M["11 Dynamixel motors<br/>IDs 2 (base) .. 12 (tip)"]
    end

    subgraph FW["Firmware – lineform-ai.ino (57600 baud bus)"]
        BG["Between commands:<br/>read ONE motor's current at a time<br/>(each motor ~18x per second)"]
        PK["Peak-hold per motor:<br/>highest load since last asked,<br/>samples over the threshold"]
        RD["Answers the GUI's reads:<br/>250 angles, 248 loads,<br/>235 peaks, 234 counts"]
        HH["241 HOLD_HERE:<br/>goal = exact present position,<br/>torque off/on clears built-up push-back"]
        BG --> PK --> RD
    end

    subgraph GUI["GUI – Processing (Gui_3_0)"]
        RT["Reader thread, every ~240 ms:<br/>loads, then peaks, then angles"]
        FR["TouchFrame (TouchML.pde)<br/>per motor: angle, goal, load, peak,<br/>over, samples, torque, ON/OFF<br/>+ manip / anim / drag flags"]
        RU["Rules classifier (Touch.pde)<br/>load or peak >= 10%:<br/>>= 1 s = HOLD, shorter = TAP<br/>angle reverses 3x in 3 s = SWING"]
        SL{"touch_classifier<br/>= model and<br/>model answering?"}
        OUT["touchActive()<br/>info box: TOUCH: HOLD - motor 5"]
        HM["Hand-move hold (Motors.pde)<br/>push > 1.5 deg, then 3 still readings<br/>-> keep the new angle"]
        REC["Recorder panel<br/>REC + TAP / HOLD / SWING + MOTOR<br/>prompted trials"]
    end

    CSV[("gui/Gui_3_0/logs/<br/>touch_date_time.csv<br/>one row per frame + label + label_motor")]
    SRV["Model runner<br/>ml/touch_model_runner.py<br/>(local Python program)<br/>model set by MODEL_PATH"]

    M <-->|"bus"| BG
    M <-->|"bus"| RD
    RD -->|"USB serial"| RT
    RT --> FR
    RT --> HM
    HM -->|"241"| HH
    HH --> M
    FR --> RU
    FR -->|"JSON over UDP 50555<br/>(only if model selected)"| SRV
    SRV -->|"states over UDP 50556"| SL
    RU --> SL
    SL -->|"yes: model"| OUT
    SL -->|"no: rules (fallback)"| OUT
    FR --> REC
    REC --> CSV
```

## 2. Planned machine-learning pipeline

```mermaid
flowchart TD
    subgraph COLLECT["A. Collect labelled data (only for training)"]
        R1["Prompted trials with the recorder<br/>(TAP / HOLD / SWING + which motor)"]
        R2["Free use of the arm,<br/>labelled afterwards (e.g. from video)"]
        SYN["ml/sample_data/make_synthetic_touch_data.py<br/>synthetic sample, for testing the code only"]
        LOGS[("logs/touch_*.csv<br/>one file per REC session")]
        SAMPLE[("ml/sample_data/touch_synthetic.csv")]
        R1 --> LOGS
        R2 --> LOGS
        SYN --> SAMPLE
    end

    subgraph TRAIN["B. Train (Python, offline)"]
        LOAD["Load every CSV<br/>tag rows with their session"]
        CLEAN["Drop get-ready rows (label '-')<br/>and Manipulation-mode rows"]
        WIN["Cut ~2 s windows per motor,<br/>never across sessions"]
        FEAT["Features per window<br/>(shared feature code):<br/>load / peak stats, angle change,<br/>reversals, neighbour motors ..."]
        FIT["Train a model<br/>(e.g. scikit-learn forest)"]
        TEST["Test on held-out SESSIONS<br/>(not random rows)"]
        LOAD --> CLEAN --> WIN --> FEAT --> FIT --> TEST
    end

    subgraph MODELS["C. ml/model_files/"]
        MF[("name.pt (PyTorch weights)<br/>+ name.json<br/>(labels, features, window, test results)")]
    end

    subgraph LIVE["D. Live use (passive – no prompts)"]
        GUI2["GUI sends every frame<br/>(touch_classifier = model)"]
        SRV2["Model runner<br/>touch_model_runner.py (local)<br/>keeps last 10 frames (~2.4 s),<br/>same feature code -> model"]
        ANS["State per motor + whole arm<br/>NONE / TAP / HOLD / SWING"]
        SHOW["GUI shows it (info box);<br/>later: reactions, agents"]
        FB["Model runner stopped or silent > 1 s<br/>-> GUI falls back to the rules"]
        GUI2 -->|"UDP 50555"| SRV2 --> ANS -->|"UDP 50556"| SHOW
        GUI2 -.-> FB
    end

    LOGS --> LOAD
    SAMPLE -.->|"to test the pipeline"| LOAD
    TEST --> MF
    MF -->|"MODEL_PATH in the runner<br/>(relative path, loaded at start)"| SRV2
    SHOW -.->|"new recordings -> retrain -> touch_vN+1"| R1
```

## Notes

- **Firmware stays a sensor.** It only measures. All detection runs in the GUI (rules) or the model runner (model).
- **"Model runner" is not a server on the internet.** It is a small Python program on the same computer as the GUI; they exchange frames and answers through local UDP ports (127.0.0.1).
- **Same frame everywhere.** The GUI builds one frame per reading and sends it to the rules, the model and the recorder. Training data and live input therefore have the same format.
- **Labels are only needed for training.** The prompts (get ready / NOW) exist only to collect labelled data; the finished model detects interactions passively.
- **Built:** `ml/train_touch_model.py` (PyTorch) trains and saves to `ml/model_files/`; `ml/touch_features.py` holds the shared feature code.
- **Built:** `touch_model_runner.py` loads the model file set by `MODEL_PATH` at its top (a path relative to `ml/`, e.g. `model_files/sample_model.pt`; `--model` overrides it for one run), and falls back to a placeholder rule if there is none.
