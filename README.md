# CloudBite – Full-Stack AWS Food Delivery Platform

CloudBite is a production-structured online food ordering and delivery web application built with **Python Flask**, **HTML5/CSS3/Bootstrap 5/JavaScript**, and **AWS Cloud Services (Amazon EC2, Amazon DynamoDB, AWS IAM, and Amazon SNS)**, complete with a self-contained **Local Demo Mode** powered by persistent JSON storage.

---

## 1. Project Overview & Problem Statement

Traditional food ordering systems suffer from manual phone/paper order processing, delayed confirmations, poor order visibility, limited scalability during peak dining hours, and lack of automated customer notifications.

CloudBite solves these problems for small and medium-sized restaurants by providing:
- A modern, responsive storefront for customers to explore kitchens, search dishes, manage carts, and place **Cash on Delivery** orders.
- A **Restaurant Partner Dashboard** to accept/reject orders, update preparation progress, and toggle dish availability.
- A role-protected **Admin Console** for restaurant onboarding, category/menu management, customer visibility, and order analytics.
- Event-driven order notifications powered by **Amazon SNS** (with local persistence & simulation in Demo Mode).

---

## 2. Features

- **Customer Module:** Registration, login/logout, profile & password updates, restaurant search & cuisine filtering, menu search & dietary indicators, dynamic shopping cart (server-validated prices & single-restaurant guard), Cash on Delivery checkout, duplicate-order idempotency protection, order confirmation, order history, live 5-step order tracking, and cancellation for `Pending` / `Confirmed` orders.
- **Restaurant Partner Module:** Dedicated partner portal (`restaurant_dashboard.html`) to view incoming orders, Accept/Reject orders, advance statuses (`Confirmed` → `Preparing` → `Out for Delivery` → `Delivered`), edit restaurant profile, and add/edit/delete/toggle menu items.
- **Admin Module:** Dedicated RBAC-protected login (`admin_login.html`), KPI dashboard (customers, active restaurants, menu items, orders, revenue, status breakdown), full CRUD for restaurants, food categories, and menu items, plus global order monitoring.
- **Security & Reliability:** Werkzeug password hashing, HTTP-only `SameSite=Lax` session cookies, per-session CSRF token validation on all state-changing routes, role-based access control, strict order ownership verification, 2 MB request size limit, and server-side price/total calculation.

---

## 3. Technology Stack

- **Frontend:** HTML5, CSS3, Bootstrap 5.3, Vanilla JavaScript (`fetch()`), Custom SVG food/restaurant assets
- **Backend:** Python 3, Flask 3, Werkzeug, Gunicorn
- **AWS Cloud Services:** Amazon EC2, Amazon DynamoDB (Boto3), AWS IAM Roles & Instance Profiles, Amazon SNS
- **Local Demo Mode:** Thread-safe atomic JSON persistence (`instance/demo_data.json`) + local SNS simulation
- **Testing:** `pytest`

---

## 4. Folder Structure

```text
CloudBite/
├── app.py                     # Complete Flask backend, REST APIs, DynamoDB/Demo store, SNS notifier
├── requirements.txt           # Python dependencies
├── README.md                  # Architecture, API, DynamoDB, IAM, and EC2 deployment guide
├── .gitignore                 # Excludes .venv, .env, instance data, caches
├── .env.example               # Template for environment variables
├── templates/                 # 17+ Jinja2 HTML5 pages (storefront, cart, checkout, tracking, partner, admin)
│   ├── base.html
│   ├── index.html
│   ├── login.html
│   ├── register.html
│   ├── restaurants.html
│   ├── restaurant_detail.html
│   ├── cart.html
│   ├── checkout.html
│   ├── order_success.html
│   ├── my_orders.html
│   ├── track_order.html
│   ├── profile.html
│   ├── admin_login.html
│   ├── admin_dashboard.html
│   ├── manage_restaurants.html
│   ├── manage_menu.html
│   ├── manage_orders.html
│   └── restaurant_dashboard.html
├── static/
│   ├── css/style.css          # Custom CloudBite design system
│   ├── js/script.js           # Fetch API client, CSRF handling, cart & notification helpers
│   └── images/                # Local SVG logo, hero platter, dish & restaurant visuals
├── instance/
│   └── demo_data.json         # Auto-seeded local persistent storage (generated on first run in demo mode)
└── tests/
    └── test_app.py            # Automated pytest test suite
```

