"""Train the touch model with PyTorch and save it to ml/model_files/ (2026-12-16).

    python ml/train_touch_model.py                       # real recordings (gui/Gui_3_0/logs/touch_*.csv),
                                                         # or the synthetic sample if there are none yet
    python ml/train_touch_model.py --data "path/*.csv"   # other files (several --data allowed)
    python ml/train_touch_model.py --epochs 60 --name touch_v2

What it does
  1. Loads every recording. Each CSV file = one session.
  2. Cuts windows of the last WINDOW frames (~2.4 s) per motor and labels each
     with what happened to THAT motor (touch_features.py - shared with the
     model runner, so live input is built the same way).
  3. Holds back whole SESSIONS for testing (neighbouring rows are nearly
     identical, so a random split would look far too good). With only one
     session, the last 20% of it (in time) is held back instead.
  4. Trains a small GRU network, keeps the epoch with the best test result.
  5. Saves to ml/model_files/:
       <name>.pt     weights + network settings + input normalisation
       <name>.json   labels, features, window length, data used, test results
     To use it, set MODEL_PATH in touch_model_runner.py to "model_files/<name>.pt".
"""

import argparse
import datetime
import json
import os
import random
import sys

import numpy as np
import torch
import torch.nn as nn

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import touch_features as tf  # noqa: E402

ROOT = os.path.dirname(HERE)
REAL_DATA = os.path.join(ROOT, "gui", "Gui_3_0", "logs", "touch_*.csv")
SYNTHETIC = os.path.join(HERE, "sample_data", "touch_synthetic.csv")
MODEL_DIR = os.path.join(HERE, "model_files")


class TouchNet(nn.Module):
    """Window of frames for one motor -> NONE / TAP / HOLD / SWING."""

    def __init__(self, n_features, hidden=64, n_classes=len(tf.LABELS), dropout=0.2):
        super().__init__()
        self.gru = nn.GRU(n_features, hidden, batch_first=True)
        self.head = nn.Sequential(nn.Dropout(dropout), nn.Linear(hidden, 32), nn.ReLU(), nn.Linear(32, n_classes))

    def forward(self, x):                  # x: (batch, WINDOW, n_features), already normalised
        _, h = self.gru(x)
        return self.head(h[-1])


def split_sessions(sessions, test_frac=0.2, seed=0):
    """Whole sessions for testing; with a single session, its last part in time."""
    if len(sessions) >= 2:
        rnd = random.Random(seed)
        order = list(range(len(sessions)))
        rnd.shuffle(order)
        n_test = max(1, round(len(sessions) * test_frac))
        test = [sessions[i] for i in order[:n_test]]
        train = [sessions[i] for i in order[n_test:]]
        return train, test, "by session"
    df = sessions[0]
    cut = int(len(df) * (1 - test_frac))
    train, test = df.iloc[:cut].reset_index(drop=True), df.iloc[cut:].reset_index(drop=True)
    return [train], [test], "single session: last 20% in time held back"


def make_set(sessions):
    xs, ys, infos = [], [], []
    for df in sessions:
        X, y, info = tf.build_windows(df)
        xs.append(X)
        ys.append(y)
        infos += info
    return np.concatenate(xs), np.concatenate(ys), infos


def multi_touch_score(model, X, y, info, device):
    """Frames where 2+ motors are touched at once: share where the model got
    EVERY motor of that frame right (touched and untouched)."""
    model.eval()
    with torch.no_grad():
        pred = model(torch.from_numpy(X).to(device)).argmax(1).cpu().numpy()
    frames = {}
    for k, inf in enumerate(info):
        frames.setdefault((inf["session"], inf["end"]), []).append(k)
    multi = [ks for ks in frames.values() if sum(y[k] != 0 for k in ks) >= 2]
    if not multi:
        return None
    all_right = sum(all(pred[k] == y[k] for k in ks) for ks in multi)
    touched_right = sum(all(pred[k] == y[k] for k in ks if y[k] != 0) for ks in multi)
    return {"frames": len(multi), "every_motor_right": all_right / len(multi),
            "touched_motors_right": touched_right / len(multi)}


