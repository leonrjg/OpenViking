import { useAppConnection } from '#legacy/features/connection/hooks/use-app-connection'
import {
  askClaudeSetup,
  canSetUpClaude,
} from '../../../../src/features/connection/lib/claude-setup'
import type { ClaudeSetupReply } from '../../../../src/features/connection/lib/claude-setup'
import { copyTextToClipboard } from '#legacy/shared/lib/clipboard'
import { Button } from '#legacy/shared/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '#legacy/shared/ui/dialog'
import { CheckIcon, CopyIcon, LoaderCircleIcon, PlugIcon } from 'lucide-react'
import * as React from 'react'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'

const PROBLEMS: Record<number, string> = {
  10: 'claude.noClaude',
  11: 'claude.noNode',
  12: 'claude.noGit',
}

/** Connects Claude Code to the server and user that Studio is signed in to. */
export function ClaudeSetup({ className }: { className: string }) {
  const { t } = useTranslation('appShell')
  const { connection } = useAppConnection()
  const [open, setOpen] = React.useState(false)
  if (!canSetUpClaude() || !connection.apiKey) return null
  return (
    <>
      <button type="button" className={className} onClick={() => setOpen(true)}>
        <PlugIcon className="size-4" />
        <span className="hidden sm:inline">{t('claude.title')}</span>
      </button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t('claude.title')}</DialogTitle>
            <DialogDescription>{t('claude.description')}</DialogDescription>
          </DialogHeader>
          <Setup
            url={connection.baseUrl.replace(/\/+$/, '')}
            apiKey={connection.apiKey}
          />
        </DialogContent>
      </Dialog>
    </>
  )
}

function Setup({ url, apiKey }: { url: string; apiKey: string }) {
  const { t } = useTranslation('appShell')
  const [status, setStatus] = React.useState<ClaudeSetupReply>()
  const [result, setResult] = React.useState<ClaudeSetupReply>()
  const [busy, setBusy] = React.useState(false)

  React.useEffect(() => {
    let current = true
    askClaudeSetup({ action: 'status', url, apiKey }).then(
      (reply) => current && setStatus(reply),
      () => current && setStatus({ connected: false }),
    )
    return () => {
      current = false
    }
  }, [url, apiKey])

  async function connect() {
    setBusy(true)
    setResult(undefined)
    try {
      setResult(await askClaudeSetup({ action: 'connect', url, apiKey }))
    } catch (error) {
      setResult({ connected: false, detail: String(error) })
    } finally {
      setBusy(false)
    }
  }

  async function copy(command: string) {
    try {
      await copyTextToClipboard(command)
      toast.success(t('settings:toast.copied'))
    } catch {
      toast.error(t('settings:toast.copyFailed'))
    }
  }

  const connected = (result ?? status)?.connected
  const problem = result && !result.connected && PROBLEMS[result.status ?? 0]
  return (
    <div className="flex min-w-0 flex-col gap-6">
      <section className="space-y-2">
        <h3 className="font-medium">{t('claude.thisMac')}</h3>
        {connected ? (
          <p className="flex items-center gap-2" role="status">
            <CheckIcon className="size-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
            {t('claude.connected')}
          </p>
        ) : null}
        {result && !result.connected ? (
          <div role="alert" className="space-y-1 text-destructive">
            <p>{t(problem || 'claude.failed')}</p>
            {!problem && result.detail ? (
              <pre className="text-xs whitespace-pre-wrap break-words">
                {result.detail}
              </pre>
            ) : null}
          </div>
        ) : null}
        <Button
          variant={connected ? 'outline' : 'default'}
          disabled={busy || !status}
          onClick={() => void connect()}
        >
          {busy ? <LoaderCircleIcon className="size-4 animate-spin" /> : null}
          {t(
            busy
              ? 'claude.connecting'
              : connected
                ? 'claude.connectAgain'
                : 'claude.connect',
          )}
        </Button>
      </section>
      {status ? (
        <section className="space-y-2">
          <h3 className="font-medium">{t('claude.otherMac')}</h3>
          <p className="text-muted-foreground">
            {t(status.command ? 'claude.otherMacHint' : 'claude.onlyThisMac')}
          </p>
          {status.command ? (
            <Button
              variant="outline"
              onClick={() => void copy(status.command ?? '')}
            >
              <CopyIcon className="size-4" />
              {t('claude.copy')}
            </Button>
          ) : null}
        </section>
      ) : null}
    </div>
  )
}
