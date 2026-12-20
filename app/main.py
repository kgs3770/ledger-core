from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Header, Query
from fastapi.responses import HTMLResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from . import services
from .db import Base, SessionLocal, engine, get_db
from .models import Account, AuditLog, Entry, Transaction
from .schemas import (
    AccountCreate,
    AccountOut,
    AccountTransactionOut,
    AuditLogOut,
    DepositRequest,
    JournalEntryOut,
    JournalOut,
    JournalTransactionOut,
    LedgerVerifyOut,
    PageOut,
    TransactionOut,
    TransferRequest,
    WithdrawalRequest,
)

DASHBOARD_HTML_PATH = Path(__file__).resolve().parent / "templates" / "dashboard.html"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        services.seed_system_accounts(db)
    yield


app = FastAPI(title="Ledger Core", description="이중원장 기반 송금 코어", lifespan=lifespan)


def _actor(x_actor: str | None = Header(default=None)) -> str:
    return x_actor or "system"


@app.get("/", include_in_schema=False)
def dashboard() -> HTMLResponse:
    """이중원장 대시보드 (순수 HTML/CSS/JS, 외부 CDN 없음)."""
    return HTMLResponse(DASHBOARD_HTML_PATH.read_text(encoding="utf-8"))


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/accounts", response_model=AccountOut, status_code=201)
def create_account(
    body: AccountCreate, db: Session = Depends(get_db), actor: str = Depends(_actor)
):
    account = services.create_account(db, body.owner_name, actor)
    return services.account_out(db, account)


@app.get("/accounts", response_model=list[AccountOut])
def list_accounts(db: Session = Depends(get_db)):
    accounts = db.scalars(select(Account).order_by(Account.created_at))
    return [services.account_out(db, a) for a in accounts]


@app.get("/accounts/{account_id}", response_model=AccountOut)
def get_account(account_id: str, db: Session = Depends(get_db)):
    return services.account_out(db, services.get_account_or_404(db, account_id))


@app.post("/transactions/deposit", response_model=TransactionOut, status_code=201)
def deposit(
    body: DepositRequest,
    db: Session = Depends(get_db),
    actor: str = Depends(_actor),
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
):
    txn = services.deposit(db, body.account_id, body.amount, body.memo, actor, idempotency_key)
    return services.transaction_out(txn)


@app.post("/transactions/withdrawal", response_model=TransactionOut, status_code=201)
def withdrawal(
    body: WithdrawalRequest,
    db: Session = Depends(get_db),
    actor: str = Depends(_actor),
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
):
    txn = services.withdrawal(db, body.account_id, body.amount, body.memo, actor, idempotency_key)
    return services.transaction_out(txn)


@app.post("/transactions/transfer", response_model=TransactionOut, status_code=201)
def transfer(
    body: TransferRequest,
    db: Session = Depends(get_db),
    actor: str = Depends(_actor),
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
):
    txn = services.transfer(
        db,
        body.from_account_id,
        body.to_account_id,
        body.amount,
        body.fee_amount,
        body.memo,
        actor,
        idempotency_key,
    )
    return services.transaction_out(txn)


@app.post("/transactions/{transaction_id}/reverse", response_model=TransactionOut, status_code=201)
def reverse(
    transaction_id: str,
    db: Session = Depends(get_db),
    actor: str = Depends(_actor),
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
):
    txn = services.reverse(db, transaction_id, actor, idempotency_key)
    return services.transaction_out(txn)


@app.get("/transactions/{transaction_id}", response_model=TransactionOut)
def get_transaction(transaction_id: str, db: Session = Depends(get_db)):
    txn = db.get(Transaction, transaction_id)
    if txn is None:
        from fastapi import HTTPException

        raise HTTPException(status_code=404, detail="거래를 찾을 수 없습니다")
    return services.transaction_out(txn)


@app.get("/accounts/{account_id}/transactions", response_model=PageOut)
def account_transactions(
    account_id: str,
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    services.get_account_or_404(db, account_id)
    total = db.scalar(
        select(func.count()).select_from(Entry).where(Entry.account_id == account_id)
    )
    rows = db.execute(
        select(Entry, Transaction)
        .join(Transaction, Entry.transaction_id == Transaction.id)
        .where(Entry.account_id == account_id)
        .order_by(Entry.created_at.desc(), Entry.id.desc())
        .offset((page - 1) * size)
        .limit(size)
    ).all()
    items = [
        AccountTransactionOut(
            transaction_id=txn.id,
            type=txn.type,
            status=txn.status,
            direction=entry.direction,
            amount=entry.amount,
            memo=txn.memo,
            created_at=entry.created_at,
        ).model_dump()
        for entry, txn in rows
    ]
    return {"page": page, "size": size, "total": total, "items": items}


@app.get("/audit-logs", response_model=PageOut)
def audit_logs(
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    total = db.scalar(select(func.count()).select_from(AuditLog))
    rows = db.scalars(
        select(AuditLog)
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .offset((page - 1) * size)
        .limit(size)
    )
    items = [
        AuditLogOut(
            id=log.id,
            actor=log.actor,
            action=log.action,
            target_type=log.target_type,
            target_id=log.target_id,
            detail=log.detail,
            created_at=log.created_at,
        ).model_dump()
        for log in rows
    ]
    return {"page": page, "size": size, "total": total, "items": items}


@app.get("/ledger/verify", response_model=LedgerVerifyOut)
def verify_ledger(db: Session = Depends(get_db)):
    return services.verify_ledger(db)


@app.get("/ui/journal", response_model=JournalOut, tags=["ui"])
def ui_journal(
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    """대시보드용 복식부기 분개장: 최신 전표를 계정 정보와 함께 반환한다."""
    total = db.scalar(select(func.count()).select_from(Transaction)) or 0
    txns = db.scalars(
        select(Transaction)
        .options(selectinload(Transaction.entries))
        .order_by(Transaction.created_at.desc(), Transaction.id.desc())
        .limit(limit)
    ).all()
    account_ids = {e.account_id for txn in txns for e in txn.entries}
    accounts = {
        a.id: a
        for a in db.scalars(select(Account).where(Account.id.in_(account_ids)))
    } if account_ids else {}

    items = []
    for txn in txns:
        entries = []
        total_debit = 0
        total_credit = 0
        for e in txn.entries:
            account = accounts.get(e.account_id)
            if e.direction == "debit":
                total_debit += e.amount
            else:
                total_credit += e.amount
            entries.append(
                JournalEntryOut(
                    id=e.id,
                    account_id=e.account_id,
                    owner_name=account.owner_name if account else "알 수 없음",
                    account_type=account.account_type if account else "unknown",
                    is_system=bool(account.is_system) if account else False,
                    code=account.code if account else None,
                    direction=e.direction,
                    amount=e.amount,
                )
            )
        items.append(
            JournalTransactionOut(
                id=txn.id,
                type=txn.type,
                status=txn.status,
                memo=txn.memo,
                actor=txn.actor,
                reversal_of_id=txn.reversal_of_id,
                total_debit=total_debit,
                total_credit=total_credit,
                entries=entries,
                created_at=txn.created_at,
            )
        )
    return JournalOut(total=int(total), items=items)
