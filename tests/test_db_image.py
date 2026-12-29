"""The stack's database image (docker/db), and what names it, kept in step."""

import hashlib
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "docker" / "db"
CI = (ROOT / ".gitlab-ci.yml").read_text()


def content_hash():
    """What the db-image job computes: sha256 of the Dockerfile then the entrypoint."""
    data = (DB / "Dockerfile").read_bytes() + (DB / "sss-db-entrypoint.sh").read_bytes()
    return hashlib.sha256(data).hexdigest()[:12]


def db_service(name):
    """The text of a compose file's db service (up to the next service)."""
    text = (ROOT / name).read_text()
    return re.search(r"^  db:\n(.*?)(?=^  \S)", text, re.M | re.S).group(1)


def job(name):
    return re.search(rf"^{re.escape(name)}:\n(.*?)(?=^\S)", CI, re.M | re.S).group(1)


def test_ci_tag_matches_the_image_content():
    tag = re.search(r"^  DB_IMAGE: (\S+)$", CI, re.M).group(1)
    want = f"$CI_REGISTRY_IMAGE/db:19-3.7-{content_hash()}"
    assert tag == want, f"docker/db changed: set DB_IMAGE in .gitlab-ci.yml to {want}"


def test_ci_base_is_the_dockerfiles():
    base = re.search(r"^FROM (\S+)", (DB / "Dockerfile").read_text(), re.M).group(1)
    assert f"DB_BASE: {base}\n" in job("db-image")


def test_tests_and_deploys_use_it():
    test = job("test")
    assert "- name: $DB_IMAGE\n      alias: db" in test
    assert re.search(r"needs: \[.*db-image.*\]", test)
    for name in ("deploy-dev", "deploy-release"):
        assert re.search(r"needs: \[.*db-image.*\]", job(name))
    script = job(".deploy_template")
    # The database (and any move to 19) first, then everything else.
    assert script.index("--wait-timeout 3600 db\n") < script.index("--remove-orphans")


@pytest.mark.parametrize("name", ["docker-compose.deploy.yml", "docker-compose.aprs.yml"])
def test_deployed_stacks_name_the_image(name):
    db = db_service(name)
    assert "    image: ${DB_IMAGE:?" in db
    assert "      start_period: 1h\n" in db  # a long move to 19 isn't "unhealthy"
    assert "PG_UPGRADE_MODE: ${PG_UPGRADE_MODE:-copy}" in db
    assert "PG_AUTO_UPGRADE: ${PG_AUTO_UPGRADE:-true}" in db


def test_local_stack_builds_it():
    db = db_service("docker-compose.yml")
    assert "    build: docker/db\n" in db
    assert "      start_period: 1h\n" in db


def test_no_stack_left_on_the_stock_image():
    for name in ("docker-compose.yml", "docker-compose.deploy.yml", "docker-compose.aprs.yml"):
        assert "postgis/postgis:18" not in (ROOT / name).read_text()


@pytest.mark.skipif(not shutil.which("bash"), reason="no bash")
def test_entrypoint_parses():
    subprocess.run(["bash", "-n", str(DB / "sss-db-entrypoint.sh")], check=True)


@pytest.mark.parametrize("name", ["docker-compose.deploy.yml", "docker-compose.yml"])
def test_server_settings_come_from_the_env_file(name):
    db = db_service(name)
    for setting, env in (("shared_buffers", "PG_SHARED_BUFFERS"), ("work_mem", "PG_WORK_MEM"),
                         ("max_wal_size", "PG_MAX_WAL_SIZE"),
                         ("max_parallel_workers", "PG_MAX_PARALLEL_WORKERS")):  # fmt: skip
        assert f"      - {setting}=${{{env}:-" in db
    assert "shared_preload_libraries=pg_stat_statements" in db
    assert "    shm_size: 256mb\n" in db
    assert "    oom_score_adj: ${PG_OOM_SCORE_ADJ:-0}\n" in db


def test_worker_concurrency_is_optional():
    entry = (ROOT / "docker" / "entrypoint.sh").read_text()
    assert '${CELERY_CONCURRENCY:+--concurrency "$CELERY_CONCURRENCY"}' in entry


def test_moving_tags_follow_the_app():
    dev = job("deploy-dev")
    assert 'for tag in dev "${db_tag%%-*}"; do' in dev  # db:dev and db:19
    assert dev.index("db_tag=") > dev.index("!reference [.deploy_template")  # after deploying
    release = job("ghcr-publish")
    assert 'for release_tag in "$CI_COMMIT_TAG" latest; do' in release
    assert 'docker push "$CI_REGISTRY_IMAGE:$release_tag"' in release
    assert 'docker push "$CI_REGISTRY_IMAGE/db:$release_tag"' in release
    assert 'docker push "$CI_REGISTRY_IMAGE/db:${db_tag%%-*}"' in release
    tag = re.search(r"^  DB_IMAGE: \S+:(\S+)$", CI, re.M).group(1)
    assert tag.split("-")[0] == "19"  # db:19 is the PostgreSQL major


def test_images_rebuild_fresh_when_stale():
    for name, label in (("db-image", "db.built"), ("ci-image", "ci.built")):
        script = job(name)
        assert "--no-cache" in script and f'--label "{label}=$(date +%s)"' in script
        assert 'REFRESH_DAYS: "6"' in script


def test_release_publication_is_independent_of_production():
    deploy = job("deploy-release")
    assert "stage: production" in deploy
    assert "needs: [ghcr-publish, db-image]" in deploy
    assert "when: manual" in deploy and "allow_failure: true" in deploy
    assert 'APP_IMAGE: "$CI_REGISTRY_IMAGE:$CI_COMMIT_TAG"' in deploy
    assert 'DB_IMAGE: "$CI_REGISTRY_IMAGE/db:$CI_COMMIT_TAG"' in deploy
    publish = job("ghcr-publish")
    assert "if: *protected_release" in publish
    assert "docker compose" not in publish
    assert "ENV_FILE" not in publish
