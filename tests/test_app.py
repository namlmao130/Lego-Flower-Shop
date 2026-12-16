"""Regression tests using disposable databases and mocked email delivery."""

import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from werkzeug.datastructures import FileStorage

# These values are set before config.py reads local .env settings.
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["SECRET_KEY"] = "test-only-secret"
os.environ["REQUIRE_POSTGRES"] = "false"

from app import create_app
from app.extensions import db
from app.models import (
    Admin,
    Category,
    ChatMessage,
    Customer,
    Order,
    OrderItem,
    Product,
    StoredMedia,
)
from app.services.email_service import get_reset_serializer
from app.services.image_service import process_and_save_avatar
from app.services.order_service import StockUnavailable, place_order


class AppTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="shop-tests-")
        self.addCleanup(self.directory.cleanup)
        self.app = create_app(
            {
                "TESTING": True,
                "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
                "SQLALCHEMY_ENGINE_OPTIONS": {},
                "SECRET_KEY": "test-only-secret",
                "RATELIMIT_ENABLED": False,
                "CSRF_ENABLED": False,
                "CACHE_TYPE": "NullCache",
                "UPLOAD_FOLDER": self.directory.name,
                "AVATAR_UPLOAD_FOLDER": str(Path(self.directory.name) / "avatars"),
                "THUMBNAIL_CACHE_DIR": str(Path(self.directory.name) / "thumbs"),
            },
            initialize_database=False,
        )
        with self.app.app_context():
            db.create_all()
            category = Category(name="Test flowers")
            product = Product(name="Test bouquet", price=120000, stock=5, category=category)
            customer = Customer(
                phone="0912345678", email="customer@example.test", full_name="Test Customer"
            )
            customer.set_password("original-password")
            admin = Admin(username="admin")
            admin.set_password("test-admin-password")
            db.session.add_all([category, product, customer, admin])
            db.session.commit()
            self.pid, self.cid, self.aid = product.id, customer.id, admin.id
        self.client = self.app.test_client()
        self.addCleanup(self.dispose)

    def dispose(self):
        with self.app.app_context():
            db.session.remove()
            db.engine.dispose()

    def sign_in(self, role):
        with self.client.session_transaction() as session:
            session["_user_id"] = f"{role}-{self.cid if role == 'customer' else self.aid}"
            session["_fresh"] = True

    @staticmethod
    def chat_test_image():
        content = io.BytesIO()
        Image.new("RGB", (1800, 900), "gold").save(content, "PNG")
        content.seek(0)
        return content, "flower.png"

    def test_chat_images_round_trip_and_private_access(self):
        self.app.config["CSRF_ENABLED"] = True
        self.client.get("/")
        with self.client.session_transaction() as session:
            token = session["csrf_token"]
        response = self.client.post("/api/chat/send", data={"image": self.chat_test_image()})
        self.assertEqual(response.status_code, 403)
        response = self.client.post(
            "/api/chat/send",
            data={"image": self.chat_test_image()},
            headers={"X-CSRFToken": token},
        )
        self.assertEqual(response.status_code, 200)
        message = response.json["message"]
        self.assertEqual(message["message"], "")
        url = message["image_url"]
        image_response = self.client.get(url)
        self.assertEqual(image_response.status_code, 200)
        self.assertEqual(image_response.mimetype, "image/webp")
        self.assertIn("no-store", image_response.headers["Cache-Control"])
        with Image.open(io.BytesIO(image_response.data)) as image:
            self.assertEqual(image.size, (1600, 800))
        stranger = self.app.test_client()
        self.assertEqual(stranger.get(url).status_code, 404)
        self.assertEqual(stranger.post("/api/admin/chat/reply").status_code, 403)

        admin_client = self.app.test_client()
        admin_client.get("/admin/login")
        with admin_client.session_transaction() as session:
            session["_user_id"] = f"admin-{self.aid}"
            session["_fresh"] = True
            admin_token = session["csrf_token"]
        self.assertEqual(admin_client.get(url).status_code, 200)
        preview = admin_client.get("/api/admin/chat/conversations").json["conversations"][0]
        self.assertIn("Hình ảnh", preview["last_message"])
        reply = admin_client.post(
            "/api/admin/chat/reply",
            data={
                "session_id": message["session_id"],
                "message": "Mẫu hoa bạn hỏi",
                "image": self.chat_test_image(),
            },
            headers={"X-CSRFToken": admin_token},
        )
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(self.client.get(reply.json["message"]["image_url"]).status_code, 200)
        self.assertEqual(stranger.get(reply.json["message"]["image_url"]).status_code, 404)
        history = self.client.get("/api/chat/messages").json["messages"]
        self.assertEqual(len(history), 2)
        self.assertEqual(history[0]["image_url"], url)
        self.assertNotIn("image_data", history[0])
        # Logging in merges the guest history without losing image authorization.
        self.sign_in("customer")
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(
            self.client.get("/api/chat/messages").json["messages"][0]["image_url"], url
        )

    def test_chat_rejects_invalid_and_oversized_images_without_saving(self):
        from app.models.chat import ChatAttachment
        from app.services.chat_image_service import MAX_UPLOAD_BYTES, prepare_chat_image

        for contents, filename in [
            (b"<script>alert(1)</script>", "photo.jpg"),
            (b"<svg></svg>", "photo.svg"),
            (b"x" * (MAX_UPLOAD_BYTES + 1), "photo.png"),
        ]:
            with self.subTest(filename=filename, size=len(contents)):
                response = self.client.post(
                    "/api/chat/send", data={"image": (io.BytesIO(contents), filename)}
                )
                self.assertEqual(response.status_code, 400)
        with patch("app.services.chat_image_service.MAX_PIXELS", 100):
            buffer, name = self.chat_test_image()
            with self.assertRaises(ValueError):
                prepare_chat_image(FileStorage(buffer, filename=name))
        with self.app.app_context():
            self.assertEqual(ChatMessage.query.count(), 0)
            self.assertEqual(ChatAttachment.query.count(), 0)
        self.assertEqual(self.client.post("/api/chat/send", data={}).status_code, 400)
        self.sign_in("admin")
        response = self.client.post(
            "/api/admin/chat/reply",
            data={"session_id": "missing", "image": self.chat_test_image()},
        )
        self.assertEqual(response.status_code, 404)

    def test_chat_image_table_bootstrap_preserves_existing_messages(self):
        from app.models.chat import ChatAttachment

        with self.app.app_context():
            old = ChatMessage(
                session_id="guest_old",
                sender_type="customer",
                sender_name="Old guest",
                message="Original text",
            )
            db.session.add(old)
            db.session.commit()
            old_id = old.id
            # Simulate the old schema, then the additive startup used by deployments.
            ChatAttachment.__table__.drop(db.engine)
            db.create_all()
            db.create_all()
            db.session.expire_all()
            self.assertEqual(db.session.get(ChatMessage, old_id).message, "Original text")
            self.assertEqual(ChatAttachment.query.count(), 0)
            self.assertEqual(Product.query.count(), 1)

    def test_public_pages_and_error_handlers(self):
        for path in [
            "/",
            "/products",
            "/products?ajax=1",
            f"/product/{self.pid}",
            "/cart",
            "/login",
            "/register",
            "/forgot-password",
            "/orders",
        ]:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(self.client.get("/missing").status_code, 404)
        self.assertEqual(
            self.client.get("/api/missing").json, {"error": "Tài nguyên không tồn tại"}
        )
        self.assertEqual(self.client.get("/health").json["status"], "ok")

    def test_flower_id_page_allows_in_browser_model(self):
        response = self.client.get("/nhan-dien-hoa")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cross-Origin-Opener-Policy"], "same-origin")
        self.assertEqual(response.headers["Cross-Origin-Embedder-Policy"], "credentialless")
        csp = response.headers["Content-Security-Policy"]
        self.assertIn("'wasm-unsafe-eval'", csp)
        self.assertIn("connect-src 'self' https://cdn.jsdelivr.net", csp)
        self.assertIn(b'id="fidCatalog"', response.data)
        self.assertNotIn(
            "wasm-unsafe-eval", self.client.get("/").headers["Content-Security-Policy"]
        )
        # Luồng phụ của onnxruntime chạy với header của chính file worker.
        worker = self.client.get("/static/vendor/ort/ort-wasm-simd-threaded.mjs")
        self.assertEqual(worker.status_code, 200)
        self.assertEqual(worker.headers["Cross-Origin-Embedder-Policy"], "credentialless")
        self.assertIn("'wasm-unsafe-eval'", worker.headers["Content-Security-Policy"])
        worker.close()

    def test_admin_access_is_preserved(self):
        self.assertEqual(self.client.get("/admin/dashboard").status_code, 302)
        self.sign_in("customer")
        self.assertEqual(self.client.get("/admin/dashboard").status_code, 403)
        self.sign_in("admin")
        with self.app.app_context():
            category_id = Category.query.one().id
        for path in [
            "/admin/dashboard",
            "/admin/categories",
            "/admin/orders",
            "/admin/chat",
            "/admin/add",
            f"/admin/edit/{self.pid}",
            "/admin/categories/add",
            f"/admin/categories/edit/{category_id}",
        ]:
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertIn(b"admin-layout", response.data, path)
            self.assertIn(b"/static/css/admin.css", response.data, path)

        category_response = self.client.get("/admin/categories")
        self.assertIn(b"1 s\xe1\xba\xa3n ph\xe1\xba\xa9m", category_response.data)

    def test_vietnamese_search_ranking_and_fields(self):
        from app.services.search_service import search_products

        with self.app.app_context():
            category = Category(name="Quà tặng")
            exact = Product(name="Hoa Hồng Đỏ", price=100, stock=1)
            phrase = Product(name="Bó Hoa Hồng Đỏ Lego", price=100, stock=1)
            description = Product(name="Mẫu đặc biệt", description="hoa hồng đỏ", price=100)
            categorized = Product(name="Tulip", category=category, price=100)
            literal = Product(name="Sale 50%_", price=100)
            db.session.add_all([exact, phrase, description, categorized, literal])
            db.session.commit()

            def matches(q):
                return [p.id for p in search_products(Product.query, q).all()]

            self.assertEqual(matches("HOA hong do"), [exact.id, phrase.id, description.id])
            self.assertEqual(set(matches("đỏ hồng")), {exact.id, phrase.id, description.id})
            self.assertEqual(matches("qua tang tulip"), [categorized.id])
            self.assertEqual(matches("50%_"), [literal.id])
            self.assertEqual(matches("hong nonexistent"), [])
            self.assertEqual(
                matches("ho\u0061 ho\u0302\u0300ng đo\u0309"), [exact.id, phrase.id, description.id]
            )
            category_id = category.id
        for path in ("/", "/products"):
            response = self.client.get(
                path, query_string={"q": "  qua   tang ", "ajax": 1, "category": category_id}
            )
            self.assertEqual(response.status_code, 200)
            self.assertIn("Tulip", response.get_data(as_text=True))
            self.assertNotIn("Mẫu đặc biệt", response.get_data(as_text=True))

    def test_search_keeps_pagination(self):
        with self.app.app_context():
            db.session.add_all([Product(name=f"Hoa Đào {n}", price=100) for n in range(30)])
            db.session.commit()
        first = self.client.get("/products?q=hoa+dao&ajax=1")
        second = self.client.get("/products?q=hoa+dao&page=2&ajax=1")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertIn("Hoa Đào 29", first.get_data(as_text=True))
        self.assertNotIn("Hoa Đào 0</", first.get_data(as_text=True))
        self.assertIn("Hoa Đào 0", second.get_data(as_text=True))

    def test_product_search_uses_shared_frontend_component(self):
        for path in ("/", "/products"):
            with self.subTest(path=path):
                html = self.client.get(path).get_data(as_text=True)
                self.assertIn("data-product-search", html)
                self.assertIn("data-products-container", html)
                self.assertIn("js/components/product-search.js", html)
                self.assertEqual(html.count("data-product-search"), 1)

    def test_base_layout_uses_external_shell_assets(self):
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn("css/app-shell.css", html)
        self.assertIn("js/app-shell.js", html)
        self.assertIn("data-chat-session-id=", html)
        self.assertNotIn("const chatSessionId =", html)
        self.assertIn('class="rainbow-brand-text"', html)

        style_css = (Path(self.app.static_folder) / "css" / "style.css").read_text(encoding="utf-8")
        self.assertIn(".rainbow-brand-text", style_css)
        self.assertIn("rainbowBrandFlow 4s linear infinite", style_css)

        shell_js = (Path(self.app.static_folder) / "js" / "app-shell.js").read_text(
            encoding="utf-8"
        )
        self.assertIn("const POLL_CLOSED = 60000", shell_js)
        self.assertIn("visibilitychange", shell_js)
        self.assertIn("_pollInFlight", shell_js)

    def test_admin_can_manage_homepage_carousel(self):
        with self.app.app_context():
            newer_product = Product(name="Newest not featured", price=150000, stock=2)
            db.session.add(newer_product)
            db.session.commit()

        self.sign_in("admin")
        response = self.client.post(
            f"/admin/carousel/{self.pid}/toggle",
            headers={"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json["success"])
        self.assertTrue(response.json["is_carousel"])
        self.assertEqual(response.json["carousel_count"], 1)

        with self.app.app_context():
            featured = db.session.get(Product, self.pid)
            self.assertTrue(featured.is_carousel)
            self.assertEqual(featured.carousel_order, 1)

        homepage = self.client.get("/").get_data(as_text=True)
        carousel_markup = homepage.split('id="heroCardsTrack"', 1)[1].split("</div>", 1)[0]
        self.assertIn("Test bouquet", carousel_markup)
        self.assertNotIn("Newest not featured", carousel_markup)

        response = self.client.post(f"/admin/carousel/{self.pid}/toggle")
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            featured = db.session.get(Product, self.pid)
            self.assertFalse(featured.is_carousel)
            self.assertIsNone(featured.carousel_order)

    def test_admin_can_bulk_update_and_delete_orders(self):
        with self.app.app_context():
            orders = []
            for suffix in ("A", "B"):
                order = Order(
                    order_code=f"BULK-{suffix}",
                    customer_name="Bulk customer",
                    customer_phone="0900000000",
                    shipping_address="Test address",
                    total_price=120000,
                    status="pending",
                )
                order.items.append(
                    OrderItem(
                        product_id=self.pid,
                        product_name="Test bouquet",
                        product_price=120000,
                        quantity=1,
                        subtotal=120000,
                    )
                )
                orders.append(order)
            db.session.add_all(orders)
            db.session.commit()
            order_ids = [order.id for order in orders]

        self.sign_in("admin")
        response = self.client.post(
            "/admin/orders/bulk",
            data={"order_ids": order_ids, "bulk_action": "status:cancelled"},
        )
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            self.assertEqual(
                {db.session.get(Order, order_id).status for order_id in order_ids},
                {"cancelled"},
            )
            self.assertEqual(db.session.get(Product, self.pid).stock, 7)

        response = self.client.post(
            "/admin/orders/bulk",
            data={"order_ids": order_ids, "bulk_action": "delete"},
        )
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            self.assertEqual(Order.query.filter(Order.id.in_(order_ids)).count(), 0)
            self.assertEqual(db.session.get(Product, self.pid).stock, 7)

    def test_admin_cannot_reopen_cancelled_order_without_stock(self):
        with self.app.app_context():
            order = Order(
                order_code="REOPEN-1",
                customer_name="Reopen",
                customer_phone="0900000000",
                shipping_address="Test address",
                total_price=120000 * 4,
                status="cancelled",
            )
            order.items.append(
                OrderItem(
                    product_id=self.pid,
                    product_name="Test bouquet",
                    product_price=120000,
                    quantity=4,
                    subtotal=120000 * 4,
                )
            )
            db.session.add(order)
            db.session.get(Product, self.pid).stock = 3
            db.session.commit()
            order_id = order.id

        self.sign_in("admin")
        self.client.post(f"/admin/orders/{order_id}/status", data={"status": "pending"})
        with self.app.app_context():
            self.assertEqual(db.session.get(Order, order_id).status, "cancelled")
            self.assertEqual(db.session.get(Product, self.pid).stock, 3)
            db.session.get(Product, self.pid).stock = 10
            db.session.commit()

        self.client.post(f"/admin/orders/{order_id}/status", data={"status": "pending"})
        with self.app.app_context():
            self.assertEqual(db.session.get(Order, order_id).status, "pending")
            self.assertEqual(db.session.get(Product, self.pid).stock, 6)

    def test_checkout_rejects_overlong_fields(self):
        self.client.post("/cart/add", data={"product_id": self.pid, "quantity": 1})
        response = self.client.post(
            "/checkout",
            data={
                "customer_name": "Guest",
                "customer_phone": "0912345678",
                "shipping_address": "x" * 300,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Thông tin quá dài", response.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Order.query.count(), 0)
            self.assertEqual(db.session.get(Product, self.pid).stock, 5)

    def test_reset_link_ignores_forwarded_host(self):
        proxied = create_app({**self.app.config, "TRUST_PROXY": "true"}, initialize_database=False)
        with proxied.app_context():
            db.create_all()
            customer = Customer(phone="0911111111", email="p@example.test", full_name="P")
            customer.set_password("pw-123456")
            db.session.add(customer)
            db.session.commit()
        with patch(
            "app.routes.auth.send_password_reset_email", return_value=(True, "sent")
        ) as send:
            proxied.test_client().post(
                "/forgot-password",
                data={"email": "p@example.test"},
                headers={"X-Forwarded-Host": "evil.example"},
            )
            link = send.call_args.args[1]
        with proxied.app_context():
            db.session.remove()
            db.engine.dispose()
        self.assertNotIn("evil.example", link)

    def test_order_codes_are_hard_to_guess(self):
        from app.services.order_service import generate_order_code

        code = generate_order_code()
        self.assertRegex(code, r"^LF\d{6}[0-9A-F]{8}$")

    def test_customer_login_and_settings(self):
        response = self.client.post(
            "/login",
            data={"login_identifier": "CUSTOMER@example.test", "password": "original-password"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.get("/settings").status_code, 200)
        self.client.get("/logout")
        self.assertEqual(self.client.get("/settings").status_code, 302)

    def test_registration(self):
        response = self.client.post(
            "/register",
            data={
                "full_name": "New Customer",
                "phone": "0987654321",
                "email": "new@example.test",
                "password": "new-password",
                "password2": "new-password",
            },
        )
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            self.assertTrue(
                Customer.query.filter_by(email="new@example.test")
                .one()
                .check_password("new-password")
            )

    def test_cart_checkout_and_order_details(self):
        self.client.post("/cart/add", data={"product_id": self.pid, "quantity": 2})
        self.assertEqual(self.client.get("/checkout").status_code, 200)
        response = self.client.post(
            "/checkout",
            data={
                "customer_name": "Guest",
                "customer_phone": "0912345678",
                "shipping_address": "Test address",
            },
        )
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            order = Order.query.one()
            self.assertEqual(order.total_price, 240000)
            self.assertEqual(order.items[0].quantity, 2)
            self.assertEqual(db.session.get(Product, self.pid).stock, 3)
            order_code = order.order_code
        self.assertEqual(self.client.get(response.location).status_code, 200)
        self.assertEqual(self.client.get(f"/order/{order_code}").status_code, 200)
        with self.client.session_transaction() as session:
            self.assertNotIn("cart", session)

    def test_stock_failure_rolls_back_entire_order(self):
        with self.app.app_context():
            first = db.session.get(Product, self.pid)
            second = Product(name="Sold out", price=10, stock=0)
            db.session.add(second)
            db.session.commit()
            with self.assertRaises(StockUnavailable):
                place_order(
                    [
                        {"product": first, "quantity": 1, "subtotal": first.price},
                        {"product": second, "quantity": 1, "subtotal": second.price},
                    ],
                    first.price + second.price,
                    customer_id=None,
                    customer_name="Test",
                    customer_phone="0912345678",
                    shipping_address="Test",
                    delivery_time="Test",
                    customer_note="",
                )
            self.assertEqual(Order.query.count(), 0)
            self.assertEqual(db.session.get(Product, self.pid).stock, 5)

    def test_password_reset_mail_recipient_and_otp(self):
        with patch(
            "app.routes.auth.send_password_reset_email", return_value=(True, "sent")
        ) as send:
            response = self.client.post("/forgot-password", data={"email": "CUSTOMER@example.test"})
            self.assertEqual(response.status_code, 302)
            recipient, link, code = send.call_args.args
            self.assertEqual(recipient, "customer@example.test")
            self.assertEqual(len(code), 6)
        path = "/reset-password/" + link.rsplit("/", 1)[1]
        self.assertEqual(self.client.get(path).status_code, 200)
        wrong = self.client.post(
            path,
            data={
                "verification_code": "invalid",
                "password": "changed-password",
                "password2": "changed-password",
            },
        )
        self.assertEqual(wrong.status_code, 200)
        with self.app.app_context():
            self.assertTrue(db.session.get(Customer, self.cid).check_password("original-password"))
        success = self.client.post(
            path,
            data={
                "verification_code": code,
                "password": "changed-password",
                "password2": "changed-password",
            },
        )
        self.assertEqual(success.status_code, 302)
        with self.app.app_context():
            self.assertTrue(db.session.get(Customer, self.cid).check_password("changed-password"))

    def test_guest_chat_session_is_server_owned_and_isolated(self):
        guest = self.app.test_client()
        response = guest.post(
            "/api/chat/send",
            json={"message": "Tôi cần tư vấn", "session_id": "session-do-trinh-duyet-chon"},
        )
        self.assertEqual(response.status_code, 200)
        session_id = response.json["message"]["session_id"]
        self.assertTrue(session_id.startswith("guest_"))
        self.assertNotEqual(session_id, "session-do-trinh-duyet-chon")

        other_guest = self.app.test_client()
        stolen = other_guest.get("/api/chat/messages", query_string={"session_id": session_id})
        self.assertEqual(stolen.status_code, 200)
        self.assertEqual(stolen.json["messages"], [])
        self.assertNotEqual(stolen.json["session_id"], session_id)

        own = guest.get("/api/chat/messages")
        self.assertEqual([item["message"] for item in own.json["messages"]], ["Tôi cần tư vấn"])

    def test_chat_delivery_and_read_receipts(self):
        guest = self.app.test_client()
        sent = guest.post("/api/chat/send", json={"message": "Shop còn hàng không?"}).json
        session_id = sent["message"]["session_id"]

        admin = self.app.test_client()
        with admin.session_transaction() as session:
            session["_user_id"] = f"admin-{self.aid}"
            session["_fresh"] = True

        opened = admin.get(f"/api/admin/chat/messages/{session_id}")
        self.assertEqual(opened.status_code, 200)
        self.assertTrue(opened.json["messages"][0]["is_read"])

        reply = admin.post(
            "/api/admin/chat/reply",
            json={"session_id": session_id, "message": "Dạ sản phẩm vẫn còn ạ."},
        )
        self.assertEqual(reply.status_code, 200)
        self.assertFalse(reply.json["message"]["is_read"])

        received = guest.get("/api/chat/messages")
        self.assertEqual(received.status_code, 200)
        self.assertEqual(received.json["customer_read_through_id"], sent["message"]["id"])
        self.assertEqual(received.json["messages"][-1]["message"], "Dạ sản phẩm vẫn còn ạ.")
        with self.app.app_context():
            self.assertTrue(db.session.get(ChatMessage, reply.json["message"]["id"]).is_read)

        self.assertEqual(
            admin.post(
                "/api/admin/chat/reply",
                json={"session_id": "missing", "message": "Không tồn tại"},
            ).status_code,
            404,
        )
        self.assertEqual(
            admin.post(
                "/api/admin/chat/reply",
                json={"session_id": session_id, "message": "x" * 2001},
            ).status_code,
            400,
        )

    def test_guest_chat_merges_after_customer_login(self):
        guest = self.app.test_client()
        original = guest.post("/api/chat/send", json={"message": "Tin nhắn trước đăng nhập"})
        guest_session_id = original.json["message"]["session_id"]
        with guest.session_transaction() as session:
            session["_user_id"] = f"customer-{self.cid}"
            session["_fresh"] = True

        messages = guest.get("/api/chat/messages")
        self.assertEqual(messages.status_code, 200)
        self.assertEqual(messages.json["session_id"], f"cust_{self.cid}")
        with self.app.app_context():
            merged = ChatMessage.query.one()
            self.assertEqual(merged.session_id, f"cust_{self.cid}")
            self.assertEqual(merged.customer_id, self.cid)
            self.assertNotEqual(merged.session_id, guest_session_id)

    def test_invalid_and_expired_reset_links(self):
        for token in ["invalid", "bad.signature.value"]:
            self.assertEqual(
                self.client.get(f"/reset-password/{token}").location, "/forgot-password"
            )
        with self.app.app_context(), patch("itsdangerous.timed.time.time", return_value=1):
            token = get_reset_serializer().dumps(
                {"email": "customer@example.test", "code": "123456"}, salt="password-reset-salt"
            )
        self.assertEqual(self.client.get(f"/reset-password/{token}").location, "/forgot-password")

    def test_password_reset_brevo_route(self):
        self.app.config.update(
            MAIL_PROVIDER="brevo",
            BREVO_API_KEY="test-only",
            BREVO_SENDER_EMAIL="shop@example.test",
        )
        with patch("app.services.email_service.build_opener") as build:
            reply = build.return_value.open.return_value.__enter__.return_value
            reply.status = 201
            reply.read.return_value = b'{"messageId":"test-id"}'
            response = self.client.post("/forgot-password", data={"email": "customer@example.test"})
            self.assertEqual(response.status_code, 302)
            reply.read.return_value = b"{}"
            response = self.client.post("/forgot-password", data={"email": "customer@example.test"})
            self.assertEqual(response.status_code, 200)
            self.assertIn("Hệ thống chưa thể gửi", response.get_data(as_text=True))
            build.return_value.open.reset_mock()
            self.client.post("/forgot-password", data={"email": "unknown@example.test"})
            build.return_value.open.assert_not_called()

    def test_csrf_origin_and_rate_limits(self):
        response = self.client.post(
            "/cart/add", data={"product_id": self.pid}, headers={"Origin": "https://other.example"}
        )
        self.assertEqual(response.status_code, 403)
        limited_app = create_app(
            {**self.app.config, "RATELIMIT_ENABLED": True}, initialize_database=False
        )
        with limited_app.app_context():
            db.create_all()
        limited_client = limited_app.test_client()
        statuses = [limited_client.post("/login", data={}).status_code for _ in range(6)]
        with limited_app.app_context():
            db.session.remove()
            db.engine.dispose()
        self.assertEqual(statuses, [200] * 5 + [429])

    def test_csrf_tokens_required_for_forms_and_ajax(self):
        self.app.config["CSRF_ENABLED"] = True
        self.client.get("/login")
        with self.client.session_transaction() as session:
            token = session["csrf_token"]
        self.assertEqual(self.client.post("/login", data={}).status_code, 403)
        self.assertEqual(self.client.post("/login", data={"csrf_token": "wrong"}).status_code, 403)
        self.assertEqual(self.client.post("/login", data={"csrf_token": token}).status_code, 200)
        self.assertEqual(
            self.client.post(
                "/api/chat/send", json={"message": "hello"}, headers={"X-CSRFToken": token}
            ).status_code,
            200,
        )
        stranger = self.app.test_client()
        self.assertEqual(stranger.post("/login", data={"csrf_token": token}).status_code, 403)

    def test_order_access_is_private(self):
        self.client.post("/cart/add", data={"product_id": self.pid, "quantity": 1})
        self.client.post(
            "/checkout",
            data={
                "customer_name": "Guest",
                "customer_phone": "0912345678",
                "shipping_address": "Private address",
            },
        )
        with self.app.app_context():
            code = Order.query.one().order_code
        stranger = self.app.test_client()
        for path in (f"/order/{code}", f"/order-success/{code}"):
            self.assertEqual(stranger.get(path).status_code, 404)
            self.assertEqual(self.client.get(path).status_code, 200)
        self.assertEqual(stranger.post(f"/order/{code}/cancel").status_code, 404)
        self.assertEqual(stranger.post(f"/order/{code}/reorder").status_code, 404)
        self.assertNotIn(
            "Private address", stranger.get("/orders?identifier=LF").get_data(as_text=True)
        )
        with self.app.app_context():
            self.assertEqual(Order.query.one().status, "pending")

    def test_reset_link_cannot_be_reused(self):
        with patch(
            "app.routes.auth.send_password_reset_email", return_value=(True, "sent")
        ) as send:
            self.client.post("/forgot-password", data={"email": "customer@example.test"})
        _, link, code = send.call_args.args
        path = "/reset-password/" + link.rsplit("/", 1)[1]
        payload = {
            "verification_code": code,
            "password": "first-password",
            "password2": "first-password",
        }
        self.assertEqual(self.client.post(path, data=payload).status_code, 302)
        payload.update(password="stolen-password", password2="stolen-password")
        self.assertEqual(self.client.post(path, data=payload).location, "/forgot-password")
        with self.app.app_context():
            self.assertTrue(db.session.get(Customer, self.cid).check_password("first-password"))

    def test_image_service_and_multiple_app_instances(self):
        buffer = io.BytesIO()
        Image.new("RGB", (500, 400), "red").save(buffer, "PNG")
        buffer.seek(0)
        with self.app.app_context():
            filename, error = process_and_save_avatar(
                FileStorage(buffer, filename="avatar.png"), self.cid
            )
        self.assertIsNone(error)
        with Image.open(Path(self.app.config["AVATAR_UPLOAD_FOLDER"]) / filename) as image:
            self.assertEqual(image.size, (320, 320))
        other = create_app(
            {**self.app.config, "SECRET_KEY": "different-test-key"}, initialize_database=False
        )
        with other.app_context():
            db.create_all()
            self.assertEqual(Product.query.count(), 0)
            db.session.remove()
            db.engine.dispose()
        with self.app.app_context():
            self.assertEqual(Product.query.count(), 1)

    def test_uploads_survive_disk_wipe_and_thumbnails(self):
        self.sign_in("admin")
        image = io.BytesIO()
        Image.new("RGB", (1600, 1200), "pink").save(image, "JPEG")
        image.seek(0)
        response = self.client.post(
            "/admin/add",
            data={"name": "Hoa mới", "price": "150000", "stock": "3", "media": (image, "hoa.jpg")},
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            product = Product.query.filter_by(name="Hoa mới").one()
            filename, product_id = product.thumbnail, product.id
            self.assertIsNotNone(db.session.get(StoredMedia, filename))

        # Render xóa đĩa khi deploy lại: file phải được phục hồi từ DB.
        os.remove(Path(self.app.config["UPLOAD_FOLDER"]) / filename)
        restored = self.client.get(f"/static/uploads/{filename}")
        self.assertEqual(restored.status_code, 200)
        self.assertIn("immutable", restored.headers["Cache-Control"])
        restored.close()

        thumb = self.client.get(f"/img/320/{filename}")
        self.assertEqual(thumb.mimetype, "image/webp")
        with Image.open(io.BytesIO(thumb.data)) as small:
            self.assertEqual(small.size, (320, 240))
        thumb.close()
        self.assertEqual(self.client.get(f"/img/333/{filename}").status_code, 302)
        self.assertEqual(self.client.get("/img/320/../config.py").status_code, 404)
        self.assertEqual(self.client.get("/static/uploads/khong-co.jpg").status_code, 404)

        html = self.client.get("/products").get_data(as_text=True)
        self.assertIn(f"/img/480/{filename}", html)
        self.assertRegex(html, r"css/style\.css\?v=[0-9a-f]{10}")

        self.client.post(f"/admin/delete/{product_id}")
        with self.app.app_context():
            self.assertIsNone(db.session.get(StoredMedia, filename))
        self.assertFalse((Path(self.app.config["UPLOAD_FOLDER"]) / filename).exists())

    def test_chat_widget_only_polls_after_chat_started(self):
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn('data-chat-active="0"', html)
        self.client.post("/api/chat/send", json={"message": "Xin chào shop"})
        self.assertIn('data-chat-active="1"', self.client.get("/").get_data(as_text=True))
        self.sign_in("customer")
        self.assertIn('data-chat-active="1"', self.client.get("/products").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
