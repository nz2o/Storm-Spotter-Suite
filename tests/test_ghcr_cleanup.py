import runpy
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import pytest

cleanup = runpy.run_path(str(Path(__file__).parents[1] / "docker/ghcr_cleanup.py"))
cutoff = datetime(2026, 12, 29, tzinfo=UTC)


def version(i, tags=(), date="2026-12-27T00:00:00Z"):
    return dict(id=i, name=f"sha256:{i}", metadata={"container": {"tags": tags}}, updated_at=date)


@pytest.mark.parametrize("apply", [True, False])
def test_prune(monkeypatch, apply):
    items = [
        version(1, ["dev"]),
        version(2, ["latest"]),
        version(3),
        version(4, date=cutoff.isoformat()),
        version(5),
        version(6),
    ]
    api = Mock(side_effect=[items, version(5, ["restored"]), version(6), None])
    request = Mock(
        side_effect=lambda host, path, *args: (
            {"token": "anonymous"}
            if path.startswith("/token")
            else {"manifests": [{"digest": "sha256:3"}]}
            if path.endswith(":1")
            else {"layers": []}
        )
    )
    prune = cleanup["prune"]
    monkeypatch.setitem(prune.__globals__, "github", api)
    monkeypatch.setitem(prune.__globals__, "request", request)
    prune("storm-spotter-suite/db", cutoff, apply)
    assert api.call_count == 3 + int(apply)
    if apply:
        api.assert_called_with(
            "/user/packages/container/storm-spotter-suite%2Fdb/versions/6", "DELETE"
        )


def test_pages(monkeypatch):
    versions = cleanup["versions"]
    api = Mock(side_effect=[list(range(100)), [100]])
    monkeypatch.setitem(versions.__globals__, "github", api)
    assert list(versions("/versions")) == list(range(101))
    api.assert_called_with("/versions?per_page=100&page=2")
