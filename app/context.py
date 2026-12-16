"""Context."""

import hashlib
import os
from functools import lru_cache

from flask import current_app, session

from app.formatting import vnd
from app.services.catalog_service import get_cached_categories
from app.services.chat_service import chat_is_active, current_chat_session_id


def inject_nav_categories():
    # Giúp mọi trang (kể cả sidebar trong base.html) đều lấy được danh sách danh mục
    return dict(nav_categories=get_cached_categories())


def inject_cart_count():
    cart = session.get("cart", {})
    total_qty = (
        sum(int(v) for v in cart.values() if isinstance(v, (int, str)) and str(v).isdigit())
        if isinstance(cart, dict)
        else 0
    )
    return dict(cart_count=total_qty)


def inject_chat_session():
    return dict(chat_session_id=current_chat_session_id(), chat_active=chat_is_active())


@lru_cache(maxsize=256)
def _asset_version(static_folder, filename):
    try:
        with open(os.path.join(static_folder, filename), "rb") as handle:
            return hashlib.md5(handle.read(), usedforsecurity=False).hexdigest()[:10]
    except OSError:
        return ""


def add_static_version(endpoint, values):
    """Tự gắn ?v=<mã nội dung> cho CSS/JS/ảnh tĩnh: sửa file là trình duyệt tải bản mới,
    không cần nhớ tăng số phiên bản bằng tay."""
    if endpoint != "static" or "v" in values:
        return
    filename = values.get("filename") or ""
    if filename.startswith("uploads/"):
        return
    version = _asset_version(current_app.static_folder, filename)
    if version:
        values["v"] = version


def register(app):
    """Register handlers, retaining the public endpoint names."""
    app.context_processor(inject_nav_categories)
    app.context_processor(inject_cart_count)
    app.context_processor(inject_chat_session)
    app.url_defaults(add_static_version)
    app.add_template_filter(vnd, "vnd")
