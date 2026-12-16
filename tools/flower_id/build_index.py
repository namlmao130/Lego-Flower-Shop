"""Dựng dữ liệu mẫu cho trang /nhan-dien-hoa (static/flower-id/index.bin + index.json).

Chạy lại khi thêm/đổi cành hoa trong shop:
    pip install onnxruntime numpy pillow
    DATABASE_URL=... python -m tools.flower_id.build_index

- Lấy sản phẩm trong các danh mục không phải "Full Box" (cành lẻ, hoa hộp) có ảnh.
- Tách nền ảnh mẫu bằng BiRefNet_lite (MIT), lấy đặc trưng bằng DINOv2-small (Apache-2.0).
  Mô hình tải từ Hugging Face vào instance/flower-id-cache/ (khoảng 250 MB, chỉ cần lúc dựng).
- Trình duyệt dùng đúng file model_quantized.onnx bên dưới nên đặc trưng khớp nhau.
"""

import argparse
import json
import os
import re
import shutil
import struct
import urllib.request

import numpy as np
from PIL import Image

HF = "https://huggingface.co"
DINO_REPO = "Xenova/dinov2-small"
DINO_REV = "c2bb04a51fab207c420665f1946016107bffc701"
DINO_FILE = "onnx/model_quantized.onnx"
MODEL_FILE = "dinov2-small-q.onnx"
SEG_REPO = "onnx-community/BiRefNet_lite-ONNX"
SEG_FILE = "onnx/model.onnx"
ORT_WASM = "https://cdn.jsdelivr.net/npm/onnxruntime-web@1.20.1/dist/ort-wasm-simd-threaded.wasm"
MEAN = np.array([0.485, 0.456, 0.406], np.float32)[:, None, None]
STD = np.array([0.229, 0.224, 0.225], np.float32)[:, None, None]
DIM = 384
# Ngưỡng điểm (độ giống DINOv2 + 0.15 x độ giống màu), chọn trên 60 ảnh bó hoa ghép thử.
THRESHOLDS = {"sure": 0.78, "maybe": 0.68}


def model_url(repo, path, rev="main"):
    return f"{HF}/{repo}/resolve/{rev}/{path}"


def download(url, dest):
    if not os.path.exists(dest):
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        print("Tải", url)
        urllib.request.urlretrieve(url, dest + ".part")
        os.replace(dest + ".part", dest)
    return dest


def session(path):
    import onnxruntime as ort

    opts = ort.SessionOptions()
    opts.enable_cpu_mem_arena = False
    return ort.InferenceSession(path, opts, providers=["CPUExecutionProvider"])


def load_rgb(path):
    img = Image.open(path)
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGBA", img.size, (255, 255, 255, 255))
        img = Image.alpha_composite(bg, img)
    return img.convert("RGB")


def product_code(product):
    match = re.match(r"(?:canhle|inbrixx)_(.+?)_\d+_\d+\.\w+$", product.image or "")
    if match:
        return match.group(1).replace("_new", "")
    return f"SP{product.id}"


def cutout(seg, img):
    x = np.asarray(img.resize((1024, 1024), Image.BILINEAR), np.float32).transpose(2, 0, 1) / 255.0
    x = ((x - MEAN) / STD)[None].astype(np.float32)
    m = seg.run(None, {seg.get_inputs()[0].name: x})[0][0, 0]
    if m.min() < 0 or m.max() > 1:
        m = 1 / (1 + np.exp(-m))
    mask = Image.fromarray((np.clip(m, 0, 1) * 255).astype(np.uint8)).resize(
        img.size, Image.BILINEAR
    )
    out = img.copy()
    out.putalpha(mask)
    return out


def keep_big_parts(mask, ratio=0.05):
    """Giữ các mảng liền lớn (bỏ vụn nhãn, mép kính còn sót)."""
    small = Image.fromarray(mask.astype(np.uint8) * 255)
    small.thumbnail((160, 160), Image.BOX)
    m = np.asarray(small) > 127
    h, w = m.shape
    labels = np.zeros((h, w), np.int32)
    sizes = [0]
    for sy, sx in zip(*np.nonzero(m)):
        if labels[sy, sx]:
            continue
        label = len(sizes)
        labels[sy, sx] = label
        stack, size = [(sy, sx)], 0
        while stack:
            y, x = stack.pop()
            size += 1
            for ny, nx in (
                (y - 1, x),
                (y + 1, x),
                (y, x - 1),
                (y, x + 1),
                (y - 1, x - 1),
                (y - 1, x + 1),
                (y + 1, x - 1),
                (y + 1, x + 1),
            ):
                if 0 <= ny < h and 0 <= nx < w and m[ny, nx] and not labels[ny, nx]:
                    labels[ny, nx] = label
                    stack.append((ny, nx))
        sizes.append(size)
    if len(sizes) == 1:
        return mask
    sizes = np.array(sizes)
    good = sizes >= sizes.max() * ratio
    good[0] = False
    keep = Image.fromarray((good[labels] * 255).astype(np.uint8)).resize(
        mask.shape[::-1], Image.NEAREST
    )
    return mask & (np.asarray(keep) > 127)


