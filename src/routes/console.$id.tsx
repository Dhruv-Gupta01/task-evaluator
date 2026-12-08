// The run console moved to /submissions/$id; old links keep working.
import { createFileRoute, redirect } from "@tanstack/react-router";

export const Route = createFileRoute("/console/$id")({
  beforeLoad: ({ params, search }) => {
    throw redirect({ to: "/submissions/$id", params, search, replace: true });
  },
});
