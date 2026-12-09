export interface ProjectInfo {
  root: string;
  name: string;
  summary: string;
  /** language name -> file count, as sent by /api/status */
  languages: Record<string, number>;
  frameworks: string[];
  stats: Record<string, number>;
  entry_points: string[];
}

export interface TaskSummary {
  id: string;
  task: string;
  status: string;
  ok: boolean;
  started: number;
  finished: number;
  seconds: number;
  files_changed: string[];
  checkpoint: string;
  prompt_tokens: number;
  completion_tokens: number;
  verified: boolean;
  rolled_back: boolean;
  checks: { name: string | null; status: string | null }[];
  error: string;
}

export interface CheckResult {
  name?: string;
  status?: string;
  output?: string;
  detail?: string;
}

export interface TaskDetail {
  id: string;
  task: string;
  dry_run: boolean;
  status: string;
  steps: Record<string, unknown>[];
  files_changed: string[];
  checkpoint: string;
  checks: CheckResult[];
  answer: string;
  error: string;
  diff: string;
  report: Record<string, any>;
  started: number;
  finished: number;
}

export interface Approval {
  id: string;
  task_id: string;
  permission: string;
  action: string;
  detail: string;
  path: string;
  command: string;
  created_at: number;
}

export interface Status {
  ollama: {
    host: string;
    running: boolean;
    version?: string;
    models?: string[];
    loaded?: { name: string; size_mb: number }[];
    error?: string;
  };
  model: {
    name: string;
    installed: boolean;
    num_ctx: number;
    num_thread: number;
    info: Record<string, any>;
  };
  ram: {
    total_mb: number;
    available_mb: number;
    swap_total_mb: number;
    swap_free_mb: number;
  };
  project: ProjectInfo;
  agent: { status: string; task_id: string; task: string };
  recent_tasks: TaskSummary[];
  limits: Record<string, number>;
}

export interface TreeEntry {
  name: string;
  path: string;
  dir: boolean;
  size: number;
}

export interface TreePage {
  path: string;
  entries: TreeEntry[];
  total: number;
  next: number | null;
}

export interface FileView {
  path: string;
  content: string;
  start: number;
  end: number;
  lines: number;
  truncated: boolean;
}

export interface SearchHit {
  path: string;
  line: number;
  text: string;
}

export interface SettingsView {
  model: string;
  ollama_host: string;
  preferences: { keep_failed: boolean; repairs: number };
  limits: Record<string, number>;
}

export interface ChatMessage {
  role: string;
  content: string;
}

export interface StreamEvent {
  kind: string;
  text?: string;
  error?: string;
  conversation_id?: number;
  metrics?: Record<string, unknown>;
  payload?: any;
  at?: number;
}
