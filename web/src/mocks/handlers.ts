// The mock server: MSW handlers for every endpoint the app calls, answering like a healthy server.
// One set serves the jsdom tests (Node, tests/utils/server.ts), Storybook (a service worker,
// .storybook/preview.tsx) and the visual suite (Node, strata-visual.config.ts), so the app's real
// fetch, query and DataView code runs in all three and nothing is a module mock.
//
// The named handlers below each replace one route to put a test, story or screenshot into another
// state: `server.use(booksError)` in a test, `msw.use(booksError)` in a story's beforeEach,
// `states: { error: [booksError] }` in the visual config.
import { delay, http, HttpResponse } from 'msw'
import type { Drawing } from 'strata-react'
import { paths, type Book, type Figure, type PageDetail, type PageMatch, type PageSummary, type PictureMatch, type Settings, type Stage } from '../api'
import { collier, defaultSettings, initialBooks, page14, page9, pageDetail, wardMatches, systemNearlyFull as nearlyFull, systemNoModels as noModels, systemStatus, thumbLink, ward, wardFigures, wardPages, wardPictures } from './fixtures'
import { coverPage, picturePage, textPage } from './images'

/** What the mock server holds. Writes change it, so a test can add a book and see it listed. */
export const mock = {
  settings: { ...defaultSettings } as Settings,
  books: [...initialBooks] as Book[],
  pages: [...wardPages] as PageSummary[],
  details: { 109: page9, 114: page14 } as Record<number, PageDetail>,
  matches: [...wardMatches] as PageMatch[],
  pictures: [...wardPictures] as PictureMatch[],
  /** Marks by `page-<id>` or `figure-<id>`, as feedback.py keeps them. */
  feedback: {} as Record<string, Drawing>,
}

/** Back to the healthy state: call between tests and stories. */
export function resetMock() {
  mock.settings = { ...defaultSettings }
  mock.books = [...initialBooks]
  mock.pages = [...wardPages]
  mock.details = { 109: page9, 114: page14 }
  mock.matches = [...wardMatches]
  mock.pictures = [...wardPictures]
  mock.feedback = {}
}

// Matched as paths, so they answer whatever origin and base the app runs under.
const at = (path: string) => `*${path}`

const refused = (detail: string, status = 400) => HttpResponse.json({ detail }, { status })
const down = () => new HttpResponse(null, { status: 503, statusText: 'Service Unavailable' })

function jpeg(b64: string) {
  const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0))
  return new HttpResponse(bytes, { headers: { 'Content-Type': 'image/jpeg' } })
}

/** The picture for a page: a cover, an engraving or a page of type, by its kind. */
function pagePicture(id: number) {
  const kind = mock.pages.find(p => p.id === id)?.kind
  return jpeg(kind === 'cover' ? coverPage : kind === 'picture' ? picturePage : textPage)
}

const findBook = (id: number) => mock.books.find(b => b.id === id)
const detail = (id: number): PageDetail | undefined => {
  const p = mock.pages.find(x => x.id === id)
  if (!p) return undefined
  const siblings = mock.pages.filter(x => x.scan_id === p.scan_id).map(({ id, side, angle, crop }) => ({ id, side, angle, crop }))
  const at = mock.pages.indexOf(p)
  return {
    ...(mock.details[id] ? { ...mock.details[id], ...p } : pageDetail(p)),
    siblings,
    prev_id: mock.pages[at - 1]?.id ?? null,
    next_id: mock.pages[at + 1]?.id ?? null,
  }
}

