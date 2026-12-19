type ClaudeSetupRequest = {
  action: 'status' | 'connect'
  url: string
  apiKey: string
}

export type ClaudeSetupReply = {
  connected: boolean
  /** For Terminal on another Mac; missing when other Macs cannot reach the server. */
  command?: string
  /** Why connecting failed: 10 no Claude Code, 11 no Node.js, 12 no git. */
  status?: number
  detail?: string
}

declare global {
  interface Window {
    /** The desktop app's window; a browser cannot set up programs. */
    webkit?: {
      messageHandlers?: {
        appearance?: { postMessage: (dark: boolean) => void }
        claude?: {
          postMessage: (
            request: ClaudeSetupRequest,
          ) => Promise<ClaudeSetupReply>
        }
      }
    }
  }
}

export function canSetUpClaude(): boolean {
  return Boolean(window.webkit?.messageHandlers?.claude)
}

export async function askClaudeSetup(
  request: ClaudeSetupRequest,
): Promise<ClaudeSetupReply> {
  const reply =
    await window.webkit?.messageHandlers?.claude?.postMessage(request)
  return reply ?? { connected: false }
}
