"""Prune old untagged GHCR versions. Preview unless the maintenance schedule opts in."""

import json
import os
from datetime import UTC, datetime, timedelta
from http.client import HTTPSConnection
from urllib.parse import quote

PACKAGES = ("storm-spotter-suite", "storm-spotter-suite/db")


def request(host, path, token=None, method="GET"):
    headers = {"User-Agent": "storm-spotter-suite"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if host == "ghcr.io":
        headers["Accept"] = ", ".join(
            [
                "application/vnd.oci.image.index.v1+json",
                "application/vnd.docker.distribution.manifest.list.v2+json",
                "application/vnd.oci.image.manifest.v1+json",
                "application/vnd.docker.distribution.manifest.v2+json",
            ]
        )
    conn = HTTPSConnection(host, timeout=30)
    try:
        conn.request(method, path, headers=headers)
        response = conn.getresponse()
        if response.status != (204 if method == "DELETE" else 200):
            raise RuntimeError(f"{host} returned HTTP {response.status} for {method} {path}")
        if method == "GET":
            return json.load(response)
    finally:
        conn.close()


def github(path, method="GET"):
    return request("api.github.com", path, os.environ["GHCR_CLEANUP_TOKEN"], method)


def versions(path):
    page = 1
    while True:
        batch = github(f"{path}?per_page=100&page={page}")
        yield from batch
        if len(batch) < 100:
            break
        page += 1


def children(package, roots):
    """Walk public indexes so untagged platform manifests and attestations survive."""
    repo = f"nz2o/{package}"
    token = request("ghcr.io", f"/token?service=ghcr.io&scope=repository:{repo}:pull")["token"]
    pending = set(roots)
    keep = set()
    while pending:
        digest = pending.pop()
        manifest = request("ghcr.io", f"/v2/{repo}/manifests/{digest}", token)
        keep.add(digest)
        if "manifests" in manifest:
            pending.update(m["digest"] for m in manifest["manifests"] if m["digest"] not in keep)
        elif "layers" not in manifest:
            raise ValueError("Unknown image manifest format")
    return keep


def tags(version):
    return version["metadata"]["container"]["tags"]


def prune(package, cutoff, apply):
    path = f"/user/packages/container/{quote(package, safe='')}/versions"
    # Finish pagination before deleting anything. Deletions shift later pages.
    items = list(versions(path))
    roots = {v["name"] for v in items if tags(v)}
    if not roots:
        raise ValueError(f"No tagged versions in {package}")
    candidates = [
        v for v in items if not tags(v) and datetime.fromisoformat(v["updated_at"]) < cutoff
    ]
    if not candidates:
        print(f"{package}: no old untagged versions")
        return
    keep = children(package, roots)
    for version in candidates:
        if version["name"] in keep:
            continue
        url = f"{path}/{version['id']}"
        current = github(url)
        if (
            tags(current)
            or current["name"] != version["name"]
            or datetime.fromisoformat(current["updated_at"]) >= cutoff
        ):
            continue
        if apply:
            github(url, "DELETE")
        print(package, "deleted" if apply else "would delete", version["name"])


if __name__ == "__main__":
    cutoff = datetime.now(UTC) - timedelta(hours=24)
    for package in PACKAGES:
        prune(package, cutoff, os.environ.get("GHCR_APPLY_CLEANUP") == "1")