export const handlers = [
  http.get(at(paths.health), () => HttpResponse.json({ ok: true, version: systemStatus.version })),
  http.get(at(paths.system), () => HttpResponse.json({ ...systemStatus, data_dir: mock.settings.data_dir })),
  http.get(at(paths.settings), () => HttpResponse.json(mock.settings)),
  http.put(at(paths.settings), async ({ request }) => {
    const body = (await request.json()) as Partial<Settings>
    if (body.data_dir !== undefined && !body.data_dir.startsWith('/') && !body.data_dir.startsWith('~')) return refused('data_dir: must be an absolute path')
    mock.settings = { ...mock.settings, ...body }
    return HttpResponse.json(mock.settings)
  }),

  http.get(at(paths.books), () => HttpResponse.json(mock.books)),
  http.post(at(paths.books), async ({ request }) => {
    const b = (await request.json()) as { source: string; title?: string }
    if (!b.source.endsWith('.pdf') && !b.source.endsWith('/')) return refused(`${b.source} is not a PDF or a folder of pictures`)
    const book = newBook(b.title || b.source.split('/').filter(Boolean).pop()!.replace(/\.pdf$/, ''), b.source)
    return HttpResponse.json(book, { status: 201 })
  }),
  // The body is not read: in the jsdom tests a File from jsdom cannot be streamed through Node's fetch
  // ("Premature close"), and the screen has already refused anything but a PDF. The book is named as
  // an upload without a title is: after its file.
  http.post(at(paths.upload), () => HttpResponse.json(newBook('Uploaded book', '/uploads/book.pdf'), { status: 201 })),
  http.get(at('/api/books/:id'), ({ params }) => {
    const b = findBook(Number(params.id))
    return b ? HttpResponse.json(b) : refused(`there is no book ${params.id}`, 404)
  }),
  http.delete(at('/api/books/:id'), ({ params }) => {
    const b = findBook(Number(params.id))
    if (!b) return refused(`there is no book ${params.id}`, 404)
    if (b.stage !== 'idle') return refused(`${b.title} is busy (${b.stage}); try again when it is done`, 409)
    mock.books = mock.books.filter(x => x !== b)
    return HttpResponse.json({ removed: b.id })
  }),
  http.post(at('/api/books/:id/run'), async ({ params, request }) => {
    const b = findBook(Number(params.id))
    if (!b) return refused(`there is no book ${params.id}`, 404)
    const { stages } = (await request.json()) as { stages: Stage[] }
    // The mock does the work at once: the book is idle again, its files made, when the screen next asks.
    const done = { ...b, stage: 'idle' as Stage, done: b.pages, total: b.pages, files: stages.includes('export') ? ward.files : b.files }
    mock.books = mock.books.map(x => (x === b ? done : x))
    return HttpResponse.json({ ...b, stage: stages[0] }, { status: 202 })
  }),
  http.get(at('/api/books/:id/pages'), ({ params }) => HttpResponse.json(Number(params.id) === ward.id ? mock.pages : [])),
  http.get(at('/api/books/:id/compare'), ({ params }) => (findBook(Number(params.id)) ? HttpResponse.json(Number(params.id) === ward.id ? mock.matches : []) : refused(`there is no book ${params.id}`, 404))),
  // a spread is one picture of its pages: the mock answers with the first page's
  http.get(at('/api/books/:id/spread'), ({ request }) => pagePicture(Number(new URL(request.url).searchParams.get('pages')?.split(',')[0]))),
  http.get(at('/api/books/:id/figures'), ({ params }) => HttpResponse.json(Number(params.id) === ward.id ? wardFigures : [])),
  http.get(at('/api/books/:id/pictures'), ({ params }) => (findBook(Number(params.id)) ? HttpResponse.json(Number(params.id) === ward.id ? mock.pictures : []) : refused(`there is no book ${params.id}`, 404))),
  // a picture and its drawing: the mock answers both with the engraving, so every Compare view has two pictures that line up
  http.get(at('/api/figures/:id/image'), () => jpeg(picturePage)),
  http.get(at('/api/figures/:id/vector'), ({ params }) => (mock.pictures.find(p => p.figure_id === Number(params.id))?.vector ? jpeg(picturePage) : refused('the picture has not been redrawn', 404))),

  http.get(at('/api/pages/:id'), ({ params }) => {
    const d = detail(Number(params.id))
    return d ? HttpResponse.json(d) : refused(`there is no page ${params.id}`, 404)
  }),
  http.patch(at('/api/pages/:id'), async ({ params, request }) => {
    const id = Number(params.id)
    const d = detail(id)
    if (!d) return refused(`there is no page ${params.id}`, 404)
    const ch = (await request.json()) as Partial<PageDetail>
    const reshaped = ch.angle !== undefined || ch.crop !== undefined
    const next: PageDetail = { ...d, ...ch, hand: d.hand || reshaped, text_edited: d.text_edited || ch.text !== undefined, confidence: reshaped ? 1 : d.confidence }
    mock.details = { ...mock.details, [id]: next }
    mock.pages = mock.pages.map(p => (p.id === id ? { ...p, ...ch, hand: next.hand, text_edited: next.text_edited, confidence: next.confidence } : p))
    return HttpResponse.json(next)
  }),
  http.put(at('/api/scans/:id/pages'), async ({ params, request }) => {
    const scanId = Number(params.id)
    const { pages } = (await request.json()) as { pages: Pick<PageSummary, 'side' | 'angle' | 'crop'>[] }
    if (pages.length === 2 && [...pages.map(p => p.side)].sort().join() !== 'left,right') return refused("a spread's two pages are its left and right", 422)
    const old = mock.pages.filter(p => p.scan_id === scanId)
    if (!old.length) return refused(`there is no scan ${scanId}`, 404)
    const first = old[0]
    const made: PageSummary[] = pages.map((x, i) => ({ ...first, id: 1000 + scanId * 10 + i, side: pages.length === 2 ? x.side : 'single', angle: x.angle, crop: x.crop, hand: true, confidence: 1, read: false, words: 0, figures: 0, thumb: thumbLink(1000 + scanId * 10 + i) }))
    const at = mock.pages.indexOf(first)
    mock.pages = [...mock.pages.slice(0, at), ...made, ...mock.pages.slice(at + old.length)].map((p, i) => ({ ...p, position: i + 1 }))
    return HttpResponse.json(mock.pages.filter(p => p.scan_id === scanId))
  }),
  http.put(at('/api/pages/:id/figures'), async ({ params, request }) => {
    const id = Number(params.id)
    const d = detail(id)
    if (!d) return refused(`there is no page ${params.id}`, 404)
    const { figures } = (await request.json()) as { figures: Omit<Figure, 'id' | 'page_id' | 'hand'>[] }
    const list: Figure[] = figures.map((f, i) => ({ ...f, caption: f.caption ?? null, id: id * 100 + i, page_id: id, hand: true }))
    mock.details = { ...mock.details, [id]: { ...d, figures_list: list, figures: list.length } }
    mock.pages = mock.pages.map(p => (p.id === id ? { ...p, figures: list.length } : p))
    return HttpResponse.json(list)
  }),

  http.get(at('/api/pages/:id/image'), ({ params }) => pagePicture(Number(params.id))),
  http.get(at('/api/pages/:id/finished'), ({ params }) => (mock.matches.find(m => m.page_id === Number(params.id))?.finished ? pagePicture(Number(params.id)) : refused('the page is not set yet: set the book in type first', 404))),
  http.get(at('/api/scans/:id/image'), ({ params }) => pagePicture(mock.pages.find(p => p.scan_id === Number(params.id))?.id ?? 0)),
  // the signed links of page_json and figure_json, answered by their path
  http.get(at('/api/files/:sig/books/:book/previews/:name'), ({ params }) => pagePicture(Number(String(params.name).replace(/\D/g, '')))),
  http.get(at('/api/files/:sig/books/:book/figures/:name'), () => jpeg(picturePage)),
  ...(['page', 'figure'] as const).flatMap(subject => {
    const route = at(`/api/${subject === 'page' ? 'pages' : 'figures'}/:id/feedback`)
    const known = (id: number) => (subject === 'page' ? mock.pages.some(p => p.id === id) : mock.pictures.some(p => p.figure_id === id))
    return [
      http.get(route, ({ params }) => (known(Number(params.id)) ? HttpResponse.json({ drawing: mock.feedback[`${subject}-${params.id}`] ?? null }) : refused(`there is no ${subject} ${params.id}`, 404))),
      http.put(route, async ({ params, request }) => {
        const { drawing } = (await request.json()) as { drawing: Drawing }
        const key = `${subject}-${params.id}`
        if (drawing.strokes.length) mock.feedback[key] = drawing
        else delete mock.feedback[key]
        return HttpResponse.json({ drawing: drawing.strokes.length ? drawing : null })
      }),
    ]
  }),
]

