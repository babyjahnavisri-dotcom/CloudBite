"""
Automated pytest suite for CloudBite Food Delivery Application.
Covers pages, static assets, auth, RBAC, CSRF, restaurants, menus, cart,
server-side pricing, order lifecycle, notifications, persistence, and AWS mode integration.
"""

from __future__ import annotations

import os
import sys
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app import create_app


@pytest.fixture()
def demo_db_path(tmp_path):
    return str(tmp_path / "test_demo_data.json")


@pytest.fixture()
def app_instance(demo_db_path):
    app = create_app(
        {
            "TESTING": True,
            "APP_MODE": "demo",
            "DEMO_DATA_FILE": demo_db_path,
            "SECRET_KEY": "test-secret-key",
        }
    )
    return app


@pytest.fixture()
def client(app_instance):
    return app_instance.test_client()


def get_csrf(client) -> str:
    resp = client.get("/api/csrf-token")
    assert resp.status_code == 200
    return resp.get_json()["csrf_token"]


def api_post(client, url: str, json_data: dict, csrf: str | None = None):
    token = csrf or get_csrf(client)
    return client.post(url, json=json_data, headers={"X-CSRF-Token": token})


def api_put(client, url: str, json_data: dict, csrf: str | None = None):
    token = csrf or get_csrf(client)
    return client.put(url, json=json_data, headers={"X-CSRF-Token": token})


def api_delete(client, url: str, csrf: str | None = None):
    token = csrf or get_csrf(client)
    return client.delete(url, headers={"X-CSRF-Token": token})


# ---------------------------------------------------------------------------
# 1. Public Pages & Static Assets
# ---------------------------------------------------------------------------


def test_public_pages_and_assets(client):
    for path in [
        "/",
        "/index.html",
        "/login",
        "/login/",
        "/register",
        "/restaurants",
        "/restaurants/",
        "/restaurants/rest-spice-garden",
        "/cart",
        "/cart/",
        "/admin/login",
        "/static/css/style.css",
        "/static/js/script.js",
        "/static/images/logo.svg",
        "/static/images/hero-food.jpg",
        "/static/images/hyderabadi-chicken-biryani.jpg",
        "/static/images/masala-dosa.jpg",
        "/static/images/margherita-pizza.jpg",
    ]:
        resp = client.get(path)
        assert resp.status_code == 200, f"Failed loading {path}"

    # Verify favicon redirect and clean 404 handling
    fav = client.get("/favicon.ico")
    assert fav.status_code in (200, 302)
    not_found_html = client.get("/non-existent-page")
    assert not_found_html.status_code == 404
    assert "Page Not Found" in not_found_html.get_data(as_text=True)
    not_found_api = client.get("/api/non-existent")
    assert not_found_api.status_code == 404
    assert not_found_api.get_json()["error"] == "Resource not found."

    # Verify WSGI entry point imports cleanly
    from wsgi import app as wsgi_app
    assert wsgi_app is not None

    home_html = client.get("/").get_data(as_text=True)
    assert "Delicious Food, Delivered to Your Door." in home_html

    health = client.get("/api/health").get_json()
    assert health["status"] == "ok"
    assert health["app_mode"] == "demo"
    assert "CloudBiteOrders" in health["dynamodb_tables"]


# ---------------------------------------------------------------------------
# 2. CSRF Protection & Authentication
# ---------------------------------------------------------------------------


def test_csrf_enforced_on_mutations(client):
    resp = client.post("/api/login", json={"email": "a@b.com", "password": "secret"})
    assert resp.status_code == 403
    assert "CSRF" in resp.get_json()["error"]


