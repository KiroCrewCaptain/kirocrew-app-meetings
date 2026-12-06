// A reload or a closed tab asks before it drops text the meeting view holds and
// cannot keep: an unsaved minutes draft, or text typed into an input and never
// sent. Every in-app exit already asks (MeetingsExitUnsent.test.tsx); the note
// draft flushes on `pagehide`. The minutes draft lives only in the panel's state,
// so without a `beforeunload` question a reload throws the correction away.

import { describe, it, expect, vi, afterEach } from 'vitest'
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'

import MeetingView from '../src/MeetingView'
import { useMeetingSession } from '../src/hooks/useMeetingSession'
import type { AgentDef } from '../src/api'
import EN_CATALOG from '../i18n/en.json'

vi.mock('../src/hooks/useMeetingSession', () => ({ useMeetingSession: vi.fn() }))

const M = EN_CATALOG.apps.meetings
const CHAT: AgentDef = { id: 'helper', name: 'Helper', widget_type: 'chat' }
const NOTES: AgentDef = { id: 'note-taker', name: 'Note Taker', widget_type: 'markdown' }
const EDITOR = M.agentPanel.editorLabel.replace('{{name}}', NOTES.name)

function stubSession() {
  return {
    meta: { title: 'Planning session', attachments: [], started_at: '', created_at: '' },
    status: 'active',
    agents: [CHAT, NOTES],
    enabledAgents: [CHAT, NOTES],
    enabledIds: [CHAT.id, NOTES.id],
    mutedAgents: [],
    outputs: { [NOTES.id]: '# Agenda' },
    outputEdits: {},
    editingOutput: false,
    saveOutput: vi.fn(async () => undefined),
    revertOutput: vi.fn(),
    tasks: [],
    transcript: [],
    partialTranscript: '',
    transcriptFull: false,
    caption: '',
    chatViewAgents: [],
    selectedPreset: '',
    startError: null,
    startErrorMessage: '',
    startBlockingMeeting: null,
    transcriptionErrorMessage: '',
    transcriptionErrorCode: '',
    dismissStartError: vi.fn(),
    dismissTranscriptionError: vi.fn(),
    loading: false,
    error: null,
    stopError: null,
    agentsPaused: false,
    syncing: false,
    pending: { starting: false, stopping: false, settingStatus: null, filing: null, filingIds: [] },
    translation: {
      language: '', languageLabel: '', open: false, lines: [], pending: 0, dropped: 0, loading: false,
    },
    note: {
      open: false, draft: '', dirty: false, loaded: true, updatedAt: '', path: '', saving: false,
      saveFailed: false, loadFailed: false, uploading: false, uploadError: null,
    },
    leaveNote: vi.fn(async () => true),
    setNoteOpen: vi.fn(),
    setTranslationOpen: vi.fn(),
    setSelectedPreset: vi.fn(),
    toggleChatView: vi.fn(),
    refresh: vi.fn(),
    changeNote: vi.fn(),
    flushNote: vi.fn(),
    pasteNoteImage: vi.fn(),
    actions: Object.fromEntries(
      [
        'start', 'pause', 'resume', 'review', 'backToMeeting', 'stop', 'rename', 'mute',
        'toggleAgent', 'broadcast', 'messageAgent', 'resetAgents', 'addAttachment',
        'removeAttachment', 'addTask', 'updateTask', 'deleteTask', 'fileTask', 'archiveTask',
        'unarchiveTask',
      ].map(name => [name, vi.fn()]),
    ),
  }
}

function mount() {
  vi.mocked(useMeetingSession).mockReturnValue(
    stubSession() as unknown as ReturnType<typeof useMeetingSession>,
  )
  return render(
    <MeetingView
      eventId="planning-session"
      config={undefined}
      notify={vi.fn()}
      onBack={vi.fn()}
      onOpenSettings={vi.fn()}
      onOpenMeeting={vi.fn()}
    />,
  )
}