function newBook(title: string, source: string): Book {
  const id = Math.max(0, ...mock.books.map(b => b.id)) + 1
  const book: Book = { ...collier, id, title, source, author: null, stage: 'import', done: 0, total: 0, scans: 0, pages: 0, read: 0, figures: 0, to_check: 0, files: {}, created_at: '2026-11-13T23:10:00', updated_at: '2026-11-13T23:10:00' }
  mock.books = [book, ...mock.books]
  return book
}

// States. A request that never answers is "loading"; 503 is a server that is down. The app's query
// client retries once, so an error shows after about a second (tests turn retries off).

export const booksLoading = http.get(at(paths.books), () => delay('infinite'))
export const booksEmpty = http.get(at(paths.books), () => HttpResponse.json([]))
export const booksError = http.get(at(paths.books), down)
export const uploadFails = http.post(at(paths.upload), down)

export const bookLoading = http.get(at('/api/books/:id'), () => delay('infinite'))
export const bookError = http.get(at('/api/books/:id'), down)
/** The 1828 book stopped part way: strata-models went away. */
export const bookFailed = http.get(at('/api/books/:id'), () => HttpResponse.json({ ...collier, stage: 'idle', error: 'strata-models is not running at http://127.0.0.1:8366' }))
export const pagesLoading = http.get(at('/api/books/:id/pages'), () => delay('infinite'))
export const compareLoading = http.get(at('/api/books/:id/compare'), () => delay('infinite'))
export const compareError = http.get(at('/api/books/:id/compare'), down)
/** Every finished page matches its scan. */
export const compareAllGood = http.get(at('/api/books/:id/compare'), () => HttpResponse.json(wardMatches.map(m => ({ ...m, finished: true, match: m.match ?? { ink: 0.9, ink_scan: 0.06, ink_finished: 0.06, shape: 0 }, look: false, why: [] }))))
export const runFails = http.post(at('/api/books/:id/run'), down)
export const picturesLoading = http.get(at('/api/books/:id/pictures'), () => delay('infinite'))
export const picturesError = http.get(at('/api/books/:id/pictures'), down)
export const picturesNotAsked = http.get(at('/api/books/:id/pictures'), () => HttpResponse.json(wardPictures.map(p => ({ ...p, kind: null, typed: false, vector: null, look: false, why: [] }))))
export const picturesAllGood = http.get(at('/api/books/:id/pictures'), () => HttpResponse.json(wardPictures.map(p => ({ ...p, look: false, why: [] }))))

