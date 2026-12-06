import { useState } from "react";
import { ArrowLeft } from "lucide-react";
import { Spinner } from "@/components/ui/Spinner";
import {
  refusalReason,
  refusedField,
  usePersonality,
  useSaveLife,
  useSavePersonality,
} from "@/api/dj";
import {
  LIST_FIELDS,
  TEXT_FIELDS,
  type ListField,
  type Personality,
  type PersonalityChanges,
  type TextField,
} from "@/lib/schemas/dj";

// EXPERIMENTAL DJ (branch experiment/dj): one personality's fields and life, edited in place.
// The hints are the ones in experiments/dj/personas/README.md.

type FieldMeta<N extends string> = { name: N; label: string; hint: string; rows?: number };

const TEXT_META: FieldMeta<TextField>[] = [
  {
    name: "name",
    label: "Name",
    hint: "What he is called. The one field every personality needs.",
  },
  { name: "worldview", label: "Worldview", hint: "The one idea the rest hangs on.", rows: 3 },
  {
    name: "cannot_stand",
    label: "Can't stand",
    hint: "What he cannot stand, the same every day.",
  },
  {
    name: "own_life",
    label: "Own life",
    hint: "One small detail for rare use, for a DJ with no life file.",
    rows: 2,
  },
];

const LIST_META: FieldMeta<ListField>[] = [
  {
    name: "values",
    label: "Values",
    hint: "Which of two things wins, so he lands on the same side.",
  },
  { name: "being_himself", label: "Being himself", hint: "How he treats people; his faults." },
  {
    name: "reading",
    label: "Reading",
    hint: "What he looks for in a song, a bit of news, or something heavy.",
  },
  {
    name: "communicating",
    label: "Communicating",
    hint: "How he sounds and how he says what he thinks.",
  },
  { name: "words", label: "Words", hint: "How he picks his words." },
  {
    name: "never_says",
    label: "Never says",
    hint: "Words that are not him. A break using one is sent back once.",
  },
  { name: "loves", label: "Loves", hint: "The sides he takes, the same every day." },
  { name: "never", label: "Never", hint: "Lines he does not cross." },
  {
    name: "details",
    label: "Details",
    hint: "Words for details; each rests a few breaks after it is used.",
  },
  { name: "tics", label: "Tics", hint: "Favourite words, rested the same way." },
];

const LIFE_HELP =
  "Born: YYYY-MM-DD, then a line for each stretch (- 2001-07-29 to 2014-12-31 [Dutch]: a friend) " +
  "or day (- 2002-09-14 big: Met Kris). Only what is dated before the day on air is ever told. " +
  "Leave it empty for no life.";

type Draft = Record<TextField | ListField, string>;

/** The items of a list field as typed: a line each, trimmed, without blanks or repeats. */
function itemsOf(text: string): string[] {
  return [
    ...new Set(
      text
        .split("\n")
        .map((line) => line.trim())
        .filter(Boolean)
    ),
  ];
}

function draftOf(person: Personality): Draft {
  const draft = {} as Draft;
  for (const field of TEXT_FIELDS) draft[field] = person[field];
  for (const field of LIST_FIELDS) draft[field] = person[field].join("\n");
  return draft;
}

function changesFrom(person: Personality, draft: Draft): PersonalityChanges {
  const changes: PersonalityChanges = {};
  for (const field of TEXT_FIELDS) {
    const typed =
      field === "name" ? draft[field].split(/\s+/).filter(Boolean).join(" ") : draft[field].trim();
    if (typed !== person[field]) changes[field] = typed;
  }
  for (const field of LIST_FIELDS) {
    const typed = itemsOf(draft[field]);
    if (JSON.stringify(typed) !== JSON.stringify(person[field])) changes[field] = typed;
  }
  return changes;
}

function Field({
  id,
  label,
  hint,
  error,
  children,
}: {
  id: string;
  label: string;
  hint: string;
  error?: string;
  children: React.ReactNode;
}) {
  return (
    <div className="space-y-1">
      <label htmlFor={id} className="block text-sm font-medium text-gray-900">
        {label}
      </label>
      {children}
      {error ? (
        <p id={`${id}-error`} className="text-xs text-red-600">
          {error}
        </p>
      ) : (
        <p id={`${id}-hint`} className="text-xs text-gray-500">
          {hint}
        </p>
      )}
    </div>
  );
}

const CONTROL =
  "w-full rounded-lg border border-gray-300 px-3 py-2 text-sm text-gray-900 focus:border-blue-500 focus:outline-none focus:ring-1 focus:ring-blue-500";

