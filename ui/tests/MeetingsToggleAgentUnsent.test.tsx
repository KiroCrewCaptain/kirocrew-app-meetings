// Turning an agent off removes its panel, and an unsaved minutes edit lives in that
// panel's own state. Every exit of the meeting view already asks before it drops
// such an edit (MeetingsExitUnsent.test.tsx); the pill that turns the agent off
// has to ask too.

import { useState } from 'react'
import { describe, it, expect, vi, afterEach } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'

import MeetingView from '../src/MeetingView'
import { useMeetingSession } from '../src/hooks/useMeetingSession'
import type { AgentDef } from '../src/api'
import EN_CATALOG from '../i18n/en.json'

vi.mock('../src/hooks/useMeetingSession', () => ({ useMeetingSession: vi.fn() }))
vi.mock('@kirocrew/app-sdk/ui', async importOriginal => ({
  ...(await importOriginal<typeof import('@kirocrew/app-sdk/ui')>()),
  MarkdownRenderer: ({ content }: { content: string }) => <div dangerouslySetInnerHTML={{ __html: content }} />,
}))

const M = EN_CATALOG.apps.meetings
const NOTES: AgentDef = { id: 'note-taker', name: 'Note Taker', widget_type: 'markdown' }
const OTHER: AgentDef = { id: 'actions', name: 'Action Items', widget_type: 'markdown' }
const AGENTS = [NOTES, OTHER]

const toggleAgent = vi.fn()

function mountWithLiveRoster() {
  vi.mocked(useMeetingSession).mockImplementation(() => {
    const [enabled, setEnabled] = useState<string[]>(AGENTS.map(agent => agent.id))
    toggleAgent.mockImplementation((id: string, on: boolean) =>
      setEnabled(current => (on ? [...current, id] : current.filter(other => other !== id))),
    )
    const noop = vi.fn()
    return {
      meta: { title: 'Planning session', attachments: [], started_at: '', created_at: '' },
      status: 'active',
      agents: AGENTS,
      enabledAgents: AGENTS.filter(agent => enabled.includes(agent.id)),
      enabledIds: enabled,
      mutedAgents: [],
      outputs: { [NOTES.id]: '# Agenda', [OTHER.id]: '# Actions' },
      outputEdits: {},
      editingOutput: false,
      saveOutput: vi.fn(async () => undefined),
      revertOutput: noop,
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
      dismissStartError: noop,
      dismissTranscriptionError: noop,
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
      setNoteOpen: noop,
      setTranslationOpen: noop,
      setSelectedPreset: noop,
      toggleChatView: noop,
      refresh: noop,
      changeNote: noop,
      flushNote: noop,
      pasteNoteImage: noop,
      actions: Object.fromEntries(
        [
          'start', 'pause', 'resume', 'review', 'backToMeeting', 'stop', 'rename', 'mute',
          'broadcast', 'messageAgent', 'resetAgents', 'addAttachment', 'removeAttachment',
          'addTask', 'updateTask', 'deleteTask', 'fileTask', 'archiveTask', 'unarchiveTask',
        ].map(name => [name, vi.fn()]).concat([['toggleAgent', toggleAgent]]),
      ),
    } as unknown as ReturnType<typeof useMeetingSession>
  })
  render(<MeetingView eventId="planning-session" config={undefined} notify={vi.fn()} onBack={vi.fn()} onOpenSettings={vi.fn()} />)
}

const EDITOR = M.agentPanel.editorLabel.replace('{{name}}', NOTES.name)
const pill = (agent: AgentDef) => screen.getByTitle(M.pillBar.disableAgent.replace('{{name}}', agent.name))
const offPill = (agent: AgentDef) => screen.getByTitle(M.pillBar.enableAgent.replace('{{name}}', agent.name))

function panelOf(agent: AgentDef): HTMLElement {
  const panel = document.querySelector<HTMLElement>(`[data-agent-panel="${agent.id}"]`)
  if (panel == null) throw new Error(`no panel for ${agent.id}`)
  return panel
}

function editNotes(text: string) {
  fireEvent.click(within(panelOf(NOTES)).getByRole('button', { name: M.agentPanel.edit }))
  fireEvent.change(screen.getByRole('textbox', { name: EDITOR }), { target: { value: text } })
}

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

describe('turning an agent off while its minutes edit is unsaved', () => {
  it('asks first and keeps the edit when the user cancels', async () => {
    mountWithLiveRoster()
    editNotes('Agenda, corrected by hand')
    fireEvent.click(pill(NOTES))

    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(M.agentPanel.discardDraftHint)).toBeTruthy()
    await act(async () => {
      fireEvent.click(
        within(dialog).getByRole('button', { name: EN_CATALOG.components.confirmDialog.cancel }),
      )
    })
    expect(toggleAgent).not.toHaveBeenCalled()
    expect((screen.getByRole('textbox', { name: EDITOR }) as HTMLTextAreaElement).value)
      .toBe('Agenda, corrected by hand')
  })

  it('turns the agent off once the user confirms the discard', async () => {
    mountWithLiveRoster()
    editNotes('Agenda, corrected by hand')
    fireEvent.click(pill(NOTES))

    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: M.agentPanel.discardDraft }))
    await waitFor(() => expect(toggleAgent).toHaveBeenCalledWith(NOTES.id, false))
    expect(toggleAgent).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('textbox', { name: EDITOR })).toBeNull()
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('turns an agent off at once when nothing in its panel is unsaved', async () => {
    mountWithLiveRoster()
    fireEvent.click(pill(OTHER))

    await waitFor(() => expect(toggleAgent).toHaveBeenCalledWith(OTHER.id, false))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('does not ask about another agent\'s unsaved edit', async () => {
    mountWithLiveRoster()
    editNotes('Agenda, corrected by hand')
    fireEvent.click(pill(OTHER))

    await waitFor(() => expect(toggleAgent).toHaveBeenCalledWith(OTHER.id, false))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('never asks when an agent is turned on', async () => {
    mountWithLiveRoster()
    editNotes('Agenda, corrected by hand')
    fireEvent.click(pill(OTHER))
    await waitFor(() => expect(toggleAgent).toHaveBeenCalledWith(OTHER.id, false))

    fireEvent.click(offPill(OTHER))
    await waitFor(() => expect(toggleAgent).toHaveBeenCalledWith(OTHER.id, true))
    expect(screen.queryByRole('dialog')).toBeNull()
  })
})
