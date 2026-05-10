"""
SQLite schema and database functions for the Tradovate connector.

Three tables:
  - alerts : every inbound webhook chunk (after |~| split), including signal alerts
  - orders : alka_id ↔ trvt_order_id mapping + bracket params for fill-time assembly
  - fills  : every fill ever seen from Tradovate, permanently

Tradovate is the source of truth for order state. SQLite holds only:
  1. The AlKa-ID ↔ Tradovate-ID mapping (because Tradovate doesn't know AlKa IDs)
  2. The bracket parameters needed to assemble OCO children when the parent fills
  3. The permanent fill history (because Tradovate may not retain it long-term)
"""
import os
import logging
from datetime import datetime, timezone
from sqlalchemy import (create_engine, Column, Integer, String, Float,
                        DateTime, text)
from sqlalchemy.orm import declarative_base, sessionmaker

log = logging.getLogger(__name__)

_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(_BASE_DIR, "tradovate.db")
DB_URL = f"sqlite:///{DB_PATH}"

engine = create_engine(DB_URL, connect_args={"check_same_thread": False})

# WAL mode allows concurrent reads during writes — essential because the fill
# monitor writes while the webhook handler reads
with engine.connect() as conn:
    conn.execute(text("PRAGMA journal_mode=WAL"))

Session = sessionmaker(bind=engine)
Base = declarative_base()


def _utc_now():
    """Timezone-aware UTC timestamp generator for SQLAlchemy defaults."""
    return datetime.now(timezone.utc)


# ── Tables ────────────────────────────────────────────────────────────────────

class Alert(Base):
    """Every inbound webhook chunk after |~| split — including signal alerts."""
    __tablename__ = "alerts"
    id          = Column(Integer, primary_key=True)
    received    = Column(DateTime, default=_utc_now, index=True)
    is_json     = Column(Integer)               # 1 if JSON, 0 if signal alert
    action      = Column(String, nullable=True)
    alka_id     = Column(String, nullable=True, index=True)
    raw_chunk   = Column(String)


class Order(Base):
    """
    Maps AlKa broker IDs to Tradovate order IDs.
    Stores enough context to assemble bracket children when parent fills.

    Legs: parent | stop_A | tp1 | stop_B | tp2 (or stop+tp1 for mm1_pct=100)

    Status mirrors a simplified state machine — Tradovate is authoritative.
    Bracket params (bracket_*) are populated only on parent rows.
    """
    __tablename__ = "orders"
    id              = Column(Integer, primary_key=True)
    submitted       = Column(DateTime, default=_utc_now, index=True)
    alka_id         = Column(String,  index=True)        # parent's AlKa ID — same on children
    leg             = Column(String)                     # parent | stop_A | tp1 | stop_B | tp2
    trvt_order_id   = Column(Integer, index=True, nullable=True)
    side            = Column(String)                     # long | short
    action          = Column(String)                     # Buy | Sell
    order_type      = Column(String)                     # Market | Limit | Stop
    qty             = Column(Integer)
    price           = Column(Float, nullable=True)       # limit/stop price (nullable for Market)
    status          = Column(String, default="Submitted")  # Submitted | Working | Filled | Cancelled | Rejected
    fill_price      = Column(Float, nullable=True)
    # Bracket params — only stored on parent row, used at fill time
    bracket_stop    = Column(Float,   nullable=True)
    bracket_tp1     = Column(Float,   nullable=True)
    bracket_tp2     = Column(Float,   nullable=True)
    bracket_mm1_qty = Column(Integer, nullable=True)
    bracket_run_qty = Column(Integer, nullable=True)
    bracket_mm1_pct = Column(Integer, nullable=True)
    children_placed = Column(Integer, default=0)         # 1 once OCOs assembled


class Fill(Base):
    """
    Every Tradovate fill ever seen. Permanent — never deleted.
    fill_id UNIQUE constraint makes writes idempotent.
    """
    __tablename__ = "fills"
    id            = Column(Integer, primary_key=True)
    fill_id       = Column(String,   unique=True, index=True)
    trvt_order_id = Column(Integer,  index=True)
    alka_id       = Column(String,   nullable=True, index=True)
    leg           = Column(String,   nullable=True)
    fill_time     = Column(DateTime, index=True)
    symbol        = Column(String)
    fill_price    = Column(Float)
    fill_qty      = Column(Float)
    action        = Column(String)   # Buy | Sell


