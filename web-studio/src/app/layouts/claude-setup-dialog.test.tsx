// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ClaudeSetup } from '#/app/layouts/claude-setup-dialog'
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

const app = vi.hoisted(() => ({ postMessage: vi.fn(), copy: vi.fn() }))
vi.mock('#/features/connection/hooks/use-app-connection', () => ({
  useAppConnection: () => ({
    connection: { baseUrl: 'http://127.0.0.1:1933/', apiKey: 'user-key' },
  }),
}))
vi.mock('#/shared/lib/clipboard', () => ({ copyTextToClipboard: app.copy }))
vi.mock('react-i18next', async (original) => ({
  ...(await original<Record<string, unknown>>()),
  useTranslation: () => ({ t: (key: string) => key }),
}))

const request = { url: 'http://127.0.0.1:1933', apiKey: 'user-key' }

beforeEach(() => {
  vi.clearAllMocks()
  window.webkit = {
    messageHandlers: { claude: { postMessage: app.postMessage } },
  }
})
afterEach(() => {
  cleanup()
  delete window.webkit
})

async function open() {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ClaudeSetup className="" />
    </QueryClientProvider>,
  )
  fireEvent.click(screen.getByRole('button', { name: 'claude.title' }))
  await waitFor(() => expect(app.postMessage).toHaveBeenCalled())
}
async function connect() {
  const button = await screen.findByRole('button', { name: 'claude.connect' })
  await waitFor(() => expect(button).toHaveProperty('disabled', false))
  fireEvent.click(button)
}

it('is not offered in a browser, which cannot install anything', () => {
  delete window.webkit
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ClaudeSetup className="" />
    </QueryClientProvider>,
  )
  expect(screen.queryByRole('button')).toBeNull()
})

it('connects this Mac with the server and key in use', async () => {
  app.postMessage.mockResolvedValue({ connected: false })
  await open()
  app.postMessage.mockResolvedValue({ connected: true })
  await connect()
  expect(await screen.findByText('claude.connected')).toBeTruthy()
  expect(app.postMessage.mock.calls).toEqual([
    [{ action: 'status', ...request }],
    [{ action: 'status', ...request }],
    [{ action: 'connect', ...request }],
    [{ action: 'status', ...request }],
  ])
})

it('says what is missing, and shows the output of other failures', async () => {
  app.postMessage.mockResolvedValue({ connected: false })
  await open()
  app.postMessage.mockResolvedValue({ connected: false, status: 11 })
  await connect()
  expect(await screen.findByText('claude.noNode')).toBeTruthy()
  app.postMessage.mockResolvedValue({
    connected: false,
    status: 1,
    detail: 'no network',
  })
  await connect()
  expect(await screen.findByText('no network')).toBeTruthy()
  expect(screen.getByText('claude.failed')).toBeTruthy()
})

it('copies the command for another Mac only when it can reach the server', async () => {
  app.postMessage.mockResolvedValue({ connected: true, command: 'the command' })
  await open()
  fireEvent.click(await screen.findByRole('button', { name: 'claude.copy' }))
  expect(app.copy).toHaveBeenCalledWith('the command')
  const preview = screen.getByText('the command').closest('details')
  expect(preview?.open).toBe(false)
  fireEvent.click(screen.getByText('claude.preview'))
  expect(preview?.open).toBe(true)
  cleanup()
  app.postMessage.mockResolvedValue({ connected: true })
  await open()
  expect(await screen.findByText('claude.onlyThisMac')).toBeTruthy()
  expect(screen.queryByRole('button', { name: 'claude.copy' })).toBeNull()
})
