import os
import uuid
import json
import hmac
import hashlib
import base64
import secrets
from urllib.parse import urlencode
from urllib.request import Request as URLRequest, urlopen
from urllib.error import URLError, HTTPError
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import httpx
from contextlib import asynccontextmanager
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from typing import Literal, Optional

import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, Field
from pwdlib import PasswordHash
from sqlalchemy import create_engine, select, String, Integer, Numeric, DateTime, ForeignKey, func, Boolean, text, inspect as sqlalchemy_inspect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker, Session
from sqlalchemy.exc import IntegrityError

db_url = os.getenv("DATABASE_URL", "").strip()
if not db_url:
    raise RuntimeError("DATABASE_URL is required")
if db_url.startswith("postgres://"):
    db_url = db_url.replace("postgres://", "postgresql+psycopg://", 1)
elif db_url.startswith("postgresql://"):
    db_url = db_url.replace("postgresql://", "postgresql+psycopg://", 1)
engine = create_engine(db_url, pool_pre_ping=True, pool_recycle=300)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

class Base(DeclarativeBase):
    pass

class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    phone: Mapped[str] = mapped_column(String(11), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    full_name: Mapped[str] = mapped_column(String(80), default="")
    nid_ciphertext: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    nid_digest: Mapped[Optional[str]] = mapped_column(String(64), unique=True, index=True, nullable=True)
    verification_status: Mapped[str] = mapped_column(String(20), default="PENDING")
    verification_reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    verification_reviewer_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    verification_note: Mapped[str] = mapped_column(String(250), default="")
    terms_accepted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    terms_accepted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    transactions: Mapped[list["Transaction"]] = relationship(back_populates="user", cascade="all, delete-orphan")

    @property
    def is_admin(self) -> bool:
        allowed = {x.strip() for x in os.getenv("BILPAY_ADMIN_PHONES", "").split(",") if x.strip()}
        return bool(allowed) and self.phone in allowed

class Wallet(Base):
    __tablename__ = "wallets"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True, index=True)
    balance: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"))
    currency: Mapped[str] = mapped_column(String(3), default="BDT")
    mode: Mapped[str] = mapped_column(String(20), default="DISABLED")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

class Transaction(Base):
    __tablename__ = "transactions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    transaction_id: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    service_id: Mapped[str] = mapped_column(String(40))
    provider_id: Mapped[str] = mapped_column(String(30))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(3), default="BDT")
    status: Mapped[str] = mapped_column(String(12))
    mode: Mapped[str] = mapped_column(String(20), default="TEST_ONLY")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True)
    user: Mapped[User] = relationship(back_populates="transactions")


class EPSPayment(Base):
    __tablename__ = "eps_sandbox_payments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    merchant_transaction_id: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    customer_order_id: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    eps_transaction_id: Mapped[Optional[str]] = mapped_column(String(80), nullable=True, unique=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    status: Mapped[str] = mapped_column(String(20), default="PENDING")
    redirect_url: Mapped[Optional[str]] = mapped_column(String(1000), nullable=True)
    credited_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

class SandboxWallet(Base):
    __tablename__ = "sandbox_wallets"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True, index=True)
    balance: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"))
    currency: Mapped[str] = mapped_column(String(3), default="BDT")
    mode: Mapped[str] = mapped_column(String(20), default="SANDBOX")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

class SandboxLedgerEntry(Base):
    __tablename__ = "sandbox_ledger_entries"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    entry_id: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    transaction_id: Mapped[str] = mapped_column(String(40), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    entry_type: Mapped[str] = mapped_column(String(20))
    mode: Mapped[str] = mapped_column(String(20), default="SANDBOX")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True)

class SandboxTransfer(Base):
    __tablename__ = "sandbox_transfers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    transaction_id: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    sender_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    recipient_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    fee: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"))
    status: Mapped[str] = mapped_column(String(20), default="POSTED")
    mode: Mapped[str] = mapped_column(String(20), default="SANDBOX")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True)

class InternalWalletAccount(Base):
    __tablename__ = "internal_wallet_accounts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    wallet_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), unique=True, index=True)
    currency: Mapped[str] = mapped_column(String(3), default="BDT")
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class InternalWalletTransfer(Base):
    __tablename__ = "internal_wallet_transfers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    transaction_id: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    sender_wallet_id: Mapped[str] = mapped_column(ForeignKey("internal_wallet_accounts.wallet_id"), index=True)
    recipient_wallet_id: Mapped[str] = mapped_column(ForeignKey("internal_wallet_accounts.wallet_id"), index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    fee: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"))
    status: Mapped[str] = mapped_column(String(20), default="POSTED")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True)


class InternalWalletLedgerEntry(Base):
    __tablename__ = "internal_wallet_ledger_entries"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    entry_id: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    transaction_id: Mapped[str] = mapped_column(ForeignKey("internal_wallet_transfers.transaction_id"), index=True)
    wallet_id: Mapped[str] = mapped_column(ForeignKey("internal_wallet_accounts.wallet_id"), index=True)
    entry_type: Mapped[str] = mapped_column(String(10))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(3), default="BDT")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True)




class AdminAuditLog(Base):
    __tablename__ = "admin_audit_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    admin_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    action: Mapped[str] = mapped_column(String(60))
    target: Mapped[str] = mapped_column(String(100), default="")
    details: Mapped[str] = mapped_column(String(500), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True)

class ServiceConfig(Base):
    __tablename__ = "service_configs"
    service_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    visible: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

class PasswordResetOTP(Base):
    __tablename__ = "password_reset_otps"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    phone: Mapped[str] = mapped_column(String(11), index=True)
    otp_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    consumed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

password_hasher = PasswordHash.recommended()

def _secret_bytes(name: str) -> bytes:
    raw = os.getenv(name, "").strip()
    if len(raw) < 32:
        raise RuntimeError(f"{name} must contain at least 32 random characters")
    return hashlib.sha256(raw.encode("utf-8")).digest()

def encrypt_nid(nid: str) -> str:
    nonce = os.urandom(12)
    ciphertext = AESGCM(_secret_bytes("BPAY_NID_ENCRYPTION_KEY")).encrypt(nonce, nid.encode("utf-8"), None)
    return base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")

def decrypt_nid(value: str) -> str:
    raw = base64.urlsafe_b64decode(value.encode("ascii"))
    return AESGCM(_secret_bytes("BPAY_NID_ENCRYPTION_KEY")).decrypt(raw[:12], raw[12:], None).decode("utf-8")

def nid_digest(nid: str) -> str:
    key = _secret_bytes("BPAY_NID_HASH_KEY")
    return hmac.new(key, nid.encode("utf-8"), hashlib.sha256).hexdigest()

def jwt_secret():
    secret = os.getenv("BILPAY_JWT_SECRET", "")
    if len(secret) < 32:
        raise RuntimeError("BILPAY_JWT_SECRET must be at least 32 characters")
    return secret

def issue_token(user_id: int):
    now = datetime.now(timezone.utc)
    return jwt.encode({"sub": str(user_id), "iat": now, "exp": now + timedelta(days=7)}, jwt_secret(), algorithm="HS256")

def current_user(authorization: Optional[str] = Header(default=None), db: Session = Depends(get_db)):
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="লগইন করুন।")
    try:
        data = jwt.decode(authorization.split(" ", 1)[1].strip(), jwt_secret(), algorithms=["HS256"])
        user = db.get(User, int(data["sub"]))
    except (jwt.InvalidTokenError, ValueError, KeyError, RuntimeError):
        raise HTTPException(status_code=401, detail="লগইন সেশন সঠিক নয় বা মেয়াদ শেষ হয়েছে।")
    if user is None:
        raise HTTPException(status_code=401, detail="অ্যাকাউন্ট পাওয়া যায়নি।")
    return user

def admin_user(user: User = Depends(current_user)):
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="এই অংশ ব্যবহারের অনুমতি নেই।")
    return user

def record_admin_action(db: Session, admin: User, action: str, target: str = "", details: str = ""):
    db.add(AdminAuditLog(
        admin_user_id=admin.id,
        action=action[:60],
        target=target[:100],
        details=details[:500]
    ))
    db.commit()

@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    # Additive migration for NID verification and consent on existing databases.
    with engine.begin() as connection:
        user_columns = {column["name"] for column in sqlalchemy_inspect(connection).get_columns("users")}
        timestamp_type = "TIMESTAMP WITH TIME ZONE" if engine.dialect.name == "postgresql" else "DATETIME"
        columns = [
            ("nid_ciphertext", "VARCHAR(512)"),
            ("nid_digest", "VARCHAR(64)"),
            ("verification_status", "VARCHAR(20) NOT NULL DEFAULT 'PENDING'"),
            ("verification_reviewed_at", timestamp_type),
            ("verification_reviewer_id", "INTEGER"),
            ("verification_note", "VARCHAR(250) NOT NULL DEFAULT ''"),
            ("terms_accepted", "BOOLEAN NOT NULL DEFAULT FALSE"),
            ("terms_accepted_at", timestamp_type),
        ]
        for column_name, column_type in columns:
            if column_name not in user_columns:
                if engine.dialect.name == "sqlite":
                    connection.exec_driver_sql(f"ALTER TABLE users ADD COLUMN {column_name} {column_type}")
                else:
                    connection.exec_driver_sql(f"ALTER TABLE users ADD COLUMN IF NOT EXISTS {column_name} {column_type}")
        connection.exec_driver_sql("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_nid_digest ON users (nid_digest)")
    with SessionLocal() as db:
        # Retire all legacy demo balances. They were never real customer funds.
        db.query(Wallet).filter(Wallet.mode != "LIVE").update(
            {Wallet.balance: Decimal("0.00"), Wallet.mode: "DISABLED"},
            synchronize_session=False,
        )
        for item in SERVICES:
            if db.get(ServiceConfig, item["id"]) is None:
                db.add(ServiceConfig(service_id=item["id"], visible=True))
        db.commit()
    yield

