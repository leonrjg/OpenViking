// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { adoptAppConnection } from './app-connection'

const slots = new Map<string, string>()
vi.mock('#/features/connection/lib/credential-storage', () => ({
  initializeCredentialStorage: async () => {},
  flushCredentialStorage: async () => {},
  readCredentialStorage: (slot: string) => slots.get(slot) ?? null,
  writeCredentialStorage: (slot: string, value: string) =>
    slots.set(slot, value),
}))

const app = {
  serviceSelection: 'opensource' as const,
  authMode: 'api_key' as const,
  baseUrl: window.location.origin,
  accountId: 'default',
  userId: 'default',
  apiKey: 'user-key',
  adminApiKey: 'root-key',
}
const read = (slot: string) => JSON.parse(slots.get(slot) ?? 'null')
const adopt = async () => {
  window.openvikingApp = { ...app }
  await adoptAppConnection()
}

describe('adoptAppConnection', () => {
  beforeEach(() => slots.clear())

  it('signs in on first use and does not leave the keys on window', async () => {
    await adopt()
    expect(read('ov_console_connection')).toEqual(app)
    expect(window.openvikingApp).toBeUndefined()
  })

  it('adds the user to a connection that only had the root key', async () => {
    const old = { ...app, apiKey: '', adminApiKey: 'old-root-key' }
    slots.set('ov_console_connection', JSON.stringify(old))
    slots.set(
      'ov_console_connection_profiles',
      JSON.stringify({
        activeId: 'a',
        profiles: [
          {
            id: 'a',
            name: 'Mine',
            connection: old,
            workbenchIdentity: {
              accountId: 'default',
              userId: 'default',
              apiKey: '',
            },
          },
        ],
      }),
    )
    await adopt()
    expect(read('ov_console_connection')).toEqual(app)
    expect(read('ov_console_connection_profiles')).toEqual({
      activeId: 'a',
      profiles: [
        {
          id: 'a',
          name: 'Mine',
          connection: app,
          workbenchIdentity: {
            accountId: 'default',
            userId: 'default',
            apiKey: 'user-key',
          },
        },
      ],
    })
  })

  it('leaves other users and other servers alone', async () => {
    const leo = { ...app, userId: 'leo', apiKey: 'leo-key' }
    const remote = { ...app, baseUrl: 'https://example.com', apiKey: '' }
    slots.set('ov_console_connection', JSON.stringify(leo))
    slots.set(
      'ov_console_connection_profiles',
      JSON.stringify({
        activeId: 'b',
        profiles: [{ id: 'b', name: 'Remote', connection: remote }],
      }),
    )
    await adopt()
    expect(read('ov_console_connection')).toEqual(leo)
    expect(
      read('ov_console_connection_profiles').profiles[0].connection,
    ).toEqual(remote)
  })

  it('does nothing in a browser', async () => {
    await adoptAppConnection()
    expect(slots.size).toBe(0)
  })
})
