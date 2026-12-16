// Nhận diện hoa lego: phần tính toán (không đụng DOM), dùng chung cho trình duyệt và bản kiểm thử.
// Cách làm: DINOv2-small (ONNX) chạy ngay trên máy người dùng.
//  1) Ảnh được cắt thành ô 224px, lấy đặc trưng từng mảnh 14px -> chấm điểm nhanh mọi khung cửa sổ.
//  2) Lấy N khung tốt nhất, chạy lại mô hình trên từng khung -> so với ảnh mẫu (vector CLS) + so màu.
//  3) Mỗi khung bầu cho 1 cành giống nhất; mỗi cành lấy điểm cao nhất.

export const MEAN = [0.485, 0.456, 0.406];
export const STD = [0.229, 0.224, 0.225];
export const DIM = 384;
export const T = 224;

export const DEFAULTS = {
  res: 672,              // cạnh ngắn khi cắt ô ở bước 1
  fracs: [0.35, 0.25, 0.18],
  topN: 60,              // số khung chạy lại ở bước 2
  nmsIoU: 0.6,
  colorWeight: 0.15,
  batch: 6,
};

// Ảnh nguồn: {data: Uint8ClampedArray RGBA, width, height} -> bảng tổng tích luỹ (Float64) cho lấy mẫu vùng.
export function makeIntegral(img) {
  const { data, width: W, height: H } = img;
  const W1 = W + 1;
  const I = new Float64Array(W1 * (H + 1) * 3);
  for (let y = 0; y < H; y++) {
    let r = 0, g = 0, b = 0;
    const row = (y + 1) * W1 * 3, prev = y * W1 * 3;
    for (let x = 0; x < W; x++) {
      const p = (y * W + x) * 4;
      r += data[p]; g += data[p + 1]; b += data[p + 2];
      const o = row + (x + 1) * 3, q = prev + (x + 1) * 3;
      I[o] = I[q] + r; I[o + 1] = I[q + 1] + g; I[o + 2] = I[q + 2] + b;
    }
  }
  return { I, W, H };
}

// Lấy vùng (x0,y0,x1,y1) của ảnh, thu/phóng về ow x oh bằng trung bình vùng. Trả về RGB 0..255 (Float32, HWC).
export function sampleRegion(integ, x0, y0, x1, y1, ow, oh) {
  const { I, W, H } = integ;
  const W1 = W + 1;
  const out = new Float32Array(ow * oh * 3);
  const sx = (x1 - x0) / ow, sy = (y1 - y0) / oh;
  const xa = new Int32Array(ow), xb = new Int32Array(ow);
  for (let i = 0; i < ow; i++) {
    let a = Math.floor(x0 + i * sx), b = Math.floor(x0 + (i + 1) * sx);
    if (b <= a) b = a + 1;
    xa[i] = Math.min(Math.max(a, 0), W - 1); xb[i] = Math.min(Math.max(b, xa[i] + 1), W);
  }
  for (let j = 0; j < oh; j++) {
    let a = Math.floor(y0 + j * sy), b = Math.floor(y0 + (j + 1) * sy);
    if (b <= a) b = a + 1;
    const ya = Math.min(Math.max(a, 0), H - 1), yb = Math.min(Math.max(b, ya + 1), H);
    for (let i = 0; i < ow; i++) {
      const area = (yb - ya) * (xb[i] - xa[i]);
      const A = (ya * W1 + xa[i]) * 3, B = (ya * W1 + xb[i]) * 3, C = (yb * W1 + xa[i]) * 3, D = (yb * W1 + xb[i]) * 3;
      const o = (j * ow + i) * 3;
      for (let c = 0; c < 3; c++) out[o + c] = (I[D + c] - I[B + c] - I[C + c] + I[A + c]) / area;
    }
  }
  return out;
}

// Ghi ảnh RGB (HWC 0..255) vào tensor CHW đã chuẩn hoá tại vị trí k.
export function writeCHW(dst, k, rgb, n = T) {
  const plane = n * n, base = k * 3 * plane;
  for (let p = 0; p < plane; p++) {
    for (let c = 0; c < 3; c++) dst[base + c * plane + p] = (rgb[p * 3 + c] / 255 - MEAN[c]) / STD[c];
  }
}

function normalize(v, off, n) {
  let s = 0;
  for (let i = 0; i < n; i++) s += v[off + i] * v[off + i];
  s = 1 / Math.sqrt(s || 1);
  for (let i = 0; i < n; i++) v[off + i] *= s;
}

