import os
from uuid import uuid4

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_bilpay_internal_wallet.db")
os.environ.setdefault("BILPAY_JWT_SECRET", "test-only-secret-that-is-long-enough-123456")
os.environ.setdefault("BILPAY_TEST_MODE", "true")

from fastapi.testclient import TestClient
import app.main as api


def register(client, prefix="017"):
    phone = prefix + str(uuid4().int % 100_000_000).zfill(8)
    response = client.post("/api/v1/auth/register", json={
        "phone": phone,
        "password": "test-password-123",
        "full_name": "Internal Wallet User",
        "terms_accepted": True
    })
    assert response.status_code == 200
    return phone, {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_internal_wallet_is_created_with_zero_balance_and_no_external_funding(monkeypatch):
    monkeypatch.delenv("BILPAY_INTERNAL_WALLET_TRANSFERS_ENABLED", raising=False)
    with TestClient(api.app) as client:
        _, headers = register(client)
        status = client.get("/api/v1/internal-wallet/status")
        wallet = client.get("/api/v1/internal-wallet", headers=headers)
        history = client.get("/api/v1/internal-wallet/transactions", headers=headers)

    assert status.status_code == 200
    assert status.json()["wallet_accounts_enabled"] is True
    assert status.json()["internal_transfers_enabled"] is False
    assert status.json()["external_funding_enabled"] is False
    assert status.json()["withdrawals_enabled"] is False
    assert wallet.status_code == 200
    assert wallet.json()["wallet_id"].startswith("BPW-")
    assert wallet.json()["balance"] == "0.00"
    assert wallet.json()["real_money"] is False
    assert wallet.json()["redeemable"] is False
    assert wallet.json()["funding_enabled"] is False
    assert history.status_code == 200
    assert history.json()["items"] == []


def test_internal_transfer_is_blocked_until_flag_is_enabled(monkeypatch):
    monkeypatch.delenv("BILPAY_INTERNAL_WALLET_TRANSFERS_ENABLED", raising=False)
    with TestClient(api.app) as client:
        _, sender_headers = register(client)
        recipient_phone, _ = register(client, "018")
        response = client.post(
            "/api/v1/internal-wallet/transfers",
            headers={**sender_headers, "Idempotency-Key": "internal-wallet-disabled-001"},
            json={"recipient_phone": recipient_phone, "amount": "1.00"}
        )
    assert response.status_code == 503


def test_internal_transfer_rejects_zero_balance_without_creating_ledger_entries(monkeypatch):
    monkeypatch.setenv("BILPAY_INTERNAL_WALLET_TRANSFERS_ENABLED", "true")
    with TestClient(api.app) as client:
        _, sender_headers = register(client)
        recipient_phone, recipient_headers = register(client, "018")
        sender = client.get("/api/v1/internal-wallet", headers=sender_headers).json()
        recipient = client.get("/api/v1/internal-wallet", headers=recipient_headers).json()
        response = client.post(
            "/api/v1/internal-wallet/transfers",
            headers={**sender_headers, "Idempotency-Key": "internal-wallet-no-funds-001"},
            json={"recipient_phone": recipient_phone, "amount": "1.00"}
        )
        sender_after = client.get("/api/v1/internal-wallet", headers=sender_headers).json()
        recipient_after = client.get("/api/v1/internal-wallet", headers=recipient_headers).json()
        history = client.get("/api/v1/internal-wallet/transactions", headers=sender_headers).json()

    assert sender["wallet_id"] != recipient["wallet_id"]
    assert response.status_code == 400
    assert sender_after["balance"] == "0.00"
    assert recipient_after["balance"] == "0.00"
    assert history["items"] == []
