import { request } from './client'

export type CaptureCredential = {
  credential_id: string
  event_key: string
  kind: 'date' | 'instant'
  precision: string
  raw_text: string
  date: string | null
  instant_utc: string | null
  local_time: string | null
  time_of_day_known: boolean
  assumed_midnight: boolean
  timezone: { present: boolean; offset: string | null; raw_offset: string | null }
  usable_for: string[]
  not_usable_for: string[]
  report_count: number
  reported_offsets: string[]
}

export type CapturePoint = {
  event_key: string
  record_id: number | null
  device_code: string
  kind: 'date' | 'instant'
  precision: string
  raw_text: string
  date: string | null
  instant_utc: string | null
  local_time: string | null
  time_of_day_known: boolean
  assumed_midnight: boolean
  timezone: { present: boolean; offset: string | null }
  report_count: number
  late_upload: boolean
  retained_under_legacy: boolean
  read_mode_role: string
  usable_for: string[]
  not_usable_for: string[]
}

export type PreciseSegment = {
  device_code: string
  point_count: number
  start_instant_utc: string
  end_instant_utc: string
  elapsed_hours: number
  distance_km: number
  event_keys: string[]
  credential_ids: string[]
}

export type DateCorroboration = {
  event_key: string
  record_id: number | null
  device_code: string
  date: string | null
  raw_text: string
  precision: string
  time_of_day_known: boolean
  assumed_midnight: boolean
  follow_up: string
  credential_id: string
}

export type VerifyResult = {
  track_individual: string
  read_mode: string
  available_read_modes: string[]
  usable_events: number
  precise_event_count: number
  date_only_event_count: number
  precise_distance_km: number
  precise_segments: PreciseSegment[]
  date_only_corroboration: DateCorroboration[]
  usable_batches: {
    batch: string
    event_count: number
    usable_for: string[]
    usable_in_read_modes: string[]
  }[]
  late_uploads: {
    event_key: string
    instant_utc: string | null
    report_count: number
    reported_offsets: string[]
    handled_as_single_event: boolean
  }[]
  linked_evidence: {
    legacy_date: string | null
    status: string
    precise_credential_ids: string[]
    note: string
  }[]
  legacy_verification_records: {
    id: number
    追踪个体: string
    记录时段: string | null
    status: string
    verified: boolean
    date_text_preserved: string | null
  }[]
  timezone_checks: {
    all_precise_have_timezone: boolean
    date_only_assumed_midnight: boolean
    date_only_count: number
  }
  devices: {
    device_code: string
    producer_versions: string[]
    precise_points: number
    date_only_points: number
    parallel_versions: boolean
  }[]
  read_mode_views: Record<string, {
    read_mode: string
    usable_event_count: number
    precise_event_count: number
    date_only_event_count: number
    precise_distance_km: number
    retained_new_event_keys: string[]
    points: CapturePoint[]
  }>
  retained_new_events: string[]
}

export async function verifyMigration(
  trackIndividual: string,
  readMode: string,
  deviceCode = '',
): Promise<VerifyResult> {
  const query = new URLSearchParams({ track_individual: trackIndividual, read_mode: readMode })
  if (deviceCode) query.set('device_code', deviceCode)
  const response = await request(`/api/capture-time/verify?${query.toString()}`)
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}))
    throw new Error(typeof detail.detail === 'string' ? detail.detail : '迁徙验证读取失败')
  }
  return await response.json()
}

export async function ingestCaptureReports(payload: {
  batch_id?: string
  device_code?: string
  allow_date_only?: boolean
  late_upload?: boolean
  reports: {
    device_code?: string
    capture_time?: string
    coordinates?: string
    latitude?: number
    longitude?: number
  }[]
}): Promise<any> {
  const response = await request('/api/capture-time/reports', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
  return await response.json()
}

export async function previewCaptureTime(raw: string, allowDateOnly = false): Promise<any> {
  const query = new URLSearchParams({ raw, allow_date_only: String(allowDateOnly) })
  const response = await request(`/api/capture-time/preview?${query.toString()}`)
  return await response.json()
}

export async function switchReadMode(readMode: string): Promise<any> {
  const response = await request('/api/capture-time/read-mode', {
    method: 'POST',
    body: JSON.stringify({ read_mode: readMode }),
  })
  return await response.json()
}
