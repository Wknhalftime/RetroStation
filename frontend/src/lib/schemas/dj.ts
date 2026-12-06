import { z } from "zod";

// ---------------------------------------------------------------------------
// EXPERIMENTAL DJ (branch experiment/dj): GET /api/v1/stations/{station_id}/dj
// ---------------------------------------------------------------------------

export const PersonalitySummarySchema = z.object({
  slug: z.string(),
  name: z.string(),
  worldview: z.string(),
  loves: z.array(z.string()),
  cannot_stand: z.string(),
  has_life: z.boolean(),
  life_entries: z.number().int(),
  on_air: z.boolean(),
});

export type PersonalitySummary = z.infer<typeof PersonalitySummarySchema>;

export const StationDjSchema = z.object({
  enabled: z.boolean(),
  has_profile: z.boolean(),
  on: z.boolean(),
  on_air: z.string().nullable(),
  personalities: z.array(PersonalitySummarySchema),
});

export type StationDj = z.infer<typeof StationDjSchema>;

// ---------------------------------------------------------------------------
// GET /api/v1/dj/personalities/{slug}
// ---------------------------------------------------------------------------

export const TEXT_FIELDS = ["name", "worldview", "cannot_stand", "own_life"] as const;
export const LIST_FIELDS = [
  "values",
  "being_himself",
  "reading",
  "communicating",
  "words",
  "never_says",
  "loves",
  "never",
  "details",
  "tics",
] as const;

export type TextField = (typeof TEXT_FIELDS)[number];
export type ListField = (typeof LIST_FIELDS)[number];

export const PersonalitySchema = z.object({
  slug: z.string(),
  on_air: z.boolean(),
  life: z.string(),
  name: z.string(),
  worldview: z.string(),
  values: z.array(z.string()),
  being_himself: z.array(z.string()),
  reading: z.array(z.string()),
  communicating: z.array(z.string()),
  words: z.array(z.string()),
  never_says: z.array(z.string()),
  loves: z.array(z.string()),
  cannot_stand: z.string(),
  own_life: z.string(),
  never: z.array(z.string()),
  details: z.array(z.string()),
  tics: z.array(z.string()),
});

export type Personality = z.infer<typeof PersonalitySchema>;

/** The fields a save may send: only the ones changed. */
export type PersonalityChanges = Partial<Record<TextField, string> & Record<ListField, string[]>>;

// ---------------------------------------------------------------------------
// POST /api/v1/dj/personalities
// ---------------------------------------------------------------------------

export const NewPersonalitySchema = z.object({ slug: z.string() });
