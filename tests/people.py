"""A browser with one person's records open: every request names them in X-Profile."""
from fastapi.testclient import TestClient

from medvault import app as medapp


def api_client(profile=1, app=medapp.app):
    return TestClient(app, base_url="http://127.0.0.1:8765", headers={"X-Profile": str(profile)})
