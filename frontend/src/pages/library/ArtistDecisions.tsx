import { useState } from "react";
import { Link } from "react-router-dom";
import {
  useArtistDecisions,
  useKeepSeparate,
  useReadArtistDecisions,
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

// A linker duplicate is the first artist of its row, and only it can be merged: the others hold its
// name, and may be different acts.
const isDuplicate = (row: DecisionRow) => row.reason === "duplicate";
const mayStay = (row: DecisionRow) => (isDuplicate(row) ? row.artists.slice(1) : row.artists);

const onRow = (row: DecisionRow, id: string) => row.artists.find((a) => a.id === id);

/** The name of the main artist of the artist's merge group, its own when it isn't merged. */
const mainName = (row: DecisionRow, artist: DecisionArtist) =>
  (onRow(row, artist.root_id) ?? { name: artist.root_name }).name;

// A group whose main artist has no name leaves the artist list until MusicBrainz names it.
const canStay = (row: DecisionRow, artist: DecisionArtist) => mainName(row, artist) !== null;

/** The artist picked, else the one with the most files of those that can stay. */
function pickedOf(row: DecisionRow, pickedId: string | null): DecisionArtist | null {
  const able = mayStay(row).filter((a) => canStay(row, a));
  const most = able.reduce<DecisionArtist | null>(
    (best, a) => (best === null || a.files > best.files ? a : best),
    null
  );
  return able.find((a) => a.id === pickedId) ?? most;
}

interface MergePlan {
  /** The main artist that stays. */
  primaryId: string;
  /** The main artist of each other group: the merge route refuses an artist merged already. */
  moving: string[];
  question: string;
}

/** What Merge would do, and the question that says so. */
function planOf(row: DecisionRow, picked: DecisionArtist): MergePlan {
  const roots = isDuplicate(row)
    ? [row.artists[0].root_id]
    : [...new Set(row.artists.map((a) => a.root_id))];
  const moving = roots.filter((id) => id !== picked.root_id);

  const leaving = moving.map((id) => `- ${groupText(row, id)}`).join("\n");
  const [ask, rest] = isDuplicate(row)
    ? [`Merge the duplicate ${row.name}?`, "No other artist changes."]
    : [
        `Merge the artists that share the name ${row.name}?`,
        "Any artist already merged into one of these moves with it.",
      ];
  const leave =
    moving.length === 1
      ? "This one leaves the artist list, and its works and files show under it:"
      : "These leave the artist list, and their works and files show under it:";
  const question =
    `${ask}\n\n${groupText(row, picked.root_id)} stays. ${leave}\n${leaving}\n\n` +
    `${rest} Unmerge undoes it.`;
  return { primaryId: picked.root_id, moving, question };
}

/** A merge group by its main artist, and the artists of the row that are merged into it. */
function groupText(row: DecisionRow, rootId: string): string {
  const main = onRow(row, rootId);
  const members = row.artists.filter((a) => a.root_id === rootId && a.id !== rootId);
  const name = main ? described(main) : artistNameText({ name: members[0].root_name });
  return members.length > 0 ? `${name} with ${members.map(described).join(" and ")}` : name;
}

/** Who is on the row and each one's main artist: what a merge rests on, whatever their files. */
const membersOf = (row: DecisionRow) =>
  row.artists
    .map((a) => `${a.id} ${a.root_id}`)
    .sort()
    .join();

/** The same name in a list read later; a duplicate has no id but its artist's. */
const sameName = (row: DecisionRow) => (other: DecisionRow) =>
  other.id === row.id && (row.id !== null || other.artists[0].id === row.artists[0].id);

function Artist({ artist, row }: { artist: DecisionArtist; row: DecisionRow }) {
  return (
    <>
      <span className="font-medium text-gray-900">{artistNameText(artist)}</span>{" "}
      <span className="text-gray-500">
        {detailsOf(artist)}
        {artist.root_id !== artist.id &&
          ` · merged into ${mainName(row, artist) ?? "an artist with no name yet"}`}
      </span>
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

function OpenName({ row, onGone }: { row: DecisionRow; onGone: (name: string) => void }) {
  const [pickedId, setPickedId] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [merging, setMerging] = useState(false);
  const merge = useMergeArtist();
  const keep = useKeepSeparate();
  const readList = useReadArtistDecisions();
  const refresh = useRefreshArtistDecisions();

  const picked = pickedOf(row, pickedId);
  const busy = merging || keep.isPending;
  const alone = row.artists.length === 1;
  const rowId = row.id;

  /** Whether what was confirmed still holds; the page shows the list read here. */
  const stillHolds = async (): Promise<boolean> => {
    let now: DecisionRow | undefined;
    try {
      now = (await readList()).open.find(sameName(row));
    } catch (error) {
      setProblem(
        `Could not check the list again: ${errorText(error as Error)} Nothing was merged.`
      );
      return false;
    }
    if (now === undefined) {
      onGone(row.name);
      return false;
    }
    if (membersOf(now) === membersOf(row)) return true;
    setProblem("This name changed since the list was loaded. Nothing was merged: check it again.");
    return false;
  };

  // One at a time: one that fails leaves the others as they are (E10).
  const send = async ({ moving, primaryId }: MergePlan) => {
    const failed: string[] = [];
    for (const artistId of moving) {
      try {
        await merge.mutateAsync({ artistId, primaryId });
      } catch (error) {
        failed.push(errorText(error as Error));
      }
    }
    if (failed.length === 0) return;
    await refresh(); // what was refused may have changed elsewhere
    setProblem(`Could not merge: ${failed.join(" ")}`);
  };

  const runMerge = async (pickedArtist: DecisionArtist) => {
    const plan = planOf(row, pickedArtist);
    if (!window.confirm(plan.question)) return;
    setMerging(true);
    setProblem(null);
    if (await stillHolds()) await send(plan);
    setMerging(false);
  };

  return (
    <div role="group" aria-label={row.name} className="p-4">
      <NameHeading row={row} />
      <div className="mb-3 space-y-1.5">
        {row.artists.map((artist) => (
          <div key={artist.id} className={ARTIST_LINE}>
            {mayStay(row).includes(artist) && !alone ? (
              <label className="flex min-w-0 flex-1 cursor-pointer items-center gap-2">
                <input
                  type="radio"
                  name={`main-${rowId ?? row.artists[0].id}`}
                  checked={artist.id === picked?.id}
                  disabled={busy || !canStay(row, artist)}
                  onChange={() => setPickedId(artist.id)}
                />
                <span>
                  <Artist artist={artist} row={row} />
                  {!canStay(row, artist) && (
                    <span className="block text-xs text-gray-500">
                      Can't be the one that stays until MusicBrainz names it.
                    </span>
                  )}
                </span>
              </label>
            ) : (
              <span>
                <Artist artist={artist} row={row} />
                {!alone && <span className="text-gray-500"> · the duplicate</span>}
              </span>
            )}
            <MusicBrainzLink artist={artist} />
          </div>
        ))}
      </div>
      <div className="flex items-center gap-2">
        {alone ? (
          <Link
            to={`/library/artists/${row.artists[0].id}`}
            className="text-sm text-indigo-600 hover:underline"
          >
            Find the artist to merge it into
          </Link>
        ) : (
          <button
            type="button"
            disabled={busy || picked === null}
            onClick={() => picked && void runMerge(picked)}
            className={PRIMARY}
          >
            Merge
          </button>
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
      {problem && <Problem>{problem}</Problem>}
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
              <Artist artist={artist} row={row} />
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
  const [gone, setGone] = useState<string | null>(null);
  const { data, isLoading, isError } = useArtistDecisions();
  const tab = TABS.find((t) => t.id === tabId) ?? TABS[0];
  const rows = data?.[tab.id] ?? [];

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
            onClick={() => {
              setTabId(id);
              setGone(null);
            }}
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
      {gone !== null && (
        <Problem>
          {gone} has already been decided: it was merged or kept separate elsewhere. Nothing was
          merged here.
        </Problem>
      )}
      {isError && <Problem>Failed to load the shared artist names. Please try again.</Problem>}
      {data && rows.length === 0 && <p className="text-sm text-gray-400">{tab.empty}</p>}
      {rows.length > 0 && (
        <div className="divide-y divide-gray-100 rounded-xl border border-gray-200 bg-white shadow-sm">
          {rows.map((row) => {
            const key = row.id ?? row.artists[0].id;
            return tab.id === "open" ? (
              <OpenName key={key} row={row} onGone={setGone} />
            ) : (
              <KeptName key={key} row={row} />
            );
          })}
        </div>
      )}
    </div>
  );
}