def test_registration_login_profile_logout(client):
    csrf = get_csrf(client)
    reg = api_post(
        client,
        "/api/register",
        {
            "name": "Meera Krishnan",
            "email": "meera@example.com",
            "phone": "+91 98765 00112",
            "address": "10 Indiranagar 100ft Rd, Bengaluru",
            "password": "StrongPassword1",
        },
        csrf,
    )
    assert reg.status_code == 201
    user = reg.get_json()["user"]
    assert user["role"] == "customer"
    assert "password_hash" not in user
    csrf = reg.get_json()["csrf_token"]

    # Duplicate registration fails
    dup = api_post(
        client,
        "/api/register",
        {
            "name": "Meera Dup",
            "email": "meera@example.com",
            "phone": "+91 98765 00112",
            "address": "10 Indiranagar, Bengaluru",
            "password": "StrongPassword1",
        },
        csrf,
    )
    assert dup.status_code == 409

    # Profile GET and PUT
    prof = client.get("/api/profile")
    assert prof.status_code == 200
    assert prof.get_json()["user"]["email"] == "meera@example.com"

    upd = api_put(
        client,
        "/api/profile",
        {"name": "Meera K.", "address": "22 Koramangala 5th Block, Bengaluru"},
        csrf,
    )
    assert upd.status_code == 200
    assert upd.get_json()["user"]["name"] == "Meera K."

    # Logout
    out = api_post(client, "/api/logout", {}, csrf)
    assert out.status_code == 200
    assert client.get("/api/profile").status_code == 401

    # Re-login
    login = api_post(
        client,
        "/api/login",
        {"email": "meera@example.com", "password": "StrongPassword1"},
    )
    assert login.status_code == 200


# ---------------------------------------------------------------------------
# 3. Restaurants, Search, Cart & Checkout (Server-Validated Pricing)
# ---------------------------------------------------------------------------


def test_restaurants_search_and_cart_workflow(client):
    res_all = client.get("/api/restaurants").get_json()
    assert len(res_all["restaurants"]) >= 6

    res_south = client.get("/api/restaurants?cuisine=South%20Indian").get_json()
    assert all(r["cuisine"] == "South Indian" for r in res_south["restaurants"])

    res_search = client.get("/api/restaurants?q=Biryani").get_json()
    assert any("Spice Garden" in r["name"] for r in res_search["restaurants"])

    # Add item to cart
    csrf = get_csrf(client)
    add1 = api_post(
        client,
        "/api/cart/items",
        {"restaurant_id": "rest-spice-garden", "item_id": "item-sg-01", "quantity": 2},
        csrf,
    )
    assert add1.status_code == 200
    cart = add1.get_json()["cart"]
    assert cart["item_count"] == 2
    assert cart["subtotal"] == 658.0
    assert cart["delivery_fee"] == 0.0  # Free delivery >= 499

    # Different restaurant triggers 409 unless replace_cart=True
    conflict = api_post(
        client,
        "/api/cart/items",
        {"restaurant_id": "rest-dakshina-tiffin", "item_id": "item-dt-01", "quantity": 1},
        csrf,
    )
    assert conflict.status_code == 409

    # Update quantity and remove
    upd = api_put(client, "/api/cart/items/item-sg-01", {"quantity": 1}, csrf)
    assert upd.status_code == 200
    assert upd.get_json()["cart"]["subtotal"] == 329.0
    assert upd.get_json()["cart"]["delivery_fee"] == 40.0

    rem = api_delete(client, "/api/cart/items/item-sg-01", csrf)
    assert rem.status_code == 200
    assert rem.get_json()["cart"]["items"] == []


