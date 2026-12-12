import type { DhcpSettings, LanGateway } from './contract'

export function ipv4Number(value: string) {
  if (!/^(?:0|[1-9]\d{0,2})(?:\.(?:0|[1-9]\d{0,2})){3}$/.test(value)) return null
  const octets = value.split('.').map(Number)
  return octets.every((octet) => octet < 256) ? octets.reduce((address, octet) => address * 256 + octet, 0) : null
}

export function validDhcpSettings(settings: DhcpSettings, lan: LanGateway) {
  const [base, prefix] = lan.subnet.split('/')
  const network = ipv4Number(base)
  const hostBits = 32 - Number(prefix)
  const start = ipv4Number(settings.start)
  const end = ipv4Number(settings.end)
  if (network === null || !Number.isInteger(hostBits) || hostBits < 2 || hostBits > 32 || start === null || end === null ||
    settings.interface !== lan.interface || end < start || end - start >= 4096 ||
    !Number.isInteger(settings.lease_seconds) || settings.lease_seconds < 120 || settings.lease_seconds > 604800 ||
    settings.dns.length < 1 || settings.dns.length > 3) return false

  const broadcast = network + 2 ** hostBits - 1
  const unavailable = [ipv4Number(lan.gateway_ipv4), ipv4Number(lan.upstream_ipv4)]
  const usable = (address: number | null): address is number => address !== null && address > network && address < broadcast && !unavailable.includes(address)
  if (!usable(start) || !usable(end) || unavailable.some((address) => address === null || (address >= start && address <= end))) return false

  const reservations = Object.entries(settings.reservations)
  return reservations.length <= 256 && new Set(Object.values(settings.reservations)).size === reservations.length &&
    reservations.every(([mac, address]) => /^(?:[\da-f]{2}:){5}[\da-f]{2}$/.test(mac) &&
      Number.parseInt(mac.slice(0, 2), 16) % 2 === 0 && mac !== '00:00:00:00:00:00' && usable(ipv4Number(address))) &&
    settings.dns.every((address) => {
      const number = ipv4Number(address)
      if (number === null || number === 0) return false
      const first = Math.floor(number / 2 ** 24)
      return first !== 127 && (first < 224 || first > 239)
    })
}
