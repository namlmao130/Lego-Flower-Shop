import { recognize, parseIndex } from './core.js';

const cfg = JSON.parse(document.getElementById('fidConfig').textContent);
const catalog = JSON.parse(document.getElementById('fidCatalog').textContent);
const $ = (id) => document.getElementById(id);
const MAX_SIDE = 1280;
const CACHE = 'flower-id-v1';
const SINGLE_KEY = 'flower-id-single-thread-2';
const START_TIMEOUT_MS = 45000;

let sessionPromise = null;
let refsPromise = null;
let lastResult = null;

function status(text, frac) {
  $('fidStatus').classList.remove('d-none');
  if (text) $('fidStatusText').textContent = text;
  if (frac != null) {
    const p = Math.round(frac * 100);
    $('fidBar').style.width = p + '%';
    $('fidPercent').textContent = p + '%';
  }
}

function showError(msg) {
  const el = $('fidError');
  el.textContent = msg;
  el.classList.remove('d-none');
}

// Tải file lớn có báo tiến độ, lưu vào Cache Storage để lần sau không tải lại.
async function fetchCached(url, label) {
  let cache = null;
  try { cache = await caches.open(CACHE); } catch (e) { cache = null; }
  if (cache) {
    const hit = await cache.match(url);
    if (hit) return hit.arrayBuffer();
  }
  const res = await fetch(url);
  if (!res.ok) throw new Error('Không tải được ' + label + ' (' + res.status + ')');
  const total = Number(res.headers.get('content-length')) || 0;
  const reader = res.body.getReader();
  const parts = [];
  let got = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    parts.push(value);
    got += value.length;
    if (total) status('Đang tải ' + label + ' (' + Math.round(got / 1048576) + '/' + Math.round(total / 1048576) + ' MB)', got / total);
  }
  const buf = new Uint8Array(got);
  let off = 0;
  for (const p of parts) { buf.set(p, off); off += p.length; }
  if (cache) {
    try { await cache.put(url, new Response(buf.slice().buffer)); } catch (e) { /* hết dung lượng: bỏ qua */ }
  }
  return buf.buffer;
}

async function getSession() {
  if (!sessionPromise) {
    sessionPromise = (async () => {
      const ort = await import(cfg.ortModule);
      ort.env.wasm.wasmPaths = { mjs: new URL(cfg.ortWorker, location.href).href, wasm: cfg.ortWasm };
      // Lần trước khởi động nhiều luồng bị treo -> lần này chạy 1 luồng (chậm hơn nhưng chắc chạy).
      const single = localStorage.getItem(SINGLE_KEY) === '1';
      ort.env.wasm.numThreads = self.crossOriginIsolated && !single ? Math.min(4, navigator.hardwareConcurrency || 2) : 1;
      const model = await fetchCached(cfg.modelUrl, 'mô hình');
      status('Đang khởi động mô hình...', null);
      let timer;
      const stuck = new Promise((_, fail) => {
        timer = setTimeout(() => {
          if (!single) localStorage.setItem(SINGLE_KEY, '1');
          fail(new Error('Mô hình khởi động quá lâu. Hãy tải lại trang (F5) rồi chọn ảnh lại.'));
        }, START_TIMEOUT_MS);
      });
      const session = await Promise.race([
        ort.InferenceSession.create(model, { executionProviders: ['wasm'], graphOptimizationLevel: 'all' }),
        stuck,
      ]).finally(() => clearTimeout(timer));
      return { ort, session };
    })();
    sessionPromise.catch(() => { sessionPromise = null; });
  }
  return sessionPromise;
}

async function getRefs() {
  if (!refsPromise) {
    refsPromise = fetch(cfg.indexUrl).then((r) => {
      if (!r.ok) throw new Error('Không tải được dữ liệu mẫu');
      return r.arrayBuffer();
    }).then(parseIndex);
    refsPromise.catch(() => { refsPromise = null; });
  }
  return refsPromise;
}

async function loadImage(file) {
  let bmp;
  try {
    bmp = await createImageBitmap(file, { imageOrientation: 'from-image' });
  } catch (e) {
    const url = URL.createObjectURL(file);
    bmp = await new Promise((ok, fail) => { const im = new Image(); im.onload = () => ok(im); im.onerror = fail; im.src = url; });
  }
  const s = Math.min(1, MAX_SIDE / Math.max(bmp.width, bmp.height));
  const w = Math.round(bmp.width * s), h = Math.round(bmp.height * s);
  const c = document.createElement('canvas');
  c.width = w; c.height = h;
  const ctx = c.getContext('2d');
  ctx.imageSmoothingQuality = 'high';
  ctx.drawImage(bmp, 0, 0, w, h);
  return { canvas: c, img: ctx.getImageData(0, 0, w, h) };
}

function money(v) {
  return v == null ? '' : Math.round(v).toLocaleString('vi-VN') + '₫';
}

function draw(active) {
  if (!lastResult) return;
  const { canvas, items } = lastResult;
  const out = $('fidCanvas');
  out.width = canvas.width; out.height = canvas.height;
  const ctx = out.getContext('2d');
  ctx.drawImage(canvas, 0, 0);
  const lw = Math.max(2, Math.round(canvas.width / 250));
  ctx.font = `bold ${lw * 7}px sans-serif`;
  for (const it of items) {
    if (active != null && it.idx !== active) continue;
    const [x0, y0, x1, y1] = it.box;
    ctx.lineWidth = active != null ? lw * 2 : lw;
    ctx.strokeStyle = it.sure ? '#e03131' : '#f0b400';
    ctx.strokeRect(x0, y0, x1 - x0, y1 - y0);
    const label = it.code;
    const tw = ctx.measureText(label).width + lw * 3;
    ctx.fillStyle = ctx.strokeStyle;
    ctx.fillRect(x0, y0, tw, lw * 9);
    ctx.fillStyle = '#fff';
    ctx.fillText(label, x0 + lw * 1.5, y0 + lw * 7);
  }
}

