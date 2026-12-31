"""Exercise the public installer without a network or a Docker daemon."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def run_installer(tmp_path, *args):
    for name, body in {
        "ip": 'echo "${TEST_ROUTE:-}"',
        "curl": 'cp "$SOURCE/docker-compose.deploy.yml" "$4"',
        "docker": """echo "$@" >> "$SOURCE_LOG"
if [ "$1" = volume ]; then echo "${EXISTING:-}"; fi
if [ "$1" = info ]; then echo "${TEST_DOCKER_MEMORY:-12884901888 true}"; fi""",
    }.items():
        program = tmp_path / name
        program.write_text("#!/bin/sh\n" + body + "\n")
        program.chmod(0o700)
    installer = ROOT / "install.sh"
    if (tmp_path / "proc").exists():
        # Model LXC procfs and cgroup files independently of the CI runner's limits.
        source = installer.read_text().replace("/proc/", "./proc/").replace("/sys/fs/", "./sys/fs/")
        installer = tmp_path / "install.sh"
        installer.write_text(source)
    return subprocess.run(
        ["sh", installer, *args],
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
        "COMPOSE_PROFILES=aprs",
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


@pytest.mark.parametrize("tag", ["latest", "dev"])
@pytest.mark.parametrize("address", ["10.12.34.56", "172.16.0.2", "172.31.255.3", "192.168.1.50"])
def test_private_route(tmp_path, monkeypatch, tag, address):
    monkeypatch.setenv("TEST_ROUTE", f"192.0.2.1 via 10.0.0.1 dev eth0 src {address} uid 0")
    result = run_installer(tmp_path, tag)
    assert result.returncode == 0
    assert f"http://{address}:8001/setup/" in result.stdout.decode()
    lines = (tmp_path / "storm-spotter-suite/.env").read_text().splitlines()
    assert f"PUBLIC_BIND={address}" in lines
    assert f"ADMIN_BIND={address}" in lines
    assert f"DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1,{address}" in lines


@pytest.mark.parametrize(
    "route,args",
    [
        ("dev eth0 src 10.12.34.56", ["dev", "--local-only"]),
        ("dev eth0 src 10.12.34.56", ["--local-only"]),
        ("dev eth0 src 203.0.113.50", []),
        ("dev eth0 src 172.32.1.2", []),
        ("dev eth0 src 10.0.0.999", []),
        ("dev docker0 src 172.17.0.1", []),
        ("dev wg0 src 10.0.0.1", []),
    ],
)
def test_loopback_only(tmp_path, monkeypatch, route, args):
    monkeypatch.setenv("TEST_ROUTE", route)
    result = run_installer(tmp_path, *args)
    assert result.returncode == 0
    assert b"http://127.0.0.1:8001/setup/" in result.stdout
    assert (
        "ADMIN_BIND=127.0.0.1" in (tmp_path / "storm-spotter-suite/.env").read_text().splitlines()
    )


@pytest.mark.parametrize("channel", ["dev", "latest"])
@pytest.mark.parametrize(
    "options,profiles",
    [
        ([], ["aprs"]),
        (["--no-aprs"], []),
        (["--tiger"], ["aprs,tiger"]),
        (["--no-aprs", "--tiger"], ["tiger"]),
        (["--tiger", "--local-only", "--no-aprs"], ["tiger"]),
    ],
)
def test_installer_profiles(tmp_path, monkeypatch, channel, options, profiles):
    monkeypatch.setenv("COMPOSE_PROFILES", "pg-upgrade")
    result = run_installer(tmp_path, channel, *options)
    assert result.returncode == 0
    lines = (tmp_path / "storm-spotter-suite/.env").read_text().splitlines()
    assert [
        line.split("=", 1)[1] for line in lines if line.startswith("COMPOSE_PROFILES=")
    ] == profiles


@pytest.mark.parametrize(
    "docker_gib,host_gib,controller,limit,expected",
    [
        (12, 64, "v2", "max", 6144),
        (6, 64, "v2", "max", 3072),
        (64, 8, "v2", "max", 4096),
        (64, 64, "v2", str(8 * 1024**3), 4096),
        (64, 64, "v1", str(12 * 1024**3), 6144),
    ],
)
def test_postgres_half_ram(
    tmp_path, monkeypatch, docker_gib, host_gib, controller, limit, expected
):
    monkeypatch.setenv("TEST_DOCKER_MEMORY", f"{docker_gib * 1024**3} true")
    proc = tmp_path / "proc"
    proc.mkdir()
    (proc / "meminfo").write_text(f"MemTotal: {host_gib * 1024**2} kB\n")
    (proc / "self").mkdir()
    group = tmp_path / "sys/fs/cgroup"
    if controller == "v2":
        (proc / "self/cgroup").write_text("0::/guest/shell\n")
        group /= "guest"
        name = "memory.max"
    else:
        (proc / "self/cgroup").write_text("4:memory:/\n")
        group /= "memory"
        name = "memory.limit_in_bytes"
    group.mkdir(parents=True)
    (group / name).write_text(limit + "\n")
    result = run_installer(tmp_path, "dev", "--tiger", "--postgres-half-ram", "--local-only")
    assert result.returncode == 0
    lines = (tmp_path / "storm-spotter-suite/.env").read_text().splitlines()
    assert f"Redis and OS share {expected} MiB" in result.stdout.decode()
    assert (b"8 GiB minimum" in result.stderr) == (expected < 4096)
    assert (b"12 GiB or more" in result.stdout) == (4096 <= expected < 6144)
    assert f"PG_MEMORY_LIMIT={expected}m" in lines
    assert f"PG_SHARED_BUFFERS={expected // 4}MB" in lines
    assert f"PG_EFFECTIVE_CACHE_SIZE={expected * 3 // 4}MB" in lines
    assert "COMPOSE_PROFILES=aprs,tiger" in lines


@pytest.mark.parametrize("info", ["0 true", "unknown true", "12884901888 false"])
def test_invalid_memory_stops_before_install(tmp_path, monkeypatch, info):
    monkeypatch.setenv("TEST_DOCKER_MEMORY", info)
    assert run_installer(tmp_path, "--postgres-half-ram").returncode != 0
    assert not (tmp_path / "storm-spotter-suite").exists()
