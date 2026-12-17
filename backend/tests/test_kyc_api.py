import os
from uuid import uuid4

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_bilpay_kyc.db")
os.environ.setdefault("BILPAY_JWT_SECRET", "test-only-secret-that-is-long-enough-123456")
os.environ.setdefault("BILPAY_ADMIN_PHONES", "01799999999")

from fastapi.testclient import TestClient
from app.main import app


def register(client):
    phone = "017" + str(uuid4().int % 100_000_000).zfill(8)
    response = client.post(
        "/api/v1/auth/register",
        json={
            "phone": phone,
            "password": "test-password-123",
            "full_name": "KYC API Test",
            "terms_accepted": True,
        },
    )
    assert response.status_code == 200
    return response.json()["access_token"]


def test_kyc_status_requires_authentication():
    with TestClient(app) as client:
        response = client.get("/api/v1/kyc/status")
    assert response.status_code == 401


def test_kyc_status_reports_not_started_without_exposing_document_upload():
    with TestClient(app) as client:
        token = register(client)
        response = client.get(
            "/api/v1/kyc/status",
            headers={"Authorization": f"Bearer {token}"},
        )
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "NOT_STARTED"
    assert payload["document_submission_enabled"] is False
    assert payload["verification_enabled"] is False


def test_kyc_start_fails_closed_until_provider_adapter_is_approved_and_configured():
    os.environ.pop("BPAY_KYC_PROVIDER_ID", None)
    os.environ.pop("BPAY_KYC_API_BASE_URL", None)
    os.environ["BPAY_KYC_ADAPTER_ENABLED"] = "false"
    with TestClient(app) as client:
        token = register(client)
        response = client.post(
            "/api/v1/kyc/start",
            headers={"Authorization": f"Bearer {token}"},
        )
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "KYC_PROVIDER_NOT_CONFIGURED"
    assert "NID" in response.json()["detail"]["message"]
