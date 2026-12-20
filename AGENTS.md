# agent-sessiond

- Read `DESIGN.md` before changing behavior. It says how the system works, why, and which tests pin the tricky cases.
- A change in behavior updates `DESIGN.md` in the same commit, and `README.md` too when users see it.
- No dated specs or plans in the repo. Plans stay out of git; decisions go into `DESIGN.md`.
- Tests: `python3 -m unittest discover -s tests -v`. Lint: `ruff check .`. Both green before every commit.
- Code must run on Python 3.10 (Ubuntu 22.04) and on Arch. `ruff.toml`'s `target-version` enforces the syntax part.
