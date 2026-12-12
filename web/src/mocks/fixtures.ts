// Sample data for the mock server (handlers.ts): the same records answer the unit and integration
// tests, every Storybook story and the visual suite's screenshots, so a screen looks the same in
// each. They follow the two real books strata-scan was built for (both public domain), with fixed
// dates, so screenshots do not change from day to day.
import type {
  PictureKind,
  PictureMatch, Book, BookFigure, Kind, Line, PageDetail, PageSummary, Settings, SystemStatus, PageMatch } from '../api'

export const defaultSettings: Settings = { data_dir: '/home/ada/scans', max_dpi: '600', workers: '4' }

/** The 1874 manual, read and exported. */
export const ward: Book = {
  id: 1,
  title: 'Punch and Judy, with instructions how to manage the little wooden actors',
  author: 'T. A. M. Ward',
  source: '/home/ada/books/punch-and-judy-1874.pdf',
  lang: 'eng',
  mode: 'printed',
  stage: 'idle',
  done: 44,
  total: 44,
  error: null,
  created_at: '2026-11-13T21:40:00',
  updated_at: '2026-11-13T21:43:02',
  scans: 44,
  pages: 44,
  read: 44,
  figures: 14,
  to_check: 3,
  files: { 'book.md': 1794606182, 'book.txt': 1794606182, 'book.pdf': 1794606183, 'book.zip': 1794606184 },
}

/** The 1828 Collier and Cruikshank, half read. */
export const collier: Book = {
  id: 2,
  title: 'Punch and Judy, with illustrations by George Cruikshank',
  author: 'J. P. Collier',
  source: '/home/ada/books/punch-and-judy-1828.pdf',
  lang: 'eng',
  mode: 'printed',
  stage: 'read',
  done: 97,
  total: 206,
  error: null,
  created_at: '2026-11-13T22:35:35',
  updated_at: '2026-11-13T22:59:43',
  scans: 206,
  pages: 206,
  read: 97,
  figures: 21,
  to_check: 0,
  files: {},
}

export const initialBooks: Book[] = [collier, ward]

/** The kinds of the 1874 book's 44 pages, as the reader guessed them. */
const kinds: Kind[] = [
  'cover', 'cover', 'picture', 'blank', 'blank', 'blank', 'blank', 'blank', 'picture', 'blank',
  ...Array.from({ length: 24 }, () => 'text' as Kind),
  'blank', 'text', 'blank', 'blank', 'blank', 'blank', 'blank', 'text', 'picture', 'cover',
]

/** The signed links the server gives (server/app.py `file_link`); the handlers answer them by path, not signature. */
export const thumbLink = (pageId: number) => `/api/files/sig/books/1/previews/thumb-${pageId}.jpg?v=1`
export const figureLink = (figureId: number) => `/api/files/sig/books/1/figures/${figureId}.png?v=1`

/** The 1874 book's pages, in reading order: ids 101 to 144. Pages 14 to 33 carry their printed number as the label. */
export const wardPages: PageSummary[] = kinds.map((kind, i) => {
  const position = i + 1
  const sure = kind === 'cover' ? 0.2 : 0.9
  return {
    id: 100 + position,
    book_id: 1,
    scan_id: position,
    position,
    side: 'single',
    angle: 0,
    crop: { x: 0, y: 0, w: 2674, h: 4084 },
    confidence: sure,
    hand: false,
    kind,
    label: position >= 14 && position <= 33 ? String(position - 10) : null,
    read: true,
    ocr_conf: kind === 'text' ? 92.4 : null,
    words: kind === 'text' ? 300 + ((position * 37) % 150) : 0,
    text_edited: false,
    figures: kind === 'picture' || kind === 'cover' ? 1 : 0,
    error: null,
    gate: null,
    thumb: thumbLink(100 + position),
  }
})