def test_order_lifecycle_idempotency_and_ownership(app_instance, client):
    # Login as customer Aarav
    login = api_post(
        client,
        "/api/login",
        {"email": "aarav@cloudbite.demo", "password": "Customer@123"},
    )
    assert login.status_code == 200
    csrf = login.get_json()["csrf_token"]

    # Place order (attempting to inject bogus price should be ignored by server)
    order_payload = {
        "restaurant_id": "rest-spice-garden",
        "items": [{"item_id": "item-sg-01", "quantity": 1, "price": 1.0}],
        "delivery_address": "42 MG Road, Bengaluru",
        "phone": "+91 98765 43210",
        "payment_method": "Cash on Delivery",
        "idempotency_key": "unique-order-key-001",
    }
    placed = api_post(client, "/api/orders", order_payload, csrf)
    assert placed.status_code == 201
    order = placed.get_json()["order"]
    assert order["subtotal"] == 329.0  # Server price, NOT 1.0
    assert order["status"] == "Pending"
    assert placed.get_json()["notification"]["channel"] == "LOCAL_SIMULATION"

    # Duplicate submission with same idempotency_key returns existing order
    dup = api_post(client, "/api/orders", order_payload, csrf)
    assert dup.status_code == 200
    assert dup.get_json()["duplicate_prevented"] is True
    assert dup.get_json()["order"]["order_id"] == order["order_id"]

    # Customer pages render properly
    for page in [
        "/checkout",
        f"/order-success/{order['order_id']}",
        "/my-orders",
        f"/track-order/{order['order_id']}",
        "/profile",
    ]:
        assert client.get(page).status_code == 200

    # Another customer cannot access Aarav's order
    other_client = app_instance.test_client()
    api_post(
        other_client,
        "/api/login",
        {"email": "priya@cloudbite.demo", "password": "Customer@123"},
    )
    forbidden = other_client.get(f"/api/orders/{order['order_id']}")
    assert forbidden.status_code == 403

    # Restaurant partner logs in, accepts, prepares, dispatches, delivers
    rest_client = app_instance.test_client()
    r_login = api_post(
        rest_client,
        "/api/login",
        {"email": "owner.spice@cloudbite.demo", "password": "Restaurant@123"},
    )
    assert r_login.status_code == 200
    r_csrf = r_login.get_json()["csrf_token"]
    assert rest_client.get("/restaurant/dashboard").status_code == 200
    assert rest_client.get("/api/restaurant/dashboard").status_code == 200

    for next_status in ["Confirmed", "Preparing", "Out for Delivery", "Delivered"]:
        step = api_put(
            rest_client,
            f"/api/orders/{order['order_id']}/status",
            {"status": next_status},
            r_csrf,
        )
        assert step.status_code == 200
        assert step.get_json()["order"]["status"] == next_status

    # Invalid transition after Delivered fails
    bad_step = api_put(
        rest_client,
        f"/api/orders/{order['order_id']}/status",
        {"status": "Cancelled"},
        r_csrf,
    )
    assert bad_step.status_code == 400


def test_customer_cancel_pending_order(client):
    login = api_post(
        client,
        "/api/login",
        {"email": "aarav@cloudbite.demo", "password": "Customer@123"},
    )
    csrf = login.get_json()["csrf_token"]
    placed = api_post(
        client,
        "/api/orders",
        {
            "restaurant_id": "rest-dakshina-tiffin",
            "items": [{"item_id": "item-dt-01", "quantity": 1}],
            "delivery_address": "42 MG Road, Bengaluru",
            "phone": "+91 98765 43210",
            "payment_method": "Cash on Delivery",
        },
        csrf,
    )
    order_id = placed.get_json()["order"]["order_id"]

    cancelled = api_delete(client, f"/api/orders/{order_id}", csrf)
    assert cancelled.status_code == 200
    assert cancelled.get_json()["order"]["status"] == "Cancelled"


# ---------------------------------------------------------------------------
# 4. Admin Initialization, RBAC, CRUD & Persistence Across Restart
# ---------------------------------------------------------------------------


