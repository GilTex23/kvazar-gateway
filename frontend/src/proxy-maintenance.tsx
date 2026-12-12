import { useId, useState, type ReactNode } from 'react'
import { ApiError, type Read } from './api'
import { isId, isRecord } from './contract'
import { useCommand, useControl, useResource } from './control'
import { useLabels, useLocale } from './locale'
import { CommandResult } from './operations'
import { Action, Dialog, ErrorNotice, When } from './ui'

const minimum = 300
const maximum = 30 * 86400
const maxTimes = 24
const timeFormat = /^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/

type DailySchedule = { timezone: string; times: string[] }
type Schedule = { revision: string; restart_interval_seconds: number; next_restart_at: string | null; daily_schedule?: DailySchedule }
type ScheduleChange = { daily_schedule: DailySchedule } | { restart_interval_seconds: 0 }

function validInterval(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && (value === 0 || (value >= minimum && value <= maximum))
}

async function loadSchedule(read: Read, signal: AbortSignal): Promise<Schedule> {
  const value = await read('/runtime/maintenance', signal)
  if (!isRecord(value) || !isId(value.revision) || !validInterval(value.restart_interval_seconds) ||
    !(value.next_restart_at === null || (typeof value.next_restart_at === 'string' && Number.isFinite(Date.parse(value.next_restart_at))))) {
    throw new ApiError({ code: 'INVALID_RESPONSE' }, 0)
  }
  const result = { revision: value.revision, restart_interval_seconds: value.restart_interval_seconds, next_restart_at: value.next_restart_at }
  const daily = value.daily_schedule
  if (daily === undefined) return result
  if (!isRecord(daily) || typeof daily.timezone !== 'string' || !Array.isArray(daily.times) || !daily.times.length ||
    !daily.times.every((time: unknown) => typeof time === 'string' && timeFormat.test(time))) {
    throw new ApiError({ code: 'INVALID_RESPONSE' }, 0)
  }
  return { ...result, daily_schedule: { timezone: daily.timezone, times: daily.times } }
}

function useIntervalLabel() {
  const { t, number } = useLocale()
  return (seconds: number) => {
    if (seconds === 0) return t('Off', 'Выключен')
    if (seconds % 3600 === 0) return `${number(seconds / 3600)} ${t('h', 'ч')}`
    if (seconds % 60 === 0) return `${number(seconds / 60)} ${t('min', 'мин')}`
    return `${number(seconds)} ${t('s', 'с')}`
  }
}

export function ProxyMaintenance() {
  const { t } = useLocale()
  const label = useLabels()
  const intervalLabel = useIntervalLabel()
  const { reason, ready, status } = useControl()
  const available = !reason('runtime.maintenance.get')
  const resource = useResource(available ? 'runtime-maintenance' : null, loadSchedule, true, 15_000)
  const command = useCommand()
  const [editing, setEditing] = useState<Schedule | null>(null)
  if (!available) return null

  const schedule = resource.data
  const title = t('Xray automatic restart', 'Автоперезапуск Xray')
  const editingReason = reason('runtime.maintenance.set') ?? (command.busy ? 'PENDING' :
    command.uncertain ? 'OUTCOME_UNKNOWN' : !ready || !resource.fresh ? 'STALE' : undefined)
  const actionHint = resource.loading && !schedule ? t('Loading…', 'Загрузка…') : editingReason && label(editingReason)
  const paused = status?.vpn_paused?.value === true
  const showTime = ready && resource.fresh && status?.runtime.value === 'READY' && !paused
  const next = paused
    ? t('VPN is paused', 'VPN приостановлен')
    : status?.runtime.value === 'STOPPED' ? t('Waiting for Xray to start', 'Ожидает запуска Xray')
      : t('Time unavailable', 'Время пока неизвестно')

  return <div className="action-item">
    <Action reason={actionHint} onClick={() => { if (schedule) setEditing(schedule) }}>{title}</Action>
    {schedule && <small className="muted">{schedule.daily_schedule
      ? `${t('Daily', 'Ежедневно')} · ${schedule.daily_schedule.times.join(', ')} · ${schedule.daily_schedule.timezone}`
      : intervalLabel(schedule.restart_interval_seconds)}</small>}
    {schedule && (schedule.daily_schedule || schedule.restart_interval_seconds > 0) && <small className="muted">
      {t('Next restart (estimated)', 'Следующий перезапуск (примерно)')} ·{' '}
      {showTime && schedule.next_restart_at ? <When value={schedule.next_restart_at}/> : next}
    </small>}
    {resource.error && <ErrorNotice error={resource.error.safe} retry={resource.retry}/>}
    {editing ? <MaintenanceDialog title={title} schedule={editing}
      disableSave={!ready || command.busy || command.uncertain || !resource.fresh || editing.revision !== schedule?.revision}
      changedElsewhere={resource.fresh && editing.revision !== schedule?.revision}
      onCancel={() => setEditing(null)}
      onSave={async (change) => {
        if (await command.send({ path: '/runtime/maintenance', method: 'PUT',
          body: { expected_revision: editing.revision, ...change } })) setEditing(null)
      }}>
      <CommandResult command={command}/>
    </MaintenanceDialog> : <CommandResult command={command}/>}
  </div>
}

