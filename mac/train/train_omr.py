"""Train a compact U-Net for pixel-level OMR symbol segmentation (61 classes)."""
import glob, os, sys, time
import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from torch.utils.data import Dataset, DataLoader

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")
NCLS = 61


class PatchDataset(Dataset):
    def __init__(self, shards):
        xs, ys = [], []
        for s in shards:
            d = np.load(s)
            if len(d["X"]) > 0:
                xs.append(d["X"])
                ys.append(d["Y"])
        self.X = np.concatenate(xs, axis=0)
        self.Y = np.concatenate(ys, axis=0)
        print(f"Loaded {len(self.X)} patches from {len(shards)} shards", flush=True)

    def __len__(self):
        return len(self.X)

    def __getitem__(self, idx):
        x = (255.0 - self.X[idx].astype(np.float32)) / 255.0  # ink = 1.0, paper = 0.0
        y = self.Y[idx].astype(np.int64)
        y[y >= NCLS] = 0
        return torch.from_numpy(x[None, :, :]), torch.from_numpy(y)


class ConvBlock(nn.Module):
    def __init__(self, cin, cout):
        super().__init__()
        self.net = nn.Sequential(
            nn.Conv2d(cin, cout, 3, padding=1, bias=False),
            nn.BatchNorm2d(cout),
            nn.ReLU(inplace=True),
            nn.Conv2d(cout, cout, 3, padding=1, bias=False),
            nn.BatchNorm2d(cout),
            nn.ReLU(inplace=True),
        )

    def forward(self, x):
        return self.net(x)


class TinyUNet(nn.Module):
    def __init__(self, ncls=NCLS):
        super().__init__()
        self.e1 = ConvBlock(1, 32)
        self.e2 = ConvBlock(32, 64)
        self.e3 = ConvBlock(64, 128)
        self.b = ConvBlock(128, 192)
        self.d3 = ConvBlock(192 + 128, 128)
        self.d2 = ConvBlock(128 + 64, 64)
        self.d1 = ConvBlock(64 + 32, 32)
        self.head = nn.Conv2d(32, ncls, 1)

    def forward(self, x):
        s1 = self.e1(x)
        s2 = self.e2(F.max_pool2d(s1, 2))
        s3 = self.e3(F.max_pool2d(s2, 2))
        b = self.b(F.max_pool2d(s3, 2))
        u3 = self.d3(torch.cat([F.interpolate(b, scale_factor=2, mode="bilinear", align_corners=False), s3], 1))
        u2 = self.d2(torch.cat([F.interpolate(u3, scale_factor=2, mode="bilinear", align_corners=False), s2], 1))
        u1 = self.d1(torch.cat([F.interpolate(u2, scale_factor=2, mode="bilinear", align_corners=False), s1], 1))
        return self.head(u1)


def train(epochs=12, batch_size=32, lr=1.5e-3):
    shards = sorted(glob.glob(os.path.join(DATA_DIR, "shard_*.npz")))
    if not shards:
        raise RuntimeError("No shard_*.npz found in " + DATA_DIR)

    ds = PatchDataset(shards)
    n_val = max(1, int(len(ds) * 0.08))
    n_tr = len(ds) - n_val
    tr_ds, val_ds = torch.utils.data.random_split(ds, [n_tr, n_val], generator=torch.Generator().manual_seed(42))

    tr_loader = DataLoader(tr_ds, batch_size=batch_size, shuffle=True, num_workers=0)
    val_loader = DataLoader(val_ds, batch_size=batch_size, shuffle=False, num_workers=0)

    weights = torch.ones(NCLS)
    weights[0] = 0.25   # bg
    weights[1] = 0.65   # staffline
    weights[2:] = 2.0   # musical symbols

    model = TinyUNet(NCLS)
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=epochs)

    best_val = 1e9
    ckpt_path = os.path.join(HERE, "omr_unet.pt")
    onnx_path = os.path.join(HERE, "omr_unet.onnx")

    for ep in range(1, epochs + 1):
        t0 = time.time()
        model.train()
        tr_loss = 0.0
        for bx, by in tr_loader:
            opt.zero_grad()
            logits = model(bx)
            loss = F.cross_entropy(logits, by, weight=weights)
            loss.backward()
            opt.step()
            tr_loss += loss.item() * bx.size(0)
        sched.step()
        tr_loss /= max(1, n_tr)

        model.eval()
        val_loss = 0.0
        sym_correct = 0
        sym_total = 0
        with torch.no_grad():
            for bx, by in val_loader:
                logits = model(bx)
                val_loss += F.cross_entropy(logits, by, weight=weights).item() * bx.size(0)
                pred = logits.argmax(1)
                mask = by >= 2
                sym_correct += (pred[mask] == by[mask]).sum().item()
                sym_total += mask.sum().item()
        val_loss /= max(1, n_val)
        sym_acc = 100.0 * sym_correct / max(1, sym_total)

        print(f"Epoch {ep:02d}/{epochs:02d} | tr_loss={tr_loss:.4f} | val_loss={val_loss:.4f} | sym_acc={sym_acc:.1f}% | {time.time()-t0:.1f}s", flush=True)
        if val_loss < best_val:
            best_val = val_loss
            torch.save(model.state_dict(), ckpt_path)

    model.load_state_dict(torch.load(ckpt_path, map_location="cpu"))
    model.eval()
    dummy = torch.randn(1, 1, 128, 128)
    torch.onnx.export(
        model, dummy, onnx_path,
        input_names=["input"], output_names=["logits"],
        dynamic_axes={"input": {0: "batch", 2: "height", 3: "width"}, "logits": {0: "batch", 2: "height", 3: "width"}},
        opset_version=14,
    )
    print("Exported ONNX:", onnx_path, flush=True)


if __name__ == "__main__":
    ep = int(sys.argv[1]) if len(sys.argv) > 1 else 12
    train(epochs=ep)
