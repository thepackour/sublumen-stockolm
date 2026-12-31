import { API_URL } from './config';

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public code?: string,
  ) {
    super(message);
  }
}

type Options = {
  method?: 'GET' | 'POST' | 'PATCH' | 'DELETE';
  body?: unknown;
  token?: string | null;
  query?: Record<string, string | number | undefined>;
};

const REQUEST_TIMEOUT_MS = 60_000;

let onUnauthorized: (() => void) | null = null;

/** Called by the auth provider so an expired token logs the user out. */
export function setUnauthorizedHandler(handler: (() => void) | null) {
  onUnauthorized = handler;
}

export async function request<T>(path: string, options: Options = {}): Promise<T> {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(options.query ?? {})) {
    if (value !== undefined) params.append(key, String(value));
  }
  const url = `${API_URL}${path}${params.size ? `?${params}` : ''}`;
  const headers: Record<string, string> = { Accept: 'application/json' };
  if (options.body !== undefined) headers['Content-Type'] = 'application/json';
  if (options.token) headers.Authorization = `Bearer ${options.token}`;

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  let response: Response;
  try {
    response = await fetch(url, {
      method: options.method ?? 'GET',
      headers,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
      signal: controller.signal,
    });
  } catch {
    throw controller.signal.aborted
      ? new ApiError(0, '서버 응답이 너무 늦습니다. 잠시 뒤 다시 시도해 주세요.')
      : new ApiError(0, '서버에 연결할 수 없습니다. 네트워크와 서버 주소를 확인해 주세요.');
  } finally {
    clearTimeout(timer);
  }

  const text = await response.text();
  const data = text ? safeJson(text) : null;
  if (!response.ok) {
    if (response.status === 401 && options.token) onUnauthorized?.();
    const body = (data && typeof data === 'object' ? data : {}) as {
      message?: unknown;
      code?: unknown;
      detail?: unknown;
    };
    const message =
      (typeof body.message === 'string' && body.message) ||
      (body.detail !== undefined && '입력값을 확인해 주세요.') ||
      `요청이 실패했습니다 (${response.status}).`;
    const code = typeof body.code === 'string' ? body.code : undefined;
    throw new ApiError(response.status, message, code);
  }
  return data as T;
}

function safeJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

// ---- types matching backend/app/api/v1 ----

export type Side = 'BUY' | 'SELL';

/** An analysis agent's opinion as it stood when the signal or order was made. */
export type AgentOpinion = {
  agent: string;
  agent_label: string;
  verdict: 'POSITIVE' | 'NEUTRAL' | 'NEGATIVE';
  verdict_label: string;
  confidence: number;
  reasons: { text: string; url: string | null }[];
  explanation: string;
  basis: string;
  created_at: string;
  checked_at: string;
};

export type Signal = {
  id: number;
  strategy_config_id: number;
  strategy_config_name: string | null;
  symbol: string;
  strategy: string;
  side: Side;
  signal_date: string;
  close_price: number;
  reason: string;
  indicators: Record<string, number>;
  status: string;
  created_at: string;
  notified_at: string | null;
  opinions?: AgentOpinion[];
};

/** A stock picked for being popular, analysed with the user's own. */
export type PopularStock = {
  symbol: string;
  name: string;
  rank: number;
  sources: string[];
  pick_date: string;
  /** The day the ranking is from; usually the pick date. */
  basis_date: string;
};

/** The explainer's plain summary of one day of decisions. */
export type HubSummary = { date: string; text: string };

/** The hub's decision on one stock for one day. */
export type HubDecision = {
  id: number;
  symbol: string;
  /** Missing on older servers, null when the name is not known. */
  name?: string | null;
  /** Decided on only because the stock is popular. */
  popular?: boolean;
  decision_date: string;
  action: Side | 'HOLD';
  action_label: string;
  source: 'AI' | 'RULE' | 'DISAGREED' | 'ERROR';
  confidence: number;
  summary: string;
  evidence: { agent: string; text: string }[];
  /** Why a 매수 or 매도 led to no order. */
  note: string | null;
  created_at: string;
};

export type RuleText = { buy: string[]; sell: string[] };

/** How a made strategy did on past prices, in percent. */
export type TestResult = {
  return_rate: number;
  buy_and_hold: number;
  max_drawdown: number;
  trades: number;
  wins: number;
  open_positions: number;
};

