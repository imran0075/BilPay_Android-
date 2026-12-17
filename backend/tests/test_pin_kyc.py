import os
from uuid import uuid4

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_bpay_pin_kyc.db")
os.environ.setdefault("BILPAY_JWT_SECRET", "test-only-secret-that-is-long-enough-123456")
os.environ.setdefault("BILPAY_TEST_MODE", "true")

from fastapi.testclient import TestClient
from cryptography.fernet import Fernet
import app.main as api


def new_phone():
    return "017" + str(uuid4().int % 100_000_000).zfill(8)


def create_pin_account(client, phone=None):
    phone = phone or new_phone()
    response = client.post("/api/v1/auth/pin/register", json={
        "phone": phone,
        "pin": "48261",
        "full_name": "BPay PIN User",
        "terms_accepted": True,
    })
    assert response.status_code == 200
    return phone, response.json()["access_token"]


def test_pin_registration_and_login():
    with TestClient(api.app) as client:
        phone, _ = create_pin_account(client)
        login = client.post("/api/v1/auth/pin/login", json={"phone": phone, "pin": "48261"})
    assert login.status_code == 200
    assert login.json()["user"]["phone"] == phone
    assert "pin" not in login.json()
    assert "password_hash" not in login.json()


def test_legacy_account_can_set_pin_without_changing_old_password():
    with TestClient(api.app) as client:
        phone = new_phone()
        created = client.post("/api/v1/auth/register", json={
            "phone": phone, "password": "legacy-password-123", "full_name": "Legacy BPay User",
            "terms_accepted": True,
        })
        assert created.status_code == 200
        migrated = client.post("/api/v1/auth/pin/migrate", json={
            "phone": phone, "password": "legacy-password-123", "pin": "48261",
        })
        pin_login = client.post("/api/v1/auth/pin/login", json={"phone": phone, "pin": "48261"})
        old_login = client.post("/api/v1/auth/login", json={"phone": phone, "password": "legacy-password-123"})
    assert migrated.status_code == 200
    assert pin_login.status_code == 200
    assert old_login.status_code == 200


def test_legacy_pin_migration_locks_after_five_wrong_passwords():
    with TestClient(api.app) as client:
        phone = new_phone()
        created = client.post("/api/v1/auth/register", json={
            "phone": phone, "password": "legacy-password-123", "full_name": "Legacy BPay User",
            "terms_accepted": True,
        })
        assert created.status_code == 200
        for _ in range(5):
            wrong = client.post("/api/v1/auth/pin/migrate", json={
                "phone": phone, "password": "wrong-password", "pin": "48261",
            })
        locked = client.post("/api/v1/auth/pin/migrate", json={
            "phone": phone, "password": "legacy-password-123", "pin": "48261",
        })
    assert wrong.status_code == 401
    assert locked.status_code == 429


def test_pin_requires_exactly_five_digits():
    with TestClient(api.app) as client:
        response = client.post("/api/v1/auth/pin/register", json={
            "phone": new_phone(), "pin": "1234", "full_name": "BPay User", "terms_accepted": True
        })
    assert response.status_code == 422


def test_pin_login_locks_after_five_failures():
    with TestClient(api.app) as client:
        phone, _ = create_pin_account(client)
        for _ in range(5):
            wrong = client.post("/api/v1/auth/pin/login", json={"phone": phone, "pin": "00000"})
        locked = client.post("/api/v1/auth/pin/login", json={"phone": phone, "pin": "48261"})
    assert wrong.status_code == 401
    assert locked.status_code == 429


def test_kyc_documents_require_encryption_key(monkeypatch):
    monkeypatch.delenv("BPAY_KYC_DOCUMENT_ENCRYPTION_KEY", raising=False)
    with TestClient(api.app) as client:
        _, token = create_pin_account(client)
        response = client.post(
            "/api/v1/kyc/documents/nid_front",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("front.png", b"\x89PNG\r\n\x1a\nrest", "image/png")},
        )
    assert response.status_code == 503


def test_nid_front_and_back_are_encrypted_and_remain_pending(monkeypatch):
    monkeypatch.setenv("BPAY_KYC_DOCUMENT_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    with TestClient(api.app) as client:
        _, token = create_pin_account(client)
        headers = {"Authorization": f"Bearer {token}"}
        front = client.post(
            "/api/v1/kyc/documents/nid_front", headers=headers,
            files={"file": ("front.png", b"\x89PNG\r\n\x1a\nfront-image", "image/png")},
        )
        back = client.post(
            "/api/v1/kyc/documents/nid_back", headers=headers,
            files={"file": ("back.jpg", b"\xff\xd8\xffback-image", "image/jpeg")},
        )
        status = client.get("/api/v1/kyc/status", headers=headers)
    assert front.status_code == 200
    assert back.status_code == 200
    assert status.status_code == 200
    assert status.json()["status"] == "KYC_PENDING"
    assert status.json()["nid_front_uploaded"] is True
    assert status.json()["nid_back_uploaded"] is True
    assert status.json()["verification_enabled"] is False


def test_nid_upload_rejects_mismatched_mime(monkeypatch):
    monkeypatch.setenv("BPAY_KYC_DOCUMENT_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    with TestClient(api.app) as client:
        _, token = create_pin_account(client)
        response = client.post(
            "/api/v1/kyc/documents/nid_front",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("front.png", b"not-a-png", "image/png")},
        )
    assert response.status_code == 415
