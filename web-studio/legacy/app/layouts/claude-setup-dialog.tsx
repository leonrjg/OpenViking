import type { ModelConfig } from '#legacy/features/admin/server-configuration/lib/config-file-api'
import { Link, useRouterState } from '@tanstack/react-router'
import { useQuery } from '@tanstack/react-query'
import {
  createConfigFileApi,
  credentials,
  embeddingModes,
  object,
} from '#legacy/features/admin/server-configuration/lib/config-file-api'
import { useAppConnection } from '#legacy/features/connection/hooks/use-app-connection'
import {
  askClaudeSetup,
  canSetUpClaude,
} from '../../../src/features/connection/lib/claude-setup'
import type { ClaudeSetupReply } from '../../../src/features/connection/lib/claude-setup'
import { copyTextToClipboard } from '#legacy/shared/lib/clipboard'
import { Button } from '#legacy/shared/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '#legacy/shared/ui/dialog'
import {
  CheckIcon,
  XIcon,
  CopyIcon,
  LoaderCircleIcon,
  PlugIcon,
} from 'lucide-react'
import * as React from 'react'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'

const PROBLEMS: Record<number, string> = {
  10: 'claude.noClaude',
  11: 'claude.noNode',
  12: 'claude.noGit',
}

function useSetup() {
  const { connection, serverMode, identityScopeKey } = useAppConnection()
  const url = connection.baseUrl.replace(/\/+$/, '')
  const apiKey = connection.apiKey
  const enabled = canSetUpClaude() && Boolean(apiKey)
  const local =
    enabled && url === window.location.origin && Boolean(connection.adminApiKey)
  const status = useQuery({
    queryKey: ['claude-connected', identityScopeKey],
    enabled,
    queryFn: async () =>
      (await askClaudeSetup({ action: 'status', url, apiKey })).connected,
    retry: false,
  })
  const configuration = useQuery({
    queryKey: ['server-configuration', identityScopeKey],
    enabled: local,
    queryFn: () =>
      createConfigFileApi(connection, serverMode === 'trusted').get(),
    select: ({ models, restart_required }) => {
      const configured = (config: ModelConfig) =>
        credentials(config).some(
          (item) => item.model || item.model_name || config.model,
        )
      return {
        chat: configured(models.vlm.config),
        embedding: embeddingModes.some((mode) =>
          configured(object(models.embedding.config[mode])),
        ),
        restart: restart_required,
      }
    },
    retry: false,
  })
  return { enabled, local, status, models: configuration.data, connection }
}

export function GettingStarted() {
  return canSetUpClaude() ? <DesktopChecklist /> : null
}

function DesktopChecklist() {
  const { t } = useTranslation('appShell')
  const { local, status, models, connection } = useSetup()
  const key =
    'ov_studio_setup_' +
    JSON.stringify([connection.accountId, connection.userId])
  const [dismissed, setDismissed] = React.useState(
    () => localStorage.getItem(key) === 'dismissed',
  )
  const [visited, setVisited] = React.useState(
    () => localStorage.getItem(key) === 'visited',
  )
  const uri = 'viking://user/' + connection.userId + '/memories/'
  const browsing = useRouterState({
    select: (state) =>
      state.location.pathname === '/filesystem' &&
      String(state.location.search.uri ?? '').startsWith(uri),
  })
  React.useEffect(() => {
    if (local && browsing && !dismissed) {
      localStorage.setItem(key, 'visited')
      setVisited(true)
    }
  }, [browsing, local, key, dismissed])
  if (!local || dismissed) return null
  const step = (done: boolean | undefined, n: number) =>
    done ? (
      <CheckIcon
        className="size-4 text-emerald-600"
        aria-label={t('claude.done')}
      />
    ) : (
      <span className="grid size-5 place-items-center rounded-full bg-muted text-xs">
        {n}
      </span>
    )
  const style =
    'inline-flex items-center gap-1.5 rounded-md px-2 py-1 hover:bg-muted'
  return (
    <aside
      className="mx-3 mb-2 flex shrink-0 flex-wrap items-center gap-2 rounded-xl border bg-background px-3 py-2 text-sm"
      aria-label={t('claude.start')}
    >
      <strong className="font-semibold">{t('claude.start')}</strong>
      <Link className={style} to="/admin/configuration/server">
        {step(models?.chat && models.embedding && !models.restart, 1)}
        {t(models?.restart ? 'claude.restart' : 'claude.models')}
      </Link>
      <button
        className={style}
        onClick={() => window.dispatchEvent(new Event('openviking-claude'))}
      >
        {step(status.data, 2)}
        {t('claude.title')}
      </button>
      <Link className={style} to="/filesystem" search={{ uri }}>
        {step(visited, 3)}
        {t('claude.browse')}
      </Link>
      <button
        className="ml-auto rounded p-1 text-muted-foreground hover:bg-muted"
        aria-label={t('claude.dismiss')}
        onClick={() => {
          localStorage.setItem(key, 'dismissed')
          setDismissed(true)
        }}
      >
        <XIcon className="size-4" />
      </button>
    </aside>
  )
}

