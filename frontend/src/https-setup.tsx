import { useEffect, useState } from 'react'
import { useLocale } from './locale'
import { Card, Loading } from './ui'

const caPath = '/api/v1/settings/https/ca'
const platforms = ['iOS / iPadOS', 'Android', 'Windows', 'macOS', 'Linux'] as const
type Platform = typeof platforms[number]
type Certificate = { fingerprint: string; pemUrl: string; derUrl: string }
type SetupState = { status: 'loading' | 'missing' | 'error' } | { status: 'ready'; ca: Certificate }

export function HttpsSetup() {
  const { t } = useLocale()
  const [open, setOpen] = useState(false)
  return <Card title="HTTPS">
    <details className="disclosure" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>{t('Set up this device', 'Настроить это устройство')}</summary>
      {open && <CertificateSetup/>}
    </details>
  </Card>
}

function CertificateSetup() {
  const { t } = useLocale()
  const [state, setState] = useState<SetupState>({ status: 'loading' })
  const [attempt, setAttempt] = useState(0)
  const [platform, setPlatform] = useState<Platform>(platforms[0])
  const [copy, setCopy] = useState<'copied' | 'manual'>()

  useEffect(() => {
    const request = new AbortController()
    const urls: string[] = []
    async function load() {
      try {
        const response = await fetch(caPath, { signal: request.signal, cache: 'no-store', redirect: 'error' })
        if (response.status === 404) {
          setState({ status: 'missing' })
          return
        }
        if (!response.ok) throw new Error('Public CA unavailable')
        const pem = await response.arrayBuffer()
        if (pem.byteLength > 64 * 1024) throw new Error('Public CA exceeds size limit')
        const match = /^\s*-----BEGIN CERTIFICATE-----\s+([A-Za-z0-9+/=\s]+)-----END CERTIFICATE-----\s*$/.exec(new TextDecoder().decode(pem))
        if (!match) throw new Error('Expected one PEM certificate')
        const der = Uint8Array.from(atob(match[1].replace(/\s/g, '')), (char) => char.charCodeAt(0))
        if (der.length === 0 || der[0] !== 0x30) throw new Error('Invalid certificate encoding')
        const sha256 = await crypto.subtle.digest('SHA-256', der)
        const fingerprint = Array.from(new Uint8Array(sha256), (byte) => byte.toString(16).padStart(2, '0')).join(':').toUpperCase()
        if (request.signal.aborted) return
        const type = 'application/x-x509-ca-cert'
        urls.push(URL.createObjectURL(new Blob([pem], { type })), URL.createObjectURL(new Blob([der], { type })))
        setState({ status: 'ready', ca: { fingerprint, pemUrl: urls[0], derUrl: urls[1] } })
      } catch {
        if (!request.signal.aborted) setState({ status: 'error' })
      }
    }
    void load()
    return () => { request.abort(); urls.forEach((url) => URL.revokeObjectURL(url)) }
  }, [attempt])

  async function copyFingerprint(fingerprint: string) {
    try { await navigator.clipboard.writeText(fingerprint); setCopy('copied') }
    catch { setCopy('manual') }
  }

  return <div className="stack-small">
    <p>{t('For the first copy, use the public CA provided by the installer or download it on a trusted admin device and transfer it securely. Compare the SHA-256 fingerprint with the installer or administrator before confirming OS trust. Then reopen the panel at its configured HTTPS address.',
      'Первую копию возьмите у установщика или скачайте на доверенном устройстве администратора и передайте по защищённому каналу. Сверьте отпечаток SHA-256 с установщиком или администратором перед подтверждением доверия в системе. Затем снова откройте панель по её настроенному HTTPS-адресу.')}</p>
    {state.status === 'loading' && <Loading/>}
    {(state.status === 'missing' || state.status === 'error') && <div className="notice warn stack-small" role="alert">
      <p>{state.status === 'missing'
        ? t('No public CA is published. Ask the administrator for the installer’s CA.', 'Публичный CA не опубликован. Запросите у администратора сертификат установщика.')
        : t('The public CA could not be loaded. Check your admin session and try again.', 'Публичный CA загрузить не удалось. Проверьте сеанс администратора и повторите попытку.')}</p>
      <div><button onClick={() => { setState({ status: 'loading' }); setAttempt(attempt + 1) }}>{t('Retry', 'Повторить')}</button></div>
    </div>}
    {state.status === 'ready' && <>
      <div className="actions">
        <a className="inline-action" href={state.ca.derUrl} download="kvazar-ca.cer">{t('Download CA (.cer)', 'Скачать CA (.cer)')}</a>
        <a className="inline-action" href={state.ca.pemUrl} download="kvazar-ca.crt">{t('Download CA (.crt / PEM)', 'Скачать CA (.crt / PEM)')}</a>
      </div>
      <div><strong>{t('SHA-256 fingerprint', 'Отпечаток SHA-256')}</strong><br/><code>{state.ca.fingerprint}</code></div>
      <div><button onClick={() => void copyFingerprint(state.ca.fingerprint)}>{t('Copy fingerprint', 'Скопировать отпечаток')}</button></div>
      {copy && <small role="status">{copy === 'copied' ? t('Fingerprint copied.', 'Отпечаток скопирован.')
        : t('Select and copy the fingerprint above.', 'Выделите и скопируйте отпечаток выше.')}</small>}
    </>}
    <label>{t('Device platform', 'Платформа устройства')}
      <select value={platform} onChange={(event) => setPlatform(platforms.find((name) => name === event.target.value) ?? platforms[0])}>
        {platforms.map((name) => <option key={name}>{name}</option>)}
      </select>
    </label>
    <PlatformGuide platform={platform}/>
  </div>
}

