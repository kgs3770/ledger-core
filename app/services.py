"""이중원장 코어 로직.

설계 원칙
- 잔액은 계좌 테이블에 저장하지 않는다. 분개(entries) 합계에서 항상 도출한다.
- 모든 거래는 차변 합계 = 대변 합계인 분개 행들의 집합으로만 기록한다.
- 거래 취소는 삭제/수정이 아니라 반대 방향 분개를 새로 쌓는 역분개로 처리한다.
- 동시성: PostgreSQL에서는 계좌 행을 id 순으로 SELECT ... FOR UPDATE 잠가
  잔액 확인과 분개 기록 사이를 직렬화한다(id 순 잠금으로 교착 방지).
  SQLite는 행 잠금을 지원하지 않으므로 프로세스 내 쓰기 잠금으로 같은 구간을
  직렬화한다. 어느 쪽이든 "잔액 확인 → 분개"가 원자적으로 수행된다.
"""

import hashlib
import json
import threading

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .models import Account, AuditLog, Entry, Transaction

SYSTEM_CASH_CODE = "SYSTEM_CASH"
SYSTEM_FEE_CODE = "SYSTEM_FEE"

# SQLite 폴백용 쓰기 잠금 (PostgreSQL에서는 행 잠금이 대신한다)
_sqlite_write_lock = threading.Lock()


def seed_system_accounts(db: Session) -> None:
    for code, name, account_type in [
        (SYSTEM_CASH_CODE, "시스템 현금", "asset"),
        (SYSTEM_FEE_CODE, "수수료 수익", "revenue"),
    ]:
        exists = db.scalar(select(Account).where(Account.code == code))
        if exists is None:
            db.add(
                Account(
                    owner_name=name,
                    account_type=account_type,
                    is_system=True,
                    code=code,
                )
            )
    db.commit()


def _system_account(db: Session, code: str) -> Account:
    account = db.scalar(select(Account).where(Account.code == code))
    if account is None:  # pragma: no cover - seed 이후에는 발생하지 않음
        raise HTTPException(status_code=500, detail=f"시스템 계정 {code}가 없습니다")
    return account


def compute_balance(db: Session, account: Account) -> int:
    """분개 합계에서 잔액을 도출한다. 계좌 유형별 정상 방향을 따른다."""
    debit, credit = db.execute(
        select(
            func.coalesce(
                func.sum(Entry.amount).filter(Entry.direction == "debit"), 0
            ),
            func.coalesce(
                func.sum(Entry.amount).filter(Entry.direction == "credit"), 0
            ),
        ).where(Entry.account_id == account.id)
    ).one()
    if account.account_type == "asset":
        return int(debit) - int(credit)
    return int(credit) - int(debit)


def account_out(db: Session, account: Account) -> dict:
    return {
        "id": account.id,
        "owner_name": account.owner_name,
        "account_type": account.account_type,
        "currency": account.currency,
        "status": account.status,
        "is_system": account.is_system,
        "code": account.code,
        "balance": compute_balance(db, account),
        "created_at": account.created_at,
    }


def transaction_out(txn: Transaction) -> dict:
    return {
        "id": txn.id,
        "type": txn.type,
        "status": txn.status,
        "memo": txn.memo,
        "actor": txn.actor,
        "reversal_of_id": txn.reversal_of_id,
        "entries": [
            {
                "id": e.id,
                "account_id": e.account_id,
                "direction": e.direction,
                "amount": e.amount,
            }
            for e in txn.entries
        ],
        "created_at": txn.created_at,
    }


def _audit(db: Session, actor: str, action: str, target_type: str, target_id: str, detail: dict):
    db.add(
        AuditLog(
            actor=actor,
            action=action,
            target_type=target_type,
            target_id=target_id,
            detail=json.dumps(detail, ensure_ascii=False),
        )
    )


def create_account(db: Session, owner_name: str, actor: str) -> Account:
    account = Account(owner_name=owner_name, account_type="liability")
    db.add(account)
    db.flush()
    _audit(db, actor, "account.create", "account", account.id, {"owner_name": owner_name})
    db.commit()
    db.refresh(account)
    return account


def get_account_or_404(db: Session, account_id: str) -> Account:
    account = db.get(Account, account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="계좌를 찾을 수 없습니다")
    return account


def _request_hash(payload: dict) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(raw).hexdigest()


def _check_idempotency(db: Session, key: str, payload: dict) -> Transaction | None:
    """같은 키의 기존 거래가 있으면 반환한다. 본문이 다르면 409."""
    existing = db.scalar(
        select(Transaction).where(Transaction.idempotency_key == key)
    )
    if existing is None:
        return None
    if existing.request_hash != _request_hash(payload):
        raise HTTPException(
            status_code=409,
            detail="같은 Idempotency-Key로 다른 요청 본문이 전송됐습니다",
        )
    return existing


