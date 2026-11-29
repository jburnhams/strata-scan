// The one question: "What kind is each picture in the book, and does each line-art picture's drawing match it?"
// (Jonathan, 2026-11-28: "a new page showing just images for a book and their detected type and where vector then compare them to
// vectorised version, with same way as whole book page comparisons done".) The finding is how many pictures are line art, how many have
// been redrawn, and how many are to look at; the list under it opens on those.
//
// Each picture's kind and drawing come from the server (pictures.py): strata-models' image-kind role says what kind it is and whether it is
// line art; its vectorise role redraws line art as an SVG, drawn back at the picture's size so every Compare view lines up, as the Compare
// screen lays a finished page over its scan. Nothing is asked until "Find kinds and redraw" runs the book's `pictures` stage.
//
// Everything a person would link to is in the URL: the picture (`picture`, its id), which pictures (`show`) and the view (`mode`). N and P
// step through the pictures listed, beside Compare's own keys, in one legend.
import { useParams } from 'react-router'
import {
  AsyncButton,
  DataTable,
  DataView,
  EmptyState,
  IconButton,
  JobStatus,
  PageHeader,
  RowAction,
  Skeleton,
  Status,
  TextLink,
  ToggleGroup,
  Toolbar,
  ToolbarSeparator,
  format,
  useAsyncAction,
  useJob,
  useLoad,
  useSearchParam,
  type CompareMode,
} from 'strata-react'
import { useQueryClient } from '@tanstack/react-query'
import { ChevronLeft, ChevronRight } from 'lucide-react'
import { MarkedCompare } from './Marking'
import { api, describeBook, keys, pageName, paths, stageWord, withBase, type PictureMatch } from '../api'

const MODES: CompareMode[] = ['side', 'stack', 'swipe', 'fade', 'blink', 'difference', 'match']
const isMode = (v: string): v is CompareMode => (MODES as string[]).includes(v)
type Show = 'look' | 'line' | 'all'
const isShow = (v: string): v is Show => v === 'look' || v === 'line' || v === 'all'

/** A picture's name: its page, and its caption when it has one. */
export const pictureName = (r: PictureMatch) => `${pageName({ position: r.position, label: r.label })}${r.caption ? `, ${r.caption}` : ''}`

/** The kind in words, as a person says it: "wood engraving". */
export const kindWord = (kind: string) => kind.replace(/-/g, ' ')

/** The finding: how many pictures are line art, how many of those are redrawn, and how many are to look at (and why the first). */
export function describePictures(rows: PictureMatch[]): string {
  if (!rows.length) return 'No pictures yet: the book has to be read first, which cuts them out of its pages.'
  const known = rows.filter(r => r.kind)
  if (!known.length) return `${format.count(rows.length, 'picture')}, not looked at yet: find their kinds to see which are line art and redraw those.`
  const typed = known.filter(r => r.typed)
  const line = known.filter(r => r.kind?.line_art && !isText(r))
  const drawn = line.filter(r => r.vector)
  const look = rows.filter(r => r.look)
  const unknown = rows.length - known.length
  const left = unknown ? ` ${format.count(unknown, 'picture')} not looked at yet.` : ''
  const first = look.length ? ` ${format.count(look.length, 'picture')} to look at: ${pictureName(look[0])}, ${look[0].why[0]}.` : ''
  const set = typed.length ? `, ${typed.length} set in type` : ''
  return `${format.count(known.length, 'picture')}: ${format.count(line.length, 'is line art', 'are line art')}, ${drawn.length} redrawn${set}.${first}${left}`
}

export function PicturesScreen() {
  const id = Number(useParams().bookId)
  const queryClient = useQueryClient()
  // the book's stage, polled while the pictures stage runs; when it ends the list is read again
  const job = useJob({ queryKey: keys.book(id), queryFn: () => api.book(id), isRunning: b => b.stage !== 'idle', invalidates: [keys.pictures(id)] })
  const pictures = useLoad({ queryKey: keys.pictures(id), queryFn: () => api.pictures(id) })
  const book = job.status === 'ready' ? job.data : undefined
  const rows = pictures.status === 'ready' ? pictures.data : undefined
  const run = useAsyncAction(async () => {
    await api.run(id, ['pictures'])
    void queryClient.invalidateQueries({ queryKey: keys.book(id) })
    job.poll()
  })
  return (
    <>
      <PageHeader
        title={book ? `Pictures in ${book.title}` : 'Pictures'}
        scope="Each picture cut from the book, what kind it is, and the line art against its SVG drawing"
        finding={rows ? { text: describePictures(rows) } : undefined}
        actions={
          <span className="grid gap-1">
            <AsyncButton
              disabled={job.running || run.phase === 'pending' || !rows?.length}
              phase={run.phase}
              error={run.error}
              onClick={() => void run.run()}
              labels={{ idle: 'Find kinds and redraw', pending: 'Starting…', done: 'Started' }}
            />
            {run.phase === 'error' && <span className="type-caption text-danger">{run.error}</span>}
          </span>
        }
      />
      {book && (book.stage !== 'idle' || book.error) && (
        <JobStatus
          label={`Work on ${book.title}`}
          running={book.stage !== 'idle'}
          words={{ running: stageWord[book.stage], finished: 'Done', failed: 'Stopped' }}
          summary={describeBook(book)}
          current={book.total ? book.done : undefined}
          total={book.total || undefined}
          failed={Boolean(book.error)}
        />
      )}
      <DataView
        state={pictures}
        isEmpty={rs => rs.length === 0}
        skeleton={<Skeleton className="aspect-[4/3] w-full max-w-3xl" />}
        empty={<EmptyState title="No pictures yet">Pictures are cut out of the pages when the book is read; once they are, each can be looked at and redrawn here.</EmptyState>}
      >
        {rs => <Looking rows={rs} />}
      </DataView>
    </>
  )
}

