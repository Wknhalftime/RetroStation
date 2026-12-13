import { Link } from "react-router-dom";
import { ArrowLeft } from "lucide-react";
import { PageHeader } from "@/components/ui/PageHeader";
import { Spinner } from "@/components/ui/Spinner";
import {
  useMusicBrainzSource,
  useSetMusicBrainzSource,
  type MusicBrainzSourceChoice,
  type MusicBrainzSourceStatus,
} from "@/api/musicbrainzSource";

// ---------------------------------------------------------------------------
// AUD-R107: the MusicBrainz source. Lookups by MBID read the local copy first when Lance picks
// "Local MusicBrainz DB"; a copy that is down sends them to the API until it answers again, so
// the choice stays as saved. Searches by name always use the API.
// ---------------------------------------------------------------------------

const CHOICES: { value: MusicBrainzSourceChoice; label: string; hint: string }[] = [
  {
    value: "local_db",
    label: "Local MusicBrainz DB",
    hint: "Lookups read your local copy first; anything it lacks is asked of musicbrainz.org.",
  },
  {
    value: "api",
    label: "MusicBrainz API",
    hint: "Every lookup asks musicbrainz.org, paced at about one request a second.",
  },
];

function dataDate(iso: string | null): string {
  if (iso === null) return "";
  const when = new Date(iso);
  return Number.isNaN(when.getTime())
    ? ""
    : when.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
}

function StatusLine({ data }: { data: MusicBrainzSourceStatus }) {
  if (data.status === "not_configured") {
    return (
      <p role="status" className="text-sm text-gray-700">
        Not set up on this install: lookups use the MusicBrainz API. To use a local copy, set{" "}
        <span className="font-mono">MB_MIRROR_HOST</span>,{" "}
        <span className="font-mono">MB_MIRROR_USER</span> and{" "}
        <span className="font-mono">MB_MIRROR_PASSWORD</span> (the MB_MIRROR_* settings) in .env and
        restart.
      </p>
    );
  }
  if (data.status === "unavailable") {
    return (
      <p role="status" className="text-sm text-amber-700">
        Local copy not reachable: lookups use the MusicBrainz API until it answers again.
      </p>
    );
  }
  const date = dataDate(data.replicated_at);
  return (
    <p role="status" className="text-sm text-green-700">
      Local copy available{date ? `, data as of ${date}` : ""}.
    </p>
  );
}

function SourceChoice() {
  const { data, isLoading, isError, error } = useMusicBrainzSource();
  const save = useSetMusicBrainzSource();

  if (isError) {
    return (
      <p role="alert" className="rounded-md bg-red-50 p-3 text-sm text-red-700">
        {error instanceof Error ? error.message : "The MusicBrainz source could not be loaded."}
      </p>
    );
  }
  if (isLoading || !data) {
    return (
      <div className="flex justify-center py-6">
        <Spinner className="h-5 w-5 text-indigo-500" />
      </div>
    );
  }

  const chosen = save.isPending && save.variables ? save.variables : data.source;
  return (
    <div className="space-y-4">
      <fieldset className="space-y-3">
        <legend className="text-sm font-medium text-gray-900">MusicBrainz source</legend>
        {CHOICES.map((choice) => {
          const disabled = choice.value === "local_db" && !data.configured;
          return (
            <label
              key={choice.value}
              className={`flex items-start gap-3 ${disabled ? "opacity-50" : "cursor-pointer"}`}
            >
              <input
                type="radio"
                name="musicbrainz-source"
                value={choice.value}
                checked={chosen === choice.value}
                disabled={disabled || save.isPending}
                onChange={() => save.mutate(choice.value)}
                className="mt-1"
              />
              <span>
                <span className="block text-sm text-gray-900">{choice.label}</span>
                <span className="block text-xs text-gray-400">{choice.hint}</span>
              </span>
            </label>
          );
        })}
      </fieldset>
      <StatusLine data={data} />
      {save.isError && (
        <p role="alert" className="rounded-md bg-red-50 p-3 text-sm text-red-700">
          {save.error.message}
        </p>
      )}
    </div>
  );
}

export function MusicBrainzSource() {
  return (
    <div className="space-y-6">
      <div>
        <Link
          to="/settings"
          className="inline-flex items-center gap-1.5 text-sm text-gray-500 hover:text-gray-700"
        >
          <ArrowLeft className="h-4 w-4" />
          Settings
        </Link>
      </div>

      <PageHeader
        title="MusicBrainz source"
        description="Where lookups by MusicBrainz ID go first"
      />

      <section className="overflow-hidden rounded-xl border border-gray-200 bg-white p-4 shadow-sm">
        <SourceChoice />
      </section>
    </div>
  );
}