---

## 5. Application Architecture

```text
[ Browser (HTML5 / Bootstrap 5 / fetch JS) ]
                     │  HTTPS / CSRF Token
                     ▼
         [ Nginx Reverse Proxy ]
                     │
                     ▼
      [ Gunicorn + Flask (app.py) ]
          │                   │
          │ APP_MODE=aws      │ APP_MODE=demo
          ▼                   ▼
[ Boto3 (IAM Instance Role) ] [ instance/demo_data.json ]
   ├── Amazon DynamoDB (5 Tables + GSIs)
   └── Amazon SNS (Order Lifecycle Topic)
```

---

## 6. REST API Documentation

### Authentication & Profile
| Method | Endpoint | Access | Description |
|---|---|---|---|
| `GET` | `/api/health` | Public | Health check, runtime mode, DynamoDB schema list |
| `GET` | `/api/csrf-token` | Public | Retrieve session CSRF token |
| `POST` | `/api/register` | Public | Register a new customer |
| `POST` | `/api/login` | Public | Authenticate customer / restaurant / admin |
| `POST` | `/api/admin/login` | Public | Admin-only login verification |
| `POST` | `/api/demo/init-admin` | Demo Only | Safely create local admin when none exists |
| `POST` | `/api/logout` | Public | Clear session |
| `GET` / `PUT` | `/api/profile` | Auth | View or update profile and password |

### Restaurants, Categories & Menu
| Method | Endpoint | Access | Description |
|---|---|---|---|
| `GET` | `/api/categories` | Public | List food categories |
| `POST` / `DELETE` | `/api/categories` | Admin | Manage food categories |
| `GET` | `/api/restaurants` | Public | List/search/filter restaurants (`q`, `cuisine`, `page`, `limit`) |
| `POST` | `/api/restaurants` | Admin | Add restaurant |
| `GET` | `/api/restaurants/<id>` | Public | Get restaurant details and menu |
| `PUT` | `/api/restaurants/<id>` | Owner/Admin | Update restaurant details |
| `DELETE` | `/api/restaurants/<id>` | Admin | Delete restaurant and its menu |
| `GET` | `/api/menu` | Public | Browse/search food items across restaurants |
| `GET` | `/api/menu/<restaurant_id>` | Public | Get restaurant menu (`q`, `category`, `available_only`) |
| `POST` | `/api/menu` | Partner/Admin | Add menu item |
| `PUT` / `DELETE` | `/api/menu/<restaurant_id>/<item_id>` | Partner/Admin | Edit, toggle availability, or delete item |

### Cart, Orders & Notifications
| Method | Endpoint | Access | Description |
|---|---|---|---|
| `GET` / `DELETE` | `/api/cart` | Public | Hydrate cart with live DB prices or clear cart |
| `POST` | `/api/cart/items` | Public | Add item to cart (`replace_cart` supported on 409) |
| `PUT` / `DELETE` | `/api/cart/items/<item_id>` | Public | Update item quantity or remove item |
| `POST` | `/api/orders` | Auth | Place COD order (server calculates prices + idempotency key) |
| `GET` | `/api/orders` | Auth | Role-scoped order list |
| `GET` / `DELETE` | `/api/orders/<order_id>` | Owner/Partner/Admin | View order + notifications, or cancel permitted order |
| `PUT` | `/api/orders/<order_id>/status` | Owner/Partner/Admin | Transition order status + trigger SNS notification |
| `GET` | `/api/notifications` | Auth | Fetch user notifications |
| `PUT` | `/api/notifications/read-all` | Auth | Mark all notifications read |
| `GET` | `/api/restaurant/dashboard` | Partner/Admin | Restaurant metrics, incoming orders, and menu |
| `GET` | `/api/admin/dashboard` | Admin | Platform KPIs, recent orders, system diagnostics |
| `GET` | `/api/admin/customers` | Admin | Paginated registered customers |
| `GET` | `/api/admin/orders` | Admin | Paginated platform orders |

---

## 7. Amazon DynamoDB Tables & Indexes

