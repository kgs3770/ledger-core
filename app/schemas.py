from datetime import datetime

from pydantic import BaseModel, Field


class AccountCreate(BaseModel):
    owner_name: str = Field(min_length=1, max_length=100)


class AccountOut(BaseModel):
    id: str
    owner_name: str
    account_type: str
    currency: str
    status: str
    is_system: bool
    code: str | None
    balance: int
    created_at: datetime


class DepositRequest(BaseModel):
    account_id: str
    amount: int = Field(gt=0)
    memo: str | None = Field(default=None, max_length=200)


class WithdrawalRequest(BaseModel):
    account_id: str
    amount: int = Field(gt=0)
    memo: str | None = Field(default=None, max_length=200)


class TransferRequest(BaseModel):
    from_account_id: str
    to_account_id: str
    amount: int = Field(gt=0)
    fee_amount: int = Field(default=0, ge=0)
    memo: str | None = Field(default=None, max_length=200)


class EntryOut(BaseModel):
    id: str
    account_id: str
    direction: str
    amount: int


class TransactionOut(BaseModel):
    id: str
    type: str
    status: str
    memo: str | None
    actor: str
    reversal_of_id: str | None
    entries: list[EntryOut]
    created_at: datetime


class AccountTransactionOut(BaseModel):
    transaction_id: str
    type: str
    status: str
    direction: str
    amount: int
    memo: str | None
    created_at: datetime


class AuditLogOut(BaseModel):
    id: str
    actor: str
    action: str
    target_type: str
    target_id: str
    detail: str | None
    created_at: datetime


class PageOut(BaseModel):
    page: int
    size: int
    total: int
    items: list


class AccountBalanceCheck(BaseModel):
    account_id: str
    owner_name: str
    account_type: str
    total_debit: int
    total_credit: int
    balance: int


class LedgerVerifyOut(BaseModel):
    ok: bool
    total_debit: int
    total_credit: int
    balanced: bool
    negative_customer_accounts: list[str]
    accounts: list[AccountBalanceCheck]


# ---------------------------------------------------------------- 웹 대시보드 UI용
class JournalEntryOut(BaseModel):
    id: str
    account_id: str
    owner_name: str
    account_type: str
    is_system: bool
    code: str | None
    direction: str
    amount: int


class JournalTransactionOut(BaseModel):
    id: str
    type: str
    status: str
    memo: str | None
    actor: str
    reversal_of_id: str | None
    total_debit: int
    total_credit: int
    entries: list[JournalEntryOut]
    created_at: datetime


class JournalOut(BaseModel):
    total: int
    items: list[JournalTransactionOut]
