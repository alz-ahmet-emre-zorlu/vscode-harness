import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Background,
  Controls,
  Edge,
  Handle,
  MarkerType,
  MiniMap,
  Node,
  NodeProps,
  Position,
  ReactFlow,
} from "@xyflow/react";
import type {
  DagNode,
  DagRun,
  DiagnosticsReport,
  ExecutionSummary,
  FalsePositiveReportItem,
  Manifest,
  MemoryEntry,
  MemoryScope,
  PaginatedExecutionsResponse,
  PipelineDefinition,
  RepoToolConfig,
  ScorecardReport,
  TaskQueueItem,
} from "./types";

declare global {
  interface Window {
    __HARNESS_API__?: string;
  }
}

function resolveApiBase(): string {
  if (window.__HARNESS_API__) {
    return window.__HARNESS_API__.replace(/\/$/, "");
  }
  const params = new URLSearchParams(window.location.search);
  const fromQuery = params.get("api");
  if (fromQuery) {
    return fromQuery.replace(/\/$/, "");
  }
  if (window.location.port === "5173") {
    return "";
  }
  if (window.location.protocol === "http:" || window.location.protocol === "https:") {
    return window.location.origin;
  }
  return "http://127.0.0.1:8765";
}

function resolveWsUrl(apiBase: string): string {
  if (!apiBase) {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    return `${proto}//${window.location.host}/ws`;
  }
  return apiBase.replace(/^http/, "ws") + "/ws";
}

interface DagFlowNodeData extends Record<string, unknown> {
  node: DagNode;
  selected: boolean;
}

function ExecutionNodeCard({ data }: NodeProps<Node<DagFlowNodeData>>) {
  const n = data.node;
  const openCount = n.gate_findings?.filter((f) => f.status === "OPEN").length ?? 0;
  const fpCount = n.gate_findings?.filter((f) => f.status === "FALSE_POSITIVE").length ?? 0;
  return (
    <div className={`dag-node status-${n.status} ${data.selected ? "selected" : ""}`}>
      <Handle type="target" position={Position.Left} />
      <div className="node-meta">
        <span>{n.repo}</span>
        <span>{n.status}</span>
      </div>
      <div className="node-title">{n.title}</div>
      <div className="node-sub">
        Retries: {n.retries}/{n.max_retries} · Tokens:{" "}
        {n.token_usage.input + n.token_usage.output}
      </div>
      {(openCount > 0 || fpCount > 0) && (
        <div className="node-sub" style={{ marginTop: 4 }}>
          {openCount > 0 && <span className="badge OPEN">{openCount} open</span>}{" "}
          {fpCount > 0 && <span className="badge FALSE_POSITIVE">{fpCount} FP</span>}
        </div>
      )}
      <Handle type="source" position={Position.Right} />
    </div>
  );
}

interface ArchFlowNodeData extends Record<string, unknown> {
  label: string;
  stack: string;
  role: string;
  activeCount: number;
}

function ArchitectureNodeCard({ data }: NodeProps<Node<ArchFlowNodeData>>) {
  return (
    <div className={`dag-node ${data.activeCount > 0 ? "status-RUNNING" : "status-DONE"}`}>
      <Handle id="in-left" type="target" position={Position.Left} />
      <Handle id="in-top" type="target" position={Position.Top} />
      <Handle id="out-top" type="source" position={Position.Top} />
      <Handle id="in-bottom" type="target" position={Position.Bottom} />
      <Handle id="out-bottom" type="source" position={Position.Bottom} />
      <div className="node-meta">
        <span>{data.role}</span>
        <span>{data.activeCount > 0 ? `${data.activeCount} active` : "ready"}</span>
      </div>
      <div className="node-title">{data.label}</div>
      <div className="node-sub">{data.stack}</div>
      <Handle id="out-right" type="source" position={Position.Right} />
    </div>
  );
}

function computeArchitectureLayout(
  manifest: Manifest,
  activeByRepo: Map<string, number>
): { flowNodes: Node[]; flowEdges: Edge[] } {
  const repoEntries = Object.entries(manifest.repos);
  const dbEntries = Object.entries(manifest.databases);
  const posMap: Record<string, { x: number; y: number }> = {};
  const REPO_Y = 260;
  const TOP_Y = 40;
  const BOTTOM_Y = 480;

  const nodes: Node[] = repoEntries.map(([key, cfg], idx) => {
    const pos = { x: 60 + idx * 420, y: REPO_Y };
    posMap[key] = pos;
    return {
      id: key,
      type: "archNode",
      position: pos,
      data: {
        label: cfg.label,
        stack: cfg.stack,
        role: key.toUpperCase(),
        activeCount: activeByRepo.get(key) ?? 0,
      },
    };
  });

  const slotCounts = new Map<number, number>();
  let fallbackDbIdx = 0;

  for (const [key, cfg] of dbEntries) {
    const id = `db.${key}`;
    const connectedRepos = manifest.contracts
      .filter((c) => c.from === id || c.to === id)
      .map((c) => (c.from === id ? c.to : c.from))
      .filter((target) => posMap[target]);

    let x: number;
    let y: number;
    if (connectedRepos.length > 0) {
      const avgX =
        connectedRepos.reduce((sum, rk) => sum + posMap[rk].x, 0) / connectedRepos.length;
      const anchorSlot = Math.round((avgX - 60) / 420);
      const count = slotCounts.get(anchorSlot) ?? 0;
      slotCounts.set(anchorSlot, count + 1);
      // First connected store goes directly above anchor repo, second directly below.
      const placeTop = count % 2 === 0;
      const horizTier = Math.floor(count / 2);
      const offsetX = horizTier === 0 ? 0 : (horizTier % 2 === 1 ? 1 : -1) * Math.ceil(horizTier / 2) * 260;
      x = avgX + offsetX;
      y = placeTop ? TOP_Y : BOTTOM_Y;
    } else {
      x = 60 + fallbackDbIdx * 300;
      y = BOTTOM_Y;
      fallbackDbIdx += 1;
    }

    posMap[id] = { x, y };
    nodes.push({
      id,
      type: "archNode",
      position: { x, y },
      data: {
        label: cfg.label,
        stack: cfg.role,
        role: "DEP",
        activeCount: activeByRepo.get(id) ?? 0,
      },
    });
  }

  const edges: Edge[] = manifest.contracts.map((c, idx) => {
    const srcPos = posMap[c.from];
    const tgtPos = posMap[c.to];
    let sourceHandle = "out-right";
    let targetHandle = "in-left";
    if (srcPos && tgtPos) {
      const dy = tgtPos.y - srcPos.y;
      if (dy > 80) {
        sourceHandle = "out-bottom";
        targetHandle = "in-top";
      } else if (dy < -80) {
        sourceHandle = "out-top";
        targetHandle = "in-bottom";
      }
    }
    return {
      id: `contract-${idx}`,
      type: "smoothstep",
      source: c.from,
      target: c.to,
      sourceHandle,
      targetHandle,
      label: c.description,
      animated: true,
      markerEnd: { type: MarkerType.ArrowClosed },
      labelStyle: { fill: "#e2e8f0", fontSize: 11, fontWeight: 500 },
      labelBgStyle: {
        fill: "#0f172a",
        fillOpacity: 0.94,
        stroke: "#334155",
        strokeWidth: 1,
      },
      labelBgPadding: [8, 4] as [number, number],
      labelBgBorderRadius: 6,
    };
  });

  return { flowNodes: nodes, flowEdges: edges };
}

const nodeTypes = {
  dagNode: ExecutionNodeCard,
  archNode: ArchitectureNodeCard,
};

/**
 * Snake/wrapped DAG grid (3 columns per band) so 6+ nodes stay large & readable.
 */
function computeDagPositions(nodes: DagNode[]): Record<string, { x: number; y: number }> {
  const depthMap = new Map<string, number>();
  const byId = new Map(nodes.map((n) => [n.id, n]));

  const getDepth = (id: string, seen = new Set<string>()): number => {
    if (depthMap.has(id)) return depthMap.get(id)!;
    if (seen.has(id)) return 0;
    seen.add(id);
    const node = byId.get(id);
    if (!node || node.depends_on.length === 0) {
      depthMap.set(id, 0);
      return 0;
    }
    const d = 1 + Math.max(...node.depends_on.map((dep) => getDepth(dep, seen)));
    depthMap.set(id, d);
    return d;
  };

  nodes.forEach((n) => getDepth(n.id));
  const colsPerRow = 3;
  const bandLaneCounts = new Map<string, number>();
  const positions: Record<string, { x: number; y: number }> = {};

  for (const n of nodes) {
    const depth = depthMap.get(n.id) ?? 0;
    const band = Math.floor(depth / colsPerRow);
    const colInBand = depth % colsPerRow;
    const laneKey = `${band}:${colInBand}`;
    const laneIdx = bandLaneCounts.get(laneKey) ?? 0;
    bandLaneCounts.set(laneKey, laneIdx + 1);

    positions[n.id] = {
      x: 50 + colInBand * 300,
      y: 50 + band * 175 + laneIdx * 130,
    };
  }
  return positions;
}

