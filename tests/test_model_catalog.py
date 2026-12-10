import datetime as dt
import json
from io import BytesIO

import pytest

from andvari import db, insights, model_catalog as catalog

NOW = dt.datetime(2026, 12, 10, 9, tzinfo=dt.UTC)


def model(ident, limit=100, input_price=0.15, multipliers=None):
    cost = {"text": {"input": {"price": input_price}, "output": {"price": 0.6}}}
    if multipliers is not None:
        cost["multipliers"] = multipliers
    return {"id": ident, "name": ident.upper(), "release_date": "2026-11-01", "created": 123,
            "go": {"monthly_usage": None if limit is None else {"go": limit, "go-plus": 200},
                   "training": False}, "cost": cost}


@pytest.fixture
def feed(monkeypatch):
    data = {"data": []}
    calls = []

    def open_catalog(request, timeout):
        assert request.full_url == catalog.CATALOG_URL
        assert request.get_header("User-agent") == "Andvari"
        assert request.get_header("Authorization") is None
        calls.append(request.full_url)
        return BytesIO(json.dumps(data).encode())

    monkeypatch.setattr(catalog.urllib.request, "urlopen", open_catalog)
    return data, calls


def test_catalog_baseline_and_refresh_intervals(feed):
    conn = db.connect(":memory:")
    data, calls = feed
    data["data"] = [model("free", limit=None), model("paid", limit=101.25)]
    assert catalog.refresh(conn, NOW, startup=True)
    assert not catalog.refresh(conn, NOW + dt.timedelta(hours=19), startup=True)
    assert not catalog.refresh(conn, NOW + dt.timedelta(hours=23))
    assert len(calls) == 1
    free, paid = conn.execute("SELECT * FROM model_catalog ORDER BY model").fetchall()
    assert free["monthly_usage_usd_micros"] is None
    assert (paid["provider"], paid["monthly_usage_usd_micros"], paid["input_price_usd_micros"],
            paid["output_price_usd_micros"], paid["training"], paid["release_date"]) == (
                "opencode-go", 101_250_000, 150_000, 600_000, 0, "2026-11-01")
    assert dt.datetime.fromisoformat(paid["first_seen"]) == NOW
    assert conn.execute("SELECT COUNT(*) FROM model_catalog_change").fetchone()[0] == 0
    assert catalog.refresh(conn, NOW + dt.timedelta(hours=21), startup=True)
    assert len(calls) == 2


def test_catalog_changes_and_insight_without_usage(feed):
    conn = db.connect(":memory:")
    data, _ = feed
    data["data"] = [model("up"), model("down"), model("removed"), model("peak")]
    assert catalog.refresh(conn, NOW)
    later = NOW + dt.timedelta(days=1)
    rule = {"when": {"utc_days": {"in": ["fri"]}}, "factor": 2}
    data["data"] = [model("up", limit=120.5, input_price=0.2), model("down", limit=75), model("new"),
                    model("peak", multipliers=[rule])]
    assert catalog.refresh(conn, later)
    changes = {(r["model"], r["kind"]): r for r in conn.execute("SELECT * FROM model_catalog_change")}
    assert changes.keys() == {("up", "limit_changed"), ("up", "price_changed"), ("down", "limit_changed"),
                              ("new", "added"), ("removed", "removed"), ("peak", "price_changed")}
    assert json.loads(changes["up", "limit_changed"]["after"]) == 120_500_000
    assert json.loads(changes["up", "price_changed"]["before"])["input_price_usd_micros"] == 150_000
    removed = conn.execute("SELECT * FROM model_catalog WHERE model = 'removed'").fetchone()
    assert dt.datetime.fromisoformat(removed["last_seen"]) == NOW
    assert dt.datetime.fromisoformat(removed["removed_at"]) == later
    insight, = insights.insights(conn, later.date())
    assert "Model NEW dołączył do katalogu." in insight["detail"]
    assert "Limit modelu UP wzrósł (100 USD → 120,5 USD)." in insight["detail"]
    assert "Limit modelu DOWN spadł (100 USD → 75 USD)." in insight["detail"]
    assert insights.insights(conn, later.date() + dt.timedelta(days=7)) == []

    data["data"].append(model("removed"))
    assert catalog.refresh(conn, later + dt.timedelta(days=1))
    restored = conn.execute("SELECT * FROM model_catalog WHERE model = 'removed'").fetchone()
    assert restored["removed_at"] is None and restored["first_seen"] == removed["first_seen"]
    assert conn.execute("SELECT kind FROM model_catalog_change WHERE model = 'removed'"
                        " ORDER BY rowid DESC").fetchone()[0] == "added"


def test_catalog_failure_leaves_snapshot_and_fetch_time_unchanged(feed):
    conn = db.connect(":memory:")
    data, _ = feed
    data["data"] = [model("initial")]
    assert catalog.refresh(conn, NOW)
    earlier = list(conn.iterdump())
    later = NOW + dt.timedelta(days=1)
    data["data"] = [model("replacement"), {"id": "invalid"}]
    assert not catalog.refresh(conn, later)
    assert list(conn.iterdump()) == earlier
    data["data"] = []
    assert catalog.refresh(conn, later)
    assert conn.execute("SELECT kind FROM model_catalog_change").fetchone()[0] == "removed"
