import { useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Link, useParams, useSearchParams } from "react-router-dom";
import {
  ArrowLeft,
  Pencil,
  Upload,
  Music,
  CalendarDays,
  ListMusic,
  CheckCircle2,
  AlertCircle,
} from "lucide-react";
import { PageHeader } from "@/components/ui/PageHeader";
import { Modal } from "@/components/ui/Modal";
import { Spinner } from "@/components/ui/Spinner";
import { StationForm } from "@/components/domain/stations/StationForm";
import { MissingMatchesReport } from "@/components/domain/stations/MissingMatchesReport";
import { LinersTab } from "@/components/domain/stations/LinersTab";
import { DjTab } from "@/components/domain/stations/DjTab";
import { useStation, useUpdateStation } from "@/api/stations";
import { useUploadPlaylist, useUploadPlaylists } from "@/api/ingestion";
import { usePlaylists } from "@/api/playlists";
import { formatDate } from "@/lib/utils";
import type { StationUpdate } from "@/lib/schemas/stations";

const DASHBOARD_TABS = ["overview", "missing-matches", "liners", "dj"] as const;
type DashboardTab = (typeof DASHBOARD_TABS)[number];

/** The tab named by `?tab=`, or Overview when it names none. */
function tabFrom(value: string | null): DashboardTab {
  return DASHBOARD_TABS.find((tab) => tab === value) ?? "overview";
}

type UploadStatus =
  | { kind: "idle" }
  | { kind: "pending"; progress?: string }
  | { kind: "success"; message: string }
  | { kind: "error"; message: string };