/** Connects Claude Code to the server and user that Studio is signed in to. */
export function ClaudeSetup({ className }: { className: string }) {
  return canSetUpClaude() ? <DesktopClaude className={className} /> : null
}

function DesktopClaude({ className }: { className: string }) {
  const { t } = useTranslation('appShell')
  const { connection, enabled, local, status, models } = useSetup()
  const [open, setOpen] = React.useState(false)
  React.useEffect(() => {
    const show = () => setOpen(true)
    window.addEventListener('openviking-claude', show)
    return () => window.removeEventListener('openviking-claude', show)
  }, [])
  if (!enabled) return null
  return (
    <>
      <button type="button" className={className} onClick={() => setOpen(true)}>
        {status.data ? (
          <CheckIcon
            className="size-4 text-emerald-600"
            aria-label={t('claude.connected')}
          />
        ) : (
          <PlugIcon className="size-4" />
        )}
        <span className="hidden sm:inline">{t('claude.title')}</span>
      </button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-h-[85vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>{t('claude.title')}</DialogTitle>
            <DialogDescription>{t('claude.description')}</DialogDescription>
          </DialogHeader>
          {local && (!models?.chat || !models.embedding || models.restart) && (
            <Link
              to="/admin/configuration/server"
              onClick={() => setOpen(false)}
              className="text-sm font-medium text-primary underline underline-offset-4"
            >
              {t(
                !models
                  ? 'claude.checkModels'
                  : models.restart
                    ? 'claude.restart'
                    : !models.chat && !models.embedding
                      ? 'claude.models'
                      : !models.chat
                        ? 'claude.chat'
                        : 'claude.embedding',
              )}
            </Link>
          )}
          <Setup
            onConnected={() => void status.refetch()}
            url={connection.baseUrl.replace(/\/+$/, '')}
            apiKey={connection.apiKey}
          />
        </DialogContent>
      </Dialog>
    </>
  )
}

function Setup({
  url,
  apiKey,
  onConnected,
}: {
  url: string
  apiKey: string
  onConnected: () => void
}) {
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
      onConnected()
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
        <section className="space-y-2 border-t pt-5">
          <h3 className="font-medium">{t('claude.otherMac')}</h3>
          <p className="text-muted-foreground">
            {t(status.command ? 'claude.otherMacHint' : 'claude.onlyThisMac')}
          </p>
          {status.command ? (
            <>
              <details>
                <summary className="cursor-pointer text-sm">
                  {t('claude.preview')}
                </summary>
                <pre className="mt-2 max-h-36 overflow-auto rounded-md bg-muted p-3 text-xs whitespace-pre-wrap break-all">
                  {status.command}
                </pre>
              </details>
              <Button
                variant="outline"
                onClick={() => void copy(status.command ?? '')}
              >
                <CopyIcon className="size-4" />
                {t('claude.copy')}
              </Button>
            </>
          ) : null}
        </section>
      ) : null}
    </div>
  )
}