function TraitsForm({ stationId, person }: { stationId: string; person: Personality }) {
  const save = useSavePersonality(stationId, person.slug);
  const [draft, setDraft] = useState<Draft>(() => draftOf(person));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [failure, setFailure] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const changes = changesFrom(person, draft);
  const nothingChanged = Object.keys(changes).length === 0;

  const edit = (field: TextField | ListField, value: string) => {
    setDraft((current) => ({ ...current, [field]: value }));
    setErrors(({ [field]: _refused, ...rest }) => rest);
    setSaved(false);
  };

  const submit = () => {
    setErrors({});
    setFailure(null);
    save.mutate(changes, {
      onSuccess: () => setSaved(true),
      onError: (err) => {
        const field = refusedField(err);
        const reason = refusalReason(err, "The personality could not be saved.");
        if (field) setErrors({ [field]: reason });
        else setFailure(reason);
      },
    });
  };

  return (
    <form
      className="space-y-4"
      onSubmit={(event) => {
        event.preventDefault();
        submit();
      }}
    >
      {failure && (
        <p role="alert" className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">
          {failure}
        </p>
      )}
      {TEXT_META.map(({ name, label, hint, rows }) => (
        <Field key={name} id={name} label={label} hint={hint} error={errors[name]}>
          {rows ? (
            <textarea
              id={name}
              rows={rows}
              className={CONTROL}
              value={draft[name]}
              aria-describedby={errors[name] ? `${name}-error` : `${name}-hint`}
              onChange={(event) => edit(name, event.target.value)}
            />
          ) : (
            <input
              id={name}
              type="text"
              className={CONTROL}
              value={draft[name]}
              aria-describedby={errors[name] ? `${name}-error` : `${name}-hint`}
              onChange={(event) => edit(name, event.target.value)}
            />
          )}
        </Field>
      ))}
      {LIST_META.map(({ name, label, hint }) => (
        <Field
          key={name}
          id={name}
          label={label}
          hint={`${hint} One to a line.`}
          error={errors[name]}
        >
          <textarea
            id={name}
            rows={Math.max(2, itemsOf(draft[name]).length + 1)}
            className={CONTROL}
            value={draft[name]}
            aria-describedby={errors[name] ? `${name}-error` : `${name}-hint`}
            onChange={(event) => edit(name, event.target.value)}
          />
        </Field>
      ))}
      <div className="sticky bottom-0 flex items-center gap-3 border-t border-gray-100 bg-white py-3">
        <button
          type="submit"
          disabled={nothingChanged || save.isPending}
          className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-50"
        >
          Save
        </button>
        {saved && nothingChanged && <span className="text-sm text-green-700">Saved</span>}
        <span className="text-xs text-gray-500">
          Reaches songs not yet prepared; breaks already saved stay as they were.
        </span>
      </div>
    </form>
  );
}

function LifeForm({ stationId, person }: { stationId: string; person: Personality }) {
  const save = useSaveLife(stationId, person.slug);
  const [text, setText] = useState(person.life);
  const [failure, setFailure] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  const submit = () => {
    setFailure(null);
    save.mutate(text, {
      onSuccess: () => setSaved(true),
      onError: (err) => setFailure(refusalReason(err, "The life could not be saved.")),
    });
  };

  return (
    <div className="space-y-3">
      {failure && (
        <p role="alert" className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">
          {failure}
        </p>
      )}
      <Field id="life" label="Life" hint={LIFE_HELP}>
        <textarea
          id="life"
          rows={18}
          spellCheck={false}
          className={`${CONTROL} font-mono`}
          value={text}
          aria-describedby="life-hint"
          onChange={(event) => {
            setText(event.target.value);
            setSaved(false);
          }}
        />
      </Field>
      <div className="flex items-center gap-3">
        <button
          type="button"
          disabled={text === person.life || save.isPending}
          onClick={submit}
          className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-50"
        >
          Save life
        </button>
        {saved && text === person.life && <span className="text-sm text-green-700">Saved</span>}
      </div>
    </div>
  );
}

export function PersonalityEditor({
  stationId,
  slug,
  onClose,
}: {
  stationId: string;
  slug: string;
  onClose: () => void;
}) {
  const { data, isLoading, isError } = usePersonality(slug);
  const [tab, setTab] = useState<"traits" | "life">("traits");
  const tabClass = (name: "traits" | "life") =>
    `border-b-2 px-4 py-2 text-sm font-medium ${
      tab === name
        ? "border-blue-600 text-blue-700"
        : "border-transparent text-gray-500 hover:text-gray-700"
    }`;

  return (
    <div className="space-y-4">
      <button
        type="button"
        onClick={onClose}
        className="inline-flex items-center gap-1 text-sm text-gray-600 hover:text-gray-900"
      >
        <ArrowLeft className="h-4 w-4" />
        Back to the list
      </button>
      {isLoading && <Spinner />}
      {isError && (
        <p role="alert" className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">
          This personality could not be read.
        </p>
      )}
      {data && (
        <div className="max-w-3xl rounded-xl border border-gray-200 bg-white p-6 shadow-sm">
          <h2 className="mb-4 text-lg font-semibold text-gray-900">Edit {data.name}</h2>
          <div className="mb-4 flex border-b border-gray-200">
            <button type="button" className={tabClass("traits")} onClick={() => setTab("traits")}>
              Traits
            </button>
            <button type="button" className={tabClass("life")} onClick={() => setTab("life")}>
              Life
            </button>
          </div>
          {/* Both stay mounted, so what is typed on one tab survives a look at the other. */}
          <div hidden={tab !== "traits"}>
            <TraitsForm key={data.slug} stationId={stationId} person={data} />
          </div>
          <div hidden={tab !== "life"}>
            <LifeForm key={data.slug} stationId={stationId} person={data} />
          </div>
        </div>
      )}
    </div>
  );
}
