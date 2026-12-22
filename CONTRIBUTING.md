# Contributing to JevDive

Thanks for helping. JevDive is small on purpose, so one person can read the
whole thing in an afternoon. Please keep it that way.

## Ways to help

- **Try it and report what broke.** Include your OS, model, and what you asked.
- **Pick an issue.** Look for [`good first issue`](https://github.com/DrGekoz/JevDive/labels/good%20first%20issue)
  and [`help wanted`](https://github.com/DrGekoz/JevDive/labels/help%20wanted).
- **Take a roadmap item.** Open an issue first so we can agree on the shape.
- **Improve the docs.** If something confused you, it will confuse others.

## Set up

```bash
git clone https://github.com/<you>/jevdive.git
cd jevdive
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev,voice]"
pytest
```

Run the app with `jevdive`, or one task with `jevdive run "..."`.
`jevdive doctor --ping` checks your setup.

Read [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) before larger changes.

## Pull requests

1. Branch from `main`.
2. Keep the change focused: one fix or feature per PR.
3. Add or update a test at the public edge of the module you changed
   (`Agent.run`, `ToolBox.call`, `needs_review`, …). Tests must not need a
   display, network or API key; see `tests/conftest.py` for the fakes.
4. Run `pytest` and make sure it passes.
5. Explain *why* in the PR description, and how you checked it works. For UI
   changes, add a screenshot or short clip.

### Adding a tool

1. Add its schema to `SCHEMAS` in `src/jevdive/tools.py`.
2. Handle it in `ToolBox.call`. Return `acted=True` if it changes the screen.
3. If it can do damage, add it to `ACTION_TOOLS` in `safety.py` and cover it in
   `needs_review`.
4. Add a test in `tests/test_tools.py`.

### Adding a provider preset

Add a line to `PRESETS` in `src/jevdive/config.py` and a row to the models
table in the README. The provider must speak the OpenAI Chat Completions API
with tool calls and image input.

## Style

- Plain, readable Python 3.10+. Type hints on public functions.
- Comments explain *why*, not *what*.
- No new dependency without a good reason; say why in the PR.

## Code of Conduct

This project follows the [Contributor Covenant](CODE_OF_CONDUCT.md). Be kind.
