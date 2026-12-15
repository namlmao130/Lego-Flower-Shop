"""Routes / admin products."""

import math

from flask import flash, jsonify, redirect, render_template, request, url_for

from app.extensions import db
from app.models import Category, Product, ProductMedia, Review
from app.security import admin_required
from app.services import media_service
from app.services.catalog_service import get_cached_categories
from app.services.image_service import save_media_files

MAX_CAROUSEL_PRODUCTS = 6


def _read_product_form():
    """Validate the product form; bad input used to raise ValueError and return HTTP 500."""
    errors = []
    name = (request.form.get("name") or "").strip()
    if not name:
        errors.append("Vui lòng nhập tên sản phẩm.")
    elif len(name) > 200:
        errors.append("Tên sản phẩm tối đa 200 ký tự.")

    try:
        price = float(request.form.get("price", ""))
        if not math.isfinite(price) or price < 0:
            raise ValueError
    except (TypeError, ValueError):
        price = None
        errors.append("Giá phải là số không âm.")

    try:
        stock = int(request.form.get("stock") or 0)
        if stock < 0:
            raise ValueError
    except (TypeError, ValueError):
        stock = None
        errors.append("Tồn kho phải là số nguyên không âm.")

    category_id = None
    raw_category = request.form.get("category_id") or None
    if raw_category is not None:
        try:
            category_id = int(raw_category)
        except (TypeError, ValueError):
            errors.append("Danh mục không hợp lệ.")
        else:
            if db.session.get(Category, category_id) is None:
                errors.append("Danh mục không tồn tại.")

    data = {
        "name": name,
        "price": price,
        "description": request.form.get("description"),
        "stock": stock,
        "category_id": category_id,
    }
    return data, errors


@admin_required
def admin_add_product():
    categories = get_cached_categories()

    if request.method == "POST":
        data, errors = _read_product_form()
        if errors:
            for error in errors:
                flash(error, "error")
            return render_template("admin/add_product.html", categories=categories), 400

        new_product = Product(**data)
        db.session.add(new_product)
        db.session.flush()  # để có new_product.id trước khi lưu file

        # Lưu nhiều ảnh/video cùng lúc
        media_files = request.files.getlist("media")
        for media in save_media_files(media_files, new_product.id):
            db.session.add(media)

        db.session.commit()
        flash("Đã thêm sản phẩm thành công!", "success")
        return redirect(url_for("admin_dashboard"))

    return render_template("admin/add_product.html", categories=categories)


@admin_required
def admin_edit_product(product_id):
    product = Product.query.get_or_404(product_id)
    categories = get_cached_categories()

    if request.method == "POST":
        data, errors = _read_product_form()
        if errors:
            for error in errors:
                flash(error, "error")
            return (
                render_template("admin/edit_product.html", product=product, categories=categories),
                400,
            )
        for field, value in data.items():
            setattr(product, field, value)

        # Thêm ảnh/video mới (không xóa ảnh cũ, xóa riêng qua nút Xóa ở từng ảnh)
        media_files = request.files.getlist("media")
        for media in save_media_files(media_files, product.id):
            db.session.add(media)

        db.session.commit()
        flash("Đã cập nhật sản phẩm!", "success")
        return redirect(url_for("admin_dashboard"))

    return render_template("admin/edit_product.html", product=product, categories=categories)


def _media_files(product):
    files = [m.filename for m in product.media]
    if product.image:
        files.append(product.image)
    return files


def _delete_product(product):
    """Xóa sản phẩm rồi dọn file ảnh/video không còn sản phẩm hay đơn hàng nào dùng."""
    files = _media_files(product)
    db.session.delete(product)
    for filename in files:
        media_service.remove_if_unused(filename)


@admin_required
def admin_delete_media(media_id):
    media = ProductMedia.query.get_or_404(media_id)
    product_id = media.product_id
    filename = media.filename
    db.session.delete(media)
    media_service.remove_if_unused(filename)
    db.session.commit()
    flash("Đã xóa ảnh/video!", "success")
    return redirect(url_for("admin_edit_product", product_id=product_id))


@admin_required
def admin_delete_review(review_id):
    # Cho phép admin xóa các đánh giá spam / không phù hợp
    review = Review.query.get_or_404(review_id)
    product_id = review.product_id
    db.session.delete(review)
    db.session.commit()
    flash("Đã xóa đánh giá!", "success")
    return redirect(url_for("product_detail", product_id=product_id))


@admin_required
def admin_delete_product(product_id):
    product = Product.query.get_or_404(product_id)
    _delete_product(product)
    db.session.commit()
    flash("Đã xóa sản phẩm thành công!", "success")
    return redirect(url_for("admin_dashboard"))


@admin_required
def admin_delete_multiple():
    product_ids = request.form.getlist("product_ids")
    if not product_ids:
        flash("Chưa chọn sản phẩm nào để xóa!", "error")
        return redirect(url_for("admin_dashboard"))

    ids = [int(pid) for pid in product_ids if str(pid).isdigit()]
    products = Product.query.filter(Product.id.in_(ids)).all() if ids else []
    for product in products:
        _delete_product(product)
    db.session.commit()
    flash(f"Đã xóa thành công {len(products)} sản phẩm!", "success")
    return redirect(url_for("admin_dashboard"))


@admin_required
def admin_toggle_carousel(product_id):
    """Add or remove a product from the homepage carousel."""
    product = Product.query.get_or_404(product_id)
    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"

    if product.is_carousel:
        product.is_carousel = False
        product.carousel_order = None
        message = f'Đã gỡ "{product.name}" khỏi carousel.'
    else:
        carousel_count = Product.query.filter_by(is_carousel=True).count()
        if carousel_count >= MAX_CAROUSEL_PRODUCTS:
            message = (
                f"Carousel chỉ hiển thị tối đa {MAX_CAROUSEL_PRODUCTS} sản phẩm. "
                "Hãy gỡ một sản phẩm trước."
            )
            if is_ajax:
                return jsonify(success=False, error=message, carousel_count=carousel_count), 409
            flash(message, "warning")
            return redirect(url_for("admin_dashboard"))

        highest_order = db.session.query(db.func.max(Product.carousel_order)).scalar() or 0
        product.is_carousel = True
        product.carousel_order = highest_order + 1
        message = f'Đã thêm "{product.name}" vào carousel.'

    db.session.commit()
    carousel_count = Product.query.filter_by(is_carousel=True).count()
    if is_ajax:
        return jsonify(
            success=True,
            message=message,
            is_carousel=product.is_carousel,
            carousel_count=carousel_count,
            max_carousel_products=MAX_CAROUSEL_PRODUCTS,
        )
    flash(message, "success")
    return redirect(url_for("admin_dashboard"))


def register_routes(app):
    """Register handlers, retaining the public endpoint names."""
    app.route("/admin/add", methods=["GET", "POST"])(admin_add_product)
    app.route("/admin/edit/<int:product_id>", methods=["GET", "POST"])(admin_edit_product)
    app.route("/admin/media/delete/<int:media_id>", methods=["POST"])(admin_delete_media)
    app.route("/admin/review/delete/<int:review_id>", methods=["POST"])(admin_delete_review)
    app.route("/admin/delete/<int:product_id>", methods=["POST"])(admin_delete_product)
    app.route("/admin/delete_multiple", methods=["POST"])(admin_delete_multiple)
    app.route("/admin/carousel/<int:product_id>/toggle", methods=["POST"])(admin_toggle_carousel)
