import { useEffect, useMemo, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import {
  AlertCircle,
  ArrowUpRight,
  Check,
  CircleHelp,
  Clipboard,
  Code2,
  FileCode2,
  Gauge,
  GitBranch,
  KeyRound,
  LoaderCircle,
  MessageSquareText,
  Network,
  PanelLeft,
  Play,
  Search,
  Settings2,
  ShieldCheck,
  Sparkles,
  TerminalSquare,
  Trash2,
  X,
  Zap,
} from 'lucide-react'
import './styles.css'

const DEFAULT_API_BASE = 'http://127.0.0.1:8000'
const runtimeParams = new URLSearchParams(window.location.search)
const RUNTIME_API_BASE = runtimeParams.get('api') || window.__DEFECT_LENS_API__ || ''
const RUNTIME_PROJECT_PATH = runtimeParams.get('project') || window.__DEFECT_LENS_PROJECT_PATH__ || ''

const PREPARE_STAGE_LABELS = {
  'generate_dependency_graph.py': '生成依赖图谱',
  'DependencyGraph.py': '校验依赖关系',
  'doc_meta.py': '生成函数元数据',
  'CodeParser.py': '解析代码结构',
  'generate_document_func.py': '生成函数文档',
  'generate_document_file.py': '生成文件文档',
}

const createPrepareStages = () => Object.keys(PREPARE_STAGE_LABELS).map((name) => ({
  name,
  status: 'pending',
  current: 0,
  total: 0,
  progress: 0,
  message: '',
}))

const createIdlePrepareState = () => ({ status: 'idle', progress: 0, step: '', message: '' })

function historyTimestamp(record) {
  const numericTimestamp = Number(record?.createdAtMs)
  if (Number.isFinite(numericTimestamp) && numericTimestamp > 0) return numericTimestamp
  const idTimestamp = String(record?.id || '').match(/^history-(\d{10,})$/)
  if (idTimestamp) return Number(idTimestamp[1])
  const parsed = Date.parse(record?.createdAt || '')
  return Number.isFinite(parsed) ? parsed : null
}

function formatHistoryTime(record, now) {
  const timestamp = historyTimestamp(record)
  if (!timestamp) return record?.createdAt || '时间未知'
  const elapsed = Math.max(0, now - timestamp)
  const minutes = Math.floor(elapsed / 60000)
  if (minutes < 1) return '刚刚'
  if (minutes < 60) return `${minutes} 分钟前`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours} 小时前`
  const days = Math.floor(hours / 24)
  if (days < 7) return `${days} 天前`
  return new Intl.DateTimeFormat('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }).format(timestamp)
}

function getLatestHistoryRecord(records) {
  if (!Array.isArray(records) || records.length === 0) return null
  return records.reduce((latest, candidate) => {
    if (!latest) return candidate
    const latestTimestamp = historyTimestamp(latest)
    const candidateTimestamp = historyTimestamp(candidate)
    if (candidateTimestamp !== null && (latestTimestamp === null || candidateTimestamp > latestTimestamp)) return candidate
    return latest
  }, null)
}

function normalizeHistoryRecord(record) {
  if (!record || typeof record !== 'object') return record
  const issue = String(record.analysis?.issue || '').trim()
  return issue ? { ...record, title: issue } : record
}

function resultTitle(value) {
  const title = String(value || '')
  return title.length > 96 ? `${title.slice(0, 96)}…` : title
}

function withoutDeclarationLabel(value) {
  return String(value || '').replace(/（含声明）/g, '').trim()
}

function PrepareProgress({ state, error }) {
  const stages = Array.isArray(state?.stages) ? state.stages : []
  const stageStatusText = {
    pending: '待处理',
    running: '处理中',
    completed: '已完成',
    skipped: '已跳过',
    failed: '失败',
  }

  return (
    <div className="prepare-status" role="status">
      <div className="prepare-status-heading">
        <span>{state?.message || error}</span>
        <strong>{Math.max(0, Math.min(100, state?.progress || 0))}%</strong>
      </div>
      <div className="prepare-progress"><i style={{ width: `${state?.progress || 0}%` }} /></div>
      {stages.length > 0 && (
        <div className="prepare-stage-list">
          {stages.map((stage) => {
            const progress = Math.max(0, Math.min(100, stage.progress || 0))
            const count = stage.total > 0 ? `${stage.current || 0}/${stage.total}` : stageStatusText[stage.status] || '待处理'
            return (
              <div className={`prepare-stage ${stage.status || 'pending'}`} key={stage.name}>
                <div className="prepare-stage-heading">
                  <span className="prepare-stage-name" title={stage.name}>{PREPARE_STAGE_LABELS[stage.name] || stage.name}</span>
                  <span className="prepare-stage-count">{count}</span>
                  <span className="prepare-stage-state">{stageStatusText[stage.status] || stage.status}</span>
                </div>
                <div className="prepare-stage-track"><i style={{ width: `${progress}%` }} /></div>
                {stage.status === 'running' && stage.message && <div className="prepare-stage-message" title={stage.message}>{stage.message}</div>}
              </div>
            )
          })}
        </div>
      )}
      {error && <div className="prepare-error">{error}</div>}
    </div>
  )
}

const readStoredSetting = (key, fallback) => {
  try {
    return window.localStorage.getItem(key) || fallback
  } catch {
    return fallback
  }
}

const writeStoredSetting = (key, value) => {
  try {
    window.localStorage.setItem(key, value)
  } catch {
    // Some file:// WebViews disable localStorage; the in-memory value still works.
  }
}

const isTextEditingTarget = (target) => {
  if (!(target instanceof window.Element)) return false
  if (target instanceof window.HTMLTextAreaElement) return true
  if (target instanceof window.HTMLInputElement) {
    return !['button', 'checkbox', 'file', 'hidden', 'image', 'radio', 'range', 'reset', 'submit'].includes(target.type)
  }
  return target.isContentEditable
}

const selectAllText = (target) => {
  if (!target) return
  try {
    target.focus({ preventScroll: true })
  } catch {
    target.focus?.()
  }
  if (typeof target.setSelectionRange === 'function' && typeof target.value === 'string') {
    target.setSelectionRange(0, target.value.length, 'forward')
    return
  }
  if (typeof target.select === 'function') {
    target.select()
    return
  }
  if (target.isContentEditable) {
    const selection = window.getSelection()
    const range = document.createRange()
    range.selectNodeContents(target)
    selection?.removeAllRanges()
    selection?.addRange(range)
  }
}

const handleTextControlKeyDown = (event) => {
  if (!(event.ctrlKey || event.metaKey) || event.altKey || event.key.toLowerCase() !== 'a') return
  event.preventDefault()
  event.stopPropagation()
  selectAllText(event.currentTarget)
}

const readStoredJson = (key, fallback) => {
  try {
    const value = window.localStorage.getItem(key)
    return value ? JSON.parse(value) : fallback
  } catch {
    return fallback
  }
}

const initialStoredHistoryRecords = (() => {
  const stored = readStoredJson('defectLens.history', null)
  return Array.isArray(stored) ? stored.map(normalizeHistoryRecord) : []
})()
const initialLatestHistoryRecord = getLatestHistoryRecord(initialStoredHistoryRecords)

const demoAnalysis = {
  score: 87,
  severity: '高风险',
  title: '登录页在弱网下偶发白屏',
  summary:
    '页面初始化阶段直接读取 userStore.profile，未等待异步恢复完成。网络超时后 profile 为 undefined，导致渲染链中断。',
  files: [
    {
      name: 'LoginPage.ets',
      path: 'entry/src/main/ets/pages/LoginPage.ets',
      line: '42–58',
      kind: '主要缺陷',
      confidence: 96,
      tone: 'red',
      functionName: 'LoginPage.aboutToAppear()',
      contextLines: [
        { line: '42', code: 'aboutToAppear() {' },
        { line: '43', code: '  this.profile = userStore.profile', highlight: true },
        { line: '44', code: '  this.greeting = `你好，${this.profile.name}`' },
        { line: '45', code: '  this.loading = false' },
        { line: '46', code: '}' },
      ],
      fullContextLines: [
        { line: '38', code: 'private profile: UserProfile = {}' },
        { line: '39', code: 'private greeting = ""' },
        { line: '40', code: 'private loading = true' },
        { line: '41', code: '' },
        { line: '42', code: 'aboutToAppear() {' },
        { line: '43', code: '  this.profile = userStore.profile', highlight: true },
        { line: '44', code: '  this.greeting = `你好，${this.profile.name}`' },
        { line: '45', code: '  this.loading = false' },
        { line: '46', code: '}' },
        { line: '47', code: '' },
        { line: '48', code: 'build() {' },
        { line: '49', code: '  Column() {' },
        { line: '50', code: '    Text(this.greeting)' },
        { line: '51', code: '      .fontSize(20)' },
        { line: '52', code: '  }' },
        { line: '53', code: '}' },
      ],
      contextNote: 'Async restore may still be pending when the profile is read. Move initialization into restore().finally().',
      patchTarget: 'entry/src/main/ets/pages/LoginPage.ets',
      patch: [
        ['@@ LoginPage.ets:42,9 +42,14 @@', 'meta'],
        ['  aboutToAppear() {', 'plain'],
        ['-   this.profile = userStore.profile', 'remove'],
        ['-   this.greeting = `你好，${this.profile.name}`', 'remove'],
        ['+   this.isRestoring = true', 'add'],
        ['+   userStore.restore().finally(() => {', 'add'],
        ['+     this.profile = userStore.profile ?? {}', 'add'],
        ['+     this.greeting = this.profile.name', 'add'],
        ['+     this.isRestoring = false', 'add'],
        ['+   })', 'add'],
        ['  }', 'plain'],
      ],
    },
    {
      name: 'UserStore.ets',
      path: 'entry/src/main/ets/store/UserStore.ets',
      line: '18–31',
      kind: '关联依赖',
      confidence: 81,
      tone: 'amber',
      functionName: 'UserStore.restore()',
      contextLines: [
        { line: '18', code: 'async restore() {' },
        { line: '19', code: '  const cached = await storage.get("profile")' },
        { line: '20', code: '  this.profile = cached', highlight: true },
        { line: '21', code: '}' },
      ],
      fullContextLines: [
        { line: '14', code: 'private profile: UserProfile | undefined' },
        { line: '15', code: 'private readonly storage = Storage.getInstance()' },
        { line: '16', code: '' },
        { line: '17', code: '// Restore the cached profile before the page renders.' },
        { line: '18', code: 'async restore() {' },
        { line: '19', code: '  const cached = await storage.get("profile")' },
        { line: '20', code: '  this.profile = cached', highlight: true },
        { line: '21', code: '}' },
        { line: '22', code: '' },
        { line: '23', code: 'getProfile(): UserProfile | undefined {' },
        { line: '24', code: '  return this.profile' },
        { line: '25', code: '}' },
        { line: '26', code: '' },
        { line: '27', code: 'setProfile(profile: UserProfile) {' },
        { line: '28', code: '  this.profile = profile' },
        { line: '29', code: '}' },
      ],
      contextNote: 'The store publishes a nullable profile after storage resolves. Normalize the value before consumers render it.',
      patchTarget: 'entry/src/main/ets/store/UserStore.ets',
      patch: [
        ['@@ UserStore.ets:18,4 +18,6 @@', 'meta'],
        ['  async restore() {', 'plain'],
        ['-   this.profile = await storage.get("profile")', 'remove'],
        ['+   const cached = await storage.get("profile")', 'add'],
        ['+   this.profile = cached ?? {}', 'add'],
        ['+   return this.profile', 'add'],
        ['  }', 'plain'],
      ],
    },
    {
      name: 'NetworkService.ets',
      path: 'entry/src/main/ets/service/NetworkService.ets',
      line: '64–76',
      kind: '触发路径',
      confidence: 74,
      tone: 'blue',
      functionName: 'NetworkService.loadProfile()',
      contextLines: [
        { line: '64', code: 'async loadProfile() {' },
        { line: '65', code: '  const response = await this.request("/profile")' },
        { line: '66', code: '  userStore.profile = response.data', highlight: true },
        { line: '67', code: '  this.emit("profile-ready")' },
        { line: '68', code: '}' },
      ],
      fullContextLines: [
        { line: '60', code: 'private readonly request = this.client.request.bind(this.client)' },
        { line: '61', code: 'private readonly userStore = UserStore.getInstance()' },
        { line: '62', code: '' },
        { line: '63', code: '// Notify consumers only after the profile request resolves.' },
        { line: '64', code: 'async loadProfile() {' },
        { line: '65', code: '  const response = await this.request("/profile")' },
        { line: '66', code: '  userStore.profile = response.data', highlight: true },
        { line: '67', code: '  this.emit("profile-ready")' },
        { line: '68', code: '}' },
        { line: '69', code: '' },
        { line: '70', code: 'async refreshIfNeeded() {' },
        { line: '71', code: '  if (!userStore.profile) {' },
        { line: '72', code: '    await this.loadProfile()' },
        { line: '73', code: '  }' },
        { line: '74', code: '}' },
      ],
      contextNote: 'The ready event can race the first page render. Resolve the request before notifying profile consumers.',
      patchTarget: 'entry/src/main/ets/service/NetworkService.ets',
      patch: [
        ['@@ NetworkService.ets:64,5 +64,7 @@', 'meta'],
        ['  async loadProfile() {', 'plain'],
        ['  const response = await this.request("/profile")', 'plain'],
        ['- userStore.profile = response.data', 'remove'],
        ['+ const profile = response.data ?? {}', 'add'],
        ['+ userStore.setProfile(profile)', 'add'],
        ['  this.emit("profile-ready")', 'plain'],
        ['  }', 'plain'],
      ],
    },
  ],
  functionName: 'LoginPage.aboutToAppear()',
  patch: [
    ['@@ LoginPage.ets:42,9 +42,14 @@', 'meta'],
    ['  aboutToAppear() {', 'plain'],
    ['-   this.profile = userStore.profile', 'remove'],
    ['-   this.greeting = `你好，${this.profile.name}`', 'remove'],
    ['+   this.isRestoring = true', 'add'],
    ['+   userStore.restore().finally(() => {', 'add'],
    ['+     this.profile = userStore.profile ?? {}', 'add'],
    ['+     this.greeting = this.profile.name', 'add'],
    ['+     this.isRestoring = false', 'add'],
    ['+   })', 'add'],
    ['  }', 'plain'],
  ],
}

function HistoryView({ records, now, onOpen, onClear }) {
  const orderedRecords = [...records].sort((left, right) => {
    const leftTimestamp = historyTimestamp(left)
    const rightTimestamp = historyTimestamp(right)
    if (leftTimestamp === null && rightTimestamp === null) return 0
    if (leftTimestamp === null) return 1
    if (rightTimestamp === null) return -1
    return rightTimestamp - leftTimestamp
  })

  return (
    <>
      <div className="content-heading">
        <div>
          <div className="eyebrow"><Gauge size={13} /> ANALYSIS HISTORY</div>
          <h1>分析历史</h1>
          <p>查看过往 ArkTS 缺陷分析，点选记录进入完整定位结果。</p>
        </div>
        <div className="heading-meta"><ShieldCheck size={14} /> 本地记录 <span className="divider" /> <span>{records.length} 条</span></div>
      </div>

      <section className="history-panel panel-surface">
        <div className="history-panel-heading">
          <div>
            <div className="panel-label"><Gauge size={15} /> 历史记录</div>
            <div className="panel-caption">按最近分析时间排序</div>
          </div>
          <div className="history-actions">
            <span className="history-count">{String(records.length).padStart(2, '0')} RECORDS</span>
            <button className="history-clear-button" type="button" onClick={onClear} disabled={!records.length}>
              <Trash2 size={13} /> 清空记录
            </button>
          </div>
        </div>

        {records.length ? (
          <div className="history-list">
            {orderedRecords.map((record) => (
              <button className="history-row" key={record.id} onClick={() => onOpen(record)}>
                <span className="history-status"><Check size={14} /></span>
                <span className="history-main">
                  <strong title={record.title}>{record.title}</strong>
                  <small>{formatHistoryTime(record, now)} <span className="history-separator">·</span> {record.fileCount} 个相关文件</small>
                </span>
                <span className="history-summary">{record.summary}</span>
                <span className="history-score"><b>{record.score}</b><small>/100</small></span>
                <span className={`history-severity ${record.severity === '高风险' ? 'red' : record.severity === '中风险' ? 'amber' : 'blue'}`}>{record.severity}</span>
                <ArrowUpRight size={16} className="history-open-icon" />
              </button>
            ))}
          </div>
        ) : (
          <div className="history-empty"><Gauge size={24} /><strong>暂无历史记录</strong><span>完成一次分析后，记录会显示在这里。</span></div>
        )}
      </section>
    </>
  )
}

function App() {
  const [activeNav, setActiveNav] = useState('定位')
  const [issue, setIssue] = useState(() => initialLatestHistoryRecord?.title || '')
  const [analysis, setAnalysis] = useState(() => initialLatestHistoryRecord?.analysis || null)
  const [isRunning, setIsRunning] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [contextOpen, setContextOpen] = useState(false)
  const [copied, setCopied] = useState(false)
  const [apiBase] = useState(() => RUNTIME_API_BASE || (window.location.protocol === 'http:' ? '' : DEFAULT_API_BASE))
  const [projectPath] = useState(() => RUNTIME_PROJECT_PATH || readStoredSetting('defectLens.projectPath', ''))
  const [openAiKey, setOpenAiKey] = useState(() => readStoredSetting('defectLens.openAiKey', readStoredSetting('defectLens.apiKey', '')))
  const [openAiBaseUrl, setOpenAiBaseUrl] = useState(() => readStoredSetting('defectLens.openAiBaseUrl', 'https://api.openai.com/v1'))
  const [openAiModel, setOpenAiModel] = useState(() => readStoredSetting('defectLens.openAiModel', 'gpt-4o-mini'))
  const [deepSeekKey, setDeepSeekKey] = useState(() => readStoredSetting('defectLens.deepSeekKey', ''))
  const [deepSeekUrl, setDeepSeekUrl] = useState(() => readStoredSetting('defectLens.deepSeekUrl', 'https://api.siliconflow.cn/v1'))
  const [deepSeekModel, setDeepSeekModel] = useState(() => readStoredSetting('defectLens.deepSeekModel', 'deepseek-ai/DeepSeek-V3'))
  const [includeDocMeta, setIncludeDocMeta] = useState(() => readStoredSetting('defectLens.includeDocMeta', 'false') === 'true')
  const [prepareState, setPrepareState] = useState(createIdlePrepareState)
  const [isPrepared, setIsPrepared] = useState(false)
  const [serviceError, setServiceError] = useState('')
  const [selectedFileIndex, setSelectedFileIndex] = useState(0)
  const [historyNow, setHistoryNow] = useState(() => Date.now())
  const [historyRecords, setHistoryRecords] = useState(initialStoredHistoryRecords)
  const [activeHistoryId, setActiveHistoryId] = useState(() => initialLatestHistoryRecord?.id || null)
  const prepareRequestVersion = useRef(0)
  const analysisRequestVersion = useRef(0)
  const historyRequestVersion = useRef(0)

  useEffect(() => {
    const timer = window.setInterval(() => setHistoryNow(Date.now()), 60000)
    return () => window.clearInterval(timer)
  }, [])

  useEffect(() => {
    setSelectedFileIndex(0)
  }, [analysis])

  useEffect(() => {
    setCopied(false)
  }, [selectedFileIndex])

  useEffect(() => {
    if (!settingsOpen && !contextOpen) return undefined
    const closeOnEscape = (event) => {
      if (event.key === 'Escape') {
        setSettingsOpen(false)
        setContextOpen(false)
      }
    }
    window.addEventListener('keydown', closeOnEscape)
    return () => window.removeEventListener('keydown', closeOnEscape)
  }, [settingsOpen, contextOpen])

  useEffect(() => {
    const selectAllInTextControl = (event) => {
      if (!(event.ctrlKey || event.metaKey) || event.altKey || event.key.toLowerCase() !== 'a') return
      if (!isTextEditingTarget(event.target)) return
      event.preventDefault()
      event.stopPropagation()
      selectAllText(event.target)
    }
    document.addEventListener('keydown', selectAllInTextControl, true)
    return () => document.removeEventListener('keydown', selectAllInTextControl, true)
  }, [])

  useEffect(() => {
    const base = apiBase.trim() || DEFAULT_API_BASE
    if (!projectPath.trim()) return undefined
    let active = true
    const requestVersion = prepareRequestVersion.current
    fetch(`${base.replace(/\/$/, '')}/api/prepare/check?project_path=${encodeURIComponent(projectPath)}`)
      .then((response) => response.ok ? response.json() : null)
      .then((payload) => {
        if (active && requestVersion === prepareRequestVersion.current && payload?.prepared) {
          setIsPrepared(true)
          setPrepareState({ status: 'completed', progress: 100, step: 'complete', message: '已加载现有项目产物' })
        }
      })
      .catch(() => undefined)
    return () => { active = false }
  }, [apiBase, projectPath])

  const selectedFile = useMemo(
    () => analysis?.files?.[selectedFileIndex] ?? analysis?.files?.[0] ?? null,
    [analysis, selectedFileIndex],
  )
  const selectedContextLines = selectedFile?.contextLines ?? []
  const selectedExpandedContextLines = selectedFile?.fullContextLines ?? selectedContextLines
  const selectedPatch = selectedFile?.patch ?? analysis?.patch ?? []
  const selectedFunctionName = withoutDeclarationLabel(selectedFile?.functionName ?? analysis?.functionName ?? 'Unknown function')
  const selectedRepairAdvice = selectedFile?.repairAdvice ?? analysis?.repairAdvice ?? selectedFile?.contextNote ?? ''
  const normalizePatchLine = (line, type) => {
    const value = String(line ?? '')
    if ((type === 'add' && value.startsWith('+')) || (type === 'remove' && value.startsWith('-'))) return value.slice(1)
    return value
  }
  const selectedPatchStats = useMemo(
    () => ({
      additions: selectedPatch.filter(([, type]) => type === 'add').length,
      removals: selectedPatch.filter(([, type]) => type === 'remove').length,
    }),
    [selectedPatch],
  )
  const patchText = useMemo(() => selectedPatch.map(([line, type]) => {
    const normalized = normalizePatchLine(line, type)
    if (type === 'add') return `+${normalized}`
    if (type === 'remove') return `-${normalized}`
    if (type === 'plain') return ` ${normalized}`
    return String(line ?? '')
  }).join('\n'), [selectedPatch])
  const latestHistoryRecord = useMemo(() => getLatestHistoryRecord(historyRecords), [historyRecords])
  const displayedHistoryRecord = useMemo(
    () => historyRecords.find((record) => record.id === activeHistoryId) || latestHistoryRecord,
    [activeHistoryId, historyRecords, latestHistoryRecord],
  )

  const apiRoot = (apiBase.trim() || DEFAULT_API_BASE).replace(/\/$/, '')

  useEffect(() => {
    let active = true
    fetch(`${apiRoot}/api/settings`)
      .then((response) => response.ok ? response.json() : null)
      .then((payload) => {
        if (!active || !payload?.settings) return
        const settings = payload.settings
        if (Object.prototype.hasOwnProperty.call(settings, 'openAiKey')) setOpenAiKey(String(settings.openAiKey ?? ''))
        if (Object.prototype.hasOwnProperty.call(settings, 'openAiBaseUrl')) setOpenAiBaseUrl(String(settings.openAiBaseUrl ?? ''))
        if (Object.prototype.hasOwnProperty.call(settings, 'openAiModel')) setOpenAiModel(String(settings.openAiModel ?? ''))
        if (Object.prototype.hasOwnProperty.call(settings, 'deepSeekKey')) setDeepSeekKey(String(settings.deepSeekKey ?? ''))
        if (Object.prototype.hasOwnProperty.call(settings, 'deepSeekUrl')) setDeepSeekUrl(String(settings.deepSeekUrl ?? ''))
        if (Object.prototype.hasOwnProperty.call(settings, 'deepSeekModel')) setDeepSeekModel(String(settings.deepSeekModel ?? ''))
        if (Object.prototype.hasOwnProperty.call(settings, 'includeDocMeta')) setIncludeDocMeta(Boolean(settings.includeDocMeta))
      })
      .catch(() => undefined)
    return () => { active = false }
  }, [apiRoot])

  useEffect(() => {
    let active = true
    const requestVersion = historyRequestVersion.current
    fetch(`${apiRoot}/api/history`)
      .then((response) => response.ok ? response.json() : null)
      .then((payload) => {
        if (!active || requestVersion !== historyRequestVersion.current || !Array.isArray(payload?.records)) return
        const records = payload.records.map(normalizeHistoryRecord)
        setHistoryRecords(records)
        const latest = getLatestHistoryRecord(records)
        setActiveHistoryId(latest?.id || null)
        setAnalysis(latest?.analysis || null)
        setIssue(latest?.title || '')
        setSelectedFileIndex(0)
        writeStoredSetting('defectLens.history', JSON.stringify(records))
      })
      .catch(() => undefined)
    return () => { active = false }
  }, [apiRoot])

  const persistHistory = (records) => {
    writeStoredSetting('defectLens.history', JSON.stringify(records))
    fetch(`${apiRoot}/api/history`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ records }),
    }).catch(() => undefined)
  }

  const clearHistory = () => {
    prepareRequestVersion.current += 1
    analysisRequestVersion.current += 1
    historyRequestVersion.current += 1
    setHistoryRecords([])
    setActiveHistoryId(null)
    setAnalysis(null)
    setIssue('')
    setIsRunning(false)
    setIsPrepared(false)
    setPrepareState(createIdlePrepareState())
    setServiceError('')
    setSelectedFileIndex(0)
    setContextOpen(false)
    setCopied(false)
    persistHistory([])
  }

  const prepareProject = async () => {
    if (!projectPath.trim() || prepareState.status === 'running') {
      setServiceError(projectPath.trim() ? '' : '请从 DevEco Studio 打开项目后再生成分析产物。')
      return
    }
    const requestVersion = ++prepareRequestVersion.current
    setServiceError('')
    setIsPrepared(false)
    setPrepareState({
      status: 'running',
      progress: 2,
      step: 'starting',
      message: '正在启动准备任务…',
      stages: createPrepareStages(),
    })
    try {
      const response = await fetch(`${apiRoot}/api/prepare`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          project_path: projectPath,
          include_doc_meta: includeDocMeta,
          llm_config: {
            openai: { api_key: openAiKey, base_url: openAiBaseUrl, model: openAiModel },
            deepseek: { api_key: deepSeekKey, url: deepSeekUrl, model: deepSeekModel },
          },
        }),
      })
      if (!response.ok) throw new Error(`准备任务启动失败（${response.status}）`)
      const { job_id: jobId } = await response.json()
      if (requestVersion !== prepareRequestVersion.current) return
      for (;;) {
        await new Promise((resolve) => window.setTimeout(resolve, 450))
        if (requestVersion !== prepareRequestVersion.current) return
        const statusResponse = await fetch(`${apiRoot}/api/prepare/${jobId}`)
        if (!statusResponse.ok) throw new Error('无法读取准备任务进度')
        const status = await statusResponse.json()
        if (requestVersion !== prepareRequestVersion.current) return
        setPrepareState(status)
        if (status.status === 'completed') {
          setIsPrepared(true)
          break
        }
        if (status.status === 'failed') throw new Error(status.error || '项目准备失败')
      }
    } catch (error) {
      if (requestVersion !== prepareRequestVersion.current) return
      setPrepareState((current) => ({ ...current, status: 'failed', message: error.message }))
      setServiceError(error.message || '本地服务不可用')
    }
  }

  const runAnalysis = async () => {
    if (!issue.trim() || isRunning || !isPrepared) return
    const requestVersion = ++analysisRequestVersion.current
    setIsRunning(true)
    setServiceError('')
    try {
      const response = await fetch(`${apiRoot}/api/analyze`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          issue,
          project_path: projectPath,
          llm_config: {
            openai: { api_key: openAiKey, base_url: openAiBaseUrl, model: openAiModel },
            deepseek: { api_key: deepSeekKey, url: deepSeekUrl, model: deepSeekModel },
          },
        }),
      })
      const payload = await response.json().catch(() => ({}))
      if (requestVersion !== analysisRequestVersion.current) return
      if (!response.ok) throw new Error(payload.detail || `定位失败（${response.status}）`)
      if (payload?.analysis?.files?.length && payload.analysis.patch?.length) {
        const createdAtMs = Date.now()
        const historyId = `history-${createdAtMs}`
        setAnalysis(payload.analysis)
        setActiveHistoryId(historyId)
        setHistoryRecords((records) => {
          const nextRecords = [
          {
            id: historyId,
            createdAtMs,
            createdAt: '刚刚',
            title: payload.analysis.issue || payload.analysis.title || issue,
            summary: payload.analysis.summary || '已完成一次 ArkTS 缺陷分析。',
            score: payload.analysis.score ?? 0,
            severity: payload.analysis.severity || '待确认',
            fileCount: payload.analysis.files.length,
            analysis: payload.analysis,
          },
          ...records,
          ].slice(0, 50)
          persistHistory(nextRecords)
          return nextRecords
        })
      }
    } catch (error) {
      if (requestVersion !== analysisRequestVersion.current) return
      setServiceError(error.message || '定位失败，本地服务未返回结果')
    } finally {
      window.setTimeout(() => {
        if (requestVersion === analysisRequestVersion.current) setIsRunning(false)
      }, 450)
    }
  }

  const copyPatch = async () => {
    try {
      await navigator.clipboard.writeText(patchText)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1600)
    } catch {
      setCopied(false)
    }
  }

  const openHistoryRecord = (record) => {
    setActiveHistoryId(record.id || null)
    setAnalysis(record.analysis || null)
    setIssue(record.title || '')
    setSelectedFileIndex(0)
    setActiveNav('定位')
  }

  const saveSettings = () => {
    const normalizedOpenAiBaseUrl = openAiBaseUrl.trim().replace(/\/$/, '')
    const normalizedDeepSeekUrl = deepSeekUrl.trim().replace(/\/$/, '')
    setOpenAiKey(openAiKey.trim())
    setOpenAiBaseUrl(normalizedOpenAiBaseUrl)
    setOpenAiModel(openAiModel.trim())
    setDeepSeekKey(deepSeekKey.trim())
    setDeepSeekUrl(normalizedDeepSeekUrl)
    setDeepSeekModel(deepSeekModel.trim())
    writeStoredSetting('defectLens.openAiKey', openAiKey.trim())
    writeStoredSetting('defectLens.openAiBaseUrl', normalizedOpenAiBaseUrl)
    writeStoredSetting('defectLens.openAiModel', openAiModel.trim())
    writeStoredSetting('defectLens.deepSeekKey', deepSeekKey.trim())
    writeStoredSetting('defectLens.deepSeekUrl', normalizedDeepSeekUrl)
    writeStoredSetting('defectLens.deepSeekModel', deepSeekModel.trim())
    writeStoredSetting('defectLens.includeDocMeta', String(includeDocMeta))
    const settings = {
      openAiKey: openAiKey.trim(),
      openAiBaseUrl: normalizedOpenAiBaseUrl,
      openAiModel: openAiModel.trim(),
      deepSeekKey: deepSeekKey.trim(),
      deepSeekUrl: normalizedDeepSeekUrl,
      deepSeekModel: deepSeekModel.trim(),
      includeDocMeta,
    }
    fetch(`${apiRoot}/api/settings`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ settings }),
    }).catch(() => undefined)
    setSettingsOpen(false)
  }

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand-lockup">
          <div className="brand-mark"><Sparkles size={16} strokeWidth={2.4} /></div>
          <div>
            <div className="brand-name">Defect Lens</div>
            <div className="brand-subtitle">DevEco Studio Plugin</div>
          </div>
        </div>
        <div className="project-switcher" title="当前项目">
          <span>{projectPath ? projectPath.split(/[\\/]/).filter(Boolean).pop() : '等待 DevEco 项目'}</span>
        </div>
        <div className="topbar-actions">
          <span className="connection-pill"><span className="status-dot" /> 本地服务就绪</span>
          <button className="icon-button" aria-label="帮助" title="帮助"><CircleHelp size={17} /></button>
          <button className="icon-button" aria-label="设置 API Key" title="设置 API Key" onClick={() => setSettingsOpen(true)}><Settings2 size={17} /></button>
        </div>
      </header>

      <div className="workspace">
        <nav className="nav-rail" aria-label="插件导航">
          <button className={`rail-button ${activeNav === '定位' ? 'active' : ''}`} onClick={() => {
            const latest = getLatestHistoryRecord(historyRecords)
            setActiveHistoryId(latest?.id || null)
            setAnalysis(latest?.analysis || null)
            setIssue(latest?.title || '')
            setSelectedFileIndex(0)
            setActiveNav('定位')
          }} title="缺陷定位"><Search size={18} /><span>定位</span></button>
          <button className={`rail-button ${activeNav === '历史' ? 'active' : ''}`} onClick={() => setActiveNav('历史')} title="分析历史"><Gauge size={18} /><span>历史</span></button>
          <button className={`rail-button ${activeNav === '配置' ? 'active' : ''}`} onClick={() => setSettingsOpen(true)} title="服务配置"><KeyRound size={18} /><span>配置</span></button>
          <div className="rail-spacer" />
          <div className="rail-version">v0.1</div>
        </nav>

        <main className="main-content">
          {activeNav === '历史' ? (
            <HistoryView records={historyRecords} now={historyNow} onOpen={openHistoryRecord} onClear={clearHistory} />
          ) : (
            <>
          <div className="content-heading">
            <div>
              <div className="eyebrow"><Zap size={13} /> ARKTS DEFECT WORKBENCH</div>
              <h1>缺陷定位</h1>
              <p>描述现象，快速锁定 ArkTS 文件、函数与修复方向。</p>
            </div>
            <div className="heading-meta"><GitBranch size={14} /> main <span className="divider" /> <ShieldCheck size={14} /> 只读分析</div>
          </div>

          <section className="query-panel panel-surface">
            <div className="panel-label"><MessageSquareText size={15} /> 问题描述</div>
            <textarea
              value={issue}
              onChange={(event) => setIssue(event.target.value)}
              onKeyDown={(event) => {
                handleTextControlKeyDown(event)
                if (event.defaultPrevented) return
                if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') {
                  event.preventDefault()
                  runAnalysis()
                }
              }}
              placeholder="例如：点击提交后页面没有响应，控制台出现 xxx"
            />
            <div className="query-footer">
              <div className="query-hints"><span className="hint-key">⌘ ↵</span> 开始定位 <span className="hint-separator">·</span> 先生成依赖图谱和项目文档</div>
              <div className="query-actions">
              <button className="secondary-button" onClick={prepareProject} disabled={prepareState.status === 'running' || !projectPath.trim()}>
                {prepareState.status === 'running' ? <LoaderCircle size={15} className="spin" /> : <Network size={15} />}
                {prepareState.status === 'running' ? '生成中' : '生成依赖图谱和项目文档'}
              </button>
              <button className="primary-button" onClick={runAnalysis} disabled={isRunning || !issue.trim() || !isPrepared}>
                {isRunning ? <LoaderCircle size={16} className="spin" /> : <Play size={15} fill="currentColor" />}
                {isRunning ? '分析中' : isPrepared ? '开始定位' : '请先生成产物'}
              </button>
              </div>
            </div>
            {(prepareState.status !== 'idle' || serviceError) && <PrepareProgress state={prepareState} error={serviceError} />}
          </section>

          {analysis?.files?.length ? <>
          <div className="results-toolbar">
            <div className="toolbar-title"><span className="result-count">01</span> 最近一次分析 <span className="toolbar-dot" /> {displayedHistoryRecord ? formatHistoryTime(displayedHistoryRecord, historyNow) : '刚刚完成'}</div>
            <button className="text-button" onClick={() => setContextOpen(true)} disabled={!selectedFile}><ArrowUpRight size={14} /> 查看完整上下文</button>
          </div>

          <section className="analysis-grid">
            <div className="panel-surface location-panel">
              <div className="panel-heading-row">
                <div><div className="panel-label"><AlertCircle size={15} className="red-icon" /> 定位结果</div><div className="panel-caption">按置信度排序的相关代码位置</div></div>
                <div className="risk-badge"><span /> {analysis.severity}</div>
              </div>
              <div className="issue-summary">
                <div className="summary-score"><strong>{analysis.score}</strong><span>/100</span><small>定位置信度</small></div>
                <div className="summary-copy"><h2 title={analysis.title}>{resultTitle(analysis.title)}</h2><p>{analysis.summary}</p></div>
              </div>
              <div className="file-list">
                {analysis.files.map((file, index) => (
                  <button
                    className={`file-row ${index === selectedFileIndex ? 'selected' : ''}`}
                    key={file.path}
                    onClick={() => setSelectedFileIndex(index)}
                    aria-pressed={index === selectedFileIndex}
                  >
                    <span className={`file-icon ${file.tone}`}><FileCode2 size={16} /></span>
                    <span className="file-main"><strong>{file.name}</strong><small>{file.path}</small></span>
                    <span className="file-location">L {file.line}</span>
                    <span className={`file-kind ${file.tone}`}>{file.kind}</span>
                    <span className="confidence"><i style={{ width: `${file.confidence}%` }} /><em>{file.confidence}%</em></span>
                  </button>
                ))}
              </div>
            </div>

            <div className="panel-surface function-panel">
              <div className="panel-label"><Code2 size={15} /> 函数上下文</div>
              <div className="panel-caption">最可能的故障入口</div>
              <div className="function-chip"><span className="function-dot" /> {selectedFunctionName}</div>
              <div className="code-preview" aria-label="函数上下文代码">
                <div className="code-scroll-content">
                  {selectedContextLines.map((contextLine) => (
                    <div className={`code-line ${contextLine.highlight ? 'highlight' : ''}`} key={`${contextLine.line}-${contextLine.code}`}>
                      <span>{contextLine.line}</span>
                      <code>{contextLine.highlight ? <mark>{contextLine.code}</mark> : contextLine.code}</code>
                    </div>
                  ))}
                </div>
              </div>
              <div className="context-note"><span className="note-bar" /><span className="context-advice"><strong>问题定位与修改建议</strong><span>{selectedRepairAdvice}</span></span></div>
            </div>
          </section>

          <section className="panel-surface patch-panel">
            <div className="panel-heading-row">
              <div><div className="panel-label"><TerminalSquare size={15} /> 建议 Patch</div><div className="panel-caption">可直接应用于当前分支，修改前请先确认上下文</div></div>
              <div className="patch-actions"><span className="patch-status"><Check size={13} /> 已通过静态检查</span><button className="icon-text-button" onClick={copyPatch}>{copied ? <Check size={14} /> : <Clipboard size={14} />}{copied ? '已复制' : '复制 Patch'}</button></div>
            </div>
            <div className="patch-code">
              <div className="patch-scroll-content">
                {selectedPatch.map(([line, type], index) => {
                  const normalized = normalizePatchLine(line, type)
                  return <div className={`patch-line ${type}`} key={`${line}-${index}`}><span>{type === 'meta' ? '' : type === 'add' ? '+' : type === 'remove' ? '−' : ' '}</span><code>{type === 'meta' ? line : normalized}</code></div>
                })}
              </div>
            </div>
            <div className="patch-footer"><span><span className="legend add" /> 新增 {selectedPatchStats.additions} 行 <span className="legend remove" /> 删除 {selectedPatchStats.removals} 行</span><span className="patch-target"><FileCode2 size={13} /> {selectedFile?.patchTarget ?? selectedFile?.path}</span></div>
          </section>
          </> : (
            <section className="panel-surface analysis-empty">
              <Search size={25} />
              <strong>暂无分析记录</strong>
              <span>完成一次 ArkTS 缺陷定位后，最新结果会显示在这里。</span>
            </section>
          )}
            </>
          )}
        </main>
      </div>

      {settingsOpen && <div className="modal-backdrop" onMouseDown={(event) => event.target === event.currentTarget && setSettingsOpen(false)}>
        <div className="settings-modal" role="dialog" aria-modal="true" aria-labelledby="settings-title">
          <div className="modal-header"><div><div className="eyebrow"><KeyRound size={13} /> CONNECTION</div><h2 id="settings-title">服务配置</h2></div><button className="icon-button" onClick={() => setSettingsOpen(false)} aria-label="关闭"><X size={18} /></button></div>
          <p className="modal-description">插件内 Python 服务只监听本机回环地址。以下凭据仅保存在当前用户本地，不会写入项目文件。</p>
          <div className="settings-section-title"><Sparkles size={14} /> 缺陷定位、修复</div>
          <label className="field-label" htmlFor="openai-key">缺陷定位、修复_API_KEY</label>
          <div className="input-wrap"><KeyRound size={15} /><input id="openai-key" type="password" value={openAiKey} onChange={(event) => setOpenAiKey(event.target.value)} onKeyDown={handleTextControlKeyDown} placeholder="sk-..." /></div>
          <label className="field-label" htmlFor="openai-url">缺陷定位、修复_BASE_URL</label>
          <div className="input-wrap"><TerminalSquare size={15} /><input id="openai-url" type="url" value={openAiBaseUrl} onChange={(event) => setOpenAiBaseUrl(event.target.value)} onKeyDown={handleTextControlKeyDown} placeholder="https://api.openai.com/v1" /></div>
          <label className="field-label" htmlFor="openai-model">缺陷定位、修复_MODEL</label>
          <div className="input-wrap"><Sparkles size={15} /><input id="openai-model" type="text" value={openAiModel} onChange={(event) => setOpenAiModel(event.target.value)} onKeyDown={handleTextControlKeyDown} placeholder="gpt-4o-mini" /></div>
          <div className="settings-section-title"><Zap size={14} /> 依赖生成</div>
          <label className="field-label" htmlFor="deepseek-key">依赖生成_API_KEY</label>
          <div className="input-wrap"><KeyRound size={15} /><input id="deepseek-key" type="password" value={deepSeekKey} onChange={(event) => setDeepSeekKey(event.target.value)} onKeyDown={handleTextControlKeyDown} placeholder="your-key" /></div>
          <label className="field-label" htmlFor="deepseek-url">依赖生成_BASE_URL</label>
          <div className="input-wrap"><TerminalSquare size={15} /><input id="deepseek-url" type="url" value={deepSeekUrl} onChange={(event) => setDeepSeekUrl(event.target.value)} onKeyDown={handleTextControlKeyDown} placeholder="https://api.siliconflow.cn/v1" /></div>
          <label className="field-label" htmlFor="deepseek-model">依赖生成_MODEL</label>
          <div className="input-wrap"><Sparkles size={15} /><input id="deepseek-model" type="text" value={deepSeekModel} onChange={(event) => setDeepSeekModel(event.target.value)} onKeyDown={handleTextControlKeyDown} placeholder="deepseek-ai/DeepSeek-V3" /></div>
          <label className="checkbox-row"><input type="checkbox" checked={includeDocMeta} onChange={(event) => setIncludeDocMeta(event.target.checked)} /><span>准备时生成可选 doc_meta 函数元数据</span></label>
          <div className="modal-footnote"><ShieldCheck size={14} /> 当前项目：{projectPath || '等待 DevEco Studio 注入项目路径'}</div>
          <div className="modal-actions"><button className="secondary-button" onClick={() => setSettingsOpen(false)}>取消</button><button className="primary-button" onClick={saveSettings}><Check size={15} /> 保存设置</button></div>
        </div>
      </div>}

      {contextOpen && selectedFile && <div className="modal-backdrop" onMouseDown={(event) => event.target === event.currentTarget && setContextOpen(false)}>
        <div className="context-modal" role="dialog" aria-modal="true" aria-labelledby="context-title">
          <div className="modal-header">
            <div>
              <div className="eyebrow"><Code2 size={13} /> FULL CONTEXT</div>
              <h2 id="context-title">{selectedFile.name}</h2>
              <div className="context-file-path">{selectedFile.path}</div>
            </div>
            <button className="icon-button" onClick={() => setContextOpen(false)} aria-label="关闭完整上下文" title="关闭"><X size={18} /></button>
          </div>

          <div className="context-summary-bar">
            <span><FileCode2 size={14} /> L {selectedFile.line}</span>
            <span><Code2 size={14} /> {selectedFunctionName}</span>
            <span className={`context-risk ${selectedFile.tone}`}>{selectedFile.kind}</span>
          </div>

          <section className="context-modal-section">
            <div className="panel-label"><Code2 size={15} /> 函数上下文</div>
            <div className="context-modal-caption">完整显示当前函数前后的代码范围</div>
            <div className="code-preview context-expanded-code">
              <div className="code-scroll-content">
                {selectedExpandedContextLines.length ? selectedExpandedContextLines.map((contextLine) => (
                  <div className={`code-line ${contextLine.highlight ? 'highlight' : ''}`} key={`full-${contextLine.line}-${contextLine.code}`}>
                    <span>{contextLine.line}</span>
                    <code>{contextLine.highlight ? <mark>{contextLine.code}</mark> : contextLine.code}</code>
                  </div>
                )) : <div className="context-empty">暂无可展开的上下文代码</div>}
              </div>
            </div>
            <div className="context-note"><span className="note-bar" /><span className="context-advice"><strong>问题定位与修改建议</strong><span>{selectedRepairAdvice}</span></span></div>
          </section>


          <div className="context-modal-footer">
            <span className="context-footer-path"><FileCode2 size={13} /> {selectedFile.path}</span>
            <button className="secondary-button" onClick={() => setContextOpen(false)}><Check size={15} /> 完成</button>
          </div>
        </div>
      </div>}
    </div>
  )
}

export default App

const rootElement = document.getElementById('root')
const appRoot = window.__DEFECT_LENS_ROOT__ ?? createRoot(rootElement)
window.__DEFECT_LENS_ROOT__ = appRoot
appRoot.render(<App />)
