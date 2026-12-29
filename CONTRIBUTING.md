# Contributing to Storm Spotter Suite

Bug reports, corrections to the manuals, and code changes are welcome. Keep feedback respectful and focused on the proposed change.

Use the public GitHub repository to get the source, report problems, and propose changes. You can run the project and its tests locally.

## Report a bug or propose a feature

Search the project’s **Issues** tab on GitHub first. If someone has already reported the problem, add any new details to that issue.

For a bug, include the version or commit, steps to reproduce it, what you expected, and what happened. For a documentation error, link to the page and identify the step that needs correction.

For a feature, describe who needs it and what they are trying to do. Discuss major changes in an issue before investing time in implementation, especially changes to alert delivery, permissions, or database design.

Keep credentials, private reports, and real location data out of issues, screenshots, logs, and commits. Use fictional examples. Report suspected vulnerabilities privately to the maintainer.

## Prepare a change

For a small documentation fix, open the file on GitHub and choose **Edit this file**. GitHub can create a fork and branch for you. Preview the change before opening a pull request.

For local work, fork the repository on GitHub. If you already have a fork, sync its `main` branch first. Copy the HTTPS URL from **Code** on your fork and substitute it below.

```sh
git clone YOUR_FORK_URL storm-spotter-suite
cd storm-spotter-suite
git switch -c fix-report-form main
```

Choose a branch name that describes your change. See [Local installation](docs/installation.md#local-installation) to run the app. Keep each pull request focused on one problem.

- **Documentation** — Use American spelling and match the labels people see in the app. Check relative links and preview the rendered Markdown. For a procedure, walk through the steps when possible.
- **Code** — Add tests for new behavior. For a bug fix, include a regression test when practical. Use test data and mock outbound integrations so tests cannot send live alerts.
- **Configuration** — Register site settings in `apps.core.conf`. Document defaults, setup steps, and upgrade effects in the [installation reference](docs/installation.md).
- **Database** — Include migrations and update the [schema](docs/schema/mvp1-ddl.sql) and [schema review](docs/schema/mvp1-schema-review.md). Verify that the application works with its normal database role.
- **User-facing changes** — Update the relevant [manuals](docs/manuals/README.md) and [requirements](docs/requirements.md). Include a screenshot for visible changes when it helps reviewers.

## Check your work

For documentation-only changes, preview the edited pages and check the links. If you’re working locally, run `git diff --check` before staging.

For code changes, install Python 3.15, [uv](https://docs.astral.sh/uv/), and GDAL. Set `POSTGRES_HOST`, `POSTGRES_PASSWORD`, and `REDIS_URL` for a dedicated PostgreSQL 19 database with PostGIS and a Redis instance. The Compose stack keeps these services on its internal network. Run these commands from the repository root with the test connection settings exported in your shell.

```sh
uv sync --frozen
uv run ruff format --check .
uv run ruff check .
uv run pytest -q
```

For model or settings changes, also run the Django checks from the repository root in a test environment.

```sh
(
  set -e
  cd src
  export DJANGO_SETTINGS_MODULE=spotter.settings.test
  DJANGO_SECRET_KEY=ci uv run python manage.py makemigrations --check --dry-run
  export DJANGO_SETTINGS_MODULE=spotter.settings.aprs
  uv run python manage.py makemigrations --check --dry-run
  uv run python manage.py check
)
```

## Submit a pull request

If you worked locally, review your changes for unintended files and sensitive data, then commit them on your branch. Push the branch to your fork.

```sh
git push -u origin HEAD
```

On GitHub, open a pull request from your branch to `main` in the original repository. Include enough detail for a reviewer to verify the change.

- What problem does this solve? Link the related issue if there is one.
- How can a reviewer reproduce the original problem and verify the fix?
- Which checks passed? Identify any checks you skipped and explain why.
- Does the change require a migration, configuration update, or operator action?

Review **Files changed** and respond to feedback on the pull request. Push follow-up commits to the same branch. The maintainer handles integration and deployment.

[Back to the README](README.md)
