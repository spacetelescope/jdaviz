# Agent guidance

Start with the [developer setup guide](docs/setup/local.rst) and [developer documentation](docs/dev/index.rst). Keep changes focused, follow existing patterns, and preserve compatibility.

For issue-driven work, check for an existing PR and consider commenting to claim the issue before starting; maintainer confirmation is not required.

Do not create issues or PRs, or post comments or reviews. Prepare drafts for the user instead.

## Setup and checks

- Install the checkout for development with `pip install -e .`; see the [setup guide](docs/setup/local.rst) for the initial-install caveat.
- Run focused tests with `tox -e py312-test -- <test path>`; use an available supported Python environment from `tox.ini`.
- Run the style check with `tox -e codestyle`.
- Run relevant checks and report the exact commands and results. Be clear about checks not run.

## AI-assisted changes

- Disclose AI assistance in the PR description, including the tools used and how they contributed, as requested in the [PR template](.github/PULL_REQUEST_TEMPLATE.md).
- Review and verify all changes yourself, and be able to explain what they do.