function MaintenanceDialog({ title, schedule, disableSave, changedElsewhere, onCancel, onSave, children }: {
  title: string; schedule: Schedule; disableSave: boolean; changedElsewhere: boolean;
  onCancel: () => void; onSave: (change: ScheduleChange) => Promise<void>; children: ReactNode
}) {
  const { t } = useLocale()
  const zonesId = useId()
  const [enabled, setEnabled] = useState(!!schedule.daily_schedule || schedule.restart_interval_seconds > 0)
  const [timezone, setTimezone] = useState(schedule.daily_schedule?.timezone ?? Intl.DateTimeFormat().resolvedOptions().timeZone ?? 'UTC')
  const [times, setTimes] = useState((schedule.daily_schedule?.times ?? ['00:00']).map((value, id) => ({ id, value })))
  const distinct = new Set(times.map(({ value }) => value))
  const valid = !enabled || (timezone.trim().length > 0 && times.length === distinct.size &&
    times.every(({ value }) => timeFormat.test(value)))
  return <Dialog title={title} onCancel={onCancel}>
    <form className="stack" onSubmit={(event) => {
      event.preventDefault()
      if (valid && !disableSave) void onSave(enabled
        ? { daily_schedule: { timezone: timezone.trim(), times: [...distinct].sort() } }
        : { restart_interval_seconds: 0 })
    }}>
      <label className="row"><input type="checkbox" checked={enabled} onChange={(event) => setEnabled(event.currentTarget.checked)}/>
        {t('Daily schedule', 'Ежедневное расписание')}</label>
      {enabled && <>
        <label>{t('Time zone', 'Часовой пояс')}
          <input required value={timezone} maxLength={64} list={zonesId} onChange={(event) => setTimezone(event.currentTarget.value)}/>
        </label>
        <datalist id={zonesId}>
          <option value="UTC"/>
          {Intl.supportedValuesOf?.('timeZone').map((zone) => <option key={zone} value={zone}/>)}
        </datalist>
        {times.map(({ id, value }, index) => <div className="row" key={id}>
          <label>{t('Restart time', 'Время перезапуска')} {index + 1}
            <input type="time" required value={value}
              onChange={(event) => {
                const next = event.currentTarget.value
                setTimes((current) => current.map((item) => item.id === id ? { id, value: next } : item))
              }}/>
          </label>
          {times.length > 1 && <button type="button" onClick={() => setTimes((current) => current.filter((item) => item.id !== id))}
            aria-label={`${t('Remove restart time', 'Удалить время перезапуска')} ${index + 1}`}>{t('Remove', 'Удалить')}</button>}
        </div>)}
        <div><button type="button" disabled={times.length >= maxTimes}
          onClick={() => setTimes((current) => [...current, { id: Math.max(...current.map(({ id }) => id)) + 1, value: '' }])}>
          {t('Add time', 'Добавить время')}
        </button></div>
        {times.length !== distinct.size && <p className="notice warn" role="status">{t('Choose distinct times.', 'Укажите разное время для каждого запуска.')}</p>}
      </>}
      {schedule.restart_interval_seconds > 0 && <p className="muted">{t('The current interval stays active until you save.',
        'Текущий интервал действует до сохранения.')}</p>}
      {changedElsewhere && <p className="notice warn" role="status">{t('Gateway configuration changed. Reopen this dialog before saving.',
        'Конфигурация шлюза изменилась. Перед сохранением откройте это окно заново.')}</p>}
      <div><button className="primary" type="submit" disabled={!valid || disableSave}>{t('Save', 'Сохранить')}</button></div>
    </form>
    {children}
  </Dialog>
}
