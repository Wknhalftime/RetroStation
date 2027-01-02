import { Link } from "react-router-dom";
import {
  Database,
  AlertTriangle,
  FileX,
  GitMerge,
  Layers,
  ListChecks,
  Split,
  Users,
  VolumeX,
} from "lucide-react";
import { PageHeader } from "@/components/ui/PageHeader";
import { Spinner } from "@/components/ui/Spinner";
import { useArtistDecisionsCount } from "@/api/artistDecisions";
import { useCreditPicksCount } from "@/api/creditPicks";
import { useMergeListCount } from "@/api/mergeList";
import { useLibraryStatus } from "@/api/library";
import { useMissingFiles } from "@/api/missing";
import { useUnmappedVersions } from "@/api/versions";
import { ScanLibraryButton } from "@/components/domain/library/ScanLibraryButton";

export function LibraryStatus() {
  const { data, isLoading, isError } = useLibraryStatus();
  const missing = useMissingFiles(0, 1);
  const unmapped = useUnmappedVersions(0, 1);
  const creditPicks = useCreditPicksCount();
  const mergeList = useMergeListCount();
  const sharedNames = useArtistDecisionsCount();

  if (isLoading) {
    return (
      <div className="flex justify-center py-16">
        <Spinner className="h-8 w-8 text-indigo-500" />
      </div>
    );
  }

  if (isError || !data) {
    return (
      <p className="rounded-md bg-red-50 p-4 text-sm text-red-700">
        Failed to load library status. Please try again.
      </p>
    );
  }

  const missingCount = missing.data?.total ?? 0;
  const unmappedCount = unmapped.data?.total ?? 0;
  const newCount = unmapped.data?.new_total ?? 0;
  const creditPicksCount = creditPicks.data?.total ?? 0;
  // The number is the names to decide; the link shows while any is, or is kept separate.
  const sharedNamesCount = sharedNames.data?.total ?? 0;
  const sharedNamesShown =
    !sharedNames.isError && sharedNamesCount + (sharedNames.data?.kept ?? 0) > 0;
  // D28, D58: the number is the planned groups; the link shows while any section has rows,
  // the kept pairs included.
  const mergeListCount = mergeList.data?.total ?? 0;
  const mergeListShown =
    mergeList.data !== undefined &&
    mergeList.data.total +
      mergeList.data.duplicates +
      mergeList.data.kept_works +
      mergeList.data.kept_apart >
      0;
  const enrichedCount = data.by_enrichment["enriched"] ?? 0;
  const enrichedPct =
    data.total_files > 0 ? Math.round((enrichedCount / data.total_files) * 100) : 0;

  const formatsSorted = Object.entries(data.by_format).sort(([, a], [, b]) => b - a);
  const enrichmentSorted = Object.entries(data.by_enrichment).sort(([, a], [, b]) => b - a);

  return (
    <div>
      <PageHeader
        title="Library"
        description="Overview of your music library files and enrichment status."
        actions={
          <>
            <ScanLibraryButton />
            <Link
              to="/library/artists"
              className="inline-flex items-center gap-1.5 rounded-md bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700"
            >
              <Users className="h-4 w-4" />
              Browse Artists
            </Link>
            <Link
              to="/library/silent"
              className="inline-flex items-center gap-1.5 rounded-md border border-gray-300 bg-white px-4 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50"
            >
              <VolumeX className="h-4 w-4" />
              Silent Files
            </Link>
          </>
        }
      />

      {/* Stats cards */}
      <div className="mb-8 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {/* Total Files */}
        <div className="flex items-start gap-4 rounded-xl border border-gray-200 bg-white p-5 shadow-sm">
          <div className="rounded-lg bg-indigo-50 p-2">
            <Database className="h-5 w-5 text-indigo-600" />
          </div>
          <div>
            <p className="text-sm text-gray-500">Total Files</p>
            <p className="text-2xl font-semibold text-gray-900">
              {data.total_files.toLocaleString()}
            </p>
          </div>
        </div>

        {/* Enriched */}
        <div className="flex items-start gap-4 rounded-xl border border-gray-200 bg-white p-5 shadow-sm">
          <div className="rounded-lg bg-green-50 p-2">
            <Database className="h-5 w-5 text-green-600" />
          </div>
          <div>
            <p className="text-sm text-gray-500">Enriched</p>
            <p className="text-2xl font-semibold text-gray-900">
              {enrichedCount.toLocaleString()}
              <span className="ml-2 text-base font-normal text-gray-400">({enrichedPct}%)</span>
            </p>
          </div>
        </div>

        {/* Quarantine — only shown when >0 */}
        {data.quarantine_count > 0 && (
          <div className="flex items-start gap-4 rounded-xl border border-amber-200 bg-amber-50 p-5 shadow-sm">
            <div className="rounded-lg bg-amber-100 p-2">
              <AlertTriangle className="h-5 w-5 text-amber-600" />
            </div>
            <div>
              <p className="text-sm text-amber-700">Quarantined</p>
              <p className="text-2xl font-semibold text-amber-900">
                {data.quarantine_count.toLocaleString()}
              </p>
            </div>
          </div>
        )}

        {missingCount > 0 && (
          <Link
            to="/library/missing"
            className="flex items-start gap-4 rounded-xl border border-red-200 bg-red-50 p-5 shadow-sm hover:bg-red-100"
          >
            <div className="rounded-lg bg-red-100 p-2">
              <FileX className="h-5 w-5 text-red-600" />
            </div>
            <div>
              <p className="text-sm text-red-700">Missing files</p>
              <p className="text-2xl font-semibold text-red-900">{missingCount.toLocaleString()}</p>
            </div>
          </Link>
        )}

        {unmappedCount > 0 && (
          <Link
            to="/library/versions"
            className="flex items-start gap-4 rounded-xl border border-indigo-200 bg-indigo-50 p-5 shadow-sm hover:bg-indigo-100"
          >
            <div className="rounded-lg bg-indigo-100 p-2">
              <Layers className="h-5 w-5 text-indigo-600" />
            </div>
            <div>
              <p className="text-sm text-indigo-700">Unmapped versions</p>
              <p className="text-2xl font-semibold text-indigo-900">
                {unmappedCount.toLocaleString()}
                {newCount > 0 && (
                  <span className="ml-2 text-base font-normal text-indigo-600">
                    ({newCount.toLocaleString()} new)
                  </span>
                )}
              </p>
            </div>
          </Link>
        )}

        {mergeListShown && (
          <Link
            to="/library/merge-list"
            className="flex items-start gap-4 rounded-xl border border-indigo-200 bg-indigo-50 p-5 shadow-sm hover:bg-indigo-100"
          >
            <div className="rounded-lg bg-indigo-100 p-2">
              <GitMerge className="h-5 w-5 text-indigo-600" />
            </div>
            <div>
              <p className="text-sm text-indigo-700">Merge list</p>
              <p className="text-2xl font-semibold text-indigo-900">
                {mergeListCount.toLocaleString()}
              </p>
            </div>
          </Link>
        )}

        {creditPicksCount > 0 && (
          <Link
            to="/library/credit-picks"
            className="flex items-start gap-4 rounded-xl border border-indigo-200 bg-indigo-50 p-5 shadow-sm hover:bg-indigo-100"
          >
            <div className="rounded-lg bg-indigo-100 p-2">
              <ListChecks className="h-5 w-5 text-indigo-600" />
            </div>
            <div>
              <p className="text-sm text-indigo-700">Credit picks</p>
              <p className="text-2xl font-semibold text-indigo-900">
                {creditPicksCount.toLocaleString()}
              </p>
            </div>
          </Link>
        )}

        {sharedNamesShown && (
          <Link
            to="/library/artist-decisions"
            className="flex items-start gap-4 rounded-xl border border-indigo-200 bg-indigo-50 p-5 shadow-sm hover:bg-indigo-100"
          >
            <div className="rounded-lg bg-indigo-100 p-2">
              <Split className="h-5 w-5 text-indigo-600" />
            </div>
            <div>
              <p className="text-sm text-indigo-700">Shared artist names</p>
              <p className="text-2xl font-semibold text-indigo-900">
                {sharedNamesCount.toLocaleString()}
              </p>
            </div>
          </Link>
        )}
      </div>

      <div className="grid gap-6 lg:grid-cols-2">
        {/* Format breakdown */}
        <section className="rounded-xl border border-gray-200 bg-white p-5 shadow-sm">
          <h2 className="mb-4 text-sm font-semibold uppercase tracking-wide text-gray-500">
            Format Breakdown
          </h2>
          {formatsSorted.length === 0 ? (
            <p className="text-sm text-gray-400">No format data available.</p>
          ) : (
            <div className="flex flex-wrap gap-2">
              {formatsSorted.map(([format, count]) => (
                <span
                  key={format}
                  className="inline-flex items-center gap-1.5 rounded-full bg-gray-100 px-3 py-1 text-sm font-medium text-gray-700"
                >
                  <span className="font-semibold uppercase">{format}</span>
                  <span className="text-gray-400">{count.toLocaleString()}</span>
                </span>
              ))}
            </div>
          )}
        </section>

        {/* Enrichment status breakdown */}
        <section className="rounded-xl border border-gray-200 bg-white p-5 shadow-sm">
          <h2 className="mb-4 text-sm font-semibold uppercase tracking-wide text-gray-500">
            Enrichment Status
          </h2>
          {enrichmentSorted.length === 0 ? (
            <p className="text-sm text-gray-400">No enrichment data available.</p>
          ) : (
            <div className="space-y-2">
              {enrichmentSorted.map(([status, count]) => (
                <div key={status} className="flex items-center justify-between">
                  <span className="text-sm capitalize text-gray-600">
                    {status.replace(/_/g, " ")}
                  </span>
                  <span className="text-sm font-medium text-gray-900">
                    {count.toLocaleString()}
                  </span>
                </div>
              ))}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
