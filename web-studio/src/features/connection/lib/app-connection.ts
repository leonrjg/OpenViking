import {
  flushCredentialStorage,
  initializeCredentialStorage,
  readCredentialStorage,
  writeCredentialStorage,
} from '#/features/connection/lib/credential-storage'
import type {
  ConnectionProfile,
  ConnectionProfiles,
} from '#/features/connection/lib/profiles'
import type { ConnectionDraft } from '#/features/connection/lib/types'

declare global {
  interface Window {
    /** Set by a desktop app that runs its own server and signs in by itself. */
    openvikingApp?: ConnectionDraft
  }
}

const CONNECTION_STORAGE_KEY = 'ov_console_connection'
const PROFILES_STORAGE_KEY = 'ov_console_connection_profiles'

type Identity = Pick<ConnectionDraft, 'accountId' | 'userId' | 'apiKey'>

// Someone who signed in as another user stays that user.
function isOurs(saved: Identity, app: Identity): boolean {
  return (
    !saved.apiKey ||
    (saved.accountId === app.accountId && saved.userId === app.userId)
  )
}

function refresh(
  saved: ConnectionDraft,
  app: ConnectionDraft,
): ConnectionDraft {
  const sameServer = saved.baseUrl.replace(/\/+$/, '') === app.baseUrl
  return sameServer && isOurs(saved, app) ? { ...saved, ...app } : saved
}

function refreshProfile(
  profile: ConnectionProfile,
  app: ConnectionDraft,
): ConnectionProfile {
  const connection = refresh(profile.connection, app)
  const { workbenchIdentity: identity } = profile
  if (connection === profile.connection || !identity || !isOurs(identity, app))
    return { ...profile, connection }
  // Studio returns to this identity, which is empty if none was set up before.
  const { accountId, userId, apiKey } = app
  return {
    ...profile,
    connection,
    workbenchIdentity: { accountId, userId, apiKey },
  }
}

/** Signs in with the desktop app's own user, so nobody has to set one up. */
export async function adoptAppConnection(): Promise<void> {
  const app = window.openvikingApp
  delete window.openvikingApp
  if (!app?.apiKey || app.baseUrl !== window.location.origin) return
  await initializeCredentialStorage()

  const saved = readCredentialStorage(CONNECTION_STORAGE_KEY)
  const connection = saved ? refresh(JSON.parse(saved), app) : app
  if (JSON.stringify(connection) !== saved)
    writeCredentialStorage(CONNECTION_STORAGE_KEY, JSON.stringify(connection))

  const stored = readCredentialStorage(PROFILES_STORAGE_KEY)
  if (stored) {
    const state = JSON.parse(stored) as ConnectionProfiles
    const next = JSON.stringify({
      ...state,
      profiles: state.profiles.map((profile) => refreshProfile(profile, app)),
    })
    if (next !== stored) writeCredentialStorage(PROFILES_STORAGE_KEY, next)
  }
  // The UI that starts next reads the stored records again.
  await flushCredentialStorage()
}