function Looking({ rows }: { rows: PictureMatch[] }) {
  const anyLook = rows.some(r => r.look)
  const anyLine = rows.some(r => r.kind?.line_art && !isText(r))
  const [show] = useSearchParam<Show>('show', { default: anyLook ? 'look' : 'all', parse: isShow })
  const [mode, setMode] = useSearchParam<CompareMode>('mode', { default: 'side', parse: isMode })
  const [pictureParam, setPicture] = useSearchParam<string>('picture', { default: '' })

  const listed = show === 'look' ? rows.filter(r => r.look) : show === 'line' ? rows.filter(r => r.kind?.line_art && !isText(r)) : rows
  const at = Math.max(0, listed.findIndex(r => String(r.figure_id) === pictureParam))
  const r = listed[at] as PictureMatch | undefined
  // only called while a picture is shown, so `listed` has one; the buttons and keys are off at either end
  const go = (i: number) => setPicture(String(listed[Math.min(Math.max(i, 0), listed.length - 1)].figure_id))
  const showOptions = [
    ...(anyLook ? [{ value: 'look', label: 'To look at' }] : []),
    ...(anyLine ? [{ value: 'line', label: 'Line art' }] : []),
    { value: 'all', label: 'All pictures' },
  ]

  return (
    <div className="grid gap-4">
      <Toolbar label="Pictures to compare" className="flex-wrap items-center gap-2">
        <ToggleGroup label="Pictures" param="show" options={showOptions} size="sm" />
        <ToolbarSeparator />
        <IconButton label="Previous" icon={ChevronLeft} size="sm" variant="ghost" disabled={at <= 0} onPress={() => go(at - 1)} />
        <span role="status" className="type-body-sm tabular-nums text-muted-foreground">
          {r ? `${pictureName(r)}: ${at + 1} of ${listed.length}` : ''}
        </span>
        <IconButton label="Next" icon={ChevronRight} size="sm" variant="ghost" disabled={at >= listed.length - 1} onPress={() => go(at + 1)} />
      </Toolbar>

      {r ? (
        <>
          <MarkedCompare
            key={r.figure_id}
            subject="figure"
            id={r.figure_id}
            what={pictureName(r)}
            label={`${pictureName(r)}, picture and drawing`}
            blind={false}
            missing={notDrawn(r)}
            mode={mode}
            onModeChange={setMode}
            modes={MODES}
            maxHeight="fit"
            reserve={24}
            cannotCompare="Could not read the picture or its drawing to compare them."
            extraShortcuts={[
              { keys: ['p'], label: 'Previous picture', run: () => go(at - 1), disabled: at <= 0 },
              { keys: ['n'], label: 'Next picture', run: () => go(at + 1), disabled: at >= listed.length - 1 },
            ]}
            a={{ id: 'picture', label: 'Picture', media: { kind: 'image', src: withBase(paths.figureImage(r.figure_id)), alt: `${pictureName(r)} as cut from the scan` } }}
            b={{ id: 'drawing', label: 'Drawing', media: { kind: 'image', src: withBase(paths.figureVector(r.figure_id)), alt: `${pictureName(r)} redrawn as an SVG` } }}
          />
          <p aria-label="What was found" className="flex flex-wrap items-baseline gap-2 type-body-sm">
            <Verdict r={r} />
            <TextLink to={`/pages/${r.page_id}`}>{pictureName(r)}</TextLink>
            <span className="text-muted-foreground">{explain(r)}</span>
            {r.vector && <TextLink href={withBase(paths.figureSvg(r.figure_id))}>Open the SVG</TextLink>}
          </p>
        </>
      ) : (
        <EmptyState title="No picture to look at">Every line-art picture's drawing matches it. Choose “All pictures” to look through them anyway.</EmptyState>
      )}

      {listed.length > 0 && (
        <DataTable
          caption={show === 'look' ? 'Pictures to look at' : show === 'line' ? 'Line-art pictures' : 'Every picture in the book'}
          rows={listed}
          rowKey={x => String(x.figure_id)}
          columns={[
            { key: 'picture', header: 'Picture', value: x => x.position, cell: x => pictureName(x) },
            // to look at first, then redrawn, then kept as pictures, then not looked at
            { key: 'state', header: 'State', value: x => (x.look ? 0 : x.vector || x.typed ? 1 : x.kind ? 2 : 3), cell: x => <Verdict r={x} /> },
            { key: 'kind', header: 'Kind', value: x => x.kind?.kind ?? '', cell: x => (x.kind ? kindWord(x.kind.kind) : 'Not looked at') },
            { key: 'group', header: 'Group', value: x => x.kind?.group ?? '', hideBelow: 'sm' },
            { key: 'size', header: 'SVG', numeric: true, value: x => x.vector?.bytes ?? null, cell: svgSize, hideBelow: 'md' },
            { key: 'ink', header: 'Ink agrees', numeric: true, value: inkOf, cell: x => format.share(inkOf(x)) },
            { key: 'why', header: 'Found', truncate: true, cell: x => x.why.join('; ') || 'Nothing', hideBelow: 'md' },
            { key: 'open', header: 'Compare', hideHeader: true, cell: x => <RowAction label="Compare" subject={pictureName(x)} onPress={() => setPicture(String(x.figure_id))} /> },
          ]}
        />
      )}
    </div>
  )
}