app = FastAPI(title="BilPay API", description="Shared API foundation for BilPay Android, web and admin clients.", version="0.3.0", lifespan=lifespan)
origins = os.getenv("BILPAY_ALLOWED_ORIGINS", "https://bilpay-official.onrender.com,https://bilpay-official-site.onrender.com,https://bilpay.com.bd,https://www.bilpay.com.bd")
app.add_middleware(CORSMiddleware, allow_origins=[x.strip() for x in origins.split(",") if x.strip()], allow_credentials=False, allow_methods=["GET","POST","PUT"], allow_headers=["Content-Type","Authorization","Idempotency-Key"])

SERVICES = [
 {"id":"electricity","name":"বিদ্যুৎ বিল","category":"bill","enabled":False},
 {"id":"water","name":"পানি বিল","category":"bill","enabled":False},
 {"id":"gas","name":"গ্যাস বিল","category":"bill","enabled":False},
 {"id":"internet","name":"ইন্টারনেট বিল","category":"bill","enabled":False},
 {"id":"mobile_recharge","name":"মোবাইল রিচার্জ","category":"recharge","enabled":False},
 {"id":"tv","name":"টিভি / ডিটিএইচ বিল","category":"bill","enabled":False},
 {"id":"telephone","name":"টেলিফোন বিল","category":"bill","enabled":False},
 {"id":"education","name":"শিক্ষা ফি","category":"bill","enabled":False},
 {"id":"hospital","name":"হাসপাতাল বিল","category":"bill","enabled":False},
 {"id":"government","name":"সরকারি ফি","category":"bill","enabled":False},
]
PROVIDERS = [{"id":x,"name":n,"status":"awaiting_merchant_api"} for x,n in [("bkash","bKash"),("nagad","Nagad"),("rocket","Rocket"),("upay","Upay")]]

class RegisterRequest(BaseModel):
    phone: str = Field(pattern=r"^01[3-9][0-9]{8}$")
    password: str = Field(pattern=r"^[0-9]{5}$")
    full_name: str = Field(min_length=2, max_length=80)
    nid_number: str = Field(pattern=r"^(?:[0-9]{10}|[0-9]{13}|[0-9]{17})$")
    nid_consent: bool
class LoginRequest(BaseModel):
    phone: str = Field(pattern=r"^01[3-9][0-9]{8}$")
    # Temporary compatibility for existing accounts that still use the old 10-digit numeric password.
    password: str = Field(pattern=r"^(?:[0-9]{5}|[0-9]{10})$")
class UserOut(BaseModel):
    id: int
    phone: str
    full_name: str
    is_admin: bool = False
    verification_status: str
    model_config = ConfigDict(from_attributes=True)
class AuthOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut
class ProfileUpdateRequest(BaseModel):
    full_name: str = Field(min_length=1, max_length=80)
class PasswordChangeRequest(BaseModel):
    current_password: str = Field(pattern=r"^(?:[0-9]{5}|[0-9]{10})$")
    new_password: str = Field(pattern=r"^[0-9]{5}$")
class PaymentIntentRequest(BaseModel):
    service_id: str = Field(min_length=2, max_length=40)
    provider_id: str = Field(min_length=2, max_length=30)
    amount: Decimal = Field(gt=0, le=Decimal("500000"), max_digits=12, decimal_places=2)
    customer_reference: str = Field(min_length=3, max_length=80)
    customer_phone: str = Field(pattern=r"^01[3-9][0-9]{8}$")
    currency: Literal["BDT"] = "BDT"

class EPSSandboxTopupRequest(BaseModel):
    amount: Decimal = Field(gt=0, le=Decimal("50000"), max_digits=12, decimal_places=2)
    customer_name: str = Field(min_length=2, max_length=80)
    customer_email: str = Field(min_length=5, max_length=120)
    customer_address: str = Field(min_length=3, max_length=180)
    customer_city: str = Field(min_length=2, max_length=60)
    customer_state: str = Field(min_length=2, max_length=60)
    customer_postcode: str = Field(min_length=3, max_length=12)
    customer_country: str = Field(default="BD", min_length=2, max_length=60)

class SandboxGrantRequest(BaseModel):
    # Admin-only sandbox top-up. A single credit may be at most BDT 1,000,000.
    amount: Decimal = Field(gt=0, le=Decimal("1000000"), max_digits=12, decimal_places=2)
class InternalWalletTransferRequest(BaseModel):
    recipient_phone: str = Field(pattern=r"^01[3-9][0-9]{8}$")
    amount: Decimal = Field(gt=0, le=Decimal("500000"), max_digits=12, decimal_places=2)



class SandboxTransferRequest(BaseModel):
    recipient_phone: str = Field(pattern=r"^01[3-9][0-9]{8}$")
    amount: Decimal = Field(gt=0, le=Decimal("10000"), max_digits=7, decimal_places=2)
    password: str = Field(pattern=r"^[0-9]{5}$")

class NIDReviewRequest(BaseModel):
    decision: Literal["APPROVED", "REJECTED"]
    note: str = Field(default="", max_length=250)

def sandbox_enabled():
    if os.getenv("BILPAY_SANDBOX_LEDGER_ENABLED", "false").strip().lower() not in {"1", "true", "yes", "on"}:
        raise HTTPException(status_code=503, detail={"code":"SANDBOX_DISABLED","message":"Sandbox wallet এখনো চালু করা হয়নি।"})

class ServiceVisibilityRequest(BaseModel):
    visible: bool

@app.get("/")
def root():
    return {"name":"BilPay API","version":app.version,"status":"ready","account_registration_enabled":True,"wallet_enabled":False,"live_transactions_enabled":False}
@app.head("/")
def root_head():
    return {"ok": True, "service": "BilPay API"}

@app.get("/health")
def health():
    return {"ok":True,"service":"bilpay-api"}
@app.get("/api/v1/status")
def status():
    return {"name":"BilPay","api_version":app.version,"status":"operational","account_registration_enabled":True,"wallet_enabled":False,"live_transactions_enabled":False,"database_enabled":True,"provider_integrations":{p["id"]:p["status"] for p in PROVIDERS},"message":"অ্যাকাউন্ট সেবা চালু আছে। বাস্তব ওয়ালেট ও পেমেন্ট চালুর আগে অনুমোদিত লেজার এবং পার্টনার API সংযোগ প্রয়োজন।"}
@app.get("/api/v1/services")
def services(db: Session = Depends(get_db)):
    configs = {x.service_id: x.visible for x in db.scalars(select(ServiceConfig)).all()}
    items = [{**item, "visible": configs.get(item["id"], True), "enabled": False} for item in SERVICES]
    return {"items": items, "live_transactions_enabled": False, "message": "সেবা তালিকায় দেখা গেলেও বাস্তব পেমেন্ট এখনো বন্ধ।"}
@app.get("/api/v1/providers")
def providers():
    return {"items":PROVIDERS,"live_transactions_enabled":False,"message":"প্রতিটি সেবার অনুমোদিত API সংযোগ সম্পন্ন হলে চালু হবে।"}

