// 统一 API 客户端：令牌存 localStorage，错误归一化为 ApiError。
const TOKEN_KEY = 'aftersales_token'
const USER_KEY = 'aftersales_user'

export interface UserInfo {
  id: string
  username: string
  name: string
  role: 'customer' | 'cs' | 'warehouse' | 'finance' | 'dispatch' | 'admin'
    | 'adjudicator' | 'capture' | 'verifier'
  note?: string
}

export function getToken(): string | null {
  return localStorage.getItem(TOKEN_KEY)
}
export function saveAuth(token: string, user: UserInfo) {
  localStorage.setItem(TOKEN_KEY, token)
  localStorage.setItem(USER_KEY, JSON.stringify(user))
}
export function getUser(): UserInfo | null {
  try {
    return JSON.parse(localStorage.getItem(USER_KEY) || 'null')
  } catch {
    return null
  }
}
export function clearAuth() {
  localStorage.removeItem(TOKEN_KEY)
  localStorage.removeItem(USER_KEY)
}

export class ApiError extends Error {
  status: number
  code?: string
  extra?: any
  constructor(status: number, message: string, code?: string, extra?: any) {
    super(message)
    this.status = status
    this.code = code
    this.extra = extra
  }
}

async function request<T = any>(method: string, path: string, body?: any): Promise<T> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  const token = getToken()
  if (token) headers.Authorization = `Bearer ${token}`
  const resp = await fetch(`/api${path}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const text = await resp.text()
  let data: any = null
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    data = { detail: text }
  }
  if (!resp.ok) {
    const detail = data?.detail
    const message = typeof detail === 'string' ? detail : detail?.message || `请求失败 (${resp.status})`
    throw new ApiError(resp.status, message, data?.code, data?.extra)
  }
  return data as T
}

export const api = {
  get: <T = any>(path: string) => request<T>('GET', path),
  post: <T = any>(path: string, body?: any) => request<T>('POST', path, body ?? {}),
  login: (username: string, password: string) =>
    request<{ token: string; user: UserInfo }>('POST', '/auth/login', { username, password }),
  demoAccounts: () => api.get<{ password: string; accounts: any[] }>('/meta/demo-accounts'),
  protocol: () => api.get<any>('/meta/protocol'),
  skus: () => api.get<any[]>('/catalog/skus'),
  purchase: (sku_key: string, qty = 1) => api.post('/shop/orders', { sku_key, qty }),
  orders: () => api.get<any[]>('/orders'),
  rmas: (status?: string) => api.get<any[]>(`/rmas${status ? `?status=${encodeURIComponent(status)}` : ''}`),
  rma: (id: string) => api.get<any>(`/rmas/${id}`),
  apply: (body: any) => api.post('/rmas', body),
  proof: (id: string, proof_text: string) => api.post(`/rmas/${id}/proof`, { proof_text }),
  cancel: (id: string, reason?: string) => api.post(`/rmas/${id}/cancel`, { reason }),
  decision: (id: string, decision: 'WAIT_RESTOCK' | 'SWITCH_REFUND') =>
    api.post(`/rmas/${id}/decision`, { decision }),
  requestRefund: (id: string) => api.post(`/rmas/${id}/request-refund`),
  handover: (id: string, tracking_no?: string) => api.post(`/rmas/${id}/return-handover`, { tracking_no }),
  csDecision: (id: string, decision: 'APPROVE' | 'REJECT', note?: string) =>
    api.post(`/rmas/${id}/cs-decision`, { decision, note }),
  csProofRequest: (id: string, note: string) => api.post(`/rmas/${id}/cs-proof-request`, { note }),
  inspect: (id: string, results: any[]) => api.post(`/rmas/${id}/inspect`, { results }),
  review: (caseId: string, decision: 'CONFIRM' | 'OVERTURN', note?: string) =>
    api.post(`/reviews/${caseId}/decide`, { decision, note }),
  returnArrive: (sid: string) => api.post(`/sim/return-shipments/${sid}/arrive`),
  shipmentDeliver: (sid: string) => api.post(`/sim/shipments/${sid}/deliver`),
  refunds: (status?: string) => api.get<any[]>(`/finance/refunds${status ? `?status=${status}` : ''}`),
  refundSubmit: (id: string, pay_mode: string) => api.post(`/finance/refunds/${id}/submit`, { pay_mode }),
  refundQuery: (id: string) => api.post(`/finance/refunds/${id}/query`),
  adjustments: (status?: string) => api.get<any[]>(`/adjustments${status ? `?status=${status}` : ''}`),
  moneyAdjustment: (rmaId: string, reason: string, amount_fen?: number) =>
    api.post(`/rmas/${rmaId}/money-adjustment`, { reason, amount_fen }),
  inventoryAdjustment: (kind: string, payload: any, note?: string) =>
    api.post('/ops/inventory-adjustments', { kind, payload, note }),
  reviewAdjustment: (id: string, decision: 'APPROVE' | 'REJECT', note?: string) =>
    api.post(`/adjustments/${id}/review`, { decision, note }),
  executeAdjustment: (id: string) => api.post(`/adjustments/${id}/execute`),
  shipReplacement: (id: string, body?: any) => api.post(`/rmas/${id}/ship-replacement`, body ?? {}),
  inventory: () => api.get<any[]>('/ops/inventory'),
  ledger: (sku?: string) => api.get<any[]>(`/ops/ledger${sku ? `?sku_key=${encodeURIComponent(sku)}` : ''}`),
  restock: (sku_key: string, qty: number, note?: string) => api.post('/ops/restock', { sku_key, qty, note }),
  waitlist: () => api.get<any[]>('/ops/waitlist'),
  reconcile: () => api.get<any>('/ops/reconcile'),
  workbench: () => api.get<any>('/workbench'),
  reset: () => api.post('/admin/reset'),
  scenarios: () => api.get<any[]>('/drill/scenarios'),
  runScenario: (key: string) => api.post<any>(`/drill/run/${key}`),
  runAll: () => api.post<any>('/drill/run-all'),
  drillRuns: () => api.get<any[]>('/drill/runs'),
  whatifB: () => api.get<any>('/drill/whatif/protocol-b'),

  // ------------------------------------------------ 退货争议与材料保全
  disputeMeta: () => api.get<any>('/disputes/meta'),
  disputeCompare: () => api.get<any>('/disputes/protocol-compare'),
  disputeBatches: () => api.get<any[]>('/disputes/batches'),
  disputeCreateBatch: (body: any) => api.post<any>('/disputes/batches', body),
  disputeBatch: (id: string) => api.get<any>(`/disputes/batches/${id}`),
  disputeCreateCase: (batchId: string, body: any) =>
    api.post<any>(`/disputes/batches/${batchId}/cases`, body),
  disputeCase: (id: string) => api.get<any>(`/disputes/cases/${id}`),
  disputeClock: (batchId: string, day: number, hour = 9, minute = 0) =>
    api.post(`/disputes/batches/${batchId}/clock`, { day, hour, minute }),
  disputeReleaseBatch: (batchId: string, body: any) =>
    api.post(`/disputes/batches/${batchId}/release`, body),
  disputeSealCheck: (batchId: string) =>
    api.post(`/disputes/batches/${batchId}/seal-check`, {}),
  disputeAddIssue: (caseId: string, body: any) =>
    api.post(`/disputes/cases/${caseId}/issues`, body),
  disputeRecusal: (caseId: string, reason: string) =>
    api.post(`/disputes/cases/${caseId}/recusal`, { reason }),
  disputeAssign: (caseId: string, adjudicator_id: string) =>
    api.post(`/disputes/cases/${caseId}/assign-adjudicator`, { adjudicator_id }),
  disputeReply: (caseId: string, reply: string, note?: string) =>
    api.post(`/disputes/cases/${caseId}/reply`, { reply, note }),
  disputeAdjudicate: (caseId: string, body: any) =>
    api.post(`/disputes/cases/${caseId}/adjudicate`, body),
  disputeAdjustment: (caseId: string, body?: any) =>
    api.post(`/disputes/cases/${caseId}/adjustment`, body ?? {}),
  disputeMissingFaces: (caseId: string) =>
    api.get<any>(`/disputes/cases/${caseId}/missing-faces`),
  disputeRespond: (issueId: string, text: string, ts?: string) =>
    api.post(`/disputes/issues/${issueId}/respond`, { text, ts }),
  disputeChallengeIssue: (issueId: string, text: string) =>
    api.post(`/disputes/issues/${issueId}/challenge`, { text }),
  disputeChallengeEvidence: (evidenceId: string, text: string) =>
    api.post(`/disputes/evidence/${evidenceId}/challenge`, { text }),
  disputeCapture: (unitId: string, body: any) =>
    api.post(`/disputes/units/${unitId}/capture`, body),
  disputeVerify: (unitId: string, body?: any) =>
    api.post(`/disputes/units/${unitId}/verify`, body ?? {}),
  disputeConfirmPackage: (unitId: string) =>
    api.post(`/disputes/units/${unitId}/confirm-package`, {}),
  disputeSeal: (unitId: string, body?: any) =>
    api.post(`/disputes/units/${unitId}/seal`, body ?? {}),
  disputeSuppApprove: (unitId: string, body: { face: string; reason: string }) =>
    api.post(`/disputes/units/${unitId}/supplement-approve`, body),
  disputeSuppExecute: (unitId: string, body: any) =>
    api.post(`/disputes/units/${unitId}/supplement-execute`, body),
  disputeTamper: (unitId: string, detail: string) =>
    api.post(`/disputes/units/${unitId}/tamper`, { detail }),
  disputeCrossAttempt: (unitId: string, body: { target_face: string; copy_from_evidence_id: string }) =>
    api.post(`/disputes/units/${unitId}/cross-unit-attempt`, body),
  disputeResolveReview: (reviewId: string, body: any) =>
    api.post(`/disputes/reviews/${reviewId}/resolve`, body),
  disputeArtifactUrl: (evidenceId: string) =>
    `/api/disputes/artifacts/${evidenceId}/file?token=${encodeURIComponent(getToken() || '')}`,
}

// ------------------------------------------------------------ 格式化

export function fen(n: number | null | undefined): string {
  if (n === null || n === undefined) return '—'
  return `¥${(n / 100).toFixed(2)}`
}

export function fmtTime(ts?: string | null): string {
  if (!ts) return '—'
  return ts.replace('T', ' ').slice(0, 16)
}

export const RMA_STATUS_LABEL: Record<string, { label: string; tone: string }> = {
  SUBMITTED: { label: '待客服核资格', tone: 'blue' },
  NEED_PROOF: { label: '待顾客补交付凭证', tone: 'amber' },
  CS_REJECTED: { label: '客服驳回', tone: 'red' },
  AWAIT_RETURN: { label: '已批准·待顾客交寄', tone: 'blue' },
  RETURN_IN_TRANSIT: { label: '退件在途', tone: 'cyan' },
  RETURN_ARRIVED: { label: '包裹到场·待验收', tone: 'amber' },
  DISPUTE_REVIEW: { label: '仓检差异·复核中', tone: 'orange' },
  INSPECTED_PASSED: { label: '验收合格', tone: 'green' },
  REPLACEMENT_READY: { label: '替换待补发', tone: 'violet' },
  REPLACEMENT_SHIPPED: { label: '替换已发货', tone: 'cyan' },
  WAIT_REPLACEMENT_STOCK: { label: '替换缺货·待选择', tone: 'amber' },
  REFUND_PENDING: { label: '待财务退款', tone: 'violet' },
  COMPLETED: { label: '已办结', tone: 'green' },
  CANCELLED: { label: '已撤销', tone: 'gray' },
  DISPUTE_RESOLVED: { label: '差异处理完结', tone: 'gray' },
}

export const INSPECT_LABEL: Record<string, string> = {
  PENDING: '待验收', PASSED: '合格', WRONG_ITEM: '错物/规格不符', MISSING: '少件/未见', DAMAGED: '损坏',
}

export const REFUND_STATUS_LABEL: Record<string, { label: string; tone: string }> = {
  DRAFT: { label: '待发起', tone: 'gray' },
  PAYING: { label: '支付中', tone: 'blue' },
  SUCCESS: { label: '退款成功', tone: 'green' },
  UNKNOWN: { label: '回执未知·待查询', tone: 'orange' },
  FAILED: { label: '支付失败', tone: 'red' },
  CANCELLED: { label: '已取消', tone: 'gray' },
}

export const RSV_STATUS_LABEL: Record<string, { label: string; tone: string }> = {
  ACTIVE: { label: '已预留（承诺形成）', tone: 'violet' },
  WAITING: { label: '等待库存（未承诺）', tone: 'amber' },
  RELEASED: { label: '已释放', tone: 'gray' },
  CONSUMED: { label: '已出库消耗', tone: 'green' },
}

export const SHIP_STATUS_LABEL: Record<string, string> = {
  CREATED: '已建单', HANDED_OVER: '已交承运/揽收', ARRIVED: '已到场', DELIVERED: '已妥投', CANCELLED: '已取消',
}

export const ACTION_LABEL: Record<string, string> = {
  APPLY: '提交申请', PROOF_SUBMIT: '提交补证', CS_REQUEST_PROOF: '客服要求补证', CS_APPROVE: '客服批准',
  CS_REJECT: '客服驳回', RESERVE_ACTIVE: '替换件预留', RESERVE_WAITING: '登记库存等待', RESERVE_ALLOCATED: '等待队列分配预留',
  RETURN_HANDOVER: '顾客交寄', PACKAGE_ARRIVED: '包裹到场', INSPECT_PASS: '验收合格', INSPECT_DISCREPANCY: '验收不符',
  REVIEW_CONFIRM: '复核维持不符', REVIEW_OVERTURN: '复核改判合格', CANCEL: '撤销申请',
  CUSTOMER_WAIT_RESTOCK: '顾客选择等补货', SWITCH_TO_REFUND: '顾客选择改退款',
  REFUND_DRAFT: '生成退款单', REFUND_PAID: '退款成功', PAY_RESULT_UNKNOWN: '支付回执丢失',
  REFUND_PAID_VIA_QUERY: '按退款号查询确认', REFUND_PAY_FAILED: '退款失败',
  REPLACEMENT_SHIP: '替换件真实发货', REPLACEMENT_DELIVERED: '替换件妥投', RMA_COMPLETED: '售后办结',
  CUSTOMER_REQUEST_REFUND: '顾客请求退款', ADJUSTMENT_REVIEW: '调整审批', ADJUSTMENT_REFUND_PAID: '调整退款付款',
}

// ------------------------------------------------------------ 退货争议字典

export const DISPUTE_CLASS_LABEL: Record<string, { label: string; tone: string; note: string }> = {
  PARTY_STATEMENT: { label: '双方自述', tone: 'gray', note: '陈述本身不是客观物证，须与其他材料印证' },
  PRE_SHIPMENT: { label: '交寄前资料', tone: 'blue', note: '交承运前形成，记录拍录者/时间/件号/可见面' },
  WAREHOUSE_OBSERVATION: { label: '实际仓检观察', tone: 'orange', note: '仓检到场拆包验收的实际拍录与观察' },
  INDEPENDENT_VERIFY: { label: '独立核验', tone: 'green', note: '核验岗/裁定安排的独立拍录，与原经办无同一' },
}

export const FACE_LABEL: Record<string, string> = {
  LID_TOP: '盒盖顶面', LID_EDGE: '盒盖沿/扣位', FRONT: '正面', BACK: '背面',
  LEFT: '左面', RIGHT: '右面', BOTTOM: '底面', INTERIOR: '内部', SEAL: '封签影像',
}

export const QUALITY_LABEL: Record<string, { label: string; tone: string }> = {
  CLEAR: { label: '清晰', tone: 'green' },
  BLURRY: { label: '模糊', tone: 'red' },
  PARTIAL: { label: '角度不全', tone: 'amber' },
}

export const DISPUTE_DECISION_LABEL: Record<string, { label: string; tone: string }> = {
  MERCHANT_LIABLE: { label: '商家承担该件争议款', tone: 'green' },
  MISSING_EVIDENCE_MERCHANT_BEAR: { label: '缺证按约商家承担', tone: 'orange' },
  PARTIAL: { label: '部分支持', tone: 'amber' },
  CUSTOMER_RESPONSIBLE: { label: '顾客主张不成立', tone: 'red' },
}

export const VERDICT_LABEL: Record<string, { label: string; tone: string }> = {
  SUPPORTED: { label: '主张获支持', tone: 'green' },
  REFUTED: { label: '被证据反驳', tone: 'red' },
  UNPROVEN: { label: '事实不清/证据不足', tone: 'amber' },
  MISSING: { label: '缺证', tone: 'orange' },
}

export const REVIEW_TRIGGER_LABEL: Record<string, { label: string; tone: string }> = {
  ADJUDICATOR_RECUSAL: { label: '原裁定员回避', tone: 'violet' },
  SEAL_DAMAGE: { label: '物封签损坏', tone: 'red' },
  MATERIAL_MISASSIGN: { label: '材料归错件/同图跨件', tone: 'orange' },
}

export const CUSTODY_STATUS_LABEL: Record<string, { label: string; tone: string }> = {
  RECEIVED: { label: '已收到', tone: 'blue' },
  SEALED: { label: '已封签留存', tone: 'violet' },
  OPEN_AUTHORIZED: { label: '授权开签', tone: 'amber' },
  RESEALED: { label: '补核后重新封签', tone: 'green' },
  BROKEN: { label: '封签损坏/被擅拆', tone: 'red' },
  PACKAGE_READY: { label: '证据包已确认', tone: 'green' },
  RELEASED: { label: '已转出至获准方', tone: 'gray' },
}

export const SEAL_STATUS_LABEL: Record<string, { label: string; tone: string }> = {
  INTACT: { label: '封签完好', tone: 'green' },
  OPEN_AUTHORIZED: { label: '授权开签中', tone: 'amber' },
  RESEALED: { label: '补核后重封', tone: 'green' },
  BROKEN: { label: '损坏/被擅拆', tone: 'red' },
  RELEASED: { label: '随物转出', tone: 'gray' },
}

export const CASE_STATUS_LABEL: Record<string, { label: string; tone: string }> = {
  OPEN: { label: '争议处理中', tone: 'amber' },
  ADJUDICATED: { label: '已裁定·待付款/答复', tone: 'violet' },
  SETTLED: { label: '已办结付款', tone: 'green' },
}

export const PROTOCOL_LABEL: Record<string, string> = {
  SEAL_RETAIN_V1: '原物封签留存（本平台选定）',
  EVIDENCE_PACKAGE_V1: '逐件证据包后释放（对照办法）',
}

export const DISPUTE_ACTION_LABEL: Record<string, string> = {
  BATCH_CREATED: '批次建立', CASE_OPENED: '案件开立', ISSUE_RAISED: '顾客提出争点',
  INSPECTOR_RESPOND: '原仓检人逐项回应', ISSUE_CHALLENGED: '争点质疑', EVIDENCE_CHALLENGED: '材料质疑',
  EVIDENCE_COLLECTED: '材料采集', CAPTURE: '拍录', VERIFY: '两岗核验', PACKAGE_CONFIRM: '证据包确认',
  SEAL_APPLY: '加贴封签', SUPPLEMENT_AUTHORIZE: '补核批准', AUTHORIZED_OPEN: '授权开签',
  SUPPLEMENT_DONE: '补核完成', RESEAL: '重新封签', TAMPER_OPEN: '擅自拆物',
  SEAL_INTEGRITY_CHECK: '封签完整性检查', RELEASE_TRANSFER: '流转转出', BATCH_RELEASE: '整批释放',
  REVIEW_OPENED: '开立复核', REVIEW_RESOLVED: '复核办结', ADJUDICATOR_ASSIGNED: '指派裁定员',
  RULING_ISSUED: '作出裁定', CUSTOMER_REPLY: '顾客答复', ADJUSTMENT_PROPOSED: '发起调整单',
  DISPUTE_ADJUSTMENT_PAID: '争议调整付款', CLOCK_ADVANCE: '推进剧本时钟',
}