def test_admin_rbac_crud_and_restart_persistence(demo_db_path, app_instance, client):
    # Customer cannot access admin dashboard
    api_post(
        client,
        "/api/login",
        {"email": "aarav@cloudbite.demo", "password": "Customer@123"},
    )
    assert client.get("/api/admin/dashboard").status_code == 403

    # Safe demo admin initialization on fresh admin client
    admin_client = app_instance.test_client()
    init_resp = api_post(
        admin_client,
        "/api/demo/init-admin",
        {"email": "admin@cloudbite.local", "password": "AdminSecurePassword!"},
    )
    assert init_resp.status_code == 201

    # Second initialization attempt fails
    dup_init = api_post(
        admin_client,
        "/api/demo/init-admin",
        {"email": "admin2@cloudbite.local", "password": "AdminSecurePassword!"},
    )
    assert dup_init.status_code == 409

    # Admin login
    a_login = api_post(
        admin_client,
        "/api/admin/login",
        {"email": "admin@cloudbite.local", "password": "AdminSecurePassword!"},
    )
    assert a_login.status_code == 200
    a_csrf = a_login.get_json()["csrf_token"]

    # Admin pages load
    for page in [
        "/admin/dashboard",
        "/admin/restaurants",
        "/admin/menu",
        "/admin/orders",
    ]:
        assert admin_client.get(page).status_code == 200

    dash = admin_client.get("/api/admin/dashboard").get_json()
    assert dash["stats"]["total_restaurants"] >= 6
    assert dash["stats"]["total_customers"] >= 2

    # Create a new restaurant & menu item
    new_rest = api_post(
        admin_client,
        "/api/restaurants",
        {
            "name": "Coastal Curry House",
            "cuisine": "South Indian",
            "address": "Mangalore Beach Road",
            "description": "Coastal specialties",
        },
        a_csrf,
    )
    assert new_rest.status_code == 201
    rest_id = new_rest.get_json()["restaurant"]["restaurant_id"]

    new_item = api_post(
        admin_client,
        "/api/menu",
        {
            "restaurant_id": rest_id,
            "name": "Neer Dosa & Gassi",
            "price": 210.0,
            "category": "South Indian",
        },
        a_csrf,
    )
    assert new_item.status_code == 201

    # Add category
    cat_resp = api_post(admin_client, "/api/categories", {"name": "Coastal"}, a_csrf)
    assert cat_resp.status_code == 201

    # Simulate application restart with a new Flask app instance reading same JSON file
    restarted_app = create_app(
        {
            "TESTING": True,
            "APP_MODE": "demo",
            "DEMO_DATA_FILE": demo_db_path,
            "SECRET_KEY": "test-secret-key",
        }
    )
    restarted_client = restarted_app.test_client()
    fetched = restarted_client.get(f"/api/restaurants/{rest_id}")
    assert fetched.status_code == 200
    assert fetched.get_json()["restaurant"]["name"] == "Coastal Curry House"
    assert any(i["name"] == "Neer Dosa & Gassi" for i in fetched.get_json()["menu"])


# ---------------------------------------------------------------------------
# 5. AWS Mode Integration Verification (Mocked Boto3 DynamoDB & SNS)
# ---------------------------------------------------------------------------


def test_aws_mode_dynamodb_and_sns_integration_paths():
    mock_ddb = MagicMock()
    mock_table = MagicMock()
    mock_ddb.Table.return_value = mock_table
    mock_table.scan.return_value = {"Items": []}
    mock_table.get_item.return_value = {
        "Item": {
            "restaurant_id": "rest-aws-1",
            "name": "AWS Cloud Kitchen",
            "cuisine": "North Indian",
            "is_active": True,
        }
    }
    mock_sns = MagicMock()
    mock_sns.publish.return_value = {"MessageId": "sns-msg-12345"}

    with patch("app.boto3.resource", return_value=mock_ddb), patch(
        "app.boto3.client", return_value=mock_sns
    ):
        aws_app = create_app(
            {
                "TESTING": True,
                "APP_MODE": "aws",
                "AWS_REGION": "us-east-1",
                "SNS_TOPIC_ARN": "arn:aws:sns:us-east-1:123456789012:CloudBiteOrders",
                "SECRET_KEY": "aws-test-secret",
            }
        )
        store = aws_app.extensions["cloudbite_store"]
        notifier = aws_app.extensions["cloudbite_notifier"]

        rest = store.get_restaurant("rest-aws-1")
        assert rest["name"] == "AWS Cloud Kitchen"
        mock_table.get_item.assert_called_with(Key={"restaurant_id": "rest-aws-1"})

        sample_order = {
            "order_id": "ORD-AWS-1",
            "customer_id": "cust-1",
            "restaurant_id": "rest-aws-1",
            "restaurant_name": "AWS Cloud Kitchen",
            "total_amount": 250.0,
        }
        notif = notifier.notify_order_event(sample_order, "Pending")
        assert notif["channel"] == "AWS_SNS"
        assert notif["status"] == "PUBLISHED"
        assert notif["sns_message_id"] == "sns-msg-12345"
        mock_sns.publish.assert_called_once()