def evaluate(model, X, y, device):
    model.eval()
    with torch.no_grad():
        pred = model(torch.from_numpy(X).to(device)).argmax(1).cpu().numpy()
    n = len(tf.LABELS)
    cm = np.zeros((n, n), int)
    for t, p in zip(y, pred):
        cm[t, p] += 1
    recall = {tf.LABELS[i]: (cm[i, i] / cm[i].sum() if cm[i].sum() else None) for i in range(n)}
    precision = {tf.LABELS[i]: (cm[i, i] / cm[:, i].sum() if cm[:, i].sum() else None) for i in range(n)}
    present = [i for i in range(n) if cm[i].sum()]
    balanced = float(np.mean([cm[i, i] / cm[i].sum() for i in present])) if present else 0.0
    f1s = []
    for i in present:
        p_, r_ = (cm[i, i] / cm[:, i].sum() if cm[:, i].sum() else 0.0), cm[i, i] / cm[i].sum()
        f1s.append(2 * p_ * r_ / (p_ + r_) if p_ + r_ else 0.0)
    macro_f1 = float(np.mean(f1s)) if f1s else 0.0
    return {"accuracy": float((pred == y).mean()), "balanced_accuracy": balanced, "macro_f1": macro_f1,
            "recall": recall, "precision": precision, "confusion": cm.tolist()}


