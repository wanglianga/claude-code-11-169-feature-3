import { useCallback, useEffect, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import {
  ApiError, api, fen, fmtTime,
  DISPUTE_CLASS_LABEL, FACE_LABEL, QUALITY_LABEL, DISPUTE_DECISION_LABEL,
  VERDICT_LABEL, REVIEW_TRIGGER_LABEL, CUSTODY_STATUS_LABEL, SEAL_STATUS_LABEL,
  CASE_STATUS_LABEL, PROTOCOL_LABEL, DISPUTE_ACTION_LABEL,
} from '../api'
import { useAuth } from '../auth'
import { Badge, Button, Card, Empty, ErrorBox, Field, Loading, Modal, useToast } from '../components/ui'

const STAFF_ROLES = ['cs', 'warehouse', 'adjudicator', 'capture', 'verifier', 'finance', 'admin']
const ROLE_CN: Record<string, string> = {
  customer: '顾客', cs: '客服', warehouse: '仓管', finance: '财务', dispatch: '补发岗',
  admin: '管理员', adjudicator: '独立裁定员', capture: '拍录岗', verifier: '核验岗',
}
const FACE_OPTIONS = ['LID_TOP', 'LID_EDGE', 'FRONT', 'BACK', 'LEFT', 'RIGHT', 'BOTTOM', 'INTERIOR']

function toneBadge(map: Record<string, { label: string; tone: string }>, code?: string | null) {
  if (!code) return null
  const m = map[code]
  return <Badge tone={m?.tone || 'gray'}>{m?.label || code}</Badge>
}

function Hash({ h }: { h?: string | null }) {
  if (!h) return <span className="tiny">—</span>
  return <span className="mono hash" title={h}>{h.slice(0, 12)}…</span>
}

function EvThumb({ ev, onOpen }: { ev: any; onOpen: (ev: any) => void }) {
  return (
    <button type="button" className="ev-thumb-btn" onClick={() => onOpen(ev)} title="点击查看大图与元数据">
      <img src={api.disputeArtifactUrl(ev.id)} alt={ev.title} loading="lazy" />
    </button>
  )
}

function MetaRow({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="meta-row"><span className="meta-k">{label}</span><span className="meta-v">{children}</span></div>
  )
}

// ================================================================ 列表页

export default function DisputesList() {
  const toast = useToast()
  const nav = useNavigate()
  const { user } = useAuth()
  const [batches, setBatches] = useState<any[] | null>(null)
  const [compare, setCompare] = useState<any>(null)
  const [running, setRunning] = useState<string>('')
  const [showCreate, setShowCreate] = useState(false)

  const load = useCallback(async () => {
    setBatches(await api.disputeBatches())
  }, [])
  useEffect(() => {
    load().catch((e) => toast('error', e.message))
    api.disputeCompare().then(setCompare).catch(() => {})
  }, [load, toast])

  const runScenario = async (key: string, batchId: string) => {
    setRunning(key)
    try {
      const r = await api.runScenario(key)
      if (!r.ok) {
        toast('error', `剧本存在失败断言：${(r.checks || []).filter((c: any) => !c.ok).map((c: any) => c.name).join('；') || r.error || ''}`)
      } else {
        toast('success', `剧本「${r.title}」${r.checks?.filter((c: any) => c.ok).length}/${r.checks?.length} 断言通过，进入工作台`)
        nav(`/disputes/${batchId}`)
      }
      await load()
    } catch (e: any) {
      toast('error', e.message)
    } finally {
      setRunning('')
    }
  }

  if (!batches) return <Loading text="加载争议批次…" />
  const canCreate = user && (user.role === 'cs' || user.role === 'admin')

  return (
    <>
      <div className="page-head spread">
        <div>
          <h1>退货争议与材料保全工作台</h1>
          <p>
            虚构收纳盒 · 明示商家约定 <b>BOX_DISPUTE_AGREEMENT_V1</b>（不判断真实法律责任）。
            顾客就<b>具体件、具体差异</b>主张，原仓检人逐项回应，独立裁定员核双方可质疑事实并作有理由决定；
            证据分四类并记录拍录者/时间/件号/可见面/未知部分与哈希。本平台选定保全组织：
            <b>原物封签留存 SEAL_RETAIN_V1</b>（10 件第0日收到、第5日裁定 → 50 件日；两岗 50 分钟）。
          </p>
        </div>
        <div className="row">
          {canCreate && <Button variant="default" onClick={() => setShowCreate(true)}>新建空白批次</Button>}
          <Button variant="primary" disabled={running === 'box-dispute-seal'}
            onClick={() => runScenario('box-dispute-seal', 'DBX-SEAL-10')}>
            {running === 'box-dispute-seal' ? '五日剧本演算中…' : '▶ 运行封签五日完整演示'}
          </Button>
          <Button variant="warn" disabled={running === 'box-package-missing'}
            onClick={() => runScenario('box-package-missing', 'DBX-PKG-10')}>
            {running === 'box-package-missing' ? '对照剧本演算中…' : '运行证据包缺底对照'}
          </Button>
        </div>
      </div>

      {compare && (
        <Card title="两种商家认可的保全协议 · 十日样例真实数字对照（本平台落实封签留存）" className="mb-0">
          <div className="grid grid-2">
            <div className="protocol-card protocol-chosen">
              <div className="spread">
                <b>{compare.seal_retain.name_cn}</b><Badge tone="green">本平台选定</Badge>
              </div>
              <p className="muted">{compare.seal_retain.desc}</p>
              <div className="stat-strip">
                <div><b>{compare.seal_retain.sample_item_days}</b><span>件日占用</span></div>
                <div><b>{compare.seal_retain.sample_work_minutes}</b><span>两岗工时(分钟)</span></div>
                <div><b>第{compare.seal_retain.release_day}日</b><span>裁定/释放</span></div>
              </div>
              <div className="tiny">演算：{compare.seal_retain.occupancy_calc}；{compare.seal_retain.work_calc}</div>
              <div className="check-row check-ok mt-8"><span className="check-icon">✓</span><span>第3日底面裂纹可追加授权补核</span></div>
            </div>
            <div className="protocol-card">
              <div className="spread">
                <b>{compare.evidence_package.name_cn}</b><Badge tone="amber">对照办法（剧本演示）</Badge>
              </div>
              <p className="muted">{compare.evidence_package.desc}</p>
              <div className="stat-strip">
                <div><b>{compare.evidence_package.sample_item_days}</b><span>件日占用</span></div>
                <div><b>{compare.evidence_package.sample_work_minutes}</b><span>两岗工时(分钟)</span></div>
                <div><b>第{compare.evidence_package.release_day}日</b><span>获准转出</span></div>
              </div>
              <div className="tiny">演算：{compare.evidence_package.occupancy_calc}；{compare.evidence_package.work_calc}</div>
              <div className="check-row check-bad mt-8"><span className="check-icon">✗</span><span>第3日发现底面未拍且实物已释放 → 缺证，按约商家承担，禁止别件底图顶替</span></div>
            </div>
          </div>
          <div className="demo-chips mt-12">
            {['① 只交有利角度', '② 原经办冒充独立员被拒', '③ 同图跨件哈希告警', '④ 封存中擅自拆物→复核', '⑤ 裁定时新凭证显式处理', '回避/封签/归错件三类复核不删原观点', '裁定锁件锁额·调整单付款'].map((t) => (
              <span key={t} className="demo-chip">{t}</span>
            ))}
          </div>
        </Card>
      )}

      <Card title={`争议批次（${batches.length}）`}>
        {batches.length === 0 ? (
          <Empty text="还没有争议批次。点击右上角「运行封签五日完整演示」，将用与页面相同的领域服务真实生成 10 件带件标记资料、封签、流转、补核、裁定与钱款调整。" />
        ) : (
          <div className="table-wrap">
            <table className="tbl">
              <thead><tr><th>批次</th><th>保全协议</th><th>顾客</th><th>件数/材料</th><th>争议/未结复核</th><th>占用</th><th>状态</th><th></th></tr></thead>
              <tbody>
                {batches.map((b) => (
                  <tr key={b.id} className="clickable" onClick={() => nav(`/disputes/${b.id}`)}>
                    <td><b>{b.id}</b><div className="tiny mono">{b.order_id}</div></td>
                    <td><Badge tone={b.protocol === 'SEAL_RETAIN_V1' ? 'violet' : 'amber'}>{PROTOCOL_LABEL[b.protocol] || b.protocol}</Badge></td>
                    <td>{b.label?.customer_id === 'u_he' ? '何雨（u_he）' : '林晓（u_lin）'}<div className="tiny">{fen(b.unit_price_fen)}/件</div></td>
                    <td>{b.unit_count} 件 / {b.evidence_count} 份材料</td>
                    <td>{b.case_count} 案 / <span style={{ color: b.open_reviews ? 'var(--red)' : undefined }}>{b.open_reviews} 未结复核</span></td>
                    <td><b>{b.total_item_days}</b> 件日<div className="tiny">{b.work_minutes} 分钟工时</div></td>
                    <td><Badge tone={b.status === 'CLOSED' ? 'green' : 'amber'}>{b.status === 'CLOSED' ? '保全结束' : '进行中'}</Badge></td>
                    <td><Button size="sm" variant="primary">进入工作台</Button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      {showCreate && <CreateBatchModal onClose={() => setShowCreate(false)} onDone={async (id) => { setShowCreate(false); await load(); nav(`/disputes/${id}`) }} />}
    </>
  )
}

function CreateBatchModal({ onClose, onDone }: { onClose: () => void; onDone: (id: string) => void }) {
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  const [form, setForm] = useState({
    batch_id: `DBX-MANUAL-${Math.floor(Math.random() * 900 + 100)}`,
    customer_id: 'u_lin', price_fen: 7900,
    sender_name: '林晓', sender_phone: '13800138000', sender_address: '上海市浦东新区演练路88号3栋502室',
  })
  const set = (k: string, v: any) => setForm((f) => ({ ...f, [k]: v }))
  const submit = async () => {
    setBusy(true)
    try {
      const b = await api.disputeCreateBatch({
        batch_id: form.batch_id, protocol: 'SEAL_RETAIN_V1', customer_id: form.customer_id,
        price_fen: Number(form.price_fen), unit_count: 10,
        label: { sender_name: form.sender_name, sender_phone: form.sender_phone, sender_address: form.sender_address },
      })
      toast('success', `批次 ${b.id} 已建立：10 件第0日收到，可在工作台逐件拍录/封签/立案`)
      onDone(b.id)
    } catch (e: any) { toast('error', e.message) } finally { setBusy(false) }
  }
  return (
    <Modal open title="新建封签留存争议批次（手动演练）" onClose={onClose} wide>
      <div className="grid grid-2">
        <Field label="批次号"><input value={form.batch_id} onChange={(e) => set('batch_id', e.target.value)} /></Field>
        <Field label="顾客用户 ID"><input value={form.customer_id} onChange={(e) => set('customer_id', e.target.value)} /></Field>
        <Field label="每件单价（分）"><input type="number" value={form.price_fen} onChange={(e) => set('price_fen', e.target.value)} /></Field>
        <Field label="寄件人姓名"><input value={form.sender_name} onChange={(e) => set('sender_name', e.target.value)} /></Field>
        <Field label="寄件电话（PII）"><input value={form.sender_phone} onChange={(e) => set('sender_phone', e.target.value)} /></Field>
        <Field label="寄件地址（PII）"><input value={form.sender_address} onChange={(e) => set('sender_address', e.target.value)} /></Field>
      </div>
      <p className="tiny muted mt-8">将同时建立 10 件具体件与已支付订单（原付款记录保留）；随后可在「双方争点」开立案件并逐岗操作。</p>
      <div className="row right mt-16"><Button onClick={onClose}>取消</Button><Button variant="primary" disabled={busy} onClick={submit}>{busy ? '创建中…' : '创建批次'}</Button></div>
    </Modal>
  )
}

// ================================================================ 批次工作台

const TABS = [
  { key: 'issues', label: '双方争点' },
  { key: 'responses', label: '仓检逐项回应' },
  { key: 'preservation', label: '实际材料保全' },
  { key: 'adjudication', label: '补核与独立裁定' },
  { key: 'money', label: '钱款调整' },
]

export function DisputeBatchPage() {
  const { batchId = '' } = useParams()
  const nav = useNavigate()
  const toast = useToast()
  const { user } = useAuth()
  const [bd, setBd] = useState<any>(null)
  const [cases, setCases] = useState<any[]>([])
  const [error, setError] = useState('')
  const [tab, setTab] = useState('issues')
  const [modal, setModal] = useState<{ kind: string; data?: any } | null>(null)
  const [viewer, setViewer] = useState<any>(null)
  const [clockDay, setClockDay] = useState(5)
  const [busy, setBusy] = useState('')

  const reload = useCallback(async () => {
    const b = await api.disputeBatch(batchId)
    setBd(b)
    const cs = await Promise.all((b.cases || []).map((c: any) => api.disputeCase(c.id).catch(() => null)))
    setCases(cs.filter(Boolean))
  }, [batchId])

  useEffect(() => {
    reload().catch((e: ApiError) => setError(e.message || '加载失败'))
  }, [reload])

  const act = async (key: string, fn: () => Promise<any>, okMsg?: string) => {
    setBusy(key)
    try {
      const r = await fn()
      if (okMsg) toast('success', okMsg)
      await reload()
      return r
    } catch (e: any) {
      toast('error', e.message || '操作被拒绝')
      return null
    } finally {
      setBusy('')
    }
  }

  if (error) return (
    <Card><ErrorBox text={error} /><div className="mt-12"><Button onClick={() => nav('/disputes')}>返回争议批次列表</Button></div></Card>
  )
  if (!bd || !user) return <Loading text="加载争议工作台…" />

  const role = user.role
  const can = (...roles: string[]) => roles.includes(role) || role === 'admin'
  const activeCase = cases[0] || null
  const isOwner = (c: any) => role === 'customer' && user.id === c.customer_id
  const isInspector = (c: any) => user.id === c.original_inspector_id

  const advanceClock = () => act('clock', () => api.disputeClock(batchId, clockDay, 9), `剧本时钟推进到第 ${clockDay} 日`)
  const doSealCheck = () => act('sealcheck', () => api.disputeSealCheck(batchId), '封签完整性检查完成')
  const doRelease = () => {
    if (!window.confirm('确认满足释放前置（封签协议：每件核验完成、案件已裁定且无未结复核；包协议：每件证据包齐全）后整批流转？')) return
    act('release', () => api.disputeReleaseBatch(batchId, { release_to: '获准处理方（演练：合规处置/再利用）', day: bd.protocol === 'SEAL_RETAIN_V1' ? 5 : 1 }), '整批已流转，占用按真实动作核算')
  }

  return (
    <>
      <div className="page-head">
        <div className="row" style={{ alignItems: 'flex-start' }}>
          <Button size="sm" onClick={() => nav('/disputes')}>← 批次列表</Button>
          <div>
            <h1 className="row">{bd.id} <Badge tone={bd.protocol === 'SEAL_RETAIN_V1' ? 'violet' : 'amber'}>{PROTOCOL_LABEL[bd.protocol]}</Badge>
              <Badge tone={bd.status === 'CLOSED' ? 'green' : 'amber'}>{bd.status === 'CLOSED' ? '保全已结束' : '保全进行中'}</Badge></h1>
            <p className="muted">
              {bd.product_title} · {bd.unit_count} 件 · 每件 {fen(bd.unit_price_fen)} · 订单 <span className="mono">{bd.order_id}</span> ·
              当前登录：<b>{user.name}（{ROLE_CN[role] || role}）</b>
            </p>
          </div>
        </div>
        <div className="row">
          <Field label="剧本时钟日">
            <select value={clockDay} onChange={(e) => setClockDay(Number(e.target.value))} style={{ width: 110 }}>
              {[0, 1, 2, 3, 4, 5].map((d) => <option key={d} value={d}>第 {d} 日</option>)}
            </select>
          </Field>
          <Button variant="default" disabled={busy === 'clock'} onClick={advanceClock}>推进时钟</Button>
          {can('verifier', 'warehouse', 'adjudicator') && <Button variant="default" disabled={busy === 'sealcheck'} onClick={doSealCheck}>封签完整性检查</Button>}
          {can('warehouse') && <Button variant="success" disabled={busy === 'release'} onClick={doRelease}>整批释放/转出</Button>}
        </div>
      </div>

      {/* 占用与 PII 概览 */}
      <div className="grid grid-4 mb-0">
        <Card className="stat-card"><div className="stat-num">{bd.occupancy.total_item_days}</div><div className="stat-label">占用件日（真实流转核算）</div></Card>
        <Card className="stat-card"><div className="stat-num">{bd.occupancy.total_routine_work_minutes}</div><div className="stat-label">两岗常规工时（分钟）</div></Card>
        <Card className="stat-card"><div className="stat-num">{bd.evidence.length}</div><div className="stat-label">带标记材料/封签影像</div></Card>
        <Card className="stat-card">
          <div className="stat-num" style={{ fontSize: 18, paddingTop: 6 }}>{bd.label?.pii_full ? '完整标签' : '脱敏标签'}</div>
          <div className="stat-label">{bd.label?.sender_name} · {bd.label?.sender_phone} · {bd.label?.sender_address}</div>
        </Card>
      </div>
      <p className="tiny muted mt-8">核算公式：{bd.occupancy.formula}。寄件标签地址/电话仅本案顾客与履职岗位可见；无关用户访问批次/材料返回 403。</p>

      <div className="tab-bar">
        {TABS.map((t) => (
          <button key={t.key} className={`tab-btn ${tab === t.key ? 'active' : ''}`} onClick={() => setTab(t.key)}>
            {t.label}
            {t.key === 'issues' && cases.some((c) => c.issues?.length) && <span className="tab-count">{cases.reduce((n, c) => n + c.issues.length, 0)}</span>}
            {t.key === 'adjudication' && bd.reviews?.some((r: any) => r.status === 'OPEN') && <span className="tab-dot" />}
          </button>
        ))}
      </div>

      {tab === 'issues' && (
        <IssuesTab bd={bd} cases={cases} user={user} can={can} setModal={setModal} reload={reload} act={act} />
      )}
      {tab === 'responses' && (
        <ResponsesTab bd={bd} cases={cases} user={user} can={can} setModal={setModal} />
      )}
      {tab === 'preservation' && (
        <PreservationTab bd={bd} cases={cases} user={user} can={can} setModal={setModal} setViewer={setViewer} act={act} busy={busy} />
      )}
      {tab === 'adjudication' && (
        <AdjudicationTab bd={bd} cases={cases} user={user} can={can} setModal={setModal} setViewer={setViewer} />
      )}
      {tab === 'money' && <MoneyTab bd={bd} cases={cases} user={user} can={can} reload={reload} act={act} busy={busy} toast={toast} />}

      {modal?.kind === 'createCase' && <CreateCaseModal batch={bd} onClose={() => setModal(null)} onDone={async () => { setModal(null); await reload(); toast('success', '争议案件已开立') }} />}
      {modal?.kind === 'createIssue' && <CreateIssueModal caseId={modal.data.caseId} onClose={() => setModal(null)} onDone={async () => { setModal(null); await reload(); toast('success', '顾客追加争点已登记（仍锁定本件与金额）') }} />}
      {modal?.kind === 'reply' && <ReplyModal caseId={modal.data.caseId} onClose={() => setModal(null)} onDone={async () => { setModal(null); await reload(); toast('success', '顾客答复已记录') }} />}
      {modal?.kind === 'recusal' && <RecusalModal caseId={modal.data.caseId} onClose={() => setModal(null)} onDone={async () => { setModal(null); await reload(); toast('success', '回避复核已开立') }} />}
      {modal?.kind === 'respond' && <RespondModal issue={modal.data.issue} onClose={() => setModal(null)} onDone={async () => { setModal(null); await reload(); toast('success', '原仓检人逐项回应已记录') }} />}
      {modal?.kind === 'challenge' && <ChallengeModal title={modal.data.title} placeholder={modal.data.placeholder}
        onSubmit={modal.data.submit} onClose={() => setModal(null)} onDone={async () => { setModal(null); await reload(); toast('success', '质疑已记录') }} />}
      {modal?.kind === 'capture' && <CaptureModal batch={bd} defaultUnit={modal.data?.unitId || activeCase?.unit_id || bd.units[0]?.id}
        defaultCaseId={activeCase?.id} onClose={() => setModal(null)} onDone={async () => { setModal(null); await reload(); toast('success', '带件标记资料已生成并计算哈希') }} />}
      {modal?.kind === 'suppApprove' && <SupplementModal mode="approve" batch={bd} unit={modal.data.unit} caseId={modal.data.caseId}
        onClose={() => setModal(null)} onDone={async () => { setModal(null); await reload(); toast('success', '补核项目已批准') }} />}
      {modal?.kind === 'suppExecute' && <SupplementModal mode="execute" batch={bd} unit={modal.data.unit} caseId={modal.data.caseId}
        onClose={() => setModal(null)} onDone={async () => { setModal(null); await reload(); toast('success', '补核完成：已授权开签→独立拍录→重新封签') }} />}
      {modal?.kind === 'tamper' && <TamperModal unit={modal.data.unit} onClose={() => setModal(null)}
        onDone={async () => { setModal(null); await reload(); toast('info', '擅拆动作已留痕，封签损坏复核已自动开立') }} />}
      {modal?.kind === 'crossAttempt' && <CrossAttemptModal batch={bd} unit={modal.data.unit} source={modal.data.source}
        onClose={() => setModal(null)} onDone={async () => { setModal(null); await reload() }} />}
      {modal?.kind === 'reviewResolve' && <ReviewResolveModal review={modal.data.review} cases={cases}
        onClose={() => setModal(null)} onDone={async () => { setModal(null); await reload(); toast('success', '复核已办结，影响说明与版本链接已留存') }} />}
      {modal?.kind === 'ruling' && <RulingModal caseData={modal.data.case} onClose={() => setModal(null)}
        onDone={async () => { setModal(null); await reload(); toast('success', '有理由裁定已落库（新版本，旧观点保留）') }} />}
      {viewer && <EvidenceViewer ev={viewer} onClose={() => setViewer(null)} />}
    </>
  )
}

// ---------------------------------------------------------------- 争点页

function IssuesTab({ bd, cases, user, can, setModal }: any) {
  const toast = useToast()
  if (cases.length === 0) {
    return (
      <Card title="双方争点">
        <Empty text="本批次尚未开立争议案件。" />
        {can('cs', 'admin', 'customer') && (
          <div className="mt-12">
            <Button variant="primary" onClick={() => setModal({ kind: 'createCase' })}>就具体件开立争议案件</Button>
            <span className="tiny muted ml-8">立案需选择具体件、原仓检人，并登记第一条「具体差异」主张</span>
          </div>
        )}
      </Card>
    )
  }
  return (
    <div className="grid" style={{ gap: 16 }}>
      {cases.map((c: any) => (
        <Card key={c.id} title={
          <span className="row">案件 {c.id} · 件号 <b className="mono">{c.unit_no}</b>
            {toneBadge(CASE_STATUS_LABEL, c.status)}
            <Badge tone="gray">锁定争议额 {fen(c.locked_amount_fen)}</Badge>
          </span>
        } extra={
          <span className="row">
            {user?.role === 'customer' && user.id === c.customer_id && (
              <Button size="sm" variant="primary" onClick={() => setModal({ kind: 'createIssue', data: { caseId: c.id } })}>追加争点（如底面裂纹）</Button>
            )}
            {c.rulings?.length > 0 && user?.role === 'customer' && user.id === c.customer_id && (
              <Button size="sm" variant="success" onClick={() => setModal({ kind: 'reply', data: { caseId: c.id } })}>顾客答复裁定</Button>
            )}
            {can('customer', 'cs', 'adjudicator', 'admin') && (
              <Button size="sm" variant="ghost" onClick={() => setModal({ kind: 'recusal', data: { caseId: c.id } })}>申请/记录回避</Button>
            )}
          </span>
        }>
          <div className="meta-grid">
            <MetaRow label="主张顾客">{c.customer?.name}（{c.customer_id}）</MetaRow>
            <MetaRow label="原仓检人">{c.original_inspector?.name}（{c.original_inspector_id}）</MetaRow>
            <MetaRow label="现任裁定员">{c.adjudicator_id ? (c.adjudicator_id === 'u_jd1' ? '周正 jd01' : c.adjudicator_id === 'u_jd2' ? '吴衡 jd02' : c.adjudicator_id) : '尚未指派'}</MetaRow>
            <MetaRow label="顾客答复">{c.customer_reply ? `${c.customer_reply}${c.customer_reply_note ? '：' + c.customer_reply_note : ''}` : '—'}</MetaRow>
          </div>
          <p className="muted mt-8"><b>案件摘要：</b>{c.claim_summary}</p>
          <div className="grid" style={{ gap: 12, marginTop: 12 }}>
            {c.issues.map((i: any, idx: number) => (
              <div key={i.id} className="issue-box">
                <div className="spread">
                  <div className="row">
                    <Badge tone="blue">争点 {c.issues.length > 1 ? `#${i.seq}` : ''} · 第{i.raised_day}日</Badge>
                    <b>{i.title}</b>
                    <Badge tone="gray">{FACE_LABEL[i.face] || i.face} · {i.defect}</Badge>
                    {i.finding && toneBadge(VERDICT_LABEL, i.finding)}
                  </div>
                  <span className="tiny mono">{i.id}</span>
                </div>
                <div className="statement customer-statement">
                  <div className="tiny"><b>顾客主张（双方自述 · {fmtTime(i.raised_at)}）</b></div>
                  <div>“{i.statement}”</div>
                  {i.challenge_text && <div className="challenge-note">质疑：{i.challenge_text} <span className="tiny">（{fmtTime(i.challenged_at)}）</span></div>}
                </div>
                {i.response_text ? (
                  <div className="statement warehouse-statement">
                    <div className="tiny"><b>原仓检人逐项回应 · {fmtTime(i.responded_at)}</b>（{i.responder_id === c.original_inspector_id ? '原经办本人' : i.responder_id}）</div>
                    <div>{i.response_text}</div>
                  </div>
                ) : (
                  <div className="tiny muted mt-8">原仓检人尚未逐项回应（见「仓检逐项回应」页）。</div>
                )}
                {i.finding_reason && <div className="finding-reason"><b>裁定认定理由：</b>{i.finding_reason}</div>}
              </div>
            ))}
          </div>
        </Card>
      ))}
    </div>
  )
}

// ---------------------------------------------------------------- 仓检回应页

function ResponsesTab({ bd, cases, user, can, setModal }: any) {
  if (cases.length === 0) return <Card><Empty text="暂无案件与争点。" /></Card>
  return (
    <Card title="原仓检人逐项回应与证据质疑（身份硬校验：非原经办不能替代回应）">
      <div className="grid" style={{ gap: 14 }}>
        {cases.flatMap((c: any) => c.issues.map((i: any) => {
          const mine = user?.id === c.original_inspector_id
          return (
            <div key={i.id} className="issue-box">
              <div className="spread">
                <div className="row"><b>{c.unit_no} · {i.title}</b><Badge tone="gray">{FACE_LABEL[i.face]}</Badge></div>
                {mine
                  ? <Button size="sm" variant="primary" onClick={() => setModal({ kind: 'respond', data: { issue: i } })}>{i.response_text ? '修改/补充回应' : '逐项回应'}</Button>
                  : <span className="tiny muted">回应义务人：{c.original_inspector?.name || c.original_inspector_id}（当前账号 {user?.name} 无权替代）</span>}
              </div>
              <div className="tiny muted mt-8">顾客主张：{i.statement}</div>
              {i.response_text && <div className="statement warehouse-statement mt-8">{i.response_text}</div>}
              <div className="row mt-8">
                {can('customer', 'cs', 'adjudicator', 'admin') && (
                  <Button size="sm" variant="ghost" onClick={() => setModal({
                    kind: 'challenge',
                    data: {
                      title: `质疑争点：${i.title}`,
                      placeholder: '例如：仓检结论是单方推断，模糊图不能证明裂纹形成时间…',
                      submit: (text: string) => api.disputeChallengeIssue(i.id, text),
                    },
                  })}>质疑该争点/回应</Button>
                )}
              </div>
            </div>
          )
        }))}
        <div className="sub-title mt-8">对具体材料的质疑</div>
        <div className="table-wrap">
          <table className="tbl">
            <thead><tr><th>材料</th><th>分类/质量</th><th>件号/可见面</th><th>质疑</th><th></th></tr></thead>
            <tbody>
              {bd.evidence.filter((e: any) => e.challenge_note).map((e: any) => (
                <tr key={e.id}>
                  <td><b>{e.title}</b><div className="tiny mono">{e.id}</div></td>
                  <td><Badge tone={DISPUTE_CLASS_LABEL[e.evidence_class]?.tone}>{DISPUTE_CLASS_LABEL[e.evidence_class]?.label}</Badge> <Badge tone={QUALITY_LABEL[e.quality]?.tone}>{QUALITY_LABEL[e.quality]?.label}</Badge></td>
                  <td className="mono">{e.unit_no}<div className="tiny">{(e.visible_faces_list || []).map((f: string) => FACE_LABEL[f] || f).join('、')}</div></td>
                  <td className="tiny" style={{ maxWidth: 360 }}>{e.challenge_note}<div className="tiny">{fmtTime(e.challenged_at)}</div></td>
                  <td></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {bd.evidence.filter((e: any) => e.challenge_note).length === 0 && <Empty text="尚无材料质疑记录（可在「实际材料保全」页对每份材料发起质疑）。" />}
      </div>
    </Card>
  )
}

// ---------------------------------------------------------------- 材料保全页

function PreservationTab({ bd, cases, user, can, setModal, setViewer, act, busy }: any) {
  const [classFilter, setClassFilter] = useState('ALL')
  const [unitFilter, setUnitFilter] = useState('ALL')
  const activeCase = cases[0] || null
  const evs = bd.evidence.filter((e: any) =>
    (classFilter === 'ALL' || e.evidence_class === classFilter) &&
    (unitFilter === 'ALL' || e.unit_id === unitFilter))

  const unitAction = (u: any) => (
    <span className="row" style={{ gap: 4 }}>
      {can('capture', 'warehouse', 'admin') && (
        <Button size="sm" onClick={() => setModal({ kind: 'capture', data: { unitId: u.id } })}>拍录</Button>
      )}
      {can('verifier', 'warehouse', 'admin') && (
        <Button size="sm" variant="default" disabled={busy === `verify-${u.id}`}
          onClick={() => act(`verify-${u.id}`, () => api.disputeVerify(u.id), `${u.unit_no} 核验完成（件号/哈希/可见面/完整性）`)}>核验</Button>
      )}
      {bd.protocol === 'EVIDENCE_PACKAGE_V1' && can('verifier', 'warehouse', 'admin') && !u.package_ready && (
        <Button size="sm" variant="success" disabled={busy === `pkg-${u.id}`}
          onClick={() => act(`pkg-${u.id}`, () => api.disputeConfirmPackage(u.id), `${u.unit_no} 证据包确认齐全`)}>确认证据包</Button>
      )}
      {bd.protocol === 'SEAL_RETAIN_V1' && can('warehouse', 'admin') && !bd.seals.some((s: any) => s.unit_id === u.id) && (
        <Button size="sm" variant="warn" disabled={busy === `seal-${u.id}`}
          onClick={() => act(`seal-${u.id}`, () => api.disputeSeal(u.id), `${u.unit_no} 已加贴封签并生成封签影像/哈希`)}>加贴封签</Button>
      )}
    </span>
  )

  return (
    <>
      <Card title="逐件保全状态与占用核算（动作全部追加流转事件，件日/工时由事件重算）">
        <div className="table-wrap">
          <table className="tbl">
            <thead><tr><th>件号</th><th>库位/状态</th><th>封签</th><th>收到→转出(日)</th><th>件日</th><th>两岗工时</th><th>操作</th></tr></thead>
            <tbody>
              {bd.units.map((u: any) => {
                const seal = bd.seals.find((s: any) => s.unit_id === u.id)
                const occ = bd.occupancy.per_unit.find((p: any) => p.unit_no === u.unit_no)
                return (
                  <tr key={u.id}>
                    <td><b className="mono">{u.unit_no}</b><div className="tiny mono">{u.id}</div></td>
                    <td>{toneBadge(CUSTODY_STATUS_LABEL, u.custody_status)}<div className="tiny">{u.location}</div></td>
                    <td>{seal ? <span>{toneBadge(SEAL_STATUS_LABEL, seal.status)}<div className="tiny mono">{seal.seal_no}</div></span> : <span className="tiny">—（证据包协议无封签）</span>}</td>
                    <td className="nowrap">{occ?.receive_day ?? 0} → {occ?.release_day ?? '—'}</td>
                    <td><b>{occ?.item_days ?? 0}</b></td>
                    <td>{occ?.routine_work_minutes ?? 0} 分钟{occ?.extra_work_minutes ? `（+补核${occ.extra_work_minutes}）` : ''}</td>
                    <td>{unitAction(u)}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </Card>

      <Card title="对抗演练动作（题目五个演示点的可交互复现）">
        <div className="row">
          {activeCase && can('cs', 'adjudicator', 'admin') && bd.protocol === 'SEAL_RETAIN_V1' && (
            <Button variant="warn" onClick={() => setModal({ kind: 'suppApprove', data: { unit: activeCase.unit_id, caseId: activeCase.id } })}>批准追加补核项目（如底面）</Button>
          )}
          {activeCase && can('verifier', 'warehouse', 'admin') && bd.protocol === 'SEAL_RETAIN_V1' && (
            <Button variant="primary" onClick={() => setModal({ kind: 'suppExecute', data: { unit: activeCase.unit_id, caseId: activeCase.id } })}>执行授权补核（开签→拍底面→重封）</Button>
          )}
          {can('warehouse', 'admin') && (
            <Button variant="danger" onClick={() => setModal({ kind: 'tamper', data: { unit: activeCase?.unit_id || bd.units[6]?.id } })}>模拟封存中擅自拆物</Button>
          )}
          {can('warehouse', 'capture', 'admin') && bd.evidence.length > 0 && (
            <Button variant="danger" onClick={() => setModal({
              kind: 'crossAttempt',
              data: { unit: activeCase?.unit_id || bd.units[6]?.id, source: bd.evidence.find((e: any) => e.cross_unit_duplicate) || bd.evidence[0] },
            })}>模拟拿别件图补本件（同图跨件顶替）</Button>
          )}
          <span className="tiny muted">这些动作与演练剧本走同一领域服务：违规擅拆会留痕并自动开复核；跨件顶替会被 CROSS_UNIT_HASH 拒绝。</span>
        </div>
      </Card>

      <Card title={`带件标记的各面资料 / 封签影像（${evs.length} 份；SVG 实际生成、sha256 落库）`}
        extra={<span className="row">
          <select value={classFilter} onChange={(e) => setClassFilter(e.target.value)} style={{ width: 170 }}>
            <option value="ALL">全部分类</option>
            {Object.entries(DISPUTE_CLASS_LABEL).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
          </select>
          <select value={unitFilter} onChange={(e) => setUnitFilter(e.target.value)} style={{ width: 170 }}>
            <option value="ALL">全部件号</option>
            {bd.units.map((u: any) => <option key={u.id} value={u.id}>{u.unit_no}</option>)}
          </select>
        </span>}>
        <div className="ev-grid">
          {evs.map((e: any) => (
            <div key={e.id} className={`ev-card ${e.cross_unit_duplicate ? 'ev-cross' : ''} ${e.status === 'EXCLUDED' ? 'ev-excluded' : ''}`}>
              <EvThumb ev={e} onOpen={setViewer} />
              <div className="ev-body">
                <div className="ev-title" title={e.title}>{e.title}</div>
                <div className="row" style={{ gap: 4 }}>
                  <Badge tone={DISPUTE_CLASS_LABEL[e.evidence_class]?.tone}>{DISPUTE_CLASS_LABEL[e.evidence_class]?.label}</Badge>
                  {toneBadge(QUALITY_LABEL, e.quality)}
                  {e.cross_unit_duplicate && <Badge tone="red">同图跨件</Badge>}
                  {e.status === 'EXCLUDED' && <Badge tone="gray">已排除</Badge>}
                  {e.approved === 1 && e.status === 'APPROVED' && <Badge tone="green">裁定获准</Badge>}
                </div>
                <MetaRow label="件号"><b className="mono">{e.unit_no}</b></MetaRow>
                <MetaRow label="拍录者">{e.capturer_name}（{e.capturer_id}）</MetaRow>
                <MetaRow label="形成时间">{fmtTime(e.captured_at)}</MetaRow>
                {e.registered_at && e.registered_at !== e.captured_at && <MetaRow label="入册时间">{fmtTime(e.created_at)}</MetaRow>}
                <MetaRow label="可见面">{(e.visible_faces_list || []).map((f: string) => FACE_LABEL[f] || f).join('、') || '—'}</MetaRow>
                <MetaRow label="未知部分"><span className="tiny">{e.unknown_parts || '未声明'}</span></MetaRow>
                <MetaRow label="sha256"><Hash h={e.content_hash} /></MetaRow>
                <div className="row mt-8">
                  {can('customer', 'cs', 'adjudicator', 'admin') && e.status !== 'EXCLUDED' && (
                    <Button size="sm" variant="ghost" onClick={() => setModal({
                      kind: 'challenge',
                      data: { title: `质疑材料：${e.title}`, placeholder: '说明质疑理由（模糊/角度不全/件号不符/哈希问题…）',
                        submit: (text: string) => api.disputeChallengeEvidence(e.id, text) },
                    })}>质疑</Button>
                  )}
                  <Button size="sm" onClick={() => setViewer(e)}>元数据/大图</Button>
                </div>
              </div>
            </div>
          ))}
        </div>
        {evs.length === 0 && <Empty text="当前筛选下没有材料。" />}
      </Card>
    </>
  )
}

// ---------------------------------------------------------------- 补核与裁定页

function AdjudicationTab({ bd, cases, user, can, setModal, setViewer }: any) {
  const activeCase = cases[0] || null
  return (
    <>
      <Card title="复核单（回避 / 封签损坏 / 材料归错件；复核说明影响，不删除原观点）">
        {bd.reviews?.length ? (
          <div className="grid" style={{ gap: 12 }}>
            {bd.reviews.map((r: any) => (
              <div key={r.id} className={`review-box review-${r.trigger} ${r.status === 'OPEN' ? 'review-open' : ''}`}>
                <div className="spread">
                  <div className="row"><b>{r.title}</b>{toneBadge(REVIEW_TRIGGER_LABEL, r.trigger)}
                    <Badge tone={r.status === 'OPEN' ? 'red' : 'green'}>{r.status === 'OPEN' ? '待复核' : '已办结'}</Badge></div>
                  <span className="tiny mono">{r.id} · 第{r.script_day ?? '?'}日 {fmtTime(r.opened_at)}</span>
                </div>
                <div className="mt-8"><b>事由：</b>{r.reason}</div>
                {r.impact && <div className="impact-box mt-8"><b>影响说明：</b>{r.impact}</div>}
                {r.resolution_note && <div className="tiny muted mt-8">办结说明（{r.reviewer_id} · {fmtTime(r.resolved_at)}）：{r.resolution_note}</div>}
                {(r.original_ruling_id || r.new_ruling_id) && (
                  <div className="tiny mono mt-8">观点链：原裁定 {r.original_ruling_id || '—'} → 复核后 {r.new_ruling_id || '—'}（旧版本保留）</div>
                )}
                {r.status === 'OPEN' && can('adjudicator', 'warehouse', 'cs', 'admin') && (
                  <div className="mt-8"><Button size="sm" variant="primary" onClick={() => setModal({ kind: 'reviewResolve', data: { review: r } })}>办结复核并说明影响</Button></div>
                )}
              </div>
            ))}
          </div>
        ) : <Empty text="暂无复核单。" />}
      </Card>

      <Card title="独立裁定（逐争点事实认定 + 有理由决定；范围锁定本件与争议金额；版本 append-only）"
        extra={activeCase && can('adjudicator', 'admin') && (
          <Button variant="primary" onClick={() => setModal({ kind: 'ruling', data: { case: activeCase } })}>
            {activeCase.rulings?.length ? '作出新版本裁定' : '作出独立裁定'}
          </Button>
        )}>
        {!activeCase && <Empty text="案件开立后可裁定。" />}
        {activeCase?.rulings?.length ? (
          <div className="grid" style={{ gap: 14 }}>
            {[...activeCase.rulings].reverse().map((r: any) => (
              <div key={r.id} className="ruling-box">
                <div className="spread">
                  <div className="row">
                    <Badge tone="violet">裁定 V{r.version}{r.supersedes_id ? '（复核后版本）' : ''}</Badge>
                    {toneBadge(DISPUTE_DECISION_LABEL, r.decision)}
                    <b className="amount">{fen(r.award_fen)}</b>
                    <span className="tiny">裁定员：{r.adjudicator_name}（{r.adjudicator_id}）· 第{r.script_day}日 {fmtTime(r.ts)}</span>
                  </div>
                  <span className="tiny mono">{r.id}{r.supersedes_id ? ` 取代 ${r.supersedes_id}` : ''}</span>
                </div>
                <div className="scope-line mt-8">裁定范围锁定：件号 <b className="mono">{r.scope_unit_no}</b> · 争议金额上限 <b>{fen(r.scope_amount_fen)}</b>（不自动扩到整单）</div>
                <div className="findings-table mt-8">
                  {r.findings.map((f: any) => {
                    const iss = activeCase.issues.find((i: any) => i.id === f.issue_id)
                    return (
                      <div key={f.issue_id} className="finding-row">
                        <div className="row"><Badge tone={VERDICT_LABEL[f.verdict]?.tone}>{VERDICT_LABEL[f.verdict]?.label || f.verdict}</Badge>
                          <b>{iss?.title || f.issue_id}</b></div>
                        <div className="tiny mt-4">{f.reason}</div>
                      </div>
                    )
                  })}
                </div>
                <div className="mt-8"><b>裁定理由：</b><div className="reason-text">{r.reason}</div></div>
                {r.late_handling && <div className="late-box mt-8"><b>裁定时新凭证处理：</b>{r.late_handling}</div>}
                {r.missing_evidence?.length > 0 && (
                  <div className="missing-box mt-8"><b>缺证清单（商家承担风险）：</b>
                    {r.missing_evidence.map((m: any, i: number) => <div key={i}>· {m.face_label || m.face}：{m.reason}（承担方：{m.bearer === 'MERCHANT' ? '商家' : m.bearer}）</div>)}
                  </div>
                )}
                <div className="row mt-8" style={{ gap: 6 }}>
                  <span className="tiny muted">双方获准证据（{r.evidence_scope_ids.length}）：</span>
                  {r.evidence_scope_ids.map((eid: string) => {
                    const ev = bd.evidence.find((e: any) => e.id === eid) || activeCase.evidence?.find((e: any) => e.id === eid)
                    return ev ? <Button key={eid} size="sm" onClick={() => setViewer(ev)}>{ev.title.slice(0, 18)}…</Button>
                      : <Badge key={eid} tone="green">{eid}</Badge>
                  })}
                  {r.excluded_evidence_ids.length > 0 && <span className="tiny" style={{ color: 'var(--red)' }}>已排除：{r.excluded_evidence_ids.join('、')}</span>}
                </div>
              </div>
            ))}
          </div>
        ) : <Empty text="尚无裁定。独立裁定员（jd01/jd02，且不得是原仓检人 u_wang）可在此逐争点认定并出具理由。" />}
      </Card>
    </>
  )
}

// ---------------------------------------------------------------- 钱款调整页

function MoneyTab({ bd, cases, user, can, reload, act, busy, toast }: any) {
  const [, force] = useState(0)
  const refresh = () => { reload(); force((n) => n + 1) }
  const adjRows = bd.order_adjustments || []
  return (
    <>
      <Card title="原订单与真实付款（支付成功记录保留，不直接改写）">
        {bd.order && (
          <>
            <div className="meta-grid">
              <MetaRow label="订单号"><span className="mono">{bd.order.id}</span></MetaRow>
              <MetaRow label="订单总额">{fen(bd.order.total_fen)}（10 件 × {fen(bd.unit_price_fen)}）</MetaRow>
              <MetaRow label="支付状态">{bd.order.status}</MetaRow>
            </div>
            <div className="table-wrap mt-8">
              <table className="tbl">
                <thead><tr><th>钱账时间</th><th>方向</th><th>金额</th><th>类型/说明</th><th>幂等键</th></tr></thead>
                <tbody>
                  {bd.order_money.map((m: any) => (
                    <tr key={m.id}>
                      <td className="nowrap">{fmtTime(m.ts)}</td>
                      <td><Badge tone={m.direction === 'IN' ? 'green' : 'orange'}>{m.direction === 'IN' ? '入账(付款)' : '出账(退款)'}</Badge></td>
                      <td><b>{fen(m.amount_fen)}</b></td>
                      <td className="tiny">{m.kind} · {m.note}</td>
                      <td className="tiny mono">{m.idempotency_key}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="tiny muted mt-8">其余 9 件无争议盒的普通退款走原售后退款链路（见 /finance）；争议件只通过下方独立调整单办理。</p>
          </>
        )}
      </Card>

      {cases.map((c: any) => {
        const adj = c.adjustment
        return (
          <Card key={c.id} title={`争议件 ${c.unit_no} · 裁定金额 ${fen(c.locked_amount_fen)} 的独立调整单`}
            extra={<Badge tone={CASE_STATUS_LABEL[c.status]?.tone}>{CASE_STATUS_LABEL[c.status]?.label || c.status}</Badge>}>
            {!adj && (
              <div className="row">
                <span className="muted">裁定后由裁定员/客服发起独立调整单（PROPOSED），客服批准（APPROVED），财务执行真实出款（EXECUTED）。</span>
                {c.rulings?.length > 0 && can('cs', 'adjudicator', 'admin') && (
                  <Button variant="primary" disabled={busy === `adj-${c.id}`}
                    onClick={() => act(`adj-${c.id}`, () => api.disputeAdjustment(c.id, { reason: `依裁定 ${c.rulings[c.rulings.length - 1].id} 办理争议款` }), '调整单已发起')}>发起独立调整单</Button>
                )}
              </div>
            )}
            {adj && (
              <>
                <div className="meta-grid">
                  <MetaRow label="调整单号"><span className="mono">{adj.id}</span></MetaRow>
                  <MetaRow label="类型">{adj.kind}</MetaRow>
                  <MetaRow label="状态"><Badge tone={adj.status === 'EXECUTED' ? 'green' : adj.status === 'APPROVED' ? 'violet' : 'amber'}>{adj.status}</Badge></MetaRow>
                  <MetaRow label="金额">{fen(JSON.parse(adj.payload || '{}').amount_fen || 0)}</MetaRow>
                </div>
                <div className="row mt-8">
                  {adj.status === 'PROPOSED' && can('cs', 'admin') && (
                    <Button variant="primary" disabled={busy === `appr-${adj.id}`}
                      onClick={async () => {
                        const r = await act(`appr-${adj.id}`, () => api.reviewAdjustment(adj.id, 'APPROVE', '核对裁定范围与证据，批准争议调整'), '调整单已批准')
                        if (r) refresh()
                      }}>客服批准</Button>
                  )}
                  {adj.status === 'APPROVED' && can('finance', 'admin') && (
                    <Button variant="success" disabled={busy === `exec-${adj.id}`}
                      onClick={async () => {
                        const r = await act(`exec-${adj.id}`, () => api.executeAdjustment(adj.id), '调整款已真实出款（幂等），案件办结')
                        if (r) refresh()
                      }}>财务执行付款</Button>
                  )}
                  {adj.status === 'EXECUTED' && <Badge tone="green">已付款 · 钱账唯一</Badge>}
                </div>
                {adj.refunds?.length > 0 && (
                  <div className="table-wrap mt-12">
                    <table className="tbl">
                      <thead><tr><th>退款号</th><th>金额</th><th>状态</th><th>网关</th><th>幂等键</th></tr></thead>
                      <tbody>
                        {adj.refunds.map((rf: any) => (
                          <tr key={rf.id}>
                            <td className="mono">{rf.id}</td>
                            <td><b>{fen(rf.amount_fen)}</b></td>
                            <td><Badge tone={rf.status === 'SUCCESS' ? 'green' : 'orange'}>{rf.status}</Badge></td>
                            <td className="tiny mono">{rf.gateway_ref || '—'}</td>
                            <td className="tiny mono">{rf.idempotency_key}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
                <p className="tiny muted mt-8">该退款以调整单 ID 为幂等键（ADJUST:{adj.id} / MONEY:ADJUST:{adj.id}），与原订单支付成功记录完全分离；需追偿时同样走独立调整单，不直接改原记录。</p>
              </>
            )}
          </Card>
        )
      })}

      <Card title="批次全部调整单（含对照剧本）">
        {adjRows.length === 0 ? <Empty text="暂无调整单。" /> : (
          <div className="table-wrap"><table className="tbl">
            <thead><tr><th>调整单</th><th>关联案件</th><th>类型</th><th>状态</th><th>发起人/审批/执行</th></tr></thead>
            <tbody>{adjRows.map((a: any) => (
              <tr key={a.id}>
                <td className="mono">{a.id}</td>
                <td className="mono">{JSON.parse(a.payload || '{}').case_id}</td>
                <td>{a.kind}</td>
                <td><Badge tone={a.status === 'EXECUTED' ? 'green' : 'amber'}>{a.status}</Badge></td>
                <td className="tiny">{a.proposer_id} → {a.approver_id || '—'} → {a.execute_actor_id || '—'}</td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </Card>
    </>
  )
}

// ---------------------------------------------------------------- 通用模态表单

function ModalShell({ open, title, onClose, children, wide }: any) {
  return <Modal open={open} title={title} onClose={onClose} wide={wide}><div className="modal-form">{children}</div></Modal>
}

function CreateCaseModal({ batch, onClose, onDone }: any) {
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  const [f, setF] = useState({
    unit_id: batch.units[6]?.id || batch.units[0]?.id,
    original_inspector_id: 'u_wang', locked_amount_fen: batch.unit_price_fen,
    claim_summary: '', face: 'LID_EDGE', defect: 'LID_CRACK', title: '盒盖裂纹争议',
    statement: '顾客称收到时已有裂纹，仓检称顾客掰坏。',
  })
  const set = (k: string, v: any) => setF((p) => ({ ...p, [k]: v }))
  const submit = async () => {
    setBusy(true)
    try {
      await api.disputeCreateCase(batch.id, {
        unit_id: f.unit_id, original_inspector_id: f.original_inspector_id,
        locked_amount_fen: Number(f.locked_amount_fen), claim_summary: f.claim_summary || f.title,
        issue: { face: f.face, defect: f.defect, title: f.title, statement: f.statement },
      })
      onDone()
    } catch (e: any) { toast('error', e.message) } finally { setBusy(false) }
  }
  return (
    <ModalShell open title="开立争议案件（具体件 × 具体差异）" onClose={onClose} wide>
      <div className="grid grid-2">
        <Field label="争议具体件"><select value={f.unit_id} onChange={(e) => set('unit_id', e.target.value)}>{batch.units.map((u: any) => <option key={u.id} value={u.id}>{u.unit_no}（{u.id}）</option>)}</select></Field>
        <Field label="原仓检人用户 ID（回应义务人）"><input value={f.original_inspector_id} onChange={(e) => set('original_inspector_id', e.target.value)} /></Field>
        <Field label="锁定争议金额（分，≤件单价）"><input type="number" value={f.locked_amount_fen} onChange={(e) => set('locked_amount_fen', e.target.value)} /></Field>
        <Field label="差异部位"><select value={f.face} onChange={(e) => set('face', e.target.value)}>{FACE_OPTIONS.map((x) => <option key={x} value={x}>{FACE_LABEL[x]}</option>)}</select></Field>
        <Field label="缺陷代码"><input value={f.defect} onChange={(e) => set('defect', e.target.value)} /></Field>
        <Field label="争点标题"><input value={f.title} onChange={(e) => set('title', e.target.value)} /></Field>
      </div>
      <Field label="案件摘要"><input value={f.claim_summary} onChange={(e) => set('claim_summary', e.target.value)} placeholder="可选" /></Field>
      <Field label="顾客主张（双方自述）"><textarea rows={3} value={f.statement} onChange={(e) => set('statement', e.target.value)} /></Field>
      <div className="row right mt-16"><Button onClick={onClose}>取消</Button><Button variant="primary" disabled={busy} onClick={submit}>{busy ? '提交中…' : '开立案件并登记争点'}</Button></div>
    </ModalShell>
  )
}

function CreateIssueModal({ caseId, onClose, onDone }: any) {
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  const [f, setF] = useState({ face: 'BOTTOM', defect: 'BOTTOM_CRACK', title: '底面裂纹（追加）', statement: '第3日发现底面也有裂纹，收货时即存在，申请追加检查。' })
  const set = (k: string, v: any) => setF((p) => ({ ...p, [k]: v }))
  const submit = async () => {
    setBusy(true)
    try { await api.disputeAddIssue(caseId, f); onDone() } catch (e: any) { toast('error', e.message) } finally { setBusy(false) }
  }
  return (
    <ModalShell open title="顾客追加争点（仍锁定同一件与争议金额）" onClose={onClose}>
      <Field label="差异部位"><select value={f.face} onChange={(e) => set('face', e.target.value)}>{FACE_OPTIONS.map((x) => <option key={x} value={x}>{FACE_LABEL[x]}</option>)}</select></Field>
      <Field label="缺陷代码"><input value={f.defect} onChange={(e) => set('defect', e.target.value)} /></Field>
      <Field label="标题"><input value={f.title} onChange={(e) => set('title', e.target.value)} /></Field>
      <Field label="主张陈述"><textarea rows={4} value={f.statement} onChange={(e) => set('statement', e.target.value)} /></Field>
      <div className="row right mt-16"><Button onClick={onClose}>取消</Button><Button variant="primary" disabled={busy} onClick={submit}>{busy ? '提交中…' : '登记追加争点'}</Button></div>
    </ModalShell>
  )
}

function ReplyModal({ caseId, onClose, onDone }: any) {
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  const [reply, setReply] = useState('ACCEPT')
  const [note, setNote] = useState('')
  const submit = async () => {
    setBusy(true)
    try { await api.disputeReply(caseId, reply, note); onDone() } catch (e: any) { toast('error', e.message) } finally { setBusy(false) }
  }
  return (
    <ModalShell open title="顾客对裁定的答复" onClose={onClose}>
      <Field label="答复"><select value={reply} onChange={(e) => setReply(e.target.value)}>
        <option value="ACCEPT">接受裁定</option><option value="OBJECT">不接受/异议（可触发后续复核）</option><option value="ACK">已知悉</option>
      </select></Field>
      <Field label="意见"><textarea rows={3} value={note} onChange={(e) => setNote(e.target.value)} /></Field>
      <div className="row right mt-16"><Button onClick={onClose}>取消</Button><Button variant="success" disabled={busy} onClick={submit}>提交答复</Button></div>
    </ModalShell>
  )
}

function RecusalModal({ caseId, onClose, onDone }: any) {
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  const [reason, setReason] = useState('裁定员与原仓检人存在同班组/利害关系，申请回避。')
  const submit = async () => {
    if (!reason.trim()) { toast('error', '请填写回避事由'); return }
    setBusy(true)
    try { await api.disputeRecusal(caseId, reason); onDone() } catch (e: any) { toast('error', e.message) } finally { setBusy(false) }
  }
  return (
    <ModalShell open title="原裁定员回避申请/记录" onClose={onClose}>
      <Field label="回避事由（将开立 ADJUDICATOR_RECUSAL 复核并说明影响）"><textarea rows={4} value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
      <div className="row right mt-16"><Button onClick={onClose}>取消</Button><Button variant="primary" disabled={busy} onClick={submit}>开立回避复核</Button></div>
    </ModalShell>
  )
}

function RespondModal({ issue, onClose, onDone }: any) {
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  const [text, setText] = useState(issue.response_text || '')
  const submit = async () => {
    if (!text.trim()) { toast('error', '回应内容不能为空'); return }
    setBusy(true)
    try { await api.disputeRespond(issue.id, text); onDone() } catch (e: any) { toast('error', e.message) } finally { setBusy(false) }
  }
  return (
    <ModalShell open title={`原仓检人逐项回应 · ${issue.title}`} onClose={onClose} wide>
      <div className="tiny muted mb-8">件号 {issue && ''}{issue.face}（{FACE_LABEL[issue.face]}）· 顾客主张：{issue.statement}</div>
      <Field label="逐项回应（仅原仓检人本人可提交，后端按身份硬校验）"><textarea rows={6} value={text} onChange={(e) => setText(e.target.value)} placeholder="说明实际仓检观察、依据材料与对差异成因的判断；推断须有证据支撑…" /></Field>
      <div className="row right mt-16"><Button onClick={onClose}>取消</Button><Button variant="primary" disabled={busy} onClick={submit}>提交回应</Button></div>
    </ModalShell>
  )
}

function ChallengeModal({ title, placeholder, onSubmit, onClose, onDone }: any) {
  const toast = useToast()
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const submit = async () => {
    if (!text.trim()) { toast('error', '质疑内容不能为空'); return }
    setBusy(true)
    try { await onSubmit(text); onDone() } catch (e: any) { toast('error', e.message) } finally { setBusy(false) }
  }
  return (
    <ModalShell open title={title} onClose={onClose}>
      <Field label="质疑理由"><textarea rows={4} placeholder={placeholder} value={text} onChange={(e) => setText(e.target.value)} /></Field>
      <div className="row right mt-16"><Button onClick={onClose}>取消</Button><Button variant="warn" disabled={busy} onClick={submit}>提交质疑</Button></div>
    </ModalShell>
  )
}

function CaptureModal({ batch, defaultUnit, defaultCaseId, onClose, onDone }: any) {
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  const [f, setF] = useState({
    unit_id: defaultUnit, face: 'BOTTOM', title: '', quality: 'CLEAR', blurry: false,
    defect: '', unknown_parts: '仅拍所选面；其余部位未覆盖', case_id: defaultCaseId || '',
  })
  const set = (k: string, v: any) => setF((p) => ({ ...p, [k]: v }))
  const submit = async () => {
    setBusy(true)
    try {
      await api.disputeCapture(f.unit_id, {
        face: f.face, title: f.title || `${FACE_LABEL[f.face]}拍录`, quality: f.quality,
        blurry: f.blurry || f.quality === 'BLURRY', defect: f.defect || null,
        unknown_parts: f.unknown_parts, visible_faces: [f.face],
        case_id: f.case_id || null, evidence_class: 'WAREHOUSE_OBSERVATION',
      })
      onDone()
    } catch (e: any) { toast('error', e.message) } finally { setBusy(false) }
  }
  return (
    <ModalShell open title="拍录岗登记带件标记资料（实际生成 SVG + sha256）" onClose={onClose} wide>
      <div className="grid grid-2">
        <Field label="具体件"><select value={f.unit_id} onChange={(e) => set('unit_id', e.target.value)}>{batch.units.map((u: any) => <option key={u.id} value={u.id}>{u.unit_no}</option>)}</select></Field>
        <Field label="可见面"><select value={f.face} onChange={(e) => set('face', e.target.value)}>{FACE_OPTIONS.map((x) => <option key={x} value={x}>{FACE_LABEL[x]}</option>)}</select></Field>
        <Field label="质量"><select value={f.quality} onChange={(e) => set('quality', e.target.value)}><option value="CLEAR">清晰</option><option value="BLURRY">模糊</option><option value="PARTIAL">角度不全</option></select></Field>
        <Field label="缺陷标注（可选）"><input value={f.defect} onChange={(e) => set('defect', e.target.value)} placeholder="如 BOTTOM_CRACK / LID_CRACK" /></Field>
      </div>
      <Field label="资料标题"><input value={f.title} onChange={(e) => set('title', e.target.value)} placeholder="留空自动生成" /></Field>
      <Field label="未知部分/未覆盖范围"><textarea rows={2} value={f.unknown_parts} onChange={(e) => set('unknown_parts', e.target.value)} /></Field>
      <label className="row mt-8"><input type="checkbox" checked={f.blurry} onChange={(e) => set('blurry', e.target.checked)} /> 生成模糊/低清示意（用于复现「模糊图不能定胜诉」）</label>
      <div className="row right mt-16"><Button onClick={onClose}>取消</Button><Button variant="primary" disabled={busy} onClick={submit}>{busy ? '生成中…' : '生成资料并入库'}</Button></div>
    </ModalShell>
  )
}

function SupplementModal({ mode, batch, unit, caseId, onClose, onDone }: any) {
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  const [face, setFace] = useState('BOTTOM')
  const [reason, setReason] = useState('顾客第3日提出底面裂纹，封签留存协议允许追加检查未预料部位。')
  const [defect, setDefect] = useState('BOTTOM_CRACK')
  const submit = async () => {
    setBusy(true)
    try {
      if (mode === 'approve') {
        await api.disputeSuppApprove(unit, { face, reason })
      } else {
        await api.disputeSuppExecute(unit, { case_id: caseId, face, defect })
      }
      onDone()
    } catch (e: any) { toast('error', e.message) } finally { setBusy(false) }
  }
  return (
    <ModalShell open title={mode === 'approve' ? '批准追加补核项目' : '核验岗执行补核（授权开签→独立拍录→重新封签）'} onClose={onClose}>
      <Field label="追加部位"><select value={face} onChange={(e) => setFace(e.target.value)}>{FACE_OPTIONS.filter((x) => x !== 'SEAL').map((x) => <option key={x} value={x}>{FACE_LABEL[x]}</option>)}</select></Field>
      {mode === 'approve'
        ? <Field label="批准事由"><textarea rows={3} value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
        : <Field label="缺陷标注"><input value={defect} onChange={(e) => setDefect(e.target.value)} /></Field>}
      <p className="tiny muted">批次 {batch.id} · 件 {batch.units.find((u: any) => u.id === unit)?.unit_no || unit}；未批准的部位执行补核会被 SUPPLEMENT_NOT_AUTHORIZED 拦截。</p>
      <div className="row right mt-16"><Button onClick={onClose}>取消</Button><Button variant={mode === 'approve' ? 'warn' : 'primary'} disabled={busy} onClick={submit}>{busy ? '处理中…' : mode === 'approve' ? '批准补核' : '执行补核'}</Button></div>
    </ModalShell>
  )
}

function TamperModal({ unit, onClose, onDone }: any) {
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  const [detail, setDetail] = useState('未经补核授权擅自拆开封签查看/接触实物（演练违规动作，系统留痕并自动开 SEAL_DAMAGE 复核）。')
  const submit = async () => {
    setBusy(true)
    try { await api.disputeTamper(unit, detail); onDone() } catch (e: any) { toast('error', e.message) } finally { setBusy(false) }
  }
  return (
    <ModalShell open title="演练：封存中擅自拆物" onClose={onClose}>
      <Field label="擅拆经过（写入封签损坏记录与复核事由）"><textarea rows={4} value={detail} onChange={(e) => setDetail(e.target.value)} /></Field>
      <div className="row right mt-16"><Button onClick={onClose}>取消</Button><Button variant="danger" disabled={busy} onClick={submit}>记录擅拆并触发复核</Button></div>
    </ModalShell>
  )
}

function CrossAttemptModal({ batch, unit, source, onClose, onDone }: any) {
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  const [targetFace, setTargetFace] = useState('BOTTOM')
  const [sourceId, setSourceId] = useState(source?.id || '')
  const sources = batch.evidence.filter((e: any) => e.material_kind === 'PHOTO' || e.content_hash)
  const submit = async () => {
    setBusy(true)
    try { await api.disputeCrossAttempt(unit, { target_face: targetFace, copy_from_evidence_id: sourceId }); onDone() }
    catch (e: any) { toast('error', e.message || '跨件顶替被拒绝（符合预期）') } finally { setBusy(false) }
  }
  return (
    <ModalShell open title="演练：拿别件资料补本件缺角度（应被哈希守卫拒绝）" onClose={onClose}>
      <Field label="目标部位"><select value={targetFace} onChange={(e) => setTargetFace(e.target.value)}>{['BOTTOM', 'LID_EDGE', 'INTERIOR'].map((x) => <option key={x} value={x}>{FACE_LABEL[x]}</option>)}</select></Field>
      <Field label="借用的别件材料"><select value={sourceId} onChange={(e) => setSourceId(e.target.value)}>
        {sources.map((e: any) => <option key={e.id} value={e.id}>{e.unit_no} · {e.title}（{e.id}）</option>)}
      </select></Field>
      <p className="tiny" style={{ color: 'var(--red)' }}>同一哈希只能证明内容相同，不能证明拍的是目标件；后端将以 CROSS_UNIT_HASH 拒绝，缺证按约由商家承担。</p>
      <div className="row right mt-16"><Button onClick={onClose}>取消</Button><Button variant="danger" disabled={busy} onClick={submit}>尝试顶替（预期 409）</Button></div>
    </ModalShell>
  )
}

function ReviewResolveModal({ review, cases, onClose, onDone }: any) {
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  const [impact, setImpact] = useState(review.trigger === 'SEAL_DAMAGE'
    ? '封签断裂后，断封之后的观察不能单独证明封存原状；断封前形成的补核资料仍可采；结论与锁定金额不变，另出版本说明影响。'
    : review.trigger === 'MATERIAL_MISASSIGN'
      ? '同哈希跨件图移出裁定证据范围且不删除原始记录；要求重新独立拍录；可复核范围相应收窄。'
      : '回避成立：原裁定员未作出裁定，无原观点需删除；改派无关联裁定员，证据范围与裁定时限不变。')
  const [note, setNote] = useState('复核人核对事件链与材料后办结。')
  const [orig, setOrig] = useState(review.original_ruling_id || '')
  const [newR, setNewR] = useState(review.new_ruling_id || '')
  const c = cases.find((x: any) => x.id === review.case_id)
  const rulingOpts = c?.rulings || []
  const submit = async () => {
    if (!impact.trim()) { toast('error', '必须说明复核影响'); return }
    setBusy(true)
    try {
      await api.disputeResolveReview(review.id, {
        impact, resolution_note: note,
        original_ruling_id: orig || null, new_ruling_id: newR || null,
      })
      onDone()
    } catch (e: any) { toast('error', e.message) } finally { setBusy(false) }
  }
  return (
    <ModalShell open title={`办结复核 · ${REVIEW_TRIGGER_LABEL[review.trigger]?.label}`} onClose={onClose} wide>
      <div className="tiny muted mb-8">{review.reason}</div>
      <Field label="对结论 / 可复核范围的影响（必填）"><textarea rows={4} value={impact} onChange={(e) => setImpact(e.target.value)} /></Field>
      <Field label="办结说明"><textarea rows={2} value={note} onChange={(e) => setNote(e.target.value)} /></Field>
      <div className="grid grid-2">
        <Field label="关联原裁定版本（不删除原观点）"><select value={orig} onChange={(e) => setOrig(e.target.value)}><option value="">—</option>{rulingOpts.map((r: any) => <option key={r.id} value={r.id}>{r.id} V{r.version}</option>)}</select></Field>
        <Field label="复核后新裁定版本"><select value={newR} onChange={(e) => setNewR(e.target.value)}><option value="">—</option>{rulingOpts.map((r: any) => <option key={r.id} value={r.id}>{r.id} V{r.version}</option>)}</select></Field>
      </div>
      <div className="row right mt-16"><Button onClick={onClose}>取消</Button><Button variant="primary" disabled={busy} onClick={submit}>{busy ? '提交中…' : '办结复核'}</Button></div>
    </ModalShell>
  )
}

function RulingModal({ caseData: c, onClose, onDone }: any) {
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  const issues = c.issues || []
  const evs = c.evidence || []
  const [decision, setDecision] = useState('MERCHANT_LIABLE')
  const [award, setAward] = useState(c.locked_amount_fen)
  const [reason, setReason] = useState('')
  const [verdicts, setVerdicts] = useState<Record<string, string>>(() => Object.fromEntries(issues.map((i: any) => [i.id, 'SUPPORTED'])))
  const [findReasons, setFindReasons] = useState<Record<string, string>>({})
  const [checked, setChecked] = useState<Record<string, boolean>>(() =>
    Object.fromEntries(evs.map((e: any) => [e.id, !e.cross_unit_duplicate && e.status !== 'EXCLUDED'])))
  const [late, setLate] = useState('')
  const setV = (id: string, v: string) => setVerdicts((p) => ({ ...p, [id]: v }))
  const setFR = (id: string, v: string) => setFindReasons((p) => ({ ...p, [id]: v }))
  const toggleEv = (id: string) => setChecked((p) => ({ ...p, [id]: !p[id] }))
  const submit = async () => {
    if (reason.trim().length < 10) { toast('error', '裁定必须给出有理由决定（不少于 10 字）'); return }
    setBusy(true)
    try {
      const scope = evs.filter((e: any) => checked[e.id]).map((e: any) => e.id)
      const excluded = evs.filter((e: any) => !checked[e.id]).map((e: any) => e.id)
      const missing = issues.filter((i: any) => verdicts[i.id] === 'MISSING').map((i: any) => ({
        issue_id: i.id, face: i.face, face_label: FACE_LABEL[i.face], defect: i.defect,
        reason: findReasons[i.id] || '该部位无在案资料且实物不可补核', bearer: 'MERCHANT',
      }))
      await api.disputeAdjudicate(c.id, {
        decision, award_fen: Number(award), reason,
        findings: issues.map((i: any) => ({ issue_id: i.id, verdict: verdicts[i.id], reason: findReasons[i.id] || '（裁定员未填写逐条理由）' })),
        evidence_scope_ids: scope, excluded_evidence_ids: excluded,
        missing_evidence: missing, late_handling: late || null,
      })
      onDone()
    } catch (e: any) { toast('error', e.message || '裁定被拒绝（可能是裁定员与原经办同一或超范围）') } finally { setBusy(false) }
  }
  return (
    <ModalShell open title={`独立裁定 · ${c.unit_no}（锁定 ${fen(c.locked_amount_fen)}）`} onClose={onClose} wide>
      <div className="grid grid-2">
        <Field label="裁定结论"><select value={decision} onChange={(e) => setDecision(e.target.value)}>
          {Object.entries(DISPUTE_DECISION_LABEL).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
        </select></Field>
        <Field label={`给付金额（分，≤锁定 ${c.locked_amount_fen}）`}><input type="number" value={award} max={c.locked_amount_fen} onChange={(e) => setAward(Number(e.target.value))} /></Field>
      </div>
      <div className="sub-title mt-12">逐争点事实认定</div>
      {issues.map((i: any) => (
        <div key={i.id} className="issue-box">
          <div className="row"><b>{i.title}</b><Badge tone="gray">{FACE_LABEL[i.face]}</Badge></div>
          <div className="grid grid-2 mt-8">
            <Field label="事实认定"><select value={verdicts[i.id]} onChange={(e) => setV(i.id, e.target.value)}>
              {Object.entries(VERDICT_LABEL).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
            </select></Field>
            <Field label="认定理由"><input value={findReasons[i.id] || ''} onChange={(e) => setFR(i.id, e.target.value)} placeholder="证据依据/证明力权衡" /></Field>
          </div>
        </div>
      ))}
      <div className="sub-title mt-12">双方获准证据范围（勾选=获准出示；取消=排除，如跨件同图）</div>
      <div className="ev-check-grid">
        {evs.map((e: any) => (
          <label key={e.id} className={`ev-check ${checked[e.id] ? 'on' : ''}`}>
            <input type="checkbox" checked={!!checked[e.id]} onChange={() => toggleEv(e.id)} />
            <span>{e.title}<span className="tiny mono"> {e.id}{e.cross_unit_duplicate ? ' · 同图跨件' : ''}</span></span>
          </label>
        ))}
        {evs.length === 0 && <span className="tiny muted">本案暂无挂接材料（材料在批次材料库中按件管理）。</span>}
      </div>
      <Field label="裁定时新凭证的处理说明（如收到新证据）"><textarea rows={2} value={late} onChange={(e) => setLate(e.target.value)} placeholder="是否登记、是否列入获准范围、如何印证/留待复核…" /></Field>
      <Field label="有理由决定（完整裁定理由，必填）"><textarea rows={6} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="结合四类证据、哈希语义、封签链、复核影响与约定条款说明结论与范围…" /></Field>
      <div className="row right mt-16"><Button onClick={onClose}>取消</Button><Button variant="primary" disabled={busy} onClick={submit}>{busy ? '落库中…' : '签发裁定（生成新版本）'}</Button></div>
    </ModalShell>
  )
}

function EvidenceViewer({ ev, onClose }: any) {
  return (
    <Modal open title={`材料元数据 · ${ev.title}`} onClose={onClose} wide>
      <div className="ev-viewer">
        <img src={api.disputeArtifactUrl(ev.id)} alt={ev.title} />
        <div className="mt-12">
          <div className="row mb-8">
            <Badge tone={DISPUTE_CLASS_LABEL[ev.evidence_class]?.tone}>{DISPUTE_CLASS_LABEL[ev.evidence_class]?.label}</Badge>
            {toneBadge(QUALITY_LABEL, ev.quality)}
            {ev.cross_unit_duplicate === 1 && <Badge tone="red">同图跨件（哈希跨件复用）</Badge>}
            <Badge tone={ev.status === 'EXCLUDED' ? 'gray' : ev.approved === 1 ? 'green' : 'blue'}>{ev.status}</Badge>
          </div>
          <div className="meta-grid">
            <MetaRow label="资料编号"><span className="mono">{ev.id}</span></MetaRow>
            <MetaRow label="件号（件标记）"><b className="mono">{ev.unit_no}</b></MetaRow>
            <MetaRow label="拍录者">{ev.capturer_name}（{ev.capturer_id}）</MetaRow>
            <MetaRow label="形成时间">{fmtTime(ev.captured_at)}</MetaRow>
            {ev.registered_at && ev.registered_at !== ev.captured_at && <MetaRow label="入册/到达时间">{fmtTime(ev.created_at)}</MetaRow>}
            <MetaRow label="主可见面">{FACE_LABEL[ev.face] || ev.face}</MetaRow>
            <MetaRow label="实际可见面">{(ev.visible_faces_list || []).map((f: string) => FACE_LABEL[f] || f).join('、')}</MetaRow>
            <MetaRow label="未知部分">{ev.unknown_parts || '未声明'}</MetaRow>
            <MetaRow label="来源">{ev.source_ref || '—'}</MetaRow>
            <MetaRow label="sha256"><span className="mono">{ev.content_hash}</span></MetaRow>
          </div>
          <p className="tiny muted mt-8">哈希相同只能证明两份文件内容相同，不能证明照片拍摄的是该件；件号标记与拍录链共同支撑同一性判断。</p>
        </div>
      </div>
    </Modal>
  )
}
