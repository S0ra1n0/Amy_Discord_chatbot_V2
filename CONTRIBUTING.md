# Contributing

Amy is built by her owner together with Claude Code agents. The same rules apply to both.
[ARCHITECTURE.md](ARCHITECTURE.md) has the rules the code depends on;
[tests/README.md](tests/README.md) has the test suites.

## Workflow

1. **One task, one branch** off `main`, named `<type>/<short-slug>`, for example
   `fix/model-progress-stuck`. Types: `feat`, `fix`, `refactor`, `test`, `docs`, `chore`.
   Nothing is committed to `main` directly.
2. **Small commits**, one logical change each: about 300 changed lines at most, and a refactor
   never shares a commit with a feature. Message: `<type>: <3-12 words>`.
3. **A pull request to `main`** with four parts:
   - **Summary**: what and why, in a few lines.
   - **Evidence**: the checks run and their results, and what to try live in Discord, if anything.
   - **Merge danger**: one-way or two-way door, blast radius, and whether a restart, a `.env`
     change or a database migration is needed.
   - **Not touched**: what was deliberately left alone.
4. **CI** (`.github/workflows/checks.yml`) runs the offline suites and `pyright` on Windows. It
   must be green.
5. **Review**: every pull request gets a review comment that starts with a verdict, APPROVE or
   CHANGES REQUESTED. Findings are labelled **Critical** (blocks merge), **Required** (fix before
   merge), **Nit** or **FYI**. Fixes go in new commits on the same branch, and the author replies
   to each finding.
6. **The owner merges** (squash), pulls `main` and restarts Amy.

## Definition of done

- A regression test for every bug fix, listed in `tests/README.md`. New tests are
  mutation-checked: with the fix undone, they fail.
- The offline suites and `pyright` (0 errors) pass, also in a virtual environment without the
  optional TTS packages.
- `README.md` is updated for every fix and feature, `ARCHITECTURE.md` when a rule or a named
  helper changes, `.env.example` for a new setting.

## Code style

- New logic goes in a module as a small pure helper, then is wired into `Amy_chatbot_V2.py`.
- Comments are kept to a minimum: see [ARCHITECTURE.md](ARCHITECTURE.md), "Comments".
- Line endings are LF everywhere.

## Never commit or post

`.env`, the database (`amy_memory.db`), logs, model folders or local notes. The repository is
public, so tokens, Discord user or server IDs and chat logs never go in an issue, a pull request
or a comment either.
