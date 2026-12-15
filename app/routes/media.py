"""Routes / media: file tải lên (có phục hồi từ DB) và ảnh thu nhỏ WebP."""

import os

from flask import abort, redirect, send_file, url_for

from app.extensions import limiter
from app.services import media_service

ONE_YEAR = 31536000


@limiter.exempt
def uploaded_file(filename):
    path = media_service.restore(filename)
    if not path:
        abort(404)
    return send_file(path, conditional=True, max_age=ONE_YEAR)


@limiter.exempt
def thumbnail(width, filename):
    path = media_service.thumbnail(filename, width)
    if not path:
        # Video hoặc file không đọc được: trả về file gốc.
        if media_service.restore(filename):
            return redirect(url_for("uploaded_file", filename=filename))
        abort(404)
    return send_file(path, mimetype="image/webp", conditional=True, max_age=ONE_YEAR)


def thumb_url(filename, width=480):
    """Dùng trong template: ảnh nhỏ cho thẻ sản phẩm, giỏ hàng, đơn hàng."""
    if not filename:
        return ""
    if media_service.is_video(filename) or width not in media_service.THUMBNAIL_WIDTHS:
        return url_for("uploaded_file", filename=filename)
    return url_for("thumbnail", width=width, filename=filename)


def register_routes(app):
    app.route("/static/uploads/<path:filename>", endpoint="uploaded_file")(uploaded_file)
    app.route("/img/<int:width>/<path:filename>", endpoint="thumbnail")(thumbnail)
    app.jinja_env.globals["thumb_url"] = thumb_url
    os.makedirs(app.instance_path, exist_ok=True)
