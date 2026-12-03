"""Engine, session, migrations (Alembic) and seed data."""
import os
import pathlib

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from backend import lookup
from backend.models import LookupAlias, LookupValue, Setting, User
from backend.validators import IBAN_BANKS

ROOT = pathlib.Path(__file__).resolve().parent.parent
DB_PATH = pathlib.Path(os.environ.get("PM_DB", ROOT / "data" / "procuremind.db"))
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
ENGINE = create_engine(f"sqlite:///{DB_PATH}")


@event.listens_for(ENGINE, "connect")
def _pragmas(conn, _):
    cur = conn.cursor()
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute("PRAGMA journal_mode=WAL")
    cur.close()


SessionLocal = sessionmaker(ENGINE, expire_on_commit=False)

CONTACT_TYPES = [("تلفن ثابت", "landline"), ("موبایل", "mobile"), ("فکس", "fax"), ("ایمیل", "email"), ("وب‌سایت", "website"), ("واتساپ", "whatsapp")]
SEED_LISTS = {
    "activity_type": ["تولیدکننده", "بازرگانی", "واردکننده", "پخش‌کننده", "پیمانکار / خدماتی"],
    "address_type": ["دفتر مرکزی", "کارخانه / کارگاه", "انبار", "شوروم / دفتر فروش"],
    "person_role": ["مدیرعامل", "فروش", "بازرگانی", "مالی", "فنی"],
}


def migrate() -> None:
    cfg = Config()
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{DB_PATH}")
    command.upgrade(cfg, "head")


def add_lookup(s, list_key, label, code=None, parent_id=None, aliases=()):
    lv = LookupValue(list_key=list_key, label=label, code=code, parent_id=parent_id)
    s.add(lv)
    s.flush()
    for a in aliases:
        key = lookup.fold_loose(a)  # two spellings may fold to the same key (e.g. "m2" and "m²"): keep the first
        if key != lookup.fold_loose(label) and not s.scalar(select(LookupAlias).where(LookupAlias.list_key == list_key, LookupAlias.alias_key == key)):
            s.add(LookupAlias(list_key=list_key, lookup_value_id=lv.id, alias=a, alias_key=key))
            s.flush()
    return lv


def seed() -> None:
    with SessionLocal() as s:
        if not s.scalar(select(User).limit(1)):
            s.add(User(username="admin", display_name="", role="admin"))
        if not s.scalar(select(LookupValue).limit(1)):
            for p in lookup.PROVINCES:
                add_lookup(s, "province", p, aliases=lookup.SEEDS["province"].get(p, []))
            for label, code in CONTACT_TYPES:
                add_lookup(s, "contact_type", label, code)
            for code, bank in IBAN_BANKS.items():
                add_lookup(s, "bank", bank, code)
            for unit, aliases in lookup.SEEDS["unit"].items():
                add_lookup(s, "unit", unit, aliases=aliases)
            for key, labels in SEED_LISTS.items():
                for lab in labels:
                    add_lookup(s, key, lab)
        s.commit()


def init() -> None:
    migrate()
    seed()


def get_setting(s, key: str, default: str = "") -> str:
    row = s.get(Setting, key)
    return row.value if row else default


def set_setting(s, key: str, value: str) -> None:
    row = s.get(Setting, key)
    if row:
        row.value = value
    else:
        s.add(Setting(key=key, value=value))
