"""Trang nhận diện hoa lego từ ảnh bó hoa.

Việc nhận diện chạy hoàn toàn trên trình duyệt (static/flower-id/), máy chủ chỉ trả trang
và danh mục cành mẫu kèm giá, tồn kho hiện tại.
"""

import json
import os

from flask import current_app, make_response, render_template

from app.models import Product

_INDEX_CACHE = {}


def load_index_meta():
    path = os.path.join(current_app.static_folder, "flower-id", "index.json")
    mtime = os.path.getmtime(path)
    cached = _INDEX_CACHE.get(path)
    if cached and cached[0] == mtime:
        return cached[1]
    with open(path, encoding="utf-8") as handle:
        meta = json.load(handle)
    _INDEX_CACHE[path] = (mtime, meta)
    return meta


def flower_catalog(meta):
    images = [item["image"] for item in meta["items"]]
    products = {p.image: p for p in Product.query.filter(Product.image.in_(images)).all()}
    catalog = []
    for item in meta["items"]:
        product = products.get(item["image"])
        catalog.append(
            {
                "code": item["code"],
                "name": product.name if product else item["name"],
                "image": item["image"],
                "productId": product.id if product else None,
                "price": product.price if product else None,
                "stock": product.stock if product else None,
            }
        )
    return catalog


def flower_id_page():
    meta = load_index_meta()
    response = make_response(
        render_template("flower_id.html", meta=meta, catalog=flower_catalog(meta))
    )
    # Cho phép chạy WebAssembly nhiều luồng (SharedArrayBuffer) và tải mô hình từ Hugging Face.
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Cross-Origin-Embedder-Policy"] = "credentialless"
    return response


def register_routes(app):
    app.add_url_rule("/nhan-dien-hoa", "flower_id", flower_id_page)