function PlatformGuide({ platform }: { platform: Platform }) {
  const { t } = useLocale()
  switch (platform) {
    case 'iOS / iPadOS': return <ol className="steps">
      <li>{t('Open the .cer in Safari. In Settings, tap Profile Downloaded and confirm Install with your passcode.', 'Откройте .cer в Safari. В настройках выберите «Профиль загружен», нажмите «Установить» и подтвердите кодом устройства.')}</li>
      <li>{t('Separately, open Settings → General → About → Certificate Trust Settings. Under Enable Full Trust for Root Certificates, enable and confirm trust for the Kvazar CA.', 'Отдельно откройте «Настройки → Основные → Об этом устройстве → Доверие сертификатам». В разделе полного доверия корневым сертификатам включите доверие для Kvazar CA и подтвердите выбор.')}</li>
    </ol>
    case 'Android': return <ol className="steps">
      <li>{t('In Settings, find Install a certificate → CA certificate. Select the .cer and confirm the warning with your screen lock. Menu names vary by device.', 'В настройках найдите «Установить сертификат → Сертификат центра сертификации». Выберите .cer и подтвердите предупреждение кодом блокировки. Названия меню зависят от устройства.')}</li>
      <li>{t('Check the panel in your browser. Work profiles or managed browsers may block user CAs. Android apps can also use their own trust policy.', 'Проверьте панель в браузере. Рабочий профиль или управляемый браузер могут запрещать пользовательские CA. Приложения Android могут использовать свой список доверия.')}</li>
    </ol>
    case 'Windows': return <ol className="steps"><li>{t('Open the .cer → Install Certificate → Current User. Select Trusted Root Certification Authorities and confirm the trust prompt.', 'Откройте .cer → «Установить сертификат» → «Текущий пользователь». Выберите «Доверенные корневые центры сертификации» и подтвердите запрос доверия.')}</li></ol>
    case 'macOS': return <ol className="steps"><li>{t('Import the .cer into the login keychain in Keychain Access. Open the certificate, expand Trust, set Secure Sockets Layer (SSL) to Always Trust and confirm with macOS.', 'Импортируйте .cer в связку «Вход» приложения «Связка ключей». Откройте сертификат, разверните «Доверие», выберите «Всегда доверять» для SSL и подтвердите изменение в macOS.')}</li></ol>
    case 'Linux': return <ol className="steps">
      <li>{t('On Debian or Ubuntu, place the .crt in /usr/local/share/ca-certificates/ and run sudo update-ca-certificates. For another distribution, use its CA trust tool.', 'В Debian или Ubuntu поместите .crt в /usr/local/share/ca-certificates/ и выполните sudo update-ca-certificates. Для других дистрибутивов используйте их средства управления доверием.')}</li>
      <li>{t('If the browser uses its own store, import the .crt as a website CA under Authorities in its certificate manager. This can apply to Firefox and Chromium builds.', 'Если браузер использует собственное хранилище, импортируйте .crt в список центров сертификации и подтвердите доверие для сайтов. Это может потребоваться в Firefox и сборках Chromium.')}</li>
    </ol>
  }
}
