"""Bản sao ảnh tải lên lưu trong database.

Render Free không có ổ đĩa lâu dài: mỗi lần deploy, thư mục static/uploads trở về
đúng như trong git, nên ảnh admin/khách tải lên sau đó sẽ mất. Lưu thêm một bản
trong DB để có thể phục hồi file khi đĩa bị xóa.
"""

from datetime import datetime

from app.extensions import db


class StoredMedia(db.Model):
    __tablename__ = "stored_media"
    # Đường dẫn tương đối trong static/uploads, VD "12_ab12cd34_hoa.jpg" hoặc "avatars/x.webp".
    path = db.Column(db.String(300), primary_key=True)
    content = db.Column(db.LargeBinary, nullable=False)
    mimetype = db.Column(db.String(100), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