function row(it) {
  const div = document.createElement('div');
  div.className = 'fid-item';
  div.dataset.idx = it.idx;
  const img = document.createElement('img');
  img.loading = 'lazy';
  img.alt = it.name;
  img.src = cfg.thumbUrl.replace('__IMG__', encodeURIComponent(it.image));
  const mid = document.createElement('div');
  const code = document.createElement('div');
  code.innerHTML = `<span class="fid-tag" style="background:${it.sure ? '#e03131' : '#f0b400'}"></span>`;
  const codeText = document.createElement('span');
  codeText.className = 'fid-code';
  codeText.textContent = it.code;
  code.appendChild(codeText);
  const name = document.createElement('div');
  name.className = 'fid-name';
  name.textContent = it.name;
  const meta = document.createElement('div');
  meta.className = 'fid-meta';
  meta.textContent = [money(it.price), it.stock === 0 ? 'Hết hàng' : ''].filter(Boolean).join(' · ');
  mid.append(code, name, meta);
  const right = document.createElement('div');
  right.className = 'fid-score';
  right.textContent = 'Độ giống ' + Math.round(it.score * 100);
  if (it.productId) {
    const a = document.createElement('a');
    a.href = cfg.productUrl.replace(/0$/, String(it.productId));
    a.className = 'btn btn-sm btn-outline-dark';
    a.textContent = 'Xem';
    a.addEventListener('click', (e) => e.stopPropagation());
    right.appendChild(document.createElement('br'));
    right.appendChild(a);
  }
  div.append(img, mid, right);
  div.addEventListener('click', () => {
    const on = !div.classList.contains('active');
    document.querySelectorAll('.fid-item.active').forEach((x) => x.classList.remove('active'));
    if (on) div.classList.add('active');
    draw(on ? it.idx : null);
    if (on) $('fidCanvas').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  });
  return div;
}

function render(canvas, raw) {
  const { sure, maybe } = cfg.thresholds;
  const items = raw
    .filter((r) => r.score >= maybe)
    .slice(0, 25)
    .map((r, idx) => ({ ...catalog[r.ref], score: r.score, box: r.box, sure: r.score >= sure, idx }));
  lastResult = { canvas, items };
  const sureList = items.filter((i) => i.sure), maybeList = items.filter((i) => !i.sure);
  $('fidSure').replaceChildren(...sureList.map(row));
  $('fidMaybe').replaceChildren(...maybeList.map(row));
  if (!sureList.length) $('fidSure').innerHTML = '<p class="fid-empty">Chưa nhận ra chắc chắn cành nào. Thử ảnh rõ hơn, chụp gần, đủ sáng.</p>';
  $('fidMaybeTitle').classList.toggle('d-none', !maybeList.length);
  $('fidCount').textContent = sureList.length ? `(${sureList.length} chắc chắn)` : '';
  $('fidResult').classList.remove('d-none');
  draw(null);
}

async function handle(file) {
  $('fidError').classList.add('d-none');
  $('fidFile').disabled = true;
  try {
    status('Đang đọc ảnh...', 0);
    const [{ canvas, img }, refs, { ort, session }] = await Promise.all([loadImage(file), getRefs(), getSession()]);
    if (refs.n !== catalog.length) throw new Error('Dữ liệu mẫu không khớp danh mục, hãy tải lại trang.');
    const inName = session.inputNames[0];
    const run = async (data, count) => {
      const out = await session.run({ [inName]: new ort.Tensor('float32', data, [count, 3, 224, 224]) });
      return out[session.outputNames[0]].data;
    };
    const t0 = performance.now();
    status('Đang nhận diện...', 0);
    const raw = await recognize(img, refs, run, {}, (f) => status('Đang nhận diện...', f));
    status(`Xong sau ${((performance.now() - t0) / 1000).toFixed(1)} giây`, 1);
    render(canvas, raw);
  } catch (e) {
    console.error(e);
    showError(e && e.message ? e.message : 'Có lỗi khi nhận diện, hãy thử lại.');
  } finally {
    $('fidFile').disabled = false;
    $('fidFile').value = '';
  }
}

// Tải sẵn mô hình trong lúc người dùng chọn ảnh.
$('fidFile').addEventListener('click', () => { getRefs().catch(() => {}); getSession().catch(() => {}); }, { once: true });

$('fidFile').addEventListener('change', (e) => {
  const f = e.target.files && e.target.files[0];
  if (f) handle(f);
});

$('fidCopy').addEventListener('click', async () => {
  if (!lastResult) return;
  const lines = lastResult.items.map((i) => `${i.code} - ${i.name}${i.sure ? '' : ' (có thể)'}`);
  try {
    await navigator.clipboard.writeText(lines.join('\n'));
    $('fidCopy').textContent = 'Đã chép';
    setTimeout(() => { $('fidCopy').textContent = 'Sao chép danh sách'; }, 1500);
  } catch (e) { /* trình duyệt chặn: bỏ qua */ }
});
