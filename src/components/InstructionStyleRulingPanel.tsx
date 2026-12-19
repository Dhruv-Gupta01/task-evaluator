import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { toast } from "sonner";
import { api, type StaticChecksResult } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

// A named reviewer's ruling on a list-shaped or over-long instruction. Shown only when Static Checks
// failed on one of those two checks.
export function InstructionStyleRulingPanel({
  id,
  data,
  onChange,
}: {
  id: string;
  data: StaticChecksResult;
  onChange: () => void;
}) {
  const [name, setName] = useState("");
  const [reason, setReason] = useState("");
  const rule = useMutation({
    mutationFn: (ruling: "approved" | "disapproved") =>
      api.instructionStyleDecision(id, { ruling, adjudicator: name, reason }),
    onSuccess: () => {
      toast.success("Ruling saved");
      setReason("");
      onChange();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const findings = data.style_findings ?? [];
  if (findings.length === 0) return null;
  const d = data.style_decision;
  const ready = name.trim() !== "" && reason.trim() !== "" && !rule.isPending;
  return (
    <div className="space-y-2 rounded border p-3 text-sm">
      <p className="font-medium">Reviewer ruling on the instruction&apos;s style</p>
      <ul className="list-disc pl-5 text-xs text-muted-foreground">
        {findings.map((f) => (
          <li key={f.name}>
            {f.name}: {f.message}
          </li>
        ))}
      </ul>
      <p className="text-xs text-muted-foreground">
        Approve to accept the instruction as written. This clears the card only when these are the
        only failures; any other failing check keeps it red. A change to instruction.md voids the
        ruling.
      </p>
      {d && !data.style_decision_stale && (
        <p className={d.ruling === "approved" ? "text-green-700" : "text-red-700"}>
          {d.ruling === "approved" ? "Approved" : "Disapproved"} by {d.adjudicator} on{" "}
          {d.at.slice(0, 10)}: {d.reason}.
          {d.ruling === "approved" && !data.only_style_failures
            ? " Other checks still fail, so the card stays red."
            : ""}
        </p>
      )}
      {d && data.style_decision_stale && (
        <p className="text-amber-700">
          The ruling by {d.adjudicator} no longer applies: instruction.md changed.
        </p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <Input
          className="h-8 w-44"
          placeholder="Your name (required)"
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
        <Input
          className="h-8 w-72"
          placeholder="Reason (required)"
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />
        <Button size="sm" disabled={!ready} onClick={() => rule.mutate("approved")}>
          Approve
        </Button>
        <Button
          size="sm"
          variant="outline"
          disabled={!ready}
          onClick={() => rule.mutate("disapproved")}
        >
          Disapprove
        </Button>
      </div>
    </div>
  );
}
