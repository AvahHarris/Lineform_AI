"""Draws flowchart_simple.png (the one-page overview) next to this script.

Run:  python ml/ml_pipeline/make_flowchart_png.py      (needs matplotlib)
Edit the box texts below when the system changes, then run it again.
"""

import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch  # noqa: E402

plt.rcParams["font.family"] = "DejaVu Sans"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "flowchart_simple.png")

fig, ax = plt.subplots(figsize=(16, 8.0), dpi=150)
ax.set_xlim(-0.2, 15.2)
ax.set_ylim(-0.75, 7.75)
ax.axis("off")

W, H = 2.3, 1.05
BOX = {}
GREY = "#555"
BLUE, BLUE_E = "#dde9f7", "#5b8cc6"
PUR, PUR_E = "#ece0f7", "#8a5bb5"
PINK, PINK_E = "#f6e3ef", "#b5629b"


def box(key, x, y, text, fc, ec, dashed=False, w=W, h=H):
    ax.add_patch(FancyBboxPatch((x - w / 2, y - h / 2), w, h, boxstyle="round,pad=0.02,rounding_size=0.16",
                                fc=fc, ec=ec, lw=2, ls=(0, (5, 3)) if dashed else "-", zorder=3))
    ax.text(x, y, text, ha="center", va="center", fontsize=12, zorder=4, linespacing=1.35)
    BOX[key] = (x, y, w, h)


def side(k, s):
    x, y, w, h = BOX[k]
    return {"r": (x + w / 2, y), "l": (x - w / 2, y), "t": (x, y + h / 2), "b": (x, y - h / 2)}[s]


def arrow(p1, p2, color=GREY, dashed=False, rad=0.0):
    ax.add_patch(FancyArrowPatch(p1, p2, arrowstyle="-|>", mutation_scale=18, lw=2, color=color,
                                 ls=(0, (5, 3)) if dashed else "-", connectionstyle=f"arc3,rad={rad}", zorder=2))


def edge(a, b, sa, sb, color=GREY, dashed=False, rad=0.0):
    arrow(side(a, sa), side(b, sb), color, dashed, rad)


def label(x, y, text, color, ha="center", bg="white"):
    ax.text(x, y, text, ha=ha, va="center", fontsize=10.5, color=color, zorder=5,
            bbox=dict(fc=bg, ec="none", pad=1.5) if bg else None)


# bands
ax.add_patch(FancyBboxPatch((-0.1, 2.35), 15.2, 4.85, boxstyle="round,pad=0,rounding_size=0.25",
                            fc="#f3f7fc", ec="#bcd0ea", lw=1.5, zorder=0))
ax.add_patch(FancyBboxPatch((-0.1, -0.65), 15.2, 2.85, boxstyle="round,pad=0,rounding_size=0.25",
                            fc="#faf6fd", ec="#d8c6e8", lw=1.5, zorder=0))
ax.text(0.1, 6.95, "ARM + GUI", fontsize=15, color="#1d4e89", fontweight="bold", va="center")
ax.text(0.1, -0.42, "MACHINE LEARNING  (built - waiting for real recordings)", fontsize=15, color="#6a2c91",
        fontweight="bold", va="center")
ax.text(7.5, 7.55, "Lineform touch detection – simplified", fontsize=19, ha="center", va="center", fontweight="bold")

# arm + GUI
box("motors", 1.45, 4.75, "Motors\n11 joints, alternating\ndirections, both ends free", "#e8e8e8", "#888", w=2.8, h=1.25)
box("firmware", 4.35, 4.75, "Firmware\nload + angle\n(+ peak load)", BLUE, BLUE_E, h=1.25)
box("frame", 6.9, 4.75, "GUI frame\n~4 per second", BLUE, BLUE_E)
box("rules", 9.9, 5.85, "Rules (placeholder)\nload ≥ 10% → TAP / HOLD\nback-and-forth → SWING", "#fff3d6", "#d9a520", w=2.9, h=1.25)
box("state", 13.35, 4.75, "Touch state PER MOTOR\nany number at once\ne.g. HOLD m3, SWING m7", "#e3f4e1", "#5aa154", w=3.0, h=1.25)
box("recorder", 6.9, 3.1, "Recorder\ninteraction + motor\n(per-motor labels)", PINK, PINK_E, w=3.0, h=1.2)

# machine learning
box("csv", 2.3, 0.75, "Recordings\nlogs/touch_*.csv\n(+ synthetic sample\nfor testing the code)", "#ffffff", PINK_E, w=2.6, h=1.5)
box("train", 5.6, 0.75, "Train (PyTorch)\ntrain_touch_model.py", PUR, PUR_E)
box("model", 9.0, 0.75, "Model file\nml/model_files/*.pt", PUR, PUR_E)
box("runner", 12.75, 0.75, "Model runner (local)\nmodel set by MODEL_PATH", PUR, PUR_E, w=3.0)

edge("motors", "firmware", "r", "l")
edge("firmware", "frame", "r", "l")
edge("frame", "rules", "r", "l", rad=-0.12)
edge("frame", "recorder", "b", "t")
edge("rules", "state", "r", "l", rad=-0.12)
label(11.95, 5.65, "default", "#7a5a00")
edge("recorder", "csv", "b", "t", color=PINK_E)
label(3.75, 1.62, "saved", PINK_E, bg="#faf6fd")
edge("csv", "train", "r", "l", color=PUR_E)
edge("train", "model", "r", "l", color=PUR_E)
edge("model", "runner", "r", "l", color=PUR_E)

# optional model link: frames down to the runner, answers up to the touch state
y_line = 4.45
ax.plot([6.9 + W / 2, 11.75], [y_line, y_line], color=PUR_E, lw=2, ls=(0, (5, 3)), zorder=2)
arrow((11.75, y_line), (11.75, 0.75 + H / 2), PUR_E, dashed=True)
label(9.9, y_line - 0.22, "every frame (UDP)", PUR_E, bg=None)
sx = 13.45
arrow((sx, 0.75 + H / 2), (sx, 4.75 - 1.25 / 2), PUR_E, dashed=True)
label(sx + 0.15, 2.75, "model answer\n(rules if it stops)", PUR_E, ha="left", bg=None)

ax.text(15.0, -0.5, 'dashed = only with "touch_classifier": "model"', fontsize=10, color="#666", ha="right", va="center")
plt.savefig(OUT, bbox_inches="tight", facecolor="white")
print("saved", OUT)
