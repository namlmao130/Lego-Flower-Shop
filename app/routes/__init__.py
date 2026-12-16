"""Feature route registration without changing existing url_for endpoints."""


def register_routes(app):
    from . import (
        admin,
        admin_categories,
        admin_chat,
        admin_orders,
        admin_products,
        auth,
        cart,
        chat,
        checkout,
        customer,
        flower_id,
        health,
        media,
        orders,
        products,
    )

    # Preserve registration order and endpoint names used in existing templates.
    for module in (
        health,
        media,
        products,
        auth,
        customer,
        cart,
        checkout,
        orders,
        admin,
        admin_products,
        admin_categories,
        admin_orders,
        chat,
        admin_chat,
        flower_id,
    ):
        module.register_routes(app)