export type StrategyCandidate = RuleText & {
  name: string;
  idea: string;
  /** The part of the test period the AI got results of. */
  seen: TestResult;
  /** The part it never saw. */
  unseen: TestResult;
  verdict: { tone: 'good' | 'neutral' | 'bad'; text: string };
  /** Set once it is registered as a strategy. */
  config_id: number | null;
};

export type StrategyIdea = {
  id: number;
  wish: string;
  stocks: { symbol: string; name: string }[];
  status: 'RUNNING' | 'DONE' | 'FAILED';
  error: string | null;
  result: {
    candidates: StrategyCandidate[];
    not_covered: string;
    skipped: string[];
    seen_period: { start: string; end: string };
    unseen_period: { start: string; end: string };
  } | null;
  created_at: string;
};

export type StrategyConfig = {
  id: number;
  name: string;
  strategy: string;
  parameters: Record<string, unknown>;
  /** A strategy made from conditions, in plain words. Missing on older servers. */
  rule_text?: RuleText | null;
  symbols: string[];
  enabled: boolean;
  updated_at: string;
};

export type StrategyMeta = {
  name: string;
  display_name: string;
  description: string;
  default_parameters: Record<string, number>;
};

export type TradingStatus = {
  worker_alive: boolean;
  worker_last_heartbeat: string | null;
  kill_switch: boolean;
  automation_mode: string;
  broker_connected?: boolean;
  broker_synced_at?: string | null;
  pending_approvals?: number;
  // Set while automatic trading is stopped by a holdings mismatch.
  auto_halted_at?: string | null;
  auto_halt_reason?: string | null;
  last_reconciliation?: {
    day: string;
    ok: boolean;
    checked_at: string;
    differences: { symbol: string; expected: number; actual: number }[];
  } | null;
  // null: the server worker has no KIS keys. Otherwise its last broker call.
  broker_status?: { ok: boolean; message: string | null; checked_at: string } | null;
};

export type AutomationMode = 'SIGNAL_ONLY' | 'APPROVAL' | 'PAPER_AUTO';

export type RiskLimits = {
  max_order_amount: number | null;
  max_positions: number | null;
  max_weight_per_symbol: number | null;
  max_daily_loss: number | null;
  /** 0.1 = sell at 10% below the buy price; 0 = off, null = server default. */
  stop_loss_rate?: number | null;
};

export type TradingSettings = RiskLimits & {
  kill_switch: boolean;
  automation_mode: string;
  whitelist: string[];
  stop_loss_auto?: boolean;
  market_filter?: boolean;
  effective: RiskLimits & { max_order_amount: number; max_positions: number; max_weight_per_symbol: number };
};

export type WeeklyReport = {
  id: number;
  week_start: string;
  week_end: string;
  signals: number;
  signals_without_order: number;
  orders: number;
  auto_orders: number;
  filled: number;
  partial: number;
  vetoed: number;
  rejected: number;
  failed: number;
  missed: number;
  buy_amount: number;
  sell_amount: number;
  realized_profit: number;
  unknown_cost_quantity: number;
  account: { total_value: number; change: number | null; change_rate: number | null } | null;
  checks_ok: number;
  checks_mismatch: number;
  /** Missing in older reports and when prices could not be read; null before the first decision. */
  scorecard?: Scorecard | null;
};

type Score = { right: number; total: number; enough: boolean };
type VirtualAccount = { return_rate: number; buys: number; holding: number };

export type Scorecard = {
  since: string;
  as_of: string;
  agents: ({ agent: string; label: string; days: number } & Score)[];
  hub: { days: number; trades: Score; holds: { missed: number; total: number } };
  virtual: { hub: VirtualAccount; technical: VirtualAccount; kospi: number };
  without_price: number;
};

export type RiskCheck = { name: string; passed: boolean; detail: string };

export type OrderStatus =
  | 'PROPOSED'
  | 'APPROVED'
  | 'SUBMITTING'
  | 'SUBMITTED'
  | 'FILLED'
  | 'PARTIAL'
  | 'UNFILLED'
  | 'REJECTED'
  | 'EXPIRED'
  | 'VETOED'
  | 'FAILED'
  | 'UNKNOWN';