@app.get("/api/v1/readiness")
def integration_readiness(db: Session = Depends(get_db)):
    """Public, non-secret integration checklist. It never enables money movement."""
    sandbox_on = os.getenv("BILPAY_SANDBOX_LEDGER_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
    live_ledger_on = os.getenv("BILPAY_LIVE_LEDGER_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
    service_visibility = {x.service_id: x.visible for x in db.scalars(select(ServiceConfig)).all()}
    service_items = []
    for item in SERVICES:
        service_items.append({
            "id": item["id"],
            "name": item["name"],
            "visible": service_visibility.get(item["id"], True),
            "ready_for_live": False,
            "status": "awaiting_provider_integration",
            "required_before_live": ["merchant_approval", "official_api_credentials", "webhook_verification", "settlement_reconciliation"]
        })
    provider_items = [{
        "id": provider["id"],
        "name": provider["name"],
        "status": provider["status"],
        "credentials_configured": False,
        "ready_for_live": False
    } for provider in PROVIDERS]
    return {
        "environment": "SANDBOX" if sandbox_on else "API_ONLY",
        "sandbox_enabled": sandbox_on,
        "live_ledger_enabled": live_ledger_on,
        "live_transactions_enabled": False,
        "cash_in_enabled": False,
        "cash_out_enabled": False,
        "external_fund_transfer_enabled": False,
        "mobile_recharge_enabled": False,
        "bill_payment_enabled": False,
        "real_money": False,
        "services": service_items,
        "providers": provider_items,
        "next_step": "প্রতিটি সেবার অনুমোদিত merchant API ও production credentials যুক্ত করে পরীক্ষা করতে হবে।"
    }

@app.post("/api/v1/auth/register", response_model=AuthOut)
def register(payload:RegisterRequest, db:Session=Depends(get_db)):
    full_name = payload.full_name.strip()
    if len(full_name) < 2:
        raise HTTPException(status_code=422, detail="আপনার পূর্ণ নাম লিখুন।")
    if not payload.nid_consent:
        raise HTTPException(status_code=400, detail="NID তথ্য যাচাইয়ের সম্মতি প্রয়োজন।")
    if db.scalar(select(User).where(User.phone==payload.phone)):
        raise HTTPException(status_code=409,detail="এই মোবাইল নম্বর দিয়ে আগে অ্যাকাউন্ট খোলা হয়েছে।")
    try:
        digest = nid_digest(payload.nid_number)
        encrypted = encrypt_nid(payload.nid_number)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="NID নিরাপত্তা কনফিগারেশন সম্পন্ন হয়নি; নিবন্ধন সাময়িক বন্ধ।") from exc
    if db.scalar(select(User).where(User.nid_digest==digest)):
        raise HTTPException(status_code=409, detail="এই NID দিয়ে আগে অ্যাকাউন্ট খোলা হয়েছে।")
    user=User(
        phone=payload.phone,
        password_hash=password_hasher.hash(payload.password),
        full_name=full_name,
        nid_ciphertext=encrypted,
        nid_digest=digest,
        verification_status="PENDING",
        terms_accepted=True,
        terms_accepted_at=datetime.now(timezone.utc)
    )
    db.add(user); db.commit(); db.refresh(user)
    return AuthOut(access_token=issue_token(user.id),user=user)

@app.post("/api/v1/auth/login", response_model=AuthOut)
def login(payload:LoginRequest, db:Session=Depends(get_db)):
    user=db.scalar(select(User).where(User.phone==payload.phone))
    if user is None or not password_hasher.verify(payload.password,user.password_hash):
        raise HTTPException(status_code=401,detail="মোবাইল নম্বর অথবা পাসওয়ার্ড সঠিক নয়।")
    return AuthOut(access_token=issue_token(user.id),user=user)

@app.get("/api/v1/auth/me",response_model=UserOut)
def me(user:User=Depends(current_user)):
    return user

class PasswordResetRequest(BaseModel):
    phone: str = Field(pattern=r"^01[3-9][0-9]{8}$")

class PasswordResetConfirmRequest(BaseModel):
    phone: str = Field(pattern=r"^01[3-9][0-9]{8}$")
    otp: str = Field(pattern=r"^[0-9]{6}$")
    new_password: str = Field(pattern=r"^[0-9]{5}$")

def send_password_reset_sms(phone: str, otp: str) -> bool:
    api_key = os.getenv("BULKSMSDHAKA_API_KEY", "").strip()
    if not api_key:
        raise HTTPException(status_code=503, detail="SMS OTP সেবা এখনো কনফিগার করা হয়নি।")
    payload = urlencode({
        "apikey": api_key,
        "callerID": os.getenv("BULKSMSDHAKA_CALLER_ID", "1234").strip(),
        "number": phone,
        "message": f"BPay password reset OTP: {otp}. Valid for 5 minutes. Do not share it."
    }).encode("utf-8")
    request = URLRequest(
        "https://bulksmsdhaka.net/api/otpsend",
        data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST"
    )
    try:
        with urlopen(request, timeout=12) as response:
            result = json.loads(response.read().decode("utf-8"))
        return str(result.get("Success", "")).lower() == "true" and str(result.get("Status", "")) == "1000"
    except (URLError, HTTPError, TimeoutError, ValueError, json.JSONDecodeError):
        return False

@app.post("/api/v1/auth/forgot-password")
def forgot_password(payload: PasswordResetRequest, db: Session = Depends(get_db)):
    # Do not reveal whether a phone is registered when the SMS provider is not configured.
    if not os.getenv("BULKSMSDHAKA_API_KEY", "").strip():
        raise HTTPException(status_code=503, detail="SMS OTP সেবা এখনো কনফিগার করা হয়নি।")
    # Always return the same response for registered and unregistered phone numbers.
    generic = {"ok": True, "message": "নম্বরটি নিবন্ধিত থাকলে OTP পাঠানো হয়েছে।"}
    now = datetime.now(timezone.utc)
    recent = db.scalars(select(PasswordResetOTP).where(
        PasswordResetOTP.phone == payload.phone,
        PasswordResetOTP.created_at >= now - timedelta(minutes=10)
    ).order_by(PasswordResetOTP.created_at.desc())).all()
    if recent and (now - recent[0].created_at) < timedelta(seconds=30):
        return generic
    if len(recent) >= 3:
        return generic
    user = db.scalar(select(User).where(User.phone == payload.phone))
    if user is None:
        return generic
    otp = f"{secrets.randbelow(900000) + 100000:06d}"
    challenge = PasswordResetOTP(
        phone=payload.phone,
        otp_hash=password_hasher.hash(otp),
        expires_at=now + timedelta(minutes=5),
        attempts=0
    )
    db.add(challenge)
    db.commit()
    if not send_password_reset_sms(payload.phone, otp):
        # Keep a consumed audit row so failed gateway attempts are still rate-limited.
        challenge.consumed_at = now
        db.commit()
        raise HTTPException(status_code=502, detail="OTP পাঠানো যায়নি। SMS Gateway-এর ব্যালেন্স ও সেটিংস যাচাই করুন।")
    return generic

@app.post("/api/v1/auth/reset-password")
def reset_password(payload: PasswordResetConfirmRequest, db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc)
    challenge = db.scalar(select(PasswordResetOTP).where(
        PasswordResetOTP.phone == payload.phone,
        PasswordResetOTP.consumed_at.is_(None)
    ).order_by(PasswordResetOTP.created_at.desc()).with_for_update())
    if challenge is None or challenge.expires_at <= now or challenge.attempts >= 5:
        raise HTTPException(status_code=400, detail="OTP সঠিক নয় বা মেয়াদ শেষ হয়েছে। নতুন OTP নিন।")
    challenge.attempts += 1
    if not password_hasher.verify(payload.otp, challenge.otp_hash):
        db.commit()
        raise HTTPException(status_code=400, detail="OTP সঠিক নয় বা মেয়াদ শেষ হয়েছে।")
    user = db.scalar(select(User).where(User.phone == payload.phone).with_for_update())
    if user is None:
        db.commit()
        raise HTTPException(status_code=400, detail="OTP সঠিক নয় বা মেয়াদ শেষ হয়েছে।")
    user.password_hash = password_hasher.hash(payload.new_password)
    db.query(PasswordResetOTP).filter(
        PasswordResetOTP.phone == payload.phone,
        PasswordResetOTP.consumed_at.is_(None)
    ).update({PasswordResetOTP.consumed_at: now}, synchronize_session=False)
    db.commit()
    return {"ok": True, "message": "পাসওয়ার্ড ৫ সংখ্যায় পরিবর্তন হয়েছে। এখন নতুন পাসওয়ার্ড দিয়ে লগইন করুন।"}

@app.put("/api/v1/auth/profile", response_model=UserOut)
def update_profile(payload: ProfileUpdateRequest, user: User = Depends(current_user), db: Session = Depends(get_db)):
    name = payload.full_name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="নাম খালি রাখা যাবে না।")
    user.full_name = name
    db.commit()
    db.refresh(user)
    return user

@app.post("/api/v1/auth/change-password")
def change_password(payload: PasswordChangeRequest, user: User = Depends(current_user), db: Session = Depends(get_db)):
    if not password_hasher.verify(payload.current_password, user.password_hash):
        raise HTTPException(status_code=400, detail="বর্তমান পাসওয়ার্ড সঠিক নয়।")
    if password_hasher.verify(payload.new_password, user.password_hash):
        raise HTTPException(status_code=400, detail="নতুন পাসওয়ার্ডটি বর্তমান পাসওয়ার্ডের থেকে আলাদা হতে হবে।")
    user.password_hash = password_hasher.hash(payload.new_password)
    db.commit()
    return {"ok": True, "message": "পাসওয়ার্ড পরিবর্তন হয়েছে। নিরাপত্তার জন্য আবার লগইন করুন।"}


