import { createContext, useContext, useEffect, useState, type ReactNode } from 'react'

type Language = 'en' | 'ru'
type Theme = 'LIGHT' | 'DARK' | 'SYSTEM'
type Locale = { language: Language; theme: Theme; setLanguage: (language: Language) => void; setTheme: (theme: Theme) => void;
  t: (en: string, ru: string) => string; date: (value: string | null) => string; number: (value: number | bigint) => string }
const Context = createContext<Locale | null>(null)
function read(key: string) {
  try { return localStorage.getItem(`kvazar.${key}`) } catch { return null }
}
function persist(key: string, value: string) {
  try { localStorage.setItem(`kvazar.${key}`, value) } catch { /* Preferences still work for this tab. */ }
}
export function LocaleProvider({ children }: { children: ReactNode }) {
  const [language, setLanguage] = useState<Language>(() => read('language') === 'ru' ? 'ru' : 'en')
  const [theme, setTheme] = useState<Theme>(() => {
    const saved = read('theme')
    return saved === 'LIGHT' || saved === 'SYSTEM' ? saved : 'DARK'
  })
  useEffect(() => { document.documentElement.lang = language; persist('language', language) }, [language])
  useEffect(() => { document.documentElement.dataset.theme = theme; persist('theme', theme) }, [theme])
  const locale = language === 'ru' ? 'ru-RU' : 'en-GB'
  const dateFormat = new Intl.DateTimeFormat(locale, { year: 'numeric', month: 'short', day: 'numeric',
    hour: '2-digit', minute: '2-digit', second: '2-digit', timeZoneName: 'shortOffset' })
  const t = (en: string, ru: string) => language === 'ru' ? ru : en
  return <Context.Provider value={{ language, theme, setLanguage, setTheme, t,
    date: (date) => date && Number.isFinite(Date.parse(date)) ? dateFormat.format(new Date(date)) : t('No observation', 'Нет данных наблюдения'),
    number: (number) => new Intl.NumberFormat(locale).format(number),
  }}>{children}</Context.Provider>
}
export function useLocale() {
  const locale = useContext(Context)
  if (!locale) throw new Error('Locale provider is required')
  return locale
}
export function Appearance() {
  const { t, language, setLanguage, theme, setTheme } = useLocale()
  return <div className="appearance">
    <select aria-label={t('Language', 'Язык')} value={language} onChange={(event) => setLanguage(event.target.value === 'ru' ? 'ru' : 'en')}>
      <option value="en">EN</option><option value="ru">RU</option>
    </select>
    <select aria-label={t('Theme', 'Тема')} value={theme} onChange={(event) => {
      const value = event.target.value
      setTheme(value === 'SYSTEM' || value === 'LIGHT' ? value : 'DARK')
    }}>
      <option value="DARK">{t('Dark', 'Тёмная')}</option><option value="LIGHT">{t('Light', 'Светлая')}</option>
      <option value="SYSTEM">{t('System', 'Системная')}</option>
    </select>
  </div>
}

