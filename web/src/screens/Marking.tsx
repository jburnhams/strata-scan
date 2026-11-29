// Feedback on a compared page or picture (Jonathan, 2026-11-29: "allow a user to give feedback by highlighting areas with issues ... limit
// the graphic tool to preset semitransparent thick marker in bright strong colour only with undo button, when a marker is made then open
// annotate text box for it so user can optionally enter text explaining the issue with the highlighted bit").
//
// strata-react has the whole drawing kit (DrawingToolbar: pens, brushes, nibs, select, resize, erase); this screen offers one tool on
// purpose, the feedback marker, so a mark means "this part is wrong" and nothing else. Marks are vectors in the picture's own pixels
// (the drawing's size is the picture's, learned by Compare), drawn over both pictures in every view, and kept per page or per picture
// (feedback.py) a second and a half after the last change, with the sign of where the save stands. Under the pictures each mark is listed
// with its note, to write one later, open it again or remove the mark: the keyboard's way to every mark, as the picture is the pointer's.
//
// "Mark issues" is a toggle, off by default: with it off the pictures pan and zoom as before; on, a drag draws. M toggles it and U undoes,
// in Compare's one legend. Undo is the drawing's own history (each mark, each note, each removal is a step), as a removal inside a
// document is a step there and not an UndoBar message.
import * as React from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Highlighter, Trash2, Undo2 } from 'lucide-react'
import {
  Button,
  Compare,
  DataView,
  IconButton,
  SaveStatus,
  Toggle,
  Toolbar,
  ToolbarSeparator,
  DrawingLayer,
  emptyDrawing,
  feedbackMarker,
  useAutoSave,
  useDrawing,
  useLeaveGuard,
  useLoad,
  type CompareProps,
  type Drawing,
} from 'strata-react'
import { api, keys, type FeedbackSubject } from '../api'

/** A page's or picture's Compare with marks to draw on it: `subject` and `id` name what the marks are kept with. */
export type MarkingProps = Omit<CompareProps, 'markup' | 'footer'> & {
  subject: FeedbackSubject
  id: number
  /** What the marks are on, for their names: "page 4". */
  what: string
  /** Marking is offered: false shows the pictures only (a spread, which is two pages' marks in one picture). */
  enabled?: boolean
  /** Why marking is not offered, shown under the pictures when it is not. */
  disabledReason?: string
}

export function MarkedCompare({ subject, id, what, enabled = true, disabledReason, ...props }: MarkingProps) {
  const marks = useLoad({ queryKey: keys.feedback(subject, id), queryFn: () => api.feedback(subject, id), enabled })
  if (!enabled) return <Compare {...props} footer={<p className="type-caption text-muted-foreground">{disabledReason}</p>} />
  return (
    <DataView
      state={marks}
      isEmpty={() => false}
      empty={null}
      // The pictures while the marks load: they need not wait for them, and the marks join them in a moment.
      skeleton={<Compare {...props} />}
      error={() => <Compare {...props} footer={<p role="alert" className="type-body-sm text-danger">Could not load the marks on {what}, so none can be made here now. Reload to try again.</p>}/>}
    >
      {m => <Marking key={`${subject}-${id}`} subject={subject} id={id} what={what} initial={m.drawing} {...props} />}
    </DataView>
  )
}

const sameMarks = (a: Drawing, b: Drawing) => JSON.stringify(a.strokes) === JSON.stringify(b.strokes)

function Marking({ subject, id, initial, what, extraShortcuts = [], ...props }: Omit<MarkingProps, 'enabled' | 'disabledReason'> & { initial: Drawing | null }) {
  // A drawing not made yet is sized by the picture once Compare knows it (DrawingLayer's `size`).
  const state = useDrawing({ initial: () => initial ?? emptyDrawing(1, 1) })
  const [marking, setMarking] = React.useState(false)
  const [note, setNote] = React.useState<string | null>(null)
  const queryClient = useQueryClient()
  // The saved document goes into the cache: coming back to this page or picture while its read is still fresh would otherwise start from
  // the marks as first read, and the next save (the whole document) would drop the ones made since (Codex review of #30).
  const save = useAutoSave({
    value: state.drawing,
    equals: sameMarks,
    save: async d => {
      queryClient.setQueryData(keys.feedback(subject, id), await api.saveFeedback(subject, id, d))
    },
  })
  useLeaveGuard(save.state.status !== 'saved')
  const { history } = state
  const brush = feedbackMarker(state.drawing.width / 1000)
  const strokes = state.drawing.strokes
  const undoLabel = history.undoLabel ? `Undo ${history.undoLabel}` : 'Nothing to undo'

  return (
    <Compare
      {...props}
      extraShortcuts={[
        ...extraShortcuts,
        { keys: ['m'], label: marking ? 'Stop marking' : 'Mark issues', run: () => setMarking(v => !v) },
        { keys: ['u'], label: undoLabel, run: history.undo, disabled: !history.canUndo },
      ]}
      markup={({ size, primary }) => (
        <DrawingLayer
          state={state}
          tool={marking ? 'draw' : 'none'}
          brush={brush}
          size={size}
          label={primary ? `Marks on ${what}` : `Marks on ${what}, again`}
          onDrawn={primary ? s => setNote(s.id) : undefined}
          noteFor={primary ? note : null}
          onNoteClose={() => setNote(null)}
          noteWords={{ label: 'What is wrong here?', hint: 'Optional', remove: 'Delete mark' }}
        />
      )}
      footer={
        <div className="grid gap-2">
          <Toolbar label="Marks" className="flex-wrap items-center gap-2">
            <Toggle size="sm" icon={Highlighter} label="Mark issues" pressed={marking} onChange={setMarking} />
            <IconButton size="sm" variant="ghost" icon={Undo2} label={undoLabel} disabled={!history.canUndo} onPress={history.undo} />
            <ToolbarSeparator />
            <SaveStatus state={save.state} onRetry={() => void save.saveNow()} />
          </Toolbar>
          {strokes.length > 0 && (
            <ol aria-label={`Marks on ${what}`} className="grid gap-1">
              {strokes.map((s, i) => (
                <li key={s.id} className="flex flex-wrap items-baseline gap-2 type-body-sm">
                  <span className="font-medium tabular-nums">Mark {i + 1}</span>
                  <span className={s.note ? '' : 'text-muted-foreground'}>{s.note || 'No note'}</span>
                  <Button size="sm" variant="ghost" onPress={() => setNote(s.id)}>
                    {s.note ? `Edit note on mark ${i + 1}` : `Add a note to mark ${i + 1}`}
                  </Button>
                  <IconButton size="sm" variant="ghost" icon={Trash2} label={`Delete mark ${i + 1}`} onPress={() => state.remove(s.id)} />
                </li>
              ))}
            </ol>
          )}
        </div>
      }
    />
  )
}
