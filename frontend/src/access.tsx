import { useState, type FormEvent } from 'react'
import { Link, Navigate } from 'react-router-dom'
import { ApiError, asError, http, sessionValue } from './api'
import type { SafeError, Session, SetupState } from './contract'
import { Appearance, useLocale } from './locale'
import { Badge, ErrorNotice, LocalRecovery } from './ui'

export function validPassword(password: string) {
  const length = Array.from(password).length
  return length >= 12 && length <= 128 && new TextEncoder().encode(password).length <= 512
}
function PasswordFields({ single, current }: { single?: boolean; current?: boolean }) {
  const { t } = useLocale()
  return <>
    {current && <label>{t('Current password', 'Текущий пароль')}<input name="current" type="password" autoComplete="current-password" required/></label>}
    <label>{single ? t('Password', 'Пароль') : t('New password', 'Новый пароль')}
      <input name="password" type="password" autoComplete={single ? 'current-password' : 'new-password'} required
        aria-describedby={single ? undefined : 'password-hint'}/></label>
    {!single && <><small id="password-hint">{t('12–128 characters, up to 512 UTF-8 bytes.', '12–128 символов, до 512 байт UTF-8.')}</small>
      <label>{t('Confirm password', 'Подтверждение пароля')}<input name="confirm" type="password" autoComplete="new-password" required/></label></>}
  </>
}
export function Access({ state, onLogin, onRefresh, expired }: {
  state: SetupState; onLogin: (session: Session) => void; onRefresh: () => void; expired: boolean
}) {
  const { t } = useLocale()
  const [notice, setNotice] = useState('')
  const kind = state === 'READY' ? 'login' : state === 'UNINITIALIZED' ? 'setup' : 'recover'
  const title = kind === 'login' ? t('Sign in', 'Войти') : kind === 'setup' ? t('Create administrator', 'Создать администратора') : t('Recover administrator access', 'Восстановить доступ')
  return <div className="public-layout">
    <Navigate replace to={`/${kind}`}/>
    <main className="card stack access">
      <div className="row"><strong className="brand">Kvazar Gateway</strong><Appearance/></div>
      {window.location.protocol === 'https:'
        ? <div><Badge tone="good">{t('Trusted LAN HTTPS', 'Доверенный HTTPS в локальной сети')}</Badge></div>
        : <p className="notice warn" role="alert">{t('HTTP sends passwords, setup tokens and session data in cleartext. Use it only on a trusted LAN.', 'HTTP передаёт пароли, токены настройки и данные сеанса открытым текстом. Используйте его только в доверенной локальной сети.')}</p>}
      <h1>{title}</h1>
      {(expired || notice) && <p className="notice" role="status">{notice || t('Session expired. Sign in to resume.', 'Сеанс истёк. Войдите, чтобы продолжить.')}</p>}
      {kind === 'setup' && <p>{t('Get a one-time setup token from the local console. The token expires after 15 minutes.', 'Получите одноразовый токен настройки в локальной консоли. Токен действует 15 минут.')}</p>}
      {kind === 'recover' && <p>{t('Get a one-time recovery token from the local console. Sign-in is suspended until recovery is completed or cancelled.', 'Получите одноразовый токен восстановления в локальной консоли. Вход приостановлен до завершения или отмены восстановления.')}</p>}
      <AccessForm key={kind} kind={kind} title={title} onLogin={onLogin} onDone={() => {
        setNotice(kind === 'setup' ? t('Administrator created. Sign in to continue.', 'Администратор создан. Войдите, чтобы продолжить.') : t('Password saved. Sign in with the new password.', 'Пароль сохранён. Войдите с новым паролем.'))
        onRefresh()
      }}/>
      {kind === 'login' && <a href="#access-help" onClick={() => {
        const details = document.querySelector<HTMLDetailsElement>('#access-help details')
        if (details) details.open = true
      }}>{t('Recover administrator access', 'Восстановить доступ администратора')}</a>}
      <div id="access-help"><LocalRecovery/></div>
      <button onClick={onRefresh}>{t('Check access state', 'Проверить состояние доступа')}</button>
    </main>
  </div>
}

