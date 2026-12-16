"""Định dạng hiển thị dùng chung cho template và API."""


def vnd(value):
    """Giá kiểu Việt Nam: 409000 -> '409.000₫'."""
    try:
        amount = round(float(value or 0))
    except (TypeError, ValueError):
        amount = 0
    return f"{amount:,}".replace(",", ".") + "₫"
