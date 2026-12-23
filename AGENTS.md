# Repository Guidelines

This file is for people and coding agents (`CLAUDE.md` imports it). It is the basis for the same file in every app made from [python-app-template](https://github.com/jburnhams/python-app-template): when you start an app from the template, keep the sections, replace the descriptions of the sample code with your app's, and keep what is true for every app unchanged so the template can be updated into it later.

## What this is

strata-scan turns scanned books (a PDF, or a folder of pictures) into pages and text: it finds each page in a scan (level, cropped, a spread split in two), reads it (OCR through the `ocr` role of [strata-models](https://github.com/jburnhams/strata-models)), cuts out the pictures, lets a person correct any of that, and exports Markdown, plain text, a searchable PDF and a zip. A Python backend (FastAPI + CLI) and a React frontend built on [strata-react](https://github.com/jburnhams/strata-react), made from [python-app-template](https://github.com/jburnhams/python-app-template); its prior art is [diary-study](https://github.com/jburnhams/diary-study) (a handwritten diary).

- The work is four stages and two only run when asked (`pipeline.py`): **import** (`sources.py`: PDF pages drawn at the resolution of the scan inside, pictures copied), **detect** (`geometry.py` + `orient.py`: page outline, right-angle orientation 0°/90°/180°/270° via Tesseract OSD with VLM fallback, fine skew angle, crop, spread split; covers kept whole; in a book scanned with no bed, a page found as a strip of its scan is the whole scan; for `mode="photos"`, crops full-bed scans, pairs duplicate rotated passes while preserving front/back adjacency, merges with streak and dust/hair masking via `strata_python.scan`, and orients upright via strata-models' `vision-language` role), **read** (for `mode="printed"`: OCR, its correction, the layout, then `figures.py` for pictures, kinds and running heads; for `mode="handwritten"`: `handwriting.py` vision-language transcription directly to Markdown, skipping Tesseract, figures and running-head stripping; for `mode="photos"`: no-op), **rebuild** (`layout.py`: text pages set again in matching type; minutes and cents a page, so only when asked; `gate.py` checks each text page (its words, ink and symbols, and how it looks: `qc.py`); one that fails is set again from `rows.py`'s lines, then from another reader, and failing those keeps its first setting, listed to look at; every other page is set too: pictures on clean paper, covers and photographs of the book trimmed and placed in context on a blank page, patterns whole, any other leaf's handwriting and stamps lifted onto white (`marks.py`), blanks blank. The finished PDF holds no scans. A page already made as it would be made now is kept: a run redoes only what failed or changed), **pictures** (when asked: each picture's kind from strata-models' `image-kind` role and, for line art, an SVG drawing from its `vectorise` role, kept beside the picture by `pictures.py` for the Pictures screen), **export** (`export.py`). A `Runner` thread runs them in the server; the CLI runs them in-process. `compare.py` measures each finished page against its scan for the Compare screen (whole-page ink, lost ink, shape, and the gate's verdict read back, never made again); on it and the Pictures screen a person marks what is wrong, kept as vector marks with notes per page or picture by `feedback.py` (`strata-scan feedback BOOK` reads them back). Every stage keeps a person's work: a page marked `hand` is never re-detected, `text_edited` text is never replaced, hand-drawn pictures are kept.
- Records (books, scans, pages, pictures) are in the shared database (schema `stratascan`, `db/models.py`, `migrations/`); pictures are files in the data folder (`files.py` has the layout).
- Models never run here: OCR, correction, layout and type are jobs on strata-models (`strata_python.clients.models`, `STRATA_MODELS_URL`). Tests use `tests/utils/models_service.py`, a stand-in service running the real `tesseract`, and the `fake_models` fixture for the layout roles.

## Rules for every change

1. **Run `scripts/check` before every commit** (`--fast` skips the tests, `--fix` applies ruff). CI runs the same steps. Never skip, disable or quarantine a test or a check to get green.
2. **Keep the docs and the changelog in the same commit as the change**: add an entry to `CHANGELOG.md` (newest day first; a bold one-line title, what was asked, then bullets naming each file touched and what changed; say **new** for new files, and call out corrections to earlier claims), and update the README, this file and `docs/` where they stop being true.
3. **Write the why**: dense code with comments that say why, not what. Facts, commands, paths and decisions; link instead of repeating what another doc or upstream page already says.
4. **No secrets, no machine-specific details** in this repo. Say where a secret lives (an environment variable name, a password manager), never its value. Hostnames, addresses, user names, local paths and the owner's infrastructure belong in the owner's private docs, not here: examples use placeholders (`/home/ada/...`, `<port>`).
5. **Types are not optional**: everything in `src/` is fully annotated and passes `pyright` (strict) and `ty`; a new file is strict from its first commit. Style is `ruff format` at line length 120, not by hand.
6. **Tests come with the change**: unit tests for logic, integration tests for the CLI and HTTP API, web tests and stories for screens. Coverage floors only ratchet up.
7. **Say what you ran**: in the PR or the final message, list the commands you ran and their results, and name what you could not run.

## Layout and conventions

- Shared server code is the [strata-python](https://github.com/jburnhams/strata-python) library (read its `AGENTS.md`): `oslib`, the `Settings` class, `web.base_app`/`add_web`/`with_base`/`serve`, the `doctor`/`set`/`serve` CLI commands, the pytest plugin and the `strata-check` gate. Do not copy those modules into the app; if the library lacks something every app needs, change it there. This repo only declares its settings (`settings.py`), its own routes (`server/app.py`) and its own commands (`cli.py`).
- Python application code lives in `src/stratascan/` (the package name is changed per app, see the README); the React web app lives in `web/src/` and builds into `src/stratascan/server/static/`, which `app serve` serves at every non-API path.
- The web app follows strata-react's rules (its `CLAUDE.md`, "Building an app on Strata"): only Strata components and theme roles (no raw palette colours, arbitrary values or `dark:` overrides), every remote read `useLoad`/`useInfiniteLoad` → `DataView`/`InfiniteList` with skeleton and empty state, one filled button per view at a time (the `BulkBar` action takes it while rows are chosen), reversible removals through `useUndoable`, URL state for sort/tab, numbers and dates through `format`. Each screen in `web/src/screens/` opens with its one question. Something Strata lacks is raised as an issue on strata-react, not hand-built here.
- Cross-platform (Linux, macOS, Windows): OS differences (file locks, process liveness and termination, priority, how to start the CLI) live in `strata_python.oslib`; do not import `fcntl` or call `os.kill(pid, 0)` elsewhere (on Windows that terminates the process).
- Reverse-proxy support: the server gives every page a relative `<base href>` back to its root (`with_base` in `server/app.py`), the web build uses relative asset paths (`base: './'` in `vite.config.ts`), and `BASE` comes from the page's base URL (`web/src/api.ts`); it is React Router's `basename`. Any URL the app builds for `fetch`, `<img>` or an external link must go through `withBase`; in-app links are router paths.
- Docs live in `docs/`: `overview.md` (design brief), `implementation-plan.md` (milestones and next steps), `progress.md` (log of findings and decisions), `deploying.md` (running it as a service; keep it generic), `prompts/` (unattended agent prompts for backend unit, integration and web tests).

## Python tooling (uv)

- `uv sync` builds `.venv` from the committed `uv.lock`; `uv run <cmd>` runs inside it; `uv add <pkg>` / `uv add --group dev <pkg>` change dependencies (commit `pyproject.toml` and `uv.lock` together). Version, dependencies, the `app` entry point and every tool's configuration are in `pyproject.toml`; the version lives only there (`stratascan.__version__` reads it back). `./strata-scan` and `strata-scan.cmd` are thin wrappers for `uv run strata-scan`.
- `scripts/check` is `uv run --locked strata-check` (from strata-python): `uv lock --check`, `ruff check`, `ruff format --check`, `pyright` and `ty`, then the unit tests with coverage. Options such as the checked paths are in `[tool.strata-check]` in `pyproject.toml`.
- strata-python comes from PyPI, capped below its next minor release (while 0.x a minor may break: read its CHANGELOG before moving the cap); Dependabot moves the lock, and `uv lock --upgrade-package strata-python` does it by hand.
- `uv run pytest tests/unit --cov` runs the unit suite with coverage (random order via pytest-randomly; `-n auto` runs in parallel; `diff-cover` checks the lines a change touches). `uv run pytest tests/integration -n auto` runs the integration suite.
- `uv run strata-scan doctor` checks the environment; `uv run strata-scan add <pdf or folder>` imports, reads and exports a book; `books`, `run <book> <stages…>`, `export <book>`; `uv run strata-scan serve` runs the web server on port 8368. strata-models must be running for `read` (`STRATA_MODELS_URL`, default `127.0.0.1:8366`).
- Python coverage is calculated from the unit suite only (`fail_under` in `pyproject.toml`).
- Style: pytest style tests (`def test_...` with `assert`; use `monkeypatch`/`tmp_path` instead of patching globals by hand).

## Testing policy

Prefer real code over mocks. A test that runs the real thing finds the bugs that matter; a mock only proves the code agrees with the test.

- **Real by default**: real HTTP requests (against a real local server: the `http_server` fixture from the strata-python plugin, or its `live_app` fixture to run the app itself on a loopback port), real embedded databases (SQLite, or the Postgres service container, via the database project's `db_session` fixtures; see Database), real files in `tmp_path`, real subprocesses. In the web app that means MSW answering real `fetch` calls, never a stubbed `fetch` or a mocked module.
- **Mocks and fakes are the exception**: use one only for a true external (a paid or remote service, hardware, the clock) and only in quick unit tests that cover many cases where speed is the point. Never mock your own modules or the database. Even then, keep one test of the same path against the real thing.
- **Install what the tests need**: CI runners can have software installed. If code calls `ffmpeg`, install it (locally and in the workflow) and run it; do not mock it or skip when it is missing. Add the install to the workflow and say so in the README.
- **No silent skips, no swallowed errors**: a test must not pass or skip because something was missing or an exception was caught. `pytest.importorskip` is banned (ruff). A test is skipped only deliberately: a marker or `skipif` with a **reason** and an explicit switch, for example a 12 GB model that is too large for CI is `@pytest.mark.skipif(not os.environ.get("RUN_LARGE_MODEL"), reason="needs the 12 GB model; set RUN_LARGE_MODEL=1")` and runs on the machine that has it. Skips show in the summary (`-ra`); any new skip is mentioned in the PR.
- **Where tests need a lot of machine** (GPU, large models), mark them (`slow`, `gpu`), run them where that machine exists, and keep the marker documented in `tests/README.md`.

## Python tests

- Tests live under `tests/`, grouped by type:
  - `tests/unit/`: fast, isolated tests of pure logic and mocked boundaries (synthetic data, fakes). No external processes or network.
  - `tests/integration/`: end-to-end tests that run the CLI (in-process and as a subprocess) and the FastAPI HTTP API over real on-disk state.
  - `tests/utils/`: shared helpers (`fakes`, last-resort doubles for the outside world). The strata-python pytest plugin (configured by `strata_env_prefix` and `strata_tuning_vars` in `pyproject.toml`) makes every suite hermetic (isolated home and data dir, no network) and provides the `http_server` and `live_app` fixtures; `tests/conftest.py` holds the rest.
- Read `tests/README.md` before writing any Python test: fixtures, conventions, file-ownership rules and the per-module coverage ledger.

## Web

- Web tests live in `web/tests/{unit,integration,utils}` (vitest; unit runs in node, integration in jsdom through `renderRoutes` from `strata-react/testing`). Backend calls are answered by msw from `web/src/mocks/handlers.ts` (every endpoint the app calls needs a handler there; the same handlers serve Storybook and the visual suite); read `web/tests/README.md` before writing any. Stories live in `web/stories/`; visual baselines in `web/tests/visual/baselines/`.
- Commands, from `web/`: `npm install`, `npm run dev` (proxies `/api` to `strata-scan serve` on 8368), `npm run build` (writes into `src/stratascan/server/static/`), `npm run typecheck`, `npm run test:unit` (node), `npm run test:integration` (jsdom + msw), `npm run test:coverage:gate` (unit + integration together, what CI gates on: floors in `web/coverage-floor.json`, read by `web/vitest.gate.config.ts`), `npm run test:coverage` (unit only, informational), `npm run test:coverage:all` (unit + integration, no gate), `npm run storybook`, `npm run build-storybook`, `npm run test:visual` (builds the app and Storybook, then `strata-visual` compares every story and route state, light and dark, with the baselines), `npm run test:visual:update` (look at the diffs in `tests/visual/output/` first, say in the PR which baselines changed and why). Node 26 (`.nvmrc`). The web floors only ratchet up.

## Database

This app's records are in the shared database (schema `stratascan`; `STRATASCAN_DATABASE_URL` points it elsewhere, such as a SQLite file for a trial run). When an app needs one, use the shared database through strata-python's `strata_python.db`, not an ad-hoc `sqlite3` file or a database of its own. Its README (step 8) is the guide; the rules that matter to an agent:

- One shared database, one schema per app. Never one database per app: Postgres cannot join across databases.
- The app's models (typed SQLAlchemy records on the `Base` in `db/models.py`) and its Alembic migrations live in this repo; the library and the `strata-db` command come from strata-python's `[db]` extra.
- Models stay portable (generic SQLAlchemy types, a `server_default` on new NOT NULL columns) unless the app really needs Postgres features; then set `engine = "postgres"` in `[tool.strata-db]`.
- Every model change comes with a reviewed migration (`strata-db revision -m "..."`; autogenerate sees a rename as drop + add). CI runs `strata-db check`; tests use the plugin's `db_session` fixtures, never a mocked connection. If CI needs Postgres (pgvector, say), run it as a service container.
- Run migrations at app start (`Project.load(__file__).upgrade(engine)`) or with `strata-db migrate`.
- Connection settings come from the environment (see the guide); never put a URL with credentials in the repo.
- For data that is personal (photos, people, children) keep it out of git and behind a login.
- A worked example in this family: [bright-horizons](https://github.com/jburnhams/bright-horizons) (`src/bright_horizons/db/`, `migrations/`).
- If the database project lacks something an app needs, raise it as an issue on strata-python instead of working around it here.

## CI

`.github/workflows/unit.yml` (`strata-check --fast` once, then unit tests with coverage on Linux Python 3.11-3.13, macOS and Windows; web typecheck, coverage gate, build, Storybook build; visual regression) and `integration.yml` (integration tests on Linux, macOS and Windows, web component tests, a weekly dependency audit, weekly and on demand). `update-visual-baselines.yml` (manual) rewrites the visual baselines on the CI runner for a branch, which is how a Dependabot browser or icon bump gets new baselines. `.github/dependabot.yml` keeps uv, npm and Actions dependencies current. CI installs with `uv sync --locked`, so a stale lockfile fails the build. macOS runs apart, in `macos.yml` (the same steps), which no merge or release waits for; a failure there is still a failure to fix.

## Before you say it is done

`scripts/check` passes, the integration suite passes, the web checks you touched pass (`typecheck`, `test:coverage:gate`, `test:visual` for any UI change), the changelog has its entry, and the docs match the code. Report the commands and their results.