function AccessForm({ kind, title, onLogin, onDone }: {
  kind: 'login' | 'setup' | 'recover'; title: string; onLogin: (session: Session) => void; onDone: () => void
}) {
  const { t } = useLocale()
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<SafeError | null>(null)
  const [validation, setValidation] = useState(false)
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (pending) return
    const form = event.currentTarget
    const data = new FormData(form)
    const password = String(data.get('password') ?? '')
    const token = String(data.get('token') ?? '')
    const username = String(data.get('username') ?? '')
    if (kind !== 'login' && (!validPassword(password) || password !== data.get('confirm'))) { setValidation(true); return }
    form.querySelectorAll<HTMLInputElement>('input[type="password"]').forEach((input) => { input.value = '' })
    setPending(true); setError(null); setValidation(false)
    try {
      if (kind === 'login') onLogin(sessionValue(await http('/auth/login', { method: 'POST', body: { username, password } })))
      else if (kind === 'setup') await http('/auth/bootstrap', { method: 'POST', body: { token, username, password } })
      else await http('/auth/recover', { method: 'POST', body: { token, new_password: password } })
      form.reset()
      if (kind !== 'login') onDone()
    } catch (failure) { setError(asError(failure).safe) }
    finally { setPending(false) }
  }
  return <form className="stack" onSubmit={(event) => void submit(event)}>
    {kind !== 'login' && <label>{kind === 'setup' ? t('Setup token', 'Токен настройки') : t('Recovery token', 'Токен восстановления')}
      <input name="token" type="password" autoComplete="off" required maxLength={256}/></label>}
    {kind !== 'recover' && <label>{t('Username', 'Имя пользователя')}<input name="username" autoComplete="username" autoCapitalize="none"
      required pattern={kind === 'setup' ? '[A-Za-z0-9._\\-]{3,64}' : undefined} maxLength={64}/></label>}
    <PasswordFields single={kind === 'login'}/>
    {validation && <p role="alert" className="notice danger">{t('Check password length and confirmation.', 'Проверьте длину пароля и подтверждение.')}</p>}
    {error && <ErrorNotice error={error}/>}
    <div><button type="submit" className="primary" disabled={pending}>{pending ? t('Sending…', 'Отправка…') : kind === 'recover' ? t('Save new password', 'Сохранить новый пароль') : title}</button></div>
  </form>
}

export function PasswordChange({ mutate, onDone }: { mutate: (path: string, body: object) => Promise<unknown>; onDone: () => void }) {
  const { t } = useLocale()
  const [error, setError] = useState<SafeError | null>(null)
  const [pending, setPending] = useState(false)
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (pending) return
    const form = event.currentTarget
    const values = new FormData(form)
    const password = String(values.get('password') ?? '')
    if (!validPassword(password) || password !== values.get('confirm')) {
      setError(new ApiError({ code: 'INVALID_REQUEST', details: { field: 'new_password' } }, 400).safe); return
    }
    form.querySelectorAll<HTMLInputElement>('input[type="password"]').forEach((input) => { input.value = '' })
    setPending(true); setError(null)
    try { await mutate('/auth/password', { current_password: values.get('current'), new_password: password }); form.reset(); onDone() }
    catch (failure) { setError(asError(failure).safe) }
    finally { setPending(false) }
  }
  return <form className="card stack" onSubmit={(event) => void submit(event)}>
    <p>{t('Changing the password ends all sessions. Sign in again after saving.', 'Смена пароля завершит все сеансы. После сохранения войдите снова.')}</p>
    <PasswordFields current/>{error && <ErrorNotice error={error}/>}
    <div className="actions"><button className="primary" disabled={pending}>{t('Save new password', 'Сохранить новый пароль')}</button>
      <Link className="button" to="/account">{t('Cancel', 'Отмена')}</Link></div>
  </form>
}