export function App() {
  const apiBase = useMemo(() => resolveApiBase(), []);
  const [layer, setLayer] = useState<"execution" | "architecture" | "pipelines" | "executions" | "scorecard" | "diagnostics">("execution");
  const [drawerTab, setDrawerTab] = useState<"inspector" | "fp" | "memory" | "project">("inspector");
  const [manifest, setManifest] = useState<Manifest | null>(null);
  const [runs, setRuns] = useState<DagRun[]>([]);
  const [selectedRunId, setSelectedRunId] = useState<string>("");
  const [selectedNodeId, setSelectedNodeId] = useState<string>("");
  const [wsConnected, setWsConnected] = useState(false);
  const [memorySync, setMemorySync] = useState<{ mode: string; pending_sync: number }>({
    mode: "unknown",
    pending_sync: 0,
  });

  const [newTaskGoal, setNewTaskGoal] = useState("");
  const [taskNotice, setTaskNotice] = useState("");
  const [taskQueue, setTaskQueue] = useState<TaskQueueItem[]>([]);
  const [overridePrompt, setOverridePrompt] = useState("");
  const [onDemandLogs, setOnDemandLogs] = useState<string[] | null>(null);

  const [pipelines, setPipelines] = useState<PipelineDefinition[]>([]);
  const [pipelineSearch, setPipelineSearch] = useState("");
  const [newPipeName, setNewPipeName] = useState("");
  const [newPipeGoal, setNewPipeGoal] = useState("");
  const [blueprintVars, setBlueprintVars] = useState<Record<string, Record<string, string>>>({});
  const [saveBpName, setSaveBpName] = useState("");
  const [chatImportText, setChatImportText] = useState("");
  const [importNotice, setImportNotice] = useState("");
  const [scorecard, setScorecard] = useState<ScorecardReport | null>(null);

  const [executions, setExecutions] = useState<PaginatedExecutionsResponse>({
    items: [],
    total: 0,
    page: 1,
    page_size: 10,
    total_pages: 1,
  });
  const [execStatus, setExecStatus] = useState("all");
  const [execPipelineId, setExecPipelineId] = useState("all");
  const [execPage, setExecPage] = useState(1);
  const [execPageSize, setExecPageSize] = useState(10);

  const [repoEdits, setRepoEdits] = useState<
    Record<string, { devUrl: string; sonar: RepoToolConfig; fortify: RepoToolConfig }>
  >({});
  const [repoNotice, setRepoNotice] = useState("");
  const [scanPathsText, setScanPathsText] = useState("");
  const [discoveredCandidates, setDiscoveredCandidates] = useState<
    Array<{
      selected: boolean;
      key: string;
      config: Record<string, unknown>;
      evidence: string[];
    }>
  >([]);
  const [replaceExistingRepos, setReplaceExistingRepos] = useState(false);
  const [diagnostics, setDiagnostics] = useState<DiagnosticsReport | null>(null);

  const [projName, setProjName] = useState("");
  const [projType, setProjType] = useState("enterprise-ai-platform");
  const [projDesc, setProjDesc] = useState("");
  const [projBizDesc, setProjBizDesc] = useState("");
  const [projTagsText, setProjTagsText] = useState("");
  const [projCustom, setProjCustom] = useState("");
  const [tplRepo, setTplRepo] = useState(
    "[repo:{repo}]\nAmaç: ...\nKabul: build/test geçsin, konsol/HTTP hatası 0 olsun.\nSınır: Diğer repolara dokunma."
  );
  const [tplGroup, setTplGroup] = useState(
    "[group:{group}]\nAmaç: ...\nKabul: kontrat ve testler geçsin, Sonar Major+ 0 olsun.\nSınır: İlgisiz repolara dokunma."
  );
  const [tplProject, setTplProject] = useState(
    "[project]\nAmaç: ...\nKabul: uçtan uca akış + browser + Sonar/Fortify gate geçsin.\nSınır: Mevcut auth/chat akışı bozulmasın."
  );
  const [projNotice, setProjNotice] = useState("");

  const [depKey, setDepKey] = useState("");
  const [depLabel, setDepLabel] = useState("");
  const [depRepo, setDepRepo] = useState("");
  const [depDesc, setDepDesc] = useState("");
  const [depNotice, setDepNotice] = useState("");

  const [toolFilterCat, setToolFilterCat] = useState<"all" | "sonar" | "fortify" | "standards" | "jira" | "other">("all");
  const [toolSearch, setToolSearch] = useState("");

  const [memories, setMemories] = useState<MemoryEntry[]>([]);
  const [memoryScope, setMemoryScope] = useState<MemoryScope>("all");
  const [memoryNotice, setMemoryNotice] = useState("");
  const [newMemScope, setNewMemScope] = useState<MemoryScope>("project");
  const [newMemTitle, setNewMemTitle] = useState("");
  const [newMemContent, setNewMemContent] = useState("");

  const [falsePositives, setFalsePositives] = useState<FalsePositiveReportItem[]>([]);
  const [fpRepo, setFpRepo] = useState("all");
  const [fpTool, setFpTool] = useState("all");
  const [fpType, setFpType] = useState("all");
  const [fpSearch, setFpSearch] = useState("");

  const activeRun = useMemo(
    () => runs.find((r) => r.id === selectedRunId) ?? runs[0] ?? null,
    [runs, selectedRunId]
  );

  const selectedNode = useMemo(
    () => activeRun?.nodes.find((n) => n.id === selectedNodeId) ?? activeRun?.nodes[0] ?? null,
    [activeRun, selectedNodeId]
  );

  const repoKeys = useMemo(() => Object.keys(manifest?.repos ?? {}), [manifest]);

  const fetchHealth = useCallback(async () => {
    const res = await fetch(`${apiBase}/api/health`);
    if (res.ok) {
      const h = await res.json();
      setMemorySync(
        h.memory_sync ?? { mode: h.memory_backend ?? "unknown", pending_sync: 0 }
      );
    }
  }, [apiBase]);

  const fetchMemories = useCallback(
    async (scope: MemoryScope) => {
      const qs = scope === "all" ? "" : `?scope=${encodeURIComponent(scope)}`;
      const res = await fetch(`${apiBase}/api/memory${qs}`);
      if (res.ok) setMemories(await res.json());
    },
    [apiBase]
  );

  const fetchFalsePositives = useCallback(async () => {
    const params = new URLSearchParams();
    if (fpRepo !== "all") params.set("repo", fpRepo);
    if (fpTool !== "all") params.set("tool", fpTool);
    if (fpType !== "all") params.set("finding_type", fpType);
    if (fpSearch.trim()) params.set("q", fpSearch.trim());
    const res = await fetch(`${apiBase}/api/reports/false-positives?${params.toString()}`);
    if (res.ok) setFalsePositives(await res.json());
  }, [apiBase, fpRepo, fpTool, fpType, fpSearch]);

  const fetchPipelines = useCallback(
    async (q = pipelineSearch) => {
      const qs = q.trim() ? `?q=${encodeURIComponent(q.trim())}` : "";
      const res = await fetch(`${apiBase}/api/pipelines${qs}`);
      if (res.ok) setPipelines(await res.json());
    },
    [apiBase, pipelineSearch]
  );

  const fetchExecutions = useCallback(async () => {
    const params = new URLSearchParams({
      status: execStatus,
      page: String(execPage),
      page_size: String(execPageSize),
    });
    if (execPipelineId !== "all") params.set("pipeline_id", execPipelineId);
    const res = await fetch(`${apiBase}/api/executions?${params.toString()}`);
    if (res.ok) setExecutions(await res.json());
  }, [apiBase, execPage, execPageSize, execPipelineId, execStatus]);

  const fetchNodeLogs = useCallback(
    async (runId: string, nodeId: string) => {
      const res = await fetch(`${apiBase}/api/runs/${runId}/nodes/${nodeId}/logs`);
      if (res.ok) {
        const data = await res.json();
        setOnDemandLogs(data.logs ?? []);
      }
    },
    [apiBase]
  );

  const fetchDiagnostics = useCallback(async () => {
    const res = await fetch(`${apiBase}/api/diagnostics`);
    if (res.ok) setDiagnostics(await res.json());
  }, [apiBase]);

  const fetchTaskQueue = useCallback(async () => {
    const res = await fetch(`${apiBase}/api/tasks/queue`);
    if (res.ok) setTaskQueue(await res.json());
  }, [apiBase]);

  const fetchScorecard = useCallback(async () => {
    const res = await fetch(`${apiBase}/api/metrics/scorecard`);
    if (res.ok) setScorecard(await res.json());
  }, [apiBase]);

  useEffect(() => {
    (async () => {
      try {
        await fetchHealth();
        await fetchTaskQueue();
        const [manifestRes, runsRes] = await Promise.all([
          fetch(`${apiBase}/api/manifest`),
          fetch(`${apiBase}/api/runs`),
        ]);
        if (manifestRes.ok) setManifest(await manifestRes.json());
        if (runsRes.ok) {
          const list: DagRun[] = await runsRes.json();
          setRuns(list);
          if (list.length > 0) setSelectedRunId(list[0].id);
        }
      } catch {
        // Backend may still be booting.
      }
    })();
  }, [apiBase, fetchHealth, fetchTaskQueue]);

  useEffect(() => {
    if (!manifest) return;
    setProjName(manifest.project.name ?? "");
    setProjType(manifest.project.projectType ?? "multi-repo-app");
    setProjDesc(manifest.project.description ?? "");
    setProjBizDesc(manifest.project.businessDescription ?? "");
    setProjTagsText((manifest.project.tags ?? []).join(", "));
    setProjCustom(manifest.project.customInstructions ?? "");
    if (manifest.project.taskTemplates) {
      setTplRepo(manifest.project.taskTemplates.repo);
      setTplGroup(manifest.project.taskTemplates.group);
      setTplProject(manifest.project.taskTemplates.project);
    }

    const nextRepoEdits: Record<
      string,
      { devUrl: string; sonar: RepoToolConfig; fortify: RepoToolConfig }
    > = {};
    for (const [k, cfg] of Object.entries(manifest.repos ?? {})) {
      nextRepoEdits[k] = {
        devUrl: cfg.devUrl ?? "",
        sonar: cfg.sonar ?? {
          enabled: true,
          url: "",
          projectKey: "",
          scope: "changed_files_only",
          maxIssuesPerPass: 10,
        },
        fortify: cfg.fortify ?? {
          enabled: true,
          url: "",
          projectKey: "",
          scope: "changed_files_only",
          maxIssuesPerPass: 10,
        },
      };
    }
    setRepoEdits(nextRepoEdits);
  }, [manifest]);

  useEffect(() => {
    fetchPipelines(pipelineSearch).catch(() => {});
  }, [fetchPipelines, pipelineSearch]);

  useEffect(() => {
    fetchExecutions().catch(() => {});
    fetchScorecard().catch(() => {});
  }, [fetchExecutions, fetchScorecard, runs]);

  useEffect(() => {
    fetchMemories(memoryScope).catch(() => {});
  }, [fetchMemories, memoryScope]);

  useEffect(() => {
    fetchFalsePositives().catch(() => {});
  }, [fetchFalsePositives, runs]);

  useEffect(() => {
    fetchDiagnostics().catch(() => {});
  }, [fetchDiagnostics, manifest]);

  useEffect(() => {
    const ws = new WebSocket(resolveWsUrl(apiBase));
    ws.onopen = () => setWsConnected(true);
    ws.onclose = () => setWsConnected(false);
    ws.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data);
        if (msg.type === "GRAPH_UPDATE" && msg.payload?.id) {
          const updated: DagRun = msg.payload;
          setRuns((prev) => {
            const idx = prev.findIndex((r) => r.id === updated.id);
            if (idx === -1) return [updated, ...prev];
            const copy = [...prev];
            copy[idx] = updated;
            return copy;
          });
          setSelectedRunId((cur) => cur || updated.id);
        } else if (msg.type === "MEMORY_UPDATE") {
          fetchMemories(memoryScope).catch(() => {});
          fetchHealth().catch(() => {});
        } else if (msg.type === "MANIFEST_UPDATE") {
          setManifest(msg.payload);
        } else if (msg.type === "DIAGNOSTICS_UPDATE") {
          fetchDiagnostics().catch(() => {});
        } else if (msg.type === "QUEUE_UPDATE" && Array.isArray(msg.payload)) {
          setTaskQueue(msg.payload);
        } else if (msg.type === "TASK_REQUESTED") {
          fetchTaskQueue().catch(() => {});
        }
      } catch {
        // Ignore malformed events.
      }
    };
    return () => ws.close();
  }, [apiBase, fetchHealth, fetchMemories, fetchTaskQueue, memoryScope]);

  const { flowNodes, flowEdges } = useMemo(() => {
    if (layer === "architecture" && manifest) {
      const activeByRepo = new Map<string, number>();
      for (const n of activeRun?.nodes ?? []) {
        if (n.status === "RUNNING" || n.status === "VERIFYING" || n.status === "RETRYING") {
          activeByRepo.set(n.repo, (activeByRepo.get(n.repo) ?? 0) + 1);
        }
      }
      return computeArchitectureLayout(manifest, activeByRepo);
    }

    if (!activeRun) {
      return { flowNodes: [], flowEdges: [] };
    }
    const pos = computeDagPositions(activeRun.nodes);
    const nodes: Node[] = activeRun.nodes.map((n) => ({
      id: n.id,
      type: "dagNode",
      position: pos[n.id] ?? { x: 60, y: 60 },
      data: { node: n, selected: selectedNode?.id === n.id },
    }));
    const edges: Edge[] = activeRun.edges.map((e) => ({
      id: e.id,
      source: e.source,
      target: e.target,
      label: e.label,
      animated: activeRun.status === "RUNNING",
      markerEnd: { type: MarkerType.ArrowClosed },
    }));
    return { flowNodes: nodes, flowEdges: edges };
  }, [activeRun, layer, manifest, selectedNode?.id]);

  async function cancelQueuedTask(taskId: string) {
    const res = await fetch(`${apiBase}/api/tasks/queue/${encodeURIComponent(taskId)}`, {
      method: "DELETE",
    });
    if (res.ok) {
      fetchTaskQueue().catch(() => {});
    }
  }

  async function queueTaskToVsCode() {
    if (!newTaskGoal.trim()) return;
    const res = await fetch(`${apiBase}/api/tasks/queue`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ goal: newTaskGoal.trim(), source: "ui" }),
    });
    if (res.ok) {
      setNewTaskGoal("");
      setTaskNotice("Sent to VS Code (@harness)");
      setTimeout(() => setTaskNotice(""), 3000);
    }
  }

  async function syncMemoryNow() {
    const res = await fetch(`${apiBase}/api/memory/sync`, { method: "POST" });
    if (res.ok) {
      const stats = await res.json();
      setMemorySync({ mode: stats.mode, pending_sync: stats.pending_sync });
    }
  }

  async function togglePause() {
    if (!activeRun) return;
    if (activeRun.status === "PLANNED") {
      await startPlannedRun(activeRun.id);
      return;
    }
    const action = activeRun.paused ? "resume" : "pause";
    const res = await fetch(`${apiBase}/api/runs/${activeRun.id}/${action}`, { method: "POST" });
    if (res.ok) {
      const updated: DagRun = await res.json();
      setRuns((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
    }
  }

  async function startPlannedRun(runId: string) {
    const res = await fetch(`${apiBase}/api/runs/${runId}/start`, { method: "POST" });
    if (res.ok) {
      const updated: DagRun = await res.json();
      setRuns((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
      setTaskNotice(`Started planned run ${runId}`);
      setTimeout(() => setTaskNotice(""), 3000);
    }
  }

  async function copyHandoffPrompt(runId: string) {
    const res = await fetch(`${apiBase}/api/runs/${runId}/handoff`);
    if (res.ok) {
      const data = await res.json();
      await navigator.clipboard?.writeText(data.prompt ?? "").catch(() => {});
      setTaskNotice(`Copied Copilot Agent Handoff prompt (${runId})`);
      setTimeout(() => setTaskNotice(""), 4000);
    }
  }

  async function instantiateBlueprint(pipelineId: string) {
    const vars = blueprintVars[pipelineId] ?? {};
    const res = await fetch(`${apiBase}/api/pipelines/${encodeURIComponent(pipelineId)}/instantiate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ variables: vars, initial_status: "PLANNED" }),
    });
    if (res.ok) {
      const created: DagRun = await res.json();
      setRuns((prev) => [created, ...prev]);
      setSelectedRunId(created.id);
      setLayer("execution");
      setTaskNotice(`Blueprint instantiated -> PLANNED (${created.id})`);
      setTimeout(() => setTaskNotice(""), 3500);
    }
  }

  async function saveActiveRunAsBlueprint() {
    if (!activeRun) return;
    const res = await fetch(`${apiBase}/api/runs/${activeRun.id}/save-blueprint`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: saveBpName.trim() || `Blueprint: ${activeRun.goal.slice(0, 32)}`,
      }),
    });
    if (res.ok) {
      setSaveBpName("");
      fetchPipelines(pipelineSearch).catch(() => {});
      setTaskNotice("Saved run as Factory Blueprint");
      setTimeout(() => setTaskNotice(""), 3000);
    }
  }

  async function queueExistingPlannedRun(runId: string, goal: string) {
    const res = await fetch(`${apiBase}/api/tasks/queue`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ goal, source: "ui", run_id: runId }),
    });
    if (res.ok) {
      fetchTaskQueue().catch(() => {});
      setTaskNotice(`Queued planned run ${runId} in FIFO`);
      setTimeout(() => setTaskNotice(""), 3000);
    }
  }

  async function retryNode() {
    if (!activeRun || !selectedNode) return;
    const res = await fetch(
      `${apiBase}/api/runs/${activeRun.id}/nodes/${selectedNode.id}/override`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          prompt: overridePrompt.trim() || "Retry current step with fresh verification",
          resume: true,
        }),
      }
    );
    if (res.ok) {
      const updated: DagRun = await res.json();
      setRuns((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
      setOverridePrompt("");
    }
  }

  async function createPipeline() {
    if (!newPipeName.trim()) return;
    const res = await fetch(`${apiBase}/api/pipelines`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: newPipeName.trim(),
        default_goal: newPipeGoal.trim() || newPipeName.trim(),
        repos: repoKeys,
        tags: ["custom"],
        pinned: false,
      }),
    });
    if (res.ok) {
      setNewPipeName("");
      setNewPipeGoal("");
      fetchPipelines(pipelineSearch).catch(() => {});
    }
  }

  async function togglePinPipeline(id: string) {
    const res = await fetch(`${apiBase}/api/pipelines/${id}/pin`, { method: "POST" });
    if (res.ok) {
      fetchPipelines(pipelineSearch).catch(() => {});
    }
  }

  async function openPipelineLatest(p: PipelineDefinition) {
    const match = runs.find((r) => r.pipeline_id === p.id);
    if (match) {
      setSelectedRunId(match.id);
      setLayer("execution");
      setDrawerTab("inspector");
      return;
    }
    if (p.default_goal) {
      await fetch(`${apiBase}/api/tasks/queue`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ goal: p.default_goal, source: "ui" }),
      });
      setTaskNotice(`Queued pipeline "${p.name}" to VS Code`);
      setTimeout(() => setTaskNotice(""), 3000);
    }
  }

  async function openExecution(exec: ExecutionSummary) {
    setSelectedRunId(exec.id);
    const res = await fetch(`${apiBase}/api/runs/${exec.id}`);
    if (res.ok) {
      const full: DagRun = await res.json();
      setRuns((prev) => {
        const idx = prev.findIndex((r) => r.id === full.id);
        if (idx === -1) return [full, ...prev];
        const copy = [...prev];
        copy[idx] = full;
        return copy;
      });
      if (full.nodes[0]) {
        setSelectedNodeId(full.nodes[0].id);
        fetchNodeLogs(full.id, full.nodes[0].id).catch(() => {});
      }
    }
    setLayer("execution");
    setDrawerTab("inspector");
  }

  async function saveRepoSettings(repoKey: string) {
    const edit = repoEdits[repoKey];
    if (!edit) return;
    const res = await fetch(`${apiBase}/api/manifest/repos/${repoKey}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(edit),
    });
    if (res.ok) {
      setManifest(await res.json());
      setRepoNotice(`Saved ${repoKey}`);
      setTimeout(() => setRepoNotice(""), 2500);
    }
  }

  async function extractRepoCriticalInfo() {
    const res = await fetch(`${apiBase}/api/manifest/repos/extract`, { method: "POST" });
    if (res.ok) {
      setManifest(await res.json());
      setRepoNotice("Extracted repo configs");
      setTimeout(() => setRepoNotice(""), 2500);
    }
  }

  async function scanParentFolders() {
    const rawPaths = scanPathsText
      .split(/[\n,]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    const fallbackFolders = diagnostics?.vscode.heartbeat?.workspace_folders ?? [];
    const paths = rawPaths.length > 0 ? rawPaths : fallbackFolders;
    if (paths.length === 0) {
      setRepoNotice("Enter parent or repo path(s) to scan");
      return;
    }
    const res = await fetch(`${apiBase}/api/manifest/discover`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ paths, scan_children: true }),
    });
    if (res.ok) {
      const data = await res.json();
      setDiscoveredCandidates(
        (data.repos ?? []).map(
          (r: { suggested_key: string; config: Record<string, unknown>; evidence: string[] }) => ({
            selected: true,
            key: r.suggested_key,
            config: r.config,
            evidence: r.evidence ?? [],
          })
        )
      );
      setRepoNotice(`Found ${(data.repos ?? []).length} candidate(s)`);
    }
  }

  async function applySelectedRepos() {
    const reposPayload: Record<string, Record<string, unknown>> = {};
    for (const c of discoveredCandidates) {
      if (c.selected && c.key.trim()) {
        reposPayload[c.key.trim()] = c.config;
      }
    }
    if (Object.keys(reposPayload).length === 0) {
      setRepoNotice("Select at least one repo");
      return;
    }
    const res = await fetch(`${apiBase}/api/manifest/apply`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ repos: reposPayload, replace_existing: replaceExistingRepos }),
    });
    if (res.ok) {
      setManifest(await res.json());
      setDiscoveredCandidates([]);
      setRepoNotice(`Applied ${Object.keys(reposPayload).length} repo(s)`);
      setTimeout(() => setRepoNotice(""), 3000);
    }
  }

  async function removeManifestRepo(repoKey: string) {
    const res = await fetch(`${apiBase}/api/manifest/repos/${encodeURIComponent(repoKey)}`, {
      method: "DELETE",
    });
    if (res.ok) {
      setManifest(await res.json());
      setRepoNotice(`Removed ${repoKey}`);
      setTimeout(() => setRepoNotice(""), 2500);
    }
  }

  function applyTaskTemplate(kind: "project" | "group" | "repo") {
    const firstRepo = repoKeys[0] ?? "ui";
    const groupRepos = repoKeys.slice(0, 2).join("+") || "core+bff";
    const configured = manifest?.project?.taskTemplates;
    if (kind === "repo") {
      const raw = configured?.repo ?? tplRepo;
      setNewTaskGoal(raw.replaceAll("{repo}", firstRepo));
    } else if (kind === "group") {
      const raw = configured?.group ?? tplGroup;
      setNewTaskGoal(raw.replaceAll("{group}", groupRepos));
    } else {
      setNewTaskGoal(configured?.project ?? tplProject);
    }
  }

  async function importChatHistory() {
    if (!chatImportText.trim()) return;
    let body: Record<string, unknown> = { transcript: chatImportText.trim() };
    try {
      const maybeJson = JSON.parse(chatImportText);
      if (maybeJson && Array.isArray(maybeJson.requests)) {
        body = { exported_chat_json: maybeJson };
      } else if (
        maybeJson &&
        (Array.isArray(maybeJson.memories) ||
          Array.isArray(maybeJson.pipelines) ||
          (maybeJson.databases && typeof maybeJson.databases === "object") ||
          Array.isArray(maybeJson.contracts))
      ) {
        body = {
          memories: Array.isArray(maybeJson.memories) ? maybeJson.memories : [],
          pipelines: Array.isArray(maybeJson.pipelines) ? maybeJson.pipelines : [],
          databases:
            maybeJson.databases && typeof maybeJson.databases === "object"
              ? maybeJson.databases
              : {},
          contracts: Array.isArray(maybeJson.contracts) ? maybeJson.contracts : [],
        };
      }
    } catch {
      // Plain text / markdown transcript.
    }
    const res = await fetch(`${apiBase}/api/history/import`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (res.ok) {
      const data = await res.json();
      setChatImportText("");
      setImportNotice(
        `Imported ${data.memories_saved} memory + ${data.pipelines_created} pipeline` +
          (data.dependencies_added ? ` + ${data.dependencies_added} dep` : "")
      );
      fetchPipelines(pipelineSearch).catch(() => {});
      fetchMemories(memoryScope).catch(() => {});
      setTimeout(() => setImportNotice(""), 4000);
    }
  }

  async function saveProjectProfile() {
    const tags = projTagsText
      .split(",")
      .map((t) => t.trim())
      .filter(Boolean);
    const res = await fetch(`${apiBase}/api/manifest/project`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: projName.trim() || "project",
        projectType: projType.trim() || "multi-repo-app",
        description: projDesc.trim(),
        businessDescription: projBizDesc.trim(),
        tags,
        customInstructions: projCustom.trim(),
        taskTemplates: {
          repo: tplRepo,
          group: tplGroup,
          project: tplProject,
        },
      }),
    });
    if (res.ok) {
      setManifest(await res.json());
      setProjNotice("Saved");
      setTimeout(() => setProjNotice(""), 2500);
    }
  }

  async function discoverDependenciesNow() {
    setDepNotice("Scanning repos for dependencies...");
    const res = await fetch(`${apiBase}/api/manifest/dependencies/discover`, {
      method: "POST",
    });
    if (res.ok) {
      const data = await res.json();
      setManifest(data.manifest);
      setDepNotice(
        data.added_databases?.length || data.added_contracts
          ? `Added ${data.added_databases?.join(", ") || "contracts"} (+${data.added_contracts} edge)`
          : "No new dependencies detected"
      );
      setTimeout(() => setDepNotice(""), 4000);
    }
  }

  async function addManualDependency() {
    const k = depKey.trim();
    if (!k) return;
    const targets = depRepo
      .split(/[,\s+]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    const res = await fetch(`${apiBase}/api/manifest/dependencies`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        key: k,
        label: depLabel.trim() || k.toUpperCase(),
        role: depDesc.trim() || `${k.toUpperCase()} dependency`,
        connected_repos: targets,
        contract_description: depDesc.trim(),
      }),
    });
    if (res.ok) {
      setManifest(await res.json());
      setDepKey("");
      setDepLabel("");
      setDepDesc("");
      setDepNotice(`Saved dependency ${k}`);
      setTimeout(() => setDepNotice(""), 3000);
    }
  }

  async function removeDependency(key: string) {
    const res = await fetch(`${apiBase}/api/manifest/dependencies/${encodeURIComponent(key)}`, {
      method: "DELETE",
    });
    if (res.ok) {
      setManifest(await res.json());
      setDepNotice(`Removed ${key}`);
      setTimeout(() => setDepNotice(""), 2500);
    }
  }

  async function bootstrapMemoryFromRepos() {
    setMemoryNotice("Scanning repos (AGENTS.md, docs)...");
    const res = await fetch(`${apiBase}/api/memory/bootstrap`, { method: "POST" });
    if (res.ok) {
      const data = await res.json();
      setMemoryNotice(
        `Bootstrapped ${data.memories_saved} memories from ${(data.repos_scanned ?? []).length} repo(s)`
      );
      fetchMemories(memoryScope).catch(() => {});
      fetchHealth().catch(() => {});
      fetchDiagnostics().catch(() => {});
      setTimeout(() => setMemoryNotice(""), 4000);
    } else {
      setMemoryNotice("Bootstrap failed");
    }
  }

  async function submitMemory() {
    if (!newMemTitle.trim() || !newMemContent.trim()) return;
    const res = await fetch(`${apiBase}/api/memory`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        scope: newMemScope,
        title: newMemTitle.trim(),
        content: newMemContent.trim(),
        tags: [],
        source: "manual",
      }),
    });
    if (res.ok) {
      setNewMemTitle("");
      setNewMemContent("");
      fetchMemories(memoryScope).catch(() => {});
      fetchHealth().catch(() => {});
    }
  }

  return (
    <div className="layout">
      <header className="topbar">
        <div className="topbar-left">
          <span className="brand">VS Code Harness</span>
          {manifest?.project?.projectType && (
            <span className="pill">{manifest.project.projectType}</span>
          )}
          <span className={`pill ${wsConnected ? "ok" : ""}`}>
            {wsConnected ? "WS Live" : "WS Disconnected"}
          </span>
          <button
            className={`pill ${memorySync.pending_sync > 0 ? "warn" : ""}`}
            onClick={syncMemoryNow}
            title="Click to sync offline JSON memories to Neo4j"
          >
            Memory: {memorySync.mode}
            {memorySync.pending_sync > 0 ? ` (${memorySync.pending_sync} pending)` : ""}
          </button>
          {activeRun && (
            <span className="pill">
              Run {activeRun.id}: {activeRun.status}
            </span>
          )}
          {taskQueue.filter((t) => t.status === "QUEUED" || t.status === "RUNNING").length > 0 && (
            <span className="pill warn">
              Queue:{" "}
              {taskQueue.filter((t) => t.status === "QUEUED").length} waiting
            </span>
          )}
        </div>

        <div className="topbar-right">
          {runs.length > 0 && (
            <select
              value={activeRun?.id ?? ""}
              onChange={(e) => setSelectedRunId(e.target.value)}
            >
              {runs.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.id} — {r.goal.slice(0, 38)}
                </option>
              ))}
            </select>
          )}
          <button
            className={layer === "execution" ? "active" : ""}
            onClick={() => setLayer("execution")}
          >
            Execution DAG
          </button>
          <button
            className={layer === "architecture" ? "active" : ""}
            onClick={() => setLayer("architecture")}
          >
            Architecture
          </button>
          <button
            className={layer === "pipelines" ? "active" : ""}
            onClick={() => setLayer("pipelines")}
          >
            Pipelines ({pipelines.length})
          </button>
          <button
            className={layer === "executions" ? "active" : ""}
            onClick={() => setLayer("executions")}
          >
            Executions ({executions.total})
          </button>
          <button
            className={layer === "scorecard" ? "active" : ""}
            onClick={() => {
              setLayer("scorecard");
              fetchScorecard().catch(() => {});
            }}
          >
            Scorecard
          </button>
          <button
            className={layer === "diagnostics" ? "active" : ""}
            onClick={() => {
              setLayer("diagnostics");
              fetchDiagnostics().catch(() => {});
            }}
          >
            Diagnostics
          </button>
          {activeRun && (
            <button onClick={togglePause}>
              {activeRun.status === "PLANNED"
                ? "Start Planned Run"
                : activeRun.paused
                  ? "Resume"
                  : "Pause"}
            </button>
          )}
          {activeRun?.status === "PLANNED" && (
            <>
              <button onClick={() => copyHandoffPrompt(activeRun.id)}>
                Copy Agent Handoff
              </button>
              <button onClick={() => queueExistingPlannedRun(activeRun.id, activeRun.goal)}>
                Queue FIFO
              </button>
            </>
          )}
          <button
            className={drawerTab === "inspector" ? "active" : ""}
            onClick={() => setDrawerTab("inspector")}
          >
            Inspector
          </button>
          <button
            className={drawerTab === "fp" ? "active" : ""}
            onClick={() => setDrawerTab("fp")}
          >
            False Positives ({falsePositives.length})
          </button>
          <button
            className={drawerTab === "memory" ? "active" : ""}
            onClick={() => setDrawerTab("memory")}
          >
            Memory ({memories.length})
          </button>
          <button
            className={drawerTab === "project" ? "active" : ""}
            onClick={() => setDrawerTab("project")}
          >
            Project
          </button>
        </div>
      </header>

      <div className="taskbar">
        <textarea
          rows={4}
          placeholder={"New task goal (queues to VS Code @harness Copilot session)...\n[repo:ui]\nAmaç: ...\nKabul: ...\nSınır: ..."}
          value={newTaskGoal}
          onChange={(e) => setNewTaskGoal(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
              queueTaskToVsCode();
            }
          }}
        />
        <div className="taskbar-actions">
          <div className="row">
            <button onClick={() => applyTaskTemplate("repo")}>Template: Repo</button>
            <button onClick={() => applyTaskTemplate("group")}>Template: Group</button>
            <button onClick={() => applyTaskTemplate("project")}>Template: Project</button>
          </div>
          <div className="row">
            {taskNotice && <span className="pill ok">{taskNotice}</span>}
            <button className="active" onClick={queueTaskToVsCode} title="Ctrl/Cmd + Enter">
              Send Task to VS Code
            </button>
          </div>
        </div>
      </div>

      {taskQueue.some((t) => t.status === "QUEUED" || t.status === "RUNNING") && (
        <div
          className="topbar"
          style={{ background: "#0b1324", borderBottom: "1px solid var(--border)", padding: "5px 14px" }}
        >
          <span className="node-sub" style={{ fontWeight: 600 }}>
            FIFO Task Queue:
          </span>
          <div className="row" style={{ flex: 1 }}>
            {taskQueue
              .filter((t) => t.status === "QUEUED" || t.status === "RUNNING")
              .map((t) => (
                <span key={t.id} className={`pill ${t.status === "RUNNING" ? "ok" : "warn"}`}>
                  {t.status}: {t.goal.slice(0, 42)}
                  {t.status === "QUEUED" && (
                    <button
                      type="button"
                      onClick={() => cancelQueuedTask(t.id)}
                      style={{
                        marginLeft: 6,
                        padding: "0 4px",
                        fontSize: 10,
                        border: "none",
                        background: "transparent",
                      }}
                      title="Remove from queue"
                    >
                      ✕
                    </button>
                  )}
                </span>
              ))}
          </div>
        </div>
      )}

      {runs.some((r) => r.status === "RUNNING") && (
        <div className="taskbar" style={{ paddingTop: 4, paddingBottom: 4 }}>
          <span className="node-sub">Active Parallel Runs:</span>
          {runs
            .filter((r) => r.status === "RUNNING")
            .map((r) => (
              <button
                key={r.id}
                className={activeRun?.id === r.id ? "active" : ""}
                onClick={() => {
                  setSelectedRunId(r.id);
                  setLayer("execution");
                }}
              >
                ● {r.id}{" "}
                {r.allowed_repos && r.allowed_repos.length > 0
                  ? `[${r.allowed_repos.join("+")}]`
                  : "[project]"}
              </button>
            ))}
        </div>
      )}

      <div className="main">
        <div className="canvas-wrap">
          {layer === "pipelines" ? (
            <div className="pane-scroll">
              <div className="row" style={{ justifyContent: "space-between" }}>
                <input
                  style={{ minWidth: 280 }}
                  placeholder="Search pipelines by name, repo, or tag..."
                  value={pipelineSearch}
                  onChange={(e) => setPipelineSearch(e.target.value)}
                />
                <div className="row">
                  <input
                    placeholder="New pipeline name..."
                    value={newPipeName}
                    onChange={(e) => setNewPipeName(e.target.value)}
                  />
                  <input
                    placeholder="Default goal..."
                    value={newPipeGoal}
                    onChange={(e) => setNewPipeGoal(e.target.value)}
                  />
                  <button onClick={createPipeline}>Create Pipeline</button>
                </div>
              </div>

              <div className="grid-cards">
                {pipelines.map((p) => (
                  <div
                    key={p.id}
                    className="card col pipeline-card"
                    onClick={() => openPipelineLatest(p)}
                  >
                    <div className="node-meta">
                      <span>{p.repos.join(" -> ") || "workspace"}</span>
                      <button
                        onClick={(e) => {
                          e.stopPropagation();
                          togglePinPipeline(p.id);
                        }}
                        title="Pin favorite to top"
                      >
                        {p.pinned ? "📌 Pinned" : "Pin"}
                      </button>
                    </div>
                    <strong>{p.name}</strong>
                    <span className="node-sub">{p.description || p.default_goal}</span>
                    {p.variables && p.variables.length > 0 && (
                      <div
                        className="col"
                        onClick={(e) => e.stopPropagation()}
                      >
                        {p.variables.map((v) => (
                          <input
                            key={v}
                            placeholder={`{${v}}`}
                            value={blueprintVars[p.id]?.[v] ?? ""}
                            onChange={(e) =>
                              setBlueprintVars((prev) => ({
                                ...prev,
                                [p.id]: { ...(prev[p.id] ?? {}), [v]: e.target.value },
                              }))
                            }
                          />
                        ))}
                      </div>
                    )}
                    <div className="row" style={{ justifyContent: "space-between" }}>
                      <div className="row">
                        {p.nodes_template && p.nodes_template.length > 0 && (
                          <span className="pill ok">
                            Blueprint ({p.nodes_template.length} steps)
                          </span>
                        )}
                        {p.tags.map((t) => (
                          <span key={t} className="pill">
                            {t}
                          </span>
                        ))}
                      </div>
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          instantiateBlueprint(p.id);
                        }}
                      >
                        Instantiate PLANNED
                      </button>
                    </div>
                  </div>
                ))}
              </div>

              <div className="card col">
                <h4 className="section-title">Import VS Code Chat Export (.json / .md) -&gt; Neo4j Memory &amp; Pipelines</h4>
                <div className="row">
                  <input
                    type="file"
                    accept=".json,.md,.txt"
                    onChange={async (e) => {
                      const f = e.target.files?.[0];
                      if (f) setChatImportText(await f.text());
                    }}
                  />
                  <button onClick={importChatHistory}>Extract Memories &amp; Pipelines</button>
                  {importNotice && <span className="pill ok">{importNotice}</span>}
                </div>
                <textarea
                  rows={3}
                  placeholder="Or paste VS Code Chat: Export Chat... JSON or markdown transcript here..."
                  value={chatImportText}
                  onChange={(e) => setChatImportText(e.target.value)}
                />
              </div>
            </div>
          ) : layer === "executions" ? (
            <div className="pane-scroll">
              <div className="row" style={{ justifyContent: "space-between" }}>
                <div className="row">
                  <select
                    value={execStatus}
                    onChange={(e) => {
                      setExecStatus(e.target.value);
                      setExecPage(1);
                    }}
                  >
                    <option value="all">Status: All</option>
                    <option value="planned">Planned</option>
                    <option value="passed">Passed</option>
                    <option value="failed">Failed</option>
                    <option value="running">Running</option>
                    <option value="paused">Paused</option>
                  </select>
                  <select
                    value={execPipelineId}
                    onChange={(e) => {
                      setExecPipelineId(e.target.value);
                      setExecPage(1);
                    }}
                  >
                    <option value="all">Pipeline: All</option>
                    {pipelines.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name}
                      </option>
                    ))}
                  </select>
                  <select
                    value={execPageSize}
                    onChange={(e) => {
                      setExecPageSize(Number(e.target.value));
                      setExecPage(1);
                    }}
                  >
                    <option value={10}>10 / page</option>
                    <option value={15}>15 / page</option>
                  </select>
                </div>

                <div className="row">
                  <button
                    disabled={execPage <= 1}
                    onClick={() => setExecPage((p) => Math.max(1, p - 1))}
                  >
                    Prev
                  </button>
                  <span className="pill">
                    Page {executions.page} / {executions.total_pages} ({executions.total} total)
                  </span>
                  <button
                    disabled={execPage >= executions.total_pages}
                    onClick={() => setExecPage((p) => p + 1)}
                  >
                    Next
                  </button>
                </div>
              </div>

              <table className="exec-table">
                <thead>
                  <tr>
                    <th>ID</th>
                    <th>Pipeline</th>
                    <th>Goal</th>
                    <th>Status</th>
                    <th>Nodes</th>
                    <th>Updated</th>
                  </tr>
                </thead>
                <tbody>
                  {executions.items.length === 0 ? (
                    <tr>
                      <td colSpan={6}>No executions match the current filter.</td>
                    </tr>
                  ) : (
                    executions.items.map((ex) => (
                      <tr
                        key={ex.id}
                        className="clickable"
                        onClick={() => openExecution(ex)}
                      >
                        <td>
                          <code>{ex.id}</code>
                        </td>
                        <td>{ex.pipeline_name || ex.pipeline_id || "-"}</td>
                        <td>{ex.goal}</td>
                        <td>
                          <span className={`badge ${ex.status}`}>{ex.status}</span>
                        </td>
                        <td>
                          {ex.nodes_done}/{ex.nodes_total}
                        </td>
                        <td className="node-sub">
                          {new Date(ex.updated_at).toLocaleString()}
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          ) : layer === "scorecard" ? (
            <div className="pane-scroll">
              <div className="row" style={{ justifyContent: "space-between" }}>
                <strong>Software Factory Scorecard &amp; Model Comparison</strong>
                <button onClick={() => fetchScorecard()}>Refresh Scorecard</button>
              </div>
              {scorecard ? (
                <>
                  <div className="grid-cards">
                    <div className="card col">
                      <span className="node-meta">Run Pass Rate</span>
                      <strong>{scorecard.summary.pass_rate_pct}%</strong>
                      <span className="node-sub">
                        {scorecard.summary.completed} completed · {scorecard.summary.failed} failed ·{" "}
                        {scorecard.summary.planned} planned
                      </span>
                    </div>
                    <div className="card col">
                      <span className="node-meta">First-Pass Nodes (0-Retry)</span>
                      <strong>{scorecard.summary.first_pass_node_rate_pct}%</strong>
                      <span className="node-sub">
                        Total retries: {scorecard.summary.total_retries} · Avg duration:{" "}
                        {scorecard.summary.avg_duration_sec}s
                      </span>
                    </div>
                    <div className="card col">
                      <span className="node-meta">Total Token Usage</span>
                      <strong>
                        {(
                          scorecard.summary.total_input_tokens + scorecard.summary.total_output_tokens
                        ).toLocaleString()}
                      </strong>
                      <span className="node-sub">
                        In: {scorecard.summary.total_input_tokens.toLocaleString()} · Out:{" "}
                        {scorecard.summary.total_output_tokens.toLocaleString()}
                      </span>
                    </div>
                    <div className="card col">
                      <span className="node-meta">Security &amp; Quality Gates</span>
                      <strong>
                        {scorecard.summary.gates_fixed} FIXED / {scorecard.summary.gates_open} OPEN
                      </strong>
                      <span className="node-sub">
                        False positives logged: {scorecard.summary.gates_false_positive}
                      </span>
                    </div>
                  </div>

                  <div className="card col">
                    <h4 className="section-title">Model Performance Comparison</h4>
                    <table className="exec-table">
                      <thead>
                        <tr>
                          <th>Model</th>
                          <th>Nodes</th>
                          <th>Done / Fail</th>
                          <th>First-Pass %</th>
                          <th>Avg Retries</th>
                          <th>Tokens</th>
                        </tr>
                      </thead>
                      <tbody>
                        {scorecard.by_model.length === 0 ? (
                          <tr>
                            <td colSpan={6}>No model metrics recorded yet.</td>
                          </tr>
                        ) : (
                          scorecard.by_model.map((m) => (
                            <tr key={m.model}>
                              <td>
                                <strong>{m.model}</strong>
                              </td>
                              <td>{m.nodes_total}</td>
                              <td>
                                {m.nodes_done} / {m.nodes_failed}
                              </td>
                              <td>{m.first_pass_rate_pct}%</td>
                              <td>{m.avg_retries}</td>
                              <td>{m.total_tokens.toLocaleString()}</td>
                            </tr>
                          ))
                        )}
                      </tbody>
                    </table>
                  </div>

                  <div className="card col">
                    <h4 className="section-title">Per-Repository Reliability &amp; Gates</h4>
                    <table className="exec-table">
                      <thead>
                        <tr>
                          <th>Repo</th>
                          <th>Nodes</th>
                          <th>Pass %</th>
                          <th>Avg Retries</th>
                          <th>Gates (Open/Fixed/FP)</th>
                          <th>Tokens</th>
                        </tr>
                      </thead>
                      <tbody>
                        {scorecard.by_repo.length === 0 ? (
                          <tr>
                            <td colSpan={6}>No repo executions yet.</td>
                          </tr>
                        ) : (
                          scorecard.by_repo.map((r) => (
                            <tr key={r.repo}>
                              <td>
                                <strong>{r.repo}</strong>
                              </td>
                              <td>{r.nodes_total}</td>
                              <td>{r.pass_rate_pct}%</td>
                              <td>{r.avg_retries}</td>
                              <td>
                                {r.gates_open} / {r.gates_fixed} / {r.gates_fp}
                              </td>
                              <td>{r.total_tokens.toLocaleString()}</td>
                            </tr>
                          ))
                        )}
                      </tbody>
                    </table>
                  </div>

                  {scorecard.top_errors.length > 0 && (
                    <div className="card col">
                      <h4 className="section-title">Top Recurring Errors</h4>
                      {scorecard.top_errors.map((err, idx) => (
                        <div key={idx} className="row" style={{ justifyContent: "space-between" }}>
                          <span className="node-sub">{err.message}</span>
                          <span className="badge OPEN">{err.count}x</span>
                        </div>
                      ))}
                    </div>
                  )}
                </>
              ) : (
                <div className="card">Loading scorecard metrics...</div>
              )}
            </div>
          ) : layer === "diagnostics" ? (
            <div className="pane-scroll">
              <div className="row" style={{ justifyContent: "space-between" }}>
                <strong>Environment, MCP, Neo4j &amp; Skills Diagnostics</strong>
                <button onClick={() => fetchDiagnostics()}>Refresh Diagnostics</button>
              </div>

              {diagnostics ? (
                <>
                  <div className="grid-cards">
                    <div className="card col">
                      <div className="node-meta">
                        <span>Backend</span>
                        <span className="badge FIXED">{diagnostics.backend.status}</span>
                      </div>
                      <strong>FastAPI v{diagnostics.backend.version}</strong>
                      <span className="node-sub">{diagnostics.backend.manifest_path}</span>
                    </div>

                    <div className="card col">
                      <div className="node-meta">
                        <span>Neo4j Memory</span>
                        <span
                          className={`badge ${
                            diagnostics.neo4j.mode === "neo4j" ? "FIXED" : "FALSE_POSITIVE"
                          }`}
                        >
                          {diagnostics.neo4j.mode}
                        </span>
                      </div>
                      <strong>
                        {diagnostics.neo4j.configured ? "Configured" : "Not configured (JSON mode)"}
                      </strong>
                      <span className="node-sub">
                        Pending sync: {diagnostics.neo4j.pending_sync}
                      </span>
                    </div>

                    <div className="card col">
                      <div className="node-meta">
                        <span>Playwright Browser</span>
                        <span
                          className={`badge ${
                            diagnostics.playwright.installed ? "FIXED" : "FALSE_POSITIVE"
                          }`}
                        >
                          {diagnostics.playwright.installed ? "INSTALLED" : "MISSING"}
                        </span>
                      </div>
                      <strong>
                        {diagnostics.playwright.installed
                          ? "Headless Chromium inspection ready"
                          : "Install .[browser] extra for UI checks"}
                      </strong>
                    </div>

                    <div className="card col">
                      <div className="node-meta">
                        <span>VS Code Extension</span>
                        <span
                          className={`badge ${
                            diagnostics.vscode.connected ? "FIXED" : "OPEN"
                          }`}
                        >
                          {diagnostics.vscode.connected ? "CONNECTED" : "WAITING"}
                        </span>
                      </div>
                      <strong>
                        Model: {diagnostics.vscode.heartbeat?.copilot_model || "Not reported yet"}
                      </strong>
                      <span className="node-sub">
                        Source: {diagnostics.vscode.heartbeat?.model_source ?? "auto"} · Models:{" "}
                        {diagnostics.vscode.heartbeat?.available_models?.length ?? "-"} · Cap:{" "}
                        {diagnostics.vscode.heartbeat?.max_concurrent_requests ?? "-"}
                      </span>
                    </div>
                  </div>

                  <div className="grid-cards">
                    <div className="card col">
                      <h4 className="section-title">Active Skills &amp; Guidelines</h4>
                      {diagnostics.skills.length === 0 ? (
                        <span className="node-sub">No skills configured in manifest.</span>
                      ) : (
                        diagnostics.skills.map((s, idx) => (
                          <div key={`${s.scope}-${s.path}-${idx}`} className="row">
                            <span className={`badge ${s.exists ? "FIXED" : "OPEN"}`}>
                              {s.exists ? "FOUND" : "MISSING"}
                            </span>
                            <strong>[{s.scope}]</strong>
                            <span>{s.path}</span>
                          </div>
                        ))
                      )}
                    </div>

                    <div className="card col">
                      <h4 className="section-title">Configured Repositories</h4>
                      {diagnostics.repos.map((r) => (
                        <div key={r.key} className="row" style={{ justifyContent: "space-between" }}>
                          <div>
                            <span className={`badge ${r.exists ? "FIXED" : "OPEN"}`}>
                              {r.exists ? "EXISTS" : "MISSING"}
                            </span>{" "}
                            <strong>{r.key}</strong> ({r.devUrl || "no devUrl"})
                          </div>
                          <span className="node-sub">
                            Sonar:{r.sonar_enabled ? r.sonar_scope : "off"} · Fortify:
                            {r.fortify_enabled ? r.fortify_scope : "off"}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>

                  <div className="card col">
                    <h4 className="section-title">Discovered VS Code MCP Tools &amp; Gate Fallbacks</h4>
                    <div className="row">
                      <span
                        className={`pill ${diagnostics.gates_summary.sonar_mcp_active ? "ok" : "warn"}`}
                      >
                        Sonar MCP: {diagnostics.gates_summary.sonar_mcp_active ? "ACTIVE" : "FALLBACK"}
                      </span>
                      <span
                        className={`pill ${diagnostics.gates_summary.fortify_mcp_active ? "ok" : "warn"}`}
                      >
                        Fortify MCP:{" "}
                        {diagnostics.gates_summary.fortify_mcp_active ? "ACTIVE (RO)" : "FALLBACK"}
                      </span>
                      <span
                        className={`pill ${
                          diagnostics.gates_summary.standards_mcp_active ? "ok" : "warn"
                        }`}
                      >
                        Standards MCP:{" "}
                        {diagnostics.gates_summary.standards_mcp_active ? "ACTIVE" : "FALLBACK"}
                      </span>
                      <span
                        className={`pill ${
                          diagnostics.gates_summary.jira_mcp_active ? "ok" : "warn"
                        }`}
                      >
                        Jira MCP:{" "}
                        {diagnostics.gates_summary.jira_mcp_active ? "ACTIVE (RO)" : "SKIPPED"}
                      </span>
                      <span className="pill">
                        Fallback: {diagnostics.gates_summary.fallback_mode}
                      </span>
                    </div>
                    {diagnostics.vscode.heartbeat?.discovered_tools?.length ? (() => {
                      const allTools = diagnostics.vscode.heartbeat.discovered_tools;
                      const knownCats = ["sonar", "fortify", "standards", "jira"];
                      const counts: Record<string, number> = {
                        all: allTools.length,
                        sonar: allTools.filter((t) => t.category === "sonar").length,
                        fortify: allTools.filter((t) => t.category === "fortify").length,
                        standards: allTools.filter((t) => t.category === "standards").length,
                        jira: allTools.filter((t) => t.category === "jira").length,
                        other: allTools.filter((t) => !knownCats.includes(t.category)).length,
                      };
                      const needle = toolSearch.trim().toLowerCase();
                      const filtered = allTools.filter((t) => {
                        const cat = knownCats.includes(t.category) ? t.category : "other";
                        if (toolFilterCat !== "all" && cat !== toolFilterCat) return false;
                        if (!needle) return true;
                        return (
                          t.name.toLowerCase().includes(needle) ||
                          t.description.toLowerCase().includes(needle)
                        );
                      });
                      const groups: Array<"sonar" | "fortify" | "standards" | "jira" | "other"> = [
                        "sonar",
                        "fortify",
                        "standards",
                        "jira",
                        "other",
                      ];
                      return (
                        <div className="col">
                          <div className="row" style={{ justifyContent: "space-between" }}>
                            <div className="row">
                              {(["all", "sonar", "fortify", "standards", "jira", "other"] as const).map(
                                (cat) => (
                                  <button
                                    key={cat}
                                    type="button"
                                    className={`pill ${toolFilterCat === cat ? "active-filter" : ""}`}
                                    onClick={() => setToolFilterCat(cat)}
                                  >
                                    {cat} ({counts[cat]})
                                  </button>
                                )
                              )}
                            </div>
                            <input
                              style={{ width: 220 }}
                              placeholder="Filter tools by name..."
                              value={toolSearch}
                              onChange={(e) => setToolSearch(e.target.value)}
                            />
                          </div>
                          {filtered.length === 0 ? (
                            <span className="node-sub">No tools match the current filter.</span>
                          ) : (
                            groups.map((grp) => {
                              const items = filtered.filter((t) =>
                                grp === "other"
                                  ? !knownCats.includes(t.category)
                                  : t.category === grp
                              );
                              if (items.length === 0) return null;
                              const openByDefault =
                                grp !== "other" || toolFilterCat === "other" || Boolean(needle);
                              return (
                                <details key={grp} className="tool-group" open={openByDefault}>
                                  <summary>
                                    {grp.toUpperCase()} ({items.length})
                                  </summary>
                                  <div className="col">
                                    {items.map((t) => (
                                      <div key={t.name} className="row">
                                        <span className="badge RUNNING">{t.category}</span>
                                        <strong>{t.name}</strong>
                                        <span className="node-sub">{t.description}</span>
                                      </div>
                                    ))}
                                  </div>
                                </details>
                              );
                            })
                          )}
                        </div>
                      );
                    })() : (
                      <span className="node-sub">
                        No VS Code MCP heartbeat received yet. Open VS Code with the extension active
                        or run "Harness: Refresh Diagnostics to Backend".
                      </span>
                    )}
                  </div>
                </>
              ) : (
                <div className="card">Loading diagnostics...</div>
              )}
            </div>
          ) : (
            <ReactFlow
              colorMode="dark"
              nodes={flowNodes}
              edges={flowEdges}
              nodeTypes={nodeTypes}
              fitView
              onNodeClick={(_e, node) => {
                if (layer === "execution") {
                  setSelectedNodeId(node.id);
                  setOnDemandLogs(null);
                  if (activeRun) {
                    fetchNodeLogs(activeRun.id, node.id).catch(() => {});
                  }
                  setDrawerTab("inspector");
                }
              }}
            >
              <Background />
              <Controls />
              <MiniMap pannable zoomable />
            </ReactFlow>
          )}
        </div>

        <aside className="drawer">
          {drawerTab === "inspector" && activeRun && (
            <div className="card col">
              <div className="row" style={{ justifyContent: "space-between" }}>
                <span className="node-sub">
                  Run: <strong>{activeRun.id}</strong>
                  {activeRun.ticket_key ? ` · Ticket: ${activeRun.ticket_key}` : ""}
                </span>
              </div>
              <div className="row">
                <input
                  style={{ flex: 1 }}
                  placeholder="Blueprint name..."
                  value={saveBpName}
                  onChange={(e) => setSaveBpName(e.target.value)}
                />
                <button type="button" onClick={saveActiveRunAsBlueprint}>
                  Save Blueprint
                </button>
              </div>
            </div>
          )}

          {drawerTab === "inspector" &&
            activeRun?.warnings &&
            activeRun.warnings.length > 0 && (
              <div>
                <h4 className="section-title">Run Warnings &amp; Cross-Run Drift</h4>
                <div className="card col">
                  {activeRun.warnings.map((w, idx) => (
                    <span key={idx} className="pill warn" style={{ borderRadius: 6 }}>
                      {w}
                    </span>
                  ))}
                </div>
              </div>
            )}

          {drawerTab === "inspector" &&
            activeRun?.steering_notes &&
            activeRun.steering_notes.length > 0 && (
              <div>
                <h4 className="section-title">Live Steering &amp; Attachments</h4>
                <div className="card col">
                  {activeRun.steering_notes.map((note, idx) => (
                    <span key={idx} className="node-sub">
                      {note}
                    </span>
                  ))}
                </div>
              </div>
            )}

          {drawerTab === "inspector" &&
            (selectedNode ? (
              <>
                <div>
                  <h4 className="section-title">Node Inspector</h4>
                  <div className="card col">
                    <strong>{selectedNode.title}</strong>
                    <span className="node-sub">
                      ID: {selectedNode.id} · Repo: {selectedNode.repo} · Status:{" "}
                      {selectedNode.status}
                    </span>
                    <span className="node-sub">
                      Tokens: {selectedNode.token_usage.input} in /{" "}
                      {selectedNode.token_usage.output} out
                    </span>
                    {selectedNode.description && <div>{selectedNode.description}</div>}
                  </div>
                </div>

                {selectedNode.gate_findings?.length > 0 && (
                  <div>
                    <h4 className="section-title">Security &amp; Quality Gates</h4>
                    <div className="col">
                      {selectedNode.gate_findings.map((f) => (
                        <div key={f.id} className="card col">
                          <div className="node-meta">
                            <span>
                              {f.tool} · {f.severity}
                            </span>
                            <span className={`badge ${f.status}`}>{f.status}</span>
                          </div>
                          <strong>{f.rule_id || f.finding_type}</strong>
                          <div>{f.message}</div>
                          {f.file && (
                            <span className="node-sub">
                              {f.file}
                              {f.line ? `:${f.line}` : ""}
                            </span>
                          )}
                          {f.rationale && (
                            <span className="node-sub">Rationale: {f.rationale}</span>
                          )}
                          {f.url && (
                            <a className="link" href={f.url} target="_blank" rel="noreferrer">
                              {f.url}
                            </a>
                          )}
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                <div>
                  <h4 className="section-title">Manual Override / Retry</h4>
                  <div className="card col">
                    <textarea
                      rows={2}
                      placeholder="Guidance prompt for this node..."
                      value={overridePrompt}
                      onChange={(e) => setOverridePrompt(e.target.value)}
                    />
                    <button onClick={retryNode}>Override &amp; Queue Node</button>
                  </div>
                </div>

                {selectedNode.files_changed.length > 0 && (
                  <div>
                    <h4 className="section-title">Files Changed</h4>
                    <div className="card">
                      {selectedNode.files_changed.map((f) => (
                        <div key={f}>{f}</div>
                      ))}
                    </div>
                  </div>
                )}

                {selectedNode.browser_check && (
                  <div>
                    <h4 className="section-title">Browser Inspection</h4>
                    <div className="card col">
                      <span>
                        Route: {selectedNode.browser_check.route} · OK:{" "}
                        {String(selectedNode.browser_check.ok)}
                      </span>
                      {selectedNode.browser_check.error && (
                        <span>Error: {selectedNode.browser_check.error}</span>
                      )}
                    </div>
                  </div>
                )}

                <div>
                  <div className="row" style={{ justifyContent: "space-between" }}>
                    <h4 className="section-title">Logs (On-Demand)</h4>
                    {activeRun && (
                      <button onClick={() => fetchNodeLogs(activeRun.id, selectedNode.id)}>
                        Load Logs
                      </button>
                    )}
                  </div>
                  <div className="card">
                    <pre className="log-box">
                      {(onDemandLogs ?? selectedNode.logs).length > 0
                        ? (onDemandLogs ?? selectedNode.logs).join("\n")
                        : "No logs yet."}
                    </pre>
                  </div>
                </div>

                {selectedNode.diff && (
                  <div>
                    <h4 className="section-title">Diff Summary</h4>
                    <div className="card">
                      <pre className="log-box diff-box">{selectedNode.diff}</pre>
                    </div>
                  </div>
                )}
              </>
            ) : (
              <div className="card">
                No DAG run loaded yet. Send a task above or run{" "}
                <code>@harness /run &lt;goal&gt;</code> in VS Code Chat.
              </div>
            ))}

          {drawerTab === "fp" && (
            <>
              <div>
                <h4 className="section-title">False Positive Report (Read-Only Audit)</h4>
                <div className="card col">
                  <div className="row">
                    <select value={fpRepo} onChange={(e) => setFpRepo(e.target.value)}>
                      <option value="all">All Repos</option>
                      {repoKeys.map((k) => (
                        <option key={k} value={k}>
                          {k}
                        </option>
                      ))}
                    </select>
                    <select value={fpTool} onChange={(e) => setFpTool(e.target.value)}>
                      <option value="all">All Tools</option>
                      <option value="fortify">Fortify</option>
                      <option value="sonar">Sonar</option>
                    </select>
                    <select value={fpType} onChange={(e) => setFpType(e.target.value)}>
                      <option value="all">All Types</option>
                      <option value="vulnerability">vulnerability</option>
                      <option value="security-hotspot">security-hotspot</option>
                      <option value="code-smell">code-smell</option>
                      <option value="bug">bug</option>
                    </select>
                  </div>
                  <input
                    placeholder="Filter by URL, rule ID, file, or rationale..."
                    value={fpSearch}
                    onChange={(e) => setFpSearch(e.target.value)}
                  />
                </div>
              </div>

              <div className="col">
                {falsePositives.length === 0 ? (
                  <div className="card">No false-positive findings match the current filter.</div>
                ) : (
                  falsePositives.map((fp) => (
                    <div key={`${fp.run_id}-${fp.id}`} className="card col">
                      <div className="node-meta">
                        <span>
                          {fp.repo} · {fp.tool} · {fp.finding_type}
                        </span>
                        <span className="badge FALSE_POSITIVE">{fp.severity}</span>
                      </div>
                      <strong>{fp.rule_id || fp.message}</strong>
                      <div>{fp.message}</div>
                      {fp.file && (
                        <span className="node-sub">
                          {fp.file}
                          {fp.line ? `:${fp.line}` : ""}
                        </span>
                      )}
                      {fp.rationale && <span className="node-sub">Why FP: {fp.rationale}</span>}
                      {fp.url && (
                        <a className="link" href={fp.url} target="_blank" rel="noreferrer">
                          {fp.url}
                        </a>
                      )}
                    </div>
                  ))
                )}
              </div>
            </>
          )}

          {drawerTab === "memory" && (
            <>
              <div>
                <h4 className="section-title">Scoped Memory ({memorySync.mode})</h4>
                <div className="row">
                  <select
                    value={memoryScope}
                    onChange={(e) => setMemoryScope(e.target.value)}
                  >
                    <option value="all">All Scopes</option>
                    <option value="project">project</option>
                    {repoKeys.map((k) => (
                      <option key={k} value={k}>
                        {k}
                      </option>
                    ))}
                  </select>
                  <button onClick={bootstrapMemoryFromRepos}>
                    Scan Repos (AGENTS.md)
                  </button>
                </div>
                {memoryNotice && <span className="node-sub">{memoryNotice}</span>}
              </div>

              <div className="card col">
                <select
                  value={newMemScope}
                  onChange={(e) => setNewMemScope(e.target.value)}
                >
                  <option value="project">project</option>
                  {repoKeys.map((k) => (
                    <option key={k} value={k}>
                      {k}
                    </option>
                  ))}
                </select>
                <input
                  placeholder="Title (e.g. LDAP cookie header)"
                  value={newMemTitle}
                  onChange={(e) => setNewMemTitle(e.target.value)}
                />
                <textarea
                  rows={2}
                  placeholder="Memory note..."
                  value={newMemContent}
                  onChange={(e) => setNewMemContent(e.target.value)}
                />
                <button onClick={submitMemory}>Add Memory</button>
              </div>

              <div className="col">
                {memories.map((m) => (
                  <div key={m.id} className="card col">
                    <div className="node-meta">
                      <span>
                        {m.scope} · {m.source}
                      </span>
                      <span>{m.synced_to_neo4j ? "neo4j" : "json-queued"}</span>
                    </div>
                    <strong>{m.title}</strong>
                    <div>{m.content}</div>
                  </div>
                ))}
              </div>
            </>
          )}

          {drawerTab === "project" && (
            <>
              <div>
                <h4 className="section-title">Project Type &amp; Business Profile</h4>
                <div className="card col">
                  <label className="node-sub">Project Name</label>
                  <input
                    value={projName}
                    onChange={(e) => setProjName(e.target.value)}
                    placeholder="enterprise-ai-platform"
                  />

                  <label className="node-sub">Project Type</label>
                  <input
                    list="project-type-presets"
                    value={projType}
                    onChange={(e) => setProjType(e.target.value)}
                    placeholder="enterprise-ai-platform"
                  />
                  <datalist id="project-type-presets">
                    <option value="enterprise-ai-platform" />
                    <option value="single-repo-app" />
                    <option value="microservices" />
                    <option value="internal-portal" />
                  </datalist>

                  <label className="node-sub">Business Description</label>
                  <textarea
                    rows={3}
                    value={projBizDesc}
                    onChange={(e) => setProjBizDesc(e.target.value)}
                    placeholder="What does this product do for the business?"
                  />

                  <label className="node-sub">Technical Summary</label>
                  <input
                    value={projDesc}
                    onChange={(e) => setProjDesc(e.target.value)}
                    placeholder="Stack summary..."
                  />

                  <label className="node-sub">High-Level Tags (comma-separated)</label>
                  <input
                    value={projTagsText}
                    onChange={(e) => setProjTagsText(e.target.value)}
                    placeholder="enterprise, ldap-sso, neo4j-graph"
                  />
                  <div className="row">
                    {projTagsText
                      .split(",")
                      .map((t) => t.trim())
                      .filter(Boolean)
                      .map((tag) => (
                        <span key={tag} className="pill">
                          {tag}
                        </span>
                      ))}
                  </div>

                  <label className="node-sub">Custom High-Level Guardrails</label>
                  <textarea
                    rows={3}
                    value={projCustom}
                    onChange={(e) => setProjCustom(e.target.value)}
                    placeholder="Global rules injected into every node..."
                  />

                  <label className="node-sub">Repo Task Template (&#123;repo&#125; placeholder)</label>
                  <textarea
                    rows={3}
                    value={tplRepo}
                    onChange={(e) => setTplRepo(e.target.value)}
                  />

                  <label className="node-sub">Group Task Template (&#123;group&#125; placeholder)</label>
                  <textarea
                    rows={3}
                    value={tplGroup}
                    onChange={(e) => setTplGroup(e.target.value)}
                  />

                  <label className="node-sub">Project Task Template</label>
                  <textarea
                    rows={3}
                    value={tplProject}
                    onChange={(e) => setTplProject(e.target.value)}
                  />

                  <div className="row">
                    <button onClick={saveProjectProfile}>Save Project Profile</button>
                    {projNotice && <span className="pill ok">{projNotice}</span>}
                  </div>
                </div>
              </div>

              <div>
                <div className="row" style={{ justifyContent: "space-between" }}>
                  <h4 className="section-title">External Dependencies &amp; Contracts</h4>
                  <button onClick={discoverDependenciesNow}>Scan Repos (deps)</button>
                </div>
                {depNotice && <div className="pill ok">{depNotice}</div>}
                <div className="card col">
                  <div className="row">
                    <input
                      style={{ width: 90 }}
                      placeholder="key (db2)"
                      value={depKey}
                      onChange={(e) => setDepKey(e.target.value)}
                    />
                    <input
                      style={{ flex: 1 }}
                      placeholder="Label (IBM DB2)"
                      value={depLabel}
                      onChange={(e) => setDepLabel(e.target.value)}
                    />
                  </div>
                  <div className="row">
                    <input
                      style={{ width: 130 }}
                      placeholder="Repo (as400-mcp)"
                      value={depRepo}
                      onChange={(e) => setDepRepo(e.target.value)}
                    />
                    <input
                      style={{ flex: 1 }}
                      placeholder="Contract note..."
                      value={depDesc}
                      onChange={(e) => setDepDesc(e.target.value)}
                    />
                  </div>
                  <button onClick={addManualDependency}>+ Add Dependency</button>
                  {Object.entries(manifest?.databases ?? {}).map(([key, db]) => (
                    <div key={key} className="row" style={{ justifyContent: "space-between" }}>
                      <div>
                        <strong>db.{key}</strong> ({db.label})
                        <div className="node-sub">{db.role}</div>
                      </div>
                      <button onClick={() => removeDependency(key)}>Remove</button>
                    </div>
                  ))}
                </div>
              </div>

              <div>
                <h4 className="section-title">Discover &amp; Select Repos (Parent / Multi-Folder)</h4>
                <div className="card col">
                  <textarea
                    rows={2}
                    value={scanPathsText}
                    onChange={(e) => setScanPathsText(e.target.value)}
                    placeholder="One or more parent/repo paths (e.g. C:\Projects or D:\OtherRepo)..."
                  />
                  <div className="row">
                    <button onClick={scanParentFolders}>Scan Folders</button>
                    <label className="row">
                      <input
                        type="checkbox"
                        checked={replaceExistingRepos}
                        onChange={(e) => setReplaceExistingRepos(e.target.checked)}
                      />
                      Replace existing
                    </label>
                  </div>
                  {discoveredCandidates.length > 0 && (
                    <div className="col">
                      {discoveredCandidates.map((c, idx) => (
                        <div key={`${String(c.config.path)}-${idx}`} className="card col">
                          <div className="row">
                            <input
                              type="checkbox"
                              checked={c.selected}
                              onChange={(e) =>
                                setDiscoveredCandidates((prev) =>
                                  prev.map((item, i) =>
                                    i === idx ? { ...item, selected: e.target.checked } : item
                                  )
                                )
                              }
                            />
                            <input
                              style={{ width: 95 }}
                              value={c.key}
                              onChange={(e) =>
                                setDiscoveredCandidates((prev) =>
                                  prev.map((item, i) =>
                                    i === idx ? { ...item, key: e.target.value } : item
                                  )
                                )
                              }
                            />
                            <strong>{String(c.config.label ?? "")}</strong>
                          </div>
                          <span className="node-sub">
                            {String(c.config.stack ?? "")} · {String(c.config.path ?? "")}
                          </span>
                        </div>
                      ))}
                      <button className="active" onClick={applySelectedRepos}>
                        Apply Selected Repos
                      </button>
                    </div>
                  )}
                </div>
              </div>

              <div>
                <div className="row" style={{ justifyContent: "space-between" }}>
                  <h4 className="section-title">Per-Repo URLs, Sonar &amp; Fortify</h4>
                  <button onClick={extractRepoCriticalInfo}>Auto-Extract Info</button>
                </div>
                {repoNotice && <div className="pill ok">{repoNotice}</div>}
                <div className="col">
                  {Object.entries(repoEdits).map(([repoKey, edit]) => (
                    <div key={repoKey} className="card col">
                      <div className="node-meta">
                        <strong>{repoKey.toUpperCase()}</strong>
                        <span>{manifest?.repos[repoKey]?.stack}</span>
                      </div>
                      <label className="node-sub">Localhost / Dev URL</label>
                      <input
                        value={edit.devUrl}
                        placeholder="http://localhost:8080"
                        onChange={(e) =>
                          setRepoEdits((prev) => ({
                            ...prev,
                            [repoKey]: { ...edit, devUrl: e.target.value },
                          }))
                        }
                      />

                      <div className="row">
                        <label className="row">
                          <input
                            type="checkbox"
                            checked={edit.sonar.enabled}
                            onChange={(e) =>
                              setRepoEdits((prev) => ({
                                ...prev,
                                [repoKey]: {
                                  ...edit,
                                  sonar: { ...edit.sonar, enabled: e.target.checked },
                                },
                              }))
                            }
                          />
                          Sonar
                        </label>
                        <select
                          value={edit.sonar.scope}
                          onChange={(e) =>
                            setRepoEdits((prev) => ({
                              ...prev,
                              [repoKey]: {
                                ...edit,
                                sonar: {
                                  ...edit.sonar,
                                  scope: e.target.value as "changed_files_only" | "full_repo",
                                },
                              },
                            }))
                          }
                        >
                          <option value="changed_files_only">changed_files_only</option>
                          <option value="full_repo">full_repo</option>
                        </select>
                      </div>
                      {edit.sonar.enabled && (
                        <input
                          value={edit.sonar.url}
                          placeholder="Sonar URL (e.g. https://sonar.internal)"
                          onChange={(e) =>
                            setRepoEdits((prev) => ({
                              ...prev,
                              [repoKey]: {
                                ...edit,
                                sonar: { ...edit.sonar, url: e.target.value },
                              },
                            }))
                          }
                        />
                      )}

                      <div className="row">
                        <label className="row">
                          <input
                            type="checkbox"
                            checked={edit.fortify.enabled}
                            onChange={(e) =>
                              setRepoEdits((prev) => ({
                                ...prev,
                                [repoKey]: {
                                  ...edit,
                                  fortify: { ...edit.fortify, enabled: e.target.checked },
                                },
                              }))
                            }
                          />
                          Fortify
                        </label>
                        <select
                          value={edit.fortify.scope}
                          onChange={(e) =>
                            setRepoEdits((prev) => ({
                              ...prev,
                              [repoKey]: {
                                ...edit,
                                fortify: {
                                  ...edit.fortify,
                                  scope: e.target.value as "changed_files_only" | "full_repo",
                                },
                              },
                            }))
                          }
                        >
                          <option value="changed_files_only">changed_files_only</option>
                          <option value="full_repo">full_repo</option>
                        </select>
                      </div>
                      {edit.fortify.enabled && (
                        <input
                          value={edit.fortify.url}
                          placeholder="Fortify URL (e.g. https://fortify.internal)"
                          onChange={(e) =>
                            setRepoEdits((prev) => ({
                              ...prev,
                              [repoKey]: {
                                ...edit,
                                fortify: { ...edit.fortify, url: e.target.value },
                              },
                            }))
                          }
                        />
                      )}

                      <div className="row">
                        <button onClick={() => saveRepoSettings(repoKey)}>
                          Save {repoKey} Settings
                        </button>
                        <button onClick={() => removeManifestRepo(repoKey)}>Remove</button>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            </>
          )}
        </aside>
      </div>
    </div>
  );
}
