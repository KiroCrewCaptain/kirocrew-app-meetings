/**
 * Starting a meeting with a call, on the page side.
 *
 * The server starts the meeting, but only the meeting view opens the
 * microphone, so the list has two jobs: check in while it is on screen (the
 * server starts nothing for a call while no page has), and open the meeting the
 * server started. Settings has the switch, and says when calls cannot be
 * detected on the computer Kiro Crew runs on.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const apiMocks = vi.hoisted(() => ({
  config: vi.fn(),
  saveConfig: vi.fn(),
  dictionary: vi.fn(),
  calendar: vi.fn(),
  meetings: vi.fn(),
  autoStart: vi.fn(),
  autoStartHeartbeat: vi.fn(),
}))

vi.mock('../src/api', async importOriginal => {
  const actual = await importOriginal<typeof import('../src/api')>()
  return { ...actual, meetingsApi: apiMocks }
})

// The meeting view is its own suite; here only WHICH meeting it opens matters.
// Stands in for the view's own exit (`leave`): it goes only when `exitAllowed`.
const exitAllowed = vi.hoisted(() => ({ value: true }))
vi.mock('../src/MeetingView', async () => {
  const { useEffect } = await import('react')
  return {
    default: ({
      eventId,
      onBack,
      onOpenMeeting,
      followMeetingId,
    }: {
      eventId: string
      onBack: () => void
      onOpenMeeting?: (id: string, title: string) => void
      followMeetingId?: string
    }) => {
      useEffect(() => {
        if (followMeetingId && followMeetingId !== eventId && exitAllowed.value) {
          onOpenMeeting?.(followMeetingId, '')
        }
      }, [followMeetingId])
      return (
        <div>
          meeting view: {eventId}
          <button onClick={onBack}>Back to the list</button>
        </div>
      )
    },
  }
})

import MeetingsPage from '../src/MeetingsPage'
import SettingsView from '../src/SettingsView'
import { MeetingsApiError, type MeetingsConfig } from '../src/api'

const CONFIG: MeetingsConfig = {
  meeting_agents: [],
  stt_provider: 'kirocrew',
  task_provider: 'local',
  calendar: { provider: 'none', source: '' },
  presets: {},
  default_preset: '',
  poll_interval_active: 5000,
  poll_interval_idle: 30000,
  translation_language: '',
}

const REFUSED = new MeetingsApiError('owner authorization required', 403, 'owner_only')
const IDLE = { supported: true, reason: '', call: '', meeting_id: '' }

function withClient(node: JSX.Element) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  return render(<QueryClientProvider client={queryClient}>{node}</QueryClientProvider>)
}

beforeEach(() => {
  vi.clearAllMocks()
  exitAllowed.value = true
  apiMocks.calendar.mockResolvedValue({ events: [], provider: 'none', configured: false })
  apiMocks.meetings.mockResolvedValue({ meetings: [] })
  apiMocks.dictionary.mockResolvedValue({ terms: [] })
  apiMocks.autoStart.mockResolvedValue(IDLE)
  apiMocks.autoStartHeartbeat.mockResolvedValue(IDLE)
})

describe('the list and the call watcher', () => {
  it('opens the meeting the server started for a call', async () => {
    apiMocks.config.mockResolvedValue({ config: { ...CONFIG, auto_start_calls: true } })
    apiMocks.autoStartHeartbeat.mockResolvedValue({
      ...IDLE,
      call: 'zoom',
      meeting_id: 'zoom-2026-12-10T16_02_00Z',
    })
    withClient(<MeetingsPage />)
    expect(await screen.findByText('meeting view: zoom-2026-12-10T16_02_00Z')).toBeInTheDocument()
  })

  it('moves from the call meeting to the next one through that view\'s exit', async () => {
    apiMocks.config.mockResolvedValue({ config: { ...CONFIG, auto_start_calls: true } })
    apiMocks.autoStartHeartbeat
      .mockResolvedValueOnce({ ...IDLE, call: 'zoom', meeting_id: 'first-call' })
      .mockResolvedValue({ ...IDLE, call: 'slack', meeting_id: 'second-call' })
    withClient(<MeetingsPage />)
    expect(await screen.findByText('meeting view: first-call')).toBeInTheDocument()
    expect(
      await screen.findByText('meeting view: second-call', {}, { timeout: 5000 }),
    ).toBeInTheDocument()
  }, 10_000)

  it('stays on the call meeting when its exit keeps unsent text', async () => {
    exitAllowed.value = false
    apiMocks.config.mockResolvedValue({ config: { ...CONFIG, auto_start_calls: true } })
    apiMocks.autoStartHeartbeat
      .mockResolvedValueOnce({ ...IDLE, call: 'zoom', meeting_id: 'first-call' })
      .mockResolvedValue({ ...IDLE, call: 'slack', meeting_id: 'second-call' })
    withClient(<MeetingsPage />)
    expect(await screen.findByText('meeting view: first-call')).toBeInTheDocument()
    await waitFor(() => expect(apiMocks.autoStartHeartbeat.mock.calls.length).toBeGreaterThan(1), {
      timeout: 5000,
    })
    expect(screen.getByText('meeting view: first-call')).toBeInTheDocument()
  }, 10_000)

  it('stays on the list after Back from the meeting it opened', async () => {
    apiMocks.config.mockResolvedValue({ config: { ...CONFIG, auto_start_calls: true } })
    apiMocks.autoStartHeartbeat.mockResolvedValue({ ...IDLE, call: 'zoom', meeting_id: 'live' })
    withClient(<MeetingsPage />)
    fireEvent.click(await screen.findByRole('button', { name: 'Back to the list' }))
    await waitFor(() => expect(apiMocks.autoStartHeartbeat.mock.calls.length).toBeGreaterThan(1), {
      timeout: 5000,
    })
    expect(screen.queryByText(/meeting view:/)).not.toBeInTheDocument()
  }, 10_000)

  it('never reopens a meeting from a reading taken before the person left the list', async () => {
    apiMocks.config.mockResolvedValue({ config: { ...CONFIG, auto_start_calls: true } })
    let release: (value: unknown) => void = () => undefined
    apiMocks.autoStartHeartbeat
      .mockResolvedValueOnce({ ...IDLE, call: 'zoom', meeting_id: 'ended-since' })
      .mockReturnValue(new Promise(resolve => { release = resolve }))
    withClient(<MeetingsPage />)
    fireEvent.click(await screen.findByRole('button', { name: 'Back to the list' }))
    await screen.findByRole('button', { name: /new meeting/i })
    // The call ended while the person was away: a new call later starts a new meeting.
    release({ ...IDLE, call: 'slack', meeting_id: 'next-call' })
    expect(
      await screen.findByText('meeting view: next-call', {}, { timeout: 5000 }),
    ).toBeInTheDocument()
  }, 10_000)

  it('checks in while the list is open and stays there while no call runs', async () => {
    apiMocks.config.mockResolvedValue({ config: { ...CONFIG, auto_start_calls: true } })
    withClient(<MeetingsPage />)
    await waitFor(() => expect(apiMocks.autoStartHeartbeat).toHaveBeenCalled())
    expect(screen.queryByText(/meeting view:/)).not.toBeInTheDocument()
  })

  it('stops checking in once refused, also after a visit to the settings', async () => {
    apiMocks.config.mockResolvedValue({ config: { ...CONFIG, auto_start_calls: true } })
    apiMocks.autoStartHeartbeat.mockRejectedValue(REFUSED)
    apiMocks.autoStart.mockRejectedValue(REFUSED)
    withClient(<MeetingsPage />)
    await waitFor(() => expect(apiMocks.autoStartHeartbeat).toHaveBeenCalledTimes(1))
    // Longer than one check-in interval (2 s).
    await new Promise(resolve => setTimeout(resolve, 2_500))
    fireEvent.click(screen.getByRole('button', { name: 'Settings' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Back' }))
    await screen.findByRole('button', { name: /new meeting/i })
    await new Promise(resolve => setTimeout(resolve, 100))
    expect(apiMocks.autoStartHeartbeat).toHaveBeenCalledTimes(1)
  }, 10_000)

  it('keeps checking in after a failure that is no refusal', async () => {
    apiMocks.config.mockResolvedValue({ config: { ...CONFIG, auto_start_calls: true } })
    apiMocks.autoStartHeartbeat.mockRejectedValue(new MeetingsApiError('bad gateway', 502))
    withClient(<MeetingsPage />)
    await waitFor(() => expect(apiMocks.autoStartHeartbeat.mock.calls.length).toBeGreaterThan(1), {
      timeout: 5000,
    })
  }, 10_000)

  it('never checks in while the setting is off', async () => {
    apiMocks.config.mockResolvedValue({ config: CONFIG })
    withClient(<MeetingsPage />)
    await screen.findByRole('button', { name: /new meeting/i })
    await new Promise(resolve => setTimeout(resolve, 50))
    expect(apiMocks.autoStartHeartbeat).not.toHaveBeenCalled()
  })
})

describe('the Start with calls setting', () => {
  async function renderSettings(config: MeetingsConfig) {
    apiMocks.config.mockResolvedValue({
      config,
      task_providers: [],
      calendar_providers: [{ id: 'none', label: 'No calendar' }],
      stt_providers: [],
      translation_languages: [],
    })
    apiMocks.saveConfig.mockImplementation(async (next: MeetingsConfig) => ({ config: next }))
    withClient(<SettingsView onBack={() => undefined} notify={() => undefined} />)
    // The calendar picker names the saved provider once the config has loaded;
    // a switch pressed before that has no config to save against.
    await screen.findByText('No calendar')
    return screen.getByRole('switch', { name: 'Start a meeting when a call starts' })
  }

  it('saves the switch with the rest of the config', async () => {
    fireEvent.click(await renderSettings(CONFIG))
    await waitFor(() => expect(apiMocks.saveConfig).toHaveBeenCalled())
    expect(apiMocks.saveConfig.mock.calls[0][0]).toEqual({ ...CONFIG, auto_start_calls: true })
  })

  it("says a refused switch is the owner's alone and leaves it as it was", async () => {
    const toggle = await renderSettings(CONFIG)
    apiMocks.saveConfig.mockRejectedValue(REFUSED)
    fireEvent.click(toggle)
    expect(
      await screen.findByText('Only the owner of this Kiro Crew can do this.'),
    ).toBeInTheDocument()
    expect(toggle).toHaveAttribute('aria-checked', 'false')
  })

  it('stops reading the watcher once refused', async () => {
    apiMocks.autoStart.mockRejectedValue(REFUSED)
    await renderSettings({ ...CONFIG, auto_start_calls: true })
    await waitFor(() => expect(apiMocks.autoStart).toHaveBeenCalledTimes(1))
    // Longer than one interval (5 s).
    await new Promise(resolve => setTimeout(resolve, 5_500))
    expect(apiMocks.autoStart).toHaveBeenCalledTimes(1)
  }, 10_000)

  it('says when calls cannot be detected here, and never checks in itself', async () => {
    apiMocks.autoStart.mockResolvedValue({ ...IDLE, supported: false, reason: 'unsupported_os' })
    await renderSettings({ ...CONFIG, auto_start_calls: true })
    expect(await screen.findByText(/Calls cannot be detected here/)).toBeInTheDocument()
    expect(apiMocks.autoStartHeartbeat).not.toHaveBeenCalled()
  })

  it('says nothing about support while the watcher has not read since the switch went on', async () => {
    apiMocks.autoStart.mockResolvedValue({ ...IDLE, supported: false, reason: 'off' })
    await renderSettings({ ...CONFIG, auto_start_calls: true })
    await waitFor(() => expect(apiMocks.autoStart).toHaveBeenCalled())
    expect(screen.queryByText(/Calls cannot be detected here/)).not.toBeInTheDocument()
  })
})
