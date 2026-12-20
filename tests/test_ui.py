from tests.conftest import balance, deposit, make_account


def test_dashboard_html_served(client):
    res = client.get("/")
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/html")
    html = res.text
    for needle in [
        "ledger-core",
        "총 차변",
        "총 대변",
        "원장 정합성",
        "BALANCED",
        "UNBALANCED",
        "활성 계좌 수",
        "총 거래 건수",
        "계좌별 실시간 잔액",
        "거래 실행",
        "Idempotency-Key",
        "Journal Entries",
        "거래 이력",
        "/ui/journal",
    ]:
        assert needle in html, f"대시보드 HTML에 '{needle}' 누락"
    # 외부 CDN 없이 오프라인에서 100% 렌더링되어야 한다.
    assert "http://" not in html
    assert "https://" not in html
    assert "cdn." not in html.lower()


def test_ui_journal_returns_balanced_double_entry_lines(client):
    account = make_account(client, "alice")
    res = deposit(client, account["id"], 150000, "ui-dep-1")
    assert res.status_code == 201

    res = client.get("/ui/journal")
    assert res.status_code == 200
    body = res.json()
    assert body["total"] == 1
    item = body["items"][0]
    assert item["type"] == "deposit"
    assert item["status"] == "posted"
    assert item["total_debit"] == item["total_credit"] == 150000
    assert len(item["entries"]) == 2

    by_direction = {e["direction"]: e for e in item["entries"]}
    assert by_direction["debit"]["owner_name"] == "시스템 현금"
    assert by_direction["debit"]["is_system"] is True
    assert by_direction["debit"]["amount"] == 150000
    assert by_direction["credit"]["owner_name"] == "alice"
    assert by_direction["credit"]["account_type"] == "liability"
    assert by_direction["credit"]["is_system"] is False


def test_ui_journal_lists_latest_first_with_reversal(client):
    a = make_account(client, "A")
    b = make_account(client, "B")
    deposit(client, a["id"], 50000, "ui-dep-2")
    transfer = client.post(
        "/transactions/transfer",
        json={
            "from_account_id": a["id"],
            "to_account_id": b["id"],
            "amount": 20000,
            "fee_amount": 500,
        },
        headers={"Idempotency-Key": "ui-tr-1"},
    ).json()
    rev = client.post(
        f"/transactions/{transfer['id']}/reverse",
        headers={"Idempotency-Key": "ui-rev-1"},
    )
    assert rev.status_code == 201

    body = client.get("/ui/journal").json()
    assert body["total"] == 3
    assert [item["type"] for item in body["items"]] == ["reversal", "transfer", "deposit"]
    latest = body["items"][0]
    assert latest["reversal_of_id"] == transfer["id"]
    assert len(latest["entries"]) == 4  # 송금 2행 + 수수료 2행의 반대 방향 분개

    for item in body["items"]:
        assert item["total_debit"] == item["total_credit"]
        debit = sum(e["amount"] for e in item["entries"] if e["direction"] == "debit")
        credit = sum(e["amount"] for e in item["entries"] if e["direction"] == "credit")
        assert debit == credit == item["total_debit"]

    assert balance(client, a["id"]) == 50000
    assert balance(client, b["id"]) == 0

    # limit 파라미터가 최신 전표부터 자른다.
    limited = client.get("/ui/journal?limit=1").json()
    assert limited["total"] == 3
    assert len(limited["items"]) == 1
    assert limited["items"][0]["type"] == "reversal"


def test_ui_journal_does_not_conflict_with_existing_api(client):
    account = make_account(client, "charlie")
    res = client.get(f"/accounts/{account['id']}")
    assert res.status_code == 200
    assert client.get("/accounts").status_code == 200
    assert client.get("/ledger/verify").status_code == 200
    assert client.get("/openapi.json").status_code == 200