def _lock_accounts(db: Session, account_ids: list[str]) -> dict[str, Account]:
    """관련 계좌 행을 id 순으로 잠근다(교착 방지). SQLite에서는 잠금 구문을 생략한다."""
    stmt = (
        select(Account)
        .where(Account.id.in_(account_ids))
        .order_by(Account.id)
    )
    if db.bind.dialect.name != "sqlite":
        stmt = stmt.with_for_update()
    accounts = {a.id: a for a in db.scalars(stmt)}
    for account_id in account_ids:
        if account_id not in accounts:
            raise HTTPException(status_code=404, detail="계좌를 찾을 수 없습니다")
    return accounts


def _post_transaction(
    db: Session,
    *,
    txn_type: str,
    lines: list[tuple[Account, str, int]],
    actor: str,
    memo: str | None,
    idempotency_key: str | None,
    payload: dict | None,
    reversal_of_id: str | None = None,
) -> Transaction:
    """분개를 검증하고 기록한다. lines는 (계좌, 방향, 금액) 목록."""
    total_debit = sum(amount for _, direction, amount in lines if direction == "debit")
    total_credit = sum(amount for _, direction, amount in lines if direction == "credit")
    if total_debit != total_credit or total_debit == 0:
        raise HTTPException(status_code=500, detail="분개 차변/대변 합계가 일치하지 않습니다")

    # 고객 계좌(liability) 잔액이 음수가 되는 분개는 거절한다.
    deltas: dict[str, int] = {}
    for account, direction, amount in lines:
        if account.account_type == "liability":
            deltas[account.id] = deltas.get(account.id, 0) + (
                amount if direction == "credit" else -amount
            )
    account_by_id = {account.id: account for account, _, _ in lines}
    for account_id, delta in deltas.items():
        if compute_balance(db, account_by_id[account_id]) + delta < 0:
            raise HTTPException(status_code=422, detail="잔액이 부족합니다")

    txn = Transaction(
        type=txn_type,
        memo=memo,
        actor=actor,
        idempotency_key=idempotency_key,
        request_hash=_request_hash(payload) if payload is not None else None,
        reversal_of_id=reversal_of_id,
    )
    txn.entries = [
        Entry(account_id=account.id, direction=direction, amount=amount)
        for account, direction, amount in lines
    ]
    db.add(txn)
    db.flush()
    _audit(
        db,
        actor,
        f"transaction.{txn_type}",
        "transaction",
        txn.id,
        {
            "lines": [
                {"account_id": a.id, "direction": d, "amount": amt}
                for a, d, amt in lines
            ],
            "memo": memo,
        },
    )
    try:
        db.commit()
    except IntegrityError:
        # 멱등키 동시 삽입 경합: 먼저 커밋된 거래를 반환한다.
        db.rollback()
        if idempotency_key and payload is not None:
            existing = _check_idempotency(db, idempotency_key, payload)
            if existing is not None:
                return existing
        raise
    db.refresh(txn)
    return txn


def _run_money_movement(db: Session, fn):
    """SQLite에서는 프로세스 잠금으로, PostgreSQL에서는 행 잠금으로 직렬화한다."""
    if db.bind.dialect.name == "sqlite":
        with _sqlite_write_lock:
            return fn()
    return fn()


def deposit(db: Session, account_id: str, amount: int, memo, actor: str, key: str) -> Transaction:
    payload = {"type": "deposit", "account_id": account_id, "amount": amount, "memo": memo}

    def _do():
        existing = _check_idempotency(db, key, payload)
        if existing is not None:
            return existing
        cash = _system_account(db, SYSTEM_CASH_CODE)
        accounts = _lock_accounts(db, [account_id, cash.id])
        return _post_transaction(
            db,
            txn_type="deposit",
            lines=[(accounts[cash.id], "debit", amount), (accounts[account_id], "credit", amount)],
            actor=actor,
            memo=memo,
            idempotency_key=key,
            payload=payload,
        )

    return _run_money_movement(db, _do)


def withdrawal(db: Session, account_id: str, amount: int, memo, actor: str, key: str) -> Transaction:
    payload = {"type": "withdrawal", "account_id": account_id, "amount": amount, "memo": memo}

    def _do():
        existing = _check_idempotency(db, key, payload)
        if existing is not None:
            return existing
        cash = _system_account(db, SYSTEM_CASH_CODE)
        accounts = _lock_accounts(db, [account_id, cash.id])
        return _post_transaction(
            db,
            txn_type="withdrawal",
            lines=[(accounts[account_id], "debit", amount), (accounts[cash.id], "credit", amount)],
            actor=actor,
            memo=memo,
            idempotency_key=key,
            payload=payload,
        )

    return _run_money_movement(db, _do)