| Table Name | Partition Key | Sort Key | Global Secondary Indexes (GSIs) |
|---|---|---|---|
| `CloudBiteUsers` | `user_id` (S) | — | `EmailIndex` (PK: `email`) |
| `CloudBiteRestaurants` | `restaurant_id` (S) | — | `CuisineIndex` (PK: `cuisine`, SK: `restaurant_id`) |
| `CloudBiteMenu` | `restaurant_id` (S) | `item_id` (S) | `CategoryIndex` (PK: `category`, SK: `item_id`) |
| `CloudBiteOrders` | `order_id` (S) | — | `CustomerOrdersIndex` (PK: `customer_id`, SK: `created_at`), `RestaurantOrdersIndex` (PK: `restaurant_id`, SK: `created_at`), `StatusOrdersIndex` (PK: `status`, SK: `created_at`) |
| `CloudBiteNotifications` | `notification_id` (S) | — | `UserNotificationsIndex` (PK: `user_id`, SK: `created_at`) |

### Exact AWS CLI Table Creation Commands

```bash
# 1. CloudBiteUsers
aws dynamodb create-table \
  --table-name CloudBiteUsers \
  --attribute-definitions AttributeName=user_id,AttributeType=S AttributeName=email,AttributeType=S \
  --key-schema AttributeName=user_id,KeyType=HASH \
  --global-secondary-indexes '[{"IndexName":"EmailIndex","KeySchema":[{"AttributeName":"email","KeyType":"HASH"}],"Projection":{"ProjectionType":"ALL"}}]' \
  --billing-mode PAY_PER_REQUEST

# 2. CloudBiteRestaurants
aws dynamodb create-table \
  --table-name CloudBiteRestaurants \
  --attribute-definitions AttributeName=restaurant_id,AttributeType=S AttributeName=cuisine,AttributeType=S \
  --key-schema AttributeName=restaurant_id,KeyType=HASH \
  --global-secondary-indexes '[{"IndexName":"CuisineIndex","KeySchema":[{"AttributeName":"cuisine","KeyType":"HASH"},{"AttributeName":"restaurant_id","KeyType":"RANGE"}],"Projection":{"ProjectionType":"ALL"}}]' \
  --billing-mode PAY_PER_REQUEST

# 3. CloudBiteMenu
aws dynamodb create-table \
  --table-name CloudBiteMenu \
  --attribute-definitions AttributeName=restaurant_id,AttributeType=S AttributeName=item_id,AttributeType=S AttributeName=category,AttributeType=S \
  --key-schema AttributeName=restaurant_id,KeyType=HASH AttributeName=item_id,KeyType=RANGE \
  --global-secondary-indexes '[{"IndexName":"CategoryIndex","KeySchema":[{"AttributeName":"category","KeyType":"HASH"},{"AttributeName":"item_id","KeyType":"RANGE"}],"Projection":{"ProjectionType":"ALL"}}]' \
  --billing-mode PAY_PER_REQUEST

# 4. CloudBiteOrders
aws dynamodb create-table \
  --table-name CloudBiteOrders \
  --attribute-definitions AttributeName=order_id,AttributeType=S AttributeName=customer_id,AttributeType=S AttributeName=restaurant_id,AttributeType=S AttributeName=status,AttributeType=S AttributeName=created_at,AttributeType=S \
  --key-schema AttributeName=order_id,KeyType=HASH \
  --global-secondary-indexes '[
    {"IndexName":"CustomerOrdersIndex","KeySchema":[{"AttributeName":"customer_id","KeyType":"HASH"},{"AttributeName":"created_at","KeyType":"RANGE"}],"Projection":{"ProjectionType":"ALL"}},
    {"IndexName":"RestaurantOrdersIndex","KeySchema":[{"AttributeName":"restaurant_id","KeyType":"HASH"},{"AttributeName":"created_at","KeyType":"RANGE"}],"Projection":{"ProjectionType":"ALL"}},
    {"IndexName":"StatusOrdersIndex","KeySchema":[{"AttributeName":"status","KeyType":"HASH"},{"AttributeName":"created_at","KeyType":"RANGE"}],"Projection":{"ProjectionType":"ALL"}}
  ]' \
  --billing-mode PAY_PER_REQUEST

# 5. CloudBiteNotifications
aws dynamodb create-table \
  --table-name CloudBiteNotifications \
  --attribute-definitions AttributeName=notification_id,AttributeType=S AttributeName=user_id,AttributeType=S AttributeName=created_at,AttributeType=S \
  --key-schema AttributeName=notification_id,KeyType=HASH \
  --global-secondary-indexes '[{"IndexName":"UserNotificationsIndex","KeySchema":[{"AttributeName":"user_id","KeyType":"HASH"},{"AttributeName":"created_at","KeyType":"RANGE"}],"Projection":{"ProjectionType":"ALL"}}]' \
  --billing-mode PAY_PER_REQUEST
```

