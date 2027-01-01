import { useEffect, type ReactNode } from "react";
import { Search } from "lucide-react";
import { Spinner } from "@/components/ui/Spinner";
import { GROUPS_PER_PAGE, NAMES_PER_PAGE, useArtistGroups, useUnlinkedNames } from "@/api/matcher";
import type { ArtistRef, ListedName } from "@/lib/schemas/matcher";
import { useDebounce } from "@/lib/useDebounce";
import { cn } from "@/lib/utils";
import { ArtistName, artistNameText } from "./ArtistName";

/** What the view shows; the page keeps it, so it is the same after a look at another tab. */
export interface NamesView {
  search: string;
  groupPage: number;
  namePage: number;
}

export const FIRST_NAMES_VIEW: NamesView = { search: "", groupPage: 1, namePage: 1 };

/** A picked row: a name under two artists is two rows, so the group is part of it. ``groupId``
 * is null under "Not linked yet". */
export interface PickedName {
  groupId: string | null;
  id: string;
}

interface NamesByArtistProps {
  view: NamesView;
  onViewChange: (view: NamesView) => void;
  picked: PickedName | null;
  onPick: (picked: PickedName) => void;
  /** Names just listed as not an artist, hidden while their Undo runs (phase 1c S9). */
  hidden: ReadonlySet<string>;
}

/** The "By artist" list (phase 5 PR 1, S1): every linked name under each of its artists, then
 * the names not linked yet, each list with its own pages. */
export function NamesByArtist({ view, onViewChange, picked, onPick, hidden }: NamesByArtistProps) {
  const search = useDebounce(view.search, 300).trim();
  const groups = useArtistGroups(search, view.groupPage);
  const unlinked = useUnlinkedNames(search, view.namePage);

  const shownGroups = (groups.data?.groups ?? [])
    .map((group) => ({ ...group, names: group.names.filter((name) => !hidden.has(name.id)) }))
    .filter((group) => group.names.length > 0);
  const shownNames = (unlinked.data?.names ?? []).filter((name) => !hidden.has(name.id));

  // The picked name's rows on screen. A decision can move it, such as from "Not linked yet" to
  // its new performer's group: then the first row it has now is the picked one.
  const pickedRows = [
    ...shownGroups.flatMap(({ artist_id, names }) =>
      names.map(({ id }) => ({ groupId: artist_id, id }))
    ),
    ...shownNames.map(({ id }) => ({ groupId: null, id })),
  ].filter(({ id }) => id === picked?.id);
  const pickedRow = pickedRows.find(({ groupId }) => groupId === picked?.groupId) ?? pickedRows[0];

  function row(groupId: string | null, name: ListedName, others: ArtistRef[] = []) {
    return (
      <NameRow
        key={name.id}
        name={name}
        others={others}
        isPicked={pickedRow?.groupId === groupId && pickedRow.id === name.id}
        onPick={() => onPick({ groupId, id: name.id })}
      />
    );
  }

  return (
    <aside className="flex w-96 shrink-0 flex-col overflow-hidden rounded-lg border border-gray-200 bg-white">
      <div className="relative border-b border-gray-100 px-4 py-2">
        <Search className="pointer-events-none absolute left-6 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-gray-400" />
        <input
          type="search"
          aria-label="Search names and artists"
          value={view.search}
          onChange={(e) => onViewChange({ ...FIRST_NAMES_VIEW, search: e.target.value })}
          placeholder="Search names and artists…"
          maxLength={200}
          className="w-full rounded-md border border-gray-200 bg-white py-1.5 pl-7 pr-2 text-sm text-gray-900 placeholder-gray-400 focus:border-blue-500 focus:outline-none focus:ring-1 focus:ring-blue-500"
        />
      </div>
      <div className="flex-1 overflow-y-auto">
        {groups.isLoading && <Loading />}
        {groups.isError && <Note error>Failed to load the artists.</Note>}
        {groups.data?.groups.length === 0 && (
          <Note>
            {search
              ? "No linked names match this search."
              : "No names are linked to an artist yet."}
          </Note>
        )}
        {shownGroups.map((group) => (
          <section key={group.artist_id} role="group" aria-label={artistNameText(group)}>
            <div className={HEADING}>
              <ArtistName artist={group} />
              {group.disambiguation && (
                <span className="ml-1.5 text-xs font-normal text-gray-500">
                  {group.disambiguation}
                </span>
              )}
            </div>
            {group.names.map((name) => row(group.artist_id, name, name.other_artists))}
          </section>
        ))}
        {groups.data && (
          <Pages
            label="Artist pages"
            page={view.groupPage}
            pages={Math.ceil(groups.data.group_total / GROUPS_PER_PAGE)}
            settled={!groups.isPlaceholderData}
            onPage={(groupPage) => onViewChange({ ...view, groupPage })}
          />
        )}

        <section role="group" aria-label="Not linked yet">
          <div className={HEADING}>Not linked yet</div>
          {unlinked.isLoading && <Loading />}
          {unlinked.isError && <Note error>Failed to load the names not linked yet.</Note>}
          {unlinked.data?.names.length === 0 && (
            <Note>{search ? "No unlinked names match this search." : "Every name is linked."}</Note>
          )}
          {shownNames.map((name) => row(null, name))}
        </section>
        {unlinked.data && (
          <Pages
            label="Not linked yet pages"
            page={view.namePage}
            pages={Math.ceil(unlinked.data.total / NAMES_PER_PAGE)}
            settled={!unlinked.isPlaceholderData}
            onPage={(namePage) => onViewChange({ ...view, namePage })}
          />
        )}
      </div>
    </aside>
  );
}