export function iou(a, b) {
  const ix = Math.max(0, Math.min(a[2], b[2]) - Math.max(a[0], b[0]));
  const iy = Math.max(0, Math.min(a[3], b[3]) - Math.max(a[1], b[1]));
  const i = ix * iy;
  return i / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - i);
}

// Biểu đồ màu 26 ngăn (12 sắc x 2 độ sáng + trắng + xám/đen), giống bản Python lúc dựng dữ liệu mẫu.
export function colorHist(rgb, n) {
  const H = new Float32Array(26);
  let tot = 0;
  for (let p = 0; p < n; p++) {
    const r = rgb[p * 3] / 255, g = rgb[p * 3 + 1] / 255, b = rgb[p * 3 + 2] / 255;
    const mx = Math.max(r, g, b), mn = Math.min(r, g, b), v = mx, s = mx > 0 ? (mx - mn) / mx : 0;
    if (s > 0.25 && v > 0.2) {
      let h;
      const d = mx - mn;
      if (mx === r) h = ((g - b) / d) % 6; else if (mx === g) h = (b - r) / d + 2; else h = (r - g) / d + 4;
      h = (h / 6 + 1) % 1;
      const bin = Math.min(Math.floor(h * 12), 11) + (v > 0.6 ? 12 : 0);
      H[bin] += 1; tot += 1;
    } else if (v > 0.75) { H[24] += 1; tot += 1; } else { H[25] += 0.3; tot += 0.3; }
  }
  if (tot > 0) for (let i = 0; i < 26; i++) H[i] /= tot;
  return H;
}

