import { useState } from 'react'
import { ApiError } from './api'
import { isId, isRecord } from './contract'
import { useCommand, useControl, useResource } from './control'
import { useLocale } from './locale'
import { CommandResult } from './operations'
import { Card, ErrorNotice, Loading } from './ui'

type Records = { revision: string; records: Record<string, string>; managed: Record<string, string> }
const path = '/network/dns-records'

const addresses = (value: unknown): value is Records['records'] => isRecord(value) && Object.values(value).every((ip) => typeof ip === 'string')

export function LocalDns({ listening }: { listening: boolean }) {
  const { t } = useLocale()
  const { reason, ready } = useControl()
  const available = !reason('dns.records')
  const list = useResource<Records>(available ? 'local-dns' : null, async (read, signal) => {
    const data = await read<unknown>(path, signal)
    if (!isRecord(data) || !isId(data.revision) || !addresses(data.records) || !addresses(data.managed)) {
      throw new ApiError({ code: 'INVALID_RESPONSE' }, 0)
    }
    return { revision: data.revision, records: data.records, managed: data.managed }
  })
  const command = useCommand()
  const [edit, setEdit] = useState<{ old?: string; hostname: string; address: string }>()
  const [remove, setRemove] = useState<string>()
  const [conflict, setConflict] = useState(false)
  const data = list.data
  if (!available) return null
  const blocked = !list.fresh || !ready || command.busy || command.uncertain || !!reason('dns.replace')
  function save() {
    if (!data || blocked) return
    let records = Object.fromEntries(Object.entries(data.records).filter(([name]) => !Object.hasOwn(data.managed, name)))
    if (edit) {
      const name = edit.hostname.trim().toLowerCase().replace(/\.$/, '')
      if (Object.hasOwn(data.managed, name) || (name !== edit.old && Object.hasOwn(records, name))) {
        setConflict(true)
        return
      }
      if (edit.old) delete records[edit.old]
      records = { ...records, [name]: edit.address.trim() }
    } else if (remove) delete records[remove]
    else return
    setConflict(false)
    void command.send({ path, method: 'PUT', body: { expected_revision: data.revision, records } }).then((sent) => {
      if (sent) { setEdit(undefined); setRemove(undefined) }
    })
  }
  return <Card title={t('Local DNS records', 'Локальные записи DNS')}>
    <p>{listening ? t('Clients using Kvazar LAN DNS receive these IPv4 answers locally.', 'Клиенты, использующие DNS Kvazar, получают эти адреса IPv4 локально.')
      : t('Records are saved. They will be served when Kvazar LAN DNS is ready.', 'Записи сохраняются и начнут работать, когда DNS Kvazar для LAN будет готов.')}</p>
    {list.loading && !data && <Loading/>}
    {list.error && <ErrorNotice error={list.error.safe} retry={list.retry}/>}
    {data && <>
      <ul className="plain-list stack-small">{Object.entries({ ...data.records, ...data.managed }).map(([name, ip]) => {
        const managed = Object.hasOwn(data.managed, name)
        return <li key={name} className="row"><code>{name} · {ip}</code>{managed ? <small>{t('Managed by panel', 'Управляется панелью')}</small> : <>
          <button disabled={blocked || !!edit || !!remove} onClick={() => setEdit({ old: name, hostname: name, address: ip })}>{t('Edit', 'Изменить')}</button>
          <button disabled={blocked || !!edit || !!remove} onClick={() => setRemove(name)}>{t('Delete', 'Удалить')}</button>
        </>}</li>
      })}</ul>
      {edit ? <form className="stack-small" onSubmit={(event) => { event.preventDefault(); save() }}>
        <label>{t('Hostname', 'Имя хоста')}<input required maxLength={254} value={edit.hostname} onChange={(event) => setEdit({ ...edit, hostname: event.target.value })}/></label>
        <label>{t('IPv4 address', 'Адрес IPv4')}<input required maxLength={15} value={edit.address} onChange={(event) => setEdit({ ...edit, address: event.target.value })}/></label>
        {conflict && <p role="alert">{t('This hostname already has a record.', 'Запись для этого имени уже существует.')}</p>}
        <div className="actions"><button disabled={blocked}>{t('Save record', 'Сохранить запись')}</button>
          <button type="button" onClick={() => { setEdit(undefined); setConflict(false) }}>{t('Cancel', 'Отмена')}</button></div>
      </form> : remove ? <div className="actions"><span>{t('Delete this DNS record?', 'Удалить эту запись DNS?')} <code>{remove}</code></span>
        <button disabled={blocked} onClick={save}>{t('Confirm deletion', 'Подтвердить удаление')}</button>
        <button onClick={() => setRemove(undefined)}>{t('Cancel', 'Отмена')}</button>
      </div> : <div><button disabled={blocked} onClick={() => setEdit({ hostname: '', address: '' })}>{t('Add record', 'Добавить запись')}</button></div>}
    </>}
    <CommandResult command={command}/>
  </Card>
}
