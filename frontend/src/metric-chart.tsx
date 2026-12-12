import { useEffect, useRef, useState } from 'react'
import type { MetricHistory, MetricPoint, MonitoringReport } from './contract'
import { useControl, useResource } from './control'
import { useLocale } from './locale'
import { formatRate, formatSize } from './measurements'
import { Badge, Card, ErrorNotice, Loading } from './ui'

export function useMonitoring() {
  const { reason } = useControl()
  const unavailable = reason('monitoring.get')
  const report = useResource(unavailable ? null : 'host-monitoring', (read, signal) =>
    read<MonitoringReport>('/monitoring', signal))
  const refresh = useRef(report.retry)
  refresh.current = report.retry
  const interval = report.data?.history?.interval_seconds ?? 5
  useEffect(() => {
    if (unavailable) return
    const poll = () => {
      if (document.visibilityState === 'visible') refresh.current()
    }
    const timer = window.setInterval(poll, interval * 1000)
    document.addEventListener('visibilitychange', poll)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', poll)
    }
  }, [unavailable, interval])
  return { ...report, unavailable }
}

type Metric = 'traffic' | 'cpu' | 'memory'
type Series = { label: string; color: string; value: (point: MetricPoint) => number | null;
  format: (point: MetricPoint) => string }
const span = 600
const height = 100

export function MetricChart({ kind, history, offline }: { kind: Metric; history?: MetricHistory; offline?: boolean }) {
  const { t, language, number, date } = useLocale()
  const canvas = useRef<HTMLCanvasElement>(null)
  const [picked, setPicked] = useState<number | null>(null)
  const chartTitle = { traffic: t('Interface traffic history', 'История трафика интерфейса'),
    cpu: t('CPU history', 'История загрузки CPU'), memory: t('Memory history', 'История использования памяти') }[kind]
  const points = history?.points
  const metricValue = (point: MetricPoint) => point.memory_used_bytes === null ? null : Number(point.memory_used_bytes)
  const series: Series[] = kind === 'traffic' ? [
    { label: t('Download (RX)', 'Загрузка (RX)'), color: '--chart-rx',
      value: (point) => point.rx_bps, format: (point) => formatRate(point.rx_bps, language) },
    { label: t('Upload (TX)', 'Отдача (TX)'), color: '--chart-tx',
      value: (point) => point.tx_bps, format: (point) => formatRate(point.tx_bps, language) },
  ] : kind === 'cpu' ? [
    { label: 'CPU', color: '--chart-rx', value: (point) => point.cpu_pct,
      format: (point) => point.cpu_pct === null ? t('Unknown', 'Нет данных') : `${number(point.cpu_pct)}%` },
  ] : [
    { label: t('Memory used', 'Занятая память'), color: '--chart-rx', value: metricValue,
      format: (point) => formatSize(point.memory_used_bytes, language) },
  ]
  const formatAxis = (value: number) => kind === 'traffic' ? formatRate(value, language)
    : kind === 'memory' ? formatSize(BigInt(Math.round(value)).toString(), language) : `${number(value)}%`
  const last = (points?.length ?? 0) - 1
  const selection = picked === null ? last : Math.min(picked, last)
  const selected = points?.[selection]
  const plot = points?.map((point) => series.map((line) => line.value(point))) ?? []
  const ceiling = kind === 'cpu' ? 100 : Math.max(1, ...plot.flatMap((values) => values.filter((x) => x !== null)))
  const gap = (point: MetricPoint, index: number) => point.gap_before ||
    (kind === 'traffic' && (point.counter_reset || point.interface !== points?.[index - 1]?.interface))

  useEffect(() => {
    const element = canvas.current
    const chart = element?.getContext('2d')
    if (!element || !chart || !points) return
    const palette = getComputedStyle(element)
    const x = (index: number) => index / Math.max(last, 1) * (span - 4) + 2
    chart.clearRect(0, 0, span, height)
    chart.strokeStyle = palette.getPropertyValue('--chart-grid').trim()
    chart.beginPath()
    for (const y of [2, height / 2, height - 2]) {
      chart.moveTo(0, y)
      chart.lineTo(span, y)
    }
    chart.stroke()
    if (kind === 'traffic') {
      chart.fillStyle = palette.getPropertyValue('--chart-reset').trim()
      points.forEach((point, index) => {
        if (point.counter_reset) chart.fillRect(x(index) - 1, 0, 2, height)
      })
    }
    series.forEach(({ color }, seriesIndex) => {
      chart.fillStyle = chart.strokeStyle = palette.getPropertyValue(color).trim()
      chart.lineWidth = 2
      let previous: number | null = null
      points.forEach((point, index) => {
        const value = plot[index][seriesIndex]
        if (value === null) {
          previous = null
          return
        }
        const y = height - 3 - value / ceiling * (height - 6)
        if (previous !== null && !gap(point, index)) {
          chart.beginPath()
          chart.moveTo(x(index - 1), previous)
          chart.lineTo(x(index), y)
          chart.stroke()
        }
        chart.fillRect(x(index) - 1, y - 1, 2, 2)
        previous = y
      })
    })
  })

  const missing = points?.slice(1).some((point, offset) =>
    gap(point, offset + 1) || plot[offset + 1].some((value) => value === null))
  const latestReset = kind === 'traffic' ? points?.findLast((point) => point.counter_reset) : undefined
  return <Card title={chartTitle} className="metric-chart">
    {(offline || history?.stale) && <div><Badge tone="warn">{t('Stale data', 'Данные устарели')}</Badge></div>}
    {selected ? <>
      <div className="metric-plot">
        <div className="metric-axis muted"><span>{formatAxis(ceiling)}</span><span>{formatAxis(0)}</span></div>
        <canvas ref={canvas} width={span} height={height} aria-hidden="true"
          onPointerMove={(event) => {
            const rect = event.currentTarget.getBoundingClientRect()
            const index = Math.round((event.clientX - rect.left) / rect.width * last)
            setPicked(Math.max(0, Math.min(last, index)))
          }}/>
      </div>
      {last > 0 && <input type="range" min={0} max={last} value={selection}
        aria-label={t('Inspect a sample', 'Посмотреть отсчёт')} aria-valuetext={date(selected.observed_at)}
        onChange={(event) => setPicked(Number(event.target.value) === last ? null : Number(event.target.value))}/>}
      <div className="metric-legend">
        <time dateTime={selected.observed_at}>{date(selected.observed_at)}</time>
        {kind === 'traffic' && selected.interface && <span>{selected.interface}</span>}
        {series.map((line) => <span key={line.label}><i style={{ background: `var(${line.color})` }}/>{line.label} <strong>{line.format(selected)}</strong></span>)}
      </div>
      {missing && <small className="muted">{t('Gaps indicate missing samples or a new baseline.', 'Пропуски означают отсутствие данных или новый отсчёт.')}</small>}
      {latestReset && <small>{t('Last counter reset', 'Последний сброс счётчиков')} · {date(latestReset.observed_at)}</small>}
    </> : <p className="muted">{t('Waiting for metric samples.', 'Ожидание данных измерений.')}</p>}
  </Card>
}

export function OverviewTraffic() {
  const report = useMonitoring()
  if (report.unavailable) return null
  return <>
    {report.error && <ErrorNotice error={report.error.safe} retry={report.retry}/>}
    {report.loading && !report.data ? <Loading/> :
      <MetricChart kind="traffic" history={report.data?.history} offline={!!report.error}/>}
  </>
}
