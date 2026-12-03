"""Database models (SQLAlchemy 2). Tables follow the owner-approved vendor design (docs/DATABASE_DESIGN.md)."""
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


def now() -> datetime:
    return datetime.utcnow()


class Audit:
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)
    updated_by: Mapped[int | None] = mapped_column(Integer, nullable=True)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(60), unique=True)
    display_name: Mapped[str] = mapped_column(String(100), default="")
    role: Mapped[str] = mapped_column(String(30), default="admin")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class LookupValue(Base):
    __tablename__ = "lookup_values"
    __table_args__ = (UniqueConstraint("list_key", "label", "parent_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    list_key: Mapped[str] = mapped_column(String(40), index=True)
    label: Mapped[str] = mapped_column(String(200))
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("lookup_values.id"), nullable=True)
    code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class LookupAlias(Base):
    __tablename__ = "lookup_aliases"
    __table_args__ = (UniqueConstraint("list_key", "alias_key"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    list_key: Mapped[str] = mapped_column(String(40))
    lookup_value_id: Mapped[int] = mapped_column(ForeignKey("lookup_values.id"))
    alias: Mapped[str] = mapped_column(String(200))
    alias_key: Mapped[str] = mapped_column(String(200))


class Vendor(Audit, Base):
    __tablename__ = "vendors"
    id: Mapped[int] = mapped_column(primary_key=True)
    vendor_code: Mapped[str | None] = mapped_column(String(20), unique=True, nullable=True)
    legal_name: Mapped[str] = mapped_column(String(300))
    trade_name: Mapped[str | None] = mapped_column(String(300), nullable=True)
    entity_type: Mapped[str | None] = mapped_column(String(20), nullable=True)  # legal / person
    national_id: Mapped[str | None] = mapped_column(String(20), unique=True, nullable=True)
    registration_no: Mapped[str | None] = mapped_column(String(40), nullable=True)
    economic_code: Mapped[str | None] = mapped_column(String(20), nullable=True)
    activity_type_id: Mapped[int | None] = mapped_column(ForeignKey("lookup_values.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # active / pending / inactive / blocked
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    addresses: Mapped[list["VendorAddress"]] = relationship(back_populates="vendor", cascade="all, delete-orphan")
    people: Mapped[list["VendorPerson"]] = relationship(back_populates="vendor", cascade="all, delete-orphan")
    contacts: Mapped[list["VendorContact"]] = relationship(back_populates="vendor", cascade="all, delete-orphan")
    bank_accounts: Mapped[list["VendorBankAccount"]] = relationship(back_populates="vendor", cascade="all, delete-orphan")


class VendorAddress(Audit, Base):
    __tablename__ = "vendor_addresses"
    id: Mapped[int] = mapped_column(primary_key=True)
    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id"), index=True)
    address_type_id: Mapped[int | None] = mapped_column(ForeignKey("lookup_values.id"), nullable=True)
    province_id: Mapped[int | None] = mapped_column(ForeignKey("lookup_values.id"), nullable=True)
    city_id: Mapped[int | None] = mapped_column(ForeignKey("lookup_values.id"), nullable=True)
    postal_code: Mapped[str | None] = mapped_column(String(10), nullable=True)
    address_line: Mapped[str] = mapped_column(Text)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    vendor: Mapped[Vendor] = relationship(back_populates="addresses")


class VendorPerson(Audit, Base):
    __tablename__ = "vendor_people"
    id: Mapped[int] = mapped_column(primary_key=True)
    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id"), index=True)
    full_name: Mapped[str] = mapped_column(String(200))
    role_id: Mapped[int | None] = mapped_column(ForeignKey("lookup_values.id"), nullable=True)
    gender: Mapped[str | None] = mapped_column(String(10), nullable=True)
    is_primary_contact: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    vendor: Mapped[Vendor] = relationship(back_populates="people")


class VendorContact(Audit, Base):
    __tablename__ = "vendor_contacts"
    id: Mapped[int] = mapped_column(primary_key=True)
    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id"), index=True)
    person_id: Mapped[int | None] = mapped_column(ForeignKey("vendor_people.id"), nullable=True)
    address_id: Mapped[int | None] = mapped_column(ForeignKey("vendor_addresses.id"), nullable=True)
    contact_type_id: Mapped[int] = mapped_column(ForeignKey("lookup_values.id"))
    value: Mapped[str] = mapped_column(String(300))
    extension: Mapped[str | None] = mapped_column(String(20), nullable=True)
    label: Mapped[str | None] = mapped_column(String(100), nullable=True)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    vendor: Mapped[Vendor] = relationship(back_populates="contacts")


class VendorBankAccount(Audit, Base):
    __tablename__ = "vendor_bank_accounts"
    id: Mapped[int] = mapped_column(primary_key=True)
    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id"), index=True)
    bank_id: Mapped[int | None] = mapped_column(ForeignKey("lookup_values.id"), nullable=True)
    iban: Mapped[str] = mapped_column(String(26), unique=True)
    account_number: Mapped[str | None] = mapped_column(String(40), nullable=True)
    card_number: Mapped[str | None] = mapped_column(String(16), nullable=True)
    holder_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    branch_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    branch_code: Mapped[str | None] = mapped_column(String(20), nullable=True)
    currency: Mapped[str] = mapped_column(String(10), default="ریال")
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    vendor: Mapped[Vendor] = relationship(back_populates="bank_accounts")


class StoredFile(Base):
    __tablename__ = "files"
    id: Mapped[int] = mapped_column(primary_key=True)
    original_name: Mapped[str] = mapped_column(String(300))
    stored_name: Mapped[str] = mapped_column(String(400))
    size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)


class PendingAction(Base):
    """A proposal made by the assistant that waits for the user's confirmation (decision 16)."""
    __tablename__ = "pending_actions"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    kind: Mapped[str] = mapped_column(String(40))
    payload_json: Mapped[str] = mapped_column(Text)
    source_file_id: Mapped[int | None] = mapped_column(ForeignKey("files.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending / done / cancelled / failed
    result_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=now)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    action: Mapped[str] = mapped_column(String(40))
    entity: Mapped[str] = mapped_column(String(40))
    entity_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    detail_json: Mapped[str | None] = mapped_column(Text, nullable=True)
