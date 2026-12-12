import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import type { Operation } from './contract'
import { inProgress, isId, isRecord } from './contract'
import { useCommand, useControl } from './control'
import { useLabels, useLocale } from './locale'
import { Badge, Card, ErrorNotice, Fact, Loading, RecoveryLink, When } from './ui'

export function Job({ operation, details = false }: { operation: Operation; details?: boolean }) {
  const { t } = useLocale()
  const label = useLabels()
  const tone = operation.state === 'SUCCEEDED' ? 'good' : operation.state === 'FAILED' ? 'danger' : 'warn'
  return <div className="stack-small">
    <div className="row"><strong>{label(operation.operation)}</strong><Badge tone={tone}>{label(operation.state)}</Badge></div>
    {operation.phase && <small>{label(operation.phase)}</small>}
    <small>{t('Last update', 'Последнее изменение')} <When value={operation.finished_at ?? operation.started_at ?? operation.submitted_at}/></small>
    {operation.error && (operation.error.code !== operation.state || operation.error.details) && <ErrorNotice error={operation.error}/>}
    {operation.recovery !== 'NONE' && <p className="notice warn">{label(operation.recovery)}</p>}
    {(operation.recovery === 'NEEDS_OPERATOR' || operation.state === 'UNKNOWN') && <RecoveryLink/>}
    {details && operation.state === 'SUCCEEDED' && <ReceiptEvidence operation={operation}/>}
    {details ? <code>{operation.operation_id}</code> : <Link to={`/operations/${operation.operation_id}`}>{t('View receipt', 'Открыть квитанцию')}</Link>}
  </div>
}

function ReceiptEvidence({ operation }: { operation: Operation }) {
  const { t } = useLocale()
  const label = useLabels()
  const result = operation.result
  if (!isRecord(result)) return null
  return <dl className="grid">
    {typeof result.effective_mode === 'string' && <Fact label={t('Mode at completion', 'Режим на момент завершения')}>{result.effective_mode}</Fact>}
    {isRecord(result.protection) && typeof result.protection.value === 'string' && <Fact label={t('Protection at completion', 'Защита на момент завершения')}>
      {label(result.protection.value)}{typeof result.protection.observed_at === 'string' && <small className="evidence-time"><When value={result.protection.observed_at}/></small>}</Fact>}
    {typeof result.active_generation_id === 'string' && <Fact label={t('Verified generation', 'Подтверждённое поколение')}><code>{result.active_generation_id}</code></Fact>}
    {result.client_route_action === 'RESTORE_UPSTREAM' && <Fact label={t('Client action', 'Действие на клиенте')}>
      <Link to="/network">{t('Restore the ordinary IPv4 gateway on the enrolled client and verify its connectivity.',
        'Восстановите обычный шлюз IPv4 на зарегистрированном клиенте и проверьте его доступ к сети.')}</Link></Fact>}
  </dl>
}
export function Operations() {
  const { t } = useLocale()
  const { id } = useParams()
  const { operations, track } = useControl()
  useEffect(() => { if (isId(id)) track(id) }, [id, track])
  if (id && !isId(id)) return <ErrorNotice error={{ code: 'NOT_FOUND' }}/>
  const items = id ? operations.filter((item) => item.id === id) : operations
  if (id && !items.length) return <Loading/>
  return <div className="stack">
    {id && <Link to="/operations">{t('All tracked operations', 'Все отслеживаемые операции')}</Link>}
    {items.length === 0 && <p className="notice">{t('No tracked operations', 'Нет отслеживаемых операций')}</p>}
    {items.map((item) => <Card title={t('Operation receipt', 'Квитанция операции')} key={item.id}>
      {item.receipt && <Job operation={item.receipt} details={!!id}/>}
      {item.error && <ErrorNotice error={item.error.safe}/>}
      {!item.receipt && !item.error && <Loading/>}
    </Card>)}
  </div>
}
export function CommandResult({ command }: { command: ReturnType<typeof useCommand> }) {
  const { t } = useLocale()
  return <>
    {command.sending && <p className="notice warn" role="status">{t('Submitting…', 'Отправка…')}</p>}
    {command.operation && <div className={`notice ${inProgress(command.operation) ? 'warn' : ''}`}><Job operation={command.operation}/></div>}
    {command.tracked && !command.operation && !command.tracked.error && <p className="notice warn" role="status">{t('Admitted. Retrieving the receipt…', 'Операция принята. Получаем квитанцию…')}</p>}
    {command.tracked?.error && <ErrorNotice error={command.tracked.error.safe}/>}
    {command.error && <ErrorNotice error={command.error.safe}/>}
    {command.uncertain && <div className="actions">
      <button disabled={command.sending} onClick={command.retry}>{t('Retry the same request', 'Повторить тот же запрос')}</button>
      <button disabled={command.sending} onClick={command.discard}>{t('Discard retry and recheck state', 'Отказаться от повтора и проверить состояние')}</button>
    </div>}
  </>
}
export function AnnounceOperation() {
  const { operations } = useControl()
  const label = useLabels()
  const [message, setMessage] = useState<{ operation: string; state: string }>()
  const recent = operations.find((item) => item.receipt)?.receipt
  const state = recent?.state
  const name = recent?.operation
  useEffect(() => { if (state && name) setMessage({ operation: name, state }) }, [state, name])
  return <div role="status" className="sr-only">{message && `${label(message.operation)} · ${label(message.state)}`}</div>
}
export const recentActive = (operation: Operation | undefined) => !operation || inProgress(operation)
