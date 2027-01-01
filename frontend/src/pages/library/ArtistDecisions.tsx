import { useState } from "react";
import { Link } from "react-router-dom";
import {
  useArtistDecisions,
  useKeepSeparate,
  useRefreshArtistDecisions,
} from "@/api/artistDecisions";
import { useMergeArtist } from "@/api/artists";
import { artistNameText } from "@/components/domain/matcher/ArtistName";
import { PageHeader } from "@/components/ui/PageHeader";
import { Spinner } from "@/components/ui/Spinner";
import { errorText } from "@/lib/errors";
import type { DecisionArtist, DecisionRow } from "@/lib/schemas/artistDecisions";
import { cn } from "@/lib/utils";

// Artist model phase 5 PR 4, SPEC S10 to S12, E10 (AUD-R134, AUD-R135): the library names two or
// more artists share, each merged or kept separate. A file on the wrong act is fixed by its tags.

const TABS = [
  { id: "open", label: "To decide", empty: "No shared names to decide." },
  { id: "kept", label: "Kept separate", empty: "No names kept separate." },
] as const;

const PRIMARY =
  "rounded-md bg-indigo-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50";
const SECONDARY =
  "rounded-md border border-gray-300 bg-white px-3 py-1.5 text-sm font-medium text-gray-700 hover:bg-gray-50 disabled:opacity-50";

const plural = (n: number, word: string) =>
  `${n.toLocaleString("en-US")} ${word}${n === 1 ? "" : "s"}`;

/** What tells an artist from another of its name. */
function detailsOf(artist: DecisionArtist): string {
  const known = artist.disambiguation ?? (artist.mbid === null ? "no MusicBrainz ID" : null);
  return [known, plural(artist.files, "file")].filter(Boolean).join(" · ");
}

const described = (artist: DecisionArtist) => `${artistNameText(artist)} (${detailsOf(artist)})`;

function mostFiles(artists: DecisionArtist[]): DecisionArtist {
  return artists.reduce((best, a) => (a.files > best.files ? a : best));
}

/** The question before a merge. What stays is the main artist of the picked one's group. */
function mergeQuestion(row: DecisionRow, picked: DecisionArtist): string {
  const main = row.artists.find((a) => a.id === picked.root_id);
  const stays = main
    ? `${described(main)} stays`
    : `The artist that ${described(picked)} is merged into stays`;
  return (
    `Merge the artists that share the name ${row.name}? ${stays}. The others leave the artist ` +
    "list, and their works and files show under it. Unmerge undoes it."
  );
}

function Artist({ artist }: { artist: DecisionArtist }) {
  return (
    <>
      <span className="font-medium text-gray-900">{artistNameText(artist)}</span>{" "}
      <span className="text-gray-500">{detailsOf(artist)}</span>
    </>
  );
}

function MusicBrainzLink({ artist }: { artist: DecisionArtist }) {
  if (artist.mbid === null) return null;
  return (
    <a
      href={`https://musicbrainz.org/artist/${artist.mbid}`}
      target="_blank"
      rel="noreferrer"
      className="shrink-0 text-xs text-indigo-600 hover:underline"
    >
      MusicBrainz
    </a>
  );
}

function Problem({ children }: { children: React.ReactNode }) {
  return (
    <p role="alert" className="mt-3 rounded-md bg-red-50 p-3 text-sm text-red-700">
      {children}
    </p>
  );
}

const ARTIST_LINE =
  "flex items-center justify-between gap-3 rounded-md border border-gray-100 bg-gray-50 px-3 py-2 text-sm";

function NameHeading({ row }: { row: DecisionRow }) {
  return (
    <p className="mb-2">
      <span className="font-semibold text-gray-900">{row.name}</span>{" "}
      <span className="text-sm text-gray-500">{plural(row.plays, "play")}</span>
    </p>
  );
}