/** The first lines of page 14, as Tesseract read them (boxes in the page's pixels). */
export const page14Lines: Line[] = [
  { text: '4. PUNCH AND JUDY.', box: [481, 445, 1174, 59], conf: 94.6 },
  { text: '“The Play of Puncn anp Jupy,” observes a writer in Har-', box: [556, 623, 1781, 65], conf: 61.8 },
  { text: 'pers Monthly, “was exhibited for a short time at a popular', box: [473, 710, 1865, 67], conf: 91.4 },
  { text: 'place of amusement in Mew York City, in 1870, but did not', box: [482, 795, 1857, 66], conf: 95.9 },
  { text: 'take sufficiently with the audience to induce the managers to', box: [482, 880, 1853, 67], conf: 96.2 },
  { text: 'go on with it.”', box: [484, 966, 429, 67], conf: 96.3 },
  { text: 'The true cause of its failure, at the time, doubtless arose from', box: [552, 1050, 1784, 60], conf: 96.2 },
  { text: 'the vulgar and impure language, used by the fellow that work-', box: [482, 1133, 1854, 68], conf: 95.5 },
  { text: 'ed the Figures.', box: [485, 1220, 439, 66], conf: 96.1 },
]

/** Page 14 in full, as `GET /api/pages/114` answers. */
export const page14: PageDetail = {
  ...wardPages[13],
  scan: { id: 14, position: 14, width: 2674, height: 4084, dpi: 500 },
  size: { w: 2674, h: 4084 },
  text: page14Lines.map(l => l.text).join('\n'),
  lines: page14Lines,
  ocr_model: 'tesseract-eng',
  figures_list: [],
  siblings: [{ id: 114, side: 'single', angle: 0, crop: { x: 0, y: 0, w: 2674, h: 4084 } }],
  prev_id: 113,
  next_id: 115,
}

/** Page 9, an engraving with a few words under it: one picture found. */
export const page9: PageDetail = {
  ...wardPages[8],
  angle: 0.7,
  crop: { x: 24, y: 16, w: 2660, h: 4063 },
  confidence: 0.68,
  scan: { id: 9, position: 9, width: 2660, height: 4063, dpi: 500 },
  size: { w: 2660, h: 4063 },
  text: 'PUNCH AND JUDY.',
  lines: [{ text: 'PUNCH AND JUDY.', box: [820, 3620, 1010, 90], conf: 88.0 }],
  ocr_model: 'tesseract-eng',
  figures_list: [{ id: 9, page_id: 109, x: 300, y: 420, w: 2060, h: 3020, caption: null, hand: false }],
  siblings: [{ id: 109, side: 'single', angle: 0.7, crop: { x: 24, y: 16, w: 2660, h: 4063 } }],
  prev_id: 108,
  next_id: 110,
}

/** Any other page of the book, from its summary: no lines, no pictures. */
export function pageDetail(p: PageSummary): PageDetail {
  const at = wardPages.findIndex(x => x.id === p.id)
  return {
    ...p,
    scan: { id: p.scan_id, position: p.position, width: p.crop.w, height: p.crop.h, dpi: 500 },
    size: { w: p.crop.w, h: p.crop.h },
    text: p.kind === 'text' ? 'The text of this page.' : null,
    lines: [],
    ocr_model: 'tesseract-eng',
    figures_list: [],
    siblings: [{ id: p.id, side: p.side, angle: p.angle, crop: p.crop }],
    prev_id: at > 0 ? wardPages[at - 1].id : null,
    next_id: at >= 0 && at < wardPages.length - 1 ? wardPages[at + 1].id : null,
  }
}

/** Every picture in the 1874 book. */
export const wardFigures: BookFigure[] = [
  ...wardPages.filter(p => p.figures).map(p => ({ id: p.position, page_id: p.id, x: 300, y: 420, w: 2060, h: 3020, caption: null, hand: false, page_position: p.position, page_label: p.label, image: figureLink(p.position) })),
  // one drawn by hand, wide, with its caption typed
  { id: 50, page_id: 122, x: 480, y: 2400, w: 1800, h: 900, caption: 'Punch and the Constable', hand: true, page_position: 22, page_label: '12', image: figureLink(50) },
]

/** The 1874 book's pictures with their kinds and drawings (`GET /api/books/1/pictures`): engravings redrawn, one of them to look at; the
 * cover's coloured plate and a photograph kept as pictures; an advert's type set with its page, and a slanted title kept as a picture (to look
 * at); the hand-drawn picture not asked yet. */
