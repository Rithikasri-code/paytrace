import type {
  Account,
  BankSummary,
  DisputeQueue,
  DisputeQueueRequest,
  DisputeRules,
  Integrity,
  Journal,
  Payment,
  PaymentDetail,
  ReconciliationRequest,
  ReconciliationResult,
  Refund,
  RefundResolution,
  Scenario,
  SimulationState,
} from "./types";

const BASE = import.meta.env.VITE_API_BASE ?? "";

export class ApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

interface ValidationIssue {
  loc?: Array<string | number>;
  msg?: string;
}

function describeDetail(body: unknown, status: number): string {
  if (typeof body === "string" && body.trim()) return body;
  if (body && typeof body === "object") {
    const detail = (body as { detail?: unknown }).detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      const issues = detail as ValidationIssue[];
      const text = issues
        .map((issue) => {
          const where = issue.loc?.filter((part) => part !== "body").join(".");
          return where ? `${where}: ${issue.msg ?? "invalid"}` : issue.msg;
        })
        .filter(Boolean)
        .join("; ");
      if (text) return text;
    }
  }
  return `The API answered ${status}.`;
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  return (await requestWithStatus<T>(path, init)).data;
}

async function requestWithStatus<T>(
  path: string,
  init: RequestInit = {},
): Promise<{ data: T; status: number }> {
  const headers = new Headers(init.headers);
  if (init.body !== undefined) headers.set("Content-Type", "application/json");
  const response = await fetch(`${BASE}${path}`, { ...init, headers });
  if (!response.ok) {
    let body: unknown = null;
    const text = await response.text();
    if (text) {
      try {
        body = JSON.parse(text);
      } catch {
        body = text;
      }
    }
    throw new ApiError(describeDetail(body, response.status), response.status);
  }
  if (response.status === 204) return { data: undefined as T, status: response.status };
  return { data: (await response.json()) as T, status: response.status };
}

function json(body: unknown): RequestInit {
  return { body: JSON.stringify(body) };
}

export const api = {
  health: () => request<{ status: string }>("/health"),
  accounts: () => request<Account[]>("/api/ledger/accounts"),
  integrity: () => request<Integrity>("/api/ledger/integrity"),
  transactions: (limit = 100) =>
    request<Journal[]>(`/api/ledger/transactions?limit=${limit}`),
  payments: (limit = 50) => request<Payment[]>(`/api/payments?limit=${limit}`),
  payment: (id: string) => request<PaymentDetail>(`/api/payments/${id}`),
  createPayment: async (body: {
    request_key: string;
    payer_account_id: string;
    payee_account_id: string;
    amount_paise: number;
  }) => {
    const result = await requestWithStatus<Payment>("/api/payments", {
      method: "POST",
      ...json(body),
    });
    return { payment: result.data, replayed: result.status === 200 };
  },
  resolvePayment: (id: string) =>
    request<Payment>(`/api/payments/${id}/resolve`, { method: "POST" }),
  refundPayment: async (
    id: string,
    body: { request_key: string; amount_paise: number },
  ) => {
    const result = await requestWithStatus<Refund>(`/api/payments/${id}/refunds`, {
      method: "POST",
      ...json(body),
    });
    return {
      refund: result.data,
      replayed: result.status === 200,
      waiting: result.status === 202,
    };
  },
  resolveRefund: async (paymentId: string, refundId: string) => {
    const result = await requestWithStatus<RefundResolution>(
      `/api/payments/${paymentId}/refunds/${refundId}/resolve`,
      { method: "POST" },
    );
    return { refund: result.data, waiting: result.status === 202 };
  },
  simulationState: () => request<SimulationState>("/api/simulation/state"),
  scenarios: () => request<Scenario[]>("/api/simulation/scenarios"),
  armFault: (scenario: string, times = 1) =>
    request<SimulationState>("/api/simulation/faults", {
      method: "POST",
      ...json({ scenario, times }),
    }),
  randomize: (seed: number) =>
    request<SimulationState>("/api/simulation/randomize", {
      method: "POST",
      ...json({ seed }),
    }),
  resetSimulation: () =>
    request<SimulationState>("/api/simulation/reset", { method: "POST" }),
  bank: () => request<BankSummary>("/api/simulation/bank"),
  runReconciliation: (body: ReconciliationRequest) =>
    request<ReconciliationResult>("/api/reconciliation/run", {
      method: "POST",
      ...json(body),
    }),
  runDisputes: (body: DisputeQueueRequest) =>
    request<DisputeQueue>("/api/disputes/queue", {
      method: "POST",
      ...json(body),
    }),
  disputeRules: () => request<DisputeRules>("/api/disputes/rules"),
};

export const queryKeys = {
  accounts: ["accounts"] as const,
  integrity: ["integrity"] as const,
  transactions: (limit: number) => ["transactions", limit] as const,
  payments: (limit: number) => ["payments", limit] as const,
  payment: (id: string) => ["payment", id] as const,
  simulationState: ["simulation", "state"] as const,
  scenarios: ["simulation", "scenarios"] as const,
  bank: ["simulation", "bank"] as const,
  disputeRules: ["disputes", "rules"] as const,
};

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error) return error.message;
  return "Something went wrong before the API could answer.";
}
