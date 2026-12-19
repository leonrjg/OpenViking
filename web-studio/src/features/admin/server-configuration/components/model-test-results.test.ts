import { expect, it } from 'vitest'
import { modelTestKey } from './model-test-results'

it('keeps a Wilkes probe across preview and invalidates it on connection edits', () => {
  const draft = {
    provider: 'wilkes',
    api_base: 'http://localhost',
    model: 'small',
    api_key: 'first',
  }
  const key = (config: Record<string, unknown>, fallback = {}) =>
    modelTestKey('embedding', 'dense', config, fallback)
  expect(key(draft)).toEqual(
    key({ ...draft, id: 'new' }, { dimension: 256, credentials: [draft] }),
  )
  for (const field of ['model', 'provider', 'api_base', 'api_key'])
    expect(key({ ...draft, [field]: 'changed' })).not.toEqual(key(draft))
})

it('tracks shared settings and ignores sibling models', () => {
  const config = { provider: 'openai', model: 'example' }
  const key = (fallback: Record<string, unknown>, thinking = false) =>
    modelTestKey('vlm', undefined, config, fallback, thinking)
  expect(key({})).toEqual(key({ credentials: [config] }))
  expect(key({})).not.toEqual(key({}, true))
  expect(key({})).not.toEqual(key({ api_base: 'https://example.org' }))
})
