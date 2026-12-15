"""Lưu trữ bền và ảnh thu nhỏ cho file trong static/uploads."""

import mimetypes
import os
import tempfile

from flask import current_app
from PIL import Image, ImageOps
from werkzeug.security import safe_join

from app.extensions import db
from app.models import Customer, OrderItem, Product, ProductMedia, StoredMedia

# File lớn hơn mức này (thường là video) chỉ nằm trên đĩa, không chép vào DB.
MAX_STORED_BYTES = 8 * 1024 * 1024
THUMBNAIL_WIDTHS = (160, 320, 480, 800, 1200)
VIDEO_EXTENSIONS = {"mp4", "webm", "mov", "ogg"}


def upload_path(relpath):
    """Đường dẫn tuyệt đối an toàn trong thư mục upload, hoặc None nếu không hợp lệ."""
    if not relpath:
        return None
    return safe_join(current_app.config["UPLOAD_FOLDER"], relpath)


def persist(relpath):
    """Chép file vừa lưu trên đĩa vào DB. Người gọi tự commit cùng dữ liệu khác."""
    path = upload_path(relpath)
    if not path or not os.path.isfile(path) or os.path.getsize(path) > MAX_STORED_BYTES:
        return
    with open(path, "rb") as handle:
        content = handle.read()
    mimetype = mimetypes.guess_type(path)[0] or "application/octet-stream"
    db.session.merge(StoredMedia(path=relpath, content=content, mimetype=mimetype))


def restore(relpath):
    """Trả về đường dẫn file trên đĩa; nếu đĩa đã bị xóa sau deploy thì lấy lại từ DB."""
    path = upload_path(relpath)
    if not path:
        return None
    if os.path.isfile(path):
        return path
    stored = db.session.get(StoredMedia, relpath)
    if stored is None:
        return None
    _atomic_write(path, stored.content)
    return path


def _is_referenced(relpath):
    if relpath.startswith("avatars/"):
        name = relpath.split("/", 1)[1]
        return Customer.query.filter_by(avatar=name).first() is not None
    return any(
        query.first() is not None
        for query in (
            ProductMedia.query.filter_by(filename=relpath),
            Product.query.filter_by(image=relpath),
            # Đơn hàng cũ vẫn hiển thị ảnh sản phẩm dù sản phẩm đã bị xóa.
            OrderItem.query.filter_by(product_image=relpath),
        )
    )


def remove_if_unused(relpath):
    """Xóa file trên đĩa và bản trong DB khi không còn sản phẩm/đơn hàng/khách nào dùng.

    Gọi SAU khi đã xóa bản ghi tham chiếu (trong cùng session, trước commit).
    """
    if not relpath:
        return
    db.session.flush()
    if _is_referenced(relpath):
        return
    stored = db.session.get(StoredMedia, relpath)
    if stored is not None:
        db.session.delete(stored)
    path = upload_path(relpath)
    if path and os.path.isfile(path):
        try:
            os.remove(path)
        except OSError:
            pass


def is_video(relpath):
    return relpath.rsplit(".", 1)[-1].lower() in VIDEO_EXTENSIONS


def thumbnail(relpath, width):
    """Tạo (một lần) bản WebP rộng tối đa `width` px, trả về đường dẫn trong cache."""
    if width not in THUMBNAIL_WIDTHS or is_video(relpath):
        return None
    root = current_app.config.get("THUMBNAIL_CACHE_DIR") or os.path.join(
        current_app.instance_path, "thumbs"
    )
    cache_dir = os.path.join(root, str(width))
    cache_path = safe_join(cache_dir, relpath + ".webp")
    if not cache_path:
        return None
    if os.path.isfile(cache_path):
        return cache_path
    source = restore(relpath)
    if not source:
        return None
    try:
        with Image.open(source) as image:
            image.draft("RGB", (width, width))
            image = ImageOps.exif_transpose(image)
            image = image.convert("RGBA" if image.mode in ("RGBA", "LA", "P") else "RGB")
            if image.width > width:
                height = round(image.height * width / image.width)
                image = image.resize((width, height), Image.Resampling.LANCZOS)
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(cache_path), suffix=".tmp")
            with os.fdopen(fd, "wb") as handle:
                image.save(handle, format="WEBP", quality=80, method=4)
            os.replace(tmp, cache_path)
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    return cache_path


def _atomic_write(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    with os.fdopen(fd, "wb") as handle:
        handle.write(content)
    os.replace(tmp, path)
