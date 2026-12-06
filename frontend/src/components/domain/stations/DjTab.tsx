import { useState } from "react";
import { AlertCircle, Copy, Pencil, Plus, Radio, Trash2 } from "lucide-react";
import { Badge } from "@/components/ui/Badge";
import { Spinner } from "@/components/ui/Spinner";
import {
  refusalReason,
  useCreatePersonality,
  useDeletePersonality,
  usePutOnAir,
  useSetDjSwitch,
  useStationDj,
} from "@/api/dj";
import { PersonalityEditor } from "@/components/domain/stations/PersonalityEditor";
import type { PersonalitySummary } from "@/lib/schemas/dj";

// EXPERIMENTAL DJ (branch experiment/dj): the station's DJ on one tab. A switch for the DJ, who
// is on air, and the personalities to put on air, edit, copy or move to the trash.

const OFF_TEXT =
  "Off. No new breaks are prepared and none are played; songs and liners go on as usual.";

function lifeText(person: PersonalitySummary): string {
  if (!person.has_life) return "No life yet";
  const n = person.life_entries;
  return `Life: ${n} ${n === 1 ? "entry" : "entries"}`;
}

export function DjTab({ stationId }: { stationId: string }) {
  const { data, isLoading, isError } = useStationDj(stationId);
  const setSwitch = useSetDjSwitch(stationId);
  const putOnAir = usePutOnAir(stationId);
  const create = useCreatePersonality(stationId);
  const remove = useDeletePersonality(stationId);

  const [editing, setEditing] = useState<string | null>(null);
  const [starting, setStarting] = useState<{ copyFrom: string | null } | null>(null);
  const [name, setName] = useState("");
  const [notice, setNotice] = useState<string | null>(null);

  if (isLoading) return <Spinner />;
  if (isError || !data) {
    return (
      <p role="alert" className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">
        The DJ could not be read.
      </p>
    );
  }
  if (editing) {
    return (
      <PersonalityEditor stationId={stationId} slug={editing} onClose={() => setEditing(null)} />
    );
  }

  const onAirName = data.personalities.find((p) => p.slug === data.on_air)?.name ?? data.on_air;
  const canSwitch = data.enabled && data.has_profile && !setSwitch.isPending;
  const failed = (fallback: string) => ({
    onSuccess: () => setNotice(null),
    onError: (err: Error) => setNotice(refusalReason(err, fallback)),
  });

  const createPersonality = () => {
    if (!starting) return;
    create.mutate(
      { name, copyFrom: starting.copyFrom },
      {
        onSuccess: (slug) => {
          setNotice(null);
          setStarting(null);
          setName("");
          setEditing(slug);
        },
        onError: (err) => setNotice(refusalReason(err, "The personality could not be made.")),
      }
    );
  };

  const deletePersonality = (person: PersonalitySummary) => {
    if (!window.confirm(`Move ${person.name} to the trash?`)) return;
    remove.mutate(person.slug, failed("The personality could not be deleted."));
  };

  return (
    <div className="space-y-6">
      {notice && (
        <p
          role="alert"
          className="flex items-center gap-2 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700"
        >
          <AlertCircle className="h-4 w-4 shrink-0" />
          {notice}
        </p>
      )}

      {/* The switch */}
      <section className="flex items-center justify-between gap-4 rounded-xl border border-gray-200 bg-white p-5 shadow-sm">
        <div className="space-y-1">
          <h2 className="text-base font-semibold text-gray-900">DJ</h2>
          {!data.enabled ? (
            <p className="text-sm text-yellow-800">
              This server is not running a DJ. Set DJ_VOICE_TRACKS and DJ_PREP to true and restart
              it.
            </p>
          ) : !data.has_profile ? (
            <p className="text-sm text-gray-600">No DJ is set up for this station yet.</p>
          ) : data.on ? (
            <p className="text-sm text-gray-600">On air: {onAirName}</p>
          ) : (
            <p className="text-sm text-gray-600">{OFF_TEXT}</p>
          )}
          <p className="text-xs text-gray-500">
            Changes reach songs not yet prepared; breaks already saved stay as they were.
          </p>
        </div>
        <button
          type="button"
          role="switch"
          aria-checked={data.on}
          aria-label="DJ"
          disabled={!canSwitch}
          onClick={() => setSwitch.mutate(!data.on, failed("The DJ could not be switched."))}
          className="flex items-center gap-2 disabled:opacity-50"
        >
          <span
            className={`relative inline-flex h-6 w-11 items-center rounded-full transition-colors ${
              data.on ? "bg-green-500" : "bg-gray-300"
            }`}
          >
            <span
              className={`inline-block h-5 w-5 rounded-full bg-white shadow transition-transform ${
                data.on ? "translate-x-5" : "translate-x-0.5"
              }`}
            />
          </span>
          <span className="w-8 text-sm font-medium text-gray-700">{data.on ? "On" : "Off"}</span>
        </button>
      </section>

      {/* The list */}
      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-base font-semibold text-gray-900">Personalities</h2>
          <button
            type="button"
            onClick={() => setStarting({ copyFrom: null })}
            className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-3 py-2 text-sm font-medium text-white hover:bg-blue-700"
          >
            <Plus className="h-4 w-4" />
            New personality
          </button>
        </div>

        {starting && (
          <form
            className="flex flex-wrap items-end gap-3 rounded-xl border border-blue-200 bg-blue-50 p-4"
            onSubmit={(event) => {
              event.preventDefault();
              createPersonality();
            }}
          >
            <div className="space-y-1">
              <label
                htmlFor="new-personality-name"
                className="block text-sm font-medium text-gray-900"
              >
                Name
              </label>
              <input
                id="new-personality-name"
                type="text"
                value={name}
                onChange={(event) => setName(event.target.value)}
                className="rounded-lg border border-gray-300 px-3 py-2 text-sm"
              />
            </div>
            <p className="pb-2 text-sm text-gray-600">
              {starting.copyFrom
                ? `A copy of ${data.personalities.find((p) => p.slug === starting.copyFrom)?.name}, life and all.`
                : "Starts as a name and nothing else."}
            </p>
            <button
              type="submit"
              disabled={!name.trim() || create.isPending}
              className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-50"
            >
              Create
            </button>
            <button
              type="button"
              onClick={() => setStarting(null)}
              className="rounded-lg px-3 py-2 text-sm text-gray-600 hover:bg-white"
            >
              Cancel
            </button>
          </form>
        )}

        {data.personalities.length === 0 && (
          <p className="text-sm text-gray-500">No personalities yet.</p>
        )}
        <div className="grid gap-4 lg:grid-cols-2">
          {data.personalities.map((person) => (
            <article
              key={person.slug}
              aria-label={person.name}
              className="flex flex-col gap-3 rounded-xl border border-gray-200 bg-white p-5 shadow-sm"
            >
              <div className="flex items-center gap-2">
                <h3 className="text-base font-semibold text-gray-900">{person.name}</h3>
                {person.on_air && <Badge variant="success">On air</Badge>}
              </div>
              {person.worldview && <p className="text-sm text-gray-700">{person.worldview}</p>}
              {person.loves.length > 0 && (
                <div className="flex flex-wrap gap-1.5">
                  {person.loves.map((love) => (
                    <Badge key={love}>{love}</Badge>
                  ))}
                </div>
              )}
              <div className="space-y-0.5 text-xs text-gray-500">
                {person.cannot_stand && <p>Can&apos;t stand: {person.cannot_stand}</p>}
                <p>{lifeText(person)}</p>
              </div>
              <div className="mt-auto flex flex-wrap gap-2 pt-1">
                {!person.on_air && data.has_profile && (
                  <button
                    type="button"
                    onClick={() =>
                      putOnAir.mutate(person.slug, failed("The personality could not go on air."))
                    }
                    className="inline-flex items-center gap-1.5 rounded-lg border border-gray-300 px-3 py-1.5 text-sm text-gray-700 hover:bg-gray-50"
                  >
                    <Radio className="h-4 w-4" />
                    Put on air
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => setEditing(person.slug)}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-gray-300 px-3 py-1.5 text-sm text-gray-700 hover:bg-gray-50"
                >
                  <Pencil className="h-4 w-4" />
                  Edit
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setName("");
                    setStarting({ copyFrom: person.slug });
                  }}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-gray-300 px-3 py-1.5 text-sm text-gray-700 hover:bg-gray-50"
                >
                  <Copy className="h-4 w-4" />
                  Duplicate
                </button>
                <button
                  type="button"
                  disabled={person.on_air}
                  title={person.on_air ? "Put someone else on air first" : undefined}
                  onClick={() => deletePersonality(person)}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-red-200 px-3 py-1.5 text-sm text-red-700 hover:bg-red-50 disabled:opacity-40"
                >
                  <Trash2 className="h-4 w-4" />
                  Delete
                </button>
              </div>
            </article>
          ))}
        </div>
      </section>
    </div>
  );
}