const HEADING = "border-b border-gray-200 bg-gray-50 px-4 py-2 text-sm font-semibold text-gray-800";

interface NameRowProps {
  name: ListedName;
  others: ArtistRef[];
  isPicked: boolean;
  onPick: () => void;
}

function NameRow({ name, others, isPicked, onPick }: NameRowProps) {
  const plays = `${name.plays.toLocaleString("en-US")} ${name.plays === 1 ? "play" : "plays"}`;
  return (
    <button
      type="button"
      onClick={onPick}
      aria-current={isPicked ? "true" : undefined}
      className={cn(
        "flex w-full items-center justify-between gap-2 border-b border-gray-100 py-2 pl-7 pr-4 text-left hover:bg-gray-50",
        isPicked && "bg-blue-50"
      )}
    >
      <span className="min-w-0">
        <span className="block truncate text-sm font-medium text-gray-800">
          {name.original_name}
        </span>{" "}
        {others.length > 0 && (
          <span className="block truncate text-xs text-gray-500">
            {others.map((other) => `+ ${artistNameText(other)}`).join(" ")}
          </span>
        )}
      </span>{" "}
      <span className="shrink-0 text-xs text-gray-500">{plays}</span>
    </button>
  );
}

function Loading() {
  return (
    <div className="flex justify-center py-6">
      <Spinner className="h-5 w-5 text-gray-400" />
    </div>
  );
}

function Note({ error = false, children }: { error?: boolean; children: ReactNode }) {
  return (
    <p className={cn("px-4 py-6 text-center text-xs", error ? "text-red-500" : "text-gray-400")}>
      {children}
    </p>
  );
}

interface PagesProps {
  label: string;
  page: number;
  pages: number;
  /** The count is this page's own, not the last page's still shown while this one loads. */
  settled: boolean;
  onPage: (page: number) => void;
}

function Pages({ label, page, pages, settled, onPage }: PagesProps) {
  const last = Math.max(1, pages);
  // A list that shrank (a name linked, or taken out) can leave the view past its last page.
  useEffect(() => {
    if (settled && page > last) onPage(last);
  });
  return (
    <nav
      aria-label={label}
      className="flex items-center justify-between border-b border-gray-200 px-4 py-2 text-xs"
    >
      <button
        type="button"
        onClick={() => onPage(page - 1)}
        disabled={page === 1}
        className="text-gray-500 disabled:opacity-40"
      >
        ← Prev
      </button>
      <span className="text-gray-400">
        Page {page} of {last}
      </span>
      <button
        type="button"
        onClick={() => onPage(page + 1)}
        disabled={page >= last}
        className="text-gray-500 disabled:opacity-40"
      >
        Next →
      </button>
    </nav>
  );
}
