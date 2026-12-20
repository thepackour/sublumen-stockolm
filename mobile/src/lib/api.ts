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

  let response: Response;
  try {
    response = await fetch(url, {
      method: options.method ?? 'GET',
      headers,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
    });
  } catch {
    throw new ApiError(0, '서버에 연결할 수 없습니다. 네트워크와 서버 주소를 확인해 주세요.');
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
};

export type StrategyConfig = {
  id: number;
  name: string;
  strategy: string;
  parameters: Record<string, number>;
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
};

export type AutomationMode = 'SIGNAL_ONLY' | 'APPROVAL';

export type RiskLimits = {
  max_order_amount: number | null;
  max_positions: number | null;
  max_weight_per_symbol: number | null;
  max_daily_loss: number | null;
};

export type TradingSettings = RiskLimits & {
  kill_switch: boolean;
  automation_mode: string;
  whitelist: string[];
  effective: RiskLimits & { max_order_amount: number; max_positions: number; max_weight_per_symbol: number };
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
  side: Side;
  order_type: string;
  quantity: number;
  estimated_price: number | null;
  estimated_amount: number;
  status: OrderStatus;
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
      positions: { symbol: string; quantity: number; average_price: number }[];
    };

export type StockSearchItem = {
  symbol: string;
  name: string;
  market: string;
  is_domestic: boolean;
  currency: string | null;
};

export type StockPrice = {
  symbol: string;
  date: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  change: number;
};

export type TechnicalAnalysisResult = {
  symbol: string;
  strategy: string;
  strategy_display_name: string;
  latest: { date: string; close: number; signal: 'BUY' | 'SELL' | 'HOLD'; reason: string };
};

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
    body: Partial<RiskLimits> & { automation_mode?: AutomationMode; whitelist?: string[] },
  ) => request<TradingSettings>('/api/v1/trading/settings', { method: 'PATCH', token, body }),

  orders: (token: string, scope: 'open' | 'all' = 'all', limit = 50) =>
    request<Order[]>('/api/v1/orders', { token, query: { scope, limit } }),
  approveOrder: (token: string, id: number) =>
    request<Order>(`/api/v1/orders/${id}/approve`, { method: 'POST', token }),
  rejectOrder: (token: string, id: number) =>
    request<Order>(`/api/v1/orders/${id}/reject`, { method: 'POST', token }),
  account: (token: string) => request<Account>('/api/v1/account', { token }),

  signals: (token: string, limit = 50) =>
    request<Signal[]>('/api/v1/signals', { token, query: { limit } }),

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

  searchStocks: (token: string, query: string) =>
    request<StockSearchItem[]>('/api/v1/stocks', { token, query: { query, limit: 10 } }),
  stockPrice: (token: string, symbol: string) =>
    request<StockPrice>(`/api/v1/stocks/${encodeURIComponent(symbol)}/price`, { token }),
  analyze: (token: string, symbol: string, strategy: string) =>
    request<TechnicalAnalysisResult>('/api/v1/technical-analysis', {
      method: 'POST',
      token,
      body: { symbol, strategy, include_history: false },
    }),
  chat: (token: string, question: string) =>
    request<{ answer: string }>('/api/v1/chat', { method: 'POST', token, body: { question } }),
};