const codes: Record<string, readonly [string, string]> = {
  AVAILABLE: ['Available', 'Доступно'], STALE: ['Stale', 'Данные устарели'],
  UNOBSERVED: ['No observation', 'Нет данных наблюдения'], UNSUPPORTED: ['Unsupported', 'Не поддерживается'],
  ACTIVE: ['Active', 'Работает'], INACTIVE: ['Inactive', 'Остановлена'],
  ACTIVATING: ['Starting', 'Запускается'], DEACTIVATING: ['Stopping', 'Останавливается'],
  UNAVAILABLE: ['Availability unreported', 'Доступность не подтверждена'], UNKNOWN: ['Outcome unknown', 'Результат неизвестен'],
  STOPPED: ['Stopped', 'Остановлен'], STARTING: ['Starting', 'Запускается'], READY: ['Ready', 'Готов'],
  DEGRADED: ['Degraded', 'Работа нарушена'], VERIFIED: ['Verified', 'Подтверждён'], TRANSITIONING: ['Changing mode', 'Смена режима'],
  GUARDED: ['Guard verified', 'Защита подтверждена'], INTERCEPTING: ['Interception verified', 'Перехват подтверждён'],
  UNVERIFIED: ['Protection unverified', 'Защита не подтверждена'], OFF: ['Off', 'Выключена'],
  PENDING: ['Queued', 'В очереди'], RUNNING: ['Applying', 'Применяется'], SUCCEEDED: ['Succeeded', 'Выполнено'],
  FAILED: ['Failed', 'Ошибка'], SUPERSEDED: ['Superseded', 'Заменена другой операцией'],
  PREVIOUS_APPROVED: ['Previous approved generation restored', 'Предыдущее одобренное поколение восстановлено'],
  NEEDS_OPERATOR: ['Local administrator action required', 'Требуется действие администратора на хосте'],
  PROVIDER_PROFILE: ['Provider Profile', 'Профиль провайдера'], MANUAL: ['Manual', 'Вручную'],
  GATEWAY_AUTO: ['Gateway Auto', 'Автовыбор шлюза'], DISABLED: ['Disabled', 'Отключено'],
  NEW: ['New', 'Новая'], TEMPORARY_FAILURE: ['Temporary refresh failure', 'Временная ошибка обновления'],
  DENIED: ['Access denied by provider', 'Провайдер подтвердил отказ в доступе'], EXPIRED: ['Subscription expired', 'Подписка истекла'],
  LEASE_EXPIRED: ['Cached access expired', 'Срок использования кэша истёк'], EMPTY: ['No profiles returned', 'Профили не получены'],
  NATIVE_GAP: ['Native support required', 'Требуется поддержка агента'], MODE_RESTRICTED: ['Unavailable in this mode', 'Недоступно в этом режиме'],
  VERIFICATION_REQUIRED: ['Verification required', 'Требуется проверка'], HOST_SETUP_REQUIRED: ['Register the native host first', 'Сначала зарегистрируйте хост'],
  LATER_STAGE: ['Planned for a later stage', 'Запланировано на дальнейший этап'],
  NATIVE_UNAVAILABLE: ['Agent unavailable', 'Агент недоступен'], TRANSPORT_UNAVAILABLE: ['Panel API unreachable', 'API панели недоступен'],
  REVISION_CONFLICT: ['Configuration changed. Reload and review your draft.', 'Конфигурация изменилась. Обновите данные и проверьте черновик.'],
  NATIVE_BUSY: ['Agent busy. Try again after the indicated delay.', 'Агент занят. Повторите после указанной задержки.'],
  STOP_RESERVE_EXHAUSTED: ['The Stop reserve is full until a retained receipt expires.', 'Резерв Stop заполнен до истечения срока хранения квитанции.'],
  STOP_PENDING: ['A Stop operation is already queued', 'Остановка уже поставлена в очередь'],
  PLAN_EXPIRED: ['Plan expired. Prepare and review a new plan.', 'План истёк. Подготовьте и проверьте новый план.'],
  CONFIRMATION_REQUIRED: ['Prepare a new plan in this session.', 'Подготовьте новый план в текущем сеансе.'],
  RUNTIME_NOT_STOPPED: ['Verified stopped runtime required', 'Требуется подтверждённая остановка'],
  HOST_MODE_CONFLICT: ['The host mode changed or cannot use this transition.', 'Режим хоста изменился или переход недоступен.'],
  NETWORK_CONFLICT: ['The agent rejected this network configuration.', 'Агент отклонил сетевую конфигурацию.'],
  OWNERSHIP_CONFLICT: ['Native objects need local review.', 'Требуется локальная проверка объектов агента.'],
  GUARD_UNVERIFIED: ['Gateway protection is unverified', 'Защита шлюза не подтверждена'],
  IPV4_ONLY: ['IPv4 only. Verify DNS and IPv6 separately.', 'Только IPv4. Проверьте DNS и IPv6 отдельно.'],
  ENABLED: ['Enabled', 'Включено'], DIRECT: ['DIRECT', 'DIRECT'],
  RESTORE_UPSTREAM_FIRST: ['Restore and verify the upstream router on affected clients first.', 'Сначала восстановите и проверьте шлюз через роутер на затронутых клиентах.'],
  DHCPV4_MUST_BE_DISABLED: ['Disable Kvazar DHCPv4 before removing the gateway guard.', 'Перед снятием защиты отключите DHCPv4 Kvazar.'],
  CONFIRM_ROUTER_DHCP_DISABLED: ['Disable the other DHCPv4 server and confirm before continuing.', 'Отключите другой DHCPv4-сервер и подтвердите это.'],
  DHCPV4_SERVER_CONFLICT: ['A DHCPv4 server is still active. Check the router and other DHCP servers on this LAN.', 'DHCPv4-сервер всё ещё активен. Проверьте роутер и другие серверы этой LAN.'],
  DHCPV4_CONFIGURATION_REQUIRED: ['Save the DHCPv4 settings first.', 'Сначала сохраните настройки DHCPv4.'],
  DHCPV4_INVALID_CONFIGURATION: ['Check the pool, DNS addresses, lease duration and reservations.', 'Проверьте пул, DNS, срок аренды и резервации.'],
  DHCPV4_PACKAGE_REQUIRED: ['Install Debian dnsmasq-base on the host.', 'Установите на хосте пакет Debian dnsmasq-base.'],
  HOST_PREPARATION_FAILED: ['Check the LAN values, Armbian Netplan configuration, and package availability. Refresh before retrying.', 'Проверьте значения LAN, настройки Netplan Armbian и доступность пакета. Обновите состояние перед повтором.'],
  HOST_STATIC_VALIDATION_FAILED: ['Static IPv4 readback failed. Keep router DHCP enabled and check the restored network.', 'Проверка статического IPv4 не прошла. Оставьте DHCP роутера включённым и проверьте восстановленную сеть.'],
  HOST_NETWORK_UNVERIFIED: ['Could not verify the current IPv4 route or host DNS.', 'Не удалось проверить текущий маршрут IPv4 или DNS хоста.'],
  HOST_ROLLBACK_FAILED: ['Automatic rollback is retrying. Keep router DHCP enabled and use the local console to check the host if needed.', 'Автоматический откат повторяется. Оставьте DHCP роутера включённым. При необходимости проверьте хост через локальную консоль.'],
  HOST_RECOVERY_UNVERIFIED: ['Network recovery is unverified. Keep router DHCP enabled and check the host lease, default route and link DNS.', 'Восстановление сети пока не подтверждено. Оставьте DHCP роутера включённым и проверьте аренду хоста, маршрут по умолчанию и DNS интерфейса.'],
  HOST_PREPARATION_PENDING: ['Finish or wait for the host IPv4 rollback first.', 'Сначала завершите подготовку IPv4 хоста или дождитесь отката.'],
  RESTORE_ROUTER_DHCP_FIRST: ['Restore router DHCPv4 and verify a router lease before restoring the host.', 'Сначала восстановите DHCPv4 на роутере и проверьте аренду от роутера.'],
  DHCPV4_CHECK_HOST: ['Check LAN guard state and the DHCPv4 service on the host.', 'Проверьте защиту LAN и службу DHCPv4 на хосте.'],
  DHCPV4_UNIT_START_FAILED: ['Systemd could not enable and start the Kvazar DHCPv4 service. Check the service journal.', 'Systemd не смог включить и запустить DHCPv4 Kvazar. Проверьте журнал службы.'],
  DHCPV4_LISTENER_NOT_BOUND: ['The DHCPv4 service did not bind UDP port 67.', 'Служба DHCPv4 не открыла порт UDP/67.'],
  DHCPV4_LISTENER_UNVERIFIED: ['Could not verify that the Kvazar DHCPv4 service owns the UDP port 67 listener.', 'Не удалось подтвердить, что сокет UDP/67 принадлежит службе DHCPv4 Kvazar.'],
  DHCPV4_UNIT_CONFLICT: ['The DHCPv4 unit registration or override is unverified. Check the loaded unit before retrying.', 'Не удалось подтвердить регистрацию службы DHCPv4 или её переопределения. Проверьте загруженный unit перед повтором.'],
  DHCPV4_SHUTDOWN_UNVERIFIED: ['Could not verify that DHCPv4 stopped and UDP port 67 is free.', 'Не удалось подтвердить остановку DHCPv4 и освобождение порта UDP/67.'],
  DHCPV4_UNIT_RESTORE_FAILED: ['Could not complete DHCPv4 cleanup and restore the stopped unit. Check its status and retry Disable.', 'Не удалось завершить очистку DHCPv4 и восстановить регистрацию остановленной службы. Проверьте её состояние и повторите отключение.'],
  DHCPV4_LAN_DNS_UNAVAILABLE: ['The saved client DNS includes the Kvazar address. Start the VPN and verify the LAN DNS listener on UDP and TCP port 53.', 'В настройках DNS для клиентов указан адрес Kvazar. Запустите VPN и проверьте доступность LAN DNS на порту 53 по UDP и TCP.'],
  DEVICE_BINDING_UNVERIFIED: ['DIRECT is waiting for a verified MAC/IPv4 binding. Send traffic from this device through Kvazar and refresh Devices. If its IPv4 address changed, apply DIRECT again after verifying the new address.', 'DIRECT ожидает подтверждённую привязку MAC к IPv4. Отправьте трафик с устройства через Kvazar и обновите список. Если IPv4 изменился, проверьте новый адрес и примените DIRECT повторно.'],
  DIRECT_PATH_UNVERIFIED: ['DIRECT is saved. The agent has yet to verify the forwarding path and the DIRECT rules. Check Network and Diagnostics.', 'DIRECT сохранён. Агент ещё не подтвердил пересылку и правила DIRECT. Проверьте разделы «Сеть» и «Диагностика».'],
  RECOVERY_REQUIRED: ['Follow local recovery instructions.', 'Следуйте инструкции по локальному восстановлению.'],
  CAPABILITY_UNAVAILABLE: ['Feature unavailable', 'Функция недоступна'], RESOURCE_IN_USE: ['Resource is still in use', 'Ресурс всё ещё используется'],
  APPLY_FAILED: ['Apply failed', 'Не удалось применить'],
  AMBIGUOUS_PROXY: ['PROXY has no unambiguous admitted endpoint', 'Для PROXY не определён однозначный допущенный сервер'],
  ENTITLEMENT_UNAVAILABLE: ['No eligible access', 'Нет действующего допуска'], ENDPOINT_DENIED: ['Endpoint admission failed', 'Сервер не прошёл проверку допуска'],
  SOURCE_DENIED: ['Subscription source was rejected', 'Источник подписки отклонён'],
  VALIDATION_FAILED: ['Native validation failed', 'Проверка агентом не пройдена'], INVALID_REQUEST: ['Check the submitted fields', 'Проверьте отправленные поля'],
  AUTH_TOKEN_INVALID: ['Token invalid, expired or used. Issue a new token locally.', 'Токен неверен, истёк или уже использован. Выпустите новый токен локально.'],
  INVALID_CREDENTIALS: ['Sign-in failed', 'Не удалось войти'], AUTH_REQUIRED: ['Sign in to continue', 'Войдите, чтобы продолжить'],
  AUTH_ALREADY_INITIALIZED: ['Administrator already exists', 'Администратор уже создан'], RATE_LIMITED: ['Too many attempts', 'Слишком много попыток'],
  CSRF_INVALID: ['Session verification failed. Sign in again.', 'Проверка сеанса не пройдена. Войдите снова.'],
  ORIGIN_DENIED: ['Open the configured LAN panel address', 'Откройте настроенный LAN-адрес панели'],
  AUTH_FORBIDDEN: ['Access denied from this management address', 'Доступ с этого адреса управления запрещён'],
  NOT_FOUND: ['Resource unavailable', 'Ресурс недоступен'], INVALID_RESPONSE: ['Unexpected API response', 'Неожиданный ответ API'],
  BODY_TOO_LARGE: ['Request too large', 'Запрос слишком велик'], RESPONSE_TOO_LARGE: ['Response exceeds the export limit', 'Ответ превышает лимит экспорта'],
  IDEMPOTENCY_WINDOW_EXPIRED: ['Retry window expired. Check current state and review a new action.', 'Срок повтора истёк. Проверьте состояние и заново подтвердите действие.'],
  OUTCOME_UNKNOWN: ['Outcome unknown. Check the latest status and operations.', 'Результат неизвестен. Проверьте текущее состояние и операции.'],
  ALL: ['All eligible', 'Все допущенные'], WHITELIST: ['Allow list', 'Список разрешений'], BLACKLIST: ['Exclude list', 'Список исключений'],
  REACHABLE: ['Reachable', 'Доступен'], UNREACHABLE: ['Unreachable', 'Недоступен'],
  ROUTING_RULES: ['Routing rules', 'Правила маршрутизации'], VPN_ONLY: ['VPN only', 'Только VPN'], BLOCKED: ['Blocked', 'Заблокировано'],
  SYSTEM: ['System', 'Система'], PROVIDER: ['Provider', 'Провайдер'], LOCAL: ['Local', 'Локальные'], DEFAULT: ['DEFAULT · Continue evaluation', 'DEFAULT · Продолжить проверку'],
  domain: ['Domain and subdomains', 'Домен и поддомены'], 'exact-domain': ['Exact domain', 'Точный домен'], ip: ['IP address', 'IP-адрес'], cidr: ['CIDR', 'Подсеть CIDR'],
  'runtime.start': ['Start proxy', 'Запустить прокси'], 'runtime.stop': ['Stop proxy', 'Остановить прокси'], 'runtime.restart': ['Restart proxy', 'Перезапустить прокси'],
  'runtime.maintenance.set': ['Save Xray restart interval', 'Сохранить интервал перезапуска Xray'],
  'mode.prepare': ['Prepare mode plan', 'Подготовить план режима'], 'mode.set': ['Apply mode plan', 'Применить план режима'],
  'devices.set_policy': ['Set device policy', 'Изменить политику устройства'],
  'network.prepare': ['Prepare network change', 'Подготовить сетевое изменение'], 'network.apply': ['Apply network change', 'Применить сетевое изменение'],
  'subscriptions.create': ['Add subscription', 'Добавить подписку'], 'subscriptions.update': ['Update subscription', 'Изменить подписку'],
  'subscriptions.refresh': ['Refresh subscription', 'Обновить подписку'], 'subscriptions.delete': ['Remove subscription', 'Удалить подписку'],
  'servers.update': ['Edit server', 'Изменить сервер'], 'connection.validate': ['Validate connection', 'Проверить подключение'],
  'servers.probe': ['Test server latency', 'Проверка задержки серверов'],
  'connection.switch': ['Apply selection', 'Применить выбор'],
  VALIDATE: ['Validating candidate', 'Проверка кандидата'],
  ARM_GUARD: ['Closing admission before switch', 'Закрытие доступа перед переключением'],
  LAUNCH: ['Starting proxy and checking health', 'Запуск и проверка прокси'],
  OPEN_ADMISSION: ['Completing health verification', 'Завершение проверки прокси'],
  COMMIT_CANDIDATE: ['Saving selection', 'Сохранение выбора'],
  PROBE_ADMISSION: ['Validating destinations', 'Проверка допустимости адресов'],
  PROBE_MEASUREMENT: ['Measuring latency', 'Измерение задержки'],
  ENDPOINT_UNAVAILABLE: ['Server is no longer eligible', 'Сервер больше не допущен'],
  UNSUPPORTED_TRANSPORT: ['Unsupported transport for this method', 'Транспорт не поддерживается этим методом'],
  UNSUPPORTED_CHAIN: ['A multi-hop server cannot be probed independently', 'Цепочку серверов нельзя проверить отдельно'],
  ENDPOINT_NOT_ADMITTED: ['Server failed admission checks', 'Сервер не прошёл проверку допустимости'],
  PROBE_DESTINATION_UNAVAILABLE: ['HTTPS probe destination is unavailable', 'Адрес HTTPS-проверки недоступен'],
  PROBE_ADMISSION_UNAVAILABLE: ['Server admission could not be verified', 'Не удалось проверить допустимость сервера'],
  PROBE_FAILED: ['The probe connection failed', 'Не удалось установить пробное соединение'],
  'connection.set': ['Save connection', 'Сохранить подключение'], 'routing.validate': ['Validate routing', 'Проверить правила'],
  'routing.update': ['Apply routing rules', 'Применить правила'],
}
export function useLabels() {
  const { t } = useLocale()
  return (key: string) => {
    const entry = codes[key]
    return Array.isArray(entry) ? t(entry[0], entry[1]) : key
  }
}
