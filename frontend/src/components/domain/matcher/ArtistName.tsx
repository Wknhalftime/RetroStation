import type { ArtistRef } from "@/lib/schemas/matcher";

// A stub's own name is its MBID, which is never shown as a name (phase 5 S1, AUD-R127).
const NO_NAME_YET = "Name not fetched yet";

/** The artist's name as plain text, where a link can't go. */
export function artistNameText(artist: Pick<ArtistRef, "name">): string {
  return artist.name ?? NO_NAME_YET;
}

/** The artist's name, or while it has none, a link to the artist on MusicBrainz. */
export function ArtistName({ artist }: { artist: Pick<ArtistRef, "name" | "mbid"> }) {
  if (artist.name !== null || artist.mbid === null) return <>{artistNameText(artist)}</>;
  return (
    <>
      {NO_NAME_YET}{" "}
      <a
        href={`https://musicbrainz.org/artist/${artist.mbid}`}
        target="_blank"
        rel="noreferrer"
        className="font-normal text-indigo-600 hover:underline"
      >
        MusicBrainz
      </a>
    </>
  );
}