export type Order = {
  id: number;
  signal_id: number | null;
  account_type: string;
  symbol: string;
  name?: string | null;
  side: Side;
  order_type: string;
  quantity: number;
  estimated_price: number | null;
  estimated_amount: number;
  status: OrderStatus;
  is_auto?: boolean;
  is_stop_loss?: boolean;
  reason: string | null;
  veto_reason: string | null;
  risk_checks: RiskCheck[];
  expires_at: string | null;
  approved_at: string | null;
  submitted_at: string | null;
  broker_order_id: string | null;
  filled_quantity: number;
  average_fill_price: number | null;
  error_message: string | null;
  created_at: string;
  opinions?: AgentOpinion[];
};

export type Position = {
  symbol: string;
  quantity: number;
  average_price: number;
  /** Missing on older servers; null until the next balance sync. */
  name?: string | null;
  current_price?: number | null;
  profit_loss?: number | null;
  /** 0.1 = 10% above what was paid. */
  profit_rate?: number | null;
};

export type Account =
  | { connected: false; account_type: string; positions: [] }
  | {
      connected: true;
      account_type: string;
      cash: number;
      settled_cash: number;
      stock_value: number;
      total_value: number;
      profit_loss: number;
      asset_change: number;
      synced_at: string;
      positions: Position[];
    };

export type StockSearchItem = {
  symbol: string;
  name: string;
  market: string;
  is_domestic: boolean;
  currency: string | null;
};

export type StockOverview = {
  symbol: string;
  name: string;
  market: string;
  is_domestic: boolean;
  currency: string | null;
  latest: {
    date: string;
    close: number;
    change: number;
    period_change: number | null;
    period_high: number;
    period_low: number;
  } | null;
  chart: { date: string; close: number }[];
  financials: {
    business_year: number;
    statement: string;
    accounts: { name: string; current: number | null; previous: number | null }[];
    debt_ratio: number | null;
    // Only for overseas stocks.
    currency?: string;
    basis?: string;
  } | null;
  news: { title: string; summary: string | null; url: string | null; published_at: string | null }[];
};

export type CandleInterval = 'day' | 'week' | 'month';

export type Candle = {
  date: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  ma5: number | null;
  ma20: number | null;
  ma60: number | null;
  bb_upper: number | null;
  bb_lower: number | null;
  rsi: number | null;
};

export type AnalysisTone = 'good' | 'neutral' | 'bad';

export type AnalysisCardData = {
  key: string;
  title: string;
  label: string;
  tone: AnalysisTone;
  summary: string;
};

export type StockAnalysis = {
  id: number;
  symbol: string;
  name: string;
  status: 'RUNNING' | 'DONE' | 'FAILED';
  cards: AnalysisCardData[] | null;
  detail: string | null;
  error: string | null;
  created_at: string;
  finished_at: string | null;
  valid_until: string | null;
  valid: boolean;
  reused?: boolean;
};

export type ChatTurn = { role: 'user' | 'assistant'; content: string };