function OpenName({ row }: { row: DecisionRow }) {
  const [pickedId, setPickedId] = useState<string | null>(null);
  const [failures, setFailures] = useState<string[]>([]);
  const [merging, setMerging] = useState(false);
  const merge = useMergeArtist();
  const keep = useKeepSeparate();
  const refresh = useRefreshArtistDecisions();

  const picked = row.artists.find((a) => a.id === pickedId) ?? mostFiles(row.artists);
  const busy = merging || keep.isPending;
  const canMerge = row.artists.length > 1;
  const rowId = row.id;

  // The route refuses an artist that is merged already, so each other group's main artist goes
  // into the picked one's. One at a time: one that fails leaves the others as they are (E10).
  const runMerge = async () => {
    if (!window.confirm(mergeQuestion(row, picked))) return;
    const roots = new Set(row.artists.map((a) => a.root_id));
    roots.delete(picked.root_id);
    setMerging(true);
    setFailures([]);
    const failed: string[] = [];
    for (const artistId of roots) {
      try {
        await merge.mutateAsync({ artistId, primaryId: picked.root_id });
      } catch (error) {
        failed.push(errorText(error as Error));
      }
    }
    if (failed.length > 0) await refresh(); // what was refused may have changed elsewhere
    setFailures(failed);
    setMerging(false);
  };

  return (
    <div role="group" aria-label={row.name} className="p-4">
      <NameHeading row={row} />
      <div className="mb-3 space-y-1.5">
        {row.artists.map((artist) => (
          <div key={artist.id} className={ARTIST_LINE}>
            {canMerge ? (
              <label className="flex min-w-0 flex-1 cursor-pointer items-center gap-2">
                <input
                  type="radio"
                  name={`main-${rowId ?? row.artists[0].id}`}
                  checked={artist.id === picked.id}
                  disabled={busy}
                  onChange={() => setPickedId(artist.id)}
                />
                <span>
                  <Artist artist={artist} />
                </span>
              </label>
            ) : (
              <span>
                <Artist artist={artist} />
              </span>
            )}
            <MusicBrainzLink artist={artist} />
          </div>
        ))}
      </div>
      <div className="flex items-center gap-2">
        {canMerge ? (
          <button type="button" disabled={busy} onClick={() => void runMerge()} className={PRIMARY}>
            Merge
          </button>
        ) : (
          <Link
            to={`/library/artists/${row.artists[0].id}`}
            className="text-sm text-indigo-600 hover:underline"
          >
            Find the artist to merge it into
          </Link>
        )}
        {rowId !== null && (
          <button
            type="button"
            disabled={busy}
            onClick={() => keep.mutate({ id: rowId, keep: true })}
            className={SECONDARY}
          >
            Keep separate
          </button>
        )}
      </div>
      {failures.length > 0 && <Problem>Could not merge: {failures.join(" ")}</Problem>}
      {keep.error && <Problem>Could not keep it separate: {errorText(keep.error)}</Problem>}
    </div>
  );
}

function KeptName({ row }: { row: DecisionRow }) {
  const undo = useKeepSeparate();
  const rowId = row.id;
  return (
    <div role="group" aria-label={row.name} className="p-4">
      <NameHeading row={row} />
      <div className="mb-3 space-y-1.5">
        {row.artists.map((artist) => (
          <div key={artist.id} className={ARTIST_LINE}>
            <span>
              <Artist artist={artist} />
            </span>
            <MusicBrainzLink artist={artist} />
          </div>
        ))}
      </div>
      {rowId !== null && (
        <button
          type="button"
          disabled={undo.isPending}
          onClick={() => undo.mutate({ id: rowId, keep: false })}
          className={SECONDARY}
        >
          Undo
        </button>
      )}
      {undo.error && <Problem>Could not undo it: {errorText(undo.error)}</Problem>}
    </div>
  );
}

export function ArtistDecisions() {
  const [tabId, setTabId] = useState<"open" | "kept">("open");
  const { data, isLoading, isError } = useArtistDecisions();
  const tab = TABS.find((t) => t.id === tabId) ?? TABS[0];
  const rows = data?.[tab.id] ?? [];
  const Name = tab.id === "open" ? OpenName : KeptName;

  return (
    <div>
      <PageHeader
        title="Shared artist names"
        description="Library names that two or more artists share. Merge them into the one picked, or keep them separate. To move a file to the other artist, change its tags."
      />
      <div role="tablist" aria-label="Shared artist names" className="mb-3 flex gap-1">
        {TABS.map(({ id, label }) => (
          <button
            key={id}
            type="button"
            role="tab"
            aria-selected={tab.id === id}
            onClick={() => setTabId(id)}
            className={cn(
              "rounded-md px-3 py-1 text-sm",
              tab.id === id
                ? "bg-gray-700 font-semibold text-white"
                : "text-gray-600 hover:bg-gray-100"
            )}
          >
            {label}
            {id === "open" && data && !isError && ` (${data.open.length.toLocaleString("en-US")})`}
          </button>
        ))}
      </div>
      {isLoading && (
        <div className="flex justify-center py-16">
          <Spinner className="h-8 w-8 text-indigo-500" />
        </div>
      )}
      {isError && <Problem>Failed to load the shared artist names. Please try again.</Problem>}
      {data && rows.length === 0 && <p className="text-sm text-gray-400">{tab.empty}</p>}
      {rows.length > 0 && (
        <div className="divide-y divide-gray-100 rounded-xl border border-gray-200 bg-white shadow-sm">
          {rows.map((row) => (
            <Name key={row.id ?? row.artists[0].id} row={row} />
          ))}
        </div>
      )}
    </div>
  );
}
