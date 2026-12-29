# Changelog

Newest first, grouped by day. One entry per change, in the same commit or PR as the change.

## 2026-12-29: browser faults are logged

- Takes strata-react 3.24.6 and starts its client log in the web app's `main.tsx`, so errors and slow or failed requests reach the site's collector.

## 2026-12-27

**Photos of pages in Display P3 or Adobe RGB come in as sRGB**
Asked: use the shared photo reader everywhere.
- `src/stratascan/sources.py`: a wide-colour picture is converted on import (strata-python's `images`); others are copied as before. Books already imported are not redone.
- `pyproject.toml`, `uv.lock`: strata-python 0.7 → 1.7.
- `tests/unit/test_wide_colour.py` (new).

## 2026-12-24: Python 3.13 or later

- `requires-python`, `uv.lock` and the lint and type-check targets now say 3.13, the version CI and the deployments already run.

## 2026-12-24: one CI job per PR

- `.github/workflows/ci.yml`: one Linux job with parallel steps replaces the separate jobs a PR waited for.
- `.github/workflows/extended.yml`: other platforms and older Pythons, which nothing waits for.

## 2026-12-23

**macOS CI runs in its own workflow, so nothing waits for it**
Asked: still see real macOS failures, without waiting for runners that are slow to start.

- **new** `.github/workflows/macos.yml`: the macOS jobs, moved as they were.
- The other workflows no longer have macOS in their matrices; docs that describe CI say so.

## 2026-12-12

**Orientation by the `decide` role (setting `orient` now defaults to `decide`)**
- `orient.py`: the VLM fallback for right-angle orientation (handwritten pages Tesseract cannot tell, photographs) now asks strata-models' `decide` role where the top of the scene is (top/right/bottom/left), not which clockwise turn fixes it, and falls back to the `vision-language` group when `decide` fails. `pipeline.py` queues the same call ahead. `orient=small` (or any model) still uses the old call.
- Why: the strata-models eval (docs `tech/code/strata-models/evals/2026-12-12-decide-orient-top.md`, 504 turned photos and pages, baseline the old Savant prompt) found Snap 83.9 % against 79.8 % (unclear) in 1.9 s against 18 s and nearly free, Liquid d1.3-ultra 89.9 % in 0.5 s; asked for the turn every decide model scored lower than the baseline, so the question wording matters. Needs strata-models #318 (the `decide` role's universal contract); until it is deployed the call fails and the fallback answers.

**Auto-4K Lanczos4 base upscale, `realplksr-nomos` FLUX detail upscaling, and upscale-proportional film grain (1.4 L)**
- `src/stratascan/enhance.py`: auto-upscale low-resolution photo bases toward 4K (`3840` long side, `min_ratio=1.6`) via `strata_python.tone.upscale_base_if_small` (leaving 600 DPI flatbed scans untouched), cap `flux3-klein` dimensions to `max_side=1408` and `1.3 MP` pixel budget for 12 GB VRAM safety, AI-upscale `flux3-klein` outputs via `strata-models` `upscale` role (`realplksr-nomos`, `models_upscale`) before `frequency_blend_detail`, and restore organic film grain proportionally to upscale ratio (`max_target_sigma=1.4` via `strata_python.tone.restore_upscale_grain`).
- `src/stratascan/export.py`: automatically export high-quality companion `.jpg` (`quality=95`, 4:4:4 subsampling, preserving embedded EXIF metadata) alongside lossless `.png` in `export/photos/`, `export/enhanced/`, and `book.zip`.
- `pyproject.toml`, `tests/unit/test_enhance.py`: bump to `strata-python[db,vision]>=0.7.13,<0.8` and add unit coverage for `models_upscale`, auto-upscale, and grain restore.

## 2026-12-11

**Period-faithful photo enhancement (`enhance`), phone/camera print rectification (`--mode camera`), and photo-back handwriting metadata**
Added an optional `enhance` stage for `mode="photos"` and `mode="camera"` collections, perspective rectification for phone/camera pictures of physical prints, and automatic handwritten back transcription + paired filename/PNG/EXIF metadata embedding, delegating shared tonal/look/rectification/metadata logic to `strata-python` (`strata-python[db,vision]>=0.7.12,<0.8`).
- `src/stratascan/enhance.py`: **new** — classifies each photo via `strata-models`' `decide` role by default (or `vision-language` `preset="photo-context-v1"` when configured with a VLM), skips photograph backs before colour estimation, reads handwritten photo backs via `vision-language` (`preset="photo-back-v1"`, `small` model group) without guessing dates, queries `colour-estimate` for gentle partial white balance, applies `strata_python.tone.plan_photo_enhance` + `apply_tone` (black-pinned shadow lift + chroma compensation + highlight recovery + gentle clarity + skin-protected vibrance + subtle period OKLab look), and optionally blends edge-gated detail from an `image-generate` model (`flux3-klein`, etc.) via `strata_python.tone.frequency_blend_detail` while retaining ~80% of real film grain; also provides `models_corners` (`preset="photo-corners-v1"`) for `mode="camera"`.
- `src/stratascan/files.py`, `src/stratascan/settings.py`: **new** `enhanced_png(book_id, page_id)` (`books/<book>/enhanced/<page>.png`), keeping raw merged/rectified scans untouched in `pages/<id>.png`; **new** settings `enhance_context` (default `decide`, `STRATASCAN_ENHANCE_CONTEXT`) and `enhance_detail` (default `off`, `STRATASCAN_ENHANCE_DETAIL`).
- `src/stratascan/pipeline.py`, `src/stratascan/export.py`: add `"camera"` mode (`_detect_camera` using `photo-corners-v1` + `strata_python.scan.rectify_photo_quad` with automatic low-confidence `< 0.75` fallback retry), add `"enhance"` to `ALL_STAGES` and `Runner.stage_enhance` (propagating photo-back handwriting metadata to its paired front photo), render edited/unrendered photo pages during `stage_read`, and export `export/photos/` + `export/enhanced/` with paired metadata-enriched filenames and lossless PNG/EXIF metadata via `strata_python.photo_meta`.
- `pyproject.toml`, `tests/unit/test_enhance.py` (**new**), `tests/unit/test_settings.py`.

**Scanned photos mode (`--mode photos`): crop, pair rotated passes, merge streaks/dust, and preserve front/back adjacency**
Added a `photos` mode for batches of scanned photographs (including duplex fronts and backs scanned twice rotated 90° to defeat stuck scanner sensor pixels and dust/hairs). Common streak-detection, photo-cropping, rotated-pass pairing, and artifact-masked merging logic lives in `strata-python`'s `strata_python.scan` module (`strata-python[vision]`).
- `src/stratascan/geometry.py`: delegate `find_streaks` and `remove_streaks` to `strata_python.scan` (removing duplicated streak-detection code) and use lossless `cv2.rotate` for exact right-angle rotations (0°/90°/180°/270°).
- `src/stratascan/files.py`: **new** `merged_png(book_id, page_id)` (`books/<book>/merged/<page>.png`) storing the unrotated merged raw scan so manual rotation/crop adjustments never revert to a single streaky scan.
- `src/stratascan/orient.py`, `src/stratascan/settings.py`: **new** `PHOTO_VLM_PROMPT`, optional `prompt` parameter and `max_tokens=4096` headroom for reasoning models on `vlm_orient_params` / `vlm_orient`, and `orient` setting defaulting to strata-models' `small` model group (`STRATASCAN_ORIENT`) so orientation uses the preferred free/cheapest model with automatic group fallback.
- `src/stratascan/pipeline.py`: `stage_detect` handles `mode="photos"` (`_detect_photos`: crops each raw scan with `strata_python.scan.crop_scanned_photo`, visually pairs rotated duplicates with `pair_rotated_scans` while keeping earliest original order so fronts and backs remain adjacent, merges pairs with `align_and_merge_scans` or single-pass `remove_streaks`, asks strata-models for upright rotation in bulk, and renders); `stage_read` is a no-op for `mode="photos"`; `stage_rebuild` rejects `mode="photos"` cleanly; `render` reads `merged_png` when present.
- `src/stratascan/export.py`: write merged raw photo PNGs to `export/photos/{position:03d}.png` (preserving adjacent front/back filenames) and include `photos/` in `book.zip`.
- `src/stratascan/cli.py`, `src/stratascan/server/app.py`, `web/src/api.ts`: add `"photos"` to `MODES`, `--mode`, and `BookMode`.
- `tests/unit/test_pipeline.py`, `tests/unit/test_cli.py`, `tests/unit/test_server.py`, `tests/unit/test_orient.py`, `README.md`, `AGENTS.md`.

## 2026-12-10

**Right-angle orientation detection and handwritten/mixed document mode (branch `handwritten-documents`)**
Jonathan asked to add support for handwritten documents (including scanned filled-in paper forms) and automatic orientation detection and rotation. Previously `geometry.py` only corrected fine skew (±45° paper outline + ±3° text lines) and could not detect 90°/180°/270° rotated scans, and `stage_read` always ran Tesseract OCR + book figure/running-head heuristics.
- `src/stratascan/orient.py`: **new** — right-angle orientation detection (0°/90°/180°/270°): Tesseract OSD (`--psm 0`, fast and free; verified 36/36 on upside-down scanned forms at confidence ≥ 9.4) with a vision-language fallback (`vlm_orient` via strata-models' `vision-language` role) used on `mode="handwritten"` books when OSD fails (pure handwriting) or scores below `OSD_MIN_CONF`.
- `src/stratascan/handwriting.py`: **new** — vision-language transcription (`transcribe_params`, `transcribe`, `ocr_record`) for handwritten and mixed printed+handwritten documents (including ticked checkboxes `[x]`/`[ ]`, tables and marginalia) into clean Markdown, and crisp 1-bit monochrome cleanup (`to_mono1`, `save_mono1_png`: local background subtraction removing paper grain and shaded boxes, 1D perpendicular line filter making divider lines/boxes solid, border-touching folded corner removal, dust-speck filtering).
- `src/stratascan/geometry.py`: **new** `normalise_angle` (folds angles into `(-180, 180]`), `rotate_guess` (rotates a `PageGuess` by a right angle and maps its crop into the new rotated scan canvas), and `find_streaks` / `remove_streaks` (detects exact-vertical stuck scanner sensor pixel streaks on the raw unrotated scan without copying the full scan to float32, and repairs them by linearly interpolating adjacent non-stuck columns).
- `src/stratascan/db/models.py`, `migrations/20261210_5bb3edad3ea3_book_mode.py` (**new**): add `Book.mode` (`"printed"` default, or `"handwritten"`).
- `src/stratascan/settings.py`, `pyproject.toml`: add `handwriting` setting (default `claude-sonnet-5-5-api`, env `STRATASCAN_HANDWRITING`, cleared by `strata_tuning_vars` in tests) and `handwriting_model()`.
- `src/stratascan/pipeline.py`: `stage_detect` detects right-angle orientation via `orient.tesseract_osd` (with VLM fallback queued in bulk via `ahead.Ahead` on `mode="handwritten"` when unsure, falling back from `correct_model()` to `handwriting_model()`) and applies `geometry.rotate_guess` (swapping spread left/right order on 180° turns); `render` runs `geometry.remove_streaks` on the raw scan before rotation and renders `mode="handwritten"` pages as crisp 1-bit monochrome PNGs; `stage_read` transcribes `mode="handwritten"` books via `handwriting.transcribe` in bulk without Tesseract, figure cutouts or running-head stripping (removing stale `ocr_pdf`/`rebuilt_pdf`); `stage_rebuild` rejects `mode="handwritten"` with a clear `StageError`.
- `src/stratascan/export.py`: `page_markdown` keeps `mode="handwritten"` Markdown verbatim; **new** `add_mono1_page` (lossless 1-bit `/DeviceGray` `/BitsPerComponent 1` FlateDecode level-9 PDF page with an invisible `3 Tr` searchable text layer over the visible scan, preferred over stale printed `ocr_pdf` when `mode="handwritten"`).
- `src/stratascan/cli.py`, `src/stratascan/server/app.py`, `web/src/api.ts`, `web/src/mocks/fixtures.ts`: expose `mode` (`printed` | `handwritten`) on `strata-scan add --mode`, `POST /api/books`, `POST /api/books/upload`, `PATCH /api/books/{id}` (rejects mode changes while busy and invalidates rendered pages/cached PDFs on mode change), and book responses.
- `.github/workflows/unit.yml`, `.github/workflows/integration.yml`: install `osd.traineddata` alongside `eng.traineddata` in the Windows micromamba fallback.
- `tests/unit/test_orient.py` (**new**), `tests/unit/test_handwriting.py` (**new**), `tests/unit/test_geometry.py`, `tests/unit/test_pipeline.py`, `tests/unit/test_export.py`, `tests/unit/test_cli.py`, `tests/unit/test_server.py`, `tests/unit/test_settings.py`, `README.md`, `AGENTS.md`.

## 2026-12-01

**One book-wide scale factor (no larger than A4) applied equally to every page; trimmed book/cover images placed in context on a blank page (branch `book-scale-and-context`)**
Jonathan: "i dont think we respecting oriiginal page size - ie we should calc a scale factor (no bigger than a4) then apply equally to all. also, i think if we cropping to an image then not displaying scaled in context - ie on blank page". Previously `scan_dpi` raised each page's DPI independently to fit A4 (blowing smaller pages up to A4 on 72 dpi scans), and `book_in` replaced the page image with the trimmed cover/spine crop so the PDF page shrank to the crop instead of placing it in context on a blank page.
- `src/stratascan/export.py`: **new** `A4`, `page_scale` (uniform book-wide scale factor ≤ 1.0 so the largest non-skipped page fits A4), `scaled_dpi`; `load` applies the book's scale factor to scan DPIs for unread-page PDF fallbacks.
- `src/stratascan/pipeline.py`: **new** `book_scale` and `fit_canvas`; `scan_dpi` uses the book's uniform scale factor (`book_scale`) instead of clamping each page independently; `book_in` writes the trimmed book JPEG (`layout.save_picture`, `as_is=True`) and returns its box and turned scan size; `rebuild_picture` places the trimmed book in context on a blank page of the scan's size (excess blank margin trimmed only if needed to stay within A4, never rescaling the book); `PICTURES` bumped to `3` so existing books remake picture/cover pages.
- `src/stratascan/layout.py`: `picture_page` accepts `size` for an explicit blank-page canvas when placing pre-cut `images` in context (omitting `image` from the `page-build` params so `page-build` uses `ocr` dimensions and `dpi` directly).
- `tests/unit/test_pipeline.py`, `tests/unit/test_layout.py`, `tests/unit/test_export.py`, `tests/unit/test_cli.py`, `AGENTS.md`.
- Review (Codex on #39): `rebuild_one` and `rebuild_picture` record the effective `dpi` in rebuild metadata (`ocr["gate"]` and `rebuilt/<id>.pdf.json`), and `made()` compares it against the page's current `scan_dpi` so existing text or picture pages are rebuilt whenever the book's uniform scale changes; `export.add_scan_page` normalizes cached OCR PDF page dimensions to the current effective `dpi` during export.

**A printed line in pieces is joined from its own words when it is near its picture's reading (branch `claude/project-thread-sxtvfs`)**
Codex on #37 (merged with the finding open; Jonathan: monitoring a PR means fixing what its review finds): a split line already near the reading (KEPT_LINE) was set whole from the reading's wording, so the reading's typos came back ("Publiic" for Public), which #36's KEPT_LINE had kept out.
- `src/stratascan/layout.py`: `type_texts` sets such a line whole on its first piece from its own words (the page's corrected text where there is one), joined; the reading's wording is taken only where the line is unlike it.
- `tests/unit/test_layout.py`.

**A printed line in pieces is always set whole from its picture's reading (branch `type-pieces-set-whole`)**
After #36 was deployed and the 1874 book's six pages with pictures of type were set again, pages 18, 20, 23 and 36 came out right and 35 stayed right, but page 29's heading was set as a tiny "ANTIQUITIES" beside a large "AND CURIOSITIES" (the gate: "type of the wrong size"). The page's corrected text had already put each piece right, so, joined, they matched the reading and were left as two pieces, and "ANTIQUITIES" was set in the narrow box Tesseract had drawn round its "MIQUE".
- `src/stratascan/layout.py`: `type_texts` puts the reading on the first piece of a printed line in pieces (its others emptied) whenever the two match, not only when they differ; a line in one piece that already reads right is still left as it is.
- `tests/unit/test_layout.py`.

## 2026-11-30

**Each picture of type read from its lines cut whole, and the reading matched to the page's lines by likeness (branch `type-readings-whole-lines`)**
After #35 was deployed and the 1874 book's six pages with pictures of type set again, page 35 came out right but 18, 29 and 36 worse: a picture's own cut slices words and catches slivers of the lines round it (the text model read "Punch.—Gone to s", "ANTIQUITIES / OF A", "Golden Hair Flu"), and those set in the lines' place cut them short; shared out where the counts differed, they put lines in the wrong places (page 18's dialogue squashed into two lines).
- `src/stratascan/layout.py`: **new** `type_crop` (a picture's lines at their full width, with every other piece of the same printed lines), `type_crops` (overlapping crops made one, so two pictures sharing a line are read once), `crop_lines` (the lines in a crop, by their middles); `type_texts` matches the reading's lines to the crop's by likeness in order (`SAME_LINE` 0.5), keeps a line near the same as its reading (`KEPT_LINE` 0.97), takes gaps one for one only when the counts agree, puts one reading line on the first of several pieces of one printed line and empties the rest, and leaves anything else as it was; `_crop_span` removed.
- `src/stratascan/pipeline.py`: **new** `type_reads` (each crop written to `crops/type-<page>-<hash>.png`, shared by the pictures that share it); `type_readings` and `rebuild_calls` read those (one call a crop).
- Checked offline on the live pages with real readings before the PR: page 18 "Puxcr.—Gone to sleep." to PUNCH, page 29 "MIQUE" / "AD LLRIOSEIL" to ANTIQUITIES AND CURIOSITIES (the second piece emptied), page 35 TOYS AND FANCY GOODS, page 36 PERFUMERY., Golden Hair Fluid, ALBERT L. HELMBOLD; no line squashed or cut.
- `tests/unit/test_layout.py`, `tests/unit/test_pictures.py`.
- Review (Codex on #36): the pieces the reader split a printed line into (**new** `layout._one_band`, side by side on one band) are matched to the reading as one line, so a piece alike enough to the whole reading no longer takes it while the other piece is set too; a crop is named by its pixels' hash (`crops/type-<page>-<hash>.png`), so a reading kept by the file's name is never given to other lines after a page's layout changes. `tests/utils/page_build.py`: a picture's reading matched by part of its path.

**Type is always set as text: the picture fallback removed, and each picture of type read on its own (branch `type-always-text`)**
Jonathan: "i'd much rather we used proper text and compromised on correct face / sizing so it fits than fall back to an image of text only". Reverses #32 and #33's fallback; strata-models #186 now keeps every line inside the page's text (condensed, then smaller), which is the compromise on face and size.
- `src/stratascan/pipeline.py`: `set_keeping_type` removed (a page whose type failed the gate was set again with its pictures of type kept as pictures); **new** `type_readings`: each picture of type is read by the text model from its own cut (layout.read_params), and its lines are set as that reading says. `rebuild_calls` plans those reads, so they go in the rebuild's bulk call (every Claude call batched).
- `src/stratascan/layout.py`: `keep_type_figures` and the `exact` cut removed; **new** `type_texts` (a picture of type's lines take its own reading, one for one, or shared out in order; ornate display type misread by Tesseract, the Helmbold advert's PERFUMERY read "PHRF" and "VEE aaa", is too unlike for `with_corrected` to put right); `rebuild_page` takes `type_readings` in place of `keep_type` (a person's text still wins).
- `tests/utils/page_build.py`: `models(readings)`, the stand-in answering a picture's read; `tests/unit/test_pictures.py`, `tests/unit/test_layout.py`.
- Review (Codex on #35): a picture's reading takes the place of the words across its width only (**new** `layout._crop_span`, words placed along the line by their letters), so "GOODS" read alone keeps "TOYS AND FANCY", and two pictures sharing a line each put their own part; a kept word a reading repeats at its edge is set once.

## 2026-11-29

**A word of display type cut from a longer line belongs to that line (branch `type-lines-short-pictures`)**
After #33 was deployed and the 1874 book's pages 29, 35 and 36 set again: page 29 came out right (its "ANTIQUITIES AND CURIOSITIES" the scan's own lettering, kept as a picture, nothing doubled), but "GOODS" (page 35, cut from "TOYS AND FANCY GOODS") and "Chemicals" (page 36, from "Pure Drugs and Chemicals") were still drawn over their set lines: each holds under half of its line, so the line was not taken as its.
- `src/stratascan/layout.py`: `type_lines` also takes a line that covers most (half or more) of the picture; set in type, the picture is not pasted over it; kept as a picture, the line is taken out and the picture widened to the whole line.
- `tests/unit/test_layout.py`.

**Type kept as its picture is cut at its own box; a text picture with one word read is type (branch `type-fallback-exact`)**
After #32 was deployed and the 1874 book's pages 29, 35 and 36 set again: page 36 (the Helmbold advert) fell back to its picture, but the picture, grown to the ink around it as every picture is (`picture_box`), reached into lines set above it and doubled them, and its "Pure Drugs and Chemicals" strip, with one word read in it, was not taken for type at all; page 29's two pictures of display type were read as "MIQUE" and "AD LLRIOSEIL" and taken for pictures, so still pasted over the corrected line.
- `src/stratascan/layout.py`: `keep_type_figures` marks the pictures it keeps `exact`, and `with_figure_pictures` cuts an exact picture at its box.
- `src/stratascan/pipeline.py`: `TYPED_WORDS` 1 (was 2).
- `tests/unit/test_layout.py`, `tests/unit/test_pictures.py`.

**Type that cannot be set well is kept as its picture; a line across two pictures of type is theirs (branch `text-figures-fallback`)**
Jonathan, on the 1874 book after #31 was deployed: "try type but give up if cant fit it well". Its pages 18, 20 and 23 came out right, but the Helmbold advert (page 36), one picture of display faces, was set with words too large, off the page and missing (the gate: 17.6 % of the words missing), and page 29 was still doubled: "ANTIQUITIES AND CURIOSITIES" is one line across two pictures cut side by side, its centre in the gap between them, so neither picture was taken as holding it.
- `src/stratascan/layout.py`: **new** `type_lines` (a picture of type's lines: those touching it that lie mostly, half or more, inside the pictures of type together), used by `set_type_figures`; **new** `keep_type_figures` (the pictures of type kept, their lines taken out of the blocks); `rebuild_page` takes `keep_type`.
- `src/stratascan/pipeline.py`: a page with pictures of type that fails the gate by every route (its layout, its rows, another reader) is set once more by **new** `set_keeping_type`: those pictures kept as pictures and their lines not set under them, so the type is the scan's, neither doubled nor lost; its verdict is recorded, with `type_kept` among the routes. `set_in_type` takes `keep_type`.
- `tests/unit/test_layout.py`, `tests/unit/test_pictures.py`: the line across two pictures, the type kept and its lines unset, the route.
- Review (Codex on #32): a picture kept for its type is widened to hold every line taken from under it (`keep_type_figures`: a line half inside is its, and its words past the picture would have been neither set nor drawn); the route is tested through the app's own code: **new** `tests/utils/page_build.py`, a stand-in for strata-models' page-build that draws a real PDF (the layout's pictures pasted, the lines its blocks set written as text), so `set_keeping_type`, `set_in_type`, `layout.rebuild_page` and the gate run on a page read by Tesseract.

**Pictures of type set in type with their page, not redrawn; type printed at an angle told from a skewed scan (branch `text-figures-in-type`)**
Jonathan: "where we have kind text, then we should use the existing font matching instead of vectors. of consideration is the text is at an angle - need to decide if that's simply a skewed scan or deliberate - ie word art which we should also support". On the 1874 book the read had cut ten blocks of type as pictures (display type, adverts, lines of dialogue) and the rebuild pasted each from the scan over the same lines set in type, doubling them (pages 18 and 29); all ten lie within 0.75° of their page's lines.
- `src/stratascan/pictures.py`: **new** `text_angle` (the turn that levels a picture's lines, by projection profile, to a quarter degree within 30°), `angle_of` (a picture's against its page's), `is_type` (image-kind's `text`, within `SKEW` = 2° of the page: the scan's skew), `drop_drawing`; a text picture's kind keeps its `angle`; type is never redrawn (its old drawing is removed, and none is listed); type at a larger angle is kept as a picture and listed to look at ("type printed at 12°, kept as a picture until type can be set at an angle"), until the renderer can set type at an angle. Each picture's record says `typed`.
- `src/stratascan/pipeline.py`: stage `pictures` measures a text picture's angle as it keeps its kind (and for kinds kept before, without asking again) and sends no text picture to `vectorise`; the rebuild leaves a picture of type out of the page's pictures (`typed_boxes`, `figures_in_thousandths`) when the page's reading has words in it (`TYPED_WORDS`), and drops a picture the layout named over it (`layout.mostly_over`), so its lines are set once, in matching type (font-match); type the reading found no words in stays a picture, so no print is lost.
- `src/stratascan/layout.py`: **new** `mostly_over`.
- `web/src/api.ts` (`PictureKind.angle`, `PictureMatch.typed`), `web/src/screens/PicturesScreen.tsx`: type is "Set in type" (or "Look" when printed at an angle), the finding counts it, it is not listed as line art, and the sentence under a picture says which (with the scan's lean when there is one); `web/src/mocks/fixtures.ts` (an advert's type set in type, a slanted title kept), `handlers.ts`; `web/tests/unit/logic.test.ts`, `web/tests/integration/PicturesScreen.test.tsx`, `Marking.test.tsx` (opens on page 43, no longer the first picture to look at); visual baselines of the Pictures screen made again.
- `tests/unit/test_pictures.py`: angles found, type never redrawn, old drawings dropped, the rebuild's choice of what is set and what is kept.
- `README.md`: the Pictures screen's paragraph.
- Review (Codex on #31 and #29): a picture of type is left out only at the drawing, when the layout sets its lines (`layout.set_type_figures`, given the pictures of type by `rebuild_page`'s new `type_boxes`), so a region the layout called a picture keeps it and loses no print; a page whose picture becomes type (or no longer is) has its finished PDF removed by stage `pictures`, so the next rebuild sets it again rather than keep it as made (`made()` does not see the pictures' kinds); `text_angle` counts the pixels at Otsu's threshold as ink (pure black-and-white type had none, and read level); a kept record whose drawing's files are gone reads as stale, not as an error (the Pictures listing answered 500).

**Mark what is wrong on a compared page or picture, with a note for each mark (branch `claude/project-thread-wt9bqt`)**
Jonathan: "on the compare views (pages and images) allow a user to give feedback by highlighting areas with issues", with general drawing tools in strata-react that keep structured vector data and full history (its Drawing release), and here only "a preset semitransparent thick marker in bright strong colour ... with undo button", each mark opening a text box to say what is wrong. Built on the Pictures screen of the branch `pictures-kind-vectorise` (PR #29).
- `web/src/screens/Marking.tsx` (Codex review of #30): a save puts the saved document into the marks' cache, so stepping away and back while the first read is fresh no longer starts from the old marks (and the next save no longer drops the newer ones; `Marking.test.tsx` steps N then P to show it); a note cleared to `""` reads "No note".
- `web/package.json`, `web/package-lock.json`: strata-react `^2.1.8`, the first release with the drawing kit (`useDrawing`, `DrawingLayer`, `Compare markup=`; strata-react PR #424).
- **new** `src/stratascan/feedback.py`: a page's or picture's marks, as strata-react's `Drawing` (the picture's size, each stroke's brush, points and note), checked (`DrawingIn`), kept one per page or picture and removed with the last mark; `marks_of` gives each mark's box as shares of the picture and its note, `summary` every marked page and picture of a book in reading order.
- `src/stratascan/db/models.py`: **new** `Feedback` (book, page or picture, the drawing as JSON; cascades with its page or picture); **new** migration `migrations/20261129_5ef8e72ffebe_feedback_marks.py`.
- `src/stratascan/server/app.py`: **new** `GET|PUT /api/pages/{id}/feedback`, `GET|PUT /api/figures/{id}/feedback`, `GET /api/books/{id}/feedback`.
- `src/stratascan/cli.py`: **new** `strata-scan feedback BOOK [--json]`: every mark, where it is and its note.
- **new** `web/src/screens/Marking.tsx` (`MarkedCompare`): Compare with the marks over both pictures in every view; "Mark issues" (M) turns the marker on (off, the pictures pan and zoom as before); a new mark opens "What is wrong here?" (optional); Undo (U) takes back marks, notes and removals; the marks are listed under the pictures to add or edit a note or remove one; saved a moment after the last change with `SaveStatus`. The pictures show while the marks load; a spread is compared but not marked (one page at a time).
- `web/src/screens/CompareScreen.tsx`, `PicturesScreen.tsx`: their Compare is a `MarkedCompare` (subject `page` or `figure`).
- `web/src/api.ts`, `web/src/mocks/handlers.ts`: the feedback endpoints, their mock (`mock.feedback`) and states `pageMarked`, `pictureMarked`, `feedbackError`, `feedbackSaveFails`.
- Tests: **new** `tests/unit/test_feedback.py` (7; `feedback.py` at 100%), **new** `web/tests/integration/Marking.test.tsx` (8). Stories: `Screens/Compare` and `Screens/Pictures` gain `Marked`.
- `README.md`, `AGENTS.md`, `tests/unit/README.md`.

## 2026-11-28

**A Pictures screen: each picture's kind, and the line art against its SVG drawing (branch `pictures-kind-vectorise`)**
Jonathan: "a new page showing just images for a book and their detected type and where vector then compare them to vectorised version, with same way as whole book page comparisons done". strata-models' new roles do the work (its PR #163, chosen by its evals image-kind and vectorise-plates): `image-kind` says what kind each picture is and whether it is line art, `vectorise` redraws line art as an SVG over the picture's own pixels.
- **new** `src/stratascan/pictures.py`: each picture's kind (`figures/<id>.kind.json`) and drawing (`figures/<id>.vector.svg`, written by strata-models through its `out` param, the drawing of it beside it as `.vector.png`, and `.vector.json` with its size and agreement) kept beside the picture and asked again only when the picture is newer; the agreement is `compare.measure`, the Compare screen's own; a line-art picture with no drawing, or a drawing whose ink agrees under `INK` (0.8, a first guess), is one to look at.
- `src/stratascan/pipeline.py`: **new** stage `pictures`, only run when asked (like `rebuild`): every picture's kind in one bulk call, then every line-art picture's drawing in another, both through the batch API (every Claude call batched); only what is missing is asked, pictures on named pages always; a stop mid-stage resumes it (`resume_from`).
- `src/stratascan/server/app.py`: **new** `GET /api/books/{id}/pictures`, `GET /api/figures/{id}/vector` (the drawing as a PNG) and `GET /api/figures/{id}/vector.svg`.
- **new** `web/src/screens/PicturesScreen.tsx` at `/books/{id}/pictures` (a "Pictures and drawings" link on the Book screen): opens on the drawings to look at (`show=line` for the line art, `show=all` for every picture), each picture against its drawing in every view the Compare screen has (strata-react's `Compare`), N and P to step, the kind, group and the model's reason under it, a link to the SVG, and a table of every picture; "Find kinds and redraw" runs the stage and shows its progress.
- `web/src/api.ts` (`PictureMatch`, `PictureKind`, the paths, stage `pictures`), `web/src/routes.tsx`, `web/src/screens/BookScreen.tsx`, `web/src/mocks/fixtures.ts` (`wardPictures`), `web/src/mocks/handlers.ts`; **new** `web/stories/pictures.stories.tsx`, `web/tests/integration/PicturesScreen.test.tsx`; `web/tests/unit/logic.test.ts`.
- **new** `tests/unit/test_pictures.py`: the stage against the plugin's `fake_models` over real HTTP (a stand-in vectorise writes a real SVG and drawing), what is kept and asked again, failures, the API.
- `README.md`, `AGENTS.md`, `tests/unit/README.md`: the stage, the screen and the ledger row.

**The book's thumbnails by signed link, with no database (branch `claude/project-thread-vxhse0`)**
strata-python 0.2.28 (PR #97) bounds every Postgres pool and adds signed file links (`strata_python.links`, `web.add_files`), after the reels People tab ran the shared server out of connections by loading hundreds of pictures through routes that looked each one up. Jonathan asked for every app on the shared database to take the same pool and links. The book screen's page and picture grids were that pattern: one database lookup per thumbnail. The pipeline's stages already open a short session for each read and write and hold none across OCR or the models, so they needed no change.
- `src/stratascan/server/app.py`: the files route checks each link against the data folder as it is now (`_CurrentLinks`), so a folder chosen on the Settings screen is served without a restart (found in review). `tests/unit/test_server.py`: a link into a folder chosen after start is served.
- `src/stratascan/server/app.py`: **new** `links()` and `file_link()`; each page in a listing carries `thumb`, and each picture in the book's list carries `image`, a signed link with the file's time (`?v=`), because a page drawn again keeps its file name; `web.add_files` serves them from disk.
- `web/src/api.ts`, `web/src/screens/BookScreen.tsx`: the grids use `thumb` and `image`; `paths.figureImage` is gone (the server route stays, for one picture at a time).
- `web/src/mocks/fixtures.ts`, `handlers.ts`: the fixtures carry the links and the handlers answer them, with the same pictures as before.
- `tests/unit/test_server.py`: the links are served with the database out of reach, and one page's signature does not open another page.
- `pyproject.toml`, `uv.lock`: strata-python `>=0.2.28` from PyPI (locked at 0.2.29), the release with PR #97.

**A picture's colour judged against what is printed, not the whole picture (branch `colour-marks`)**
The 1828 book's endpaper came out grey in its fourth version: its red bookplate is a small part of the lifted marks' picture (white round handwriting), under `COLOURED` of it.
- `layout.py` `has_colour`: the share of coloured pixels among the printed ones (not white), `COLOURED` 5 %: the bookplate keeps its red; an engraving on browned paper stays grey.
- `pipeline.py` `rebuild_picture`: a dark page (the book photographed) is cut to the book from its scan only when it is a cover or its scan is more than the page (`whole_scan`): the third book's page 116, a dark full-page photograph in a book scanned with no bed, was cut to the puppet in it, its dark edge taken for a backdrop.
- `tests/unit/test_layout.py`, `test_pipeline.py`.

**A compare screen: each page as scanned against the same page in the finished PDF, and the pages to look at (branch `claude/project-thread-4o23es`)**
Jonathan: a view of the original and the processed PDF at the same time, side by side page by page, above and below, as double-page spreads, and laid over each other with blend, difference, swipe and match options; strata-react's components made or changed for it; and per-page quality and match measures so only the bad pages need be looked at. The rebuild's quality gate (`gate.py`, worked on in another branch) is read, not changed or repeated: its verdict is one of the page's faults, and the new measures cover what it does not (the whole page, the pictures, pages that are not text).
- **new** `compare.py`: `finished_preview` draws a page's finished PDF as wide as its preview (`previews/finished-<page>.jpg`) so overlays line up; `measure` is the gate's ink F1 (`gate.ink_of` on both sides, so a photograph kept whole agrees with itself (Codex on PR 26), and `gate.ink_f1`) over the whole page at 1000 px; `faults` in words: the gate's reasons, ink agreeing under `INK` (0.5), a finished page with almost none of the scan's ink (`LOST`: a picture cut short or left out, text not set), a page of another shape (`SHAPE`, 3 %; not covers, which are trimmed to the book). The marks are first guesses, not yet tried on the three books. Each result is kept in `previews/finished-<page>.json` and worked out again when either picture is newer. `spread` joins two pages into one picture.
- `server/app.py`: **new** `GET /api/books/{id}/compare` (every page but skipped ones), `GET /api/pages/{id}/finished`, `GET /api/books/{id}/spread?pages=&side=scan|finished`.
- `cli.py`: **new** `strata-scan compare BOOK [--all] [--json]` lists the pages to look at, and keeps the results for the web app.
- `files.py`: the `finished` previews in the layout.
- **new** `web/src/screens/CompareScreen.tsx` at `/books/{id}/compare` (a "Compare with the scans" link on the Book screen): opens on the pages to look at (`show=all` for every page), one page or the book's spreads (`layout=spread`), in any of strata-react's `Compare` views (side by side, above and below, swipe across or down, fade or multiply, blink, difference, ink match; `mode=`), N and P to step, what was found under the pages and a table of them.
- `web/package.json`: strata-react 2.1 (the new views). Nothing else in the app changed for the move from 1.3, but its look did: `web/tests/visual/baselines/` were rewritten on the CI runner (`update-visual-baselines.yml`), 119 shots moved a few pixels (2.x type and spacing) and 22 are **new** for the Compare screen and its stories.
- `web/src/api.ts` (`PageMatch`, the paths), `web/src/mocks/fixtures.ts` (`wardMatches`), `web/src/mocks/handlers.ts`, `web/src/routes.tsx`, `web/src/screens/BookScreen.tsx`; **new** `web/stories/compare.stories.tsx`, `web/tests/integration/CompareScreen.test.tsx`; `web/tests/unit/logic.test.ts`; `web/strata-visual.config.ts` (two compare routes).
- **new** `tests/unit/test_compare.py`: the measures on drawn pages, the faults, the API and the command over a book read for real, with finished pages written in the test.

**Pictures as JPEGs, grey unless coloured; a page at most A4 (branch `smaller-pdfs`)**
Jonathan, on the third book's 287 MB PDF: "we should not be storing as lossless. treat a book's pages as at most A4 size. use greyscale where little evidence of colour". Its 45 picture pages were 270 MB of it: each plate went in losslessly at full scan size, about 20 MB; and the Internet Archive PDF gave its pages as their pixels at 72 dpi, so each page was 32 by 45 inches and no compression would shrink its pictures.
- `layout.py`: `save_picture` writes every picture a rebuilt page carries as a JPEG (quality `JPEG`, 85), in grey unless `has_colour` finds coloured ink once the paper is white (`whitened`; `COLOUR`, `COLOURED`): an engraving on browned paper is grey, a hand-coloured plate or a red stamp is not. `cut_picture` and `cut_as_is` write through it. **New** `with_figure_pictures`: a text page's pictures are cut here and given to page-build, which draws them as given; its own crops were lossless and always grey, so a coloured plate on a text page lost its colour.
- `marks.py` `save`: the lifted marks through `save_picture`.
- `pipeline.py` `scan_dpi`: raised so that the page (its crop, not its scan: a spread is two pages) is at most A4 (`A4`).
- And from Jonathan's review of the third book's PDF (by PDF page): page 2, the jacket flap's text on orange paper, was taken for a pattern and kept as a picture: a page the OCR read surely (over `READABLE`, 60 %) is now always set in type, whatever its paper; only an unsure one (the marbled endpaper's letters, 40 %) can be a pattern or the book photographed. Page 11 had words set bold mid-page and "théâtre populaire" overprinted: the book's shortlist was every face the sample's answers named (thirteen), and font-match set a line's words in three of them. `book_faces` now votes: the `SHORTLIST` (5) faces most named. A text page's engraving (a layout names it `engraving`, not `figure`) is cut too, and a picture's paper is whitened by the page's, not its own: a densely hatched engraving whitened by itself kept a grey box round it.
- Page 15: its engraving lost its top, and the text under it came out bold and blurred: the layout model's box for the picture started below the engraving's top and ran on over the caption and the text, so the scan's text was drawn under the type. **New** `picture_box`: a picture's box found again from the ink near the one it was given, joined into shapes, clear of the lines of the layout's text blocks; `with_figure_pictures` cuts that and gives page-build the box found.
- Page 16 was set without its engraving: the layout model gave its box in the wrong units (y from 1000 to 1630 thousandths), and page-build drew nothing. **New** `merged_figures`: a layout picture whose box is not a box of the page is dropped, and each picture the read found (`figures.py`, or a person drew) that no layout picture covers is added (`pipeline.rebuild_one`).
- Page 22 came out in eight display faces (Oswald, Anton, Ultra...) with lines over each other: it failed its first setting, and the rows and reader routes asked a font proposer of their own and were given no shortlist, nor the read's pictures. `set_in_type` now gives every route the book's shortlist and the merged pictures.
- Page 25: its two engravings were cut short at the top and drawn over the text, and once the read's pictures filled in what the layout misboxed each was drawn twice: one picture boxed twice (the layout's box and the read's, both put right from the ink) is now drawn once (`with_figure_pictures`).
- Review: a cover or pattern kept as it is is looked at for colour as it is (`has_colour(whiten=False)`): whitened, a red cloth cover's red was taken for the paper and it came out grey.
- Reuse of model work (Jonathan: "try to reuse all model work"). **New** `kept.py`: every cloud model's answer in a rebuild (line fixes, second readings, layouts read again) is kept with its book (`answers/`, named by what was asked) and given again when a page is set again; only calls with no kept answer are queued (`stage_rebuild`, `relayout`). Type fits are not kept: they run here and follow strata-models' fixes. `faces_told`: a book set before its shortlist came from a sample takes the faces its pages were proposed then, so no proposer is asked again; `sample_faces` asks once a book whatever comes back.
- A quality check for each of those faults, so the next book's are found before anyone reads it (Jonathan: "not just fixing the issue, but come up with a quality control pass that can detect them as well"). **New** `qc.py`, run by the gate on every set page (`gate.check_page`'s `look`, given the pictures the read found: `pipeline.read_pictures`): a line's words in uneven weights; a word (of two letters or more) at a size far from its line's; any word over another; a picture whose ink runs on past its cut; a picture the read found that is not drawn; a line of text with a picture drawn over it; a page larger than A4 or heavier than 4 MB. A page made as a picture page fails when it was read surely (its text kept as a picture) or is too large (`rebuild_picture`). Run over the three books' current PDFs it flags every page Jonathan named (2, 11, 14, 15, 16, 17, 18 of the third), and 20 of the 1874 book's 44, 23 of the 1828 book's 206 for stray words alone, and 116 of the third's 168, before these fixes.
- `tests/unit/test_qc.py` (**new**), `tests/utils/pdfs.py` (`text_pdf` can stroke a word), `tests/unit/test_layout.py` (the picture's box from its ink; the read's pictures fill in), `test_pipeline.py` (a sure page on any paper is set; the voted shortlist), `test_cli.py` (a test page cut a little larger than A4 is read a little finer).

## 2026-11-27

**A dense page of type is not a pattern (branch `dense-text`)**
The third book's first finished PDF: 120 of its 154 text pages came out as their scans. Each was photographed on greyish paper, and `marks.lift` found 16-29 % of the page to be marks, over `PATTERN` (0.2), so `rebuild_one` took them for patterned paper and kept them whole.
- `marks.py`: `PATTERN` is 0.6. Marbled paper measures 0.89-0.94 (the 1874 book's endpaper, the 1828 book's edge shot), a dense page of type 0.16-0.29, a leaf with handwriting under 0.05.
- `tests/unit/test_marks.py`: a dense page of type on grey paper is no pattern.

**Haiku lays pages out first, Opus only those that fail; one font shortlist a book; every Claude call of a rebuild in bulk (branch `cheap-first`)**
Jonathan: lay out with Haiku (or Tesseract) and fall back to Opus only when a page fails; batch the font checks, asking for a sample of the book to get a fuller list for the rest; and no Claude call sent on its own (strata-models batches bulk calls, but some went one at a time).
- `settings.py`: `layout` defaults to `claude-haiku-5-5-api`; **new** `layout_fallback` (default `claude-opus-5-5-api`, or `off`).
- `pipeline.py` `stage_rebuild` works in rounds, each round's Claude calls in one bulk call through strata-models' batch API however few (`queued_ahead(batch=True)`): the book's font shortlist (`sample_faces`: the font-match proposer, Sonnet, asked about `SAMPLE` (6) text pages spread through the book, plain or not; its answers kept in the book's `faces.json` and given to every page's font-match as `candidates`, so no page asks a proposer of its own); every page set from its first layout, with its line fix and second reading; then the pages that failed from a layout the fallback could better (Haiku's, or none) laid out again by the fallback in one bulk call (`relayout`; the layout keeps `first_model`) and set again, only then trying their other routes. `book_faces` reads `faces.json`; `SHORTLIST` goes.
- A page whose layout call got no answer is never set without one (Jonathan: "if layout calls fail then shouldn't allow typeset"; the third book's 148 layout calls all failed when strata-models was restarted during its read, and the rebuild would have set each page as one block): `layout.CallError` tells a call that failed from an answer that was no layout (`layout_page` writes `call`); `unread_layouts` asks those pages again in one bulk call before anything is set, and a page still with none is left unset, the book's error saying why. Only an answer that was no layout still falls back to the page's own lines.
- Review: a page set again after its layout was read again keeps its first PDF aside and gets it back if the second setting cannot be made at all (`rebuild_again`), so a failed fit never leaves it a scan.
- `ahead.py`: `send(batch=)`; a cloud model's answer is kept once waited for, so a page set twice asks it once.
- `layout.py`: `propose_params`, `PROPOSE_MODEL`, `PROPOSE_PRESET`, `PROPOSE_PROMPT` (strata-models' own).
- `tests/unit/test_ahead.py`, `test_pipeline.py` (the shortlist from a sample in bulk; a failed page laid out again by Opus in a batch; a failed layout call asked again, the page not set while it fails).

**A full-page plate in a book scanned with no bed is the whole scan (branch `no-bed`)**
Jonathan added a third book (Punch & Judy: a history, 168 scans, each already the page). Seven of its scans were cut to a strip or a patch: full-page plates, whose dark ink runs to the edges, so the light region the page finder takes for the paper was a strip of margin (five were called blank or had no words), and the inside of the front flap.
- `geometry.py`: `unbedded`: in a book where most scans are the page already (`BEDLESS` of them covering `WHOLE` of their scan), a single page found covering less than `PATCH` of its scan is the whole scan; a book on a bed, and spreads, keep what was found. `whole_page`: the scan as the page, levelled by its type (what `find_page` already did with no bed).
- `pipeline.py` `stage_detect`: every scan's pages are found first, then the book is looked at as a whole before they are written. On the three books: none changes in the 1874 and 1828 books; the third's scans 2, 77, 103, 109, 110, 111 and 113, the seven that were wrong, become whole.
- `tests/unit/test_geometry.py`.

## 2026-11-26

**A patterned leaf stays within its page crop, and photographs and patterns read as text are not set in type (branch `pattern-crop`)**
Review of PR 19: a marbled endpaper on one side of a two-page scan was cut from the whole scan, bringing the other page with it.
- `pipeline.py` `rebuild_picture`: only a cover or the book photographed is cut from its whole scan; a pattern keeps its page crop. `book_in` does nothing for one side of a spread.
- And from the remake of both books: a page that is the book photographed is cut to the book even when the read found a picture on it (the 1828 book's page 3, an edge shot, came out as that "picture" whitened like an engraving); a text page that is the book photographed or a pattern is not set in type (the 1874 book's marbled endpaper, page 42, had OCR letters "AAA", "ARAA" and was set as type). Both pages were put right in the live books by marking them cover and picture. And a page that is not a picture page is its marks lifted onto white even when the reader boxed them as pictures (two of the 1828 book's endpapers, with a bookplate and a signature, came out on cream boxes).
- `tests/unit/test_pipeline.py`.

**Handwriting and bookplates kept on white, covers trimmed to the book, and pages already made not made again (branch `keep-marks`)**
Jonathan: keep what is on the near-empty pages (endpapers with a bookplate, an owner's name, pencilled notes; photographs of the spine and edges), cropped to the edge of the page or book, ideally the handwriting alone on white; err on the side of keeping content; use the paper colour seen on text pages to take it out. And: most pages don't need redoing, so don't redo them.
- **new** `marks.py`: `lift` takes the paper out of a page twice: its tone (each pixel over the lightest paper near it) and its colour (`paper_hue`, from the book's fullest text pages: a mark in the paper's own hue that is more colour than dark is a stain or foxing). What is left, marks with a dark seed and their faint strokes, in clusters that span a word, is kept on white; a lone speck and the leaf's edge are not. `backdrop` and `book_box` find the book in a photograph of it (a scan with a plain edge); `dark` tells a page that is the book photographed (cloth, a spine) from a leaf.
- `pipeline.py` `rebuild_picture`: a cover, or a page that is the book photographed, is cut from its whole scan (turned by its angle) to the book, not from its page crop, which for the 1828 book's edge shots cut into the book or took in the backdrop; any other page with no pictures is its marks on white, whole when they are most of it (marbled paper), or a blank. `paper_hue` is worked out once a book. On the 1828 book this keeps the bookplate and the "Herbert M. Bower 1897" and pencil notes of the endpapers, and pencilled shelf marks on two blank leaves; the 1874 book's covers and marbled endpapers come out whole.
- `layout.py`: `picture_page` takes pictures already made (`images`), can leave out rules, and cuts a whole page as it is (`whole`, `cut_as_is`): a cloth cover had been made "paper white" like an engraving, washing it out. `inked_share` and `INKED` go.
- `pipeline.py` `made` and `stage_rebuild`: a rebuild of the whole book skips a page whose PDF is the one it would make now: a text page that passed the gate as the kind it is now, any other page made this way (`PICTURES`, written beside its PDF, so a page never read counts too). Pages named are made again. `server/app.py`: drawing a page's pictures again removes its PDF.
- `tests/unit/test_marks.py` (**new**), `test_pipeline.py` (a second rebuild sets only the page that failed; a leaf with a name on it and a cover on a backdrop), `test_layout.py`.

**No scans in the finished PDF: blanks as true blanks, covers and patterns kept whole, pictures on clean paper, every text page in type; the last Collier faults (branch `last-pages`)**
Jonathan: fix the remaining failures, falling back to other techniques for the hard ones; the only scans he wants are blanks and covers; then: blanks should be true blanks, and the rest neatly set with borders and blank areas drawn, only pictures and patterns kept from the scan.
- `layout.py`: a footnote mark Tesseract read as "+" takes the corrected text's ("+ Vol. iv." for "\u2020 Vol. iv."), and a bracket it left off a line end is put back ("again." for "again.]"). `picture_page` and `cut_picture`: a page with no text is its pictures cut from the scan onto clean paper (grey for an engraving, in colour for a coloured print), its rules drawn, or a blank of its size; `inked_share` tells a pattern (marbled paper) from a blank leaf. A failed line fix no longer stops a page: the corrected text's words are set.
- `gate.py`: ink between 0.65 and 0.70 is measured again with each line free to move a few pixels (`text_ink`'s `shift`), and passes at 0.73 (`SHIFTED`): a warped page sits a little off the straight lines a rebuild sets. On both books' 166 set pages it changes only the 1828 book's page 123 (0.68, 0.74 so) and keeps its stained page 106 out (0.67, 0.70).
- `pipeline.py`: the rebuild sets every page but a skipped one (`typeset`: text pages in type, any other as its pictures, its pattern, the whole cover, or a blank). A text page that fails both routes is read again by another reader (`READER`, docTR's boxes with Claude Haiku's text) and set from that if it passes; one that fails every route keeps its first setting, listed to look at. A text page whose layout could not be read is laid out from its own lines.
- `export.py`: every page set again stands in the finished PDF. `web/`: "Look at type" for a page that failed the checks; the finished PDF's description.
- Review: a text page laid out from its own lines keeps its pictures (the stored figures); a page never read is set but stays unread, so its first reading still guesses its kind; README, AGENTS.md and docs/overview.md no longer promise scans.
- Needs strata-models' page-build to draw a picture it is given (strata-models PR "page-build: a figure's own picture").
- The 1828 book's last six faults, rebuilt in scratch: five pass; page 106 (a stain: four lines set squashed, a font-fit fault) fails every route and is set and listed.
- `tests/unit/test_layout.py`, `test_gate.py`, `test_pipeline.py`, `web/tests/`.

**Footnote marks kept, and hyphened words counted alike (branch `gate-fixes`)**
Jonathan: look into the 17 pages of the 1828 book the gate kept as scans. 14 were faults of this app's own making, 3 the gate rightly caught.
- `rows.py` `tidy`: a footnote's mark or a bracket just left of its row ("* He uses general terms", "‡ The title") is kept; only a mark with no letters and none of `MARKS` (the frame read as "|") goes. It had dropped them, and on one page took the running head's box with it, which was then drawn twice.
- `layout.py` `with_corrected`: a word the corrected text has with a reference mark the line fix lacks ("Faustus," for "Faustus,†") takes the mark.
- `gate.py` `unbroken`: a hyphen inside a line joins its compound as a line-end one does (pdfium gives some as U+FFFE: "two-hundred", "extem-pore"), and so does one followed by a space ("etymo- logy", as a reading may give it); U+2010 and U+2011 are the hyphen (review).
- The 17 pages rebuilt with these, in a scratch copy: 12 pass. Of the other 5, four lack a symbol (a "†" the line fix read as "+", "]" at two line ends) and one is a stained page whose lines came out squashed; one more (page 123) fails on ink against a pale scan though it looks right.
- `tests/unit/test_rows.py`, `test_layout.py`, `test_gate.py`.

**A plain page asks no layout model, and a book's plain pages share one font shortlist (branch `plain-pages`)**
Jonathan: a page full of text shouldn't need layout, and the font shortlist can be the same for all similar pages of a book. The layout model (Opus) was two thirds of the cost of setting a book in type, and the shortlist (Sonnet) most of the rest.
- `layout.py`: `plain_groups`: a page of 12 lines or more of one size of type, with no pictures, is laid out from its own lines (running head and page number at the top, a page number at the foot, centred short lines standing alone as headings, the rest body in blocks parted at gaps), with a streak read as a tall line left out. Its layout's `model` is `plain`. On the 1874 book it takes 12 of its 13 pages of running text and gives the layout model's answer; adverts, the title, the notice, verse, the Preface and pages with pictures go to the model. Of 12 sampled pages of the 1828 book, 8 are plain. Review: two columns, and a line of capitals with no page number beside it (a running head, or a chapter's title?), go to the model too.
- `pipeline.py`: the read stage queues no layout call for a plain page. The rebuild asks for a font shortlist for the first `SAMPLE` (3) plain pages of a book, then gives the rest the 4 faces those named most (`ocr["type"]`).
- The 13 plain pages of the 1874 book set this way through the live service: all pass the gate, ink as before, $0.073 (about 0.6 cents a page instead of about 5.5).
- `tests/unit/test_layout.py`, `test_pipeline.py` (the stand-in page-build lists real line boxes).

## 2026-11-25

**A book's Claude calls are queued in bulk, at the batch price (branch `claude/calls-in-bulk`)**
Jonathan asked for strata-models' bulk endpoint to be used everywhere, and pointed out that a page's cloud calls are small once its OCR is done, so they can be batched. strata-models only batches a bulk call of 20 or more (Claude Message Batches, half the price, answered within a day); this app made every call alone and waited for it.
- `ahead.py` **new**: calls a stage can name ahead are queued in one bulk call per role and model (`clients.models.submit_many`), then answered from there when a page makes them; any other call is made at once, as before, and so is every planned call when strata-models refuses the bulk call.
- `pipeline.py`: `read` runs in two passes: every page's OCR first (`first_read`), then the corrections and layouts of every text page queued in bulk (`read_calls`) and each page finished as they come (`finish_read`; `read_page` does both for one page). `rebuild` queues each page's line-text fix and second reading before the first page is set (`rebuild_calls`); the type fits stay one page at a time. `correct_params`, `tidied`, `correction_prompt` split out.
- `layout.py`: `layout_params`, `text_params`, `read_params` and `settled` split out, so a stage plans the very calls the page makes.
- strata-python 0.2.22 or later (`submit_many`; normal and low jobs go through strata-models' bulk endpoint, the only one it takes them on now). `tests/utils/models_service.py` answers the bulk endpoint too.
- Tests: `test_ahead.py` **new**; the layout, rebuild and CLI tests check that the calls went in bulk before any page needed them.
- `pipeline.py`: a `Reading` keeps no decoded image (the stage holds every page's until the bulk answers come; a 200-page book of 3000x4000 scans would be about 7 GB), so `finish_read` reads the page again to cut its pictures, and drops each reading once its page is done (a review finding).
- `.github/workflows/unit.yml`, `integration.yml`: on Windows, when Chocolatey leaves no `tesseract.exe` (its feed refused the package on 2026-11-25 and still exited 0), install conda-forge's build through micromamba instead; a new step checks `tesseract --version` on every OS, so a missing command fails at install, not as 15 test errors.

**Pages the gate kept as scans go into type: lines the OCR missed put on their rows of ink, and fairer checks (branch `rows-from-ink`)**
Jonathan: look at the pages that couldn't be processed, some seem fairly normal. Ten of the 1874 book's 25 set pages were scans. Tesseract had skipped whole lines of display type on the adverts ("PAPERHANGINGS", "STRAW GOODS"), though the corrected text had them, or boxed lines with the page's frame or a neighbouring row; page 10 failed on one slip of the second reader; page 7's overlaps were italics leaning on each other.

- `rows.py` **new**: the rows of print found from the ink, paired in order with the corrected text's lines. `repair` puts a line the OCR missed or boxed badly on its row, word by word; `tidy` drops the frame read as a word ("|") and cuts boxes to their row, keeping the lines' numbers. A picture word (a pointing hand) is cut from the scan.
- `pipeline.py`: a page that fails is set again from its repaired lines, with a layout read for them, and that is kept only when it passes (`lines_put_right`, and `from_rows`: why it failed even so). A first version repaired every page and made well-read dialogue pages worse.
- `gate.py`: a word is lost when both readings have it and the page does not, or it stands in a run of two or more either has (`lost_words`); a letter's next neighbour must be covered by 60 % to count as overlapping; a picture character is no symbol to print; a line of one character is an ornament.
- `layout.py`: names the OCR saw in small capitals stay so ("Polly", not "POLLY"), not in a line of display capitals; a line the line fix emptied is kept when the corrected text has its words (a page number); a tidied page whose lines are numbered otherwise is set from the one its layout was read from; lines put on their rows are never left out of the layout.
- `tests/unit/test_rows.py` **new**, `test_gate.py`, `test_layout.py`, `test_pipeline.py`. Needs strata-models' branch `line-faces` for the adverts' faces.

**Pages set in type draw the corrected text, and the gate sees wrong sizes and misreads (branch `rebuild-text-size`)**
The first finished PDF of a whole book (44 pages, 17 of its 25 set pages passed) had pages the gate should not have passed: lines set too big, a headline's word set tiny, and names misread ("Juvpy", "PorrLy", "ccffin") though the page's stored text was right.

- `layout.py`: misread words are put right from the page's corrected text, word for word, each by the like word that stands for it (`with_corrected`): the lines stay the print's. A first version put whole corrected lines in, and page 11's, which joins a paragraph, ran off the page. `read_again`: the page read by Haiku from the picture alone. `align.py`: `letters` is shared.
- `pipeline.py`: the gate checks the words against that second reading when it is plausible, as well as against the page's text (`ocr["gate"]["by"]`), and the worse counts: a reading that stopped short must not relax it (review). Checking a rebuild against the reading it drew from hid misreads, and lines that reading never found.
- `gate.py`: **size**: no line over 1.25 times its block's size, and no words on one baseline over 1.8 times apart. Set on 25 pages of the 1874 book and 10 of the 1828 book: it flags every size fault seen by eye, and no other page.
- `tests/unit/`: the above.

## 2026-11-24

**A quality gate on pages set in type, and a finished PDF that keeps the scan of those that fail (branch `quality-gate`)**
Jonathan asked for a finished PDF for each input, with a gate set on the most difficult pages first; the marks and the fallback to the scan are the ones he agreed on 2026-11-24.

- `gate.py` **new**: a rebuilt page passes when at most 1 % of its corrected text's words are missing from the PDF, at most 1 % of its characters lie over others and none is off the page, its ink agrees with the scan's by at least 0.70 on the text, and every symbol of the text is drawn (a missing dagger shows as a box or a blank, which no other check sees). Character error against a reference is no gate: adverts whose text is perfect still drop and misplace lines.
- `pipeline.py`: the rebuild checks each page (`ocr["gate"]`, no migration) and does the worst read first. `export.py`: `book-rebuilt.pdf` is the finished PDF: pages that pass in type, every other page as its scan.
- `server/app.py`: a page's `gate` (null until it is set). `web/`: the Book screen says which pages are set in type and which kept their scan, with the reason on hover; the file is called Finished PDF.
- `tests/unit/test_gate.py`, `tests/utils/pdfs.py` **new** (real PDFs of real text, drawn by pdfium), `tests/unit/test_pipeline.py`, `web/tests/`. `README.md`, `AGENTS.md`, `docs/overview.md` follow.
- The marks were set knowing which of 14 hard pages looked right (7 pass, 7 fail). On 10 printed pages not looked at first: 8 pass, 2 fail (an advert with a line lost, a page whose daggers are not drawn), and by eye both failures are right. Two of the 8 have one line set visibly too big, and a misread word or two passes (1 % of a 300-word page is three words): no check sees a wrong size, and a running head's words can hide a lost one. The 7 unprinted pages among the worst read could not be set at all, so they keep their scans.
- Review: the pipeline test runs the real gate, and the symbol check looks at the drawing, not only the text layer (`tests/utils/pdfs.py` makes a font that draws a box for a dagger).

**Latest strata-python and strata-react, and the best page models from strata-models' evals (branch `claude/latest-libs-page-layout`)**
Jonathan asked for the latest shared libraries, and for the results of strata-models' page scan, layout and type evals to be used.

- strata-python 0.1 (git) to 0.2.13 (PyPI, `[db]`), strata-react 1.0.39 to 1.3.7. `strata_python.db` replaces the git-pinned `omarchy_db` (`[tool.strata-db]`, `STRATA_DB_LIVE`, `STRATA_DB_DATABASE`; the migrations are unchanged) and `strata_python.clients.models` replaces `strata_models_client`. Tests use the plugin's fixtures (`tests/utils/fakes.py` goes), `tests/unit/test_database.py` runs the standard database tests, and Dependabot replaces the upgrade workflow. A service must set `STRATA_DB_LIVE=1` and `STRATA_DB_DATABASE`.
- **Correction** (eval ocr-hard, ten worst pages, 2026-11-24): the text corrected is now Tesseract's reading of the adaptively cleaned page, by Claude Haiku (preset ocr-correct-v2): 0.27 % of characters wrong, against 3.7 % with qwen3.5-9b-vl, the model it replaces. Ten pages only: plain Tesseract then Haiku, 0.88 %, is not clearly worse. Its lines are matched to the kept OCR lines by likeness (`align.py`).
- **Layout** (page-layout, 20 pages): a text page's blocks and roles are Claude Opus's (page-layout-fix-v2; blocks found 96.5 %, Tesseract's 64 %). `book.md` follows it: headings marked, running heads and page numbers dropped, reading order. Setting `layout`.
- **Rebuild** (page-rebuild, 20 pages, candidate full-opus): stage `rebuild`, the Set in type button: each text page set again in matched type with its figures and rules, into `book-rebuilt.pdf`. Only run when asked. Ink agreement 76 % with the scan, Tesseract in Times 37 %.
- `export.py` (review): a body line the layout missed, or a corrected line with no like among the OCR's, is never dropped with a running head; a block's lines keep the layout's order; a line part text and part page number is text (`tests/unit/test_export.py`).
- `web/tests/visual/baselines/`: 30 rewritten by the CI workflow for strata-react 1.3.7 and the Set in type button. `AGENTS.md` follows.
- `pipeline.py`: the rebuild does one page at a time (a run of 14 hard pages ran strata-models out of memory; its font-match fix is strata-models #116, which the rebuild needs).
- The page-rebuild report's own pick is `full-every-face` (78 %, the fonts tried exhaustively). It is 2 points over the shortlist, under the 3 the eval asks for a change, and twice the time, so the font-match default Jonathan chose on 2026-11-23 stays.

## 2026-11-14

**Correct every text page's OCR with a vision-language model (branch `claude/project-thread-0n1ijc`)**
Jonathan asked for evals of the trickier pages, before and after OCR. On strata-models' ocr-pages eval (10 hard pages of both books, typed out by hand), Tesseract alone got 5.1 % of characters wrong, the best page cleaning 3.1 %, and Tesseract then qwen3.5-9b-vl correcting its text against the page 0.3 % (small capitals: "Puxcr", "Jupy" became PUNCH, JUDY), at about 18 s of GPU time a page. He chose to correct every text page.

- `pipeline.py`: after the OCR, a text page's text (noise lines already dropped) goes with its picture to strata-models' `vision-language` role (`models_correct`: preset `ocr-correct-v1`, temperature 0), and the page's text is the answer; `ocr["corrected"]` keeps `{model, text}` or `{model, error}`. Tesseract's lines and boxes stay, so the searchable PDF and figure finding are as before. A failed correction, or one far shorter or longer than its text (`plausible`), keeps Tesseract's text. Covers, pictures, blanks and typed pages are not sent; the kind is now guessed before the correction so a picture page is never sent. `Runner(correct=...)` stands in for the service in tests.
- `export.py`: `corrected_lines` puts each corrected line where Tesseract found the line it corrects, so the Markdown keeps its paragraphs and pictures in place; a correction that joined or split lines goes in whole as one block (review: corrected lines no longer matched the OCR's and were dropped from `book.md`). `pipeline.py`: the correction records which OCR lines it corrected (`kept_lines`). `tests/unit/test_export.py`: both cases.
- `settings.py`: `correct` (STRATASCAN_CORRECT), the model key (default `qwen3.5-9b-vl`) or `off`.
- `tests/unit/test_pipeline.py`: corrections replace text pages' text and keep both; typed pages, pictures and covers are not sent; a failed or implausible correction keeps the OCR text; `off`. `tests/conftest.py`: the shared runner has no correction. `tests/utils/models_service.py`: the stand-in answers `vision-language` correction jobs; `tests/integration/test_cli.py`: each text page is sent for correction with its picture.
- README, `docs/overview.md`, `docs/progress.md`: the correction pass and its numbers.

## 2026-11-13

**Stop committing the web build (branch `claude/project-thread-0n1ijc`)**
Jonathan asked about the static assets folder: the built web app had been committed, because `.gitignore` still named the template's `src/app/server/static/` after the package rename.

- `.gitignore`: ignores `src/stratascan/server/static/` (what `npm run build` writes and `strata-scan serve` serves); the 18 built files are removed from git. Deploying builds them (`docs/deploying.md`, step 1).

**Review fixes: hand work, one-page tasks and failed reads (branch `claude/project-thread-0n1ijc`)**
Three findings from the automated review on #5, each confirmed by a test that failed before the fix.

- `src/stratascan/pipeline.py`: detect leaves a scan alone when any of its pages has a person's work (a cut, typed text, or a hand-drawn picture), not only a hand cut: re-detecting deleted the pages and their typed text and pictures with them. A task for chosen pages follows their scans through detect, which gives the new pages new ids (a following `read` found none). The book's error is cleared once per task, so a successful export no longer hides a read that failed.
- `tests/unit/test_pipeline.py`: a test for each.

**strata-scan: the web app, and blank pages kept whole (branch `claude/project-thread-0n1ijc`)**
The second half of the same request: the screens to look at a book, correct a page's cut, text and pictures, and make the files. Running the 1874 book through the API showed blank pages with no scanner bed cropped to a patch, so the page finder changed too.

- `web/src/api.ts`: the books/pages/scans/figures endpoints and their types, the geometry helpers the cut editor shares with the server (`turnedSize`, `turnCrop`, `wrapAngle`) and the sentences (`describeBook`, `pageName`).
- `web/src/screens/BooksScreen.tsx`, `BookScreen.tsx`, `PageScreen.tsx`: **new**; the shelf (add by upload or by path), a book (its work as a `useJob`, pages, pictures, files) and a page (cut: turn, crop, split or join a spread; text: unsure lines, kind, label; pictures: draw, remove). `Layout.tsx`, `routes.tsx`, `SystemScreen.tsx` (whether strata-models can read), `SettingsScreen.tsx` (data folder, resolution, pages at once), `NotFoundScreen.tsx`. `GreetingsScreen.tsx`, `LogScreen.tsx` and their tests, stories and baselines: removed.
- `web/src/mocks/fixtures.ts`, `handlers.ts`, `images.ts` (**new**: three page previews from the 1874 book, public domain): the two books as sample data, every endpoint and each failure state.
- `web/tests/integration/{Books,Book,Page}Screen.test.tsx` **new**; `App`, `Settings`, `System` tests and `tests/unit/logic.test.ts` rewritten. 65 tests, 100% on every coverage metric.
- `web/stories/{books,book,page}.stories.tsx` **new**, `system.stories.tsx`: NoReader. `web/strata-visual.config.ts`: books, book, page, system and settings routes; `web/tests/visual/baselines/`: all new (greetings and log removed).
- `web/vite.config.ts`: a function of the mode; `--mode visual` (`build:visual` in `package.json`) adds `<base href="/">`, because the visual runner serves the build without the server's `<base>` and a nested route (`/books/1`) otherwise asks for `/books/assets/...`. `web/vitest.config.ts` calls it for the test mode. Bundle size comment corrected (940 kB).
- `src/stratascan/geometry.py`: `_page_mask` takes the whole scan as the page when Otsu's two classes are closer than `BED_CONTRAST` (30): a scan of paper only. `tests/unit/test_geometry.py`: a blank page with no bed stays whole.

**strata-scan: scanned books to pages, text, pictures and a searchable PDF; backend and CLI (branch `claude/project-thread-0n1ijc`)**
Jonathan asked to turn this repo (until now a copy of python-app-template) into a web app for processing two scanned books: rotate, crop, extract text and pictures, OCR, with model work in strata-models and screens from strata-react. This entry is the backend, CLI, tests and deploy files; the web app follows on the same branch.

- `src/app` -> `src/stratascan`, `app`/`app.cmd` -> `strata-scan`/`strata-scan.cmd`; `pyproject.toml`: name `strata-scan`, script `strata-scan`, port 8368, dependencies opencv-python-headless, numpy, pypdfium2, pypdf, pillow, python-multipart, omarchy-db and strata-models-client (git sources), `[tool.omarchy-db]`, plugin tuning variables. `uv.lock`.
- `src/app/greet.py`, `tests/unit/test_greet.py`: removed with the greetings sample.
- `settings.py`: `data_dir`, `max_dpi` (600), `workers` (4).
- `db/models.py`, `migrations/20261113_85a64741b9b6_initial.py`, `store.py`: **new**; books, scans, pages, figures in schema `stratascan` (defaults written portably by hand: `sa.false()`, `CURRENT_TIMESTAMP`).
- `files.py`, `sources.py`, `geometry.py`, `figures.py`, `pipeline.py`, `export.py`: **new**; the folder layout, import, page finding, picture finding, the four stages and their runner, the exports. Why each threshold is what it is: `docs/progress.md`.
- `server/app.py`: the books/pages/scans/figures API (listed in its docstring); the greetings routes removed. `server/landing.html`: lists the books when the web app is not built. `system.py`: data folder size and whether strata-models has the `ocr` role. `cli.py`: `add`, `books` (`--json` is the API's book shape), `run`, `export`; `run` on a missing book says so.
- `tests/utils/books.py`, `tests/utils/models_service.py`: **new**; synthetic books (real type, an engraving, a scanner bed, a tilt, a cover) and a strata-models stand-in that runs the real `tesseract`. `tests/conftest.py`: a fresh database per test (`db_env`), `runner`, `make_book`, `models_service`.
- `tests/unit/test_{geometry,figures,sources,pipeline,export,server}.py`: **new**; `test_{cli,settings,system,version}.py` rewritten. 45 tests, 96% coverage.
- `tests/integration/`: rewritten for the CLI (a book added, read and exported through the stand-in) and the API on a real server (`live_app`: upload, wait, re-crop, typed text survives a re-read, hand-drawn picture, zip download).
- `.github/workflows/unit.yml`, `integration.yml`: install Tesseract on Linux, macOS and Windows; `dbtool check` once.
- `deploy/app.service` -> `deploy/strata-scan.service` (database and strata-models variables), `deploy/strata-scan.caddy` **new**; `docs/deploying.md`: the database and strata-models steps.
- `README.md`, `AGENTS.md`, `tests/README.md`, `docs/overview.md`, `docs/implementation-plan.md`, `docs/progress.md`: describe strata-scan instead of the template sample.

## 2026-11-09

**Regenerate visual baselines on the CI runner (branch `claude/project-thread-iw7199`)**
Jonathan wants every dependency kept current, including Dependabot's playwright and lucide-react bumps. Those change the Chromium or the icons behind every screenshot, and a laptop cannot reproduce the CI Chromium, so the baselines are now written by a manual workflow.

- `.github/workflows/update-visual-baselines.yml`: **new**; manual run on a chosen branch: `test:visual:update`, then `test:visual` to prove stability, then commits `web/tests/visual/baselines` to that branch.
- `AGENTS.md`: CI section mentions it.

**Move onto the strata-python library (branch `claude/project-thread-iw7199`)**
Jonathan asked for the shared server code to live in a `strata-python` project (like strata-react) so the template stops duplicating it, and for apps to track its latest. This replaces the template's own copies; behaviour is unchanged except where noted.

- `pyproject.toml`, `uv.lock`: depend on `strata-python` as a git source tracking `main` (the lock pins the commit); pytest options `strata_env_prefix`/`strata_tuning_vars` configure the library's plugin.
- `src/app/oslib.py`, `scripts/check.py`, `tests/utils/http_server.py`, `tests/unit/test_oslib.py`, `tests/unit/test_http_server.py`: **removed**, now `strata_python.oslib`, `strata-check` and the plugin's `http_server` fixture (the library tests them, with real processes and sockets).
- `src/app/settings.py`: declares the two settings with `strata_python.settings.Settings`; same files and `APP_*` variables. Corrections: a bad `data_dir` or blank greeting now raises ValueError from `save` (the API answers 400, as it did for a relative path), `~` in `data_dir` is expanded when saved, and a bad stored or environment value falls back to the default instead of crashing.
- `src/app/server/app.py`, `src/app/cli.py`: health, settings and page routes, `serve`, `doctor` and `set` come from the library; the app keeps its own routes and `hello`/`messages`.
- `tests/conftest.py`: hermetic environment, no-network guard and `http_server` fixture removed (plugin). The `fake_*` fixtures stay as last resorts.
- `scripts/check`, `.github/workflows/unit.yml`: run `strata-check`. `.github/workflows/upgrade-strata-python.yml` **new**: weekly lock upgrade that runs the gate and opens a PR.
- `AGENTS.md`, `README.md`: describe the library, the tracking-main rule and the upgrade workflow.

**Testing policy: real code over mocks (branch `claude/project-thread-iw7199`)**
Asked to steer tests away from mocks towards real HTTP, embedded databases and installed tools, and to make skipping deliberate.

- `AGENTS.md`: **new** Testing policy section (real by default; mocks only for true externals in quick many-case unit tests; install ffmpeg and the like instead of mocking; no silent skips, a skip is a marker with a reason and a switch; machine-heavy tests are marked and run where the machine is).
- `tests/utils/http_server.py`, `tests/unit/test_http_server.py`: **new**. A real loopback HTTP server scripted per test (`http_server` fixture in `tests/conftest.py`); a request no route answers fails the test at teardown.
- `tests/utils/fakes.py`: docstring marks the doubles as a last resort. `tests/README.md`: layout notes point to the policy.
- `pyproject.toml`: ruff `TID` rules selected, `pytest.importorskip` banned with the reason.

**AGENTS.md reorganised as the basis for apps made from the template (branch `claude/project-thread-iw7199`)**
Asked to make the agent instructions suitable as the starting point for future apps, and to point database work at the shared database project.

- `AGENTS.md`: regrouped into rules for every change (run `scripts/check`, changelog and docs in the same commit, comment the why, no secrets or machine-specific details, strict types, tests, report what was run), layout, Python tooling, tests, web, CI and a closing checklist. Says which parts to keep unchanged in a derived app. Content of the earlier bullets is kept.
- `AGENTS.md`: **new** Database section. Apps use [jburnhams/database](https://github.com/jburnhams/database) (one shared database, one schema per app, models and migrations in the app repo, `dbtool check` in CI, never one database per app) and link its adoption guide rather than repeating it.

**Generic deployment notes and a systemd unit example (branch `claude/project-thread-iw7199`)**
A Docker image was dropped from the plan because apps are not deployed that way. These files are deliberately free of machine-specific details.

- `deploy/app.service`: **new**. Example systemd user unit running `uv run --locked --no-dev app serve`.
- `docs/deploying.md`: **new**. Build, install, run, reverse-proxy and how to keep a service file in step with the repo.
- `AGENTS.md`: points to them; the stale `setup_env` mention is gone (corrects the earlier line left behind by the uv change).

**Move the Python side to uv, typed strict, one gate (branch `claude/project-thread-iw7199`)**
Asked for an evaluation of this template against current best practice; the tooling gaps it found are closed here. Behaviour of the app is unchanged.

- `pyproject.toml`: now a real project (`[project]`, hatchling build, `app` console script, `[dependency-groups] dev`), with `--strict-markers --strict-config` for pytest, ruff rules `E,F,I,B,UP,SIM,RUF,C4,PT,S` at line length 120, and pyright strict.
- `uv.lock`, `.python-version`: **new**. Builds are reproducible; CI installs with `uv sync --locked`.
- `requirements.txt`, `requirements-test.txt`, `scripts/setup_env.sh`, `scripts/setup_env.ps1`: **removed**; `uv sync` replaces them. `app` and `app.cmd` stay as thin wrappers over `uv run app`.
- `scripts/check`, `scripts/check.py`: **new**. The one gate (lockfile, ruff lint and format, pyright, ty, unit tests with coverage) for git hooks, agents and CI.
- `src/app/`: fully annotated; `__version__` now reads the package metadata. `oslib.py` relaxes pyright for that one file because its Windows branches use APIs the Linux stubs lack. Formatting is `ruff format` (separate commit, no behaviour change).
- `tests/`: new `test_version.py` and a partial-settings test (coverage is 100% again); a few asserts split for ruff's PT018.
- `.github/workflows/unit.yml`, `integration.yml`: uv with cache; lint, format and types run once on Linux 3.13; weekly `uv audit`. `.github/dependabot.yml`: **new** (uv, npm, actions).
- README, AGENTS.md, test READMEs, docs: commands updated to uv and `scripts/check`.
- Not done yet: Dockerfile and systemd unit, copier conversion, release workflow (next phases).
