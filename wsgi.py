"""WSGI entry point for Gunicorn and cloud deployments."""

from app import app

if __name__ == "__main__":
    app.run()