/** Fires the event a reload or a tab close fires; true when the page asks first. */
function reloadAsks(): boolean {
  const event = new Event('beforeunload', { cancelable: true })
  window.dispatchEvent(event)
  return event.defaultPrevented
}

function openTaskSidebar() {
  fireEvent.click(screen.getByRole('button', { name: M.meeting.moreActions }))
  fireEvent.click(screen.getByRole('menuitem', { name: new RegExp(M.meeting.toggleTasks) }))
}

const typeInto = (label: string, text: string) =>
  fireEvent.change(screen.getByRole('textbox', { name: label }), { target: { value: text } })

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
  vi.restoreAllMocks()
})

const beforeUnloadListeners = (spy: { mock: { calls: unknown[][] } }) =>
  spy.mock.calls.filter(([type]) => type === 'beforeunload').map(([, listener]) => listener)

describe('MeetingView reload with unsaved text', () => {
  it('asks before a reload drops an edited minutes draft', () => {
    mount()
    fireEvent.click(screen.getByRole('button', { name: M.agentPanel.edit }))
    typeInto(EDITOR, '# Agenda\n- ship it on Friday')
    expect(reloadAsks()).toBe(true)
  })

  it.each([
    { name: 'an agent chat line', label: M.agentPanel.messagePlaceholder.replace('{{name}}', CHAT.name) },
    { name: 'the broadcast bar', label: M.broadcastBar.placeholder },
    { name: 'quick add', label: M.taskSidebar.quickAddPlaceholder, setup: openTaskSidebar },
  ])('asks before a reload drops text typed into $name and never sent', ({ label, setup }) => {
    mount()
    setup?.()
    typeInto(label, 'ship it on Friday')
    expect(reloadAsks()).toBe(true)
  })

  it('lets a reload through with an untouched view', () => {
    mount()
    expect(reloadAsks()).toBe(false)
  })

  it('lets a reload through when the minutes editor is open but unchanged', () => {
    mount()
    fireEvent.click(screen.getByRole('button', { name: M.agentPanel.edit }))
    expect(reloadAsks()).toBe(false)
  })

  it('lets a reload through once the minutes edit is discarded', () => {
    mount()
    fireEvent.click(screen.getByRole('button', { name: M.agentPanel.edit }))
    typeInto(EDITOR, '# Agenda\n- ship it on Friday')
    typeInto(EDITOR, '# Agenda')
    expect(reloadAsks()).toBe(false)
  })

  it('lets a reload through once the minutes edit is saved', async () => {
    mount()
    fireEvent.click(screen.getByRole('button', { name: M.agentPanel.edit }))
    typeInto(EDITOR, '# Agenda\n- ship it on Friday')
    expect(reloadAsks()).toBe(true)
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: M.agentPanel.save }))
    })
    expect(screen.queryByRole('textbox', { name: EDITOR })).toBeNull()
    expect(reloadAsks()).toBe(false)
  })

  it('lets a reload through once the broadcast text is sent', () => {
    mount()
    typeInto(M.broadcastBar.placeholder, 'ship it on Friday')
    expect(reloadAsks()).toBe(true)
    const bar = screen.getByRole('textbox', { name: M.broadcastBar.placeholder }).parentElement!
    fireEvent.click(within(bar).getByRole('button', { name: M.broadcastBar.send }))
    expect(reloadAsks()).toBe(false)
  })

  it('stops asking once the view is gone, and removes what it added', () => {
    const added = vi.spyOn(window, 'addEventListener')
    const removed = vi.spyOn(window, 'removeEventListener')
    const view = mount()
    fireEvent.click(screen.getByRole('button', { name: M.agentPanel.edit }))
    typeInto(EDITOR, '# Agenda\n- ship it on Friday')
    view.unmount()
    expect(reloadAsks()).toBe(false)
    const armed = beforeUnloadListeners(added)
    expect(armed.length).toBeGreaterThan(0)
    expect(beforeUnloadListeners(removed)).toEqual(expect.arrayContaining(armed))
  })
})
