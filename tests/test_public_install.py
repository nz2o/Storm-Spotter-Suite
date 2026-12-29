"""Exercise the public installer without a network or a Docker daemon."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def run_installer(tmp_path, *args):
    for name, body in {
        "curl": 'cp "$SOURCE/docker-compose.deploy.yml" "$4"',
        "docker": 'echo "$@" >> "$SOURCE_LOG"\nif [ "$1" = volume ]; then echo "${EXISTING:-}"; fi',
    }.items():
        program = tmp_path / name
        program.write_text("#!/bin/sh\n" + body + "\n")
        program.chmod(0o700)
    return subprocess.run(
        ["sh", ROOT / "install.sh", *args],
        cwd=tmp_path,
        env={
            **os.environ,
            "SOURCE": str(ROOT),
            "SOURCE_LOG": str(tmp_path / "commands"),
            "PATH": f"{tmp_path}:/usr/bin:/bin",
        },
        capture_output=True,
    )


@pytest.mark.parametrize("tag", ["dev", "latest"])
def test_public_channel(tmp_path, tag):
    result = run_installer(tmp_path, tag)
    assert result.returncode == 0
    project = tmp_path / "storm-spotter-suite"
    config = project / ".env"
    lines = config.read_text().splitlines()
    assert lines == [
        f"APP_IMAGE=ghcr.io/nz2o/storm-spotter-suite:{tag}",
        f"DB_IMAGE=ghcr.io/nz2o/storm-spotter-suite/db:{tag}",
        "PUBLIC_BIND=127.0.0.1",
        "ADMIN_BIND=127.0.0.1",
    ]
    assert config.stat().st_mode & 0o077 == 0
    assert (project / "docker-compose.deploy.yml").read_bytes() == (
        ROOT / "docker-compose.deploy.yml"
    ).read_bytes()
    assert (tmp_path / "commands").read_text().endswith("up -d --wait\n")
    config.write_text("keep")
    assert run_installer(tmp_path, tag).returncode != 0
    assert config.read_text() == "keep"


def test_refuses_unknown_tag_and_existing_volumes(tmp_path, monkeypatch):
    assert run_installer(tmp_path, "other").returncode == 2
    monkeypatch.setenv("EXISTING", "existing_volume")
    assert run_installer(tmp_path).returncode == 1
    assert not (tmp_path / "storm-spotter-suite").exists()