def internal_wallet_transfers_enabled():
    return os.getenv("BILPAY_INTERNAL_WALLET_TRANSFERS_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}


def internal_wallet_balance(db: Session, wallet_id: str) -> Decimal:
    credits = db.scalar(select(func.coalesce(func.sum(InternalWalletLedgerEntry.amount), 0)).where(
        InternalWalletLedgerEntry.wallet_id == wallet_id,
        InternalWalletLedgerEntry.entry_type == "CREDIT"
    ))
    debits = db.scalar(select(func.coalesce(func.sum(InternalWalletLedgerEntry.amount), 0)).where(
        InternalWalletLedgerEntry.wallet_id == wallet_id,
        InternalWalletLedgerEntry.entry_type == "DEBIT"
    ))
    balance = Decimal(str(credits or 0)) - Decimal(str(debits or 0))
    return balance.quantize(Decimal("0.01"))


def ensure_internal_wallet(db: Session, user: User) -> InternalWalletAccount:
    wallet = db.scalar(select(InternalWalletAccount).where(InternalWalletAccount.user_id == user.id))
    if wallet is not None:
        return wallet
    wallet = InternalWalletAccount(
        wallet_id="BPW-" + uuid.uuid4().hex[:20].upper(),
        user_id=user.id,
        currency="BDT",
        status="ACTIVE"
    )
    db.add(wallet)
    try:
        db.commit()
        db.refresh(wallet)
        return wallet
    except Exception:
        db.rollback()
        wallet = db.scalar(select(InternalWalletAccount).where(InternalWalletAccount.user_id == user.id))
        if wallet is None:
            raise
        return wallet


@app.post("/api/v1/admin/internal-wallet/grant")
def admin_internal_wallet_grant(
    payload: SandboxGrantRequest,
    admin: User = Depends(admin_user),
    db: Session = Depends(get_db)
):
    """Admin-only, non-redeemable test credit to the authenticated admin's own Internal Wallet."""
    sandbox_enabled()
    wallet = ensure_internal_wallet(db, admin)
    txid = "BPI-TEST-" + uuid.uuid4().hex[:20].upper()
    with db.begin():
        locked_wallet = db.scalar(
            select(InternalWalletAccount)
            .where(InternalWalletAccount.wallet_id == wallet.wallet_id)
            .with_for_update()
        )
        if locked_wallet is None or locked_wallet.status != "ACTIVE":
            raise HTTPException(status_code=409, detail="Internal Wallet সক্রিয় পাওয়া যায়নি।")
        db.add(InternalWalletTransfer(
            transaction_id=txid,
            idempotency_key="ADMIN-CREDIT-" + uuid.uuid4().hex,
            sender_wallet_id=locked_wallet.wallet_id,
            recipient_wallet_id=locked_wallet.wallet_id,
            amount=payload.amount,
            fee=Decimal("0.00"),
            status="ADMIN_TEST_CREDIT"
        ))
        db.flush()
        db.add(InternalWalletLedgerEntry(
            entry_id=uuid.uuid4().hex,
            transaction_id=txid,
            wallet_id=locked_wallet.wallet_id,
            entry_type="CREDIT",
            amount=payload.amount,
            currency="BDT"
        ))
        db.add(AdminAuditLog(
            admin_user_id=admin.id,
            action="internal_wallet_test_credit",
            target=locked_wallet.wallet_id,
            details=f"{payload.amount} BDT non-redeemable test credit; no real funds"
        ))
    new_balance = internal_wallet_balance(db, wallet.wallet_id)
    return {
        "ok": True,
        "transaction_id": txid,
        "wallet_id": wallet.wallet_id,
        "amount": str(payload.amount),
        "balance": str(new_balance),
        "currency": "BDT",
        "mode": "INTERNAL_ONLY",
        "real_money": False,
        "redeemable": False,
        "message": "শুধু পরীক্ষামূলক ব্যালেন্স যোগ হয়েছে; এটি বাস্তব বা উত্তোলনযোগ্য টাকা নয়।"
    }


def sandbox_enabled():
    if os.getenv("BILPAY_SANDBOX_LEDGER_ENABLED", "false").strip().lower() not in {"1", "true", "yes", "on"}:
        raise HTTPException(status_code=503, detail={"code":"SANDBOX_DISABLED","message":"Sandbox wallet এখনো চালু করা হয়নি।"})

class ServiceVisibilityRequest(BaseModel):
    visible: bool

@app.get("/")
def root():
    return {"name":"BilPay API","version":app.version,"status":"ready","account_registration_enabled":True,"wallet_enabled":False,"live_transactions_enabled":False}
@app.get("/health")
def health():
    return {"ok":True,"service":"bilpay-api"}
@app.get("/api/v1/status")
def status():
    return {"name":"BilPay","api_version":app.version,"status":"operational","account_registration_enabled":True,"wallet_enabled":False,"live_transactions_enabled":False,"database_enabled":True,"provider_integrations":{p["id"]:p["status"] for p in PROVIDERS},"message":"অ্যাকাউন্ট সেবা চালু আছে। বাস্তব ওয়ালেট ও পেমেন্ট চালুর আগে অনুমোদিত লেজার এবং পার্টনার API সংযোগ প্রয়োজন।"}
@app.get("/api/v1/services")
def services(db: Session = Depends(get_db)):
    configs = {x.service_id: x.visible for x in db.scalars(select(ServiceConfig)).all()}
    items = [{**item, "visible": configs.get(item["id"], True), "enabled": False} for item in SERVICES]
    return {"items": items, "live_transactions_enabled": False, "message": "সেবা তালিকায় দেখা গেলেও বাস্তব পেমেন্ট এখনো বন্ধ।"}
@app.get("/api/v1/providers")
def providers():
    return {"items":PROVIDERS,"live_transactions_enabled":False,"message":"প্রতিটি সেবার অনুমোদিত API সংযোগ সম্পন্ন হলে চালু হবে।"}

@app.post("/api/v1/auth/register", response_model=AuthOut)
def register(payload:RegisterRequest, db:Session=Depends(get_db)):
    if db.scalar(select(User).where(User.phone==payload.phone)):
        raise HTTPException(status_code=409,detail="এই মোবাইল নম্বর দিয়ে আগে অ্যাকাউন্ট খোলা হয়েছে।")
    user=User(phone=payload.phone,password_hash=password_hasher.hash(payload.password),full_name=payload.full_name.strip())
    db.add(user); db.commit(); db.refresh(user)
    return AuthOut(access_token=issue_token(user.id),user=user)

@app.post("/api/v1/auth/login", response_model=AuthOut)
def login(payload:LoginRequest, db:Session=Depends(get_db)):
    user=db.scalar(select(User).where(User.phone==payload.phone))
    if user is None or not password_hasher.verify(payload.password,user.password_hash):
        raise HTTPException(status_code=401,detail="মোবাইল নম্বর অথবা পাসওয়ার্ড সঠিক নয়।")
    return AuthOut(access_token=issue_token(user.id),user=user)

@app.get("/api/v1/auth/me",response_model=UserOut)
def me(user:User=Depends(current_user)):
    return user

@app.put("/api/v1/auth/profile", response_model=UserOut)
def update_profile(payload: ProfileUpdateRequest, user: User = Depends(current_user), db: Session = Depends(get_db)):
    name = payload.full_name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="নাম খালি রাখা যাবে না।")
    user.full_name = name
    db.commit()
    db.refresh(user)
    return user

@app.post("/api/v1/auth/change-password")
def change_password(payload: PasswordChangeRequest, user: User = Depends(current_user), db: Session = Depends(get_db)):
    if not password_hasher.verify(payload.current_password, user.password_hash):
        raise HTTPException(status_code=400, detail="বর্তমান পাসওয়ার্ড সঠিক নয়।")
    if password_hasher.verify(payload.new_password, user.password_hash):
        raise HTTPException(status_code=400, detail="নতুন পাসওয়ার্ডটি বর্তমান পাসওয়ার্ডের থেকে আলাদা হতে হবে।")
    user.password_hash = password_hasher.hash(payload.new_password)
    db.commit()
    return {"ok": True, "message": "পাসওয়ার্ড পরিবর্তন হয়েছে। নিরাপত্তার জন্য আবার লগইন করুন।"}


@app.get("/api/v1/internal-wallet/status")
def internal_wallet_status():
    return {
        "wallet_accounts_enabled": True,
        "internal_transfers_enabled": internal_wallet_transfers_enabled(),
        "live_transactions_enabled": False,
        "external_funding_enabled": False,
        "withdrawals_enabled": False,
        "mode": "INTERNAL_ONLY",
        "message": "ওয়ালেট অ্যাকাউন্ট তৈরি করা যাবে; বাস্তব টাকা জমা/উত্তোলন ও বাহ্যিক পেমেন্ট চালু নেই।"
    }


@app.get("/api/v1/internal-wallet")
def get_internal_wallet(user: User = Depends(current_user), db: Session = Depends(get_db)):
    wallet = ensure_internal_wallet(db, user)
    balance = internal_wallet_balance(db, wallet.wallet_id)
    return {
        "wallet_id": wallet.wallet_id,
        "balance": str(balance),
        "available_balance": str(balance),
        "currency": wallet.currency,
        "status": wallet.status,
        "mode": "INTERNAL_ONLY",
        "real_money": False,
        "redeemable": False,
        "funding_enabled": False,
        "withdrawals_enabled": False,
        "transfers_enabled": internal_wallet_transfers_enabled()
    }