---

## 8. Least-Privilege AWS IAM Policy (EC2 Instance Profile)

Never hardcode AWS access keys. Attach an IAM Role to your EC2 instance with the following least-privilege policy (replace `<REGION>` and `<ACCOUNT_ID>`):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "CloudBiteDynamoDBAccess",
      "Effect": "Allow",
      "Action": [
        "dynamodb:PutItem",
        "dynamodb:GetItem",
        "dynamodb:UpdateItem",
        "dynamodb:DeleteItem",
        "dynamodb:Query",
        "dynamodb:Scan"
      ],
      "Resource": [
        "arn:aws:dynamodb:<REGION>:<ACCOUNT_ID>:table/CloudBiteUsers",
        "arn:aws:dynamodb:<REGION>:<ACCOUNT_ID>:table/CloudBiteUsers/index/*",
        "arn:aws:dynamodb:<REGION>:<ACCOUNT_ID>:table/CloudBiteRestaurants",
        "arn:aws:dynamodb:<REGION>:<ACCOUNT_ID>:table/CloudBiteRestaurants/index/*",
        "arn:aws:dynamodb:<REGION>:<ACCOUNT_ID>:table/CloudBiteMenu",
        "arn:aws:dynamodb:<REGION>:<ACCOUNT_ID>:table/CloudBiteMenu/index/*",
        "arn:aws:dynamodb:<REGION>:<ACCOUNT_ID>:table/CloudBiteOrders",
        "arn:aws:dynamodb:<REGION>:<ACCOUNT_ID>:table/CloudBiteOrders/index/*",
        "arn:aws:dynamodb:<REGION>:<ACCOUNT_ID>:table/CloudBiteNotifications",
        "arn:aws:dynamodb:<REGION>:<ACCOUNT_ID>:table/CloudBiteNotifications/index/*"
      ]
    },
    {
      "Sid": "CloudBiteSNSPublish",
      "Effect": "Allow",
      "Action": [
        "sns:Publish"
      ],
      "Resource": "arn:aws:sns:<REGION>:<ACCOUNT_ID>:CloudBiteOrderNotifications"
    }
  ]
}
```

---

## 9. Amazon SNS Topic Setup

```bash
aws sns create-topic --name CloudBiteOrderNotifications
# Copy the returned TopicArn into your .env as SNS_TOPIC_ARN
```

Subscribe an email or SMS endpoint in the AWS Console or CLI (`aws sns subscribe --topic-arn <ARN> --protocol email --notification-endpoint ops@example.com`). When `APP_MODE=demo`, notifications are simulated locally and persisted in `CloudBiteNotifications`.

---

## 10. Local Installation & Running (Demo Mode)

```powershell
# 1. Create and activate virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Install dependencies
pip install -r requirements.txt

# 3. Configure environment (optional for demo mode)
copy .env.example .env

# 4. Run automated tests
pytest -v

# 5. Start the application
python app.py
```

Open `http://127.0.0.1:5000` in your browser.

### Demo Credentials Initialization
- **Sample Customer (Demo Mode):** `aarav@cloudbite.demo` / `Customer@123`
- **Sample Restaurant Partner (Demo Mode):** `owner.spice@cloudbite.demo` / `Restaurant@123`
- **Admin Account:** No hardcoded admin password is shipped. Initialize locally via:
  - Visiting `/admin/login` in Demo Mode and using the **Initialize Local Demo Admin** panel, **or**
  - Running `flask --app app init-admin` in your terminal.

---

## 11. AWS EC2 Production Deployment Guide

1. **Launch an EC2 Instance:** Ubuntu 22.04/24.04 LTS (`t3.small` or higher), Security Group allowing inbound `22` (your IP), `80`, and `443`.
2. **Install System Packages:**
   ```bash
   sudo apt update && sudo apt install -y python3-venv python3-pip nginx certbot python3-certbot-nginx
   ```