// refs: kết quả parseIndex()
// run(batchTensorData, count) -> Promise<Float32Array> kết quả last_hidden_state [count,257,384]
export async function recognize(img, refs, run, opts = {}, onProgress = () => {}) {
  const o = { ...DEFAULTS, ...opts };
  const integ = makeIntegral(img);
  const W = img.width, H = img.height;

  // Bước 1: lưới đặc trưng mảnh
  const sc = o.res / Math.min(W, H);
  const w = Math.max(T, Math.round((W * sc) / T) * T), h = Math.max(T, Math.round((H * sc) / T) * T);
  const tilesX = w / T, tilesY = h / T, nT = tilesX * tilesY;
  const gw = tilesX * 16, gh = tilesY * 16;
  const grid = new Float32Array(gw * gh * DIM);
  const fx = W / w, fy = H / h;
  const totalSteps = nT + o.topN;
  let done = 0;
  for (let t0 = 0; t0 < nT; t0 += o.batch) {
    const cnt = Math.min(o.batch, nT - t0);
    const buf = new Float32Array(cnt * 3 * T * T);
    for (let k = 0; k < cnt; k++) {
      const t = t0 + k, tx = t % tilesX, ty = Math.floor(t / tilesX);
      const rgb = sampleRegion(integ, tx * T * fx, ty * T * fy, (tx + 1) * T * fx, (ty + 1) * T * fy, T, T);
      writeCHW(buf, k, rgb);
    }
    const out = await run(buf, cnt);
    for (let k = 0; k < cnt; k++) {
      const t = t0 + k, tx = t % tilesX, ty = Math.floor(t / tilesX);
      for (let p = 0; p < 256; p++) {
        const gx = tx * 16 + (p % 16), gy = ty * 16 + Math.floor(p / 16);
        grid.set(out.subarray((k * 257 + 1 + p) * DIM, (k * 257 + 2 + p) * DIM), (gy * gw + gx) * DIM);
      }
    }
    done += cnt; onProgress(done / totalSteps);
  }
  // Bảng tổng tích luỹ của lưới để lấy trung bình khung bất kỳ
  const G1 = gw + 1;
  const cs = new Float32Array(G1 * (gh + 1) * DIM);
  for (let y = 0; y < gh; y++) {
    const rowAcc = new Float32Array(DIM);
    for (let x = 0; x < gw; x++) {
      const src = (y * gw + x) * DIM, dst = ((y + 1) * G1 + x + 1) * DIM, up = (y * G1 + x + 1) * DIM;
      for (let d = 0; d < DIM; d++) { rowAcc[d] += grid[src + d]; cs[dst + d] = cs[up + d] + rowAcc[d]; }
    }
  }
  const boxes = [], feat = [];
  for (const fr of o.fracs) {
    const k = Math.max(2, Math.round(Math.min(gh, gw) * fr)), st = Math.max(1, Math.floor(k / 2));
    for (let y = 0; y + k <= gh; y += st) for (let x = 0; x + k <= gw; x += st) {
      const v = new Float32Array(DIM);
      const A = (y * G1 + x) * DIM, B = (y * G1 + x + k) * DIM, C = ((y + k) * G1 + x) * DIM, D = ((y + k) * G1 + x + k) * DIM;
      for (let d = 0; d < DIM; d++) v[d] = cs[D + d] - cs[B + d] - cs[C + d] + cs[A + d];
      normalize(v, 0, DIM);
      feat.push(v);
      boxes.push([(x * W) / gw, (y * H) / gh, ((x + k) * W) / gw, ((y + k) * H) / gh]);
    }
  }
  const nD = refs.denseOwner.length;
  const pre = new Float32Array(boxes.length);
  for (let i = 0; i < boxes.length; i++) {
    const v = feat[i];
    let best = -9;
    for (let r = 0; r < nD; r++) {
      let s = 0;
      const off = r * DIM;
      for (let d = 0; d < DIM; d++) s += v[d] * refs.dense[off + d];
      s *= refs.denseScale[r];
      if (s > best) best = s;
    }
    pre[i] = best;
  }
  const order = [...pre.keys()].sort((a, b) => pre[b] - pre[a]);
  const keep = [];
  for (const i of order) {
    if (keep.every((j) => iou(boxes[i], boxes[j]) < o.nmsIoU)) keep.push(i);
    if (keep.length >= o.topN) break;
  }

  // Bước 2: chạy lại từng khung
  const n = refs.n, nC = refs.clsOwner.length;
  const best = new Map();
  for (let b0 = 0; b0 < keep.length; b0 += o.batch) {
    const cnt = Math.min(o.batch, keep.length - b0);
    const buf = new Float32Array(cnt * 3 * T * T);
    const hists = [];
    for (let k = 0; k < cnt; k++) {
      const bx = boxes[keep[b0 + k]];
      writeCHW(buf, k, sampleRegion(integ, bx[0], bx[1], bx[2], bx[3], T, T));
      hists.push(colorHist(sampleRegion(integ, bx[0], bx[1], bx[2], bx[3], 64, 64), 64 * 64));
    }
    const out = await run(buf, cnt);
    for (let k = 0; k < cnt; k++) {
      const q = out.slice(k * 257 * DIM, k * 257 * DIM + DIM);
      normalize(q, 0, DIM);
      const per = new Float32Array(n).fill(-9);
      for (let r = 0; r < nC; r++) {
        let s = 0;
        const off = r * DIM;
        for (let d = 0; d < DIM; d++) s += q[d] * refs.cls[off + d];
        s *= refs.clsScale[r];
        const owner = refs.clsOwner[r];
        if (s > per[owner]) per[owner] = s;
      }
      let arg = 0, top = -9;
      const hq = hists[k];
      for (let r = 0; r < n; r++) {
        let inter = 0;
        for (let c = 0; c < 26; c++) inter += Math.min(hq[c], refs.hist[r * 26 + c]);
        const s = per[r] + o.colorWeight * inter;
        if (s > top) { top = s; arg = r; }
      }
      const prev = best.get(arg);
      if (!prev || top > prev.score) best.set(arg, { ref: arg, score: top, box: boxes[keep[b0 + k]] });
    }
    done += cnt; onProgress(Math.min(1, done / totalSteps));
  }
  return [...best.values()].sort((a, b) => b.score - a.score);
}

// Đọc file index.bin (do tools/flower_id/build_index.py tạo): [n][nC][nD][ver] uint32,
// cls int8, clsOwner uint16, dense int8, denseOwner uint16, (đệm 4 byte), clsScale f32, denseScale f32, hist f32
export function parseIndex(buffer) {
  const u = new Uint32Array(buffer, 0, 4);
  const [n, nC, nD] = [u[0], u[1], u[2]];
  let off = 16;
  const take = (Ctor, len) => {
    const bytes = len * Ctor.BYTES_PER_ELEMENT;
    off = Math.ceil(off / Ctor.BYTES_PER_ELEMENT) * Ctor.BYTES_PER_ELEMENT;
    const a = new Ctor(buffer.slice(off, off + bytes));
    off += bytes;
    return a;
  };
  const cls = take(Int8Array, nC * DIM), clsOwner = take(Uint16Array, nC);
  const dense = take(Int8Array, nD * DIM), denseOwner = take(Uint16Array, nD);
  const clsScale = take(Float32Array, nC), denseScale = take(Float32Array, nD);
  const hist = take(Float32Array, n * 26);
  return { n, cls, clsOwner, dense, denseOwner, clsScale, denseScale, hist };
}
