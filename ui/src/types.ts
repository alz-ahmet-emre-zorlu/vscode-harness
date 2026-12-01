export type NodeStatus =
  | "PENDING"
  | "RUNNING"
  | "VERIFYING"
  | "RETRYING"
  | "DONE"
  | "FAILED"
  | "PAUSED"
  | "INVALIDATED";

export type MemoryScope = string;

export interface VerificationResult {
  command: string;
  cwd: string;
  exit_code: number;
  stdout: string;
  stderr: string;
  duration_ms: number;
  passed: boolean;
}

export interface BrowserCheckResult {
  url: string;
  route: string;
  ok: boolean;
  status_code?: number | null;
  title: string;
  console_errors: string[];
  failed_requests: string[];
  dom_summary: string;
  screenshot_path?: string | null;
  error?: string | null;
}

export interface GateFinding {
  id: string;
  repo: string;
  tool: string;
  source: "mcp" | "diagnostics" | "cli";
  rule_id: string;
  finding_type: string;
  severity: string;
  message: string;
  file: string;
  line?: number | null;
  url: string;
  status: "OPEN" | "FIXED" | "FALSE_POSITIVE";
  rationale: string;
  created_at: string;
}

export interface FalsePositiveReportItem extends GateFinding {
  run_id: string;
  node_id: string;
  node_title: string;
}

export interface DagNode {
  id: string;
  title: string;
  description: string;
  repo: string;
  status: NodeStatus;
  retries: number;
  max_retries: number;
  depends_on: string[];
  files_changed: string[];
  diff: string;
  logs: string[];
  verification: VerificationResult[];
  gate_findings: GateFinding[];
  browser_check?: BrowserCheckResult | null;
  regression_verified?: boolean;
  token_usage: { input: number; output: number };
  manual_prompt?: string | null;
  contract_touched: boolean;
}

export interface DagEdge {
  id: string;
  source: string;
  target: string;
  label?: string;
}

export interface DagRun {
  id: string;
  goal: string;
  status: "RUNNING" | "PAUSED" | "COMPLETED" | "FAILED";
  paused: boolean;
  nodes: DagNode[];
  edges: DagEdge[];
  created_at: string;
  updated_at: string;
}

export interface MemoryEntry {
  id: string;
  scope: MemoryScope;
  title: string;
  content: string;
  tags: string[];
  source: "manual" | "auto";
  synced_to_neo4j: boolean;
  created_at: string;
}

export interface Manifest {
  project: {
    name: string;
    projectType?: string;
    description: string;
    businessDescription?: string;
    tags?: string[];
    customInstructions?: string;
    maxRetries: number;
    llmLimits: {
      maxInputTokens: number;
      inputSoftCap: number;
      maxOutputTokens: number;
      maxConcurrentRequests: number;
      maxAllowedConcurrent: number;
    };
  };
  repos: Record<
    string,
    {
      label: string;
      path: string;
      stack: string;
      devUrl?: string;
      routes?: string[];
      swaggerPath?: string;
    }
  >;
  databases: Record<
    string,
    {
      label: string;
      version?: string;
      role: string;
    }
  >;
  contracts: Array<{
    from: string;
    to: string;
    description: string;
  }>;
}