@app.post("/api/v1/internal-wallet/transfers")
def internal_wallet_transfer(
    payload: InternalWalletTransferRequest,
    idempotency_key: str = Header(..., alias="Idempotency-Key", min_length=8, max_length=100),
    user: User = Depends(current_user),
    db: Session = Depends(get_db)
):
    if not internal_wallet_transfers_enabled():
        raise HTTPException(status_code=503, detail="Internal wallet transfer এখনো চালু করা হয়নি।")
    if payload.recipient_phone == user.phone:
        raise HTTPException(status_code=400, detail="নিজের ওয়ালেটে টাকা পাঠানো যাবে না।")

    sender_wallet = ensure_internal_wallet(db, user)
    recipient = db.scalar(select(User).where(User.phone == payload.recipient_phone))
    if recipient is None:
        raise HTTPException(status_code=404, detail="প্রাপকের BilPay অ্যাকাউন্ট পাওয়া যায়নি।")
    recipient_wallet = ensure_internal_wallet(db, recipient)

    existing = db.scalar(select(InternalWalletTransfer).where(
        InternalWalletTransfer.idempotency_key == idempotency_key
    ))
    if existing is not None:
        if (existing.sender_wallet_id != sender_wallet.wallet_id or
            existing.recipient_wallet_id != recipient_wallet.wallet_id or
            Decimal(existing.amount) != payload.amount):
            raise HTTPException(status_code=409, detail="এই Idempotency-Key আগে অন্য অনুরোধে ব্যবহার হয়েছে।")
        return {
            "transaction_id": existing.transaction_id,
            "status": existing.status,
            "amount": str(existing.amount),
            "fee": str(existing.fee),
            "mode": "INTERNAL_ONLY",
            "real_money": False,
            "message": "আগের লেনদেনের ফলাফল ফেরত দেওয়া হয়েছে।"
        }

    db.commit()
    try:
        with db.begin():
            locked = db.scalars(select(InternalWalletAccount).where(
                InternalWalletAccount.wallet_id.in_([sender_wallet.wallet_id, recipient_wallet.wallet_id])
            ).order_by(InternalWalletAccount.wallet_id).with_for_update()).all()
            wallet_map = {item.wallet_id: item for item in locked}
            sender_locked = wallet_map.get(sender_wallet.wallet_id)
            recipient_locked = wallet_map.get(recipient_wallet.wallet_id)
            if sender_locked is None or recipient_locked is None:
                raise HTTPException(status_code=409, detail="ওয়ালেট অ্যাকাউন্ট পাওয়া যায়নি।")
            if sender_locked.status != "ACTIVE" or recipient_locked.status != "ACTIVE":
                raise HTTPException(status_code=403, detail="একটি ওয়ালেট বর্তমানে লেনদেনের জন্য সক্রিয় নয়।")
            current_balance = internal_wallet_balance(db, sender_locked.wallet_id)
            if current_balance < payload.amount:
                raise HTTPException(status_code=400, detail="পর্যাপ্ত ব্যালেন্স নেই। কোনো টাকা কাটা হয়নি।")
            transaction_id = "BPI-" + uuid.uuid4().hex[:24].upper()
            db.add(InternalWalletTransfer(
                transaction_id=transaction_id,
                idempotency_key=idempotency_key,
                sender_wallet_id=sender_locked.wallet_id,
                recipient_wallet_id=recipient_locked.wallet_id,
                amount=payload.amount,
                fee=Decimal("0.00"),
                status="POSTED"
            ))
            db.flush()
            db.add_all([
                InternalWalletLedgerEntry(
                    entry_id=uuid.uuid4().hex,
                    transaction_id=transaction_id,
                    wallet_id=sender_locked.wallet_id,
                    entry_type="DEBIT",
                    amount=payload.amount,
                    currency="BDT"
                ),
                InternalWalletLedgerEntry(
                    entry_id=uuid.uuid4().hex,
                    transaction_id=transaction_id,
                    wallet_id=recipient_locked.wallet_id,
                    entry_type="CREDIT",
                    amount=payload.amount,
                    currency="BDT"
                )
            ])
        return {
            "transaction_id": transaction_id,
            "status": "POSTED",
            "amount": str(payload.amount),
            "fee": "0.00",
            "mode": "INTERNAL_ONLY",
            "real_money": False,
            "message": "অভ্যন্তরীণ লেনদেন সম্পন্ন হয়েছে।"
        }
    except IntegrityError:
        db.rollback()
        existing = db.scalar(select(InternalWalletTransfer).where(
            InternalWalletTransfer.idempotency_key == idempotency_key
        ))
        if existing is not None and existing.sender_wallet_id == sender_wallet.wallet_id and existing.recipient_wallet_id == recipient_wallet.wallet_id and Decimal(existing.amount) == payload.amount:
            return {
                "transaction_id": existing.transaction_id,
                "status": existing.status,
                "amount": str(existing.amount),
                "fee": str(existing.fee),
                "mode": "INTERNAL_ONLY",
                "real_money": False,
                "message": "আগের লেনদেনের ফলাফল ফেরত দেওয়া হয়েছে।"
            }
        raise HTTPException(status_code=409, detail="এই Idempotency-Key ইতিমধ্যে ব্যবহার হয়েছে।")
    except Exception:
        db.rollback()
        raise


@app.get("/api/v1/internal-wallet/transactions")
def internal_wallet_transactions(user: User = Depends(current_user), db: Session = Depends(get_db), limit: int = 20):
    limit = max(1, min(limit, 100))
    wallet = ensure_internal_wallet(db, user)
    rows = db.scalars(select(InternalWalletTransfer).where(
        (InternalWalletTransfer.sender_wallet_id == wallet.wallet_id) |
        (InternalWalletTransfer.recipient_wallet_id == wallet.wallet_id)
    ).order_by(InternalWalletTransfer.created_at.desc()).limit(limit)).all()
    return {"items": [{
        "transaction_id": row.transaction_id,
        "direction": "CREDIT" if row.status == "ADMIN_TEST_CREDIT" else ("DEBIT" if row.sender_wallet_id == wallet.wallet_id else "CREDIT"),
        "amount": str(row.amount),
        "fee": str(row.fee),
        "status": row.status,
        "created_at": row.created_at.isoformat()
    } for row in rows], "mode": "INTERNAL_ONLY", "real_money": False}



