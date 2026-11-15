export const DISTORTIONS = [
  { name: "split", label: "Split", note: "One payment appears as two parts that add up." },
  { name: "merge", label: "Merge", note: "Two nearby payments share one line." },
  { name: "duplicate", label: "Duplicate", note: "The bank repeats a line a minute later." },
  { name: "fee", label: "Fee", note: "A small fee is deducted from the amount." },
  { name: "rounding", label: "Rounding", note: "The amount is rounded to the nearest rupee." },
  { name: "date_drift", label: "Date drift", note: "The value date moves one or two days later." },
  {
    name: "missing_reference",
    label: "No reference",
    note: "The reference column is left blank.",
  },
  {
    name: "malformed_reference",
    label: "Messy reference",
    note: "The reference is uppercased and punctuation changes.",
  },
] as const;

export function StatementOptions({
  style,
  onStyle,
  seed,
  onSeed,
  distortions,
  onToggleDistortion,
  references,
  onReferences,
  showReferences = true,
  compact = false,
}: {
  style: "clean" | "messy";
  onStyle: (style: "clean" | "messy") => void;
  seed: number | null;
  onSeed: (seed: number | null) => void;
  distortions: string[];
  onToggleDistortion: (name: string) => void;
  references: string;
  onReferences: (value: string) => void;
  showReferences?: boolean;
  compact?: boolean;
}) {
  return (
    <div className="flex flex-col gap-4">
      <div className={`grid gap-4 ${compact ? "sm:grid-cols-2" : "sm:grid-cols-[1fr_auto]"}`}>
        <div>
          <span className="label">Statement style</span>
          <div className="flex flex-wrap gap-1.5" role="group" aria-label="Statement style">
            <button
              type="button"
              className={`btn btn-small ${style === "messy" ? "btn-primary" : "btn-ghost"}`}
              aria-pressed={style === "messy"}
              onClick={() => onStyle("messy")}
            >
              Messy bank export
            </button>
            <button
              type="button"
              className={`btn btn-small ${style === "clean" ? "btn-primary" : "btn-ghost"}`}
              aria-pressed={style === "clean"}
              onClick={() => onStyle("clean")}
            >
              Clean export
            </button>
          </div>
          <p className="mt-1 text-[11px] leading-relaxed text-faint">
            {style === "messy"
              ? "Mixed date formats, separate withdrawal and deposit columns, a BOM."
              : "ISO dates, paise, and an explicit direction column."}
          </p>
        </div>
        <div className="sm:w-36">
          <label className="label" htmlFor="statement-seed">
            Seed
          </label>
          <input
            id="statement-seed"
            className="field"
            inputMode="numeric"
            value={seed ?? ""}
            onChange={(event) => {
              const next = event.target.value.trim();
              onSeed(next === "" ? null : Number.parseInt(next, 10));
            }}
            placeholder="7"
          />
          <p className="mt-1 text-[11px] text-faint">Same seed, same statement.</p>
        </div>
      </div>

      <div>
        <span className="label">Distortions</span>
        <div className="flex flex-wrap gap-1.5">
          {DISTORTIONS.map((distortion) => {
            const active = distortions.includes(distortion.name);
            return (
              <button
                key={distortion.name}
                type="button"
                title={distortion.note}
                aria-pressed={active}
                className={`chip chip-button ${active ? "chip-active" : ""}`}
                onClick={() => onToggleDistortion(distortion.name)}
              >
                {distortion.label}
              </button>
            );
          })}
        </div>
        <p className="mt-1.5 text-[11px] leading-relaxed text-faint">
          Each row gets at most one distortion. A seed decides which rows, so a drill
          reproduces the same CSV.
        </p>
      </div>

      {showReferences ? (
        <div>
          <label className="label" htmlFor="statement-references">
            Limit to references (optional)
          </label>
          <input
            id="statement-references"
            className="field"
            value={references}
            onChange={(event) => onReferences(event.target.value)}
            placeholder="pay:chai-2026-11-12-0001, refund:refund-0001"
          />
          <p className="mt-1 text-[11px] leading-relaxed text-faint">
            Comma-separated. Leave blank to distort every eligible row.
          </p>
        </div>
      ) : null}
    </div>
  );
}
