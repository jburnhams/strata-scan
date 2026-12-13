# strata-scan

Scanned books in, pages and text out. Give it a PDF (an Internet Archive scan, say) or a folder of photographs and it:

1. **imports** the scans, drawing each PDF page at the resolution of the scan inside it;
2. **finds the pages**: the page outline in each scan, right-angle orientation (0°/90°/180°/270° via Tesseract OSD with a `decide` fallback, then vision-language, for pure handwriting), exact-vertical stuck scanner sensor streaks removed before rotation, levelled (to the paper's edge, then to the lines of type), cropped, a two-page spread split at its gutter; covers and dark scans are kept whole;
3. **reads** each page — printed books with OCR (the `ocr` role of [strata-models](https://github.com/jburnhams/strata-models): Tesseract today), cutting out **pictures** (engravings, diagrams) as what is ink but not text, marking pages text, picture, cover or blank, and taking the running head as the page's label; handwritten or mixed documents (`--mode handwritten`) are rendered as crisp 1-bit monochrome (pure black ink on pure white paper, folded black corners removed, solid divider lines, exported as lossless 1-bit PDF pages with an invisible searchable text layer), transcribed directly with a vision-language model (`handwriting` setting) into Markdown (preserving handwriting, printed form text and ticked checkboxes), and marked text or blank; scanned photographs (`--mode photos`) are cropped off the scanner bed, paired across duplicate rotated passes (preserving adjacent front/back order), merged with vertical streak and single-pass dust/hair masking via `strata_python.scan`, oriented upright via strata-models' `decide` role (`vision-language` as the fallback), and exported as clean merged raw PNGs in `export/photos/` and `book.zip`;
4. **exports** `book.md` (paragraphs rejoined, running heads dropped, pictures in place), `book.txt`, a searchable `book.pdf` and a `book.zip` with the pictures.

Every guess is a first draft a person corrects in the web app: turn or re-crop a page, split or join a spread, draw or remove a picture, type over the text. Corrections survive a re-run.

It is built on [strata-react](https://github.com/jburnhams/strata-react) (web), [strata-python](https://github.com/jburnhams/strata-python) (server plumbing) and the shared database (schema `stratascan`), from [python-app-template](https://github.com/jburnhams/python-app-template). [diary-study](https://github.com/jburnhams/diary-study) is the prior art.

## Quick start

```bash
uv sync                                         # .venv from uv.lock (install uv: https://docs.astral.sh/uv/)
uv run strata-scan doctor                       # check the environment
uv run strata-scan add ~/books/punch.pdf --title "Punch and Judy"   # import, find pages, read, export
uv run strata-scan books                        # every book and its state
uv run strata-scan run 1 read export            # run stages again (import, detect, read, export; rebuild and pictures only when named)
uv run strata-scan serve                        # the web app on http://127.0.0.1:8368/
```

Reading needs strata-models running with its `ocr` role (`STRATA_MODELS_URL`, default `http://127.0.0.1:8366`), which needs the `tesseract` command (Tesseract 5 and its `eng` data) on that machine. The records need a database: the shared one by default (see AGENTS.md, Database), or `STRATASCAN_DATABASE_URL=sqlite:////abs/path/scan.db` for a trial run (`uv run strata-db migrate --url ...` once). Pictures go in the data folder (`strata-scan set data_dir /abs/folder` or `STRATASCAN_DATA`). Settings: `max_dpi` (600: the most a PDF page is drawn at), `workers` (4: pages worked on at once) `correct` (`claude-haiku-5-5-api`: the vision-language model that corrects each text page's OCR against the page, about $0.0007 a page; `off` for Tesseract alone) `layout` (`claude-haiku-5-5-api`: the model that reads each text page's layout first; `off` for Tesseract's blocks) and `layout_fallback` (`claude-opus-5-5-api`: the model that lays out again, in one batch, the pages that fail the gate when set from the first, about 3 cents a page; `off` for none). They need those models on strata-models. A rebuild asks the font proposer (Sonnet) about a sample of six pages of the book once, and every page is fitted with that shortlist; all its Claude calls go through strata-models' batch API.

`strata-scan run BOOK rebuild export` (the Set in type button) sets every page of the book again into `book-rebuilt.pdf`, the finished PDF: text pages in matched type (a plain page of running text for about 0.6 cents, a page of display type or with pictures for about 5, and minutes of CPU), picture pages as their pictures cut onto clean paper (in colour where printed in colour), covers and photographs of the spine and edges whole and trimmed to the book (from the whole scan, off its backdrop), patterned endpapers whole, and any other leaf as what is written or stamped on it lifted onto white (`marks.py`: handwriting, a bookplate, a shelf mark; the paper, its stains and foxing taken out, using the book's paper colour from its text pages), or a true blank when there is nothing. No page is left as its scan. A page already made as it would be made now (a text page that passed, any other made this way) is kept, so a second run redoes only what failed or changed. Each text page is checked (`gate.py`: words kept, characters overlapping, ink against the scan, symbols drawn, type sizes); one that fails is set again with the lines the OCR missed put on their rows of ink (`rows.py`), then from another reader (docTR with Claude's text), each kept only if it passes, and a page that fails every route keeps its first setting and is listed on the Book screen as "Look at type". It is never part of a normal run.

The Compare screen (`/books/ID/compare`, or `strata-scan compare BOOK` for the list) puts each page as scanned beside the same page in the finished PDF, as one page or as the book's spreads, side by side, one above the other, or laid over each other (swipe, fade or multiply, blink, difference, and an ink match that colours what only the scan or only the finished page has), and opens on the pages to look at: those the gate failed, whose ink agrees with the scan's under half over the whole page, that lost the scan's ink (a picture cut short or left out), or that are another shape (`compare.py`).

The Pictures screen (`/books/ID/pictures`) lists every picture cut from the book with its kind (engraving, woodcut, halftone, photograph... and whether it is line art), as strata-models' `image-kind` role says, and lays each line-art picture over its SVG drawing from the `vectorise` role, in the same views as the Compare screen. Nothing is asked until the book's `pictures` stage runs ("Find kinds and redraw", or `uv run strata-scan run ID pictures`); the answers are kept beside each picture (`pictures.py`). A picture of type (display type, an advert cut as a picture) is not redrawn: the rebuild sets its lines in matching type with the page; one printed at an angle (more than 2° off its page's lines, so not the scan's skew) is kept as a picture until type can be set at an angle.

On both screens a person can mark what is wrong: **Mark issues** (or M) turns on a thick, half see-through bright marker, each mark opens a box to say what is wrong (optional), Undo (or U) takes back the last mark, note or removal, and the marks are listed under the pictures to write a note later or remove one. Marks are vectors (strata-react's drawing tools) kept with the page or picture (`feedback.py`), a moment after the last change; one page at a time, so a spread is compared but not marked. `strata-scan feedback BOOK` (or `GET /api/books/ID/feedback`) lists every mark: the page or picture, where it is as shares of it, and its note.

For hot-reload frontend development, run `./strata-scan serve` in one terminal and `cd web && npm run dev` in another (Vite proxies `/api` to `127.0.0.1:8368`).

## Documentation

| Document | What it is |
|---|---|
| [docs/overview.md](docs/overview.md) | The design brief: goals, architecture, layout. |
| [docs/implementation-plan.md](docs/implementation-plan.md) | Milestones and what to build next, in order. |
| [docs/progress.md](docs/progress.md) | The log of what was tried, measured and decided. |
| [docs/deploying.md](docs/deploying.md) | Running it as a service behind a reverse proxy. |
| [AGENTS.md](AGENTS.md) | Repository conventions and commands (for people and coding agents). |

## Tests

```bash
uv sync                                 # runtime + dev dependencies from uv.lock
uv run pytest tests/unit --cov                 # unit tests + coverage (CI gates on fail_under in pyproject.toml)
uv run pytest tests/integration -n auto        # CLI and HTTP API end-to-end
scripts/check                           # the whole gate (strata-check from strata-python): lockfile, ruff lint + format, pyright strict, ty, unit tests + coverage
cd web && npm run test:coverage:gate    # web unit + jsdom integration tests against coverage-floor.json
cd web && npm run storybook             # every screen in every server state, on :6006
cd web && npm run test:visual           # build the app and Storybook, then screenshot both light and dark against tests/visual/baselines/
```

The Python tests run the real `tesseract` (install Tesseract 5 with English data: `apt install tesseract-ocr`, `brew install tesseract`, `choco install tesseract`). The web app needs Node 26 (`.nvmrc`). The visual suite needs the Chromium of the pinned Playwright: `cd web && npx playwright install chromium`. Write baselines on Linux in that Chromium (as CI does); look at the diffs in `web/tests/visual/output/` before accepting any.

See [tests/README.md](tests/README.md) and [web/tests/README.md](web/tests/README.md) for the test layout, hermetic fixtures, and file-ownership conventions.