def clean_mask(rgba):
    """Bỏ ống/bình thuỷ tinh, tay cầm và nhãn kích thước ở phần dưới ảnh mẫu."""
    a = np.asarray(rgba).copy()
    alpha = a[:, :, 3] > 128
    if not alpha.any():
        return rgba
    hsv = np.asarray(Image.fromarray(a[:, :, :3]).convert("HSV"), np.float32) / 255.0
    hue, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    ys = np.where(alpha.any(1))[0]
    y0, y1 = ys[0], ys[-1]
    lower = np.zeros_like(alpha)
    lower[int(y0 + (y1 - y0) * 0.45) :, :] = True
    glass = lower & (s < 0.15) & (v > 0.35)
    label = lower & (s < 0.25) & ((v < 0.3) | (v > 0.85))
    skin = lower & (hue < 0.11) & (s > 0.12) & (s < 0.65) & (v > 0.35)
    keep = keep_big_parts(alpha & ~glass & ~label & ~skin)
    a[:, :, 3] = np.where(keep, 255, 0).astype(np.uint8)
    return Image.fromarray(a)


def square(img, box, fill):
    x0, y0, x1, y1 = box
    side = max(x1 - x0, y1 - y0)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    b = (int(cx - side / 2), int(cy - side / 2), int(cx + side / 2), int(cy + side / 2))
    canvas = Image.new(img.mode, (b[2] - b[0], b[3] - b[1]), fill)
    canvas.paste(img.crop(b), (0, 0))
    return canvas


def ref_crops(rgba):
    """Ảnh cả cành và 3 khung vuông quanh bông hoa (phần trên cùng), đặt trên nền xám."""
    alpha = np.asarray(rgba)[:, :, 3]
    bbox = rgba.getbbox()
    x0, y0, x1, y1 = bbox
    w, h = x1 - x0, y1 - y0
    boxes = [bbox]
    for f in (1.0, 0.7, 0.5):
        side = max(min(w, h) * f if h > w else w * f, min(w, h) * 0.5)
        top = alpha[y0 : int(y0 + side), x0:x1] > 128
        cols = np.where(top.any(0))[0]
        cx = x0 + (cols.mean() if len(cols) else w / 2)
        boxes.append((cx - side / 2, y0, cx + side / 2, y0 + side))
    return [square(rgba, b, (128, 128, 128, 0)) for b in boxes]


def color_hist(rgb, mask=None):
    """Giống colorHist() trong static/flower-id/core.js."""
    a = np.asarray(rgb.convert("RGB").resize((64, 64), Image.BOX), np.float32) / 255.0
    mx, mn = a.max(2), a.min(2)
    v = mx
    s = np.where(mx > 0, (mx - mn) / np.maximum(mx, 1e-6), 0)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    d = np.maximum(mx - mn, 1e-6)
    h = np.where(mx == r, ((g - b) / d) % 6, np.where(mx == g, (b - r) / d + 2, (r - g) / d + 4))
    h = (h / 6 + 1) % 1
    m = np.ones(h.shape, bool) if mask is None else np.asarray(mask.resize((64, 64))) > 128
    col = (s > 0.25) & (v > 0.2)
    bins = np.minimum((h * 12).astype(int), 11) + 12 * (v > 0.6)
    hist = np.zeros(26)
    np.add.at(hist, bins[m & col], 1)
    hist[24] = (m & ~col & (v > 0.75)).sum()
    hist[25] = (m & ~col & (v <= 0.75)).sum() * 0.3
    return hist / max(hist.sum(), 1e-9)


def to_tensor(img):
    gray = Image.new("RGB", img.size, (128, 128, 128))
    gray.paste(img.convert("RGB"), (0, 0), img if img.mode == "RGBA" else None)
    x = np.asarray(gray.resize((224, 224), Image.BOX), np.float32).transpose(2, 0, 1) / 255.0
    return ((x - MEAN) / STD).astype(np.float32), gray


def quantize(vectors):
    vectors = np.asarray(vectors, np.float32)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    scale = np.abs(vectors).max(1) / 127.0
    q = np.round(vectors / scale[:, None]).astype(np.int8)
    return q, scale.astype(np.float32)


