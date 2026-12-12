import { useEffect, useId, useRef, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import type { Observed, SafeError, Traffic } from './contract'
import { useLabels, useLocale } from './locale'
import { formatRate, formatSize } from './measurements'

export function Card({ title, children, className = '' }: { title: string; children: ReactNode; className?: string }) {
  return <section className={`card stack ${className}`}><h2>{title}</h2>{children}</section>
}
export function Fact({ label, children }: { label: string; children: ReactNode }) {
  return <div><dt>{label}</dt><dd>{children}</dd></div>
}
export function Badge({ children, tone = '' }: { children: ReactNode; tone?: '' | 'good' | 'warn' | 'danger' }) {
  return <span className={`badge ${tone}`}>{children}</span>
}
export function ErrorNotice({ error, retry }: { error: SafeError; retry?: () => void }) {
  const label = useLabels()
  const { t, number } = useLocale()
  return <div className="notice danger stack-small" role="alert">
    <strong>{label(error.code)}</strong>
    {label(error.code) !== error.code && <small><code>{error.code}</code></small>}
    {error.details?.field && <small><code>{error.details.field}</code> · {error.details.reason}</small>}
    {error.details?.reason_code && <small>{label(error.details.reason_code)}</small>}
    {error.details?.rollback_reason_code && <small>{t('Rollback', 'Откат')} · {label(error.details.rollback_reason_code)}</small>}
    {error.details?.retry_at
      ? <small>{t('Retry from', 'Повторить с')} <When value={error.details.retry_at}/></small>
      : error.retry_after_ms && <small>{t('Retry after', 'Повтор через')} {number(Math.ceil(error.retry_after_ms / 1000))} {t('s', 'с')}</small>}
    {error.request_id && <small>{t('Request ID', 'ID запроса')} <code>{error.request_id}</code></small>}
    {retry && <div><button onClick={retry}>{t('Retry', 'Повторить')}</button></div>}
  </div>
}
export function Loading() {
  const { t } = useLocale()
  return <p className="loading" role="status">{t('Loading…', 'Загрузка…')}</p>
}
export function When({ value }: { value: string | null }) {
  const { date } = useLocale()
  return value ? <time title={value} dateTime={value}>{date(value)}</time> : <>{date(null)}</>
}
export function Evidence<T>({ observation, children, time = true }: {
  observation: Observed<T>; children: (value: T) => ReactNode; time?: boolean
}) {
  const label = useLabels()
  if (observation.state === 'UNSUPPORTED' || observation.state === 'UNOBSERVED') return <span className="muted">{label(observation.state)}</span>
  if (observation.value === null) return <span className="muted">{label('UNOBSERVED')}</span>
  return <>{children(observation.value)}{(observation.state === 'STALE' || time) && <small className="evidence-time">
    {observation.state === 'STALE' && `${label('STALE')} · `}<When value={observation.observed_at}/></small>}</>
}
export function Measure({ bytes, unlimited = false }: { bytes: string | null; unlimited?: boolean }) {
  const { language, t } = useLocale()
  return <>{unlimited ? t('Unlimited', 'Без лимита') : formatSize(bytes, language)}</>
}
export function TrafficFacts({ value }: { value: Traffic }) {
  const { t, language } = useLocale()
  const scope = { XRAY: 'Xray', INTERFACE: t('Interface', 'Интерфейс'), GATEWAY_GUARD: t('Gateway guard', 'Защита шлюза') }
  return <div className="stack-small"><strong>{formatRate(value.rx_bps, language)} / {formatRate(value.tx_bps, language)} · {scope[value.scope]}</strong>
    <small><Measure bytes={value.rx_bytes}/> / <Measure bytes={value.tx_bytes}/></small>
    {value.reset_at && <small>{t('Reset', 'Сброс')} <When value={value.reset_at}/></small>}</div>
}
export function Action({ children, reason, onClick, className = '' }: {
  children: ReactNode; reason?: string; onClick: () => void; className?: string
}) {
  const explanation = useId()
  return <div className="action-item"><button className={className} type="button" aria-disabled={!!reason}
    aria-describedby={reason ? explanation : undefined} onClick={() => { if (!reason) onClick() }}>{children}</button>
    {reason && <small id={explanation} className="action-reason">{reason}</small>}</div>
}
export function Dialog({ title, children, onCancel }: { title: string; children: ReactNode; onCancel: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const cancel = useRef<HTMLButtonElement>(null)
  const { t } = useLocale()
  useEffect(() => {
    const active = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const element = dialog.current
    element?.showModal()
    cancel.current?.focus()
    return () => { element?.close(); if (active?.isConnected) active.focus() }
  }, [])
  return <dialog ref={dialog} aria-label={title} onCancel={(event) => { event.preventDefault(); onCancel() }}>
    <div className="stack"><h2>{title}</h2>{children}
      <div><button ref={cancel} onClick={onCancel} type="button">{t('Cancel', 'Отмена')}</button></div>
    </div>
  </dialog>
}
export function LocalRecovery() {
  const { t } = useLocale()
  return <details className="notice stack-small"><summary>{t('Local recovery and panel access', 'Локальное восстановление и доступ к панели')}</summary>
    <p>{t('Use the LAN URL provided by your administrator. If the address or HTTPS certificate was lost, restore the last working settings from the local console or trusted SSH.',
      'Используйте LAN-адрес, предоставленный администратором. Если адрес или сертификат HTTPS потерян, восстановите последние рабочие настройки через локальную консоль или доверенный SSH.')}</p>
    <p>{t('From the deployment checkout issue a token with the appropriate command. Setup and recovery tokens expire after 15 minutes.',
      'В рабочей копии развёртывания выпустите токен нужной командой. Токены настройки и восстановления действуют 15 минут.')}</p>
    <code>sudo bash scripts/web-auth.sh bootstrap-issue</code>
    <code>sudo bash scripts/web-auth.sh recovery-issue</code>
    <code>sudo bash scripts/web-auth.sh recovery-cancel</code>
    <p>{t('If the web database is lost, provision the administrator locally again. The native gateway has its own recovery path.',
      'При потере базы панели создайте администратора заново через локальную консоль. Для шлюза предусмотрено отдельное восстановление.')}</p>
  </details>
}
export function RecoveryLink() {
  const { t } = useLocale()
  return <Link to="/diagnostics#recovery">{t('Open recovery guidance', 'Открыть инструкцию по восстановлению')}</Link>
}
