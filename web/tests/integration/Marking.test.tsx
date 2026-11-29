// Marks on a compared page or picture (src/screens/Marking.tsx): the marker, the note box it opens, Undo, the list of marks, and the
// marks kept per page and per picture through the real fetch to the mock server (mock.feedback). jsdom loads no pictures and lays
// nothing out, so a test gives the scan a natural size (Compare learns it on load) and the drawing's SVG a size on screen.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent } from '@testing-library/react'
import { feedbackError, feedbackSaveFails, mock, pageMarked, pictureMarked } from '../../src/mocks/handlers'
import { openApp, screen, waitFor, within } from '../utils/render'
import { server } from '../utils/server'

const rect = { left: 0, top: 0, width: 500, height: 707, right: 500, bottom: 707, x: 0, y: 0, toJSON: () => ({}) } as DOMRect
beforeEach(() => {
  vi.spyOn(HTMLImageElement.prototype, 'naturalWidth', 'get').mockReturnValue(1000)
  vi.spyOn(HTMLImageElement.prototype, 'naturalHeight', 'get').mockReturnValue(1414)
  vi.spyOn(SVGSVGElement.prototype, 'getBoundingClientRect').mockReturnValue(rect)
})
afterEach(() => vi.restoreAllMocks())

/** Once the marks are read (the Mark issues toggle is up), the scan "loads", so Compare knows its size and draws the marks' layer. */
async function loaded(alt: string) {
  await screen.findByRole('button', { name: 'Mark issues' })
  fireEvent.load(screen.getByRole('img', { name: alt }))
}

function drag(target: Element, points: [number, number][]) {
  const [first, ...rest] = points
  fireEvent.pointerDown(target, { pointerId: 1, button: 0, clientX: first[0], clientY: first[1] })
  for (const [x, y] of rest) fireEvent.pointerMove(target, { pointerId: 1, clientX: x, clientY: y })
  const last = points[points.length - 1]
  fireEvent.pointerUp(target, { pointerId: 1, clientX: last[0], clientY: last[1] })
}

