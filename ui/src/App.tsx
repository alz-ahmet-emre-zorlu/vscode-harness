import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Background,
  Controls,
  Edge,
  Handle,
  MiniMap,
  Node,
  NodeProps,
  Position,
  ReactFlow,
} from "@xyflow/react";
import type { DagNode, DagRun, Manifest, MemoryEntry, MemoryScope } from "./types";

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
}

function ExecutionNodeCard({ data }: NodeProps<Node<DagFlowNodeData>>) {
  const n = data.node;
  return (
    <div className={`dag-node status-${n.status}`}>
      <Handle type="target" position={Position.Left} />
      <div className="node-meta">
        <span>{n.repo}</span>
        <span>{n.status}</span>
      </div>
      <div className="node-title">{n.title}</div>
      <div className="node-sub">
        Retries: {n.retries}/{n.max_retries} · Tokens: {n.token_usage.input + n.token_usage.output}
      </div>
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
      <Handle type="target" position={Position.Left} />
      <div className="node-meta">
        <span>{data.role}</span>
        <span>{data.activeCount > 0 ? `${data.activeCount} active` : "ready"}</span>
      </div>
      <div className="node-title">{data.label}</div>
      <div className="node-sub">{data.stack}</div>
      <Handle type="source" position={Position.Right} />
    </div>
  );
}

const nodeTypes = {
  dagNode: ExecutionNodeCard,
  archNode: ArchitectureNodeCard,
};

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
  const laneCounts = new Map<number, number>();
  const positions: Record<string, { x: number; y: number }> = {};

  for (const n of nodes) {
    const col = depthMap.get(n.id) ?? 0;
    const row = laneCounts.get(col) ?? 0;
    laneCounts.set(col, row + 1);
    positions[n.id] = { x: 60 + col * 290, y: 60 + row * 135 };
  }
  return positions;
}