/** The drawing's size, or a dash with no drawing. */
export const svgSize = (r: PictureMatch) => (r.vector ? format.bytes(r.vector.bytes) : '–')

/** How well the drawing's ink agrees with the picture's, or null with no drawing. */
const inkOf = (r: PictureMatch) => r.vector?.match?.ink ?? null

/** What the Drawing side says when there is no drawing to show. */
export function notDrawn(r: PictureMatch): string {
  if (!r.kind) return 'Not looked at yet'
  if (r.typed) return 'Not redrawn: type is set with its page'
  if (isText(r)) return 'Not redrawn: type printed at an angle is kept as a picture'
  if (!r.kind.line_art) return `Not redrawn: ${kindWord(r.kind.kind)} is kept as a picture`
  return 'Not redrawn yet'
}

/** Whether image-kind called the picture type (`text`): set with its page, or kept as a picture when printed at an angle, never redrawn. */
export const isText = (r: PictureMatch) => r.kind?.kind === 'text'

/** A model's reason as a sentence of its own: a capital first, a full stop last. */
export const sentence = (s: string) => `${s[0].toUpperCase()}${s.slice(1)}${/[.!?]$/.test(s) ? '' : '.'}`

/** The picture's state in a word. */
function Verdict({ r }: { r: PictureMatch }) {
  if (!r.kind) return <Status tone="neutral">Not looked at</Status>
  if (r.look) return <Status tone="warning">Look</Status>
  if (r.typed) return <Status tone="success">Set in type</Status>
  if (r.vector) return <Status tone="success">Redrawn</Status>
  return <Status tone="neutral">Picture</Status>
}

/** What is known of one picture, as a sentence: its kind and group, then its drawing's size and agreement, then what else was found. */
export function explain(r: PictureMatch): string {
  if (!r.kind) return 'Its kind has not been asked yet.'
  const kind = `${kindWord(r.kind.kind)[0].toUpperCase()}${kindWord(r.kind.kind).slice(1)} (${r.kind.group}${r.kind.colour ? ', in colour' : ''}).`
  const why = r.kind.why ? ` ${sentence(r.kind.why)}` : ''
  if (r.typed) {
    const skew = r.kind.angle ? ` It leans ${Math.abs(r.kind.angle).toFixed(1)}° against the page: the scan's skew, set level.` : ''
    return `${kind}${why} Type: set in type with its page, not redrawn.${skew}`
  }
  if (isText(r)) return `${kind}${why} Type printed at ${Math.abs(Math.round(r.kind.angle ?? 0))}° to the page: kept as a picture until type can be set at an angle.`
  if (!r.kind.line_art) return `${kind}${why} Not line art, so kept as a picture.`
  if (!r.vector) return `${kind}${why} Line art, not redrawn yet.`
  const m = r.vector.match
  const drawing = ` Redrawn by ${r.vector.engine ?? 'the vectorise role'} as ${format.bytes(r.vector.bytes)} of SVG${m ? `; its ink agrees ${format.share(m.ink)}` : ''}.`
  const faults = r.why.filter(w => !w.startsWith("the drawing's ink agrees"))
  return `${kind}${why}${drawing}${faults.length ? ` ${faults.map(w => w[0].toUpperCase() + w.slice(1)).join('. ')}.` : ''}`
}