describe('Marking issues on the Compare screen', () => {
  it('draws a mark with the marker, asks what is wrong, and keeps the mark and its note with the page', async () => {
    const { user } = openApp('/books/1/compare')
    await loaded('Page 7 as scanned')
    const layer = await screen.findByRole('group', { name: 'Marks on Page 7' })
    // Off by default: the picture keeps its pan and zoom.
    expect(layer).toHaveClass('pointer-events-none')
    await user.click(screen.getByRole('button', { name: 'Mark issues' }))
    expect(screen.getByRole('button', { name: 'Mark issues' })).toHaveAttribute('aria-pressed', 'true')
    drag(screen.getByRole('group', { name: 'Marks on Page 7' }), [[50, 100], [200, 100]])

    const note = await screen.findByRole('textbox', { name: 'What is wrong here?' })
    await user.type(note, 'The last line is missing')
    await user.click(screen.getByRole('button', { name: 'Done' }))
    const list = screen.getByRole('list', { name: 'Marks on Page 7' })
    expect(within(list).getByText('The last line is missing')).toBeInTheDocument()

    await waitFor(() => expect(mock.feedback['page-107']?.strokes[0]?.note).toBe('The last line is missing'), { timeout: 4000 })
    const kept = mock.feedback['page-107']
    expect(kept.width).toBe(1000)
    expect(kept.height).toBe(1414)
    // 50 px across a 500 px picture 1000 wide: x 100
    expect(kept.strokes[0].points[0][0]).toBeCloseTo(100)
    expect(kept.strokes[0].brush).toMatchObject({ kind: 'marker', opacity: 0.45, width: 24 })
    await waitFor(() => expect(document.querySelector('[data-status]')).toHaveAttribute('data-status', 'saved'))
  })

  it('undoes the note, then the mark, with Undo and with U', async () => {
    const { user } = openApp('/books/1/compare')
    await loaded('Page 7 as scanned')
    await user.keyboard('m')
    drag(await screen.findByRole('group', { name: 'Marks on Page 7' }), [[50, 100], [200, 100]])
    await user.type(await screen.findByRole('textbox', { name: 'What is wrong here?' }), 'Smudge')
    await user.click(screen.getByRole('button', { name: 'Done' }))
    await user.click(screen.getByRole('button', { name: 'Undo note' }))
    expect(within(screen.getByRole('list', { name: 'Marks on Page 7' })).getByText('No note')).toBeInTheDocument()
    await user.keyboard('u')
    expect(screen.queryByRole('list', { name: 'Marks on Page 7' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Nothing to undo' })).toBeDisabled()
  })

  it('lists marks already made, to add a note or delete one', async () => {
    server.use(pageMarked)
    const { user } = openApp('/books/1/compare')
    await loaded('Page 7 as scanned')
    const list = await screen.findByRole('list', { name: 'Marks on Page 7' })
    expect(within(list).getByText('This line is set in the wrong face')).toBeInTheDocument()
    await user.click(within(list).getByRole('button', { name: 'Add a note to mark 2' }))
    await user.type(await screen.findByRole('textbox', { name: 'What is wrong here?' }), 'A stain')
    await user.click(screen.getByRole('button', { name: 'Done' }))
    expect(within(list).getByText('A stain')).toBeInTheDocument()
    await user.click(within(list).getByRole('button', { name: 'Delete mark 1' }))
    expect(within(list).queryByText('This line is set in the wrong face')).not.toBeInTheDocument()
    await waitFor(() => expect(mock.feedback['page-107']?.strokes.map(s => s.note)).toEqual(['A stain']), { timeout: 4000 })
  })

  it('keeps a saved mark on stepping to the next page and back while the first read is still fresh', async () => {
    const { user } = openApp('/books/1/compare')
    await loaded('Page 7 as scanned')
    await user.keyboard('m')
    drag(await screen.findByRole('group', { name: 'Marks on Page 7' }), [[50, 100], [200, 100]])
    await user.type(await screen.findByRole('textbox', { name: 'What is wrong here?' }), 'Kept')
    await user.click(screen.getByRole('button', { name: 'Done' }))
    await waitFor(() => expect(document.querySelector('[data-status]')).toHaveAttribute('data-status', 'saved'), { timeout: 4000 })
    await user.keyboard('n')
    await waitFor(() => expect(screen.queryByRole('img', { name: 'Page 7 as scanned' })).not.toBeInTheDocument())
    await user.keyboard('p')
    await loaded('Page 7 as scanned')
    expect(within(await screen.findByRole('list', { name: 'Marks on Page 7' })).getByText('Kept')).toBeInTheDocument()
  })

  it('marks one page at a time: a spread is compared but not marked', async () => {
    openApp('/books/1/compare?show=all&layout=spread&page=116')
    expect(await screen.findByText('Marks are made on one page at a time: choose Page to mark this one.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Mark issues' })).not.toBeInTheDocument()
  })

  it('says when the marks could not be read, and still compares the pages', async () => {
    server.use(...feedbackError)
    openApp('/books/1/compare')
    expect(await screen.findByText(/Could not load the marks on Page 7/)).toBeInTheDocument()
    expect(screen.getByRole('img', { name: 'Page 7 as scanned' })).toBeInTheDocument()
  })

  it('says when a mark could not be saved, and keeps it', async () => {
    server.use(...feedbackSaveFails)
    const { user } = openApp('/books/1/compare')
    await loaded('Page 7 as scanned')
    await user.click(screen.getByRole('button', { name: 'Mark issues' }))
    drag(await screen.findByRole('group', { name: 'Marks on Page 7' }), [[50, 100], [200, 100]])
    await user.click(await screen.findByRole('button', { name: 'Done' }))
    const retry = await screen.findByRole('button', { name: 'Try again' }, { timeout: 4000 })
    expect(screen.getByText(/^Not saved/, { selector: '.truncate' })).toBeInTheDocument()
    expect(screen.getByRole('list', { name: 'Marks on Page 7' })).toBeInTheDocument()
    server.resetHandlers()
    await user.click(retry)
    await waitFor(() => expect(mock.feedback['page-107']?.strokes).toHaveLength(1))
  })
})

describe('Marking issues on the Pictures screen', () => {
  it('keeps marks with the picture', async () => {
    const { user } = openApp('/books/1/pictures?picture=43')
    await loaded('Page 43 as cut from the scan')
    await user.click(screen.getByRole('button', { name: 'Mark issues' }))
    drag((await screen.findAllByRole('group', { name: /^Marks on Page 43/ }))[0], [[10, 10], [60, 60]])
    await user.click(await screen.findByRole('button', { name: 'Done' }))
    await waitFor(() => expect(Object.keys(mock.feedback).filter(k => k.startsWith('figure-'))).toHaveLength(1), { timeout: 4000 })
  })

  it('shows the marks already made on a picture', async () => {
    server.use(pictureMarked)
    openApp('/books/1/pictures?picture=43')
    await loaded('Page 43 as cut from the scan')
    expect(await screen.findByRole('list', { name: /^Marks on Page 43/ })).toBeInTheDocument()
  })
})