Base.metadata.create_all(engine)


# ── Alerts ────────────────────────────────────────────────────────────────────

def log_alert(chunk: str, is_json: bool, parsed: dict | None = None):
    """Log every inbound chunk (JSON or signal text) for audit trail."""
    with Session() as s:
        s.add(Alert(
            is_json   = 1 if is_json else 0,
            action    = (parsed or {}).get("action") or (parsed or {}).get("kind"),
            alka_id   = (parsed or {}).get("alka_id") or (parsed or {}).get("id"),
            raw_chunk = chunk[:4000],   # truncate runaway content
        ))
        s.commit()


def get_recent_alerts(limit: int = 200) -> list[dict]:
    with Session() as s:
        rows = s.query(Alert).order_by(Alert.received.desc()).limit(limit).all()
    return [
        {
            "received":  r.received.isoformat(),
            "is_json":   bool(r.is_json),
            "action":    r.action,
            "alka_id":   r.alka_id,
        }
        for r in rows
    ]


# ── Orders ────────────────────────────────────────────────────────────────────

def log_parent_order(alka_id: str, side: str, action: str, order_type: str,
                     qty: int, price: float | None,
                     stop: float, tp1: float, tp2: float,
                     mm1_qty: int, run_qty: int, mm1_pct: int) -> int:
    """Insert parent order row. Returns the row's primary key id."""
    with Session() as s:
        row = Order(
            alka_id=alka_id, leg="parent", side=side, action=action,
            order_type=order_type, qty=qty, price=price,
            bracket_stop=stop, bracket_tp1=tp1, bracket_tp2=tp2,
            bracket_mm1_qty=mm1_qty, bracket_run_qty=run_qty,
            bracket_mm1_pct=mm1_pct,
        )
        s.add(row)
        s.commit()
        return row.id


def log_child_order(alka_id: str, leg: str, side: str, action: str,
                    order_type: str, qty: int, price: float) -> int:
    with Session() as s:
        row = Order(
            alka_id=alka_id, leg=leg, side=side, action=action,
            order_type=order_type, qty=qty, price=price,
        )
        s.add(row)
        s.commit()
        return row.id


def set_trvt_id(row_id: int, trvt_order_id: int):
    """Bind a Tradovate order ID to an Order row after placement succeeds."""
    with Session() as s:
        s.query(Order).filter(Order.id == row_id).update(
            {"trvt_order_id": trvt_order_id})
        s.commit()


def get_parent_by_alka_id(alka_id: str) -> Order | None:
    with Session() as s:
        return s.query(Order).filter(
            Order.alka_id == alka_id,
            Order.leg == "parent",
        ).first()


def get_orders_by_alka_id(alka_id: str) -> list[Order]:
    """All rows (parent + children) for an alka_id."""
    with Session() as s:
        return s.query(Order).filter(Order.alka_id == alka_id).all()


def update_status_by_trvt_id(trvt_order_id: int, status: str,
                             fill_price: float | None = None):
    with Session() as s:
        upd = {"status": status}
        if fill_price is not None:
            upd["fill_price"] = fill_price
        s.query(Order).filter(Order.trvt_order_id == trvt_order_id).update(upd)
        s.commit()


def mark_children_placed(alka_id: str):
    with Session() as s:
        s.query(Order).filter(
            Order.alka_id == alka_id,
            Order.leg == "parent",
        ).update({"children_placed": 1})
        s.commit()


# ── Fills ─────────────────────────────────────────────────────────────────────

def log_fill(fill_id: str, trvt_order_id: int, alka_id: str | None,
             leg: str | None, fill_time: datetime, symbol: str,
             fill_price: float, fill_qty: float, action: str):
    """Idempotent fill write — safe to call multiple times for the same fill."""
    with Session() as s:
        if s.query(Fill).filter(Fill.fill_id == fill_id).first():
            return
        s.add(Fill(
            fill_id=fill_id, trvt_order_id=trvt_order_id,
            alka_id=alka_id, leg=leg, fill_time=fill_time,
            symbol=symbol, fill_price=fill_price,
            fill_qty=fill_qty, action=action,
        ))
        s.commit()
