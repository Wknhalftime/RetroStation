// The API's base address (phase 4.2 PR 2, the staging port): VITE_API_BASE when it is set, else
// the dev API on 8010. Staging runs its frontend on 5174 with VITE_API_BASE at its API on 8020.
// Read once here; client.ts re-exports API_BASE, and the task poll and the socket use it too.

const DEV_API = "http://127.0.0.1:8010";
const TOKEN = "dev-token";

export function apiBase(env: Record<string, string | undefined>): string {
  const given = env.VITE_API_BASE?.trim();
  return (given ? given : DEV_API).replace(/\/+$/, "");
}

/** The progress socket on the API's host and port. */
export function wsUrl(base: string): string {
  return `${base.replace(/^http/, "ws")}/ws?token=${TOKEN}`;
}

export const API_BASE = apiBase(import.meta.env as Record<string, string | undefined>);
