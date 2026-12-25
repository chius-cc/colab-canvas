import { useEffect, useState } from "react";
import { Gauge } from "lucide-react";
import { interpolate, useI18n } from "@/i18n";
import { ApiError, usageApi } from "@/lib/api";
import type { AuthUser, UsageReport, UsageUserRow } from "@/types/api";
import { Badge } from "@/components/ui/badge";
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";

interface UsageReportViewProps {
  user: AuthUser;
  adminTable?: boolean;
}

function formatHours(seconds: number): string {
  return (seconds / 3600).toFixed(2);
}

function formatCu(value: number): string {
  return value.toFixed(2);
}

function GpuBreakdown({ row }: { row: UsageUserRow }) {
  const { dict } = useI18n();
  const entries = Object.entries(row.by_gpu).filter(([, bucket]) => bucket.job_count > 0);
  if (entries.length === 0) {
    return <span className="text-[11px] text-[#62666F]">{dict.usage.empty}</span>;
  }
  return (
    <div className="flex flex-wrap gap-1.5">
      {entries.map(([gpu, bucket]) => (
        <Badge key={gpu} variant="neutral" className="font-mono text-[10px]">
          {gpu} · {formatCu(bucket.estimated_cu)} CU
        </Badge>
      ))}
    </div>
  );
}

export function UsageReportView({ user, adminTable = false }: UsageReportViewProps) {
  const { dict } = useI18n();
  const [report, setReport] = useState<UsageReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    void usageApi
      .report()
      .then((data) => {
        if (!cancelled) setReport(data);
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(err instanceof ApiError ? err.detail : dict.usage.loadError);
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [dict.usage.loadError, user.id]);

  const ownRow = report?.users.find((row) => row.user_id === user.id) ?? report?.users[0];
  const showAdminTable = adminTable && user.role === "admin";

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base">
          <Gauge className="h-4 w-4 text-[#3E5C76]" />
          {showAdminTable ? dict.usage.adminTitle : dict.usage.title}
        </CardTitle>
        <p className="text-xs text-[#62666F]">{dict.usage.subtitle}</p>
        {user.role !== "admin" && (
          <p className="text-[11px] text-[#62666F]">{dict.usage.ownOnly}</p>
        )}
      </CardHeader>
      <CardContent className="space-y-4">
        {loading && <p className="text-xs text-[#62666F]">{dict.app.loading}</p>}
        {error && (
          <p role="alert" className="text-xs text-[#B43B2E]">
            {error}
          </p>
        )}
        {report && (
          <>
            <div className="flex flex-wrap gap-1.5">
              <span className="text-[11px] text-[#62666F]">{dict.usage.rates}</span>
              {Object.entries(report.rates_cu_per_hour).map(([gpu, rate]) => (
                <Badge key={gpu} variant="neutral" className="font-mono text-[10px]">
                  {interpolate(dict.usage.rateLine, { gpu, rate: rate.toFixed(2) })}
                </Badge>
              ))}
            </div>

            {showAdminTable ? (
              <div className="overflow-x-auto">
                <table className="w-full min-w-[640px] text-left text-xs">
                  <thead>
                    <tr className="border-b border-[#E5E0D6] text-[11px] text-[#62666F]">
                      <th className="py-2 pr-3 font-medium">{dict.usage.user}</th>
                      <th className="py-2 pr-3 font-medium">{dict.usage.role}</th>
                      <th className="py-2 pr-3 font-medium">{dict.usage.estimatedCu}</th>
                      <th className="py-2 pr-3 font-medium">{dict.usage.gpuTime}</th>
                      <th className="py-2 pr-3 font-medium">{dict.usage.billedJobs}</th>
                      <th className="py-2 pr-3 font-medium">{dict.usage.images}</th>
                      <th className="py-2 font-medium">{dict.usage.byGpu}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.users.map((row) => (
                      <tr key={row.user_id} className="border-b border-[#E5E0D6] last:border-0">
                        <td className="py-2.5 pr-3 font-medium text-[#1A1D24]">{row.username}</td>
                        <td className="py-2.5 pr-3">
                          <Badge variant={row.role === "admin" ? "slate" : "neutral"}>
                            {row.role === "admin" ? dict.shell.roleAdmin : dict.shell.roleMember}
                          </Badge>
                        </td>
                        <td className="py-2.5 pr-3 font-mono tabular-nums">
                          {formatCu(row.estimated_cu)}
                        </td>
                        <td className="py-2.5 pr-3 font-mono tabular-nums">
                          {interpolate(dict.usage.hours, { hours: formatHours(row.gpu_seconds) })}
                        </td>
                        <td className="py-2.5 pr-3 font-mono tabular-nums">{row.job_count}</td>
                        <td className="py-2.5 pr-3 font-mono tabular-nums">{row.image_count}</td>
                        <td className="py-2.5">
                          <GpuBreakdown row={row} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <div className="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-4 text-xs">
                  <SummaryTile label={dict.usage.estimatedCu} value={formatCu(report.totals.estimated_cu)} />
                  <SummaryTile
                    label={dict.usage.gpuTime}
                    value={interpolate(dict.usage.hours, {
                      hours: formatHours(report.totals.gpu_seconds),
                    })}
                  />
                  <SummaryTile label={dict.usage.billedJobs} value={String(report.totals.job_count)} />
                  <SummaryTile label={dict.usage.images} value={String(report.totals.image_count)} />
                </div>
              </div>
            ) : ownRow ? (
              <div className="space-y-3">
                <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 text-xs">
                  <SummaryTile label={dict.usage.estimatedCu} value={formatCu(ownRow.estimated_cu)} />
                  <SummaryTile
                    label={dict.usage.gpuTime}
                    value={interpolate(dict.usage.hours, {
                      hours: formatHours(ownRow.gpu_seconds),
                    })}
                  />
                  <SummaryTile label={dict.usage.billedJobs} value={String(ownRow.job_count)} />
                  <SummaryTile label={dict.usage.images} value={String(ownRow.image_count)} />
                </div>
                <div>
                  <span className="mb-1.5 block text-[11px] text-[#62666F]">{dict.usage.byGpu}</span>
                  <GpuBreakdown row={ownRow} />
                </div>
              </div>
            ) : (
              <p className="text-xs text-[#62666F]">{dict.usage.empty}</p>
            )}
          </>
        )}
      </CardContent>
    </Card>
  );
}

function SummaryTile({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-md border border-[#E5E0D6] bg-[#FAF8F4] px-3 py-2.5">
      <span className="block text-[11px] text-[#62666F]">{label}</span>
      <span className="mt-0.5 block font-mono font-semibold text-[#1A1D24] tabular-nums">
        {value}
      </span>
    </div>
  );
}
