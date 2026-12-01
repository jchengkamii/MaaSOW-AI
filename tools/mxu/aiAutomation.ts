import { Channel, invoke } from '@tauri-apps/api/core';
import { create } from 'zustand';
import { persist } from 'zustand/middleware';

export interface AiSettings {
  base_url: string;
  model: string;
  has_key: boolean;
}
export type AiMode = 'probe' | 'run' | 'replay';
export type OptionValue = number | number[];

export interface PresetOption {
  key: string;
  label: string;
  type: 'integer' | 'queues';
  default: OptionValue;
  min: number;
  max: number;
}

export interface AiPreset {
  id: string;
  label: string;
  category: string;
  description: string;
  goal: string;
  requires_api: boolean;
  case_id: string | null;
  options: PresetOption[];
  prerequisites: string[];
  steps: string[];
  completion: string;
  on_failure: string;
}

export interface RequestOptions {
  presetId?: string;
  options?: Record<string, OptionValue>;
  goal?: string;
  model?: string;
  summary?: string;
  preset?: AiPreset;
  labelKey?: string;
}

export interface WorkerResult {
  type: 'result';
  ok: boolean;
  status: string;
  message?: string;
  api_requests?: number;
  spent_usd?: number;
  presets?: AiPreset[];
  models_by_endpoint?: Record<string, string[]>;
}
type Progress = { type: 'progress'; message?: string };
type WorkerError = { type: 'error'; code: string };
export type Completion = WorkerResult | WorkerError;
type RunEvent = Progress | Completion;

export interface AiRun {
  id: string;
  startedAt: number;
  summary?: string;
  labelKey?: string;
  preset?: AiPreset;
  model?: string;
  events: RunEvent[];
  result: Completion | null;
  pinned?: boolean;
  archived?: boolean;
}

interface AiDraft {
  goal: string;
  presetId: string;
  options: Record<string, OptionValue>;
  model: string;
}

interface AiState {
  active: AiMode | null;
  activeRunId: string | null;
  selectedRunId: string | null;
  resultMode: AiMode | null;
  stopping: boolean;
  runs: AiRun[];
  result: Completion | null;
  draft: AiDraft;
  updateDraft: (draft: Partial<AiDraft>) => void;
  selectRun: (id: string | null) => void;
  newTask: (presetId?: string) => void;
  start: (mode: AiMode, request?: RequestOptions) => Promise<void>;
  stop: () => Promise<void>;
  updateRunHistory: (id: string, change: Partial<Pick<AiRun, 'pinned' | 'archived'>>) => void;
  deleteRun: (id: string) => void;
}

export const getAiSettings = () => invoke<AiSettings>('ai_get_settings');
export const saveAiSettings = (baseUrl: string, model: string, apiKey?: string, clearKey = false) =>
  invoke<AiSettings>('ai_save_settings', { baseUrl, model, apiKey, clearKey });

function runWorker(
  mode: AiMode | 'presets',
  request: RequestOptions,
  onProgress?: (event: Progress) => void,
) {
  const output = new Channel<Progress>();
  output.onmessage = (event) => {
    if (event.type === 'progress' && typeof event.message === 'string') onProgress?.(event);
  };
  return invoke<WorkerResult>('ai_run_session', {
    mode,
    presetId: request.presetId,
    options: request.options,
    goal: request.goal,
    model: request.model,
    output,
  });
}

interface AiCatalog {
  presets: AiPreset[];
  modelsByEndpoint: Record<string, string[]>;
}

let catalogRequest: Promise<AiCatalog> | undefined;

export function getAiCatalog(): Promise<AiCatalog> {
  catalogRequest ??= runWorker('presets', {})
    .then((result) => {
      if (!result.ok || !Array.isArray(result.presets) || !result.presets.length) {
        throw new Error('presetsFailed');
      }
      return {
        presets: result.presets,
        modelsByEndpoint: result.models_by_endpoint ?? {},
      };
    })
    .catch((error) => {
      catalogRequest = undefined;
      throw error;
    });
  return catalogRequest;
}

function retainRunHistory(runs: AiRun[]): AiRun[] {
  let recent = 0;
  return runs.filter((run) => {
    if (run.pinned || run.archived) return true;
    recent += 1;
    return recent <= 29;
  });
}

export const useAiAutomation = create<AiState>()(
  persist(
    (set, get) => ({
      active: null,
      activeRunId: null,
      selectedRunId: null,
      resultMode: null,
      stopping: false,
      runs: [],
      result: null,
      draft: { goal: '', presetId: '', options: {}, model: '' },
      updateDraft: (draft) => set((state) => ({ draft: { ...state.draft, ...draft } })),
      selectRun: (id) => set({ selectedRunId: id }),
      newTask: (presetId = '') =>
        set((state) => ({
          selectedRunId: null,
          draft: { ...state.draft, goal: '', presetId, options: {} },
        })),
      updateRunHistory: (id, change) =>
        set((state) => {
          if (change.archived && id === state.activeRunId) return state;
          return {
            runs: state.runs.map((run) => (run.id === id ? { ...run, ...change } : run)),
            selectedRunId:
              change.archived && state.selectedRunId === id ? null : state.selectedRunId,
          };
        }),
      deleteRun: (id) =>
        set((state) => {
          if (id === state.activeRunId) return state;
          return {
            runs: state.runs.filter((run) => run.id !== id),
            selectedRunId: state.selectedRunId === id ? null : state.selectedRunId,
          };
        }),
      async start(mode, request = {}) {
        if (get().active) return;
        const run: AiRun | null =
          mode === 'probe'
            ? null
            : {
                id: crypto.randomUUID(),
                startedAt: Date.now(),
                summary: request.summary,
                labelKey: request.labelKey,
                preset: request.preset,
                model: request.model,
                events: [],
                result: null,
              };
        set((state) => ({
          active: mode,
          activeRunId: run?.id ?? null,
          resultMode: mode,
          stopping: false,
          result: null,
          selectedRunId: run?.id ?? state.selectedRunId,
          runs: run ? [run, ...retainRunHistory(state.runs)] : state.runs,
        }));
        function recordResult(result: Completion) {
          set((state) => ({
            result,
            runs: run
              ? state.runs.map((item) => (item.id === run.id ? { ...item, result } : item))
              : state.runs,
          }));
        }
        try {
          recordResult(
            await runWorker(mode, request, (event) => {
              if (!run || get().activeRunId !== run.id) return;
              set((state) => ({
                runs: state.runs.map((item) =>
                  item.id === run.id
                    ? { ...item, events: [...item.events.slice(-99), event] }
                    : item,
                ),
              }));
            }),
          );
        } catch (error) {
          recordResult({
            type: 'error',
            code: typeof error === 'string' ? error : 'workerFailed',
          });
        } finally {
          set({ active: null, activeRunId: null, stopping: false });
        }
      },
      async stop() {
        if (!get().active || get().stopping) return;
        set({ stopping: true });
        try {
          await invoke('ai_cancel_session');
        } catch {
          set((state) => ({
            stopping: false,
            runs: state.runs.map((run) =>
              run.id === state.activeRunId
                ? {
                    ...run,
                    events: [...run.events.slice(-99), { type: 'error', code: 'cancelFailed' }],
                  }
                : run,
            ),
          }));
        }
      },
    }),
    {
      name: 'maasow-ai-run-history',
      partialize: (state) => ({ runs: state.runs }),
    },
  ),
);
