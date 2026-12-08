import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { toast } from "sonner";
import { api, type AiJudgeReviewResult } from "@/lib/api";
import { Button } from "@/components/ui/button";

// Click to check whether a model grades the task. If one does, the task is blocked: no approval.
export function AiJudgeReviewPanel({
  id,
  data,
  validated,
  onChange,
}: {
  id: string;
  data: AiJudgeReviewResult;
  validated: boolean;
  onChange: () => void;
}) {
  const [shown, setShown] = useState(false);
  const scan = useMutation({
    mutationFn: () => api.aiJudgeScan(id),
    onSuccess: (result) => {
      setShown(true);
      toast.success(result.judged ? "A model grades this task" : "No AI judge found");
      onChange();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  return (
    <div className="space-y-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <Button onClick={() => scan.mutate()} disabled={!validated || scan.isPending}>
          {data.checked || shown ? "Check again" : "Check for AI judge"}
        </Button>
        {!validated && (
          <span className="text-xs text-muted-foreground">Waiting for: Validate &amp; Build</span>
        )}
      </div>
      {!data.judged && data.checked && (
        <p className="text-green-700 dark:text-green-400">
          No model grades this task: its grader is code.
        </p>
      )}
      {data.judged && (
        <>
          <p className="font-medium text-red-700 dark:text-red-400">
            Blocked: a model grades this task, and AI judges are not accepted. Replace the judge
            with code tests and upload the task again.
          </p>
          {data.material.map((m) => (
            <details key={m.file}>
              <summary className="cursor-pointer font-mono text-xs">{m.file}</summary>
              <pre className="mt-1 max-h-72 overflow-auto whitespace-pre-wrap rounded bg-muted p-2 text-xs">
                {m.text}
                {m.clipped ? "\n… (cut)" : ""}
              </pre>
            </details>
          ))}
        </>
      )}
    </div>
  );
}
