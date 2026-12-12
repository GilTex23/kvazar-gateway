import { useCallback, useEffect, useRef, useState, type ComponentProps } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter, Link, NavLink, Navigate, Route, Routes, useLocation } from 'react-router-dom'
import { Access, PasswordChange } from './access'
import { Account, Diagnostics, Monitoring, Settings, Updates } from './admin'
import { asError, http, sessionValue, setupState } from './api'
import { Catalog } from './catalog'
import { Connection } from './connection'
import { Icon } from './icons'
import type { Session, SetupState } from './contract'
import { ControlProvider, useControl } from './control'
import { Appearance, LocaleProvider, useLocale } from './locale'
import { Devices } from './devices'
import { Network } from './network'
import { AnnounceOperation, Operations, recentActive } from './operations'
import { Onboarding, Overview } from './overview'
import { Routing } from './routing'
import { Subscriptions } from './subscriptions'
import { Badge, ErrorNotice, Loading, LocalRecovery, When } from './ui'
import './styles.css'

const publicPaths = ['/setup', '/login', '/recover']
const home = ['/', 'Overview', 'Обзор', 'overview'] as const
const devices = ['/devices', 'Devices', 'Устройства', 'devices'] as const
const network = ['/network', 'Network', 'Сеть', 'network'] as const
const more = ['/more', 'More', 'Ещё', 'more'] as const
type NavPage = readonly [path: string, en: string, ru: string, icon: ComponentProps<typeof Icon>['name']]
const sections: { names: readonly [string, string]; pages: readonly NavPage[] }[] = [
  { names: ['Home network', 'Домашняя сеть'], pages: [home, devices, network] },
  { names: ['VPN', 'VPN'], pages: [
    ['/connection', 'Connection', 'Подключение', 'connection'], ['/subscriptions', 'Subscriptions', 'Подписки', 'subscriptions'],
    ['/catalog', 'Servers & profiles', 'Серверы и профили', 'layers'], ['/routing', 'Routing', 'Маршруты', 'routing'],
  ] },
  { names: ['System', 'Система'], pages: [
    ['/updates', 'Updates', 'Обновления', 'updates'], ['/diagnostics', 'Diagnostics', 'Диагностика', 'diagnostics'],
    ['/monitoring', 'Monitoring', 'Мониторинг', 'monitoring'], ['/settings', 'Settings', 'Настройки', 'settings'],
  ] },
]
const utility = [
  ['/operations', 'Operations', 'Операции'], ['/account/password', 'Change password', 'Изменить пароль'], ['/account', 'Account', 'Учётная запись'],
  ['/onboarding', 'Set up the first connection', 'Настроить первое подключение'], more,
]
const destinations = [...sections.flatMap((section) => section.pages), ...utility]