@app.get("/api/v1/sandbox/status")
def sandbox_status():
    enabled = os.getenv("BILPAY_SANDBOX_LEDGER_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
    return {"sandbox_enabled": enabled, "live_wallet_enabled": False, "live_transactions_enabled": False,
            "real_money": False, "redeemable": False, "message": "Sandbox test balance বাস্তব টাকা নয়; উত্তোলন বা redeem করা যাবে না।"}

@app.get("/api/v1/sandbox/wallet")
def sandbox_wallet(user: User = Depends(current_user), db: Session = Depends(get_db)):
    sandbox_enabled()
    wallet = db.scalar(select(SandboxWallet).where(SandboxWallet.user_id == user.id, SandboxWallet.mode == "SANDBOX"))
    balance = wallet.balance if wallet else Decimal("0.00")
    return {"balance": str(balance), "currency":"BDT", "mode":"SANDBOX", "real_money":False, "redeemable":False}

@app.post("/api/v1/admin/sandbox/grant")
def sandbox_grant(payload: SandboxGrantRequest, admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    # Credits are restricted to the authenticated admin's own sandbox wallet.
    sandbox_enabled()
    db.commit()
    with db.begin():
        wallet = db.scalar(select(SandboxWallet).where(SandboxWallet.user_id == admin.id).with_for_update())
        if wallet is None:
            wallet = SandboxWallet(user_id=admin.id, balance=Decimal("0.00"), mode="SANDBOX")
            db.add(wallet)
            db.flush()
        txid = "SBX-" + uuid.uuid4().hex[:24].upper()
        wallet.balance = Decimal(wallet.balance) + payload.amount
        db.add(SandboxLedgerEntry(
            entry_id=uuid.uuid4().hex, transaction_id=txid, user_id=admin.id,
            amount=payload.amount, entry_type="TEST_CREDIT", mode="SANDBOX"
        ))
        db.add(AdminAuditLog(admin_user_id=admin.id, action="admin_self_sandbox_credit", target=admin.phone,
                             details=f"{payload.amount} BDT non-redeemable admin-only sandbox credit"))
    return {"transaction_id":txid, "amount":str(payload.amount), "mode":"SANDBOX",
            "credited_account":"admin_self", "maximum_single_credit":"1000000.00",
            "real_money":False, "redeemable":False,
            "message":"শুধু অ্যাডমিনের নিজস্ব পরীক্ষামূলক ওয়ালেটে কাল্পনিক ব্যালেন্স যোগ হয়েছে; বাস্তব টাকা নয়।"}

@app.post("/api/v1/sandbox/transfers/internal")
def sandbox_internal_transfer(payload: SandboxTransferRequest, idempotency_key: str = Header(..., alias="Idempotency-Key", min_length=8, max_length=100),
                              user: User = Depends(current_user), db: Session = Depends(get_db)):
    sandbox_enabled()
    if not password_hasher.verify(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="পাসওয়ার্ড সঠিক নয়।")
    if user.verification_status != "APPROVED":
        raise HTTPException(status_code=403, detail="NID যাচাই সম্পন্ন না হওয়া পর্যন্ত Send Money ব্যবহার করা যাবে না।")
    recipient = db.scalar(select(User).where(User.phone == payload.recipient_phone))
    if recipient is None:
        raise HTTPException(status_code=404, detail="প্রাপকের BilPay অ্যাকাউন্ট পাওয়া যায়নি।")
    if recipient.id == user.id:
        raise HTTPException(status_code=400, detail="নিজের অ্যাকাউন্টে Send Money করা যাবে না।")

    def replay_or_conflict():
        existing = db.scalar(select(SandboxTransfer).where(SandboxTransfer.idempotency_key == idempotency_key))
        if existing is None:
            raise HTTPException(status_code=409, detail="অনুরোধটি একই সময়ে জমা হয়েছে; ব্যালেন্স আবার যাচাই করে চেষ্টা করুন।")
        if existing.sender_id != user.id or existing.recipient_id != recipient.id or existing.amount != payload.amount:
            raise HTTPException(status_code=409, detail="এই Idempotency-Key আগে অন্য অনুরোধে ব্যবহৃত হয়েছে।")
        return {"transaction_id":existing.transaction_id, "amount":str(existing.amount), "fee":"0.00",
                "recipient_credit":str(existing.amount), "status":existing.status, "mode":"SANDBOX",
                "real_money":False, "redeemable":False}

    existing = db.scalar(select(SandboxTransfer).where(SandboxTransfer.idempotency_key == idempotency_key))
    if existing:
        return replay_or_conflict()

    db.commit()
    try:
        with db.begin():
            locked_wallets = db.scalars(select(SandboxWallet).where(
                SandboxWallet.user_id.in_(sorted([user.id, recipient.id])),
                SandboxWallet.mode == "SANDBOX"
            ).order_by(SandboxWallet.user_id).with_for_update()).all()
            wallet_map = {wallet.user_id: wallet for wallet in locked_wallets}
            sender_wallet = wallet_map.get(user.id)
            recipient_wallet = wallet_map.get(recipient.id)

            if sender_wallet is None or Decimal(sender_wallet.balance) < payload.amount:
                raise HTTPException(status_code=400, detail="Sandbox ব্যালেন্স পর্যাপ্ত নয়।")

            if recipient_wallet is None:
                recipient_wallet = SandboxWallet(user_id=recipient.id, balance=Decimal("0.00"), mode="SANDBOX")
                try:
                    with db.begin_nested():
                        db.add(recipient_wallet)
                        db.flush()
                except IntegrityError:
                    recipient_wallet = db.scalar(select(SandboxWallet).where(
                        SandboxWallet.user_id == recipient.id, SandboxWallet.mode == "SANDBOX"
                    ).with_for_update())
                    if recipient_wallet is None:
                        raise

            txid = "SBX-" + uuid.uuid4().hex[:24].upper()
            sender_wallet.balance = Decimal(sender_wallet.balance) - payload.amount
            recipient_wallet.balance = Decimal(recipient_wallet.balance) + payload.amount
            db.add(SandboxTransfer(transaction_id=txid, idempotency_key=idempotency_key, sender_id=user.id,
                                   recipient_id=recipient.id, amount=payload.amount, fee=Decimal("0.00"),
                                   status="POSTED", mode="SANDBOX"))
            db.add_all([
                SandboxLedgerEntry(entry_id=uuid.uuid4().hex, transaction_id=txid, user_id=user.id,
                                   amount=-payload.amount, entry_type="TRANSFER_DEBIT", mode="SANDBOX"),
                SandboxLedgerEntry(entry_id=uuid.uuid4().hex, transaction_id=txid, user_id=recipient.id,
                                   amount=payload.amount, entry_type="TRANSFER_CREDIT", mode="SANDBOX")
            ])
    except IntegrityError:
        db.rollback()
        return replay_or_conflict()

    return {"transaction_id":txid, "amount":str(payload.amount), "fee":"0.00",
            "recipient_credit":str(payload.amount), "status":"POSTED", "mode":"SANDBOX",
            "real_money":False, "redeemable":False, "message":"পরীক্ষামূলক Send Money সফল; কোনো বাস্তব টাকা স্থানান্তর হয়নি।"}

@app.get("/api/v1/sandbox/transactions")
def sandbox_history(user: User = Depends(current_user), db: Session = Depends(get_db), limit: int = 20):
    sandbox_enabled()
    limit = max(1, min(limit, 100))
    rows = db.scalars(select(SandboxTransfer).where(
        (SandboxTransfer.sender_id == user.id) | (SandboxTransfer.recipient_id == user.id)
    ).order_by(SandboxTransfer.created_at.desc()).limit(limit)).all()
    items = []
    for row in rows:
        outgoing = row.sender_id == user.id
        counterparty = db.get(User, row.recipient_id if outgoing else row.sender_id)
        transfer_type = "FUND_TRANSFER" if row.idempotency_key.startswith("FUND_TRANSFER-") else "SEND_MONEY"
        items.append({
            "transaction_id": row.transaction_id,
            "amount": str(row.amount),
            "fee": "0.00",
            "direction": "OUT" if outgoing else "IN",
            "recipient_phone": counterparty.phone if outgoing and counterparty else "",
            "sender_phone": counterparty.phone if not outgoing and counterparty else "",
            "transaction_type": transfer_type,
            "status": row.status,
            "created_at": row.created_at.isoformat() if row.created_at else "",
            "mode": "SANDBOX",
            "real_money": False
        })
    return {"items": items}


@app.get("/api/v1/wallet")
def get_wallet(user:User=Depends(current_user),db:Session=Depends(get_db)):
    # No wallet is exposed unless a future approved real ledger is explicitly enabled.
    if os.getenv("BILPAY_LIVE_LEDGER_ENABLED", "false").strip().lower() not in {"1","true","yes","on"}:
        raise HTTPException(status_code=503, detail={
            "code":"LIVE_LEDGER_NOT_CONFIGURED",
            "message":"বাস্তব ওয়ালেট এখনো চালু হয়নি। কোনো ডেমো বা কাল্পনিক ব্যালেন্স দেখানো হবে না।"
        })
    wallet=db.scalar(select(Wallet).where(Wallet.user_id==user.id, Wallet.mode=="LIVE"))
    if wallet is None:
        raise HTTPException(status_code=404, detail="এই অ্যাকাউন্টের বাস্তব ওয়ালেট এখনো তৈরি হয়নি।")
    return {"wallet_id":wallet.id,"balance":str(wallet.balance),"currency":wallet.currency,"mode":"LIVE","real_money":True}

@app.get("/api/v1/transactions")
def history(user:User=Depends(current_user),db:Session=Depends(get_db),limit:int=20):
    limit=max(1,min(limit,100))
    rows=db.scalars(select(Transaction).where(Transaction.user_id==user.id, Transaction.mode=="LIVE").order_by(Transaction.created_at.desc()).limit(limit)).all()
    return {"items":[{"transaction_id":r.transaction_id,"service_id":r.service_id,"provider_id":r.provider_id,"amount":str(r.amount),"currency":r.currency,"status":r.status,"mode":r.mode,"created_at":r.created_at.isoformat()} for r in rows]}

@app.get("/api/v1/admin/services")
def admin_services(admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    configs = {x.service_id: x.visible for x in db.scalars(select(ServiceConfig)).all()}
    record_admin_action(db, admin, "view_services", "service_catalogue", "Viewed service visibility settings")
    return {"items": [{**item, "visible": configs.get(item["id"], True), "enabled": False} for item in SERVICES],
            "live_transactions_enabled": False,
            "message": "অ্যাডমিন কেবল তালিকায় সেবা দেখানো বা লুকানোর নিয়ন্ত্রণ পান; বাস্তব পেমেন্ট চালু করতে পারেন না।"}

@app.put("/api/v1/admin/services/{service_id}")
def update_service_visibility(service_id: str, payload: ServiceVisibilityRequest,
                              admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    item = next((x for x in SERVICES if x["id"] == service_id), None)
    if item is None:
        raise HTTPException(status_code=404, detail="সেবা পাওয়া যায়নি।")
    config = db.get(ServiceConfig, service_id)
    if config is None:
        config = ServiceConfig(service_id=service_id, visible=payload.visible)
        db.add(config)
    else:
        config.visible = payload.visible
    db.commit()
    record_admin_action(db, admin, "update_service_visibility", service_id,
                        "visible=" + str(payload.visible).lower())
    return {"service_id": service_id, "visible": config.visible, "enabled": False,
            "live_transactions_enabled": False,
            "message": "সেবার তালিকায় প্রদর্শনের অবস্থা আপডেট হয়েছে; বাস্তব পেমেন্ট বন্ধ আছে।"}

@app.get("/api/v1/admin/overview")
def admin_overview(admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    total_users = db.scalar(select(func.count()).select_from(User)) or 0
    live_rows = select(Transaction).where(Transaction.mode == "LIVE")
    total_transactions = db.scalar(select(func.count()).select_from(live_rows.subquery())) or 0
    successful_transactions = db.scalar(select(func.count()).select_from(Transaction).where(Transaction.mode == "LIVE", Transaction.status == "success")) or 0
    failed_transactions = db.scalar(select(func.count()).select_from(Transaction).where(Transaction.mode == "LIVE", Transaction.status == "failed")) or 0
    record_admin_action(db, admin, "view_overview", "dashboard", "Read dashboard totals")
    return {
        "mode": "ADMIN_READ_ONLY",
        "total_users": total_users,
        "total_transactions": total_transactions,
        "successful_transactions": successful_transactions,
        "failed_transactions": failed_transactions,
        "live_transactions_enabled": False,
        "message": "এটি প্রশাসনিক পর্যবেক্ষণ; এখান থেকে বাস্তব অর্থ লেনদেন করা যায় না।"
    }

@app.get("/api/v1/admin/nid/pending")
def admin_pending_nid(admin: User = Depends(admin_user), db: Session = Depends(get_db), limit: int = 50):
    limit = max(1, min(limit, 100))
    rows = db.scalars(select(User).where(User.verification_status == "PENDING").order_by(User.created_at.asc()).limit(limit)).all()
    items = []
    for item in rows:
        try:
            nid_value = decrypt_nid(item.nid_ciphertext) if item.nid_ciphertext else ""
        except Exception:
            nid_value = ""
        items.append({"user_id": item.id, "phone": item.phone, "full_name": item.full_name,
                      "nid_number": nid_value, "verification_status": item.verification_status,
                      "created_at": item.created_at.isoformat()})
    record_admin_action(db, admin, "view_pending_nid", "nid", f"Viewed {len(items)} pending NID submissions")
    return {"items": items, "manual_review_only": True}

@app.post("/api/v1/admin/nid/{user_id}/review")
def admin_review_nid(user_id: int, payload: NIDReviewRequest, admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="অ্যাকাউন্ট পাওয়া যায়নি।")
    if target.verification_status != "PENDING":
        raise HTTPException(status_code=409, detail="এই NID আবেদনটি আগে পর্যালোচনা করা হয়েছে।")
    target.verification_status = payload.decision
    target.verification_reviewed_at = datetime.now(timezone.utc)
    target.verification_reviewer_id = admin.id
    target.verification_note = payload.note.strip()
    db.add(AdminAuditLog(admin_user_id=admin.id, action="nid_" + payload.decision.lower(),
                         target=str(target.id), details="Manual NID review; note=" + payload.note.strip()[:180]))
    db.commit()
    return {"user_id": target.id, "verification_status": target.verification_status,
            "reviewed_at": target.verification_reviewed_at.isoformat(), "manual_review_only": True}

@app.get("/api/v1/admin/users")
def admin_users(admin: User = Depends(admin_user), db: Session = Depends(get_db), limit: int = 50):
    limit = max(1, min(limit, 100))
    rows = db.scalars(select(User).order_by(User.created_at.desc()).limit(limit)).all()
    record_admin_action(db, admin, "view_users", "users", f"Viewed up to {limit} users")
    return {"items": [{"id": u.id, "phone": u.phone, "full_name": u.full_name, "created_at": u.created_at.isoformat()} for u in rows]}

@app.get("/api/v1/admin/transactions")
def admin_transactions(admin: User = Depends(admin_user), db: Session = Depends(get_db), limit: int = 50):
    limit = max(1, min(limit, 100))
    rows = db.execute(select(Transaction, User.phone).join(User, Transaction.user_id == User.id).where(Transaction.mode == "LIVE").order_by(Transaction.created_at.desc()).limit(limit)).all()
    record_admin_action(db, admin, "view_transactions", "transactions", f"Viewed up to {limit} transactions")
    return {"items": [{"transaction_id": t.transaction_id, "user_phone": phone, "service_id": t.service_id, "provider_id": t.provider_id, "amount": str(t.amount), "currency": t.currency, "status": t.status, "mode": t.mode, "created_at": t.created_at.isoformat()} for t, phone in rows]}

@app.get("/api/v1/admin/audit")
def admin_audit(admin: User = Depends(admin_user), db: Session = Depends(get_db), limit: int = 50):
    limit = max(1, min(limit, 100))
    record_admin_action(db, admin, "view_audit_log", "audit", f"Viewed up to {limit} audit entries")
    rows = db.scalars(select(AdminAuditLog).order_by(AdminAuditLog.created_at.desc()).limit(limit)).all()
    return {"items": [{"id": x.id, "admin_user_id": x.admin_user_id, "action": x.action, "target": x.target, "details": x.details, "created_at": x.created_at.isoformat()} for x in rows]}


def eps_sandbox_config():
    keys = ["EPS_SANDBOX_MERCHANT_ID", "EPS_SANDBOX_STORE_ID", "EPS_SANDBOX_USERNAME",
            "EPS_SANDBOX_PASSWORD", "EPS_SANDBOX_HASH_KEY"]
    values = {key: os.getenv(key, "").strip() for key in keys}
    missing = [key for key, value in values.items() if not value]
    if missing:
        raise HTTPException(status_code=503, detail={"code":"EPS_SANDBOX_NOT_CONFIGURED",
            "message":"EPS Sandbox credentials Render Environment-এ নিরাপদে সেট করা হয়নি।",
            "missing":missing})
    return values

def eps_hash(message: str, hash_key: str) -> str:
    # EPS guide: UTF-8 HashKey -> HMAC-SHA512(message/UserID) -> Base64.
    digest = hmac.new(hash_key.encode("utf-8"), message.encode("utf-8"), hashlib.sha512).digest()
    return base64.b64encode(digest).decode("ascii")

def eps_post_json(url: str, payload: dict, headers: dict):
    try:
        with httpx.Client(timeout=httpx.Timeout(20.0, connect=8.0)) as client:
            response = client.post(url, json=payload, headers=headers)
            response.raise_for_status()
            return response.json()
    except httpx.HTTPStatusError as exc:
        raise HTTPException(status_code=502, detail={"code":"EPS_UPSTREAM_HTTP_ERROR",
            "message":"EPS Sandbox API অনুরোধ গ্রহণ করেনি।","upstream_status":exc.response.status_code})
    except (httpx.HTTPError, ValueError):
        raise HTTPException(status_code=502, detail={"code":"EPS_UPSTREAM_UNAVAILABLE",
            "message":"EPS Sandbox API-তে সংযোগ বা response যাচাই করা যায়নি।"})

def eps_get_json(url: str, headers: dict):
    try:
        with httpx.Client(timeout=httpx.Timeout(20.0, connect=8.0)) as client:
            response = client.get(url, headers=headers)
            response.raise_for_status()
            return response.json()
    except httpx.HTTPStatusError as exc:
        raise HTTPException(status_code=502, detail={"code":"EPS_UPSTREAM_HTTP_ERROR",
            "message":"EPS Sandbox status API অনুরোধ গ্রহণ করেনি।","upstream_status":exc.response.status_code})
    except (httpx.HTTPError, ValueError):
        raise HTTPException(status_code=502, detail={"code":"EPS_UPSTREAM_UNAVAILABLE",
            "message":"EPS Sandbox status response যাচাই করা যায়নি।"})

@app.get("/api/v1/eps/sandbox/return/{result}")
def eps_sandbox_return(result: str):
    allowed = {"success", "fail", "cancel"}
    if result not in allowed:
        raise HTTPException(status_code=404, detail="Unknown EPS return state")
    return {"provider":"EPS", "environment":"SANDBOX", "return_state":result.upper(),
            "message":"Browser return received. Verify the merchant transaction on the server before showing any wallet credit.",
            "real_money":False, "wallet_credited":False}

@app.get("/api/v1/eps/sandbox/status")
def eps_sandbox_status():
    keys = ["EPS_SANDBOX_MERCHANT_ID", "EPS_SANDBOX_STORE_ID", "EPS_SANDBOX_USERNAME",
            "EPS_SANDBOX_PASSWORD", "EPS_SANDBOX_HASH_KEY"]
    configured = all(os.getenv(key, "").strip() for key in keys)
    return {"provider":"EPS","environment":"SANDBOX","credentials_configured":configured,
            "payment_initiation_enabled":configured,"live_transactions_enabled":False,
            "real_money":False,"wallet_credit":"EPS verified sandbox transactions only"}

@app.post("/api/v1/eps/sandbox/initiate")
def eps_sandbox_initiate(payload: EPSSandboxTopupRequest, request: Request,
                         user: User = Depends(current_user), db: Session = Depends(get_db)):
    sandbox_enabled()
    cfg = eps_sandbox_config()
    if not os.getenv("EPS_SANDBOX_SUCCESS_URL") or not os.getenv("EPS_SANDBOX_FAIL_URL") or not os.getenv("EPS_SANDBOX_CANCEL_URL"):
        raise HTTPException(status_code=503, detail={"code":"EPS_RETURN_URLS_MISSING",
            "message":"EPS Sandbox success/fail/cancel return URL Render Environment-এ সেট করতে হবে।"})
    merchant_txn = str(uuid.uuid4().int)[:30]
    order_id = "BPAY-" + uuid.uuid4().hex[:20].upper()
    row = EPSPayment(merchant_transaction_id=merchant_txn, customer_order_id=order_id,
                     user_id=user.id, amount=payload.amount, status="CREATED")
    db.add(row)
    db.commit()
    try:
        token_data = eps_post_json("https://sandboxpgapi.eps.com.bd/v1/Auth/GetToken",
            {"userName":cfg["EPS_SANDBOX_USERNAME"],"password":cfg["EPS_SANDBOX_PASSWORD"]},
            {"x-hash":eps_hash(cfg["EPS_SANDBOX_USERNAME"],cfg["EPS_SANDBOX_HASH_KEY"])})
        token = token_data.get("token") if isinstance(token_data,dict) else None
        if not token:
            raise HTTPException(status_code=502, detail={"code":"EPS_TOKEN_FAILED",
                "message":"EPS Sandbox Token পাওয়া যায়নি।","eps_error_code":token_data.get("errorCode") if isinstance(token_data,dict) else None})
        customer_ip = request.client.host if request.client else "127.0.0.1"
        init_body = {
            "merchantId":cfg["EPS_SANDBOX_MERCHANT_ID"],"storeId":cfg["EPS_SANDBOX_STORE_ID"],
            "CustomerOrderId":order_id,"merchantTransactionId":merchant_txn,
            "transactionTypeId":2,"financialEntityId":0,"transitionStatusId":0,
            "totalAmount":float(payload.amount),"ipAddress":customer_ip,"version":"1",
            "successUrl":os.getenv("EPS_SANDBOX_SUCCESS_URL"),"failUrl":os.getenv("EPS_SANDBOX_FAIL_URL"),
            "cancelUrl":os.getenv("EPS_SANDBOX_CANCEL_URL"),
            "customerName":payload.customer_name,"customerEmail":payload.customer_email,
            "CustomerAddress":payload.customer_address,"CustomerAddress2":"",
            "CustomerCity":payload.customer_city,"CustomerState":payload.customer_state,
            "CustomerPostcode":payload.customer_postcode,"CustomerCountry":payload.customer_country,
            "CustomerPhone":user.phone,"ShippingMethod":"NO","NoOfItem":"1",
            "ProductName":"BPay Wallet Sandbox Top-up","ProductProfile":"general",
            "ProductCategory":"Digital Service","ProductList":[{"ProductName":"BPay Wallet Sandbox Top-up",
                "NoOfItem":"1","ProductProfile":"general","ProductCategory":"Digital Service",
                "ProductPrice":str(payload.amount)}]
        }
        init_data = eps_post_json("https://sandboxpgapi.eps.com.bd/v1/EPSEngine/InitializeEPS",
            init_body,{"x-hash":eps_hash(merchant_txn,cfg["EPS_SANDBOX_HASH_KEY"]),
                       "Authorization":"Bearer "+token})
        redirect_url = init_data.get("RedirectURL") if isinstance(init_data,dict) else None
        eps_txn_id = init_data.get("TransactionId") if isinstance(init_data,dict) else None
        if not redirect_url or not eps_txn_id:
            raise HTTPException(status_code=502, detail={"code":"EPS_INITIALIZE_FAILED",
                "message":"EPS checkout URL তৈরি হয়নি।","eps_error_code":init_data.get("ErrorCode") if isinstance(init_data,dict) else None})
        row = db.scalar(select(EPSPayment).where(EPSPayment.merchant_transaction_id==merchant_txn))
        row.eps_transaction_id=str(eps_txn_id)
        row.redirect_url=str(redirect_url)
        row.status="INITIATED"
        db.commit()
        return {"provider":"EPS","environment":"SANDBOX","merchant_transaction_id":merchant_txn,
                "customer_order_id":order_id,"redirect_url":redirect_url,"status":"PENDING",
                "real_money":False,"message":"EPS Sandbox checkout তৈরি হয়েছে; সফলতা যাচাইয়ের পরই Sandbox balance credit হবে।"}
    except Exception:
        db.rollback()
        row = db.scalar(select(EPSPayment).where(EPSPayment.merchant_transaction_id==merchant_txn))
        if row:
            row.status="INITIATION_FAILED"
            db.commit()
        raise

@app.post("/api/v1/eps/sandbox/verify/{merchant_transaction_id}")
def eps_sandbox_verify(merchant_transaction_id: str, user: User = Depends(current_user),
                       db: Session = Depends(get_db)):
    sandbox_enabled()
    cfg = eps_sandbox_config()
    db.commit()
    with db.begin():
        row = db.scalar(select(EPSPayment).where(
            EPSPayment.merchant_transaction_id==merchant_transaction_id,
            EPSPayment.user_id==user.id).with_for_update())
        if row is None:
            raise HTTPException(status_code=404, detail="EPS Sandbox transaction পাওয়া যায়নি।")
        if row.credited_at is not None:
            wallet = db.scalar(select(SandboxWallet).where(SandboxWallet.user_id==user.id))
            return {"status":"SUCCESS","already_credited":True,
                    "balance":str(wallet.balance if wallet else Decimal("0.00")),
                    "mode":"SANDBOX","real_money":False,"redeemable":False}
        if row.status in {"CREATED","INITIATION_FAILED"} or not row.eps_transaction_id:
            raise HTTPException(status_code=409, detail={"code":"EPS_NOT_INITIALIZED","message":"EPS checkout initialize হয়নি।"})
        token_data = eps_post_json("https://sandboxpgapi.eps.com.bd/v1/Auth/GetToken",
            {"userName":cfg["EPS_SANDBOX_USERNAME"],"password":cfg["EPS_SANDBOX_PASSWORD"]},
            {"x-hash":eps_hash(cfg["EPS_SANDBOX_USERNAME"],cfg["EPS_SANDBOX_HASH_KEY"])})
        token = token_data.get("token") if isinstance(token_data,dict) else None
        if not token:
            raise HTTPException(status_code=502, detail={"code":"EPS_TOKEN_FAILED","message":"EPS verification token পাওয়া যায়নি।"})
        verify_url=("https://sandboxpgapi.eps.com.bd/v1/EPSEngine/CheckMerchantTransactionStatus"
                    "?merchantTransactionId="+merchant_transaction_id)
        verified=eps_get_json(verify_url,{"x-hash":eps_hash(merchant_transaction_id,cfg["EPS_SANDBOX_HASH_KEY"]),
                                          "Authorization":"Bearer "+token})
        eps_status=str(verified.get("Status","")).strip().lower() if isinstance(verified,dict) else ""
        try:
            verified_amount=Decimal(str(verified.get("TotalAmount","0")))
        except Exception:
            verified_amount=Decimal("0")
        verified_id=str(verified.get("MerchantTransactionId","")) if isinstance(verified,dict) else ""
        if eps_status != "success" or verified_id != merchant_transaction_id or verified_amount != Decimal(row.amount):
            row.status="PENDING" if eps_status not in {"failed","cancel","cancelled"} else "FAILED"
            db.flush()
            return {"status":row.status,"credited":False,"mode":"SANDBOX","real_money":False,
                    "message":"EPS সফলতা, transaction ID এবং amount পুরোপুরি মেলেনি; কোনো balance credit হয়নি।"}
        wallet=db.scalar(select(SandboxWallet).where(SandboxWallet.user_id==user.id).with_for_update())
        if wallet is None:
            wallet=SandboxWallet(user_id=user.id,balance=Decimal("0.00"),mode="SANDBOX")
            db.add(wallet)
            db.flush()
        wallet.balance=Decimal(wallet.balance)+Decimal(row.amount)
        row.status="SUCCESS"
        row.credited_at=datetime.now(timezone.utc)
        db.add(SandboxLedgerEntry(entry_id=uuid.uuid4().hex,transaction_id=merchant_transaction_id,
            user_id=user.id,amount=row.amount,entry_type="EPS_TEST_CREDIT",mode="SANDBOX"))
        db.add(AdminAuditLog(admin_user_id=user.id,action="eps_sandbox_verified_credit",
            target=merchant_transaction_id,details=f"EPS verified sandbox credit {row.amount} BDT"))
        db.flush()
        return {"status":"SUCCESS","credited":True,"amount":str(row.amount),
                "balance":str(wallet.balance),"mode":"SANDBOX","real_money":False,"redeemable":False}

@app.post("/api/v1/payments/initiate")
def initiate_payment(payload:PaymentIntentRequest,user:User=Depends(current_user)):
    if not any(x["id"]==payload.service_id for x in SERVICES): raise HTTPException(status_code=404,detail="অজানা সেবা")
    provider=next((x for x in PROVIDERS if x["id"]==payload.provider_id),None)
    if provider is None: raise HTTPException(status_code=404,detail="অজানা পেমেন্ট প্রোভাইডার")
    raise HTTPException(status_code=503,detail={"code":"PROVIDER_API_NOT_CONFIGURED","message":"এই প্রোভাইডারের অনুমোদিত API এখনো সংযুক্ত হয়নি। কোনো টাকা কাটা হয়নি।","provider":provider["id"]})
