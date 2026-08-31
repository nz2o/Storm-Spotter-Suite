# Installation

## Requirements

- _Runtime/language version_
- _Package manager_
- _External services or dependencies_

## Local Installation

```
git clone https://example.org/example/storm-spotter-suite.git
cd storm-spotter-suite
# install steps
```

## Configuration

_Environment variables, config files, secrets._

## CI/CD (optional, encouraged)

This project includes a starting [.gitlab-ci.yml](../.gitlab-ci.yml) with SAST and Secret Detection enabled via GitLab's Auto-DevOps template.

- **Pipeline stages:** build, test, deploy, review, dast, staging, canary, production, incremental rollout, performance, cleanup, secret-detection
- **Security scanning:** [SAST](https://docs.gitlab.com/user/application_security/sast/) and [Secret Detection](https://docs.gitlab.com/user/application_security/secret_detection/pipeline/configure/) run automatically
- To extend: add build/test/deploy jobs specific to this project's stack

## Verifying the Install

_How to confirm the app is running correctly (smoke test, health check, etc.)._

## Recommended Tooling

Not required — the app itself is editor-agnostic — but if you're using [VS Code](https://code.visualstudio.com/), opening this repo will prompt you to install a few recommended extensions (defined in [.vscode/extensions.json](../.vscode/extensions.json)):

- **[GitLab Workflow](https://marketplace.visualstudio.com/items?itemName=GitLab.gitlab-workflow)** — this project is hosted on GitLab; lets you work with issues/MRs/CI pipelines from the editor
- **[Python](https://marketplace.visualstudio.com/items?itemName=ms-python.python)** — the project's language (see [requirements.md](requirements.md), Technology Stack)
- **[Docker](https://marketplace.visualstudio.com/items?itemName=ms-azuretools.vscode-docker)** and **[Dev Containers](https://marketplace.visualstudio.com/items?itemName=ms-vscode-remote.remote-containers)** — matches the project's Docker-first deployment model

If you use a different editor, that's fine — there's nothing VS Code-specific about the app itself.