/** Marks already made (two, one with a note), on whatever page or picture is asked about. */
export const markedDrawing: Drawing = {
  width: 1000,
  height: 1414,
  strokes: [
    { id: 'm1', brush: { kind: 'marker', colour: '#ff1493', width: 24, opacity: 0.45, hardness: 1, nib: 'round', pressure: false }, points: [[180, 420], [520, 430], [820, 425]], note: 'This line is set in the wrong face' },
    { id: 'm2', brush: { kind: 'marker', colour: '#ff1493', width: 24, opacity: 0.45, hardness: 1, nib: 'round', pressure: false }, points: [[160, 900], [160, 1100]] },
  ],
}
export const pageMarked = http.get(at('/api/pages/:id/feedback'), () => HttpResponse.json({ drawing: markedDrawing }))
export const pictureMarked = http.get(at('/api/figures/:id/feedback'), () => HttpResponse.json({ drawing: markedDrawing }))
export const feedbackError = [http.get(at('/api/pages/:id/feedback'), down), http.get(at('/api/figures/:id/feedback'), down)]
export const feedbackSaveFails = [http.put(at('/api/pages/:id/feedback'), down), http.put(at('/api/figures/:id/feedback'), down)]
export const pageLoading = http.get(at('/api/pages/:id'), () => delay('infinite'))
export const pageError = http.get(at('/api/pages/:id'), down)
export const savePageFails = http.patch(at('/api/pages/:id'), down)
export const reshapeFails = http.put(at('/api/scans/:id/pages'), down)
export const saveFiguresFails = http.put(at('/api/pages/:id/figures'), down)
/** Page 14's scan as a spread split by hand: this page is its left half. */
export const pageSpread = http.get(at('/api/pages/:id'), () =>
  HttpResponse.json({
    ...page14,
    side: 'left',
    hand: true,
    confidence: 1,
    crop: { x: 0, y: 0, w: 1337, h: 4084 },
    siblings: [
      { id: 114, side: 'left', angle: 0, crop: { x: 0, y: 0, w: 1337, h: 4084 } },
      { id: 1141, side: 'right', angle: 0, crop: { x: 1337, y: 0, w: 1337, h: 4084 } },
    ],
  }),
)
/** A page whose scan is missing from the data folder. */
export const pageNoScan = http.get(at('/api/pages/:id'), () => HttpResponse.json({ ...page14, scan: null }))

export const systemLoading = http.get(at(paths.system), () => delay('infinite'))
export const systemError = http.get(at(paths.system), down)
export const systemNearlyFull = http.get(at(paths.system), () => HttpResponse.json(nearlyFull))
export const systemNoModels = http.get(at(paths.system), () => HttpResponse.json(noModels))

export const settingsLoading = http.get(at(paths.settings), () => delay('infinite'))
export const settingsError = http.get(at(paths.settings), down)
export const saveSettingsFails = http.put(at(paths.settings), down)
