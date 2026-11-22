export type CLIAdapter = 'codex' | 'claude';
export interface CLIProfile {
  id: string;
  name: string;
  adapter: CLIAdapter;
  command: string;
  model: string;
  effort: string;
  timeout_seconds: number;
  extra_args: string[];
}
export type CLICommand = Pick<CLIProfile, 'adapter' | 'command' | 'model' | 'effort' | 'extra_args'>;
export interface ScenePolicy {
  profiles: string[];
  session_mode: 'new' | 'resume';
  review_mode: 'manual' | 'llm' | 'none';
  max_revision_rounds: number;
  on_limit: 'manual' | 'stop';
}
export interface ExecutionPolicy {
  profiles: CLIProfile[];
  scenes: Record<string, ScenePolicy>;
  concurrency: { authoring: number; labeling: number };
}
export interface CommandPreview { new: string; resume: string }
export interface LLMConfiguration {
  policy: ExecutionPolicy;
  cli_types: {
    id: CLIAdapter;
    label: string;
    defaults: CLIProfile;
    templates: CommandPreview;
    efforts: string[];
  }[];
  scenes: {
    id: string;
    label: string;
    generation: boolean;
  }[];
}