function AuthGate() {
  const { t } = useLocale()
  const location = useLocation()
  const locationRef = useRef(location)
  locationRef.current = location
  const returnTo = useRef(!publicPaths.includes(location.pathname) && location.pathname !== '/' ? location.pathname + location.search + location.hash : null)
  const ids = useRef(new Set<string>())
  const [session, setSession] = useState<Session | null>(null)
  const [state, setState] = useState<SetupState>()
  const [error, setError] = useState<ReturnType<typeof asError>>()
  const [expired, setExpired] = useState(false)
  const [reload, setReload] = useState(0)
  const refresh = () => setReload((count) => count + 1)
  const invalidateSession = useCallback((unexpected: boolean) => {
    const active = locationRef.current
    returnTo.current = unexpected ? active.pathname + active.search + active.hash : null
    if (!unexpected) ids.current.clear()
    setExpired(unexpected); setSession(null); setState(undefined); setReload((count) => count + 1)
  }, [])
  const onExpired = useCallback(() => invalidateSession(true), [invalidateSession])
  const canConnect = window.location.protocol === 'http:' ||
    (window.location.protocol === 'https:' && window.isSecureContext)
  useEffect(() => {
    if (!canConnect) return
    const controller = new AbortController()
    async function resolve() {
      try {
        const setup = await setupState(controller.signal)
        if (controller.signal.aborted) return
        setError(undefined)
        if (setup === 'READY') {
          try {
            const details = sessionValue(await http('/auth/session', undefined, { signal: controller.signal }))
            if (!controller.signal.aborted) { setSession(details); setExpired(false); return }
          } catch (failure) { if (asError(failure).safe.code !== 'AUTH_REQUIRED') throw failure }
        }
        if (!controller.signal.aborted) { setSession(null); setState(setup) }
      } catch (failure) { if (!controller.signal.aborted) setError(asError(failure)) }
    }
    void resolve()
    return () => controller.abort()
  }, [reload, canConnect])

  if (!canConnect) return <main className="public-layout"><div className="card stack">
    <h1>Kvazar Gateway</h1><p>{t('Open the trusted LAN HTTPS address.', 'Откройте доверенный HTTPS-адрес в локальной сети.')}</p><Appearance/><LocalRecovery/>
  </div></main>
  if (session) return <ControlProvider initialSession={session} ids={ids.current} onExpired={onExpired}>
    <Shell returnTo={returnTo.current} onLogout={() => invalidateSession(false)}/>
  </ControlProvider>
  if (error) return <main className="public-layout"><div className="card stack"><Appearance/><ErrorNotice error={error.safe} retry={refresh}/><LocalRecovery/></div></main>
  if (!state) return <main className="public-layout"><Loading/></main>
  return <Access state={state} expired={expired} onRefresh={refresh} onLogin={(signedIn) => {
    setSession(signedIn); setExpired(false)
  }}/>
}

function NavigationGroups({ onSelect }: { onSelect?: () => void }) {
  const { t } = useLocale()
  return <nav className="navigation" aria-label={t('Primary navigation', 'Основная навигация')}>
    {sections.map(({ names, pages }) => <div key={names[0]} className="nav-group"><h2>{t(names[0], names[1])}</h2>
      {pages.map(([path, en, ru, icon]) => <NavLink key={path} to={path} end={path === '/'} onClick={onSelect}>
        <span className="nav-label"><Icon name={icon}/><span>{t(en, ru)}</span></span><span className="nav-chevron" aria-hidden="true"/>
      </NavLink>)}</div>)}
  </nav>
}
function More() {
  const { t } = useLocale()
  return <div className="stack"><NavigationGroups/><div className="actions">
    <Link className="button" to="/operations">{t('Operations', 'Операции')}</Link><Link className="button" to="/account">{t('Account', 'Учётная запись')}</Link>
    <Link className="button" to="/onboarding">{t('Set up the first connection', 'Настроить первое подключение')}</Link></div></div>
}
function Landing() {
  const { status, statusError } = useControl()
  if (statusError) return <Navigate to="/" replace/>
  if (!status) return <Loading/>
  return <Navigate to={status.host.mode === 'TEST' && status.selection.mode === 'DISABLED' ? '/onboarding' : '/'} replace/>
}
function ChangePassword({ onLogout }: { onLogout: () => void }) {
  const { authWrite } = useControl()
  return <PasswordChange mutate={authWrite} onDone={onLogout}/>
}

function Wordmark({ onClick }: { onClick?: () => void }) {
  return <Link className="rail-wordmark" aria-label="Kvazar Gateway" to="/" onClick={onClick}>
    <span className="wordmark-mark" aria-hidden="true">K</span><span className="wordmark-name"><strong>Kvazar</strong><small>Gateway</small></span>
  </Link>
}

