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
  model_id?: string;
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
  pipeline_id?: string | null;
  pipeline_name?: string;
  planner_model?: string;
  ticket_key?: string;
  allowed_repos?: string[];
  warnings?: string[];
  steering_notes?: string[];
  status: "PLANNED" | "RUNNING" | "PAUSED" | "COMPLETED" | "FAILED";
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

export interface TaskQueueItem {
  id: string;
  goal: string;
  source: "ui" | "chat";
  status: "QUEUED" | "CLAIMED" | "RUNNING" | "DONE" | "FAILED";
  run_id?: string | null;
  created_at: string;
}

export interface RepoToolConfig {
  enabled: boolean;
  url: string;
  projectKey: string;
  scope: "changed_files_only" | "full_repo";
  maxIssuesPerPass: number;
}

export interface PipelineDefinition {
  id: string;
  name: string;
  description: string;
  repos: string[];
  default_goal: string;
  variables?: string[];
  nodes_template?: Array<Record<string, unknown>>;
  tags: string[];
  pinned: boolean;
  created_at: string;
}

export interface ScorecardReport {
  summary: {
    total_runs: number;
    completed: number;
    failed: number;
    running: number;
    planned: number;
    paused: number;
    pass_rate_pct: number;
    first_pass_node_rate_pct: number;
    total_input_tokens: number;
    total_output_tokens: number;
    total_retries: number;
    avg_duration_sec: number;
    gates_fixed: number;
    gates_open: number;
    gates_false_positive: number;
  };
  by_model: Array<{
    model: string;
    nodes_total: number;
    nodes_done: number;
    nodes_failed: number;
    pass_rate_pct: number;
    first_pass_rate_pct: number;
    avg_retries: number;
    total_tokens: number;
  }>;
  by_repo: Array<{
    repo: string;
    nodes_total: number;
    nodes_done: number;
    nodes_failed: number;
    pass_rate_pct: number;
    avg_retries: number;
    total_tokens: number;
    gates_open: number;
    gates_fixed: number;
    gates_fp: number;
  }>;
  top_errors: Array<{ message: string; count: number }>;
}

export interface ExecutionSummary {
  id: string;
  goal: string;
  pipeline_id?: string | null;
  pipeline_name: string;
  status: "PLANNED" | "RUNNING" | "PAUSED" | "COMPLETED" | "FAILED";
  paused: boolean;
  nodes_total: number;
  nodes_done: number;
  nodes_failed: number;
  created_at: string;
  updated_at: string;
}

export interface PaginatedExecutionsResponse {
  items: ExecutionSummary[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
}

export interface Manifest {
  project: {
    name: string;
    projectType?: string;
    description: string;
    businessDescription?: string;
    tags?: string[];
    customInstructions?: string;
    taskTemplates?: {
      repo: string;
      group: string;
      project: string;
    };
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
      sonar?: RepoToolConfig;
      fortify?: RepoToolConfig;
      extractedMeta?: Record<string, string>;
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

export interface DiagnosticsReport {
  backend: {
    status: string;
    version: string;
    manifest_path: string;
    workspace_root: string;
  };
  neo4j: {
    mode: string;
    configured: boolean;
    pending_sync: number;
  };
  playwright: {
    installed: boolean;
  };
  vscode: {
    connected: boolean;
    heartbeat: {
      extension_version: string;
      copilot_model: string;
      model_source?: string;
      available_models?: string[];
      max_concurrent_requests: number;
      input_token_soft_cap: number;
      workspace_folders: string[];
      global_instruction_files?: string[];
      discovered_tools: Array<{ name: string; category: string; description: string }>;
      updated_at: string;
    } | null;
  };
  gates_summary: {
    sonar_mcp_active: boolean;
    fortify_mcp_active: boolean;
    standards_mcp_active: boolean;
    jira_mcp_active?: boolean;
    fallback_mode: string;
  };
  skills: Array<{ scope: string; path: string; exists: boolean }>;
  repos: Array<{
    key: string;
    label: string;
    path: string;
    exists: boolean;
    devUrl?: string | null;
    sonar_enabled: boolean;
    sonar_scope: string;
    fortify_enabled: boolean;
    fortify_scope: string;
  }>;
}
