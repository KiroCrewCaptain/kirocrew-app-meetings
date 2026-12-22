// A poll that fails after the meeting loaded must not replace the live meeting.
//
// The meta read is polled while a meeting runs. When one refetch fails after a good
// load, react-query keeps the last data and still reports the failure in `error`,
// so a session hook that hands `error` straight to the view swaps the whole meeting
// (transcript, minutes, unsent text) for the load-failed notice until the next poll
// lands. `noteLoadFailed` in the same hook already limits itself to a read that
// never loaded; the meeting read has to do the same.

import { QueryClient, QueryClientProvider, defaultScheduler, notifyManager } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import EN_CATALOG from '../i18n/en.json'

const apiMocks = vi.hoisted(() => ({
  init: vi.fn(),
  meeting: vi.fn(),
  outputs: vi.fn(),
  transcript: vi.fn(),
  translations: vi.fn(),
  note: vi.fn(),
  saveNote: vi.fn(),
  dispatch: vi.fn(),
}))

vi.mock('../src/api', async importOriginal => {
  const actual = await importOriginal<typeof import('../src/api')>()
  return { ...actual, meetingsApi: apiMocks }
})

vi.mock('../src/hooks/useMeetingTranscription', () => ({
  useMeetingTranscription: () => ({
    active: false,
    connecting: false,
    halted: false,
    isStarting: () => false,
    isFailing: () => false,
    start: () => Promise.resolve(),
    stop: () => undefined,
    flush: () => Promise.resolve(),
    supported: true,
  }),
}))

import type { MeetingMeta, MeetingsConfig } from '../src/api'
import MeetingView from '../src/MeetingView'

const MEETING = EN_CATALOG.apps.meetings.meeting

const CONFIG = {
  default_preset: '',
  presets: {},
  meeting_agents: [],
  poll_interval_active: 600_000,
  poll_interval_idle: 600_000,
} as unknown as MeetingsConfig

const TITLE = 'Weekly Sync'

function meta(): MeetingMeta {
  return { event_id: 'weekly_sync', title: TITLE, status: 'active' } as MeetingMeta
}

beforeEach(() => {
  // Deliver query-cache notifications on a microtask, so `act` flushes them and a
  // test asserts on the settled screen without waiting on a timer.
  notifyManager.setScheduler(queueMicrotask)
  vi.clearAllMocks()
  apiMocks.init.mockResolvedValue({ meeting_id: 'weekly_sync', meta: meta() })
  apiMocks.meeting.mockResolvedValue({ meta: meta(), live: null })
  apiMocks.outputs.mockResolvedValue({ outputs: {}, tasks: [] })
  apiMocks.transcript.mockResolvedValue({ segments: [], next_cursor: 0 })
})

afterEach(() => {
  cleanup()
  notifyManager.setScheduler(defaultScheduler)
})

function mount() {
  const queryClient = new QueryClient({
    // No retry delay: the seed read's own single retry then runs at once.
    defaultOptions: { queries: { retry: false, retryDelay: 0 }, mutations: { retry: false } },
  })
  render(
    <QueryClientProvider client={queryClient}>
      <MeetingView
        eventId="weekly_sync"
        config={CONFIG}
        onBack={() => {}}
        onOpenSettings={() => {}}
        notify={() => {}}
      />
    </QueryClientProvider>,
  )
  return queryClient
}

describe('MeetingView when a poll fails after the meeting loaded', () => {
  it('keeps the meeting on screen instead of the load-failed notice', async () => {
    const queryClient = mount()
    await screen.findByText(TITLE)
    const pollsBefore = apiMocks.meeting.mock.calls.length

    apiMocks.meeting.mockRejectedValue(new Error('gateway restarting'))
    await act(async () => {
      await queryClient.refetchQueries({ queryKey: ['meetings', 'weekly_sync', 'meta'] })
    })

    expect(apiMocks.meeting.mock.calls.length).toBe(pollsBefore + 1)
    expect(screen.queryByText(MEETING.loadFailed)).toBeNull()
    expect(screen.getByText(TITLE)).toBeTruthy()
  })

  it('keeps text typed into the broadcast bar through the failed poll', async () => {
    const queryClient = mount()
    const box = (await screen.findByRole('textbox', {
      name: EN_CATALOG.apps.meetings.broadcastBar.placeholder,
    })) as HTMLTextAreaElement
    fireEvent.change(box, { target: { value: 'please summarize' } })

    apiMocks.meeting.mockRejectedValue(new Error('gateway restarting'))
    await act(async () => {
      await queryClient.refetchQueries({ queryKey: ['meetings', 'weekly_sync', 'meta'] })
    })

    const after = screen.getByRole('textbox', {
      name: EN_CATALOG.apps.meetings.broadcastBar.placeholder,
    }) as HTMLTextAreaElement
    expect(after.value).toBe('please summarize')
  })

  it('still reports a meeting that never loaded', async () => {
    apiMocks.meeting.mockRejectedValue(new Error('backend down'))
    mount()
    await waitFor(() => expect(screen.getByText(MEETING.loadFailed)).toBeTruthy())
  })

  it('keeps the meeting when a refetch of the seed read fails after it loaded', async () => {
    // `onOpenMeeting` invalidates every key under the meeting, the seed read included.
    const queryClient = mount()
    await screen.findByText(TITLE)
    apiMocks.init.mockRejectedValue(new Error('gateway restarting'))
    await act(async () => {
      await queryClient.refetchQueries({ queryKey: ['meetings', 'weekly_sync', 'init'] })
    })
    // The seed read retries once on its own, so the refetch has settled as failed here.
    expect(queryClient.getQueryState(['meetings', 'weekly_sync', 'init'])?.status).toBe('error')
    expect(screen.queryByText(MEETING.loadFailed)).toBeNull()
    expect(screen.getByText(TITLE)).toBeTruthy()

    // The reads that wait on the seed files keep polling: they exist once the seed
    // read has answered, so its failed refetch must not switch the live meeting off.
    const pollsBefore = apiMocks.meeting.mock.calls.length
    await act(async () => {
      await queryClient.refetchQueries({ queryKey: ['meetings', 'weekly_sync', 'meta'] })
    })
    expect(apiMocks.meeting.mock.calls.length).toBe(pollsBefore + 1)
  })

  it('still reports a seed read that never loaded', async () => {
    apiMocks.init.mockRejectedValue(new Error('backend down'))
    mount()
    // The seed read retries once before it gives up.
    await waitFor(() => expect(screen.getByText(MEETING.loadFailed)).toBeTruthy())
  })

  it('returns to the live view once the next poll answers', async () => {
    const queryClient = mount()
    await screen.findByText(TITLE)
    apiMocks.meeting.mockRejectedValueOnce(new Error('blip'))
    await act(async () => {
      await queryClient.refetchQueries({ queryKey: ['meetings', 'weekly_sync', 'meta'] })
    })
    await act(async () => {
      await queryClient.refetchQueries({ queryKey: ['meetings', 'weekly_sync', 'meta'] })
    })
    expect(screen.getByText(TITLE)).toBeTruthy()
    expect(screen.queryByText(MEETING.loadFailed)).toBeNull()
  })
})
