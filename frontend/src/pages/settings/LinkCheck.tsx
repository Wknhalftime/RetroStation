import { useState } from "react";
import { PageHeader } from "@/components/ui/PageHeader";
import { Spinner } from "@/components/ui/Spinner";
import { EmptyState } from "@/components/ui/EmptyState";
import { useLinkCheck, useLinkCheckDone } from "@/api/linkCheck";
import type { LinkCheckPage, LinkCheckRow } from "@/api/linkCheck";

// Phase 4.2 PR 2, SPEC S7 (design C23; D3, D14, D17): Lance's one page over the labelled
// sample. He ticks Wrong on the wrong links only and presses Done; a row Claude labelled wrong
// starts ticked, so leaving it alone keeps it wrong.

function signals(row: LinkCheckRow): string {
  const found = row.evidence["signals"];
  return Array.isArray(found) ? found.map(String).join(", ") : "";
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

// Which act the link names: its disambiguation (evidence v1's target) and its MBID.
function targetDetail(row: LinkCheckRow): string {
  const target = row.evidence["target"];
  const disambiguation =
    isRecord(target) && typeof target["disambiguation"] === "string"
      ? target["disambiguation"]
      : "";
  return [disambiguation && `(${disambiguation})`, row.target_mbid ?? ""]
    .filter(Boolean)
    .join(" ");
}

interface TitleLine {
  key: string;
  text: string;
}

// The titles the link rests on (evidence v1, C30): where each was found, its acts, and
// whether it was rare or left uncounted.
function titleLines(row: LinkCheckRow): TitleLine[] {
  const titles = row.evidence["titles"];
  if (!Array.isArray(titles)) return [];
  return titles.filter(isRecord).map((entry, index) => {
    const title = typeof entry["title"] === "string" ? entry["title"] : "?";
    const notes = [
      typeof entry["found"] === "string" ? entry["found"] : null,
      typeof entry["acts"] === "number" ? `${entry["acts"]} acts` : null,
      entry["rare"] === true ? "rare" : null,
      entry["counted"] === false ? "not counted" : null,
    ].filter((note): note is string => note !== null);
    return { key: `${index}-${title}`, text: `“${title}” (${notes.join(", ")})` };
  });
}

function Round({ page }: { page: LinkCheckPage }) {
  const done = useLinkCheckDone();
  const [wrong, setWrong] = useState<Set<string>>(
    () => new Set(page.rows.filter((row) => row.label === "wrong").map((row) => row.id))
  );

  function toggle(id: string) {
    setWrong((held) => {
      const next = new Set(held);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  return (
    <section className="space-y-4">
      <p className="text-sm text-gray-600">
        Round {page.round}: tick Wrong on each link that is wrong, then press Done. A row Claude
        thought wrong starts ticked.
      </p>
      <div className="overflow-hidden rounded-xl border border-gray-200 bg-white shadow-sm">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-gray-100 bg-gray-50 text-left">
              <th className="px-4 py-2.5 font-semibold text-gray-600">Log name</th>
              <th className="px-4 py-2.5 font-semibold text-gray-600">Linked to</th>
              <th className="px-4 py-2.5 font-semibold text-gray-600">Claude</th>
              <th className="px-4 py-2.5 font-semibold text-gray-600">Evidence</th>
              <th className="px-4 py-2.5 font-semibold text-gray-600">Wrong</th>
            </tr>
          </thead>
          <tbody>
            {page.rows.map((row) => (
              <tr key={row.id} className="border-b border-gray-100">
                <td className="px-4 py-2.5 font-medium text-gray-900">{row.name}</td>
                <td className="px-4 py-2.5 text-gray-700">
                  <span>{row.target_name}</span>
                  {row.source === "sweep_made" && (
                    <span className="ml-2 text-xs text-amber-600">made by the sweep</span>
                  )}
                  {targetDetail(row) && (
                    <span className="block text-xs text-gray-400">{targetDetail(row)}</span>
                  )}
                </td>
                <td className="px-4 py-2.5 text-gray-700">
                  <span>Claude: {row.label ?? "no label"}</span>
                  {row.sure === false && (
                    <span className="ml-2 text-xs text-amber-600">unsure</span>
                  )}
                  {row.basis.length > 0 && (
                    <span className="block text-xs text-gray-400">
                      Read: {row.basis.join(", ")}
                    </span>
                  )}
                </td>
                <td className="px-4 py-2.5 text-xs text-gray-500">
                  <span>{signals(row)}</span>
                  {titleLines(row).length > 0 && (
                    <ul className="mt-1 space-y-0.5">
                      {titleLines(row).map((line) => (
                        <li key={line.key}>{line.text}</li>
                      ))}
                    </ul>
                  )}
                </td>
                <td className="px-4 py-2.5">
                  <label className="inline-flex items-center gap-1 text-xs text-gray-700">
                    <input
                      type="checkbox"
                      checked={wrong.has(row.id)}
                      onChange={() => toggle(row.id)}
                    />
                    Wrong
                  </label>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {done.isError && (
        <p role="alert" className="rounded-md bg-red-50 p-3 text-sm text-red-700">
          Done didn't go through. Please try again.
        </p>
      )}
      <button
        type="button"
        disabled={done.isPending}
        onClick={() => done.mutate({ round: page.round ?? 1, wrong: [...wrong] })}
        className="rounded-md bg-indigo-600 px-4 py-2 text-sm font-medium text-white disabled:opacity-50"
      >
        Done
      </button>
    </section>
  );
}

export function LinkCheck() {
  const { data: page, isLoading, isError } = useLinkCheck();

  return (
    <div className="space-y-6">
      <PageHeader
        title="Link check"
        description="The linker's sample of automatic links, labelled by Claude: mark the wrong ones"
      />

      {isLoading && (
        <div role="status" className="flex justify-center py-12">
          <Spinner className="h-6 w-6 text-indigo-500" />
          <span className="sr-only">Loading</span>
        </div>
      )}

      {isError && (
        <p role="alert" className="rounded-md bg-red-50 p-4 text-sm text-red-700">
          Failed to load Link check. Please try again.
        </p>
      )}

      {page?.state === "empty" && (
        <EmptyState
          title="No sample yet"
          description="The sample is drawn from a linker dry run on the staging copy."
        />
      )}

      {page?.state === "labelling" && (
        <p className="text-sm text-gray-600">
          Claude is labelling the sample: {page.labelled} of {page.sample} labelled.
        </p>
      )}

      {page?.state === "open" && <Round key={page.round ?? 0} page={page} />}

      {page?.state === "finished" && (
        <p className="text-sm text-gray-600">
          Link check is finished: every label is in. Thank you.
        </p>
      )}
    </div>
  );
}
