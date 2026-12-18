"""Train MeasureAuditorCNN V3: Dedicated 3-head neural verifier for zoomed 48x64 notehead+left-accidental crops.
Head 1 (nh):  0=filled (quarter/8th/16th), 1=half (hollow+stem), 2=whole (hollow, no stem)
Head 2 (dot): 0=no dot, 1=augmented dot
Head 3 (acc): 0=none, 1=sharp (#), 2=flat (b), 3=natural (♮), 4=double-sharp (x), 5=double-flat (bb)
"""
import json
import os
import sys
import time
import cv2
import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from torch.utils.data import Dataset, DataLoader, WeightedRandomSampler

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_PATH = os.path.join(HERE, "data", "auditor_crops_v4.npz")
if not os.path.exists(DATA_PATH):
    DATA_PATH = os.path.join(HERE, "data", "auditor_crops_v3.npz")
if not os.path.exists(DATA_PATH):
    DATA_PATH = os.path.join(HERE, "data", "auditor_crops.npz")
CKPT_PATH = os.path.join(HERE, "auditor_net.pt")
LOG_PATH = os.path.join(HERE, "training_log_auditor.json")


class ResBlock(nn.Module):
    def __init__(self, c_in, c_out, stride=1):
        super().__init__()
        self.conv1 = nn.Conv2d(c_in, c_out, 3, stride=stride, padding=1, bias=False)
        self.bn1 = nn.BatchNorm2d(c_out)
        self.conv2 = nn.Conv2d(c_out, c_out, 3, stride=1, padding=1, bias=False)
        self.bn2 = nn.BatchNorm2d(c_out)
        self.short = nn.Sequential()
        if stride != 1 or c_in != c_out:
            self.short = nn.Sequential(
                nn.Conv2d(c_in, c_out, 1, stride=stride, bias=False),
                nn.BatchNorm2d(c_out),
            )

    def forward(self, x):
        h = F.relu(self.bn1(self.conv1(x)), inplace=True)
        h = self.bn2(self.conv2(h))
        return F.relu(h + self.short(x), inplace=True)


class MeasureAuditorCNN(nn.Module):
    """Fast, high-accuracy 3-head CNN on 48x64 zoomed notehead+accidental crops (~380K params, <2ms/note CPU)."""
    def __init__(self):
        super().__init__()
        self.stem = nn.Sequential(
            nn.Conv2d(1, 32, 3, stride=1, padding=1, bias=False),
            nn.BatchNorm2d(32),
            nn.ReLU(inplace=True),
        )
        self.layer1 = ResBlock(32, 48, stride=2)   # 24x32
        self.layer2 = ResBlock(48, 96, stride=2)   # 12x16
        self.layer3 = ResBlock(96, 128, stride=2)  # 6x8
        self.layer4 = ResBlock(128, 160, stride=2) # 3x4
        self.drop = nn.Dropout(0.20)
        # Preserve left/right spatial awareness by pooling into 1x2 (left half = accidental, right half = notehead+dot!)
        self.head_nh = nn.Linear(160 * 2, 3)
        self.head_dot = nn.Linear(160 * 2, 2)
        self.head_acc = nn.Linear(160 * 2, 6)

    def forward(self, x):
        h = self.stem(x)
        h = self.layer1(h)
        h = self.layer2(h)
        h = self.layer3(h)
        h = self.layer4(h)
        feat = F.adaptive_avg_pool2d(h, (1, 2)).flatten(1)
        feat = self.drop(feat)
        return self.head_nh(feat), self.head_dot(feat), self.head_acc(feat)


