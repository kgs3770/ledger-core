from tests.conftest import balance, deposit, make_account


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_create_account_balance_zero(client):
    account = make_account(client)
    assert account["balance"] == 0
    assert account["account_type"] == "liability"


def test_deposit_and_withdrawal(client):
    account = make_account(client)
    res = deposit(client, account["id"], 50000, "dep-1")
    assert res.status_code == 201
    entries = res.json()["entries"]
    assert sum(e["amount"] for e in entries if e["direction"] == "debit") == 50000
    assert sum(e["amount"] for e in entries if e["direction"] == "credit") == 50000
    assert balance(client, account["id"]) == 50000

    res = client.post(
        "/transactions/withdrawal",
        json={"account_id": account["id"], "amount": 20000},
        headers={"Idempotency-Key": "wd-1"},
    )
    assert res.status_code == 201
    assert balance(client, account["id"]) == 30000


def test_transfer_with_fee(client):
    sender = make_account(client, "보내는사람")
    receiver = make_account(client, "받는사람")
    deposit(client, sender["id"], 100000, "dep-fee")

    res = client.post(
        "/transactions/transfer",
        json={
            "from_account_id": sender["id"],
            "to_account_id": receiver["id"],
            "amount": 30000,
            "fee_amount": 500,
        },
        headers={"Idempotency-Key": "tr-1"},
    )
    assert res.status_code == 201
    entries = res.json()["entries"]
    assert len(entries) == 4  # 송금 2행 + 수수료 2행
    assert balance(client, sender["id"]) == 100000 - 30000 - 500
    assert balance(client, receiver["id"]) == 30000

    accounts = client.get("/accounts").json()
    fee_account = next(a for a in accounts if a["code"] == "SYSTEM_FEE")
    assert fee_account["balance"] == 500


def test_insufficient_balance_rejected(client):
    account = make_account(client)
    deposit(client, account["id"], 10000, "dep-ins")
    res = client.post(
        "/transactions/withdrawal",
        json={"account_id": account["id"], "amount": 10001},
        headers={"Idempotency-Key": "wd-ins"},
    )
    assert res.status_code == 422
    assert balance(client, account["id"]) == 10000


def test_transfer_insufficient_including_fee(client):
    sender = make_account(client, "A")
    receiver = make_account(client, "B")
    deposit(client, sender["id"], 10000, "dep-tf")
    res = client.post(
        "/transactions/transfer",
        json={
            "from_account_id": sender["id"],
            "to_account_id": receiver["id"],
            "amount": 10000,
            "fee_amount": 500,
        },
        headers={"Idempotency-Key": "tr-ins"},
    )
    assert res.status_code == 422
    assert balance(client, receiver["id"]) == 0


def test_zero_and_negative_amount_rejected(client):
    account = make_account(client)
    for amount in (0, -1000):
        res = deposit(client, account["id"], amount, f"dep-bad-{amount}")
        assert res.status_code == 422


def test_self_transfer_rejected(client):
    account = make_account(client)
    deposit(client, account["id"], 10000, "dep-self")
    res = client.post(
        "/transactions/transfer",
        json={
            "from_account_id": account["id"],
            "to_account_id": account["id"],
            "amount": 1000,
        },
        headers={"Idempotency-Key": "tr-self"},
    )
    assert res.status_code == 422


def test_idempotent_retry_returns_same_transaction(client):
    account = make_account(client)
    first = deposit(client, account["id"], 70000, "same-key")
    second = deposit(client, account["id"], 70000, "same-key")
    assert first.status_code == second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    assert balance(client, account["id"]) == 70000  # 중복 입금 없음


def test_idempotency_key_with_different_body_conflicts(client):
    account = make_account(client)
    deposit(client, account["id"], 70000, "conflict-key")
    res = deposit(client, account["id"], 80000, "conflict-key")
    assert res.status_code == 409
    assert balance(client, account["id"]) == 70000


def test_missing_idempotency_key_rejected(client):
    account = make_account(client)
    res = client.post(
        "/transactions/deposit", json={"account_id": account["id"], "amount": 1000}
    )
    assert res.status_code == 422


def test_reversal_restores_balance(client):
    sender = make_account(client, "A")
    receiver = make_account(client, "B")
    deposit(client, sender["id"], 50000, "dep-rev")
    transfer = client.post(
        "/transactions/transfer",
        json={
            "from_account_id": sender["id"],
            "to_account_id": receiver["id"],
            "amount": 20000,
        },
        headers={"Idempotency-Key": "tr-rev"},
    ).json()

    res = client.post(
        f"/transactions/{transfer['id']}/reverse",
        headers={"Idempotency-Key": "rev-1"},
    )
    assert res.status_code == 201
    assert res.json()["type"] == "reversal"
    assert res.json()["reversal_of_id"] == transfer["id"]
    assert balance(client, sender["id"]) == 50000
    assert balance(client, receiver["id"]) == 0

    original = client.get(f"/transactions/{transfer['id']}").json()
    assert original["status"] == "reversed"


def test_double_reversal_rejected(client):
    account = make_account(client)
    txn = deposit(client, account["id"], 10000, "dep-dr").json()
    first = client.post(
        f"/transactions/{txn['id']}/reverse", headers={"Idempotency-Key": "rev-a"}
    )
    assert first.status_code == 201
    second = client.post(
        f"/transactions/{txn['id']}/reverse", headers={"Idempotency-Key": "rev-b"}
    )
    assert second.status_code == 409


def test_reversal_of_reversal_rejected(client):
    account = make_account(client)
    txn = deposit(client, account["id"], 10000, "dep-rr").json()
    reversal = client.post(
        f"/transactions/{txn['id']}/reverse", headers={"Idempotency-Key": "rev-c"}
    ).json()
    res = client.post(
        f"/transactions/{reversal['id']}/reverse",
        headers={"Idempotency-Key": "rev-d"},
    )
    assert res.status_code == 409


def test_ledger_verify_balanced(client):
    a = make_account(client, "A")
    b = make_account(client, "B")
    deposit(client, a["id"], 100000, "dep-v1")
    client.post(
        "/transactions/transfer",
        json={
            "from_account_id": a["id"],
            "to_account_id": b["id"],
            "amount": 40000,
            "fee_amount": 1000,
        },
        headers={"Idempotency-Key": "tr-v1"},
    )
    client.post(
        "/transactions/withdrawal",
        json={"account_id": b["id"], "amount": 5000},
        headers={"Idempotency-Key": "wd-v1"},
    )
    res = client.get("/ledger/verify")
    body = res.json()
    assert body["ok"] is True
    assert body["balanced"] is True
    assert body["total_debit"] == body["total_credit"]
    assert body["negative_customer_accounts"] == []


def test_account_transactions_pagination(client):
    account = make_account(client)
    for i in range(5):
        deposit(client, account["id"], 1000, f"dep-page-{i}")
    res = client.get(f"/accounts/{account['id']}/transactions?page=1&size=2")
    body = res.json()
    assert body["total"] == 5
    assert len(body["items"]) == 2
    res = client.get(f"/accounts/{account['id']}/transactions?page=3&size=2")
    assert len(res.json()["items"]) == 1


def test_audit_logs_recorded(client):
    account = make_account(client)
    deposit(client, account["id"], 10000, "dep-audit")
    res = client.get("/audit-logs")
    actions = [item["action"] for item in res.json()["items"]]
    assert "account.create" in actions
    assert "transaction.deposit" in actions


def test_unknown_account_404(client):
    assert client.get("/accounts/nonexistent").status_code == 404
    res = deposit(client, "nonexistent", 1000, "dep-404")
    assert res.status_code == 404
