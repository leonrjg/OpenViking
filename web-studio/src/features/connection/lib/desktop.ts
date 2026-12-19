import { useEffect } from 'react'
import { useTheme } from 'next-themes'
import { useNavigate } from '@tanstack/react-router'
import { canSetUpClaude } from './claude-setup'

export function useDesktopWindow(
  settingsPath: '/settings' | '/admin/settings',
) {
  const { resolvedTheme } = useTheme()
  const navigate = useNavigate()
  useEffect(() => {
    if (!canSetUpClaude()) return
    const settings = () => void navigate({ to: settingsPath })
    window.addEventListener('openviking-settings', settings)
    return () => window.removeEventListener('openviking-settings', settings)
  }, [navigate, settingsPath])
  useEffect(() => {
    if (resolvedTheme)
      window.webkit?.messageHandlers?.appearance?.postMessage(
        resolvedTheme === 'dark',
      )
  }, [resolvedTheme])
}
