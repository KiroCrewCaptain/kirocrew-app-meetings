/** TaskReviewView: keeps the meeting open until every item is decided; files, archives and restores through the callbacks; links only absolute http(s) refs. */
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { Task } from '../src/api'
import TaskReviewView from '../src/TaskReviewView'

function task(overrides: Partial<Task> & { id: string; description: string }): Task {
  return {
    assignee: null,
    priority: 'normal',
    review_status: 'pending',
    filed_ref: null,
    ...overrides,
  } as unknown as Task
}

let handlers: Record<"onBack"|"onClose"|"onFile"|"onArchive"|"onUnarchive", ReturnType<typeof vi.fn>>

function renderView(tasks: Task[], filing: string | null = null, filingIds?: string[]) {
  render(
    <TaskReviewView
      tasks={tasks}
      transcript={[]}
      partialTranscript=""
      transcriptFull={false}
      provider="Jira"
      filing={filing}
      filingIds={filingIds}
      closing={false}
      closeError={null}
      leaving={false}
      onBack={handlers.onBack}
      onClose={handlers.onClose}
      onFile={handlers.onFile}
      onArchive={handlers.onArchive}
      onUnarchive={handlers.onUnarchive}
    />,
  )
}

beforeEach(() => {
  handlers = {
    onBack: vi.fn(),
    onClose: vi.fn(),
    onFile: vi.fn(),
    onArchive: vi.fn(),
    onUnarchive: vi.fn(),
  }
})

