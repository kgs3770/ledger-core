from concurrent.futures import ThreadPoolExecutor

from tests.conftest import balance, deposit, make_account


def test_concurrent_withdrawals_never_overdraw(client):
    """잔액 10,000원에서 2,000원 출금 10건이 동시에 들어오면 정확히 5건만 성공한다."""
    account = make_account(client)
    deposit(client, account["id"], 10000, "dep-conc")

    def withdraw(i):
        return client.post(
            "/transactions/withdrawal",
            json={"account_id": account["id"], "amount": 2000},
            headers={"Idempotency-Key": f"wd-conc-{i}"},
        ).status_code

    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(withdraw, range(10)))

    assert results.count(201) == 5
    assert results.count(422) == 5
    assert balance(client, account["id"]) == 0
    assert client.get("/ledger/verify").json()["ok"] is True


def test_concurrent_transfers_between_two_accounts(client):
    """양방향 동시 송금에서도 교착 없이 끝나고 총액이 보존된다."""
    a = make_account(client, "A")
    b = make_account(client, "B")
    deposit(client, a["id"], 50000, "dep-ca")
    deposit(client, b["id"], 50000, "dep-cb")

    def transfer(i):
        src, dst = (a, b) if i % 2 == 0 else (b, a)
        return client.post(
            "/transactions/transfer",
            json={
                "from_account_id": src["id"],
                "to_account_id": dst["id"],
                "amount": 1000,
            },
            headers={"Idempotency-Key": f"tr-conc-{i}"},
        ).status_code

    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(transfer, range(20)))

    assert all(code == 201 for code in results)
    assert balance(client, a["id"]) + balance(client, b["id"]) == 100000
    assert client.get("/ledger/verify").json()["ok"] is True
