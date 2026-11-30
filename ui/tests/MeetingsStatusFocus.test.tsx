// The meeting's one status control is swapped once the status it asked for
// lands (Start for Pause, Pause for Resume, Resume for Pause), so the pressed
// button unmounts. While its request runs it holds with `aria-disabled`, not
// native `disabled`, which takes the focused button out of the tab order
// (kirodotdev/KiroCrew#33008).

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import MeetingView from '../src/MeetingView'

const state = vi.hoisted(() => ({ session: {} as Record<string, unknown> }))

vi.mock('../src/host/t', () => ({ i18nT: (key: string) => key }))
vi.mock('../src/hooks/useMeetingSession', () => ({
  useMeetingSession: () => state.session,
}))
vi.mock('../src/components/AgentPillBar', () => ({ default: () => null }))
vi.mock('../src/components/MeetingTitle', () => ({ default: () => null }))
vi.mock('../src/components/MeetingWorkspace', () => ({ default: () => null }))
vi.mock('../src/components/BroadcastBar', () => ({ default: () => null }))
vi.mock('../src/TaskReviewView', () => ({ default: () => null }))

const actions = {
  addAttachment: vi.fn(), addTask: vi.fn(), archiveTask: vi.fn(), backToMeeting: vi.fn(),
  broadcast: vi.fn(), deleteTask: vi.fn(), fileTask: vi.fn(), messageAgent: vi.fn(),
  mute: vi.fn(), pause: vi.fn(), removeAttachment: vi.fn(), rename: vi.fn(),
  resetAgents: vi.fn(), resume: vi.fn(), review: vi.fn(), start: vi.fn(), stop: vi.fn(),
  toggleAgent: vi.fn(), unarchiveTask: vi.fn(), updateTask: vi.fn(),
}

function session(status: string, pending: Record<string, unknown>) {
  return {
    meta: { title: 'Planning', attachments: [] },
    status,
    agents: [], enabledAgents: [], enabledIds: [], mutedAgents: [],
    outputs: {}, outputEdits: {}, editingOutput: false, tasks: [], transcript: [],
    partialTranscript: '', transcriptFull: false, caption: '', chatViewAgents: [],
    selectedPreset: '', loading: false, error: null, agentsPaused: false, syncing: false,
    refresh: vi.fn(), setSelectedPreset: vi.fn(), setTranslationOpen: vi.fn(),
    toggleChatView: vi.fn(), saveOutput: vi.fn(), revertOutput: vi.fn(),
    translation: {
      open: false, language: '', languageLabel: '', lines: [],
      pending: 0, dropped: 0, loading: false,
    },
    pending: { starting: false, settingStatus: null, filing: null, filingIds: [], ...pending },
    note: { open: false, draft: '', dirty: false, loaded: true },
    actions,
  }
}

const view = () => (
  <MeetingView eventId="event-1" config={undefined}
    onBack={() => {}} onOpenSettings={() => {}} notify={() => {}} />
)

/** Mounts the meeting at `status`; the returned function moves it on, as the polled session would. */
function mountAt(status: string) {
  state.session = session(status, {})
  const { rerender } = render(view())
  return (next: string, pending: Record<string, unknown> = {}) => {
    state.session = session(next, pending)
    rerender(view())
  }
}

const button = (key: string) => screen.getByRole('button', { name: `apps.meetings.meeting.${key}` })

beforeEach(() => {
  for (const action of Object.values(actions)) action.mockReset()
})

describe('MeetingView status controls and keyboard focus', () => {
  it.each([
    ['start', 'idle'],
    ['restart', 'ended'],
  ])('holds %s while the start runs, then hands focus to Pause', (key, status) => {
    const update = mountAt(status)
    const start = button(key)
    start.focus()
    fireEvent.click(start)
    expect(actions.start).toHaveBeenCalledTimes(1)

    update(status, { starting: true })
    expect(start).toHaveAttribute('aria-disabled', 'true')
    expect(start).not.toBeDisabled()
    expect(start).toHaveFocus()
    fireEvent.click(start)
    expect(actions.start).toHaveBeenCalledTimes(1)

    update('active')
    expect(button('pause')).toHaveFocus()
  })

  it('holds Pause while the pause runs, then hands focus to Resume', () => {
    const update = mountAt('active')
    const pause = button('pause')
    pause.focus()
    fireEvent.click(pause)
    expect(actions.pause).toHaveBeenCalledTimes(1)

    update('active', { settingStatus: 'paused' })
    expect(pause).toHaveAttribute('aria-disabled', 'true')
    expect(pause).not.toBeDisabled()
    expect(pause).toHaveFocus()
    fireEvent.click(pause)
    expect(actions.pause).toHaveBeenCalledTimes(1)

    // The polled status lands before the change settles: its refetch is part of it.
    update('paused', { settingStatus: 'paused' })
    expect(button('unpause')).toHaveFocus()
    update('paused')
    expect(button('unpause')).toHaveFocus()
  })

  it('holds Resume while the resume runs, then hands focus to Pause', () => {
    const update = mountAt('paused')
    const resume = button('unpause')
    resume.focus()
    fireEvent.click(resume)
    expect(actions.resume).toHaveBeenCalledTimes(1)

    update('paused', { settingStatus: 'active' })
    expect(resume).toHaveAttribute('aria-disabled', 'true')
    expect(resume).not.toBeDisabled()
    expect(resume).toHaveFocus()
    fireEvent.click(resume)
    expect(actions.resume).toHaveBeenCalledTimes(1)

    update('active', { settingStatus: 'active' })
    expect(button('pause')).toHaveFocus()
  })

  it('moves no focus when the status control did not have it', () => {
    const update = mountAt('active')
    update('paused')
    expect(button('unpause')).not.toHaveFocus()
  })

  it('hands focus on when the status changes elsewhere while the control has it', () => {
    const update = mountAt('active')
    button('pause').focus()
    update('paused')
    expect(button('unpause')).toHaveFocus()
  })

  it('keeps the handoff through a window blur, which leaves focus on the control', async () => {
    const update = mountAt('active')
    const pause = button('pause')
    pause.focus()
    fireEvent.click(pause)
    update('active', { settingStatus: 'paused' })
    // Switching to another window blurs the control but leaves it the active element.
    await act(async () => { fireEvent.blur(pause) })
    update('paused')
    expect(button('unpause')).toHaveFocus()
  })

  it('takes no focus back after a failed change once the user has moved it', async () => {
    const update = mountAt('active')
    const pause = button('pause')
    pause.focus()
    fireEvent.click(pause)
    update('active', { settingStatus: 'paused' })
    update('active')
    expect(pause).toHaveFocus()

    // A click on the page itself: the blur settles before anything else runs.
    await act(async () => { pause.blur() })
    update('paused')
    expect(button('unpause')).not.toHaveFocus()
  })

  it('leaves focus where the user moved it while the change ran', () => {
    const update = mountAt('active')
    const pause = button('pause')
    pause.focus()
    fireEvent.click(pause)
    update('active', { settingStatus: 'paused' })
    const back = button('back')
    back.focus()
    update('paused')
    expect(back).toHaveFocus()
  })
})
