import React from "react";
import ReactDOM from "react-dom/client";
import { createBrowserRouter, RouterProvider, Navigate } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import App from "./App";
import { StationList } from "@/pages/stations/StationList";
import { StationDashboard } from "@/pages/stations/StationDashboard";
import { PlaylistViewer } from "@/pages/stations/PlaylistViewer";
import { LinerCueEditor } from "@/pages/stations/LinerCueEditor";
import { MatcherBrowser } from "@/pages/matcher/MatcherBrowser";
import { ScannerActions } from "@/pages/matcher/ScannerActions";
import { LibraryStatus } from "@/pages/library/LibraryStatus";
import { MissingFiles } from "@/pages/library/MissingFiles";
import { SilentFiles } from "@/pages/library/SilentFiles";
import { UnmappedVersions } from "@/pages/library/UnmappedVersions";
import { CreditPicks } from "@/pages/library/CreditPicks";
import { MergeList } from "@/pages/library/MergeList";
import { ArtistBrowser } from "@/pages/library/ArtistBrowser";
import { ArtistDecisions } from "@/pages/library/ArtistDecisions";
import { ArtistDetail } from "@/pages/library/ArtistDetail";
import { AssociatedWorks } from "@/pages/library/AssociatedWorks";
import { CueEditor } from "@/pages/library/CueEditor";
import { Settings } from "@/pages/settings/Settings";
import { PathConfiguration } from "@/pages/settings/PathConfiguration";
import { SystemLogs } from "@/pages/settings/SystemLogs";
import { Streaming } from "@/pages/settings/Streaming";
import { LinkCheck } from "@/pages/settings/LinkCheck";
import { MusicBrainzSource } from "@/pages/settings/MusicBrainzSource";
import "@/index.css";

// ---------------------------------------------------------------------------
// Router
// ---------------------------------------------------------------------------

const router = createBrowserRouter([
  {
    path: "/",
    element: <App />,
    children: [
      { index: true, element: <Navigate to="/stations" replace /> },
      { path: "stations", element: <StationList /> },
      {
        path: "stations/:station_id",
        element: <StationDashboard />,
      },
      {
        path: "stations/:station_id/playlists",
        element: <PlaylistViewer />,
      },
      {
        path: "stations/:station_id/liners/:liner_id/cues",
        element: <LinerCueEditor />,
      },
      { path: "library", element: <LibraryStatus /> },
      { path: "library/missing", element: <MissingFiles /> },
      { path: "library/silent", element: <SilentFiles /> },
      { path: "library/versions", element: <UnmappedVersions /> },
      { path: "library/credit-picks", element: <CreditPicks /> },
      { path: "library/merge-list", element: <MergeList /> },
      { path: "library/artist-decisions", element: <ArtistDecisions /> },
      { path: "library/artists", element: <ArtistBrowser /> },
      { path: "library/artists/:artist_id", element: <ArtistDetail /> },
      {
        path: "library/artists/:artist_id/works/:work_id",
        element: <AssociatedWorks />,
      },
      { path: "library/works/:work_id", element: <AssociatedWorks /> },
      { path: "library/files/:file_id/cues", element: <CueEditor /> },
      { path: "matcher", element: <MatcherBrowser /> },
      { path: "matcher/scanner", element: <ScannerActions /> },
      { path: "settings", element: <Settings /> },
      { path: "settings/paths", element: <PathConfiguration /> },
      { path: "settings/system-logs", element: <SystemLogs /> },
      { path: "settings/streaming", element: <Streaming /> },
      { path: "settings/link-check", element: <LinkCheck /> },
      { path: "settings/musicbrainz", element: <MusicBrainzSource /> },
    ],
  },
]);

// ---------------------------------------------------------------------------
// Query client
// ---------------------------------------------------------------------------

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 30_000,
      retry: 2,
    },
  },
});

// ---------------------------------------------------------------------------
// Mount
// ---------------------------------------------------------------------------

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  </React.StrictMode>
);
