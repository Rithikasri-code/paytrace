import type { Account } from "../lib/types";
import { accountLabel } from "../lib/accounts";

export function AccountSelect({
  id,
  label,
  accounts,
  value,
  onChange,
  allowAny = false,
  anyLabel = "All failed payments",
  excludeId,
  hint,
}: {
  id: string;
  label: string;
  accounts: Account[];
  value: string;
  onChange: (value: string) => void;
  allowAny?: boolean;
  anyLabel?: string;
  excludeId?: string;
  hint?: string;
}) {
  return (
    <div>
      <label className="label" htmlFor={id}>
        {label}
      </label>
      <select
        id={id}
        className="field"
        value={value}
        onChange={(event) => onChange(event.target.value)}
        disabled={accounts.length === 0}
      >
        {allowAny ? <option value="">{anyLabel}</option> : null}
        {accounts.map((account) => (
          <option key={account.id} value={account.id} disabled={account.id === excludeId}>
            {accountLabel(account)}
          </option>
        ))}
      </select>
      {hint ? <p className="mt-1 text-[11px] leading-relaxed text-faint">{hint}</p> : null}
    </div>
  );
}