def write_bin(path, n, cls, cls_owner, dense, dense_owner, hist):
    cq, cs = quantize(cls)
    dq, ds = quantize(dense)
    parts = [
        struct.pack("<4I", n, len(cq), len(dq), 1),
        cq.tobytes(),
        np.asarray(cls_owner, "<u2").tobytes(),
        dq.tobytes(),
        np.asarray(dense_owner, "<u2").tobytes(),
    ]
    blob = b"".join(parts)
    blob += b"\0" * (-len(blob) % 4)
    blob += (
        cs.astype("<f4").tobytes() + ds.astype("<f4").tobytes() + np.asarray(hist, "<f4").tobytes()
    )
    with open(path, "wb") as handle:
        handle.write(blob)


def build(products, uploads, out_dir, cache):
    """products: các đối tượng có .id, .name, .image (ảnh trong uploads/)."""
    seg = dino = None
    dino_path = download(
        model_url(DINO_REPO, DINO_FILE, DINO_REV), os.path.join(cache, "dinov2-small-q.onnx")
    )
    cls, cls_owner, dense, dense_owner, hists, items = [], [], [], [], [], []
    for i, p in enumerate(products):
        src = os.path.join(uploads, p.image)
        if not os.path.exists(src):
            print("Thiếu ảnh", p.image)
            continue
        cut_path = os.path.join(cache, "cut", os.path.splitext(p.image)[0] + ".png")
        if not os.path.exists(cut_path):
            if seg is None:
                seg = session(
                    download(
                        model_url(SEG_REPO, SEG_FILE), os.path.join(cache, "birefnet-lite.onnx")
                    )
                )
            os.makedirs(os.path.dirname(cut_path), exist_ok=True)
            cutout(seg, load_rgb(src)).save(cut_path)
        rgba = clean_mask(Image.open(cut_path).convert("RGBA"))
        if rgba.getbbox() is None:
            print("Không tách được nền", p.image)
            continue
        if dino is None:
            dino = session(dino_path)
        owner = len(items)
        crops = ref_crops(rgba)
        tensors = [to_tensor(c) for c in crops]
        out = dino.run(None, {dino.get_inputs()[0].name: np.stack([t for t, _ in tensors])})[0]
        for crop, vec in zip(crops, out):
            cls.append(vec[0])
            cls_owner.append(owner)
            fg = np.asarray(crop.getchannel("A").resize((16, 16), Image.BOX)) > 128
            patches = vec[1:].reshape(16, 16, DIM)
            dense.append(patches[fg].mean(0) if fg.sum() > 4 else patches.reshape(-1, DIM).mean(0))
            dense_owner.append(owner)
        x0, y0, x1, y1 = rgba.getbbox()
        head = rgba.crop((x0, y0, x1, min(y1, y0 + int((x1 - x0) * 1.1))))
        hists.append(color_hist(head.convert("RGB"), head.getchannel("A")))
        items.append({"code": product_code(p), "name": p.name, "image": p.image})
        print(f"{i + 1}/{len(products)} {items[-1]['code']} {p.name}")

    os.makedirs(out_dir, exist_ok=True)
    # Trình duyệt tải mô hình từ chính shop (máy chủ Singapore) cho nhanh.
    shutil.copyfile(dino_path, os.path.join(out_dir, MODEL_FILE))
    write_bin(
        os.path.join(out_dir, "index.bin"), len(items), cls, cls_owner, dense, dense_owner, hists
    )
    meta = {
        "version": 1,
        "model": {
            "file": "flower-id/" + MODEL_FILE,
            "source": model_url(DINO_REPO, DINO_FILE, DINO_REV),
            "name": "DINOv2-small (Apache-2.0)",
        },
        "ort_wasm": ORT_WASM,
        "thresholds": THRESHOLDS,
        "items": items,
    }
    with open(os.path.join(out_dir, "index.json"), "w", encoding="utf-8") as handle:
        json.dump(meta, handle, ensure_ascii=False, indent=1)
    print("Xong:", len(items), "cành")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", default="instance/flower-id-cache")
    args = parser.parse_args()

    from app import create_app
    from app.models import Category, Product

    app = create_app(initialize_database=False)
    with app.app_context():
        products = (
            Product.query.join(Category)
            .filter(~Category.name.ilike("%full box%"), Product.image.isnot(None))
            .order_by(Product.id)
            .all()
        )
        products = [p for p in products if p.image]
        build(
            products,
            os.path.join(app.static_folder, "uploads"),
            os.path.join(app.static_folder, "flower-id"),
            args.cache,
        )


if __name__ == "__main__":
    main()