export function App() {
  const apiBase = useMemo(() => resolveApiBase(), []);
  const [layer, setLayer] = useState<"execution" | "architecture">("execution");
  const [drawerTab, setDrawerTab] = useState<"inspector" | "memory">("inspector");
  const [manifest, setManifest] = useState<Manifest | null>(null);
  const [runs, setRuns] = useState<DagRun[]>([]);
  const [selectedRunId, setSelectedRunId] = useState<string>("");
  const [selectedNodeId, setSelectedNodeId] = useState<string>("");
  const [wsConnected, setWsConnected] = useState(false);
  const [memoryBackend, setMemoryBackend] = useState<string>("unknown");

  const [overridePrompt, setOverridePrompt] = useState("");
  const [memories, setMemories] = useState<MemoryEntry[]>([]);
  const [memoryScope, setMemoryScope] = useState<MemoryScope | "all">("all");
  const [newMemScope, setNewMemScope] = useState<MemoryScope>("project");
  const [newMemTitle, setNewMemTitle] = useState("");
  const [newMemContent, setNewMemContent] = useState("");

  const activeRun = useMemo(
    () => runs.find((r) => r.id === selectedRunId) ?? runs[0] ?? null,
    [runs, selectedRunId]
  );

  const selectedNode = useMemo(
    () => activeRun?.nodes.find((n) => n.id === selectedNodeId) ?? activeRun?.nodes[0] ?? null,
    [activeRun, selectedNodeId]
  );

  const fetchMemories = useCallback(
    async (scope: MemoryScope | "all") => {
      const qs = scope === "all" ? "" : `?scope=${scope}`;
      const res = await fetch(`${apiBase}/api/memory${qs}`);
      if (res.ok) {
        setMemories(await res.json());
      }
    },
    [apiBase]
  );

  useEffect(() => {
    (async () => {
      try {
        const [healthRes, manifestRes, runsRes] = await Promise.all([
          fetch(`${apiBase}/api/health`),
          fetch(`${apiBase}/api/manifest`),
          fetch(`${apiBase}/api/runs`),
        ]);
        if (healthRes.ok) {
          const h = await healthRes.json();
          setMemoryBackend(h.memory_backend ?? "unknown");
        }
        if (manifestRes.ok) {
          setManifest(await manifestRes.json());
        }
        if (runsRes.ok) {
          const list: DagRun[] = await runsRes.json();
          setRuns(list);
          if (list.length > 0) setSelectedRunId(list[0].id);
        }
      } catch {
        // Backend may still be booting.
      }
    })();
  }, [apiBase]);

  useEffect(() => {
    fetchMemories(memoryScope).catch(() => {});
  }, [fetchMemories, memoryScope]);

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
        }
      } catch {
        // Ignore malformed messages.
      }
    };
    return () => ws.close();
  }, [apiBase, fetchMemories, memoryScope]);

  const { flowNodes, flowEdges } = useMemo(() => {
    if (layer === "architecture" && manifest) {
      const activeByRepo = new Map<string, number>();
      for (const n of activeRun?.nodes ?? []) {
        if (n.status === "RUNNING" || n.status === "VERIFYING" || n.status === "RETRYING") {
          activeByRepo.set(n.repo, (activeByRepo.get(n.repo) ?? 0) + 1);
        }
      }
      const layout: Record<string, { x: number; y: number }> = {
        ui: { x: 40, y: 150 },
        bff: { x: 330, y: 150 },
        core: { x: 620, y: 150 },
        "db.neo4j": { x: 920, y: 60 },
        "db.postgres": { x: 920, y: 240 },
      };

      const nodes: Node[] = [
        ...Object.entries(manifest.repos).map(([key, cfg]) => ({
          id: key,
          type: "archNode",
          position: layout[key] ?? { x: 100, y: 100 },
          data: {
            label: cfg.label,
            stack: cfg.stack,
            role: key.toUpperCase(),
            activeCount: activeByRepo.get(key) ?? 0,
          },
        })),
        ...Object.entries(manifest.databases).map(([key, cfg]) => {
          const id = `db.${key}`;
          return {
            id,
            type: "archNode",
            position: layout[id] ?? { x: 920, y: 150 },
            data: {
              label: cfg.label,
              stack: cfg.role,
              role: "DB",
              activeCount: activeByRepo.get(id) ?? 0,
            },
          };
        }),
      ];

      const edges: Edge[] = manifest.contracts.map((c, idx) => ({
        id: `contract-${idx}`,
        source: c.from,
        target: c.to,
        label: c.description,
        animated: true,
      }));
      return { flowNodes: nodes, flowEdges: edges };
    }

    if (!activeRun) {
      return { flowNodes: [], flowEdges: [] };
    }
    const pos = computeDagPositions(activeRun.nodes);
    const nodes: Node[] = activeRun.nodes.map((n) => ({
      id: n.id,
      type: "dagNode",
      position: pos[n.id] ?? { x: 60, y: 60 },
      data: { node: n },
    }));
    const edges: Edge[] = activeRun.edges.map((e) => ({
      id: e.id,
      source: e.source,
      target: e.target,
      label: e.label,
      animated: activeRun.status === "RUNNING",
    }));
    return { flowNodes: nodes, flowEdges: edges };
  }, [activeRun, layer, manifest]);

  async function togglePause() {
    if (!activeRun) return;
    const action = activeRun.paused ? "resume" : "pause";
    const res = await fetch(`${apiBase}/api/runs/${activeRun.id}/${action}`, { method: "POST" });
    if (res.ok) {
      const updated: DagRun = await res.json();
      setRuns((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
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
      }),
    });
    if (res.ok) {
      setNewMemTitle("");
      setNewMemContent("");
      fetchMemories(memoryScope).catch(() => {});
    }
  }

  return (
    <div className="layout">
      <header className="topbar">
        <div className="topbar-left">
          <span className="brand">VS Code Harness</span>
          <span className={`pill ${wsConnected ? "ok" : ""}`}>
            {wsConnected ? "WS Live" : "WS Disconnected"}
          </span>
          <span className="pill">Memory: {memoryBackend}</span>
          {activeRun && (
            <span className="pill">
              Run {activeRun.id}: {activeRun.status}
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
                  {r.id} — {r.goal.slice(0, 42)}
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
          {activeRun && (
            <button onClick={togglePause}>
              {activeRun.paused ? "Resume Run" : "Pause Run"}
            </button>
          )}
          <button
            className={drawerTab === "inspector" ? "active" : ""}
            onClick={() => setDrawerTab("inspector")}
          >
            Inspector
          </button>
          <button
            className={drawerTab === "memory" ? "active" : ""}
            onClick={() => setDrawerTab("memory")}
          >
            Memory ({memories.length})
          </button>
        </div>
      </header>

      <div className="main">
        <div className="canvas-wrap">
          <ReactFlow
            nodes={flowNodes}
            edges={flowEdges}
            nodeTypes={nodeTypes}
            fitView
            onNodeClick={(_e, node) => {
              if (layer === "execution") {
                setSelectedNodeId(node.id);
                setDrawerTab("inspector");
              }
            }}
          >
            <Background />
            <Controls />
            <MiniMap />
          </ReactFlow>
        </div>

        <aside className="drawer">
          {drawerTab === "inspector" ? (
            selectedNode ? (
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

                <div>
                  <h4 className="section-title">Manual Override / Retry</h4>
                  <div className="card col">
                    <textarea
                      rows={3}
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
                      {selectedNode.browser_check.console_errors.length > 0 && (
                        <pre className="log-box">
                          {selectedNode.browser_check.console_errors.join("\n")}
                        </pre>
                      )}
                    </div>
                  </div>
                )}

                <div>
                  <h4 className="section-title">Logs</h4>
                  <div className="card">
                    <pre className="log-box">
                      {selectedNode.logs.length > 0
                        ? selectedNode.logs.join("\n")
                        : "No logs yet."}
                    </pre>
                  </div>
                </div>

                {selectedNode.diff && (
                  <div>
                    <h4 className="section-title">Diff</h4>
                    <div className="card">
                      <pre className="log-box">{selectedNode.diff}</pre>
                    </div>
                  </div>
                )}
              </>
            ) : (
              <div className="card">
                No DAG run loaded yet. Start one from VS Code Chat with{" "}
                <code>@harness /run &lt;goal&gt;</code>.
              </div>
            )
          ) : (
            <>
              <div>
                <h4 className="section-title">Scoped Memory ({memoryBackend})</h4>
                <div className="row">
                  <select
                    value={memoryScope}
                    onChange={(e) => setMemoryScope(e.target.value as MemoryScope | "all")}
                  >
                    <option value="all">All Scopes</option>
                    <option value="project">Project</option>
                    <option value="ui">UI (Angular)</option>
                    <option value="bff">BFF (Spring)</option>
                    <option value="core">Core (Python)</option>
                  </select>
                </div>
              </div>

              <div className="card col">
                <select
                  value={newMemScope}
                  onChange={(e) => setNewMemScope(e.target.value as MemoryScope)}
                >
                  <option value="project">project</option>
                  <option value="ui">ui</option>
                  <option value="bff">bff</option>
                  <option value="core">core</option>
                </select>
                <input
                  placeholder="Title (e.g. LDAP cookie header)"
                  value={newMemTitle}
                  onChange={(e) => setNewMemTitle(e.target.value)}
                />
                <textarea
                  rows={3}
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
                      <span>{m.scope}</span>
                      <span>{m.id}</span>
                    </div>
                    <strong>{m.title}</strong>
                    <div>{m.content}</div>
                  </div>
                ))}
              </div>
            </>
          )}
        </aside>
      </div>
    </div>
  );
}