export function StationDashboard() {
  const { station_id } = useParams<{ station_id: string }>();
  const queryClient = useQueryClient();
  const [showEdit, setShowEdit] = useState(false);
  // The tab lives in the URL (?tab=), so coming back from a page opened here (a liner's cues)
  // lands on the tab it was opened from. Switching tabs replaces the entry rather than adding one.
  const [searchParams, setSearchParams] = useSearchParams();
  const activeTab = tabFrom(searchParams.get("tab"));
  const setActiveTab = (tab: DashboardTab) =>
    setSearchParams(
      (current) => {
        const next = new URLSearchParams(current);
        next.set("tab", tab);
        return next;
      },
      { replace: true }
    );
  const [uploadStatus, setUploadStatus] = useState<UploadStatus>({
    kind: "idle",
  });
  const fileInputRef = useRef<HTMLInputElement>(null);
  const folderInputRef = useRef<HTMLInputElement>(null);

  const { data: station, isLoading, isError } = useStation(station_id);
  const updateMutation = useUpdateStation(station_id ?? "");
  const uploadMutation = useUploadPlaylist();
  const batchUploadMutation = useUploadPlaylists();
  const { data: playlists } = usePlaylists(station_id);

  // -------------------------------------------------------------------------
  // Edit handler
  // -------------------------------------------------------------------------

  const handleUpdate = (data: StationUpdate) => {
    if (!station_id) return;
    updateMutation.mutate(data, {
      onSuccess: () => setShowEdit(false),
    });
  };

  // -------------------------------------------------------------------------
  // Upload handler
  // -------------------------------------------------------------------------

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const fileList = e.target.files;
    if (!fileList || fileList.length === 0 || !station_id) return;

    const files = Array.from(fileList);

    // Single file — use the simple mutation
    if (files.length === 1) {
      setUploadStatus({ kind: "pending" });
      uploadMutation.mutate(
        { file: files[0], stationId: station_id },
        {
          onSuccess: (result) => {
            setUploadStatus({
              kind: "success",
              message: result.message ?? "Upload started successfully.",
            });
            if (fileInputRef.current) fileInputRef.current.value = "";
            void queryClient.invalidateQueries({ queryKey: ["stations", station_id] });
          },
          onError: (err) => {
            setUploadStatus({
              kind: "error",
              message: err.message ?? "Upload failed.",
            });
            if (fileInputRef.current) fileInputRef.current.value = "";
          },
        }
      );
      return;
    }

    // Multiple files — batch upload
    uploadBatch(files);
  };

  const handleFolderChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const fileList = e.target.files;
    if (!fileList || fileList.length === 0 || !station_id) return;

    // Filter to only .csv files from the folder tree
    const csvFiles = Array.from(fileList).filter((f) => f.name.toLowerCase().endsWith(".csv"));

    if (csvFiles.length === 0) {
      setUploadStatus({
        kind: "error",
        message: "No .csv files found in the selected folder.",
      });
      if (folderInputRef.current) folderInputRef.current.value = "";
      return;
    }

    uploadBatch(csvFiles);
  };

  const uploadBatch = (files: File[]) => {
    if (!station_id) return;

    setUploadStatus({
      kind: "pending",
      progress: `Uploading 0/${files.length} files…`,
    });

    batchUploadMutation.mutate(
      {
        files,
        stationId: station_id,
        onProgress: (completed, total, currentFile) => {
          if (completed < total) {
            setUploadStatus({
              kind: "pending",
              progress: `Uploading ${completed + 1}/${total}: ${currentFile}`,
            });
          }
        },
      },
      {
        onSuccess: (result) => {
          const parts: string[] = [];
          parts.push(`${result.succeeded}/${result.total} files uploaded.`);
          if (result.failed > 0) {
            parts.push(
              `${result.failed} failed: ${result.errors.map((e) => e.filename).join(", ")}`
            );
          }
          setUploadStatus({
            kind: result.failed > 0 && result.succeeded === 0 ? "error" : "success",
            message: parts.join(" "),
          });
          if (fileInputRef.current) fileInputRef.current.value = "";
          if (folderInputRef.current) folderInputRef.current.value = "";
          void queryClient.invalidateQueries({ queryKey: ["stations", station_id] });
        },
        onError: (err) => {
          setUploadStatus({
            kind: "error",
            message: err.message ?? "Batch upload failed.",
          });
          if (fileInputRef.current) fileInputRef.current.value = "";
          if (folderInputRef.current) folderInputRef.current.value = "";
        },
      }
    );
  };

  // -------------------------------------------------------------------------
  // Loading / error states
  // -------------------------------------------------------------------------

  if (isLoading) {
    return (
      <div className="flex justify-center py-16">
        <Spinner className="h-8 w-8 text-indigo-500" />
      </div>
    );
  }

  if (isError || !station) {
    return (
      <div className="space-y-4">
        <Link
          to="/stations"
          className="inline-flex items-center gap-1.5 text-sm text-gray-500 hover:text-gray-700"
        >
          <ArrowLeft className="h-4 w-4" />
          Back to Stations
        </Link>
        <p className="rounded-md bg-red-50 p-4 text-sm text-red-700">
          Station not found or failed to load.
        </p>
      </div>
    );
  }

  // -------------------------------------------------------------------------
  // Main render
  // -------------------------------------------------------------------------

  const displayTitle = station.name
    ? `${station.call_letters} — ${station.name}`
    : station.call_letters;

  const tabClass = (tab: DashboardTab) =>
    [
      "px-4 py-2 text-sm font-medium border-b-2 transition-colors",
      activeTab === tab
        ? "border-indigo-600 text-indigo-600"
        : "border-transparent text-gray-500 hover:text-gray-700 hover:border-gray-300",
    ].join(" ");

  return (
    <div className="space-y-6">
      {/* Back link */}
      <Link
        to="/stations"
        className="inline-flex items-center gap-1.5 text-sm text-gray-500 hover:text-gray-700"
      >
        <ArrowLeft className="h-4 w-4" />
        Back to Stations
      </Link>

      {/* Page header */}
      <PageHeader
        title={displayTitle}
        description={station.city ?? undefined}
        actions={
          <button
            type="button"
            onClick={() => setShowEdit(true)}
            className="inline-flex items-center gap-1.5 rounded-md border border-gray-300 bg-white px-4 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50"
          >
            <Pencil className="h-4 w-4" />
            Edit
          </button>
        }
      />

      {/* Tab bar */}
      <div className="flex border-b border-gray-200">
        <button
          type="button"
          className={tabClass("overview")}
          onClick={() => setActiveTab("overview")}
        >
          Overview
        </button>
        <button
          type="button"
          className={tabClass("missing-matches")}
          onClick={() => setActiveTab("missing-matches")}
        >
          Missing Matches
        </button>
        <button
          type="button"
          className={tabClass("liners")}
          onClick={() => setActiveTab("liners")}
        >
          Liners
        </button>
        <button type="button" className={tabClass("dj")} onClick={() => setActiveTab("dj")}>
          DJ
        </button>
      </div>

      {/* DJ tab panel (experimental, branch experiment/dj) */}
      {activeTab === "dj" && station_id && <DjTab stationId={station_id} />}

      {/* Liners tab panel */}
      {activeTab === "liners" && station_id && <LinersTab stationId={station_id} />}

      {/* Missing Matches tab panel */}
      {activeTab === "missing-matches" && station_id && (
        <MissingMatchesReport stationId={station_id} callLetters={station.call_letters} />
      )}

      {/* Overview tab panel */}
      {activeTab === "overview" && (
        <>
          {/* Info cards */}
          <div className="grid gap-4 sm:grid-cols-3">
        {/* Format */}
        <div className="rounded-xl border border-gray-200 bg-white p-5 shadow-sm">
          <div className="mb-2 flex items-center gap-2 text-sm font-medium text-gray-500">
            <Music className="h-4 w-4" />
            Format
          </div>
          <p className="text-base font-semibold text-gray-900">
            {station.format_name ?? <span className="text-gray-400">—</span>}
          </p>
        </div>

        {/* Created */}
        <div className="rounded-xl border border-gray-200 bg-white p-5 shadow-sm">
          <div className="mb-2 flex items-center gap-2 text-sm font-medium text-gray-500">
            <CalendarDays className="h-4 w-4" />
            Created
          </div>
          <p className="text-base font-semibold text-gray-900">{formatDate(station.created_at)}</p>
        </div>

        {/* Playlists link */}
        <Link
          to={`/stations/${station.id}/playlists`}
          className="flex flex-col rounded-xl border border-gray-200 bg-white p-5 shadow-sm transition hover:border-indigo-300 hover:shadow-md"
        >
          <div className="mb-2 flex items-center gap-2 text-sm font-medium text-gray-500">
            <ListMusic className="h-4 w-4" />
            Playlists
          </div>
          <p className="text-base font-semibold text-indigo-600">View Playlists</p>
        </Link>
      </div>

      {/* CSV upload */}
      <div className="rounded-xl border border-gray-200 bg-white p-6 shadow-sm">
        <h2 className="mb-1 text-sm font-semibold text-gray-900">Upload Playlist CSV</h2>
        <p className="mb-4 text-xs text-gray-500">
          Select one or more CSV files, or choose a folder to import all .csv files (including
          subfolders). Processing begins immediately.
        </p>

        <div className="flex flex-wrap gap-3">
          {/* Multi-file picker */}
          <label
            className="inline-flex cursor-pointer items-center gap-2 rounded-md border border-gray-300 bg-white px-4 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50"
            aria-label="Choose one or more CSV files to upload"
          >
            <Upload className="h-4 w-4" />
            Choose Files
            <input
              ref={fileInputRef}
              type="file"
              accept=".csv,text/csv"
              multiple
              className="sr-only"
              onChange={handleFileChange}
              disabled={uploadStatus.kind === "pending"}
            />
          </label>

          {/* Folder picker */}
          <label
            className="inline-flex cursor-pointer items-center gap-2 rounded-md border border-gray-300 bg-white px-4 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50"
            aria-label="Choose a folder to import all CSV files"
          >
            <Upload className="h-4 w-4" />
            Choose Folder
            <input
              ref={folderInputRef}
              type="file"
              className="sr-only"
              onChange={handleFolderChange}
              disabled={uploadStatus.kind === "pending"}
              {...({
                webkitdirectory: "",
                directory: "",
              } as React.InputHTMLAttributes<HTMLInputElement>)}
            />
          </label>
        </div>

        {/* Upload progress */}
        {uploadStatus.kind === "pending" && (
          <div className="mt-3 flex items-center gap-2 rounded-md bg-blue-50 px-3 py-2 text-sm text-blue-700">
            <Spinner className="h-4 w-4 shrink-0" />
            {uploadStatus.progress ?? "Uploading…"}
          </div>
        )}

        {/* Upload feedback */}
        {uploadStatus.kind === "success" && (
          <div className="mt-3 flex items-center gap-2 rounded-md bg-green-50 px-3 py-2 text-sm text-green-700">
            <CheckCircle2 className="h-4 w-4 shrink-0" />
            {uploadStatus.message}
          </div>
        )}
        {uploadStatus.kind === "error" && (
          <div className="mt-3 flex items-center gap-2 rounded-md bg-red-50 px-3 py-2 text-sm text-red-700">
            <AlertCircle className="h-4 w-4 shrink-0" />
            {uploadStatus.message}
          </div>
        )}
      </div>

      {/* Uploaded playlists */}
      {playlists && playlists.length > 0 && (
        <div className="rounded-xl border border-gray-200 bg-white p-6 shadow-sm">
          <h2 className="mb-3 text-sm font-semibold text-gray-900">Uploaded Playlists</h2>
          <ul className="divide-y divide-gray-100">
            {playlists.map((playlist) => (
              <li key={playlist.id} className="flex items-center justify-between py-2.5">
                <span className="text-sm text-gray-700 truncate">{playlist.name}</span>
                <span className="text-xs text-gray-400 shrink-0 ml-3">
                  {playlist.event_count.toLocaleString()} events
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}

        </>
      )}

      {/* Edit modal — outside tab panels so it works on any active tab */}
      <Modal open={showEdit} onClose={() => setShowEdit(false)} title="Edit Station">
        <StationForm
          initial={{
            call_letters: station.call_letters,
            name: station.name,
            city: station.city,
            format_name: station.format_name,
          }}
          onSubmit={(data) => handleUpdate(data as StationUpdate)}
          onCancel={() => setShowEdit(false)}
          isPending={updateMutation.isPending}
        />
      </Modal>
    </div>
  );
}