function Shell({ onLogout, returnTo }: { onLogout: () => void; returnTo: string | null }) {
  const { t } = useLocale()
  const { status, statusError, ready, retryStatus, operations } = useControl()
  const { pathname, hash } = useLocation()
  const [expanded, setExpanded] = useState(false)
  const focusHeading = useRef<HTMLHeadingElement>(null)
  const current = destinations.find(([path]) => pathname === path) ?? destinations.find(([path]) => path !== '/' && pathname.startsWith(`${path}/`))
  const title = current ? t(current[1], current[2]) : t('Overview', 'Обзор')
  const active = operations.filter((item) => !item.error && recentActive(item.receipt)).length
  useEffect(() => {
    document.title = `${title} · Kvazar Gateway`
  }, [title])
  useEffect(() => {
    if (hash) {
      const target = document.getElementById(hash.slice(1))
      const details = target?.querySelector<HTMLDetailsElement>('details')
      if (hash === '#recovery' && details) details.open = true
      const heading = target?.querySelector<HTMLElement>('summary, h2, h3')
      if (heading) {
        heading.tabIndex = -1
        heading.focus({ preventScroll: true })
        target?.scrollIntoView()
        return
      }
    }
    focusHeading.current?.focus()
    window.scrollTo(0, 0)
  }, [pathname, hash])
  return <div className={`app ${expanded ? 'rail-open' : ''}`}>
    <a className="skip" href="#content">{t('Skip to content', 'Перейти к содержимому')}</a>
    <aside className="rail" id="rail-menu"><Wordmark onClick={() => setExpanded(false)}/><NavigationGroups onSelect={() => setExpanded(false)}/></aside>
    <div className="app-body">
      <header className="top">
        <div className="actions">
          <div className="compact-brand"><Wordmark/></div>
          <button className="rail-toggle" aria-expanded={expanded} aria-controls="rail-menu" onClick={() => setExpanded(!expanded)}>{t('Menu', 'Меню')}</button>
          <span className="context">Kvazar Gateway <Icon name="chevron"/> {title}</span>
        </div>
        <div className="utilities">
          <NavLink className="button" to="/operations">{t('Operations', 'Операции')}{active > 0 && <Badge tone="warn">{active}</Badge>}</NavLink>
          <NavLink className="button desktop-account" to="/account">{t('Account', 'Учётная запись')}</NavLink><Appearance/>
        </div>
      </header>
      <main className="app-content stack" id="content" tabIndex={-1}>
      <h1 ref={focusHeading} tabIndex={-1}>{title}</h1>
      {statusError && <ErrorNotice error={statusError.safe} retry={retryStatus}/>}
      {status && !ready && <div className="notice warn">{t('Stale · last gateway observation', 'Данные устарели · последнее наблюдение')} <When value={status.observed_at}/></div>}
      <AnnounceOperation/>
      <Routes>
        <Route index element={<Overview/>}/><Route path="welcome" element={<Landing/>}/>
        {publicPaths.map((path) => <Route key={path} path={path} element={returnTo ? <Navigate to={returnTo} replace/> : <Landing/>}/>)}
        <Route path="onboarding" element={<Onboarding/>}/><Route path="connection" element={<Connection/>}/>
        <Route path="subscriptions" element={<Subscriptions/>}/><Route path="subscriptions/:id" element={<Subscriptions/>}/>
        <Route path="catalog" element={<Catalog/>}/><Route path="routing" element={<Routing/>}/><Route path="devices" element={<Devices/>}/>
        <Route path="network" element={<Network/>}/><Route path="diagnostics" element={<Diagnostics/>}/>
        <Route path="monitoring" element={<Monitoring/>}/><Route path="updates" element={<Updates/>}/><Route path="settings" element={<Settings/>}/>
        <Route path="operations" element={<Operations/>}/><Route path="operations/:id" element={<Operations/>}/>
        <Route path="account" element={<Account onLogout={onLogout}/>}/><Route path="account/password" element={<ChangePassword onLogout={onLogout}/>}/>
        <Route path="more" element={<More/>}/><Route path="*" element={<Navigate to="/" replace/>}/>
      </Routes>
      </main>
    </div>
    <nav className="mobile-nav" aria-label={t('Phone navigation', 'Навигация телефона')}>
      {[home, devices, network, more].map(([path, en, ru, icon]) =>
        <NavLink key={path} to={path} end className={({ isActive }) => isActive ||
          (path === '/more' && ![home[0], devices[0], network[0]].some((entry) => entry === pathname)) ? 'active' : undefined}>
          <Icon name={icon}/>{t(en, ru)}
        </NavLink>)}
    </nav>
  </div>
}

const mount = document.getElementById('root')
if (mount) createRoot(mount).render(<BrowserRouter><LocaleProvider><AuthGate/></LocaleProvider></BrowserRouter>)
