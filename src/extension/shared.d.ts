interface Subtitle {
  text: string
  tr: string
  words?: [number, number, number, number][]
  speaker?: number
  turn?: boolean
}

interface TimedSubtitle extends Subtitle {
  start: number
  end: number
}

interface MenuSettings {
  source: boolean
  target: boolean
  speaker: boolean
  hideTarget: boolean
  order: string
  font: string
  length: string
  weight: number
  linger: number
  listWidth: number
  captionWidth: number
  bottom: number
  x: number
  boxOpacity: number
  sourceColor: string
  targetColor: string
  boxColor: string
  highlightColor: string
  highlight: string
  on: boolean
  folded: boolean
  placement: string
  count: number
  advance: string
  fontSize: number
  size: number
  list: string
  listFolded: boolean
  theme: string
}

interface PlayingTab {
  videoId: string
  hasVideo: boolean
  title: string
  ms: number
  cues?: TimedSubtitle[]
  live: boolean
  count?: number
  offline: boolean
  playerHeight?: number
  listBelow: boolean
  belowOnly: boolean
  status: Partial<RecognitionSummary> & {
    speakers?: Record<number, string>
    messages: Record<string, string>
    problem?: string
    problemTab?: string
    problemRetry?: boolean
    target?: string
    source?: string
  }
}

interface CaptureResponse {
  useApi?: boolean
  value?: boolean
  problem?: boolean
  status?: string
  error?: string
}

type Translator = "claude" | "codex" | "hermes" | "muse" | "local" | "auto"
type ServerSettings = {
  theme: string
  ai: Translator | "off"
  speakers: "on" | "off"
  capture_provider: "local" | "openai"
} & Partial<Record<`${Translator}_model`, string>>

interface ServerDetails extends LocalServer {
  speech_api: boolean
  speech_hour_usd: number
  settings: ServerSettings
  translation_check: { at: number, provider: Translator } | null
  ai: string[]
}

// Shared by the content script and other extension pages.
declare const YTLL_DEFAULTS: MenuSettings
declare function ytllGroup(cues: TimedSubtitle[], length: string): TimedSubtitle[]
declare function ytllIndexAt(cues: TimedSubtitle[], ms: number): number
declare function ytllSettings(settings?: unknown): MenuSettings
declare function ytllSave(values: Partial<MenuSettings>): Promise<MenuSettings>
declare function ytllFontSize(settings: MenuSettings, height?: number): number
declare function ytllNeedsAudio(state: PlayingTab | null): boolean
declare function ytllApi(path: "/api/ping"): Promise<ServerDetails>
declare function ytllApi(path: "/api/settings", body: Partial<ServerSettings>): Promise<ServerSettings>
declare function ytllApi(path: `/api/videos/${string}/${"complete" | "refresh"}`, body: object): Promise<unknown>
declare function ytllApi(path: RecognitionPath, body?: RecognitionPatch): Promise<VideoRecognition>
declare const YtllTheme: { set: (theme: string) => void }
