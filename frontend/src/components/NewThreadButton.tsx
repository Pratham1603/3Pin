import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";

import { createThread, errorMessage } from "../api/client";
import { queryKeys, useAgentsQuery, useConfigQuery } from "../api/queries";
import common from "../styles/common.module.css";
import { useToast } from "./toast-context";

export function NewThreadButton({
  className,
}: {
  className?: string | undefined;
}) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const toast = useToast();
  const agents = useAgentsQuery();
  const config = useConfigQuery();

  const mutation = useMutation({
    mutationFn: createThread,
    onSuccess: (thread) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.threadList });
      navigate(`/threads/${encodeURIComponent(thread.id)}`);
    },
    onError: (error) => {
      toast.error(errorMessage(error));
    },
  });

  const agentList = agents.data ?? [];
  const preferredAgent =
    agentList.find((agent) => agent.available !== false)?.name ??
    agentList[0]?.name ??
    "fake";
  const roots = config.data?.allowed_workspace_roots ?? [];
  const preferredWorkspace = roots[0] ?? ".";
  const disabled =
    mutation.isPending || config.isPending || agents.isPending;

  return (
    <button
      type="button"
      className={`${common.button} ${common.primary} ${
        className ?? ""
      }`}
      disabled={disabled}
      onClick={() => {
        mutation.mutate({
          title: "New thread",
          agent: preferredAgent,
          workspace: preferredWorkspace,
        });
      }}
    >
      {mutation.isPending ? "Creating…" : "+ New thread"}
    </button>
  );
}