class AuditorDataset(Dataset):
    def __init__(self, X, nh, dot, acc, augment=False):
        self.X = X
        self.nh = nh
        self.dot = dot
        self.acc = acc
        self.augment = augment

    def __len__(self):
        return len(self.X)

    def __getitem__(self, idx):
        img = self.X[idx].copy()
        if self.augment:
            h, w = img.shape
            # Random small shift (±2px) + scale jitter (0.92..1.08) so real notehead localization jitter never hurts!
            if np.random.rand() < 0.65:
                dx = np.random.uniform(-2.5, 2.5)
                dy = np.random.uniform(-2.0, 2.0)
                sc = np.random.uniform(0.92, 1.08)
                ang = np.random.uniform(-1.5, 1.5)
                M = cv2.getRotationMatrix2D((w * 0.5, h * 0.5), ang, sc)
                M[0, 2] += dx
                M[1, 2] += dy
                img = cv2.warpAffine(img, M, (w, h), flags=cv2.INTER_LINEAR, borderValue=255)
            if np.random.rand() < 0.45:
                k = int(np.random.choice([3, 5]))
                img = cv2.GaussianBlur(img, (k, k), np.random.uniform(0.4, 1.45))
            if np.random.rand() < 0.25:
                # Fuzzy low-res scan simulation
                sc_b = np.random.uniform(0.55, 0.78)
                sm = cv2.resize(img, (max(8, int(w * sc_b)), max(8, int(h * sc_b))), interpolation=cv2.INTER_AREA)
                img = cv2.resize(sm, (w, h), interpolation=cv2.INTER_CUBIC)
            x = (255.0 - img.astype(np.float32)) / 255.0
            if np.random.rand() < 0.50:
                x = np.clip(x * np.random.uniform(0.75, 1.25) + np.random.uniform(-0.04, 0.04), 0.0, 1.0)
            if np.random.rand() < 0.25:
                x = np.clip(x + np.random.normal(0.0, 0.03, size=x.shape).astype(np.float32), 0.0, 1.0)
        else:
            x = (255.0 - img.astype(np.float32)) / 255.0
        return (
            torch.from_numpy(x[None, :, :]),
            torch.tensor(int(self.nh[idx]), dtype=torch.long),
            torch.tensor(int(self.dot[idx]), dtype=torch.long),
            torch.tensor(int(self.acc[idx]), dtype=torch.long),
        )