export const wardPictures: PictureMatch[] = wardFigures.map(f => {
  const kind: PictureKind | null =
    f.hand ? null
    : f.page_position === 1 ? { kind: 'colour-print', group: 'illustration', line_art: false, colour: true, why: 'printed in flat colours', model: 'qwen3.5-9b-vl' }
    : f.page_position === 9 ? { kind: 'halftone', group: 'photo', line_art: false, colour: false, why: 'a photograph printed through a dot screen', model: 'qwen3.5-9b-vl' }
    // type: set in type with its page when level (the scan's skew); printed at an angle, kept as a picture
    : f.page_position === 2 ? { kind: 'text', group: 'other', line_art: true, colour: false, why: 'display type of an advertisement', model: 'qwen3.5-9b-vl', angle: 0.4 }
    : f.page_position === 3 ? { kind: 'text', group: 'other', line_art: true, colour: false, why: 'a title set on a slant', model: 'qwen3.5-9b-vl', angle: -14 }
    : { kind: f.page_position === 43 ? 'wood-engraving' : 'engraving', group: 'illustration', line_art: true, colour: false, why: null, model: 'qwen3.5-9b-vl' }
  const text = kind?.kind === 'text'
  const typed = text && Math.abs(kind?.angle ?? 0) <= 2
  const ink = f.page_position === 43 ? 0.61 : 0.9 + (f.page_position % 9) / 100
  const vector = kind?.line_art && !text ? { engine: 'potrace-tones', model: 'vectorise-potrace', bytes: 180_000 + f.page_position * 9_000, nodes: 4200 + f.page_position * 37, match: { ink, ink_scan: 0.21, ink_finished: 0.2, shape: 0 } } : null
  const why = text && !typed ? ['type printed at 14°, kept as a picture until type can be set at an angle'] : vector && ink < 0.8 ? [`the drawing's ink agrees only ${Math.round(100 * ink)}%`] : []
  return { figure_id: f.id, page_id: f.page_id, position: f.page_position, label: f.page_label, caption: f.caption, w: f.w, h: f.h, cut: true, kind, typed, vector, look: why.length > 0, why }
})

export const GB = 1e9

export const systemStatus: SystemStatus = {
  version: '0.1.0',
  python: '3.13.1',
  platform: 'Linux 6.8.0',
  data_dir: defaultSettings.data_dir,
  data_bytes: 1.84 * GB,
  disk: { total: 512 * GB, used: 301.6 * GB, free: 210.4 * GB },
  models: { url: 'http://127.0.0.1:8366', available: true, ocr_model: 'tesseract-eng' },
}

/** The same server with its data disk past the "nearly full" threshold. */
export const systemNearlyFull: SystemStatus = { ...systemStatus, disk: { total: 512 * GB, used: 492 * GB, free: 20 * GB } }

/** strata-models is not answering: pages cannot be read. */
export const systemNoModels: SystemStatus = { ...systemStatus, models: { url: 'http://127.0.0.1:8366', available: false, ocr_model: null } }

/** The Ward book's pages against their finished pages (`GET /api/books/1/compare`): the last four not set yet, three to look at, one for each kind of fault. */
export const wardMatches: PageMatch[] = wardPages.map(p => {
  const finished = p.position <= 40
  const faults: Record<number, string[]> = {
    7: ["a line is set 1.6 times its block's size"],
    16: ['the ink agrees only 38%'],
    22: ["the finished page has almost none of the scan's ink"],
  }
  const why = finished ? (faults[p.position] ?? []) : ['not set yet']
  const ink = p.position === 16 ? 0.38 : p.position === 22 ? 0.02 : p.kind === 'blank' ? 1 : 0.78 + ((p.position * 7) % 15) / 100
  return {
    page_id: p.id,
    position: p.position,
    label: p.label,
    kind: p.kind,
    side: p.side,
    scan_id: p.scan_id,
    finished,
    match: finished ? { ink, ink_scan: 0.06, ink_finished: p.position === 22 ? 0.001 : 0.055, shape: 0 } : null,
    gate: finished && p.kind === 'text' ? { passed: p.position !== 7, reasons: p.position === 7 ? faults[7] : [] } : null,
    look: why.length > 0,
    why,
  }
})
