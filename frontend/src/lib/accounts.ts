import type { Account } from "../lib/types";

export function accountLabel(account: Account): string {
  return `${account.name} — ${account.code}`;
}

export function findAccount(accounts: Account[], id: string | null | undefined): Account | undefined {
  if (!id) return undefined;
  return accounts.find((account) => account.id === id);
}

export function accountCode(accounts: Account[], id: string | null | undefined): string {
  return findAccount(accounts, id)?.code ?? (id ? `${id.slice(0, 8)}…` : "unknown account");
}
