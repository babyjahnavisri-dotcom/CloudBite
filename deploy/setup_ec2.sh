#!/usr/bin/env bash
set -euo pipefail

# CloudBite Automated EC2 Deployment Script (Ubuntu 22.04 / 24.04)
# Prerequisites:
#   1. EC2 instance has an IAM Instance Profile attached (DynamoDB + SNS permissions)
#   2. Security Group allows inbound TCP 22 (SSH), 80 (HTTP), 443 (HTTPS)
#   3. Project files uploaded to /var/www/cloudbite and .env configured

APP_DIR="/var/www/cloudbite"
cd "$APP_DIR"

sudo apt-get update -y
sudo apt-get install -y python3-venv python3-pip nginx

if [ ! -d ".venv" ]; then
  python3 -m venv .venv
fi

source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

if [ ! -f ".env" ]; then
  cp .env.example .env
  echo "Created .env from .env.example. Edit .env with production SECRET_KEY, APP_MODE=aws, and SNS_TOPIC_ARN!"
fi

sudo chown -R www-data:www-data "$APP_DIR"
sudo cp deploy/cloudbite.service /etc/systemd/system/cloudbite.service
sudo cp deploy/nginx-cloudbite.conf /etc/nginx/sites-available/cloudbite
sudo ln -sf /etc/nginx/sites-available/cloudbite /etc/nginx/sites-enabled/cloudbite
sudo rm -f /etc/nginx/sites-enabled/default

sudo nginx -t
sudo systemctl daemon-reload
sudo systemctl enable cloudbite
sudo systemctl restart cloudbite
sudo systemctl restart nginx

echo "CloudBite deployment finished. Verify health at: curl http://127.0.0.1/api/health"