def transfer(
    db: Session,
    from_account_id: str,
    to_account_id: str,
    amount: int,
    fee_amount: int,
    memo,
    actor: str,
    key: str,
) -> Transaction:
    if from_account_id == to_account_id:
        raise HTTPException(status_code=422, detail="자기 자신에게는 송금할 수 없습니다")
    payload = {
        "type": "transfer",
        "from_account_id": from_account_id,
        "to_account_id": to_account_id,
        "amount": amount,
        "fee_amount": fee_amount,
        "memo": memo,
    }

    def _do():
        existing = _check_idempotency(db, key, payload)
        if existing is not None:
            return existing
        fee_account = _system_account(db, SYSTEM_FEE_CODE)
        ids = [from_account_id, to_account_id]
        if fee_amount > 0:
            ids.append(fee_account.id)
        accounts = _lock_accounts(db, ids)
        lines = [
            (accounts[from_account_id], "debit", amount),
            (accounts[to_account_id], "credit", amount),
        ]
        if fee_amount > 0:
            lines += [
                (accounts[from_account_id], "debit", fee_amount),
                (accounts[fee_account.id], "credit", fee_amount),
            ]
        return _post_transaction(
            db,
            txn_type="transfer",
            lines=lines,
            actor=actor,
            memo=memo,
            idempotency_key=key,
            payload=payload,
        )

    return _run_money_movement(db, _do)


def reverse(db: Session, transaction_id: str, actor: str, key: str) -> Transaction:
    payload = {"type": "reversal", "transaction_id": transaction_id}

    def _do():
        existing = _check_idempotency(db, key, payload)
        if existing is not None:
            return existing
        original = db.get(Transaction, transaction_id)
        if original is None:
            raise HTTPException(status_code=404, detail="거래를 찾을 수 없습니다")
        if original.type == "reversal":
            raise HTTPException(status_code=409, detail="역분개 거래는 다시 취소할 수 없습니다")
        if original.status == "reversed":
            raise HTTPException(status_code=409, detail="이미 취소된 거래입니다")

        account_ids = sorted({e.account_id for e in original.entries})
        accounts = _lock_accounts(db, account_ids)
        lines = [
            (
                accounts[e.account_id],
                "credit" if e.direction == "debit" else "debit",
                e.amount,
            )
            for e in original.entries
        ]
        txn = _post_transaction(
            db,
            txn_type="reversal",
            lines=lines,
            actor=actor,
            memo=f"거래 {original.id} 역분개",
            idempotency_key=key,
            payload=payload,
            reversal_of_id=original.id,
        )
        original.status = "reversed"
        _audit(db, actor, "transaction.reversed", "transaction", original.id, {"reversal_id": txn.id})
        db.commit()
        db.refresh(txn)
        return txn

    return _run_money_movement(db, _do)


def verify_ledger(db: Session) -> dict:
    """전체 원장 무결성 검증: 차변 합계 = 대변 합계, 계좌별 잔액 재계산."""
    total_debit, total_credit = db.execute(
        select(
            func.coalesce(func.sum(Entry.amount).filter(Entry.direction == "debit"), 0),
            func.coalesce(func.sum(Entry.amount).filter(Entry.direction == "credit"), 0),
        )
    ).one()

    accounts_out = []
    negative = []
    for account in db.scalars(select(Account).order_by(Account.created_at)):
        debit, credit = db.execute(
            select(
                func.coalesce(func.sum(Entry.amount).filter(Entry.direction == "debit"), 0),
                func.coalesce(func.sum(Entry.amount).filter(Entry.direction == "credit"), 0),
            ).where(Entry.account_id == account.id)
        ).one()
        balance = compute_balance(db, account)
        if account.account_type == "liability" and balance < 0:
            negative.append(account.id)
        accounts_out.append(
            {
                "account_id": account.id,
                "owner_name": account.owner_name,
                "account_type": account.account_type,
                "total_debit": int(debit),
                "total_credit": int(credit),
                "balance": balance,
            }
        )

    balanced = int(total_debit) == int(total_credit)
    return {
        "ok": balanced and not negative,
        "total_debit": int(total_debit),
        "total_credit": int(total_credit),
        "balanced": balanced,
        "negative_customer_accounts": negative,
        "accounts": accounts_out,
    }
