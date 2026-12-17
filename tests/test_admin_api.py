from app.main import app


def test_admin_api_routes_are_registered() -> None:
    paths = app.openapi()["paths"]

    assert "/api/v1/admin/auth/login" in paths
    assert "/api/v1/admin/auth/me" in paths
    assert "/api/v1/admin/auth/change-password" in paths
    assert "/api/v1/admin/categories" in paths
    assert "/api/v1/admin/categories/{category_id}" in paths
    assert "/api/v1/admin/products" in paths
    assert "/api/v1/admin/products/{product_id}" in paths
    assert "/api/v1/admin/products/{product_id}/inventory-movements" in paths
    assert "/api/v1/admin/inventory/reconciliation" in paths
    assert "/api/v1/admin/inventory/ledger-integrity" in paths
    assert "/api/v1/admin/orders" in paths
    assert "/api/v1/admin/orders/{order_id}" in paths
    assert "/api/v1/admin/orders/{order_id}/status" in paths
    assert "/api/v1/admin/orders/{order_id}/payment-review" in paths
    assert "/api/v1/admin/orders/{order_id}/payment-review/payments" in paths
    assert "/api/v1/admin/orders/{order_id}/payment-review/settle-multiple" in paths
    assert "/api/v1/admin/orders/{order_id}/payment-checkout/release" in paths
    assert "/api/v1/admin/users" in paths
    assert "/api/v1/admin/users/{user_id}" in paths
    assert "/api/v1/admin/products/{product_id}/stock-movements" in paths
    assert "/api/v1/admin/payment-events" in paths
    assert "/api/v1/admin/payment-events/{event_id}/retry" in paths
    assert "/api/v1/admin/audit-logs" in paths
