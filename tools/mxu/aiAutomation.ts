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
  continueRunId?: string;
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
type WorkerEvent =
  | Progress
  | { type: 'steering'; enabled: boolean }
  | { type: 'followup_applied'; id: string };

interface FollowUp {
  id: string;
  text: string;
  applied: boolean;
}
export interface AiTurn {
  sessionId?: string;
  goal?: string;
  startedAt: number;
  summary?: string;
  labelKey?: string;
  preset?: AiPreset;
  model?: string;
  events: RunEvent[];
  result: Completion | null;
  followUps?: FollowUp[];
}

export interface AiRun extends AiTurn {
  id: string;
  pinned?: boolean;
  archived?: boolean;
  previousTurns?: AiTurn[];
}

interface TaskContext {
  goal: string;
  status: 'completed' | 'failed' | 'cancelled' | 'interrupted';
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
  activeSessionId: string | null;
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
  followUpAvailable: boolean | null;
  sendingFollowUp: boolean;
  sendFollowUp: (text: string) => Promise<void>;
}

export const getAiSettings = () => invoke<AiSettings>('ai_get_settings');
export const saveAiSettings = (baseUrl: string, model: string, apiKey?: string, clearKey = false) =>
  invoke<AiSettings>('ai_save_settings', { baseUrl, model, apiKey, clearKey });

export interface AiUsage {
  requests: number;
  estimated_usd: number;
  pending_requests: number;
  reserved_usd: number;
}

export const getAiUsage = () => invoke<AiUsage>('ai_get_usage');
function runWorker(
  mode: AiMode | 'presets',
  request: RequestOptions,
  onEvent?: (event: WorkerEvent) => void,
  runId?: string,
  conversation?: TaskContext[],
) {
  const output = new Channel<WorkerEvent>();
  output.onmessage = (event) => {
    if (
      (event.type === 'progress' && typeof event.message === 'string') ||
      (event.type === 'steering' && typeof event.enabled === 'boolean') ||
      (event.type === 'followup_applied' && typeof event.id === 'string')
    ) {
      onEvent?.(event);
    }
  };
  return invoke<WorkerResult>('ai_run_session', {
    mode,
    runId,
    presetId: request.presetId,
    options: request.options,
    goal: request.goal,
    model: request.model,
    output,
    conversation,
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

function snapshotTurn(run: AiRun): AiTurn {
  const {
    sessionId,
    startedAt,
    goal,
    summary,
    labelKey,
    preset,
    model,
    events,
    result,
    followUps,
  } = run;
  return {
    sessionId,
    startedAt,
    goal,
    summary,
    labelKey,
    preset,
    model,
    events,
    result,
    followUps,
  };
}

function taskContext(run: AiRun): TaskContext[] {
  const turns = [...(run.previousTurns ?? []), run].slice(-4).map((turn): TaskContext => {
    const applied = (turn.followUps ?? [])
      .filter((entry) => entry.applied)
      .map((entry) => entry.text);
    const goal = Array.from([turn.goal || turn.summary, ...applied].join('\n'))
      .slice(-240)
      .join('');
    const result = turn.result;
    let status: TaskContext['status'] = 'interrupted';
    if (result) {
      status =
        result.type === 'error'
          ? 'failed'
          : result.ok
            ? 'completed'
            : result.status === 'cancelled'
              ? 'cancelled'
              : 'failed';
    }
    return { goal, status };
  });
  while (new TextEncoder().encode(JSON.stringify(turns)).length > 1700) turns.shift();
  return turns;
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
      activeSessionId: null,
      selectedRunId: null,
      resultMode: null,
      stopping: false,
      followUpAvailable: null,
      sendingFollowUp: false,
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
        const sessionId = crypto.randomUUID();
        const previous = request.continueRunId
          ? get().runs.find((run) => run.id === request.continueRunId)
          : undefined;
        if (request.continueRunId && !previous) return;
        const run: AiRun | null =
          mode === 'probe'
            ? null
            : {
                id: previous?.id ?? sessionId,
                sessionId,
                goal: request.goal,
                pinned: previous?.pinned,
                previousTurns: previous
                  ? [...(previous.previousTurns ?? []), snapshotTurn(previous)]
                  : undefined,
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
          activeSessionId: sessionId,
          resultMode: mode,
          stopping: false,
          followUpAvailable: null,
          sendingFollowUp: false,
          result: null,
          selectedRunId: run?.id ?? state.selectedRunId,
          runs: run
            ? [run, ...retainRunHistory(state.runs.filter((item) => item.id !== run.id))]
            : state.runs,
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
            await runWorker(
              mode,
              request,
              (event) => {
                if (!run || get().activeSessionId !== sessionId) return;
                if (event.type === 'steering') {
                  set({ followUpAvailable: event.enabled });
                  return;
                }
                set((state) => ({
                  runs: state.runs.map((item) => {
                    if (item.id !== run.id) return item;
                    if (event.type === 'followup_applied') {
                      return {
                        ...item,
                        followUps: item.followUps?.map((entry) =>
                          entry.id === event.id ? { ...entry, applied: true } : entry,
                        ),
                      };
                    }
                    return { ...item, events: [...item.events.slice(-99), event] };
                  }),
                }));
              },
              sessionId,
              previous && mode === 'run' ? taskContext(previous) : undefined,
            ),
          );
        } catch (error) {
          recordResult({
            type: 'error',
            code: typeof error === 'string' ? error : 'workerFailed',
          });
        } finally {
          set({
            active: null,
            activeRunId: null,
            activeSessionId: null,
            stopping: false,
            followUpAvailable: null,
            sendingFollowUp: false,
          });
        }
      },
      async sendFollowUp(text) {
        const { activeRunId, activeSessionId, followUpAvailable, stopping, sendingFollowUp } =
          get();
        if (!activeRunId || !activeSessionId || !followUpAvailable || stopping || sendingFollowUp) {
          throw 'followUpUnavailable';
        }
        const entry = { id: crypto.randomUUID(), text: text.trim(), applied: false };
        set((state) => ({
          sendingFollowUp: true,
          runs: state.runs.map((run) =>
            run.id === activeRunId ? { ...run, followUps: [...(run.followUps ?? []), entry] } : run,
          ),
        }));
        try {
          await invoke('ai_send_followup', {
            runId: activeSessionId,
            id: entry.id,
            text: entry.text,
          });
        } catch (error) {
          set((state) => ({
            runs: state.runs.map((run) =>
              run.id === activeRunId
                ? { ...run, followUps: run.followUps?.filter((item) => item.id !== entry.id) }
                : run,
            ),
          }));
          throw error;
        } finally {
          if (get().activeSessionId === activeSessionId) set({ sendingFollowUp: false });
        }
      },
      async stop() {
        const { active, activeSessionId, stopping } = get();
        if (!active || stopping) return;
        set({ stopping: true });
        try {
          for (
            let attempt = 0;
            get().active === active && get().activeSessionId === activeSessionId;
            attempt += 1
          ) {
            try {
              await invoke('ai_cancel_session', { runId: activeSessionId });
              return;
            } catch (error) {
              if (error !== 'aiNotRunning' || !activeSessionId || attempt >= 9) throw error;
            }
            await new Promise((resolve) => setTimeout(resolve, 75));
          }
        } catch {
          if (get().active !== active || get().activeSessionId !== activeSessionId) return;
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