describe('TaskReviewView', () => {
  it('keeps the meeting open and counts the pending items while any are undecided', () => {
    renderView([
      task({ id: 't1', description: 'Send the rollout notes' }),
      task({ id: 't2', description: 'Book the review room' }),
    ])
    expect(screen.getByText('2 left to review')).toBeInTheDocument()
    const closeButton = screen.getByRole('button', { name: 'Close the meeting' })
    expect(closeButton).toBeDisabled()
    fireEvent.click(closeButton)
    expect(handlers.onClose).not.toHaveBeenCalled()
  })

  it('lets the meeting close once nothing is pending', () => {
    renderView([task({ id: 't1', description: 'Done already', review_status: 'pushed' })])
    expect(screen.getByText('All reviewed')).toBeInTheDocument()
    const closeButton = screen.getByRole('button', { name: 'Close the meeting' })
    expect(closeButton).toBeEnabled()
    fireEvent.click(closeButton)
    expect(handlers.onClose).toHaveBeenCalledTimes(1)
  })

  it('sends each pending item to archive from its row, and archives all of them at once', () => {
    renderView([
      task({ id: 't1', description: 'First item' }),
      task({ id: 't2', description: 'Second item' }),
    ])
    const rows = screen.getByText('First item').closest('div.flex') as HTMLElement
    fireEvent.click(within(rows).getByRole('button', { name: 'Archive' }))
    expect(handlers.onArchive).toHaveBeenCalledWith('t1')

    fireEvent.click(screen.getByRole('button', { name: 'Archive the rest' }))
    expect(handlers.onArchive).toHaveBeenCalledWith('t2')
    expect(handlers.onArchive).toHaveBeenCalledTimes(3)
  })

  it('files a pending item through the provider callback', () => {
    renderView([task({ id: 't1', description: 'File this one' })])
    fireEvent.click(screen.getByRole('button', { name: 'File' }))
    expect(handlers.onFile).toHaveBeenCalledWith('t1')
  })

  it('holds the row actions and shows Filing while that item is being filed', () => {
    renderView([task({ id: 't1', description: 'In flight' })], 't1')
    expect(screen.getByText('Filing…')).toBeInTheDocument()
    for (const name of ['File', 'Archive']) {
      const button = screen.getByRole('button', { name })
      expect(button).toHaveAttribute('aria-disabled', 'true')
      fireEvent.click(button)
    }
    expect(handlers.onFile).not.toHaveBeenCalled()
    expect(handlers.onArchive).not.toHaveBeenCalled()
  })

  it('leaves the item being filed out of Archive the rest', () => {
    renderView(
      [
        task({ id: 't1', description: 'In flight' }),
        task({ id: 't2', description: 'Still pending' }),
      ],
      't1',
    )
    expect(screen.getByText('Items being filed are skipped')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Archive the other 1' }))
    expect(handlers.onArchive).toHaveBeenCalledTimes(1)
    expect(handlers.onArchive).toHaveBeenCalledWith('t2')
  })

  it('disables Archive the rest when the only pending item is being filed', () => {
    renderView([task({ id: 't1', description: 'In flight' })], 't1')
    const archiveRest = screen.getByRole('button', { name: 'Archive the rest' })
    expect(archiveRest).toBeDisabled()
    expect(archiveRest).toHaveAccessibleDescription('Items being filed are skipped')
    fireEvent.click(archiveRest)
    expect(handlers.onArchive).not.toHaveBeenCalled()
  })

  it('keeps an earlier filing out of Archive the rest after a second File', () => {
    renderView(
      [
        task({ id: 't1', description: 'Filed first' }),
        task({ id: 't2', description: 'Filed second' }),
        task({ id: 't3', description: 'Still pending' }),
      ],
      't2',
      ['t1', 't2'],
    )
    const first = screen.getByText('Filed first').closest('div.flex') as HTMLElement
    expect(within(first).getByRole('button', { name: 'Archive' })).toHaveAttribute('aria-disabled', 'true')
    expect(within(first).getByRole('button', { name: 'File' })).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(screen.getByRole('button', { name: 'Archive the other 1' }))
    expect(handlers.onArchive).toHaveBeenCalledTimes(1)
    expect(handlers.onArchive).toHaveBeenCalledWith('t3')
  })

  it('shows the assignee and marks a high priority item in the error tone', () => {
    renderView([task({ id: 't1', description: 'Urgent', assignee: 'Dana', priority: 'high' })])
    expect(screen.getByText('Assigned to Dana')).toBeInTheDocument()
    expect(screen.getByText('High')).toHaveClass('bg-danger-subtle')
  })

  it('links a filed item only when its URL is absolute http(s)', () => {
    renderView([
      task({
        id: 't1',
        description: 'Filed with a link',
        review_status: 'pushed',
        filed_ref: { id: 'JIRA-7', url: 'https://tracker.example.com/JIRA-7' } as Task['filed_ref'],
      }),
    ])
    const link = screen.getByRole('link', { name: 'JIRA-7' })
    expect(link).toHaveAttribute('href', 'https://tracker.example.com/JIRA-7')
    expect(link).toHaveAttribute('target', '_blank')
    expect(link).toHaveAttribute('rel', 'noopener noreferrer')
  })

  it('never renders a javascript: URL as a link and shows the plain id instead', () => {
    renderView([
      task({
        id: 't1',
        description: 'Filed with a hostile link',
        review_status: 'pushed',
        filed_ref: { id: 'REF-9', url: 'javascript:alert(1)' } as Task['filed_ref'],
      }),
    ])
    expect(screen.queryByRole('link')).not.toBeInTheDocument()
    expect(screen.getByText('REF-9')).toBeInTheDocument()
  })

  it('shows the filed section under the provider name, with no link when there is no ref', () => {
    renderView([task({ id: 't1', description: 'Filed without ref', review_status: 'pushed' })])
    expect(screen.getByText('Filed to Jira')).toBeInTheDocument()
    expect(screen.queryByRole('link')).not.toBeInTheDocument()
  })

  it('lists archived items struck through, and brings one back on Unarchive', () => {
    renderView([task({ id: 't9', description: 'Set aside', review_status: 'archived' })])
    expect(screen.getByText('Set aside')).toHaveClass('line-through')
    fireEvent.click(screen.getByRole('button', { name: 'Restore' }))
    expect(handlers.onUnarchive).toHaveBeenCalledWith('t9')
  })

  it('returns to the meeting from the back button', () => {
    renderView([])
    fireEvent.click(screen.getByRole('button', { name: 'Back to the meeting' }))
    expect(handlers.onBack).toHaveBeenCalledTimes(1)
  })
})

// A filed or archived item leaves the pending list once its request lands,
// which unmounts the button that was pressed for it (kirodotdev/KiroCrew#33008).
describe('TaskReviewView keyboard focus', () => {
  /** Renders the review; the returned function re-renders it as the polled session would. */
  function liveView(tasks: Task[]) {
    const view = (next: Task[], filingIds: string[]) => (
      <TaskReviewView
        tasks={next}
        transcript={[]}
        partialTranscript=""
        transcriptFull={false}
        provider="Jira"
        filing={null}
        filingIds={filingIds}
        closing={false}
        closeError={null}
        leaving={false}
        onBack={handlers.onBack}
        onClose={handlers.onClose}
        onFile={handlers.onFile}
        onArchive={handlers.onArchive}
        onUnarchive={handlers.onUnarchive}
      />
    )
    const { rerender } = render(view(tasks, []))
    return (next: Task[], filingIds: string[] = []) => rerender(view(next, filingIds))
  }

  const rowButton = (description: string, name: 'Archive' | 'File') =>
    within(screen.getByText(description).closest('div.flex') as HTMLElement)
      .getByRole('button', { name })

  const t1 = task({ id: 't1', description: 'First item' })
  const t2 = task({ id: 't2', description: 'Second item' })
  const t3 = task({ id: 't3', description: 'Third item' })

  it('keeps focus on File while the filing runs, then hands it to the next row', () => {
    const update = liveView([t1, t2])
    const file = rowButton('First item', 'File')
    file.focus()
    fireEvent.click(file)
    expect(handlers.onFile).toHaveBeenCalledWith('t1')

    update([t1, t2], ['t1'])
    expect(file).toHaveAttribute('aria-disabled', 'true')
    expect(file).not.toBeDisabled()
    expect(file).toHaveFocus()
    fireEvent.click(file)
    expect(handlers.onFile).toHaveBeenCalledTimes(1)

    update([{ ...t1, review_status: 'pushed' }, t2])
    expect(rowButton('Second item', 'File')).toHaveFocus()
  })

  it('hands focus to the next row, else the previous row, else Close the meeting', () => {
    const archived = (item: Task): Task => ({ ...item, review_status: 'archived' })
    const update = liveView([t1, t2, t3])

    rowButton('Second item', 'Archive').focus()
    fireEvent.click(rowButton('Second item', 'Archive'))
    update([t1, archived(t2), t3])
    expect(rowButton('Third item', 'Archive')).toHaveFocus()

    fireEvent.click(rowButton('Third item', 'Archive'))
    update([t1, archived(t2), archived(t3)])
    expect(rowButton('First item', 'Archive')).toHaveFocus()

    fireEvent.click(rowButton('First item', 'Archive'))
    update([archived(t1), archived(t2), archived(t3)])
    expect(screen.getByRole('button', { name: 'Close the meeting' })).toHaveFocus()
  })

  it('leaves focus where the user moved it while the filing ran', () => {
    const update = liveView([t1, t2])
    const file = rowButton('First item', 'File')
    file.focus()
    fireEvent.click(file)
    update([t1, t2], ['t1'])
    const elsewhere = rowButton('Second item', 'Archive')
    elsewhere.focus()
    update([{ ...t1, review_status: 'pushed' }, t2])
    expect(elsewhere).toHaveFocus()
  })

  it('takes no focus back after a failed filing once the user has moved it', async () => {
    const update = liveView([t1, t2])
    const file = rowButton('First item', 'File')
    file.focus()
    fireEvent.click(file)
    update([t1, t2], ['t1'])
    update([t1, t2])
    expect(file).toHaveFocus()

    // A click on the page itself: the blur settles before anything else runs.
    await act(async () => { file.blur() })
    update([{ ...t1, review_status: 'archived' }, t2])
    expect(rowButton('Second item', 'File')).not.toHaveFocus()
  })
})