def train_auditor(epochs=26, batch_size=64, lr=1.2e-3):
    d = np.load(DATA_PATH)
    X, nh, dot, acc = d["X"], d["nh"], d["dot"], d["acc"]
    n = len(X)
    print(f"Loaded {n} auditor crops from {DATA_PATH}", flush=True)

    rng = np.random.default_rng(2026)
    perm = rng.permutation(n)
    n_val = max(400, int(n * 0.12))
    val_idx = perm[:n_val]
    tr_idx = perm[n_val:]

    tr_ds = AuditorDataset(X[tr_idx], nh[tr_idx], dot[tr_idx], acc[tr_idx], augment=True)
    val_ds = AuditorDataset(X[val_idx], nh[val_idx], dot[val_idx], acc[val_idx], augment=False)

    # Balanced sample weights (oversample half/whole notes, dotted notes, and #/b/♮/x/bb accidentals!)
    tr_w = np.ones(len(tr_idx), dtype=np.float64)
    tr_w[nh[tr_idx] == 1] *= 2.5
    tr_w[nh[tr_idx] == 2] *= 4.0
    tr_w[dot[tr_idx] == 1] *= 2.2
    tr_w[acc[tr_idx] > 0] *= 2.2
    tr_w[acc[tr_idx] >= 4] *= 3.0
    samples_per_ep = max(len(tr_idx), 12000)
    sampler = WeightedRandomSampler(torch.from_numpy(tr_w), num_samples=samples_per_ep, replacement=True)

    tr_loader = DataLoader(tr_ds, batch_size=batch_size, sampler=sampler, num_workers=0)
    val_loader = DataLoader(val_ds, batch_size=batch_size, shuffle=False, num_workers=0)

    model = MeasureAuditorCNN()
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=2e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=epochs)

    w_nh = torch.tensor([1.0, 2.0, 2.8])
    w_dot = torch.tensor([1.0, 2.2])
    w_acc = torch.tensor([1.0, 2.0, 2.0, 2.2, 2.6, 2.6])

    history = []
    best_combo = 0.0
    t_start = time.time()

    for ep in range(1, epochs + 1):
        t0 = time.time()
        model.train()
        tr_loss = 0.0
        for bx, b_nh, b_dot, b_acc in tr_loader:
            opt.zero_grad()
            o_nh, o_dot, o_acc = model(bx)
            loss = (
                F.cross_entropy(o_nh, b_nh, weight=w_nh, label_smoothing=0.02)
                + 0.85 * F.cross_entropy(o_dot, b_dot, weight=w_dot, label_smoothing=0.02)
                + 1.35 * F.cross_entropy(o_acc, b_acc, weight=w_acc, label_smoothing=0.02)
            )
            loss.backward()
            opt.step()
            tr_loss += loss.item() * bx.size(0)
        sched.step()
        tr_loss /= max(1, samples_per_ep)

        model.eval()
        val_loss = 0.0
        nh_ok = dot_ok = acc_ok = 0
        acc_pos_ok = acc_pos_tot = 0
        half_ok = half_tot = 0
        tot = 0
        with torch.no_grad():
            for bx, b_nh, b_dot, b_acc in val_loader:
                o_nh, o_dot, o_acc = model(bx)
                loss = (
                    F.cross_entropy(o_nh, b_nh, weight=w_nh)
                    + 0.7 * F.cross_entropy(o_dot, b_dot, weight=w_dot)
                    + 1.3 * F.cross_entropy(o_acc, b_acc, weight=w_acc)
                )
                val_loss += loss.item() * bx.size(0)
                p_nh = o_nh.argmax(1)
                p_dot = o_dot.argmax(1)
                p_acc = o_acc.argmax(1)
                nh_ok += (p_nh == b_nh).sum().item()
                dot_ok += (p_dot == b_dot).sum().item()
                acc_ok += (p_acc == b_acc).sum().item()
                m_ap = b_acc > 0
                acc_pos_ok += (p_acc[m_ap] == b_acc[m_ap]).sum().item()
                acc_pos_tot += m_ap.sum().item()
                m_hf = b_nh == 1
                half_ok += (p_nh[m_hf] == b_nh[m_hf]).sum().item()
                half_tot += m_hf.sum().item()
                tot += bx.size(0)

        val_loss /= max(1, tot)
        nh_acc = 100.0 * nh_ok / max(1, tot)
        dot_acc = 100.0 * dot_ok / max(1, tot)
        acc_acc = 100.0 * acc_ok / max(1, tot)
        acc_rec = 100.0 * acc_pos_ok / max(1, acc_pos_tot)
        half_rec = 100.0 * half_ok / max(1, half_tot)
        combo = 0.35 * nh_acc + 0.20 * dot_acc + 0.45 * acc_acc
        rec = {
            "epoch": ep,
            "tr_loss": round(tr_loss, 4),
            "val_loss": round(val_loss, 4),
            "nh_acc": round(nh_acc, 2),
            "half_recall": round(half_rec, 2),
            "dot_acc": round(dot_acc, 2),
            "acc_acc": round(acc_acc, 2),
            "acc_pos_recall": round(acc_rec, 2),
            "combo": round(combo, 2),
            "sec": round(time.time() - t0, 1),
        }
        history.append(rec)
        print(
            f"Auditor Ep {ep:2d}/{epochs} | loss={tr_loss:.4f}/{val_loss:.4f} | "
            f"nh={nh_acc:.1f}% (half={half_rec:.1f}%) | dot={dot_acc:.1f}% | "
            f"acc={acc_acc:.1f}% (#/b/♮={acc_rec:.1f}%) | {rec['sec']}s",
            flush=True,
        )
        if combo >= best_combo:
            best_combo = combo
            torch.save(model.state_dict(), CKPT_PATH)

    summary = {
        "n_total": int(n),
        "n_train": int(len(tr_idx)),
        "n_val": int(len(val_idx)),
        "epochs": epochs,
        "best_combo": round(best_combo, 2),
        "total_sec": round(time.time() - t_start, 1),
        "history": history,
    }
    with open(LOG_PATH, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)
    print(f"DONE MeasureAuditorCNN: best_combo={best_combo:.2f}% saved to {CKPT_PATH} ({summary['total_sec']}s)", flush=True)


if __name__ == "__main__":
    ep = int(sys.argv[1]) if len(sys.argv) > 1 else 26
    train_auditor(epochs=ep)