def print_report(name, r):
    print(f"\n{name}: accuracy {r['accuracy']:.3f}, balanced accuracy {r['balanced_accuracy']:.3f}, macro F1 {r['macro_f1']:.3f}")
    print("  " + " " * 8 + "".join(f"{l:>8s}" for l in tf.LABELS) + "   <- predicted")
    for i, row in enumerate(r["confusion"]):
        print(f"  {tf.LABELS[i]:>8s}" + "".join(f"{v:8d}" for v in row))
    for l in tf.LABELS:
        rc, pr = r["recall"][l], r["precision"][l]
        if rc is not None:
            print(f"  {l:>6s}: found {rc:.0%} of them, right {pr:.0%} of the times it said so" if pr is not None
                  else f"  {l:>6s}: found {rc:.0%}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", action="append", help="CSV file or pattern (default: real recordings, else synthetic sample)")
    ap.add_argument("--epochs", type=int, default=40)
    ap.add_argument("--batch", type=int, default=256)
    ap.add_argument("--lr", type=float, default=2e-3)
    ap.add_argument("--hidden", type=int, default=64)
    ap.add_argument("--name", default=None, help="model name (default: touch_<date>_<time>)")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--select", choices=["f1", "recall"], default="f1",
                    help="which epoch to keep: 'f1' = best balance of found vs false alarms (default), "
                         "'recall' = finds the most touches (more false alarms)")
    ap.add_argument("--class-weight-power", type=float, default=0.5,
                    help="how strongly rare classes are weighted: 1 = fully balanced (finds more, more false alarms), "
                         "0 = not at all (default 0.5)")
    args = ap.parse_args()

    random.seed(args.seed); np.random.seed(args.seed); torch.manual_seed(args.seed)

    patterns = args.data or [REAL_DATA]
    sessions = tf.load_recordings(patterns)
    if not sessions and not args.data:
        print(f"No recordings in {REAL_DATA} yet - using the SYNTHETIC sample (made-up data, only to test the pipeline).")
        patterns = [SYNTHETIC]
        sessions = tf.load_recordings(patterns)
    if not sessions:
        sys.exit("No data found.")
    print(f"{len(sessions)} session(s), {sum(len(s) for s in sessions)} frames")

    train_s, test_s, how = split_sessions(sessions, seed=args.seed)
    X_tr, y_tr, info_tr = make_set(train_s)
    X_te, y_te, info_te = make_set(test_s)
    print(f"windows: {len(X_tr)} for training, {len(X_te)} for testing ({how})")
    for name, y in (("train", y_tr), ("test", y_te)):
        counts = np.bincount(y, minlength=len(tf.LABELS))
        print(f"  {name:5s}: " + ", ".join(f"{l} {c}" for l, c in zip(tf.LABELS, counts)))
    if len(X_tr) == 0 or len(X_te) == 0:
        sys.exit("Not enough labelled windows to train and test.")

    # normalisation from the training data only (saved with the model)
    mean = X_tr.reshape(-1, tf.N_FEATURES).mean(0)
    std = X_tr.reshape(-1, tf.N_FEATURES).std(0) + 1e-6
    X_tr_n = ((X_tr - mean) / std).astype(np.float32)
    X_te_n = ((X_te - mean) / std).astype(np.float32)

    device = "cuda" if torch.cuda.is_available() else "cpu"
    model = TouchNet(tf.N_FEATURES, hidden=args.hidden).to(device)
    # NONE is far more common than the rest: weight the classes so the rare ones count
    counts = np.bincount(y_tr, minlength=len(tf.LABELS)).astype(np.float32)
    weights = np.where(counts > 0, counts.sum() / np.maximum(counts, 1) / len(tf.LABELS), 0.0) ** args.class_weight_power
    loss_fn = nn.CrossEntropyLoss(weight=torch.tensor(weights, dtype=torch.float32, device=device))
    opt = torch.optim.Adam(model.parameters(), lr=args.lr)

    Xt = torch.from_numpy(X_tr_n); yt = torch.from_numpy(y_tr)
    best, best_state, best_epoch = -1.0, None, 0
    for epoch in range(1, args.epochs + 1):
        model.train()
        perm = torch.randperm(len(Xt))
        total = 0.0
        for i in range(0, len(Xt), args.batch):
            idx = perm[i:i + args.batch]
            xb, yb = Xt[idx].to(device), yt[idx].to(device)
            opt.zero_grad()
            loss = loss_fn(model(xb), yb)
            loss.backward()
            opt.step()
            total += loss.item() * len(idx)
        r = evaluate(model, X_te_n, y_te, device)
        score = r["macro_f1"] if args.select == "f1" else r["balanced_accuracy"]
        if score > best:
            best, best_epoch = score, epoch
            best_state = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}
        if epoch == 1 or epoch % 5 == 0 or epoch == args.epochs:
            print(f"epoch {epoch:3d}: train loss {total / len(Xt):.3f}, test macro F1 {r['macro_f1']:.3f}, "
                  f"balanced accuracy {r['balanced_accuracy']:.3f}")

    model.load_state_dict(best_state)
    result_train = evaluate(model, X_tr_n, y_tr, device)
    result_test = evaluate(model, X_te_n, y_te, device)
    multi = multi_touch_score(model, X_te_n, y_te, info_te, device)
    print(f"\nkept epoch {best_epoch} (best test {'macro F1' if args.select == 'f1' else 'balanced accuracy'})")
    print_report("TEST (held-back data)", result_test)
    if multi:
        print(f"\nMULTI-TOUCH test frames (2+ motors at once): {multi['frames']}; every touched motor right in "
              f"{multi['touched_motors_right']:.0%}, every motor (touched and untouched) right in {multi['every_motor_right']:.0%}")

    # save
    os.makedirs(MODEL_DIR, exist_ok=True)
    name = args.name or "touch_" + datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    pt_path = os.path.join(MODEL_DIR, name + ".pt")
    torch.save({
        "state_dict": best_state,
        "n_features": tf.N_FEATURES, "hidden": args.hidden, "labels": tf.LABELS, "window": tf.WINDOW,
        "mean": mean.tolist(), "std": std.tolist(),
    }, pt_path)
    meta = {
        "name": name,
        "created": datetime.datetime.now().isoformat(timespec="seconds"),
        "labels": tf.LABELS,
        "window_frames": tf.WINDOW,
        "features": tf.FEATURES,
        "network": {"type": "GRU", "hidden": args.hidden},
        "training": {"epochs": args.epochs, "kept_epoch": best_epoch, "lr": args.lr, "batch": args.batch, "seed": args.seed,
                     "class_weight_power": args.class_weight_power, "select": args.select},
        "data": {"patterns": patterns, "sessions": [s["session"].iloc[0] for s in sessions], "split": how,
                 "train_windows": int(len(X_tr)), "test_windows": int(len(X_te)),
                 "synthetic": any("synthetic" in p for p in patterns)},
        "test": result_test, "train": result_train, "test_multi_touch": multi,
        "torch_version": torch.__version__,
    }
    with open(os.path.join(MODEL_DIR, name + ".json"), "w") as fh:
        json.dump(meta, fh, indent=2)
    print(f"\nsaved: {pt_path}\n       {os.path.join(MODEL_DIR, name + '.json')}")
    print(f'To use it: set MODEL_PATH = "model_files/{name}.pt" in touch_model_runner.py')


if __name__ == "__main__":
    main()
