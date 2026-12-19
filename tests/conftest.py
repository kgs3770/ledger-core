import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app import services
from app.db import Base, get_db, make_engine
from app.main import app


@pytest.fixture()
def client(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with TestingSession() as db:
        services.seed_system_accounts(db)

    def override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def make_account(client, name="김광성"):
    res = client.post("/accounts", json={"owner_name": name})
    assert res.status_code == 201
    return res.json()


def deposit(client, account_id, amount, key):
    return client.post(
        "/transactions/deposit",
        json={"account_id": account_id, "amount": amount},
        headers={"Idempotency-Key": key},
    )


def balance(client, account_id):
    res = client.get(f"/accounts/{account_id}")
    assert res.status_code == 200
    return res.json()["balance"]
