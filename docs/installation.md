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
