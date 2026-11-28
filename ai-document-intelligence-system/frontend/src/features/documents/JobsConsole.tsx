"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import { useState } from "react";

import {
  Button,
  Card,
  CardBody,
  Input,
  PaginationControls,
  Select,
} from "@/components/ui";
import { ProcessingTable } from "@/features/documents/ProcessingTable";
import { jobsApi } from "@/lib/api/endpoints";
import { useAuth } from "@/providers/auth-provider";
import { useToast } from "@/providers/toast-provider";
import type { JobStatus } from "@/types/api";

const JOB_STATUS_OPTIONS = [
  { value: "queued", label: "Queued" },
  { value: "running", label: "Running" },
  { value: "completed", label: "Completed" },
  { value: "failed", label: "Failed" },
  { value: "cancelled", label: "Cancelled" },
];

const QUEUE_OPTIONS = [
  { value: "high_priority", label: "high_priority" },
  { value: "heavy_pdf", label: "heavy_pdf" },
  { value: "default", label: "default" },
];

export function JobsConsole() {
  const { hasRole } = useAuth();
  const isReviewer = hasRole("reviewer");
  const queryClient = useQueryClient();
  const toast = useToast();

  const [status, setStatus] = useState<JobStatus | "">("");
  const [queueName, setQueueName] = useState("");
  const [documentId, setDocumentId] = useState("");
  const [offset, setOffset] = useState(0);
  const [reprocessingJobId, setReprocessingJobId] = useState<string | null>(null);
  const limit = 20;

  const jobsQuery = useQuery({
    queryKey: ["jobs", { status, queueName, documentId: documentId.trim(), limit, offset }],
    queryFn: () =>
      jobsApi.list({
        status,
        queue_name: queueName,
        document_id: documentId.trim() || undefined,
        limit,
        offset,
      }),
    refetchInterval: (query) => {
      const rows = query.state.data?.items ?? [];
      return rows.some((j) => j.status === "queued" || j.status === "running") ? 3500 : false;
    },
  });

  const reprocessMutation = useMutation({
    mutationFn: (jobId: string) => jobsApi.reprocess(jobId, true),
    onMutate: (jobId) => setReprocessingJobId(jobId),
    onSuccess: (job) => {
      toast.success("Job reprocessed", `Dispatched new run (${job.queue_name}).`);
      void queryClient.invalidateQueries({ queryKey: ["jobs"] });
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
    },
    onError: (err) => {
      toast.error("Reprocess failed", err instanceof Error ? err.message : undefined);
    },
    onSettled: () => setReprocessingJobId(null),
  });

  const items = jobsQuery.data?.items ?? [];
  const total = jobsQuery.data?.total ?? 0;

  return (
    <div className="space-y-6">
      <Card>
        <CardBody className="flex flex-wrap items-end justify-between gap-4">
          <div className="grid flex-1 gap-4 sm:grid-cols-3">
            <Select
              label="Job Status"
              value={status}
              placeholder="All statuses"
              options={JOB_STATUS_OPTIONS}
              onChange={(e) => {
                setStatus(e.target.value as JobStatus | "");
                setOffset(0);
              }}
            />
            <Select
              label="Celery Queue"
              value={queueName}
              placeholder="All queues"
              options={QUEUE_OPTIONS}
              onChange={(e) => {
                setQueueName(e.target.value);
                setOffset(0);
              }}
            />
            <Input
              label="Document ID (UUID)"
              value={documentId}
              placeholder="Optional document UUID"
              onChange={(e) => {
                setDocumentId(e.target.value);
                setOffset(0);
              }}
            />
          </div>

          <Button
            variant="outline"
            size="md"
            loading={jobsQuery.isFetching}
            onClick={() => void jobsQuery.refetch()}
            leftIcon={<RefreshCw className="h-4 w-4" aria-hidden="true" />}
          >
            Refresh
          </Button>
        </CardBody>
      </Card>

      <ProcessingTable
        jobs={items}
        loading={jobsQuery.isLoading}
        canReprocess={isReviewer}
        reprocessingJobId={reprocessingJobId}
        onReprocess={(jobId) => reprocessMutation.mutate(jobId)}
      />

      <PaginationControls
        total={total}
        limit={limit}
        offset={offset}
        onOffsetChange={setOffset}
      />
    </div>
  );
}
