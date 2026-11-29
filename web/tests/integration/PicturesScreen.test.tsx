import { http, HttpResponse } from 'msw'
import { describe, expect, it } from 'vitest'
import { ward } from '../../src/mocks/fixtures'
import { picturesAllGood, picturesError, picturesNotAsked, runFails } from '../../src/mocks/handlers'
import { mock } from '../../src/mocks/handlers'
import { openApp, screen, waitFor, within } from '../utils/render'
import { server } from '../utils/server'

describe('Pictures', () => {
  it('opens on the pictures to look at, the first against its drawing', async () => {
    const { user } = openApp('/books/1/pictures')
    expect(await screen.findByText(/^6\spictures: 2\sare line art, 2 redrawn, 1 set in type\. 2\spictures to look at: Page 3, type printed at 14°/)).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Pictures in Punch and Judy, with instructions how to manage the little wooden actors' })).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'To look at' })).toBeChecked()
    expect(screen.getByRole('img', { name: 'Page 3 as cut from the scan' })).toHaveAttribute('src', '/api/figures/3/image')
    expect(within(screen.getByLabelText('What was found')).getByText(/^Text \(other\)\. A title set on a slant\. Type printed at 14° to the page/)).toBeInTheDocument()
    expect(within(screen.getByLabelText('What was found')).queryByRole('link', { name: 'Open the SVG' })).not.toBeInTheDocument()
    const grid = screen.getByRole('grid', { name: 'Pictures to look at' })
    expect(within(grid).getAllByRole('row')).toHaveLength(3)
    await user.click(screen.getByRole('button', { name: 'Next' }))
    expect(await screen.findByRole('img', { name: 'Page 43 redrawn as an SVG' })).toHaveAttribute('src', '/api/figures/43/vector')
    const found = screen.getByLabelText('What was found')
    expect(within(found).getByText(/^Wood engraving \(illustration\)\. Redrawn by potrace-tones as .* of SVG; its ink agrees 61%\.$/)).toBeInTheDocument()
    expect(within(found).getByRole('link', { name: 'Open the SVG' })).toHaveAttribute('href', '/api/figures/43/vector.svg')
  })

  it('lists the line art or every picture, steps through them and keeps the picture in the URL', async () => {
    const { user, router } = openApp('/books/1/pictures?show=line')
    expect(await screen.findByRole('img', { name: 'Page 43 as cut from the scan' })).toBeInTheDocument()
    expect(screen.getByRole('grid', { name: 'Line-art pictures' })).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Next' }))
    expect(await screen.findByRole('img', { name: 'Page 44 as cut from the scan' })).toBeInTheDocument()
    expect(router.state.location.search).toContain('picture=44')
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled()
    await user.keyboard('p')
    expect(await screen.findByRole('img', { name: 'Page 43 as cut from the scan' })).toBeInTheDocument()
    await user.keyboard('n')
    expect(await screen.findByRole('img', { name: 'Page 44 as cut from the scan' })).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Previous' }))
    expect(await screen.findByRole('img', { name: 'Page 43 as cut from the scan' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Previous' })).toBeDisabled()
    await user.click(screen.getByRole('radio', { name: 'All pictures' }))
    const all = screen.getByRole('grid', { name: 'Every picture in the book' })
    expect(within(all).getAllByText('Set in type')).toHaveLength(1)
    await user.click(within(all).getByRole('button', { name: 'Compare Page 9' }))
    expect(await screen.findByText('Halftone (photo). A photograph printed through a dot screen. Not line art, so kept as a picture.')).toBeInTheDocument()
    await user.click(screen.getByRole('radio', { name: 'Above and below' }))
    expect(router.state.location.search).toContain('mode=stack')
  })

  it('says a picture not looked at yet, by name and caption', async () => {
    openApp('/books/1/pictures?show=all&picture=50')
    expect(await screen.findByText('Its kind has not been asked yet.')).toBeInTheDocument()
    expect(screen.getByRole('img', { name: 'Page 22, 12, Punch and the Constable as cut from the scan' })).toBeInTheDocument()
  })

  it('finds the kinds and redraws when asked', async () => {
    server.use(picturesNotAsked)
    const { user } = openApp('/books/1/pictures')
    expect(await screen.findByText(/^7\spictures, not looked at yet: find their kinds/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Find kinds and redraw' }))
    expect(await screen.findByRole('button', { name: 'Started' })).toBeInTheDocument()
    await waitFor(() => expect(mock.books.find(b => b.id === 1)?.stage).toBe('idle'))
  })

  it('says when finding the kinds could not start', async () => {
    server.use(runFails)
    const { user } = openApp('/books/1/pictures')
    await user.click(await screen.findByRole('button', { name: 'Find kinds and redraw' }))
    expect((await screen.findAllByText(/Service Unavailable|503/i)).length).toBeGreaterThan(0)
  })

  it('shows the stage at work, picture by picture', async () => {
    server.use(http.get('*/api/books/:id', () => HttpResponse.json({ ...ward, stage: 'pictures', done: 2, total: 6 })))
    openApp('/books/1/pictures')
    expect(await screen.findByText('Redrawing picture 2 of 6.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Find kinds and redraw' })).toBeDisabled()
  })

  it('says why the stage stopped', async () => {
    server.use(http.get('*/api/books/:id', () => HttpResponse.json({ ...ward, stage: 'idle', done: 0, total: 0, error: '1 of 5 pictures could not be done: no such image' })))
    openApp('/books/1/pictures')
    expect(await screen.findByText('Stopped: 1 of 5 pictures could not be done: no such image.')).toBeInTheDocument()
  })

  it('says when every drawing matches its picture', async () => {
    server.use(picturesAllGood)
    openApp('/books/1/pictures?show=look')
    expect(await screen.findByText('No picture to look at')).toBeInTheDocument()
  })

  it('says when the pictures could not be read, and when a book has none', async () => {
    server.use(picturesError)
    openApp('/books/1/pictures')
    expect(await screen.findByRole('alert')).toBeInTheDocument()
  })

  it('says a book with no pictures has none yet', async () => {
    openApp('/books/2/pictures')
    expect(await screen.findByText('No pictures yet')).toBeInTheDocument()
  })

  it('is reached from the book', async () => {
    const { user, router } = openApp('/books/1')
    await user.click(await screen.findByRole('link', { name: 'Pictures and drawings' }))
    expect(router.state.location.pathname).toBe('/books/1/pictures')
  })
})
