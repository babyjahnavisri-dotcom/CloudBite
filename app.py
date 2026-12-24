"""
CloudBite - Complete Full-Stack AWS Food Delivery Application
All backend business logic, REST APIs, database abstraction (Local Demo JSON & AWS DynamoDB),
notification service (Local simulation & AWS SNS), authentication, RBAC, and HTML routes
are contained cleanly inside this single module.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import threading
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from functools import wraps
from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
from dotenv import load_dotenv
from flask import (
    Flask,
    abort,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

# Load environment variables from .env if present
load_dotenv()

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
INSTANCE_DIR = os.path.join(BASE_DIR, "instance")
try:
    os.makedirs(INSTANCE_DIR, exist_ok=True)
except OSError:
    INSTANCE_DIR = os.path.join(os.environ.get("TMPDIR", "/tmp"), "cloudbite_instance")
    os.makedirs(INSTANCE_DIR, exist_ok=True)

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("cloudbite")

# ---------------------------------------------------------------------------
# Domain Constants & DynamoDB Schema Definitions
# ---------------------------------------------------------------------------

ORDER_STATUSES = [
    "Pending",
    "Confirmed",
    "Preparing",
    "Out for Delivery",
    "Delivered",
    "Cancelled",
    "Rejected",
]

ALLOWED_STATUS_TRANSITIONS: dict[str, list[str]] = {
    "Pending": ["Confirmed", "Rejected", "Cancelled"],
    "Confirmed": ["Preparing", "Cancelled"],
    "Preparing": ["Out for Delivery", "Cancelled"],
    "Out for Delivery": ["Delivered"],
    "Delivered": [],
    "Cancelled": [],
    "Rejected": [],
}

DEFAULT_CATEGORIES = [
    "Biryani",
    "South Indian",
    "North Indian",
    "Chinese",
    "Pizza",
    "Burgers",
    "Desserts",
    "Beverages",
]

DYNAMODB_SCHEMA: dict[str, Any] = {
    "CloudBiteUsers": {
        "partition_key": "user_id",
        "sort_key": None,
        "attributes": [
            "user_id",
            "name",
            "email",
            "password_hash",
            "phone",
            "address",
            "role",
            "restaurant_id",
            "created_at",
        ],
        "gsis": [
            {
                "index_name": "EmailIndex",
                "partition_key": "email",
                "sort_key": None,
                "purpose": "Efficient login and duplicate-email verification without scanning.",
            }
        ],
    },
    "CloudBiteRestaurants": {
        "partition_key": "restaurant_id",
        "sort_key": None,
        "attributes": [
            "restaurant_id",
            "name",
            "description",
            "cuisine",
            "address",
            "image",
            "rating",
            "delivery_time",
            "is_active",
            "owner_id",
            "created_at",
        ],
        "gsis": [
            {
                "index_name": "CuisineIndex",
                "partition_key": "cuisine",
                "sort_key": "restaurant_id",
                "purpose": "Filter restaurants by cuisine efficiently.",
            }
        ],
    },
    "CloudBiteMenu": {
        "partition_key": "restaurant_id",
        "sort_key": "item_id",
        "attributes": [
            "restaurant_id",
            "item_id",
            "name",
            "description",
            "price",
            "category",
            "image",
            "available",
            "is_veg",
            "created_at",
        ],
        "gsis": [
            {
                "index_name": "CategoryIndex",
                "partition_key": "category",
                "sort_key": "item_id",
                "purpose": "Browse food items by category across restaurants.",
            }
        ],
    },
    "CloudBiteOrders": {
        "partition_key": "order_id",
        "sort_key": None,
        "attributes": [
            "order_id",
            "customer_id",
            "customer_name",
            "customer_phone",
            "restaurant_id",
            "restaurant_name",
            "items",
            "subtotal",
            "delivery_fee",
            "tax_amount",
            "total_amount",
            "delivery_address",
            "delivery_notes",
            "status",
            "payment_method",
            "idempotency_key",
            "created_at",
            "updated_at",
        ],
        "gsis": [
            {
                "index_name": "CustomerOrdersIndex",
                "partition_key": "customer_id",
                "sort_key": "created_at",
                "purpose": "Query a customer's chronological order history.",
            },
            {
                "index_name": "RestaurantOrdersIndex",
                "partition_key": "restaurant_id",
                "sort_key": "created_at",
                "purpose": "Query incoming orders for a specific restaurant.",
            },
            {
                "index_name": "StatusOrdersIndex",
                "partition_key": "status",
                "sort_key": "created_at",
                "purpose": "Filter orders by lifecycle status for operations and admin.",
            },
        ],
    },
    "CloudBiteNotifications": {
        "partition_key": "notification_id",
        "sort_key": None,
        "attributes": [
            "notification_id",
            "user_id",
            "order_id",
            "message",
            "channel",
            "status",
            "created_at",
            "is_read",
        ],
        "gsis": [
            {
                "index_name": "UserNotificationsIndex",
                "partition_key": "user_id",
                "sort_key": "created_at",
                "purpose": "Query a user's notification inbox ordered by creation time.",
            }
        ],
    },
}

CATEGORY_META_KEY = "__CLOUDBITE_CATEGORIES__"

# ---------------------------------------------------------------------------
# Helper Utilities
# ---------------------------------------------------------------------------

EMAIL_REGEX = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
PHONE_REGEX = re.compile(r"^[0-9+\-\s()]{7,20}$")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def to_decimal(value: Any) -> Any:
    if isinstance(value, float):
        return Decimal(str(round(value, 2)))
    if isinstance(value, dict):
        return {k: to_decimal(v) for k, v in value.items()}
    if isinstance(value, list):
        return [to_decimal(v) for v in value]
    return value


def from_decimal(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value % 1 == 0 else float(value)
    if isinstance(value, dict):
        return {k: from_decimal(v) for k, v in value.items()}
    if isinstance(value, list):
        return [from_decimal(v) for v in value]
    return value


def sanitize_user(user: dict[str, Any] | None) -> dict[str, Any] | None:
    if not user:
        return None
    cleaned = dict(user)
    cleaned.pop("password_hash", None)
    return cleaned


def validate_email(email: str) -> bool:
    return bool(email and len(email) <= 120 and EMAIL_REGEX.match(email.strip()))


def validate_phone(phone: str) -> bool:
    return bool(phone and PHONE_REGEX.match(phone.strip()))


def paginate_list(items: list[dict[str, Any]], page: int, limit: int) -> dict[str, Any]:
    page = max(1, page)
    limit = max(1, min(limit, 100))
    total = len(items)
    start = (page - 1) * limit
    end = start + limit
    return {
        "items": items[start:end],
        "page": page,
        "limit": limit,
        "total": total,
        "has_more": end < total,
    }


def compute_order_pricing(line_items: list[dict[str, Any]]) -> dict[str, float]:
    subtotal = round(sum(float(i["price"]) * int(i["quantity"]) for i in line_items), 2)
    delivery_fee = 0.0 if subtotal >= 499.0 or subtotal == 0.0 else 40.0
    tax_amount = round(subtotal * 0.05, 2)
    total_amount = round(subtotal + delivery_fee + tax_amount, 2)
    return {
        "subtotal": subtotal,
        "delivery_fee": delivery_fee,
        "tax_amount": tax_amount,
        "total_amount": total_amount,
    }


# ---------------------------------------------------------------------------
# Demo Seed Dataset
# ---------------------------------------------------------------------------


def build_initial_demo_data() -> dict[str, Any]:
    now = utc_now_iso()
    users = [
        {
            "user_id": "cust-aarav-001",
            "name": "Aarav Sharma",
            "email": "aarav@cloudbite.demo",
            "password_hash": generate_password_hash("Customer@123"),
            "phone": "+91 98765 43210",
            "address": "42 MG Road, Indiranagar, Bengaluru 560038",
            "role": "customer",
            "restaurant_id": None,
            "created_at": now,
        },
        {
            "user_id": "cust-priya-002",
            "name": "Priya Nair",
            "email": "priya@cloudbite.demo",
            "password_hash": generate_password_hash("Customer@123"),
            "phone": "+91 98111 22334",
            "address": "18 Park Street, Koramangala 4th Block, Bengaluru 560034",
            "role": "customer",
            "restaurant_id": None,
            "created_at": now,
        },
        {
            "user_id": "owner-spice-001",
            "name": "Vikram Malhotra",
            "email": "owner.spice@cloudbite.demo",
            "password_hash": generate_password_hash("Restaurant@123"),
            "phone": "+91 99001 11223",
            "address": "12 Residency Road, Bengaluru",
            "role": "restaurant",
            "restaurant_id": "rest-spice-garden",
            "created_at": now,
        },
        {
            "user_id": "owner-dakshina-002",
            "name": "Lakshmi Subramanian",
            "email": "owner.dakshina@cloudbite.demo",
            "password_hash": generate_password_hash("Restaurant@123"),
            "phone": "+91 99002 44556",
            "address": "88 Jayanagar 3rd Block, Bengaluru",
            "role": "restaurant",
            "restaurant_id": "rest-dakshina-tiffin",
            "created_at": now,
        },
    ]

    restaurants = [
        {
            "restaurant_id": "rest-spice-garden",
            "name": "Spice Garden Royal",
            "description": "Authentic charcoal-smoked Hyderabadi biryanis, slow-cooked Mughlai curries, and buttery tandoori breads.",
            "cuisine": "North Indian",
            "address": "12 Residency Road, Ashok Nagar, Bengaluru",
            "image": "/static/images/restaurant-spice-garden.jpg",
            "rating": 4.8,
            "delivery_time": "25-35 mins",
            "is_active": True,
            "owner_id": "owner-spice-001",
            "created_at": now,
        },
        {
            "restaurant_id": "rest-dakshina-tiffin",
            "name": "Dakshina Tiffin House",
            "description": "Crispy ghee roast dosas, fluffy Mallige idlis, filter kaapi, and traditional South Indian meals.",
            "cuisine": "South Indian",
            "address": "88 11th Main, Jayanagar 3rd Block, Bengaluru",
            "image": "/static/images/restaurant-dakshina-tiffin.jpg",
            "rating": 4.7,
            "delivery_time": "20-30 mins",
            "is_active": True,
            "owner_id": "owner-dakshina-002",
            "created_at": now,
        },
        {
            "restaurant_id": "rest-wok-dragon",
            "name": "Wok & Dragon Express",
            "description": "High-flame tossed Hakka noodles, crispy chili paneer, Schezwan fried rice, and steaming dimsums.",
            "cuisine": "Chinese",
            "address": "24 Church Street, Shanthala Nagar, Bengaluru",
            "image": "/static/images/restaurant-wok-dragon.jpg",
            "rating": 4.6,
            "delivery_time": "25-35 mins",
            "is_active": True,
            "owner_id": None,
            "created_at": now,
        },
        {
            "restaurant_id": "rest-ovencraft",
            "name": "OvenCraft Woodfire Pizza",
            "description": "Hand-stretched 48-hour fermented sourdough pizzas baked in a 450°C stone oven with fresh mozzarella.",
            "cuisine": "Pizza",
            "address": "100 Feet Road, Indiranagar, Bengaluru",
            "image": "/static/images/restaurant-ovencraft.jpg",
            "rating": 4.8,
            "delivery_time": "30-40 mins",
            "is_active": True,
            "owner_id": None,
            "created_at": now,
        },
        {
            "restaurant_id": "rest-grill-bun",
            "name": "Grill & Bun Co.",
            "description": "Juicy flame-grilled smash burgers, crispy peri-peri fries, and thick cold-brewed shakes.",
            "cuisine": "Burgers",
            "address": "7th Block, Koramangala, Bengaluru",
            "image": "/static/images/restaurant-grill-bun.jpg",
            "rating": 4.5,
            "delivery_time": "20-30 mins",
            "is_active": True,
            "owner_id": None,
            "created_at": now,
        },
        {
            "restaurant_id": "rest-mithai-brew",
            "name": "Mithai & Brew Kitchen",
            "description": "Warm saffron gulab jamuns, molten Belgian chocolate desserts, mango lassi, and artisan cold coffees.",
            "cuisine": "Desserts",
            "address": "Lavelle Road, Bengaluru",
            "image": "/static/images/restaurant-mithai-brew.jpg",
            "rating": 4.9,
            "delivery_time": "15-25 mins",
            "is_active": True,
            "owner_id": None,
            "created_at": now,
        },
    ]

    menu_items = [
        # Spice Garden Royal (North Indian & Biryani)
        {
            "restaurant_id": "rest-spice-garden",
            "item_id": "item-sg-01",
            "name": "Hyderabadi Chicken Dum Biryani",
            "description": "Long-grain aged basmati rice layered with saffron, caramelized onions, and tender spiced chicken, served with mirchi ka salan and raita.",
            "price": 329.0,
            "category": "Biryani",
            "image": "/static/images/hyderabadi-chicken-biryani.jpg",
            "available": True,
            "is_veg": False,
            "created_at": now,
        },
        {
            "restaurant_id": "rest-spice-garden",
            "item_id": "item-sg-02",
            "name": "Subz Zafrani Veg Biryani",
            "description": "Fragrant basmati rice slow-cooked with seasonal garden vegetables, paneer cubes, mint, and rose water.",
            "price": 269.0,
            "category": "Biryani",
            "image": "/static/images/veg-biryani.jpg",
            "available": True,
            "is_veg": True,
            "created_at": now,
        },
        {
            "restaurant_id": "rest-spice-garden",
            "item_id": "item-sg-03",
            "name": "Old Delhi Butter Chicken",
            "description": "Char-grilled chicken tikka simmered in velvety tomato-cashew makhani gravy with fenugreek.",
            "price": 349.0,
            "category": "North Indian",
            "image": "/static/images/butter-chicken.jpg",
            "available": True,
            "is_veg": False,
            "created_at": now,
        },
        {
            "restaurant_id": "rest-spice-garden",
            "item_id": "item-sg-04",
            "name": "Paneer Butter Masala & Garlic Naan",
            "description": "Soft cottage cheese cubes in rich spiced tomato cream sauce paired with two crisp tandoori garlic naans.",
            "price": 299.0,
            "category": "North Indian",
            "image": "/static/images/paneer-naan.jpg",
            "available": True,
            "is_veg": True,
            "created_at": now,
        },
        {
            "restaurant_id": "rest-spice-garden",
            "item_id": "item-sg-05",
            "name": "Punjabi Mango Lassi",
            "description": "Chilled creamy yogurt blended with Alphonso mango pulp and roasted pistachios.",
            "price": 119.0,
            "category": "Beverages",
            "image": "/static/images/mango-lassi.jpg",
            "available": True,
            "is_veg": True,
            "created_at": now,
        },
        # Dakshina Tiffin House (South Indian)
        {
            "restaurant_id": "rest-dakshina-tiffin",
            "item_id": "item-dt-01",
            "name": "Mysore Ghee Masala Dosa",
            "description": "Golden crispy fermented crepe smeared with red garlic chutney and pure cow ghee, stuffed with spiced potato palya.",
            "price": 149.0,
            "category": "South Indian",
            "image": "/static/images/masala-dosa.jpg",
            "available": True,
            "is_veg": True,
            "created_at": now,
        },
        {
            "restaurant_id": "rest-dakshina-tiffin",
            "item_id": "item-dt-02",
            "name": "Mallige Idli & Medu Vada Combo",
            "description": "Two pillowy steamed rice cakes and one crispy lentil doughnut served with piping hot sambar and three chutneys.",
            "price": 129.0,
            "category": "South Indian",
            "image": "/static/images/idli-vada.jpg",
            "available": True,
            "is_veg": True,
            "created_at": now,
        },
        {
            "restaurant_id": "rest-dakshina-tiffin",
            "item_id": "item-dt-03",
            "name": "Chettinad Chicken Biryani",
            "description": "Aromatic seeraga samba rice cooked with roasted whole Chettinad spices and tender chicken.",
            "price": 299.0,
            "category": "Biryani",
            "image": "/static/images/chettinad-biryani.jpg",
            "available": True,
            "is_veg": False,
            "created_at": now,
        },
        {
            "restaurant_id": "rest-dakshina-tiffin",
            "item_id": "item-dt-04",
            "name": "Madras Degree Filter Coffee",
            "description": "Authentic frothy Chikmagalur Arabica decoction brewed with farm-fresh milk in a traditional davara tumbler.",
            "price": 79.0,
            "category": "Beverages",
            "image": "/static/images/filter-coffee.jpg",
            "available": True,
            "is_veg": True,
            "created_at": now,
        },
        # Wok & Dragon Express (Chinese)
        {
            "restaurant_id": "rest-wok-dragon",
            "item_id": "item-wd-01",
            "name": "Burnt Garlic Veg Hakka Noodles",
            "description": "Wok-tossed noodles with crisp bell peppers, spring onions, cabbage, and aromatic roasted garlic.",
            "price": 219.0,
            "category": "Chinese",
            "image": "/static/images/hakka-noodles.jpg",
            "available": True,
            "is_veg": True,
            "created_at": now,
        },
        {
            "restaurant_id": "rest-wok-dragon",
            "item_id": "item-wd-02",
            "name": "Crispy Chilli Paneer Dry",
            "description": "Golden fried cottage cheese tossed in fiery soy-chilli glaze with diced onions and capsicum.",
            "price": 249.0,
            "category": "Chinese",
            "image": "/static/images/chilli-paneer.jpg",
            "available": True,
            "is_veg": True,
            "created_at": now,
        },
        {
            "restaurant_id": "rest-wok-dragon",
            "item_id": "item-wd-03",
            "name": "Schezwan Chicken Fried Rice",
            "description": "Smoky wok-tossed rice with juicy chicken strips, egg, and house-made Sichuan peppercorn sauce.",
            "price": 259.0,
            "category": "Chinese",
            "image": "/static/images/fried-rice.jpg",
            "available": True,
            "is_veg": False,
            "created_at": now,
        },
        {
            "restaurant_id": "rest-wok-dragon",
            "item_id": "item-wd-04",
            "name": "Peach Iced Green Tea",
            "description": "Refreshing brewed green tea shaken with white peach nectar and mint over ice.",
            "price": 109.0,
            "category": "Beverages",
            "image": "/static/images/iced-tea.jpg",
            "available": True,
            "is_veg": True,
            "created_at": now,
        },
        # OvenCraft Woodfire Pizza (Pizza)
        {
            "restaurant_id": "rest-ovencraft",
            "item_id": "item-oc-01",
            "name": "Classic Margherita Burrata",
            "description": "San Marzano tomato sauce, fior di latte mozzarella, fresh sweet basil, and extra-virgin olive oil on crisp crust.",
            "price": 349.0,
            "category": "Pizza",
            "image": "/static/images/margherita-pizza.jpg",
            "available": True,
            "is_veg": True,
            "created_at": now,
        },
        {
            "restaurant_id": "rest-ovencraft",
            "item_id": "item-oc-02",
            "name": "Tandoori Paneer & Jalapeno Pizza",
            "description": "Smoky spiced paneer tikka, pickled jalapenos, red onions, and melted mozzarella on sourdough crust.",
            "price": 399.0,
            "category": "Pizza",
            "image": "/static/images/paneer-pizza.jpg",
            "available": True,
            "is_veg": True,
            "created_at": now,
        },
        {
            "restaurant_id": "rest-ovencraft",
            "item_id": "item-oc-03",
            "name": "Smoked Chicken Pepperoni Feast",
            "description": "Wood-fired crust loaded with smoked chicken pepperoni, oregano, and three-cheese blend.",
            "price": 449.0,
            "category": "Pizza",
            "image": "/static/images/pepperoni-pizza.jpg",
            "available": True,
            "is_veg": False,
            "created_at": now,
        },
        {
            "restaurant_id": "rest-ovencraft",
            "item_id": "item-oc-04",
            "name": "Tiramisu Jar",
            "description": "Espresso-soaked savoiardi layered with whipped mascarpone cream and Dutch cocoa.",
            "price": 189.0,
            "category": "Desserts",
            "image": "/static/images/tiramisu.jpg",
            "available": True,
            "is_veg": True,
            "created_at": now,
        },
        # Grill & Bun Co. (Burgers & Beverages)
        {
            "restaurant_id": "rest-grill-bun",
            "item_id": "item-gb-01",
            "name": "Double Crispy Smash Chicken Burger",
            "description": "Double buttermilk-fried chicken fillets, aged cheddar, house smokey mayo, and crunchy slaw in brioche bun.",
            "price": 279.0,
            "category": "Burgers",
            "image": "/static/images/chicken-burger.jpg",
            "available": True,
            "is_veg": False,
            "created_at": now,
        },
        {
            "restaurant_id": "rest-grill-bun",
            "item_id": "item-gb-02",
            "name": "Truffle Mushroom & Herb Patty Burger",
            "description": "Crispy herb-crusted potato & mushroom patty with caramelized onions, cheddar melt, and truffle aioli.",
            "price": 239.0,
            "category": "Burgers",
            "image": "/static/images/veggie-burger.jpg",
            "available": True,
            "is_veg": True,
            "created_at": now,
        },
        {
            "restaurant_id": "rest-grill-bun",
            "item_id": "item-gb-03",
            "name": "Salted Caramel Cold Brew Shake",
            "description": "Velvety vanilla bean ice cream spun with espresso cold brew and sea-salt caramel drizzle.",
            "price": 159.0,
            "category": "Beverages",
            "image": "/static/images/cold-brew-shake.jpg",
            "available": True,
            "is_veg": True,
            "created_at": now,
        },
        # Mithai & Brew Kitchen (Desserts & Beverages)
        {
            "restaurant_id": "rest-mithai-brew",
            "item_id": "item-mb-01",
            "name": "Warm Kesar Gulab Jamun (4 Pcs)",
            "description": "Melt-in-mouth khoya dumplings soaked in warm cardamom-saffron syrup, topped with slivered almonds.",
            "price": 149.0,
            "category": "Desserts",
            "image": "/static/images/gulab-jamun.jpg",
            "available": True,
            "is_veg": True,
            "created_at": now,
        },
        {
            "restaurant_id": "rest-mithai-brew",
            "item_id": "item-mb-02",
            "name": "Belgian Dark Choco Lava Cake",
            "description": "Warm baked 70% dark chocolate cake with a rich molten ganache core.",
            "price": 169.0,
            "category": "Desserts",
            "image": "/static/images/choco-lava-cake.jpg",
            "available": True,
            "is_veg": True,
            "created_at": now,
        },
        {
            "restaurant_id": "rest-mithai-brew",
            "item_id": "item-mb-03",
            "name": "Rose Pistachio Badam Milk",
            "description": "Chilled saffron almond milk infused with organic Damask rose petals and crushed pistachios.",
            "price": 139.0,
            "category": "Beverages",
            "image": "/static/images/badam-milk.jpg",
            "available": True,
            "is_veg": True,
            "created_at": now,
        },
    ]

    sample_orders = [
        {
            "order_id": "ORD-20261222-1001",
            "customer_id": "cust-aarav-001",
            "customer_name": "Aarav Sharma",
            "customer_phone": "+91 98765 43210",
            "restaurant_id": "rest-spice-garden",
            "restaurant_name": "Spice Garden Royal",
            "items": [
                {
                    "item_id": "item-sg-01",
                    "name": "Hyderabadi Chicken Dum Biryani",
                    "price": 329.0,
                    "quantity": 2,
                    "line_total": 658.0,
                    "image": "/static/images/hyderabadi-chicken-biryani.jpg",
                },
                {
                    "item_id": "item-sg-05",
                    "name": "Punjabi Mango Lassi",
                    "price": 119.0,
                    "quantity": 1,
                    "line_total": 119.0,
                    "image": "/static/images/mango-lassi.jpg",
                },
            ],
            "subtotal": 777.0,
            "delivery_fee": 0.0,
            "tax_amount": 38.85,
            "total_amount": 815.85,
            "delivery_address": "42 MG Road, Indiranagar, Bengaluru 560038",
            "delivery_notes": "Ring bell on 2nd floor",
            "status": "Delivered",
            "payment_method": "Cash on Delivery",
            "idempotency_key": "seed-order-1001",
            "created_at": now,
            "updated_at": now,
        },
        {
            "order_id": "ORD-20261222-1002",
            "customer_id": "cust-aarav-001",
            "customer_name": "Aarav Sharma",
            "customer_phone": "+91 98765 43210",
            "restaurant_id": "rest-dakshina-tiffin",
            "restaurant_name": "Dakshina Tiffin House",
            "items": [
                {
                    "item_id": "item-dt-01",
                    "name": "Mysore Ghee Masala Dosa",
                    "price": 149.0,
                    "quantity": 2,
                    "line_total": 298.0,
                    "image": "/static/images/masala-dosa.jpg",
                },
                {
                    "item_id": "item-dt-04",
                    "name": "Madras Degree Filter Coffee",
                    "price": 79.0,
                    "quantity": 2,
                    "line_total": 158.0,
                    "image": "/static/images/filter-coffee.jpg",
                },
            ],
            "subtotal": 456.0,
            "delivery_fee": 40.0,
            "tax_amount": 22.8,
            "total_amount": 518.8,
            "delivery_address": "42 MG Road, Indiranagar, Bengaluru 560038",
            "delivery_notes": "Extra coconut chutney please",
            "status": "Preparing",
            "payment_method": "Cash on Delivery",
            "idempotency_key": "seed-order-1002",
            "created_at": now,
            "updated_at": now,
        },
        {
            "order_id": "ORD-20261222-1003",
            "customer_id": "cust-priya-002",
            "customer_name": "Priya Nair",
            "customer_phone": "+91 98111 22334",
            "restaurant_id": "rest-spice-garden",
            "restaurant_name": "Spice Garden Royal",
            "items": [
                {
                    "item_id": "item-sg-04",
                    "name": "Paneer Butter Masala & Garlic Naan",
                    "price": 299.0,
                    "quantity": 1,
                    "line_total": 299.0,
                    "image": "/static/images/paneer-naan.jpg",
                }
            ],
            "subtotal": 299.0,
            "delivery_fee": 40.0,
            "tax_amount": 14.95,
            "total_amount": 353.95,
            "delivery_address": "18 Park Street, Koramangala 4th Block, Bengaluru 560034",
            "delivery_notes": "Leave with security gate",
            "status": "Pending",
            "payment_method": "Cash on Delivery",
            "idempotency_key": "seed-order-1003",
            "created_at": now,
            "updated_at": now,
        },
    ]

    notifications = [
        {
            "notification_id": "notif-seed-001",
            "user_id": "cust-aarav-001",
            "order_id": "ORD-20261222-1001",
            "message": "Order ORD-20261222-1001 from Spice Garden Royal has been delivered. Enjoy your meal!",
            "channel": "LOCAL_SIMULATION",
            "status": "SIMULATED",
            "created_at": now,
            "is_read": True,
        },
        {
            "notification_id": "notif-seed-002",
            "user_id": "cust-aarav-001",
            "order_id": "ORD-20261222-1002",
            "message": "Dakshina Tiffin House is now preparing your order ORD-20261222-1002.",
            "channel": "LOCAL_SIMULATION",
            "status": "SIMULATED",
            "created_at": now,
            "is_read": False,
        },
        {
            "notification_id": "notif-seed-003",
            "user_id": "cust-priya-002",
            "order_id": "ORD-20261222-1003",
            "message": "Order ORD-20261222-1003 placed at Spice Garden Royal (Total: INR 353.95, Cash on Delivery).",
            "channel": "LOCAL_SIMULATION",
            "status": "SIMULATED",
            "created_at": now,
            "is_read": False,
        },
    ]

    return {
        "users": users,
        "restaurants": restaurants,
        "menu": menu_items,
        "orders": sample_orders,
        "notifications": notifications,
        "categories": list(DEFAULT_CATEGORIES),
    }


# ---------------------------------------------------------------------------
# Database Abstraction Layer (Local Demo JSON & AWS DynamoDB)
# ---------------------------------------------------------------------------


class CloudBiteStore:
    """Unified persistence layer supporting APP_MODE='demo' and APP_MODE='aws'."""

    def __init__(self, app: Flask) -> None:
        self.app = app
        self._lock = threading.RLock()
        self._ddb_resource = None
        self._ddb_client = None

    @property
    def mode(self) -> str:
        return str(self.app.config.get("APP_MODE", "demo")).lower()

    @property
    def demo_file(self) -> str:
        return str(
            self.app.config.get(
                "DEMO_DATA_FILE", os.path.join(INSTANCE_DIR, "demo_data.json")
            )
        )

    def _table_name(self, key: str) -> str:
        mapping = {
            "users": self.app.config.get("DDB_USERS_TABLE", "CloudBiteUsers"),
            "restaurants": self.app.config.get(
                "DDB_RESTAURANTS_TABLE", "CloudBiteRestaurants"
            ),
            "menu": self.app.config.get("DDB_MENU_TABLE", "CloudBiteMenu"),
            "orders": self.app.config.get("DDB_ORDERS_TABLE", "CloudBiteOrders"),
            "notifications": self.app.config.get(
                "DDB_NOTIFICATIONS_TABLE", "CloudBiteNotifications"
            ),
        }
        return mapping[key]

    def _get_ddb_resource(self):
        if self._ddb_resource is None:
            region = self.app.config.get("AWS_REGION", "us-east-1")
            self._ddb_resource = boto3.resource("dynamodb", region_name=region)
        return self._ddb_resource

    def _get_ddb_table(self, key: str):
        return self._get_ddb_resource().Table(self._table_name(key))

    # --- Local JSON Helpers ---

    def _ensure_demo_seeded(self) -> dict[str, Any]:
        with self._lock:
            path = self.demo_file
            os.makedirs(os.path.dirname(path), exist_ok=True)
            if not os.path.exists(path) or os.path.getsize(path) == 0:
                data = build_initial_demo_data()
                self._write_demo_data(data)
                return data
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if not isinstance(data, dict) or not data.get("restaurants"):
                    data = build_initial_demo_data()
                    self._write_demo_data(data)
                for key in (
                    "users",
                    "restaurants",
                    "menu",
                    "orders",
                    "notifications",
                ):
                    data.setdefault(key, [])
                data.setdefault("categories", list(DEFAULT_CATEGORIES))
                return data
            except (json.JSONDecodeError, OSError) as exc:
                logger.warning("Re-seeding corrupted demo data file: %s", exc)
                data = build_initial_demo_data()
                self._write_demo_data(data)
                return data

    def _write_demo_data(self, data: dict[str, Any]) -> None:
        path = self.demo_file
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp_path = f"{path}.{uuid.uuid4().hex}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp_path, path)

    def _ddb_scan_all(self, table, limit: int | None = None) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {}
        if limit:
            kwargs["Limit"] = limit
        while True:
            resp = table.scan(**kwargs)
            items.extend(from_decimal(resp.get("Items", [])))
            last_key = resp.get("LastEvaluatedKey")
            if not last_key or (limit and len(items) >= limit):
                break
            kwargs["ExclusiveStartKey"] = last_key
        return items[:limit] if limit else items

    def _ddb_query_all(self, table, **kwargs) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        while True:
            resp = table.query(**kwargs)
            items.extend(from_decimal(resp.get("Items", [])))
            last_key = resp.get("LastEvaluatedKey")
            if not last_key:
                break
            kwargs["ExclusiveStartKey"] = last_key
        return items

    # --- Users ---

    def get_user_by_id(self, user_id: str) -> dict[str, Any] | None:
        if self.mode == "aws":
            resp = self._get_ddb_table("users").get_item(Key={"user_id": user_id})
            return from_decimal(resp.get("Item"))
        with self._lock:
            data = self._ensure_demo_seeded()
            return next((u for u in data["users"] if u["user_id"] == user_id), None)

    def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        norm = email.strip().lower()
        if self.mode == "aws":
            table = self._get_ddb_table("users")
            items = self._ddb_query_all(
                table,
                IndexName="EmailIndex",
                KeyConditionExpression=boto3.dynamodb.conditions.Key("email").eq(norm),
                Limit=1,
            )
            return items[0] if items else None
        with self._lock:
            data = self._ensure_demo_seeded()
            return next(
                (u for u in data["users"] if u.get("email", "").lower() == norm), None
            )

    def list_users(self, role: str | None = None) -> list[dict[str, Any]]:
        if self.mode == "aws":
            items = self._ddb_scan_all(self._get_ddb_table("users"))
        else:
            with self._lock:
                items = list(self._ensure_demo_seeded()["users"])
        if role:
            items = [u for u in items if u.get("role") == role]
        items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
        return items

    def has_admin(self) -> bool:
        return len(self.list_users(role="admin")) > 0

    def create_user(self, user: dict[str, Any]) -> dict[str, Any]:
        user = dict(user)
        user["email"] = user["email"].strip().lower()
        if self.mode == "aws":
            self._get_ddb_table("users").put_item(
                Item=to_decimal(user),
                ConditionExpression="attribute_not_exists(user_id)",
            )
            return user
        with self._lock:
            data = self._ensure_demo_seeded()
            data["users"].append(user)
            self._write_demo_data(data)
            return user

    def update_user(self, user_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        if self.mode == "aws":
            table = self._get_ddb_table("users")
            existing = self.get_user_by_id(user_id)
            if not existing:
                return None
            expr_parts = []
            expr_names = {}
            expr_vals = {}
            for idx, (k, v) in enumerate(updates.items()):
                nk = f"#k{idx}"
                vk = f":v{idx}"
                expr_parts.append(f"{nk} = {vk}")
                expr_names[nk] = k
                expr_vals[vk] = to_decimal(v)
            resp = table.update_item(
                Key={"user_id": user_id},
                UpdateExpression="SET " + ", ".join(expr_parts),
                ExpressionAttributeNames=expr_names,
                ExpressionAttributeValues=expr_vals,
                ReturnValues="ALL_NEW",
            )
            return from_decimal(resp.get("Attributes"))
        with self._lock:
            data = self._ensure_demo_seeded()
            for u in data["users"]:
                if u["user_id"] == user_id:
                    u.update(updates)
                    self._write_demo_data(data)
                    return dict(u)
            return None

    # --- Categories ---

    def list_categories(self) -> list[str]:
        if self.mode == "aws":
            resp = self._get_ddb_table("restaurants").get_item(
                Key={"restaurant_id": CATEGORY_META_KEY}
            )
            item = resp.get("Item")
            if item and isinstance(item.get("categories"), list):
                return list(item["categories"])
            return list(DEFAULT_CATEGORIES)
        with self._lock:
            data = self._ensure_demo_seeded()
            return list(data.get("categories", DEFAULT_CATEGORIES))

    def save_categories(self, categories: list[str]) -> list[str]:
        cleaned = []
        seen = set()
        for c in categories:
            name = str(c).strip()
            if name and name.lower() not in seen:
                seen.add(name.lower())
                cleaned.append(name)
        if self.mode == "aws":
            self._get_ddb_table("restaurants").put_item(
                Item={
                    "restaurant_id": CATEGORY_META_KEY,
                    "categories": cleaned,
                    "is_meta": True,
                }
            )
            return cleaned
        with self._lock:
            data = self._ensure_demo_seeded()
            data["categories"] = cleaned
            self._write_demo_data(data)
            return cleaned

    # --- Restaurants ---

    def list_restaurants(
        self,
        q: str = "",
        cuisine: str = "",
        active_only: bool = True,
    ) -> list[dict[str, Any]]:
        if self.mode == "aws":
            table = self._get_ddb_table("restaurants")
            if cuisine and cuisine.lower() != "all":
                items = self._ddb_query_all(
                    table,
                    IndexName="CuisineIndex",
                    KeyConditionExpression=boto3.dynamodb.conditions.Key("cuisine").eq(
                        cuisine
                    ),
                )
            else:
                items = self._ddb_scan_all(table)
            items = [
                r for r in items if r.get("restaurant_id") != CATEGORY_META_KEY
            ]
        else:
            with self._lock:
                items = list(self._ensure_demo_seeded()["restaurants"])

        if active_only:
            items = [r for r in items if r.get("is_active", True)]
        if cuisine and cuisine.lower() != "all":
            c_low = cuisine.strip().lower()
            items = [r for r in items if r.get("cuisine", "").lower() == c_low]
        if q:
            ql = q.strip().lower()
            items = [
                r
                for r in items
                if ql in r.get("name", "").lower()
                or ql in r.get("cuisine", "").lower()
                or ql in r.get("description", "").lower()
                or ql in r.get("address", "").lower()
            ]
        items.sort(key=lambda x: (-float(x.get("rating", 0)), x.get("name", "")))
        return items

    def get_restaurant(self, restaurant_id: str) -> dict[str, Any] | None:
        if restaurant_id == CATEGORY_META_KEY:
            return None
        if self.mode == "aws":
            resp = self._get_ddb_table("restaurants").get_item(
                Key={"restaurant_id": restaurant_id}
            )
            return from_decimal(resp.get("Item"))
        with self._lock:
            data = self._ensure_demo_seeded()
            return next(
                (r for r in data["restaurants"] if r["restaurant_id"] == restaurant_id),
                None,
            )

    def create_restaurant(self, restaurant: dict[str, Any]) -> dict[str, Any]:
        if self.mode == "aws":
            self._get_ddb_table("restaurants").put_item(Item=to_decimal(restaurant))
            return restaurant
        with self._lock:
            data = self._ensure_demo_seeded()
            data["restaurants"].append(restaurant)
            self._write_demo_data(data)
            return restaurant

    def update_restaurant(
        self, restaurant_id: str, updates: dict[str, Any]
    ) -> dict[str, Any] | None:
        if self.mode == "aws":
            existing = self.get_restaurant(restaurant_id)
            if not existing:
                return None
            table = self._get_ddb_table("restaurants")
            expr_parts = []
            expr_names = {}
            expr_vals = {}
            for idx, (k, v) in enumerate(updates.items()):
                nk = f"#k{idx}"
                vk = f":v{idx}"
                expr_parts.append(f"{nk} = {vk}")
                expr_names[nk] = k
                expr_vals[vk] = to_decimal(v)
            resp = table.update_item(
                Key={"restaurant_id": restaurant_id},
                UpdateExpression="SET " + ", ".join(expr_parts),
                ExpressionAttributeNames=expr_names,
                ExpressionAttributeValues=expr_vals,
                ReturnValues="ALL_NEW",
            )
            return from_decimal(resp.get("Attributes"))
        with self._lock:
            data = self._ensure_demo_seeded()
            for r in data["restaurants"]:
                if r["restaurant_id"] == restaurant_id:
                    r.update(updates)
                    self._write_demo_data(data)
                    return dict(r)
            return None

    def delete_restaurant(self, restaurant_id: str) -> bool:
        if self.mode == "aws":
            existing = self.get_restaurant(restaurant_id)
            if not existing:
                return False
            menu_items = self.list_menu_items(restaurant_id=restaurant_id)
            menu_table = self._get_ddb_table("menu")
            for m in menu_items:
                menu_table.delete_item(
                    Key={"restaurant_id": restaurant_id, "item_id": m["item_id"]}
                )
            self._get_ddb_table("restaurants").delete_item(
                Key={"restaurant_id": restaurant_id}
            )
            return True
        with self._lock:
            data = self._ensure_demo_seeded()
            before = len(data["restaurants"])
            data["restaurants"] = [
                r for r in data["restaurants"] if r["restaurant_id"] != restaurant_id
            ]
            if len(data["restaurants"]) == before:
                return False
            data["menu"] = [
                m for m in data["menu"] if m["restaurant_id"] != restaurant_id
            ]
            self._write_demo_data(data)
            return True

    # --- Menu Items ---

    def list_menu_items(
        self,
        restaurant_id: str = "",
        q: str = "",
        category: str = "",
        available_only: bool = False,
    ) -> list[dict[str, Any]]:
        if self.mode == "aws":
            table = self._get_ddb_table("menu")
            if restaurant_id:
                items = self._ddb_query_all(
                    table,
                    KeyConditionExpression=boto3.dynamodb.conditions.Key(
                        "restaurant_id"
                    ).eq(restaurant_id),
                )
            elif category and category.lower() != "all":
                items = self._ddb_query_all(
                    table,
                    IndexName="CategoryIndex",
                    KeyConditionExpression=boto3.dynamodb.conditions.Key("category").eq(
                        category
                    ),
                )
            else:
                items = self._ddb_scan_all(table)
        else:
            with self._lock:
                items = list(self._ensure_demo_seeded()["menu"])
                if restaurant_id:
                    items = [m for m in items if m["restaurant_id"] == restaurant_id]

        if category and category.lower() != "all":
            cat_l = category.strip().lower()
            items = [m for m in items if m.get("category", "").lower() == cat_l]
        if available_only:
            items = [m for m in items if m.get("available", True)]
        if q:
            ql = q.strip().lower()
            items = [
                m
                for m in items
                if ql in m.get("name", "").lower()
                or ql in m.get("description", "").lower()
                or ql in m.get("category", "").lower()
            ]
        return items

    def get_menu_item(
        self, item_id: str, restaurant_id: str | None = None
    ) -> dict[str, Any] | None:
        if self.mode == "aws":
            table = self._get_ddb_table("menu")
            if restaurant_id:
                resp = table.get_item(
                    Key={"restaurant_id": restaurant_id, "item_id": item_id}
                )
                return from_decimal(resp.get("Item"))
            items = self._ddb_scan_all(table)
            return next((m for m in items if m["item_id"] == item_id), None)
        with self._lock:
            data = self._ensure_demo_seeded()
            for m in data["menu"]:
                if m["item_id"] == item_id and (
                    not restaurant_id or m["restaurant_id"] == restaurant_id
                ):
                    return dict(m)
            return None

    def create_menu_item(self, item: dict[str, Any]) -> dict[str, Any]:
        if self.mode == "aws":
            self._get_ddb_table("menu").put_item(Item=to_decimal(item))
            return item
        with self._lock:
            data = self._ensure_demo_seeded()
            data["menu"].append(item)
            self._write_demo_data(data)
            return item

    def update_menu_item(
        self, restaurant_id: str, item_id: str, updates: dict[str, Any]
    ) -> dict[str, Any] | None:
        if self.mode == "aws":
            existing = self.get_menu_item(item_id, restaurant_id=restaurant_id)
            if not existing:
                return None
            table = self._get_ddb_table("menu")
            expr_parts = []
            expr_names = {}
            expr_vals = {}
            for idx, (k, v) in enumerate(updates.items()):
                nk = f"#k{idx}"
                vk = f":v{idx}"
                expr_parts.append(f"{nk} = {vk}")
                expr_names[nk] = k
                expr_vals[vk] = to_decimal(v)
            resp = table.update_item(
                Key={"restaurant_id": restaurant_id, "item_id": item_id},
                UpdateExpression="SET " + ", ".join(expr_parts),
                ExpressionAttributeNames=expr_names,
                ExpressionAttributeValues=expr_vals,
                ReturnValues="ALL_NEW",
            )
            return from_decimal(resp.get("Attributes"))
        with self._lock:
            data = self._ensure_demo_seeded()
            for m in data["menu"]:
                if m["restaurant_id"] == restaurant_id and m["item_id"] == item_id:
                    m.update(updates)
                    self._write_demo_data(data)
                    return dict(m)
            return None

    def delete_menu_item(self, restaurant_id: str, item_id: str) -> bool:
        if self.mode == "aws":
            existing = self.get_menu_item(item_id, restaurant_id=restaurant_id)
            if not existing:
                return False
            self._get_ddb_table("menu").delete_item(
                Key={"restaurant_id": restaurant_id, "item_id": item_id}
            )
            return True
        with self._lock:
            data = self._ensure_demo_seeded()
            before = len(data["menu"])
            data["menu"] = [
                m
                for m in data["menu"]
                if not (m["restaurant_id"] == restaurant_id and m["item_id"] == item_id)
            ]
            if len(data["menu"]) == before:
                return False
            self._write_demo_data(data)
            return True

    # --- Orders ---

    def list_orders(
        self,
        customer_id: str | None = None,
        restaurant_id: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        if self.mode == "aws":
            table = self._get_ddb_table("orders")
            if customer_id:
                items = self._ddb_query_all(
                    table,
                    IndexName="CustomerOrdersIndex",
                    KeyConditionExpression=boto3.dynamodb.conditions.Key(
                        "customer_id"
                    ).eq(customer_id),
                    ScanIndexForward=False,
                )
            elif restaurant_id:
                items = self._ddb_query_all(
                    table,
                    IndexName="RestaurantOrdersIndex",
                    KeyConditionExpression=boto3.dynamodb.conditions.Key(
                        "restaurant_id"
                    ).eq(restaurant_id),
                    ScanIndexForward=False,
                )
            elif status:
                items = self._ddb_query_all(
                    table,
                    IndexName="StatusOrdersIndex",
                    KeyConditionExpression=boto3.dynamodb.conditions.Key("status").eq(
                        status
                    ),
                    ScanIndexForward=False,
                )
            else:
                items = self._ddb_scan_all(table)
        else:
            with self._lock:
                items = list(self._ensure_demo_seeded()["orders"])

        if customer_id:
            items = [o for o in items if o.get("customer_id") == customer_id]
        if restaurant_id:
            items = [o for o in items if o.get("restaurant_id") == restaurant_id]
        if status and status.lower() != "all":
            items = [o for o in items if o.get("status", "").lower() == status.lower()]

        items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
        return items

    def get_order(self, order_id: str) -> dict[str, Any] | None:
        if self.mode == "aws":
            resp = self._get_ddb_table("orders").get_item(Key={"order_id": order_id})
            return from_decimal(resp.get("Item"))
        with self._lock:
            data = self._ensure_demo_seeded()
            return next(
                (o for o in data["orders"] if o["order_id"] == order_id), None
            )

    def find_order_by_idempotency(
        self, customer_id: str, idempotency_key: str
    ) -> dict[str, Any] | None:
        if not idempotency_key:
            return None
        orders = self.list_orders(customer_id=customer_id)
        return next(
            (o for o in orders if o.get("idempotency_key") == idempotency_key), None
        )

    def create_order(self, order: dict[str, Any]) -> dict[str, Any]:
        if self.mode == "aws":
            self._get_ddb_table("orders").put_item(Item=to_decimal(order))
            return order
        with self._lock:
            data = self._ensure_demo_seeded()
            data["orders"].append(order)
            self._write_demo_data(data)
            return order

    def update_order_status(
        self, order_id: str, new_status: str
    ) -> dict[str, Any] | None:
        now = utc_now_iso()
        if self.mode == "aws":
            existing = self.get_order(order_id)
            if not existing:
                return None
            resp = self._get_ddb_table("orders").update_item(
                Key={"order_id": order_id},
                UpdateExpression="SET #st = :st, #ua = :ua",
                ExpressionAttributeNames={"#st": "status", "#ua": "updated_at"},
                ExpressionAttributeValues={":st": new_status, ":ua": now},
                ReturnValues="ALL_NEW",
            )
            return from_decimal(resp.get("Attributes"))
        with self._lock:
            data = self._ensure_demo_seeded()
            for o in data["orders"]:
                if o["order_id"] == order_id:
                    o["status"] = new_status
                    o["updated_at"] = now
                    self._write_demo_data(data)
                    return dict(o)
            return None

    # --- Notifications ---

    def create_notification(self, notif: dict[str, Any]) -> dict[str, Any]:
        if self.mode == "aws":
            self._get_ddb_table("notifications").put_item(Item=to_decimal(notif))
            return notif
        with self._lock:
            data = self._ensure_demo_seeded()
            data["notifications"].append(notif)
            self._write_demo_data(data)
            return notif

    def list_notifications(
        self, user_id: str | None = None, order_id: str | None = None
    ) -> list[dict[str, Any]]:
        if self.mode == "aws":
            table = self._get_ddb_table("notifications")
            if user_id:
                items = self._ddb_query_all(
                    table,
                    IndexName="UserNotificationsIndex",
                    KeyConditionExpression=boto3.dynamodb.conditions.Key("user_id").eq(
                        user_id
                    ),
                    ScanIndexForward=False,
                )
            else:
                items = self._ddb_scan_all(table)
        else:
            with self._lock:
                items = list(self._ensure_demo_seeded()["notifications"])

        if user_id:
            items = [n for n in items if n.get("user_id") == user_id]
        if order_id:
            items = [n for n in items if n.get("order_id") == order_id]
        items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
        return items

    def mark_notification_read(
        self, notification_id: str, user_id: str
    ) -> dict[str, Any] | None:
        if self.mode == "aws":
            table = self._get_ddb_table("notifications")
            resp = table.get_item(Key={"notification_id": notification_id})
            item = from_decimal(resp.get("Item"))
            if not item or item.get("user_id") != user_id:
                return None
            updated = table.update_item(
                Key={"notification_id": notification_id},
                UpdateExpression="SET is_read = :r",
                ExpressionAttributeValues={":r": True},
                ReturnValues="ALL_NEW",
            )
            return from_decimal(updated.get("Attributes"))
        with self._lock:
            data = self._ensure_demo_seeded()
            for n in data["notifications"]:
                if n["notification_id"] == notification_id and n["user_id"] == user_id:
                    n["is_read"] = True
                    self._write_demo_data(data)
                    return dict(n)
            return None

    def mark_all_notifications_read(self, user_id: str) -> int:
        if self.mode == "aws":
            items = self.list_notifications(user_id=user_id)
            count = 0
            table = self._get_ddb_table("notifications")
            for n in items:
                if not n.get("is_read"):
                    table.update_item(
                        Key={"notification_id": n["notification_id"]},
                        UpdateExpression="SET is_read = :r",
                        ExpressionAttributeValues={":r": True},
                    )
                    count += 1
            return count
        with self._lock:
            data = self._ensure_demo_seeded()
            count = 0
            for n in data["notifications"]:
                if n["user_id"] == user_id and not n.get("is_read"):
                    n["is_read"] = True
                    count += 1
            if count:
                self._write_demo_data(data)
            return count


# ---------------------------------------------------------------------------
# Notification Service (Local Simulation & AWS SNS)
# ---------------------------------------------------------------------------


class CloudBiteNotifier:
    """Publishes order lifecycle notifications via AWS SNS or local demo log."""

    STATUS_MESSAGES = {
        "Pending": "Order {order_id} placed at {restaurant_name} (Total: INR {total:.2f}, Cash on Delivery). Waiting for restaurant confirmation.",
        "Confirmed": "Good news! {restaurant_name} confirmed your order {order_id}.",
        "Preparing": "{restaurant_name} is now preparing your order {order_id}.",
        "Out for Delivery": "Your order {order_id} from {restaurant_name} is out for delivery!",
        "Delivered": "Order {order_id} from {restaurant_name} has been delivered. Enjoy your meal!",
        "Cancelled": "Order {order_id} from {restaurant_name} has been cancelled.",
        "Rejected": "Unfortunately, {restaurant_name} could not accept order {order_id}.",
    }

    def __init__(self, app: Flask, store: CloudBiteStore) -> None:
        self.app = app
        self.store = store
        self._sns_client = None

    def _get_sns_client(self):
        if self._sns_client is None:
            region = self.app.config.get("AWS_REGION", "us-east-1")
            self._sns_client = boto3.client("sns", region_name=region)
        return self._sns_client

    def notify_order_event(
        self, order: dict[str, Any], event_status: str
    ) -> dict[str, Any]:
        template = self.STATUS_MESSAGES.get(
            event_status, "Order {order_id} status updated to " + event_status
        )
        message = template.format(
            order_id=order["order_id"],
            restaurant_name=order.get("restaurant_name", "CloudBite Partner"),
            total=float(order.get("total_amount", 0.0)),
        )

        mode = str(self.app.config.get("APP_MODE", "demo")).lower()
        topic_arn = str(self.app.config.get("SNS_TOPIC_ARN", "")).strip()
        channel = "LOCAL_SIMULATION"
        delivery_status = "SIMULATED"
        sns_message_id = None

        if mode == "aws" and topic_arn:
            try:
                client = self._get_sns_client()
                resp = client.publish(
                    TopicArn=topic_arn,
                    Subject=f"CloudBite Order {order['order_id']} - {event_status}",
                    Message=json.dumps(
                        {
                            "order_id": order["order_id"],
                            "customer_id": order["customer_id"],
                            "restaurant_id": order["restaurant_id"],
                            "status": event_status,
                            "message": message,
                            "timestamp": utc_now_iso(),
                        }
                    ),
                    MessageAttributes={
                        "order_status": {
                            "DataType": "String",
                            "StringValue": event_status,
                        }
                    },
                )
                channel = "AWS_SNS"
                delivery_status = "PUBLISHED"
                sns_message_id = resp.get("MessageId")
                logger.info(
                    "SNS published notification for %s (%s): MessageId=%s",
                    order["order_id"],
                    event_status,
                    sns_message_id,
                )
            except (ClientError, BotoCoreError, NoCredentialsError) as exc:
                logger.error(
                    "AWS SNS publish failed for %s (%s): %s. Falling back to local record.",
                    order["order_id"],
                    event_status,
                    exc,
                )
                channel = "LOCAL_FALLBACK"
                delivery_status = "FALLBACK_LOGGED"
        else:
            logger.info(
                "[LOCAL SNS SIMULATION] User=%s | Order=%s | Status=%s | Msg=%s",
                order["customer_id"],
                order["order_id"],
                event_status,
                message,
            )

        notif = {
            "notification_id": f"notif-{uuid.uuid4().hex[:12]}",
            "user_id": order["customer_id"],
            "order_id": order["order_id"],
            "message": message,
            "channel": channel,
            "status": delivery_status,
            "created_at": utc_now_iso(),
            "is_read": False,
        }
        if sns_message_id:
            notif["sns_message_id"] = sns_message_id
        return self.store.create_notification(notif)


# ---------------------------------------------------------------------------
# Flask Application Factory & Configuration
# ---------------------------------------------------------------------------


def create_app(test_config: dict[str, Any] | None = None) -> Flask:
    app = Flask(
        __name__,
        template_folder=os.path.join(BASE_DIR, "templates"),
        static_folder=os.path.join(BASE_DIR, "static"),
    )
    app.url_map.strict_slashes = False
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

    app_mode = os.environ.get("APP_MODE", "demo").strip().lower()
    if app_mode not in ("demo", "aws"):
        app_mode = "demo"

    secret_key = os.environ.get("SECRET_KEY", "").strip()
    if not secret_key:
        if app_mode == "aws":
            logger.warning(
                "SECRET_KEY is not set in AWS mode; generating ephemeral secret key. Set SECRET_KEY in production!"
            )
        secret_key = secrets.token_hex(32) if app_mode == "aws" else "cloudbite-local-demo-secret-key-dev-only"

    app.config.update(
        SECRET_KEY=secret_key,
        APP_MODE=app_mode,
        AWS_REGION=os.environ.get("AWS_REGION", "us-east-1"),
        SNS_TOPIC_ARN=os.environ.get("SNS_TOPIC_ARN", ""),
        DDB_USERS_TABLE=os.environ.get("DDB_USERS_TABLE", "CloudBiteUsers"),
        DDB_RESTAURANTS_TABLE=os.environ.get(
            "DDB_RESTAURANTS_TABLE", "CloudBiteRestaurants"
        ),
        DDB_MENU_TABLE=os.environ.get("DDB_MENU_TABLE", "CloudBiteMenu"),
        DDB_ORDERS_TABLE=os.environ.get("DDB_ORDERS_TABLE", "CloudBiteOrders"),
        DDB_NOTIFICATIONS_TABLE=os.environ.get(
            "DDB_NOTIFICATIONS_TABLE", "CloudBiteNotifications"
        ),
        DEMO_DATA_FILE=os.environ.get(
            "DEMO_DATA_FILE", os.path.join(INSTANCE_DIR, "demo_data.json")
        ),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE", "false").lower()
        == "true",
        MAX_CONTENT_LENGTH=2 * 1024 * 1024,
        JSON_SORT_KEYS=False,
    )

    if test_config:
        app.config.update(test_config)

    store = CloudBiteStore(app)
    notifier = CloudBiteNotifier(app, store)
    app.extensions["cloudbite_store"] = store
    app.extensions["cloudbite_notifier"] = notifier

    if app.config["APP_MODE"] == "demo":
        store._ensure_demo_seeded()
        # Optional non-hardcoded env-driven demo admin initialization
        env_admin_email = os.environ.get("DEMO_ADMIN_EMAIL", "").strip().lower()
        env_admin_pw = os.environ.get("DEMO_ADMIN_PASSWORD", "").strip()
        if env_admin_email and env_admin_pw and not store.has_admin():
            store.create_user(
                {
                    "user_id": f"admin-{uuid.uuid4().hex[:8]}",
                    "name": "CloudBite Admin",
                    "email": env_admin_email,
                    "password_hash": generate_password_hash(env_admin_pw),
                    "phone": "+91 90000 00000",
                    "address": "CloudBite HQ",
                    "role": "admin",
                    "restaurant_id": None,
                    "created_at": utc_now_iso(),
                }
            )

    # -----------------------------------------------------------------------
    # Security, Session, CSRF, and Template Context
    # -----------------------------------------------------------------------

    def get_csrf_token() -> str:
        token = session.get("csrf_token")
        if not token:
            token = secrets.token_urlsafe(32)
            session["csrf_token"] = token
        return token

    @app.before_request
    def load_current_user_and_csrf():
        get_csrf_token()
        g.current_user = None
        user_id = session.get("user_id")
        if user_id:
            user = store.get_user_by_id(user_id)
            if user:
                g.current_user = sanitize_user(user)
            else:
                session.pop("user_id", None)
                session.pop("role", None)

        # Enforce CSRF protection on all state-changing requests
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            expected = session.get("csrf_token")
            provided = (
                request.headers.get("X-CSRF-Token")
                or request.form.get("csrf_token")
                or (
                    request.get_json(silent=True).get("csrf_token")
                    if request.is_json and isinstance(request.get_json(silent=True), dict)
                    else None
                )
            )
            if not expected or not provided or not secrets.compare_digest(
                str(expected), str(provided)
            ):
                if request.path.startswith("/api/"):
                    return (
                        jsonify(
                            {
                                "error": "Invalid or missing CSRF token. Refresh the page and try again."
                            }
                        ),
                        403,
                    )
                abort(403)

    @app.after_request
    def add_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response

    @app.context_processor
    def inject_globals():
        cart = session.get("cart", {})
        cart_count = sum(
            int(item.get("quantity", 0)) for item in cart.get("items", [])
        )
        unread_count = 0
        if g.get("current_user"):
            unread_count = sum(
                1
                for n in store.list_notifications(user_id=g.current_user["user_id"])
                if not n.get("is_read")
            )
        return {
            "current_user": g.get("current_user"),
            "csrf_token": get_csrf_token(),
            "app_mode": app.config["APP_MODE"],
            "cart_count": cart_count,
            "unread_notifications_count": unread_count,
        }

    # --- Auth Decorators ---

    def login_required(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not g.get("current_user"):
                if request.path.startswith("/api/"):
                    return jsonify({"error": "Authentication required."}), 401
                return redirect(url_for("login_page", next=request.path))
            return fn(*args, **kwargs)

        return wrapper

    def roles_required(*roles: str):
        def decorator(fn):
            @wraps(fn)
            def wrapper(*args, **kwargs):
                user = g.get("current_user")
                if not user:
                    if request.path.startswith("/api/"):
                        return jsonify({"error": "Authentication required."}), 401
                    if "admin" in roles and len(roles) == 1:
                        return redirect(url_for("admin_login_page"))
                    return redirect(url_for("login_page", next=request.path))
                if user.get("role") not in roles:
                    if request.path.startswith("/api/"):
                        return (
                            jsonify(
                                {
                                    "error": "Forbidden: insufficient permissions for this resource."
                                }
                            ),
                            403,
                        )
                    abort(403)
                return fn(*args, **kwargs)

            return wrapper

        return decorator

    # --- Error Handlers ---

    @app.errorhandler(RequestEntityTooLarge)
    def handle_too_large(_err):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Request payload exceeds 2 MB limit."}), 413
        return "Request payload too large.", 413

    @app.errorhandler(404)
    def handle_404(err):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Resource not found."}), 404
        return render_template("404.html"), 404

    @app.errorhandler(403)
    def handle_403(err):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Access forbidden."}), 403
        return redirect(url_for("login_page"))

    @app.errorhandler(Exception)
    def handle_unexpected(err):
        if isinstance(err, HTTPException):
            if request.path.startswith("/api/"):
                return jsonify({"error": err.description}), err.code
            return err
        logger.exception("Unhandled server error: %s", err)
        if request.path.startswith("/api/"):
            return jsonify({"error": "An unexpected server error occurred."}), 500
        return "Internal Server Error", 500

    # -----------------------------------------------------------------------
    # HTML Page Routes
    # -----------------------------------------------------------------------

    @app.route("/")
    @app.route("/index.html")
    def index_page():
        return render_template("index.html")

    @app.route("/favicon.ico")
    def favicon():
        return redirect(url_for("static", filename="images/logo.svg"))

    @app.route("/login")
    def login_page():
        if g.current_user:
            if g.current_user["role"] == "admin":
                return redirect(url_for("admin_dashboard_page"))
            if g.current_user["role"] == "restaurant":
                return redirect(url_for("restaurant_dashboard_page"))
            return redirect(url_for("restaurants_page"))
        return render_template("login.html")

    @app.route("/register")
    def register_page():
        if g.current_user:
            return redirect(url_for("restaurants_page"))
        return render_template("register.html")

    @app.route("/restaurants")
    def restaurants_page():
        return render_template("restaurants.html")

    @app.route("/restaurants/<restaurant_id>")
    def restaurant_detail_page(restaurant_id: str):
        restaurant = store.get_restaurant(restaurant_id)
        if not restaurant:
            return render_template(
                "restaurants.html",
                page_error="Requested restaurant was not found.",
            ), 404
        return render_template("restaurant_detail.html", restaurant=restaurant)

    @app.route("/cart")
    def cart_page():
        return render_template("cart.html")

    @app.route("/checkout")
    @login_required
    def checkout_page():
        return render_template("checkout.html")

    @app.route("/order-success/<order_id>")
    @login_required
    def order_success_page(order_id: str):
        return render_template("order_success.html", order_id=order_id)

    @app.route("/my-orders")
    @login_required
    def my_orders_page():
        return render_template("my_orders.html")

    @app.route("/track-order")
    @app.route("/track-order/<order_id>")
    @login_required
    def track_order_page(order_id: str = ""):
        return render_template("track_order.html", order_id=order_id)

    @app.route("/profile")
    @login_required
    def profile_page():
        return render_template("profile.html")

    @app.route("/admin/login")
    def admin_login_page():
        if g.current_user and g.current_user["role"] == "admin":
            return redirect(url_for("admin_dashboard_page"))
        return render_template(
            "admin_login.html",
            demo_admin_needed=(
                app.config["APP_MODE"] == "demo" and not store.has_admin()
            ),
        )

    @app.route("/admin/dashboard")
    @roles_required("admin")
    def admin_dashboard_page():
        return render_template("admin_dashboard.html")

    @app.route("/admin/restaurants")
    @roles_required("admin")
    def manage_restaurants_page():
        return render_template("manage_restaurants.html")

    @app.route("/admin/menu")
    @roles_required("admin")
    def manage_menu_page():
        return render_template("manage_menu.html")

    @app.route("/admin/orders")
    @roles_required("admin")
    def manage_orders_page():
        return render_template("manage_orders.html")

    @app.route("/restaurant/dashboard")
    @roles_required("restaurant", "admin")
    def restaurant_dashboard_page():
        return render_template("restaurant_dashboard.html")

    # -----------------------------------------------------------------------
    # System & CSRF API
    # -----------------------------------------------------------------------

    @app.route("/api/health", methods=["GET"])
    def api_health():
        return jsonify(
            {
                "status": "ok",
                "service": "CloudBite",
                "app_mode": app.config["APP_MODE"],
                "aws_region": app.config["AWS_REGION"],
                "sns_configured": bool(app.config.get("SNS_TOPIC_ARN")),
                "dynamodb_tables": list(DYNAMODB_SCHEMA.keys()),
                "has_admin": store.has_admin(),
            }
        )

    @app.route("/api/csrf-token", methods=["GET"])
    def api_csrf_token():
        return jsonify({"csrf_token": get_csrf_token()})

    # -----------------------------------------------------------------------
    # Authentication & Profile API
    # -----------------------------------------------------------------------

    @app.route("/api/register", methods=["POST"])
    def api_register():
        payload = request.get_json(silent=True) or {}
        name = str(payload.get("name", "")).strip()
        email = str(payload.get("email", "")).strip().lower()
        password = str(payload.get("password", ""))
        phone = str(payload.get("phone", "")).strip()
        address = str(payload.get("address", "")).strip()

        if len(name) < 2 or len(name) > 80:
            return jsonify({"error": "Name must be between 2 and 80 characters."}), 400
        if not validate_email(email):
            return jsonify({"error": "Please enter a valid email address."}), 400
        if len(password) < 6 or len(password) > 128:
            return (
                jsonify({"error": "Password must be at least 6 characters long."}),
                400,
            )
        if not validate_phone(phone):
            return jsonify({"error": "Please enter a valid phone number."}), 400
        if len(address) < 5 or len(address) > 250:
            return (
                jsonify({"error": "Delivery address must be 5 to 250 characters."}),
                400,
            )

        if store.get_user_by_email(email):
            return jsonify({"error": "An account with this email already exists."}), 409

        user = {
            "user_id": f"cust-{uuid.uuid4().hex[:10]}",
            "name": name,
            "email": email,
            "password_hash": generate_password_hash(password),
            "phone": phone,
            "address": address,
            "role": "customer",
            "restaurant_id": None,
            "created_at": utc_now_iso(),
        }
        store.create_user(user)

        session["user_id"] = user["user_id"]
        session["role"] = user["role"]
        session["csrf_token"] = secrets.token_urlsafe(32)

        return (
            jsonify(
                {
                    "message": "Registration successful.",
                    "user": sanitize_user(user),
                    "csrf_token": session["csrf_token"],
                }
            ),
            201,
        )

    @app.route("/api/login", methods=["POST"])
    def api_login():
        payload = request.get_json(silent=True) or {}
        email = str(payload.get("email", "")).strip().lower()
        password = str(payload.get("password", ""))

        if not email or not password:
            return jsonify({"error": "Email and password are required."}), 400

        user = store.get_user_by_email(email)
        if not user or not check_password_hash(user["password_hash"], password):
            return jsonify({"error": "Invalid email or password."}), 401

        session["user_id"] = user["user_id"]
        session["role"] = user["role"]
        session["csrf_token"] = secrets.token_urlsafe(32)

        return jsonify(
            {
                "message": "Login successful.",
                "user": sanitize_user(user),
                "csrf_token": session["csrf_token"],
            }
        )

    @app.route("/api/admin/login", methods=["POST"])
    def api_admin_login():
        payload = request.get_json(silent=True) or {}
        email = str(payload.get("email", "")).strip().lower()
        password = str(payload.get("password", ""))

        if not email or not password:
            return jsonify({"error": "Email and password are required."}), 400

        user = store.get_user_by_email(email)
        if not user or not check_password_hash(user["password_hash"], password):
            return jsonify({"error": "Invalid admin credentials."}), 401

        if user.get("role") != "admin":
            return jsonify({"error": "Admin role required for this portal."}), 403

        session["user_id"] = user["user_id"]
        session["role"] = "admin"
        session["csrf_token"] = secrets.token_urlsafe(32)

        return jsonify(
            {
                "message": "Admin login successful.",
                "user": sanitize_user(user),
                "csrf_token": session["csrf_token"],
            }
        )

    @app.route("/api/demo/init-admin", methods=["POST"])
    def api_demo_init_admin():
        if app.config["APP_MODE"] != "demo":
            return (
                jsonify({"error": "Demo admin initialization is disabled in AWS mode."}),
                403,
            )
        if store.has_admin():
            return (
                jsonify(
                    {"error": "An admin account is already initialized in this instance."}
                ),
                409,
            )

        payload = request.get_json(silent=True) or {}
        email = str(payload.get("email", "admin@cloudbite.local")).strip().lower()
        password = str(payload.get("password", "")).strip()
        name = str(payload.get("name", "CloudBite Local Admin")).strip()

        if not validate_email(email):
            return jsonify({"error": "Valid email required."}), 400
        if not password:
            password = f"CbAdmin!{secrets.token_hex(4)}"
        elif len(password) < 8:
            return (
                jsonify({"error": "Admin password must be at least 8 characters."}),
                400,
            )
        if store.get_user_by_email(email):
            return jsonify({"error": "Email is already registered."}), 409

        admin_user = {
            "user_id": f"admin-{uuid.uuid4().hex[:10]}",
            "name": name or "CloudBite Local Admin",
            "email": email,
            "password_hash": generate_password_hash(password),
            "phone": "+91 90000 00000",
            "address": "CloudBite Operations Center",
            "role": "admin",
            "restaurant_id": None,
            "created_at": utc_now_iso(),
        }
        store.create_user(admin_user)
        return (
            jsonify(
                {
                    "message": "Local demo admin initialized. Store these credentials safely.",
                    "admin_email": email,
                    "generated_password": password if not payload.get("password") else None,
                    "user": sanitize_user(admin_user),
                }
            ),
            201,
        )

    @app.route("/api/logout", methods=["POST"])
    def api_logout():
        session.clear()
        new_token = secrets.token_urlsafe(32)
        session["csrf_token"] = new_token
        return jsonify({"message": "Logged out successfully.", "csrf_token": new_token})

    @app.route("/api/profile", methods=["GET", "PUT"])
    @login_required
    def api_profile():
        user_id = g.current_user["user_id"]
        if request.method == "GET":
            user = store.get_user_by_id(user_id)
            notifs = store.list_notifications(user_id=user_id)
            return jsonify(
                {
                    "user": sanitize_user(user),
                    "unread_notifications": sum(
                        1 for n in notifs if not n.get("is_read")
                    ),
                }
            )

        payload = request.get_json(silent=True) or {}
        updates: dict[str, Any] = {}
        if "name" in payload:
            name = str(payload["name"]).strip()
            if len(name) < 2 or len(name) > 80:
                return jsonify({"error": "Name must be 2 to 80 characters."}), 400
            updates["name"] = name
        if "phone" in payload:
            phone = str(payload["phone"]).strip()
            if not validate_phone(phone):
                return jsonify({"error": "Invalid phone number."}), 400
            updates["phone"] = phone
        if "address" in payload:
            address = str(payload["address"]).strip()
            if len(address) < 5 or len(address) > 250:
                return jsonify({"error": "Address must be 5 to 250 characters."}), 400
            updates["address"] = address

        if payload.get("new_password"):
            curr_pw = str(payload.get("current_password", ""))
            new_pw = str(payload.get("new_password", ""))
            raw_user = store.get_user_by_id(user_id)
            if not raw_user or not check_password_hash(
                raw_user["password_hash"], curr_pw
            ):
                return jsonify({"error": "Current password is incorrect."}), 400
            if len(new_pw) < 6:
                return (
                    jsonify({"error": "New password must be at least 6 characters."}),
                    400,
                )
            updates["password_hash"] = generate_password_hash(new_pw)

        if not updates:
            return jsonify({"error": "No valid fields provided for update."}), 400

        updated = store.update_user(user_id, updates)
        return jsonify({"message": "Profile updated.", "user": sanitize_user(updated)})

    # -----------------------------------------------------------------------
    # Categories API
    # -----------------------------------------------------------------------

    @app.route("/api/categories", methods=["GET", "POST"])
    def api_categories():
        if request.method == "GET":
            return jsonify({"categories": store.list_categories()})

        if not g.current_user or g.current_user.get("role") != "admin":
            return jsonify({"error": "Admin privileges required."}), 403

        payload = request.get_json(silent=True) or {}
        name = str(payload.get("name", "")).strip()
        if len(name) < 2 or len(name) > 40:
            return jsonify({"error": "Category name must be 2 to 40 characters."}), 400
        categories = store.list_categories()
        if any(c.lower() == name.lower() for c in categories):
            return jsonify({"error": "Category already exists."}), 409
        categories.append(name)
        saved = store.save_categories(categories)
        return jsonify({"message": "Category added.", "categories": saved}), 201

    @app.route("/api/categories/<category_name>", methods=["DELETE"])
    @roles_required("admin")
    def api_delete_category(category_name: str):
        categories = store.list_categories()
        updated = [c for c in categories if c.lower() != category_name.strip().lower()]
        if len(updated) == len(categories):
            return jsonify({"error": "Category not found."}), 404
        saved = store.save_categories(updated)
        return jsonify({"message": "Category deleted.", "categories": saved})

    # -----------------------------------------------------------------------
    # Restaurants API
    # -----------------------------------------------------------------------

    @app.route("/api/restaurants", methods=["GET", "POST"])
    def api_restaurants():
        if request.method == "GET":
            q = request.args.get("q", "").strip()
            cuisine = request.args.get("cuisine", "").strip()
            active_only_param = request.args.get("active_only", "true").lower()
            is_admin = g.current_user and g.current_user.get("role") == "admin"
            active_only = True if not is_admin else (active_only_param != "false")
            page = request.args.get("page", 1, type=int)
            limit = request.args.get("limit", 50, type=int)

            restaurants = store.list_restaurants(
                q=q, cuisine=cuisine, active_only=active_only
            )
            paged = paginate_list(restaurants, page, limit)
            return jsonify(
                {
                    "restaurants": paged["items"],
                    "pagination": {
                        "page": paged["page"],
                        "limit": paged["limit"],
                        "total": paged["total"],
                        "has_more": paged["has_more"],
                    },
                }
            )

        # POST: Admin creates restaurant
        if not g.current_user or g.current_user.get("role") != "admin":
            return jsonify({"error": "Admin privileges required."}), 403

        payload = request.get_json(silent=True) or {}
        name = str(payload.get("name", "")).strip()
        cuisine = str(payload.get("cuisine", "")).strip()
        address = str(payload.get("address", "")).strip()
        description = str(payload.get("description", "")).strip()
        image = str(payload.get("image", "/static/images/restaurant-spice-garden.jpg")).strip()
        delivery_time = str(payload.get("delivery_time", "25-35 mins")).strip()
        is_active = bool(payload.get("is_active", True))

        try:
            rating = float(payload.get("rating", 4.5))
        except (TypeError, ValueError):
            rating = 4.5
        rating = max(1.0, min(5.0, round(rating, 1)))

        if len(name) < 2 or len(cuisine) < 2 or len(address) < 4:
            return (
                jsonify(
                    {
                        "error": "Restaurant name, cuisine, and address are required."
                    }
                ),
                400,
            )

        restaurant_id = f"rest-{uuid.uuid4().hex[:8]}"
        owner_id = payload.get("owner_id")

        # Optional: create restaurant manager login account
        owner_email = str(payload.get("owner_email", "")).strip().lower()
        owner_password = str(payload.get("owner_password", "")).strip()
        if owner_email and owner_password:
            if not validate_email(owner_email) or len(owner_password) < 6:
                return (
                    jsonify(
                        {
                            "error": "Owner email must be valid and password at least 6 chars."
                        }
                    ),
                    400,
                )
            if store.get_user_by_email(owner_email):
                return jsonify({"error": "Owner email already exists."}), 409
            owner_id = f"owner-{uuid.uuid4().hex[:8]}"
            store.create_user(
                {
                    "user_id": owner_id,
                    "name": f"{name} Manager",
                    "email": owner_email,
                    "password_hash": generate_password_hash(owner_password),
                    "phone": "+91 90000 11111",
                    "address": address,
                    "role": "restaurant",
                    "restaurant_id": restaurant_id,
                    "created_at": utc_now_iso(),
                }
            )

        restaurant = {
            "restaurant_id": restaurant_id,
            "name": name,
            "description": description or f"Freshly prepared {cuisine} delicacies.",
            "cuisine": cuisine,
            "address": address,
            "image": image or "/static/images/restaurant-spice-garden.jpg",
            "rating": rating,
            "delivery_time": delivery_time or "25-35 mins",
            "is_active": is_active,
            "owner_id": owner_id,
            "created_at": utc_now_iso(),
        }
        store.create_restaurant(restaurant)
        return (
            jsonify(
                {"message": "Restaurant created successfully.", "restaurant": restaurant}
            ),
            201,
        )

    @app.route("/api/restaurants/<restaurant_id>", methods=["GET", "PUT", "DELETE"])
    def api_restaurant_detail(restaurant_id: str):
        restaurant = store.get_restaurant(restaurant_id)
        if not restaurant:
            return jsonify({"error": "Restaurant not found."}), 404

        if request.method == "GET":
            menu = store.list_menu_items(restaurant_id=restaurant_id)
            return jsonify({"restaurant": restaurant, "menu": menu})

        user = g.current_user
        if not user:
            return jsonify({"error": "Authentication required."}), 401

        is_admin = user.get("role") == "admin"
        is_owner = (
            user.get("role") == "restaurant"
            and user.get("restaurant_id") == restaurant_id
        )

        if request.method == "DELETE":
            if not is_admin:
                return jsonify({"error": "Only admin can delete restaurants."}), 403
            store.delete_restaurant(restaurant_id)
            return jsonify({"message": "Restaurant deleted successfully."})

        # PUT
        if not (is_admin or is_owner):
            return jsonify({"error": "Forbidden."}), 403

        payload = request.get_json(silent=True) or {}
        updates: dict[str, Any] = {}
        for field in ("name", "description", "cuisine", "address", "image", "delivery_time"):
            if field in payload and str(payload[field]).strip():
                updates[field] = str(payload[field]).strip()
        if "is_active" in payload and is_admin:
            updates["is_active"] = bool(payload["is_active"])
        if "rating" in payload and is_admin:
            try:
                updates["rating"] = max(1.0, min(5.0, round(float(payload["rating"]), 1)))
            except (TypeError, ValueError):
                return jsonify({"error": "Invalid rating value."}), 400

        if not updates:
            return jsonify({"error": "No valid restaurant fields provided."}), 400

        updated = store.update_restaurant(restaurant_id, updates)
        return jsonify({"message": "Restaurant updated.", "restaurant": updated})

    # -----------------------------------------------------------------------
    # Menu API
    # -----------------------------------------------------------------------

    @app.route("/api/menu", methods=["GET", "POST"])
    def api_menu_collection():
        if request.method == "GET":
            q = request.args.get("q", "").strip()
            category = request.args.get("category", "").strip()
            restaurant_id = request.args.get("restaurant_id", "").strip()
            available_only = request.args.get("available_only", "false").lower() == "true"
            limit = request.args.get("limit", 100, type=int)

            items = store.list_menu_items(
                restaurant_id=restaurant_id,
                q=q,
                category=category,
                available_only=available_only,
            )
            restaurants = {
                r["restaurant_id"]: r
                for r in store.list_restaurants(active_only=False)
            }
            enriched = []
            for item in items:
                r = restaurants.get(item["restaurant_id"])
                if not r or not r.get("is_active", True):
                    if not (g.current_user and g.current_user.get("role") == "admin"):
                        continue
                copy = dict(item)
                copy["restaurant_name"] = r["name"] if r else "Unknown Restaurant"
                enriched.append(copy)
            return jsonify({"items": enriched[:limit], "total": len(enriched)})

        # POST: create menu item (admin or restaurant owner)
        user = g.current_user
        if not user:
            return jsonify({"error": "Authentication required."}), 401
        if user.get("role") not in ("admin", "restaurant"):
            return jsonify({"error": "Restaurant or admin access required."}), 403

        payload = request.get_json(silent=True) or {}
        restaurant_id = (
            user.get("restaurant_id")
            if user.get("role") == "restaurant"
            else str(payload.get("restaurant_id", "")).strip()
        )
        if not restaurant_id or not store.get_restaurant(restaurant_id):
            return jsonify({"error": "Valid restaurant_id is required."}), 400

        name = str(payload.get("name", "")).strip()
        description = str(payload.get("description", "")).strip()
        category = str(payload.get("category", "")).strip()
        image = str(payload.get("image", "/static/images/hyderabadi-chicken-biryani.jpg")).strip()
        available = bool(payload.get("available", True))
        is_veg = bool(payload.get("is_veg", True))

        try:
            price = round(float(payload.get("price", 0)), 2)
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid price."}), 400

        if len(name) < 2 or not category or price <= 0 or price > 50000:
            return (
                jsonify(
                    {
                        "error": "Item name, category, and positive price are required."
                    }
                ),
                400,
            )

        item = {
            "restaurant_id": restaurant_id,
            "item_id": f"item-{uuid.uuid4().hex[:8]}",
            "name": name,
            "description": description or f"Freshly prepared {name}.",
            "price": price,
            "category": category,
            "image": image or "/static/images/hyderabadi-chicken-biryani.jpg",
            "available": available,
            "is_veg": is_veg,
            "created_at": utc_now_iso(),
        }
        store.create_menu_item(item)
        return jsonify({"message": "Menu item created.", "item": item}), 201

    @app.route("/api/menu/<restaurant_id>", methods=["GET"])
    def api_menu_by_restaurant(restaurant_id: str):
        restaurant = store.get_restaurant(restaurant_id)
        if not restaurant:
            return jsonify({"error": "Restaurant not found."}), 404
        q = request.args.get("q", "").strip()
        category = request.args.get("category", "").strip()
        available_only = request.args.get("available_only", "false").lower() == "true"
        items = store.list_menu_items(
            restaurant_id=restaurant_id,
            q=q,
            category=category,
            available_only=available_only,
        )
        return jsonify({"restaurant": restaurant, "items": items})

    @app.route("/api/menu/<item_id>", methods=["PUT", "DELETE"])
    @app.route("/api/menu/<restaurant_id>/<item_id>", methods=["PUT", "DELETE"])
    @roles_required("admin", "restaurant")
    def api_menu_item_modify(item_id: str, restaurant_id: str | None = None):
        user = g.current_user
        target_item = store.get_menu_item(item_id, restaurant_id=restaurant_id)
        if not target_item:
            return jsonify({"error": "Menu item not found."}), 404

        item_rest_id = target_item["restaurant_id"]
        if (
            user.get("role") == "restaurant"
            and user.get("restaurant_id") != item_rest_id
        ):
            return jsonify({"error": "You can only manage your own restaurant menu."}), 403

        if request.method == "DELETE":
            store.delete_menu_item(item_rest_id, item_id)
            return jsonify({"message": "Menu item deleted."})

        payload = request.get_json(silent=True) or {}
        updates: dict[str, Any] = {}
        for field in ("name", "description", "category", "image"):
            if field in payload and str(payload[field]).strip():
                updates[field] = str(payload[field]).strip()
        if "price" in payload:
            try:
                price = round(float(payload["price"]), 2)
                if price <= 0 or price > 50000:
                    raise ValueError()
                updates["price"] = price
            except (TypeError, ValueError):
                return jsonify({"error": "Price must be a positive number."}), 400
        if "available" in payload:
            updates["available"] = bool(payload["available"])
        if "is_veg" in payload:
            updates["is_veg"] = bool(payload["is_veg"])

        if not updates:
            return jsonify({"error": "No valid fields to update."}), 400

        updated = store.update_menu_item(item_rest_id, item_id, updates)
        return jsonify({"message": "Menu item updated.", "item": updated})

    # -----------------------------------------------------------------------
    # Shopping Cart API (Session-backed, Server-Validated Prices)
    # -----------------------------------------------------------------------

    def _hydrate_cart() -> dict[str, Any]:
        raw_cart = session.get("cart") or {}
        rest_id = raw_cart.get("restaurant_id")
        raw_items = raw_cart.get("items", [])
        if not rest_id or not raw_items:
            return {
                "restaurant_id": None,
                "restaurant_name": None,
                "items": [],
                "subtotal": 0.0,
                "delivery_fee": 0.0,
                "tax_amount": 0.0,
                "total_amount": 0.0,
                "item_count": 0,
            }

        restaurant = store.get_restaurant(rest_id)
        hydrated_items = []
        valid_raw = []
        for entry in raw_items:
            menu_item = store.get_menu_item(entry["item_id"], restaurant_id=rest_id)
            if not menu_item or not menu_item.get("available", True):
                continue
            qty = max(1, min(50, int(entry.get("quantity", 1))))
            line_total = round(float(menu_item["price"]) * qty, 2)
            hydrated_items.append(
                {
                    "item_id": menu_item["item_id"],
                    "restaurant_id": rest_id,
                    "name": menu_item["name"],
                    "price": float(menu_item["price"]),
                    "quantity": qty,
                    "line_total": line_total,
                    "image": menu_item.get("image", "/static/images/hyderabadi-chicken-biryani.jpg"),
                    "is_veg": menu_item.get("is_veg", True),
                }
            )
            valid_raw.append({"item_id": menu_item["item_id"], "quantity": qty})

        if not hydrated_items:
            session["cart"] = {}
            return {
                "restaurant_id": None,
                "restaurant_name": None,
                "items": [],
                "subtotal": 0.0,
                "delivery_fee": 0.0,
                "tax_amount": 0.0,
                "total_amount": 0.0,
                "item_count": 0,
            }

        session["cart"] = {"restaurant_id": rest_id, "items": valid_raw}
        pricing = compute_order_pricing(hydrated_items)
        return {
            "restaurant_id": rest_id,
            "restaurant_name": restaurant["name"] if restaurant else "Restaurant",
            "items": hydrated_items,
            **pricing,
            "item_count": sum(i["quantity"] for i in hydrated_items),
        }

    @app.route("/api/cart", methods=["GET", "DELETE"])
    def api_cart():
        if request.method == "DELETE":
            session["cart"] = {}
            return jsonify({"message": "Cart cleared.", "cart": _hydrate_cart()})
        return jsonify({"cart": _hydrate_cart()})

    @app.route("/api/cart/items", methods=["POST"])
    def api_cart_add_item():
        payload = request.get_json(silent=True) or {}
        restaurant_id = str(payload.get("restaurant_id", "")).strip()
        item_id = str(payload.get("item_id", "")).strip()
        replace_cart = bool(payload.get("replace_cart", False))
        try:
            quantity = int(payload.get("quantity", 1))
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid quantity."}), 400
        if quantity < 1 or quantity > 50:
            return jsonify({"error": "Quantity must be between 1 and 50."}), 400

        restaurant = store.get_restaurant(restaurant_id)
        if not restaurant or not restaurant.get("is_active", True):
            return jsonify({"error": "Restaurant is not available."}), 404

        menu_item = store.get_menu_item(item_id, restaurant_id=restaurant_id)
        if not menu_item:
            return jsonify({"error": "Menu item not found."}), 404
        if not menu_item.get("available", True):
            return jsonify({"error": "This item is currently out of stock."}), 400

        cart = session.get("cart") or {}
        existing_rest = cart.get("restaurant_id")
        items = list(cart.get("items", []))

        if existing_rest and existing_rest != restaurant_id and items:
            if not replace_cart:
                return (
                    jsonify(
                        {
                            "error": "Your cart contains items from another restaurant. Clear cart to add items from this restaurant.",
                            "code": "DIFFERENT_RESTAURANT",
                        }
                    ),
                    409,
                )
            items = []

        found = False
        for entry in items:
            if entry["item_id"] == item_id:
                entry["quantity"] = min(50, int(entry["quantity"]) + quantity)
                found = True
                break
        if not found:
            items.append({"item_id": item_id, "quantity": quantity})

        session["cart"] = {"restaurant_id": restaurant_id, "items": items}
        return jsonify({"message": f"Added {menu_item['name']} to cart.", "cart": _hydrate_cart()})

    @app.route("/api/cart/items/<item_id>", methods=["PUT", "DELETE"])
    def api_cart_update_item(item_id: str):
        cart = session.get("cart") or {}
        rest_id = cart.get("restaurant_id")
        items = list(cart.get("items", []))

        if not rest_id or not items:
            return jsonify({"error": "Cart is empty."}), 404

        if request.method == "DELETE":
            new_items = [i for i in items if i["item_id"] != item_id]
            session["cart"] = (
                {"restaurant_id": rest_id, "items": new_items} if new_items else {}
            )
            return jsonify({"message": "Item removed from cart.", "cart": _hydrate_cart()})

        payload = request.get_json(silent=True) or {}
        try:
            quantity = int(payload.get("quantity", 1))
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid quantity."}), 400

        if quantity <= 0:
            new_items = [i for i in items if i["item_id"] != item_id]
            session["cart"] = (
                {"restaurant_id": rest_id, "items": new_items} if new_items else {}
            )
            return jsonify({"message": "Item removed from cart.", "cart": _hydrate_cart()})

        updated = False
        for entry in items:
            if entry["item_id"] == item_id:
                entry["quantity"] = min(50, quantity)
                updated = True
                break
        if not updated:
            return jsonify({"error": "Item not in cart."}), 404

        session["cart"] = {"restaurant_id": rest_id, "items": items}
        return jsonify({"message": "Cart updated.", "cart": _hydrate_cart()})

    # -----------------------------------------------------------------------
    # Orders API
    # -----------------------------------------------------------------------

    @app.route("/api/orders", methods=["GET", "POST"])
    @login_required
    def api_orders():
        user = g.current_user
        if request.method == "GET":
            status_filter = request.args.get("status", "").strip()
            page = request.args.get("page", 1, type=int)
            limit = request.args.get("limit", 25, type=int)

            if user["role"] == "admin":
                orders = store.list_orders(status=status_filter or None)
            elif user["role"] == "restaurant":
                orders = store.list_orders(
                    restaurant_id=user.get("restaurant_id"),
                    status=status_filter or None,
                )
            else:
                orders = store.list_orders(
                    customer_id=user["user_id"], status=status_filter or None
                )

            paged = paginate_list(orders, page, limit)
            return jsonify(
                {
                    "orders": paged["items"],
                    "pagination": {
                        "page": paged["page"],
                        "limit": paged["limit"],
                        "total": paged["total"],
                        "has_more": paged["has_more"],
                    },
                }
            )

        # POST: Place Order (Server-side validation & price calculation)
        payload = request.get_json(silent=True) or {}
        idempotency_key = str(payload.get("idempotency_key", "")).strip()
        if idempotency_key:
            existing_dup = store.find_order_by_idempotency(
                user["user_id"], idempotency_key
            )
            if existing_dup:
                return (
                    jsonify(
                        {
                            "message": "Order already submitted.",
                            "order": existing_dup,
                            "duplicate_prevented": True,
                        }
                    ),
                    200,
                )

        delivery_address = str(
            payload.get("delivery_address") or user.get("address") or ""
        ).strip()
        customer_phone = str(
            payload.get("phone") or user.get("phone") or ""
        ).strip()
        delivery_notes = str(payload.get("delivery_notes", "")).strip()[:200]
        payment_method = str(
            payload.get("payment_method", "Cash on Delivery")
        ).strip()

        if len(delivery_address) < 5 or len(delivery_address) > 250:
            return (
                jsonify({"error": "Valid delivery address (5-250 chars) is required."}),
                400,
            )
        if not validate_phone(customer_phone):
            return jsonify({"error": "Valid contact phone number is required."}), 400
        if payment_method != "Cash on Delivery":
            return (
                jsonify(
                    {
                        "error": "Only 'Cash on Delivery' is supported in this version."
                    }
                ),
                400,
            )

        # Use explicit items if supplied, otherwise session cart
        raw_items = payload.get("items")
        restaurant_id = str(payload.get("restaurant_id", "")).strip()

        if not raw_items:
            cart = session.get("cart") or {}
            restaurant_id = cart.get("restaurant_id", "")
            raw_items = cart.get("items", [])

        if not restaurant_id or not raw_items or not isinstance(raw_items, list):
            return jsonify({"error": "Your cart is empty. Add items before ordering."}), 400

        restaurant = store.get_restaurant(restaurant_id)
        if not restaurant or not restaurant.get("is_active", True):
            return jsonify({"error": "Selected restaurant is unavailable."}), 404

        validated_items = []
        for entry in raw_items:
            if not isinstance(entry, dict):
                return jsonify({"error": "Invalid order item format."}), 400
            item_id = str(entry.get("item_id", "")).strip()
            try:
                qty = int(entry.get("quantity", 0))
            except (TypeError, ValueError):
                return jsonify({"error": "Invalid item quantity."}), 400
            if qty < 1 or qty > 50:
                return jsonify({"error": "Item quantity must be between 1 and 50."}), 400

            menu_item = store.get_menu_item(item_id, restaurant_id=restaurant_id)
            if not menu_item:
                return (
                    jsonify(
                        {
                            "error": f"Menu item '{item_id}' does not belong to {restaurant['name']}."
                        }
                    ),
                    400,
                )
            if not menu_item.get("available", True):
                return (
                    jsonify(
                        {"error": f"'{menu_item['name']}' is currently unavailable."}
                    ),
                    400,
                )
            # NEVER trust client price; always read from DB
            server_price = float(menu_item["price"])
            validated_items.append(
                {
                    "item_id": menu_item["item_id"],
                    "name": menu_item["name"],
                    "price": server_price,
                    "quantity": qty,
                    "line_total": round(server_price * qty, 2),
                    "image": menu_item.get("image", "/static/images/hyderabadi-chicken-biryani.jpg"),
                }
            )

        pricing = compute_order_pricing(validated_items)
        now = utc_now_iso()
        order_id = f"ORD-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{uuid.uuid4().hex[:6].upper()}"

        order = {
            "order_id": order_id,
            "customer_id": user["user_id"],
            "customer_name": user["name"],
            "customer_phone": customer_phone,
            "restaurant_id": restaurant_id,
            "restaurant_name": restaurant["name"],
            "items": validated_items,
            "subtotal": pricing["subtotal"],
            "delivery_fee": pricing["delivery_fee"],
            "tax_amount": pricing["tax_amount"],
            "total_amount": pricing["total_amount"],
            "delivery_address": delivery_address,
            "delivery_notes": delivery_notes,
            "status": "Pending",
            "payment_method": "Cash on Delivery",
            "idempotency_key": idempotency_key or uuid.uuid4().hex,
            "created_at": now,
            "updated_at": now,
        }

        store.create_order(order)
        session["cart"] = {}
        notif = notifier.notify_order_event(order, "Pending")

        return (
            jsonify(
                {
                    "message": "Order placed successfully!",
                    "order": order,
                    "notification": notif,
                }
            ),
            201,
        )

    def _can_access_order(user: dict[str, Any], order: dict[str, Any]) -> bool:
        if user["role"] == "admin":
            return True
        if user["role"] == "customer" and order["customer_id"] == user["user_id"]:
            return True
        if (
            user["role"] == "restaurant"
            and order["restaurant_id"] == user.get("restaurant_id")
        ):
            return True
        return False

    @app.route("/api/orders/<order_id>", methods=["GET", "DELETE"])
    @login_required
    def api_order_detail(order_id: str):
        order = store.get_order(order_id)
        if not order:
            return jsonify({"error": "Order not found."}), 404
        user = g.current_user
        if not _can_access_order(user, order):
            return jsonify({"error": "Access denied to this order."}), 403

        if request.method == "GET":
            notifications = store.list_notifications(order_id=order_id)
            return jsonify({"order": order, "notifications": notifications})

        # DELETE: cancel order where permitted
        if user["role"] == "restaurant":
            return (
                jsonify(
                    {
                        "error": "Restaurants should reject or update order status via status endpoint."
                    }
                ),
                403,
            )
        if order["status"] not in ("Pending", "Confirmed"):
            return (
                jsonify(
                    {
                        "error": f"Order cannot be cancelled once it is '{order['status']}'."
                    }
                ),
                400,
            )
        updated = store.update_order_status(order_id, "Cancelled")
        notif = notifier.notify_order_event(updated, "Cancelled")
        return jsonify(
            {
                "message": "Order cancelled successfully.",
                "order": updated,
                "notification": notif,
            }
        )

    @app.route("/api/orders/<order_id>/status", methods=["PUT"])
    @login_required
    def api_order_update_status(order_id: str):
        order = store.get_order(order_id)
        if not order:
            return jsonify({"error": "Order not found."}), 404
        user = g.current_user
        if not _can_access_order(user, order):
            return jsonify({"error": "Access denied to this order."}), 403

        payload = request.get_json(silent=True) or {}
        new_status = str(payload.get("status", "")).strip()
        if new_status not in ORDER_STATUSES:
            return jsonify({"error": "Invalid order status."}), 400

        current_status = order["status"]
        allowed_next = ALLOWED_STATUS_TRANSITIONS.get(current_status, [])
        if new_status not in allowed_next:
            return (
                jsonify(
                    {
                        "error": f"Cannot transition order from '{current_status}' to '{new_status}'."
                    }
                ),
                400,
            )

        role = user["role"]
        if role == "customer":
            if new_status != "Cancelled" or current_status not in (
                "Pending",
                "Confirmed",
            ):
                return (
                    jsonify(
                        {
                            "error": "Customers can only cancel orders while Pending or Confirmed."
                        }
                    ),
                    403,
                )
        elif role == "restaurant":
            if new_status == "Cancelled" and current_status == "Pending":
                return (
                    jsonify(
                        {
                            "error": "Use 'Rejected' to decline a Pending order."
                        }
                    ),
                    400,
                )

        updated = store.update_order_status(order_id, new_status)
        notif = notifier.notify_order_event(updated, new_status)
        return jsonify(
            {
                "message": f"Order status updated to {new_status}.",
                "order": updated,
                "notification": notif,
            }
        )

    # -----------------------------------------------------------------------
    # Notifications API
    # -----------------------------------------------------------------------

    @app.route("/api/notifications", methods=["GET"])
    @login_required
    def api_notifications():
        notifs = store.list_notifications(user_id=g.current_user["user_id"])
        return jsonify(
            {
                "notifications": notifs,
                "unread_count": sum(1 for n in notifs if not n.get("is_read")),
            }
        )

    @app.route("/api/notifications/<notification_id>/read", methods=["PUT"])
    @login_required
    def api_notification_read(notification_id: str):
        updated = store.mark_notification_read(
            notification_id, g.current_user["user_id"]
        )
        if not updated:
            return jsonify({"error": "Notification not found."}), 404
        return jsonify({"notification": updated})

    @app.route("/api/notifications/read-all", methods=["PUT"])
    @login_required
    def api_notifications_read_all():
        count = store.mark_all_notifications_read(g.current_user["user_id"])
        return jsonify({"message": f"Marked {count} notifications as read.", "count": count})

    # -----------------------------------------------------------------------
    # Restaurant Partner Dashboard API
    # -----------------------------------------------------------------------

    @app.route("/api/restaurant/dashboard", methods=["GET"])
    @roles_required("restaurant", "admin")
    def api_restaurant_dashboard():
        user = g.current_user
        rest_id = (
            request.args.get("restaurant_id")
            if user["role"] == "admin"
            else user.get("restaurant_id")
        )
        if not rest_id:
            return jsonify({"error": "No restaurant associated with this account."}), 400
        restaurant = store.get_restaurant(rest_id)
        if not restaurant:
            return jsonify({"error": "Restaurant not found."}), 404

        menu_items = store.list_menu_items(restaurant_id=rest_id)
        orders = store.list_orders(restaurant_id=rest_id)
        revenue = round(
            sum(
                float(o.get("total_amount", 0))
                for o in orders
                if o.get("status") not in ("Cancelled", "Rejected")
            ),
            2,
        )
        pending_count = sum(1 for o in orders if o.get("status") == "Pending")
        active_count = sum(
            1
            for o in orders
            if o.get("status") in ("Confirmed", "Preparing", "Out for Delivery")
        )
        return jsonify(
            {
                "restaurant": restaurant,
                "menu": menu_items,
                "orders": orders,
                "stats": {
                    "total_menu_items": len(menu_items),
                    "total_orders": len(orders),
                    "pending_orders": pending_count,
                    "active_orders": active_count,
                    "revenue": revenue,
                },
            }
        )

    # -----------------------------------------------------------------------
    # Admin API
    # -----------------------------------------------------------------------

    @app.route("/api/admin/dashboard", methods=["GET"])
    @roles_required("admin")
    def api_admin_dashboard():
        customers = store.list_users(role="customer")
        restaurants = store.list_restaurants(active_only=False)
        menu_items = store.list_menu_items()
        orders = store.list_orders()
        notifications = store.list_notifications()

        status_counts = {s: 0 for s in ORDER_STATUSES}
        revenue = 0.0
        for o in orders:
            st = o.get("status", "Pending")
            status_counts[st] = status_counts.get(st, 0) + 1
            if st not in ("Cancelled", "Rejected"):
                revenue += float(o.get("total_amount", 0))

        return jsonify(
            {
                "stats": {
                    "total_customers": len(customers),
                    "total_restaurants": len(restaurants),
                    "active_restaurants": sum(
                        1 for r in restaurants if r.get("is_active", True)
                    ),
                    "total_menu_items": len(menu_items),
                    "total_orders": len(orders),
                    "total_revenue": round(revenue, 2),
                    "total_notifications": len(notifications),
                    "status_counts": status_counts,
                },
                "recent_orders": orders[:10],
                "categories": store.list_categories(),
                "system": {
                    "app_mode": app.config["APP_MODE"],
                    "aws_region": app.config["AWS_REGION"],
                    "sns_configured": bool(app.config.get("SNS_TOPIC_ARN")),
                    "dynamodb_schema": DYNAMODB_SCHEMA,
                },
            }
        )

    @app.route("/api/admin/customers", methods=["GET"])
    @roles_required("admin")
    def api_admin_customers():
        page = request.args.get("page", 1, type=int)
        limit = request.args.get("limit", 50, type=int)
        customers = [sanitize_user(u) for u in store.list_users(role="customer")]
        paged = paginate_list(customers, page, limit)
        return jsonify(
            {
                "customers": paged["items"],
                "pagination": {
                    "page": paged["page"],
                    "limit": paged["limit"],
                    "total": paged["total"],
                    "has_more": paged["has_more"],
                },
            }
        )

    @app.route("/api/admin/orders", methods=["GET"])
    @roles_required("admin")
    def api_admin_orders():
        status_filter = request.args.get("status", "").strip()
        page = request.args.get("page", 1, type=int)
        limit = request.args.get("limit", 50, type=int)
        orders = store.list_orders(status=status_filter or None)
        paged = paginate_list(orders, page, limit)
        return jsonify(
            {
                "orders": paged["items"],
                "pagination": {
                    "page": paged["page"],
                    "limit": paged["limit"],
                    "total": paged["total"],
                    "has_more": paged["has_more"],
                },
            }
        )

    # -----------------------------------------------------------------------
    # CLI Commands for Safe Admin Initialization
    # -----------------------------------------------------------------------

    @app.cli.command("init-admin")
    def init_admin_cli():
        """Initialize an admin account safely from environment or interactive prompt."""
        email = os.environ.get("DEMO_ADMIN_EMAIL") or input("Admin email: ").strip()
        password = os.environ.get("DEMO_ADMIN_PASSWORD") or input("Admin password: ").strip()
        if not validate_email(email) or len(password) < 8:
            print("Error: Provide a valid email and password (>= 8 chars).")
            return
        if store.get_user_by_email(email):
            print(f"Account with email {email} already exists.")
            return
        store.create_user(
            {
                "user_id": f"admin-{uuid.uuid4().hex[:10]}",
                "name": "CloudBite Admin",
                "email": email.lower(),
                "password_hash": generate_password_hash(password),
                "phone": "+91 90000 00000",
                "address": "CloudBite HQ",
                "role": "admin",
                "restaurant_id": None,
                "created_at": utc_now_iso(),
            }
        )
        print(f"Admin account created for {email.lower()}.")

    return app


app = create_app()

if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "5000"))
    debug = os.environ.get("FLASK_DEBUG", "0") == "1"
    app.run(host=host, port=port, debug=debug)
