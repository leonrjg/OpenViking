import { createConfigFileApi } from '#legacy/features/admin/server-configuration/lib/config-file-api'
import { useAppConnection } from '#legacy/features/connection/hooks/use-app-connection'
import { Button } from '#legacy/shared/ui/button'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '#legacy/shared/ui/select'
import { useQuery } from '@tanstack/react-query'
import * as React from 'react'
import { useTranslation } from 'react-i18next'

/** Picks one of the embedding models installed in the Wilkes at `apiBase`. */
export function WilkesModelSelect({
  id,
  apiBase,
  apiKey,
  value,
  readOnly,
  onChange,
}: {
  id: string
  apiBase: unknown
  apiKey: unknown
  value: string | null
  readOnly: boolean
  onChange: (model: string | null) => void
}) {
  const { t } = useTranslation('settings')
  const { connection, serverMode } = useAppConnection()
  // Wait for a pause in typing before asking Wilkes.
  const [target, setTarget] = React.useState({ apiBase, apiKey })
  React.useEffect(() => {
    const timer = setTimeout(() => setTarget({ apiBase, apiKey }), 500)
    return () => clearTimeout(timer)
  }, [apiBase, apiKey])
  const query = useQuery({
    queryKey: ['wilkes-models', connection.baseUrl, target],
    queryFn: ({ signal }) =>
      createConfigFileApi(connection, serverMode === 'trusted').wilkesModels(
        { api_base: target.apiBase, api_key: target.apiKey },
        signal,
      ),
    retry: false,
    gcTime: 0,
  })
  const models = query.data?.models ?? []
  const options = models.map((model) => ({
    value: model.id,
    label: model.name,
  }))
  if (value && !models.some((model) => model.id === value))
    options.push({ value, label: value })
  const problem = query.isFetching
    ? null
    : query.data?.models
      ? models.length
        ? null
        : 'none'
      : query.data?.error === 'authentication_error'
        ? 'authentication_error'
        : query.data?.error === 'transient_network_error'
          ? 'network'
          : 'failed'
  return (
    <div className="grid gap-2">
      <Select
        value={value}
        disabled={readOnly || !options.length}
        required
        items={options}
        onValueChange={onChange}
      >
        <SelectTrigger id={id} className="h-10 w-full">
          <SelectValue placeholder={t('models.wilkes.choose')} />
        </SelectTrigger>
        <SelectContent align="start">
          {options.map((option) => (
            <SelectItem key={option.value} value={option.value}>
              {option.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      {problem ? (
        <div
          role="alert"
          className="flex items-start justify-between gap-3 text-xs text-destructive"
        >
          <span>{t(`models.wilkes.${problem}`)}</span>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => void query.refetch()}
          >
            {t('models.wilkes.retry')}
          </Button>
        </div>
      ) : (
        <p role="status" className="text-xs text-muted-foreground">
          {t(query.isFetching ? 'models.wilkes.loading' : 'models.wilkes.hint')}
        </p>
      )}
    </div>
  )
}