3. **Upload / Clone Project:** Place CloudBite in `/var/www/cloudbite` and create `.venv`:
   ```bash
   cd /var/www/cloudbite
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```
4. **Create DynamoDB Tables:** Run the 5 `aws dynamodb create-table` commands listed in Section 7.
5. **Create SNS Topic:** Run `aws sns create-topic --name CloudBiteOrderNotifications` and add subscriptions.
6. **Create IAM Role:** Create an EC2 IAM role (`CloudBiteEC2Role`) with the least-privilege policy from Section 8.
7. **Attach IAM Role to EC2:** In EC2 Console → Actions → Security → Modify IAM Role → attach `CloudBiteEC2Role`.
8. **Configure Environment Variables (`.env`):**
   ```env
   APP_MODE=aws
   AWS_REGION=us-east-1
   SNS_TOPIC_ARN=arn:aws:sns:us-east-1:<ACCOUNT_ID>:CloudBiteOrderNotifications
   SECRET_KEY=<generate-64-char-random-hex>
   SESSION_COOKIE_SECURE=true
   ```
   Initialize your production admin via `flask --app app init-admin`.
9. **Run Flask with Gunicorn (systemd service `/etc/systemd/system/cloudbite.service`):**
   ```ini
   [Unit]
   Description=CloudBite Gunicorn Service
   After=network.target

   [Service]
   User=www-data
   WorkingDirectory=/var/www/cloudbite
   EnvironmentFile=/var/www/cloudbite/.env
   ExecStart=/var/www/cloudbite/.venv/bin/gunicorn --workers 3 --bind 127.0.0.1:8000 app:app
   Restart=always

   [Install]
   WantedBy=multi-user.target
   ```
   Enable and start: `sudo systemctl enable --now cloudbite`.
10. **Configure Nginx Reverse Proxy (`/etc/nginx/sites-available/cloudbite`):**
    ```nginx
    server {
        listen 80;
        server_name yourdomain.com;

        location /static/ {
            alias /var/www/cloudbite/static/;
        }

        location / {
            proxy_pass http://127.0.0.1:8000;
            proxy_set_header Host $host;
            proxy_set_header X-Real-IP $remote_addr;
            proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
            proxy_set_header X-Forwarded-Proto $scheme;
        }
    }
    ```
    Enable site and reload Nginx: `sudo ln -s /etc/nginx/sites-available/cloudbite /etc/nginx/sites-enabled/ && sudo systemctl reload nginx`.
11. **Enable HTTPS / TLS:**
    ```bash
    sudo certbot --nginx -d yourdomain.com
    ```
12. **Production Security Checklist:** Ensure `SESSION_COOKIE_SECURE=true`, strong `SECRET_KEY`, `FLASK_DEBUG=0`, IMDSv2 enforced on EC2, and DynamoDB point-in-time recovery enabled.

---

## 12. Deployment Files & Operations (Restart & Updates)

### Added Production Deployment Configs
- `wsgi.py` – Standard WSGI entry point (`wsgi:app`) for Gunicorn and PaaS platforms.
- `gunicorn.conf.py` – Production Gunicorn worker/timeout configuration binding `0.0.0.0:${PORT:-8000}`.
- `Procfile` – Process command (`web: gunicorn -c gunicorn.conf.py wsgi:app`).
- `vercel.json` – Routes `/static/*` and `/*` to `wsgi.py` to prevent `404 NOT_FOUND` on Vercel Python deployments.
- `deploy/cloudbite.service` – `systemd` unit file for running Gunicorn on EC2.
- `deploy/nginx-cloudbite.conf` – Nginx reverse-proxy configuration with static asset caching and forwarded headers.
- `deploy/setup_ec2.sh` – Automated EC2 Ubuntu setup script.

### How to Restart the Application on EC2
```bash
sudo systemctl restart cloudbite
sudo systemctl reload nginx
# View live logs if troubleshooting:
sudo journalctl -u cloudbite -f
```

### How to Update the Website in the Future
```bash
cd /var/www/cloudbite
git pull origin main
source .venv/bin/activate
pip install -r requirements.txt
pytest -v
sudo systemctl restart cloudbite
```
