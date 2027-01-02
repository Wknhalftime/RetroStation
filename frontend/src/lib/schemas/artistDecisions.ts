import { z } from "zod";

// Shared artist names (artist model phase 5 PR 4, AUD-R134, AUD-R135).

// `name` is null while the artist has none of its own. `root_id` is the main artist of its merge
// group, itself when it is in none; `root_name` is that artist's name when it is another one, null
// while it has none. That artist may not be on the row.
export const DecisionArtistSchema = z.object({
  id: z.string(),
  name: z.string().nullable(),
  disambiguation: z.string().nullable(),
  mbid: z.string().nullable(),
  files: z.number(),
  root_id: z.string(),
  root_name: z.string().nullable().default(null),
});

export type DecisionArtist = z.infer<typeof DecisionArtistSchema>;

// A linker duplicate has no id: it can only be merged. It comes first of its artists.
export const DecisionRowSchema = z.object({
  id: z.string().nullable(),
  name: z.string(),
  reason: z.string(),
  plays: z.number(),
  artists: z.array(DecisionArtistSchema),
});

export type DecisionRow = z.infer<typeof DecisionRowSchema>;

export const ArtistDecisionsSchema = z.object({
  open: z.array(DecisionRowSchema),
  kept: z.array(DecisionRowSchema),
});

export type ArtistDecisions = z.infer<typeof ArtistDecisionsSchema>;

// `total` is the names to decide, `kept` those kept separate.
export const ArtistDecisionsCountSchema = z.object({
  total: z.number(),
  kept: z.number().default(0),
});

export type ArtistDecisionsCount = z.infer<typeof ArtistDecisionsCountSchema>;