export const api = {
  login: (email: string, password: string, otp?: string) =>
    request<{ access_token: string; expires_in: number }>('/api/v1/auth/login', {
      method: 'POST',
      body: { email, password, otp: otp || undefined },
    }),
  me: (token: string) =>
    request<{ id: number; name: string; email: string }>('/api/v1/auth/me', { token }),

  registerDevice: (token: string, expoPushToken: string, platform: string, name?: string) =>
    request('/api/v1/devices', {
      method: 'POST',
      token,
      body: { expo_push_token: expoPushToken, platform, name },
    }),
  testPush: (token: string) =>
    request<{ sent: number; failed: number }>('/api/v1/devices/test-push', {
      method: 'POST',
      token,
    }),

  status: (token: string) => request<TradingStatus>('/api/v1/trading/status', { token }),
  setKillSwitch: (token: string, on: boolean) =>
    request('/api/v1/trading/settings', { method: 'PATCH', token, body: { kill_switch: on } }),

  tradingSettings: (token: string) =>
    request<TradingSettings>('/api/v1/trading/settings', { token }),
  updateTradingSettings: (
    token: string,
    body: Partial<RiskLimits> & { automation_mode?: AutomationMode; whitelist?: string[]; stop_loss_auto?: boolean; market_filter?: boolean },
  ) => request<TradingSettings>('/api/v1/trading/settings', { method: 'PATCH', token, body }),

  orders: (token: string, scope: 'open' | 'all' = 'all', limit = 50) =>
    request<Order[]>('/api/v1/orders', { token, query: { scope, limit } }),
  approveOrder: (token: string, id: number) =>
    request<Order>(`/api/v1/orders/${id}/approve`, { method: 'POST', token }),
  rejectOrder: (token: string, id: number) =>
    request<Order>(`/api/v1/orders/${id}/reject`, { method: 'POST', token }),
  resumeAuto: (token: string) =>
    request<TradingStatus>('/api/v1/trading/auto/resume', { method: 'POST', token }),
  weeklyReports: (token: string, limit = 4) =>
    request<WeeklyReport[]>('/api/v1/reports/weekly', { token, query: { limit } }),
  account: (token: string) => request<Account>('/api/v1/account', { token }),

  signals: (token: string, limit = 50) =>
    request<Signal[]>('/api/v1/signals', { token, query: { limit } }),

  hubDecisions: (token: string, limit = 100) =>
    request<HubDecision[]>('/api/v1/hub/decisions', { token, query: { limit } }),
  hubSummary: (token: string) => request<HubSummary | null>('/api/v1/hub/summary', { token }),
  popularStocks: (token: string) => request<PopularStock[]>('/api/v1/hub/popular', { token }),

  strategies: (token: string) =>
    request<StrategyMeta[]>('/api/v1/technical-analysis/strategies', { token }),
  strategyConfigs: (token: string) =>
    request<StrategyConfig[]>('/api/v1/strategy-configs', { token }),
  createStrategyConfig: (
    token: string,
    body: { name: string; strategy: string; symbols: string[]; parameters?: Record<string, number> },
  ) => request<StrategyConfig>('/api/v1/strategy-configs', { method: 'POST', token, body }),
  updateStrategyConfig: (token: string, id: number, body: Partial<StrategyConfig>) =>
    request<StrategyConfig>(`/api/v1/strategy-configs/${id}`, { method: 'PATCH', token, body }),
  deleteStrategyConfig: (token: string, id: number) =>
    request(`/api/v1/strategy-configs/${id}`, { method: 'DELETE', token }),

  latestStrategyIdea: (token: string) =>
    request<StrategyIdea | null>('/api/v1/strategy-ideas/latest', { token }),
  strategyIdea: (token: string, id: number) =>
    request<StrategyIdea>(`/api/v1/strategy-ideas/${id}`, { token }),
  startStrategyIdea: (token: string, wish: string, symbols: string[]) =>
    request<StrategyIdea>('/api/v1/strategy-ideas', { method: 'POST', token, body: { wish, symbols } }),
  adoptStrategyIdea: (token: string, id: number, candidate: number) =>
    request<StrategyConfig>(`/api/v1/strategy-ideas/${id}/adopt`, {
      method: 'POST',
      token,
      body: { candidate },
    }),

  searchStocks: (token: string, query: string) =>
    request<StockSearchItem[]>('/api/v1/stocks', { token, query: { query, limit: 10 } }),
  stockOverview: (token: string, symbol: string) =>
    request<StockOverview>(`/api/v1/stocks/${encodeURIComponent(symbol)}/overview`, { token }),

  candles: (token: string, symbol: string, interval: CandleInterval) =>
    request<{ symbol: string; interval: CandleInterval; candles: Candle[] }>(
      `/api/v1/stocks/${encodeURIComponent(symbol)}/candles`,
      { token, query: { interval } },
    ),

  analyses: (token: string, symbol?: string) =>
    request<StockAnalysis[]>('/api/v1/analyses', { token, query: { symbol } }),
  analysis: (token: string, id: number) =>
    request<StockAnalysis>(`/api/v1/analyses/${id}`, { token }),
  startAnalysis: (token: string, symbol: string) =>
    request<StockAnalysis>('/api/v1/analyses', { method: 'POST', token, body: { symbol } }),
  askAboutAnalysis: (token: string, id: number, messages: ChatTurn[]) =>
    request<{ answer: string }>(`/api/v1/analyses/${id}/chat`, {
      method: 'POST',
      token,
      body: { messages },
    }),
};
