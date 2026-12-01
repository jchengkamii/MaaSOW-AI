import {
  useEffect,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
  type ReactNode,
} from 'react';
import { isTauri } from '@tauri-apps/api/core';
import {
  ArrowUp,
  RefreshCw,
  RotateCcw,
  Square,
  Archive,
  ArchiveRestore,
  Bot,
  Ellipsis,
  LayoutList,
  Pin,
  PinOff,
  Plus,
  Trash2,
} from 'lucide-react';
import { ConfirmDialog } from '@/components/ConfirmDialog';
import { ContextMenu, useContextMenu, type MenuItem } from '@/components/ContextMenu';
import { useTranslation } from 'react-i18next';
import { useAppStore } from '@/stores/appStore';
import {
  getAiUsage,
  type AiUsage,
  getAiSettings,
  getAiCatalog,
  saveAiSettings,
  useAiAutomation,
  type AiSettings,
  type AiPreset,
  type AiRun,
  type AiTurn,
  type Completion,
  type OptionValue,
} from '@/services/aiAutomation';

const inputStyle =
  'w-full rounded-md border border-border bg-bg-primary px-3 py-2 text-sm text-text-primary disabled:opacity-60';
const buttonStyle =
  'rounded-md border border-border px-3 py-2 text-sm font-medium hover:bg-bg-hover disabled:cursor-not-allowed disabled:opacity-50';
const primaryStyle =
  'rounded-md bg-accent px-3 py-2 text-sm font-medium text-white hover:bg-accent-hover disabled:cursor-not-allowed disabled:opacity-50';

interface Provider {
  id: string;
  labelKey: string;
  model: string;
  endpoints: string[];
  aliases?: Record<string, string>;
}

const providers: Provider[] = [
  {
    id: 'openai',
    labelKey: 'ai.providers.openai',
    model: 'gpt-6.2-sol',
    endpoints: ['https://api.openai.com/v1'],
  },
  {
    id: 'deepseek',
    labelKey: 'ai.providers.deepseek',
    model: 'deepseek-flash',
    endpoints: ['https://api.deepseek.com'],
    aliases: { 'https://api.deepseek.com/v1': 'https://api.deepseek.com' },
  },
  {
    id: 'gemini',
    labelKey: 'ai.providers.gemini',
    model: 'gemini-3.6-flash',
    endpoints: ['https://generativelanguage.googleapis.com/v1beta/openai'],
  },
  {
    id: 'qwen',
    labelKey: 'ai.providers.qwen',
    model: 'qwen3.8-flash',
    endpoints: [
      'https://dashscope.aliyuncs.com/compatible-mode/v1',
      'https://dashscope-intl.aliyuncs.com/compatible-mode/v1',
    ],
  },
  {
    id: 'claude',
    labelKey: 'ai.providers.claude',
    model: 'claude-sonnet-4-6',
    endpoints: ['https://api.anthropic.com/v1'],
  },
];

function matchEndpoint(url: string) {
  const value = url.trim().replace(/\/+$/, '');
  for (const provider of providers) {
    const endpoint = provider.aliases?.[value] ?? value;
    if (provider.endpoints.includes(endpoint)) return { provider, endpoint };
  }
  return null;
}

// CFETS central parity rate on 2026-11-27, used for offline estimates.
const CNY_PER_USD = 6.7075;
const CNY_RATE_DATE = '2026-11-27';

function CompletionMessage({ result }: { result: Completion }) {
  const { t } = useTranslation();
  if (result.type === 'error') {
    return (
      <p className="text-sm font-medium text-error" role="alert">
        {t('ai.errors.' + result.code, { defaultValue: t('ai.errors.workerFailed') })}
      </p>
    );
  }
  return (
    <div className="space-y-1.5">
      {(!result.ok || !result.message) && (
        <p className="text-sm font-medium text-text-primary">
          {result.ok
            ? t('ai.success')
            : t('ai.status.' + result.status, { defaultValue: t('ai.status.failed') })}
        </p>
      )}
      {result.message && (
        <p className="whitespace-pre-wrap text-[15px] leading-7 text-text-primary [overflow-wrap:anywhere]">
          {result.message}
        </p>
      )}
    </div>
  );
}

function ProbeResult() {
  const result = useAiAutomation((state) => state.result);
  const mode = useAiAutomation((state) => state.resultMode);
  return result && mode === 'probe' ? <CompletionMessage result={result} /> : null;
}

function UsageStatistics({ running }: { running: boolean }) {
  const { t, i18n } = useTranslation();
  const [usage, setUsage] = useState<AiUsage | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    let current = true;
    setLoading(true);
    setError(false);
    getAiUsage()
      .then((summary) => {
        if (current) setUsage(summary);
      })
      .catch(() => {
        if (current) setError(true);
      })
      .finally(() => {
        if (current) setLoading(false);
      });
    return () => {
      current = false;
    };
  }, [refresh, running]);

  const currency = new Intl.NumberFormat(i18n.language, {
    style: 'currency',
    currency: 'CNY',
    currencyDisplay: 'narrowSymbol',
    maximumFractionDigits: 6,
  });
  const rate = t('ai.exchangeRate', { rate: CNY_PER_USD, date: CNY_RATE_DATE });

  return (
    <section
      className="mt-5 space-y-3 rounded-xl border border-border bg-bg-secondary p-4"
      aria-labelledby="ai-usage-title"
    >
      <div className="flex items-center justify-between gap-2">
        <h3 id="ai-usage-title" className="text-sm font-semibold text-text-primary">
          {t('ai.usageTitle')}
        </h3>
        <button
          type="button"
          className="grid size-8 place-items-center rounded-lg text-text-secondary hover:bg-bg-hover disabled:opacity-40"
          aria-label={t('ai.usageRefresh')}
          title={t('ai.usageRefresh')}
          disabled={loading}
          onClick={() => setRefresh((value) => value + 1)}
        >
          <RefreshCw aria-hidden="true" className="size-4" />
        </button>
      </div>
      {error && (
        <p role="alert" className="text-sm text-text-secondary">
          {t('ai.usageFailed')}
        </p>
      )}
      {!usage && loading && <p className="text-sm text-text-secondary">{t('ai.usageLoading')}</p>}
      {usage && (
        <>
          <dl className="grid grid-cols-2 gap-3 rounded-lg bg-bg-primary p-3">
            <div>
              <dt className="text-xs text-text-secondary">{t('ai.usageTotal')}</dt>
              <dd
                className="mt-1 text-lg font-semibold tabular-nums text-text-primary"
                title={rate}
              >
                {currency.format(usage.estimated_usd * CNY_PER_USD)}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-text-secondary">{t('ai.usageCalls')}</dt>
              <dd className="mt-1 text-lg font-semibold tabular-nums text-text-primary">
                {new Intl.NumberFormat(i18n.language).format(usage.requests)}
              </dd>
            </div>
          </dl>
          {usage.pending_requests > 0 && (
            <p className="text-xs leading-5 text-text-secondary">
              {t('ai.usagePending', {
                count: usage.pending_requests,
                amount: currency.format(usage.reserved_usd * CNY_PER_USD),
              })}
            </p>
          )}
          <p className="text-xs leading-5 text-text-secondary">{rate}</p>
        </>
      )}
    </section>
  );
}
export function AiSettingsSection() {
  const { t } = useTranslation();
  const start = useAiAutomation((state) => state.start);
  const stop = useAiAutomation((state) => state.stop);
  const active = useAiAutomation((state) => state.active);
  const stopping = useAiAutomation((state) => state.stopping);
  const [saved, setSaved] = useState<AiSettings | null>(null);
  const [baseUrl, setBaseUrl] = useState('');
  const [model, setModel] = useState('');
  const [key, setKey] = useState('');
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<{ key: string; error: boolean }>();

  useEffect(() => {
    if (!isTauri()) return;
    let alive = true;
    void getAiSettings()
      .then((settings) => {
        if (!alive) return;
        setSaved(settings);
        setBaseUrl(settings.base_url);
        setModel(settings.model);
      })
      .catch(() => {
        if (alive) setFeedback({ key: 'ai.errors.credentialRead', error: true });
      });
    return () => {
      alive = false;
    };
  }, []);

  function changeEndpoint(value: string) {
    const previous = matchEndpoint(baseUrl);
    const next = matchEndpoint(value);
    setBaseUrl(value);
    if (next?.endpoint !== previous?.endpoint) {
      setKey('');
      setFeedback(undefined);
      if (next && (!model.trim() || providers.some((provider) => provider.model === model))) {
        setModel(next.provider.model);
      }
    }
  }

  function changeProvider(id: string) {
    const selected = providers.find((provider) => provider.id === id);
    if (!selected) return;
    changeEndpoint(selected.endpoints[0]);
    setModel(selected.model);
  }

  async function save(clear = false) {
    if (!saved || busy || active) return;
    setFeedback(undefined);
    setBusy(true);
    try {
      const settings = clear
        ? await saveAiSettings(saved.base_url, saved.model, undefined, true)
        : await saveAiSettings(baseUrl, model, key.trim() || undefined);
      setSaved(settings);
      setBaseUrl(settings.base_url);
      setModel(settings.model);
      setKey('');
      setFeedback({
        key: clear ? 'ai.keyCleared' : 'ai.settingsSaved',
        error: false,
      });
    } catch (error) {
      const code = typeof error === 'string' ? error : 'credentialWrite';
      setFeedback({ key: 'ai.errors.' + code, error: true });
    } finally {
      setBusy(false);
    }
  }

  if (!isTauri()) return null;
  const dirty = baseUrl !== saved?.base_url || model !== saved?.model || !!key;
  const disabled = busy || !!active || !saved;
  const selectedEndpoint = matchEndpoint(baseUrl);
  const savedEndpoint = matchEndpoint(saved?.base_url ?? '');
  const hasKeyForEndpoint =
    !!selectedEndpoint && selectedEndpoint.endpoint === savedEndpoint?.endpoint && saved?.has_key;
  return (
    <section
      id="section-ai"
      className="space-y-4 rounded-xl border border-border bg-bg-secondary p-4"
    >
      <div className="flex items-center gap-2">
        <Bot className="h-5 w-5 text-accent" aria-hidden="true" />
        <h2 className="text-base font-semibold text-text-primary">{t('ai.settingsTitle')}</h2>
      </div>
      <form
        className="space-y-3"
        onSubmit={(event: FormEvent) => {
          event.preventDefault();
          void save();
        }}
      >
        <label className="block space-y-1 text-sm text-text-secondary">
          <span>{t('ai.provider')}</span>
          <select
            className={inputStyle}
            value={selectedEndpoint?.provider.id ?? ''}
            disabled={disabled}
            onChange={(event) => changeProvider(event.target.value)}
          >
            <option value="" disabled>
              {t('ai.selectProvider')}
            </option>
            {providers.map((provider) => (
              <option key={provider.id} value={provider.id}>
                {t(provider.labelKey)}
              </option>
            ))}
          </select>
        </label>
        <label className="block space-y-1 text-sm text-text-secondary">
          <span>{t('ai.baseUrl')}</span>
          <input
            className={inputStyle}
            type="url"
            autoComplete="off"
            spellCheck={false}
            maxLength={160}
            value={baseUrl}
            disabled={disabled}
            onChange={(event) => changeEndpoint(event.target.value)}
            required
          />
          <span className="block text-xs">{t('ai.supportedProviders')}</span>
        </label>
        <label className="block space-y-1 text-sm text-text-secondary">
          <span>{t('ai.model')}</span>
          <input
            className={inputStyle}
            autoComplete="off"
            spellCheck={false}
            maxLength={128}
            value={model}
            disabled={disabled}
            onChange={(event) => setModel(event.target.value)}
            required
          />
        </label>
        <label className="block space-y-1 text-sm text-text-secondary">
          <span>{t('ai.apiKey')}</span>
          <input
            className={inputStyle}
            type="password"
            autoComplete="new-password"
            maxLength={512}
            value={key}
            disabled={disabled}
            onChange={(event) => setKey(event.target.value)}
          />
        </label>
        <p className="text-xs text-text-secondary">
          {t(hasKeyForEndpoint ? 'ai.keyStored' : 'ai.keyMissing')}
        </p>
        <div className="flex flex-wrap gap-2">
          <button className={primaryStyle} type="submit" disabled={disabled || !dirty}>
            {t('ai.save')}
          </button>
          <button
            className={buttonStyle}
            type="button"
            disabled={disabled || !saved?.has_key || dirty}
            onClick={() => {
              setFeedback(undefined);
              void start('probe');
            }}
          >
            {t('ai.test')}
          </button>
          <button
            className={buttonStyle}
            type="button"
            disabled={disabled || !hasKeyForEndpoint}
            onClick={() => void save(true)}
          >
            {t('ai.clearKey')}
          </button>
          {active === 'probe' && (
            <button
              className={buttonStyle}
              type="button"
              disabled={stopping}
              onClick={() => void stop()}
            >
              {t(stopping ? 'ai.stopping' : 'ai.stop')}
            </button>
          )}
        </div>
      </form>
      {active === 'probe' && (
        <p role="status" className="text-sm text-text-secondary">
          {t('ai.testing')}
        </p>
      )}
      {feedback && (
        <p role={feedback.error ? 'alert' : 'status'} className="text-sm text-text-primary">
          {t(feedback.key, { defaultValue: t('ai.errors.credentialWrite') })}
        </p>
      )}
      {!dirty && !feedback && <ProbeResult />}
      <UsageStatistics running={Boolean(active)} />
    </section>
  );
}

function PresetDetails({ preset }: { preset: AiPreset }) {
  const { t } = useTranslation();
  return (
    <details className="mt-1 rounded-md border border-border px-2 py-1 text-xs text-text-secondary">
      <summary className="cursor-pointer font-medium">{t('ai.details')}</summary>
      <div className="space-y-2 pb-1 pt-2">
        <p>{preset.description}</p>
        <div>
          <p className="font-medium">{t('ai.prerequisites')}</p>
          <ul className="list-disc pl-4">
            {preset.prerequisites.map((step) => (
              <li key={step}>{step}</li>
            ))}
          </ul>
        </div>
        <div>
          <p className="font-medium">{t('ai.steps')}</p>
          <ol className="list-decimal pl-4">
            {preset.steps.map((step) => (
              <li key={step}>{step}</li>
            ))}
          </ol>
        </div>
        <p>
          <strong>{t('ai.completion')}</strong> {preset.completion}
        </p>
        <p>
          <strong>{t('ai.onFailure')}</strong> {preset.on_failure}
        </p>
      </div>
    </details>
  );
}

export function AiWorkspace({
  children,
  compact = false,
}: {
  children: ReactNode;
  compact?: boolean;
}) {
  const { t } = useTranslation();
  const [regular, setRegular] = useState(false);
  if (!isTauri()) return <>{children}</>;

  return (
    <div className={compact ? 'flex flex-col' : 'flex min-h-0 flex-1 flex-col'}>
      <nav
        aria-label={t('ai.workspace')}
        className="flex flex-wrap gap-2 border-b border-border px-3 py-2"
      >
        <button
          className={regular ? buttonStyle : primaryStyle}
          type="button"
          aria-pressed={!regular}
          onClick={() => setRegular(false)}
        >
          <Bot className="mr-1.5 inline h-4 w-4" aria-hidden="true" />
          {t('ai.workspace')}
        </button>
        <button
          className={regular ? primaryStyle : buttonStyle}
          type="button"
          aria-pressed={regular}
          onClick={() => setRegular(true)}
        >
          <LayoutList className="mr-1.5 inline h-4 w-4" aria-hidden="true" />
          {t('ai.regularTasks')}
        </button>
      </nav>
      <div className={regular ? 'hidden' : 'flex min-h-0 flex-1 flex-col'}>
        <AiTaskPanel compact={compact} />
      </div>
      <div className={regular ? 'flex min-h-0 flex-1 flex-col' : 'hidden'}>{children}</div>
    </div>
  );
}

function RunHistory({
  runs,
  activeRunId,
  selectedRunId,
}: {
  runs: AiRun[];
  activeRunId: string | null;
  selectedRunId: string | null;
}) {
  const { t, i18n } = useTranslation();
  const selectRun = useAiAutomation((state) => state.selectRun);
  const updateRunHistory = useAiAutomation((state) => state.updateRunHistory);
  const deleteRun = useAiAutomation((state) => state.deleteRun);
  const menu = useContextMenu();
  const [runToDelete, setRunToDelete] = useState<string | null>(null);
  const pinned = runs.filter((run) => run.pinned && !run.archived);
  const recent = runs.filter((run) => !run.pinned && !run.archived);
  const archived = runs.filter((run) => run.archived);

  function renderRun(run: AiRun) {
    const first = run.previousTurns?.[0] ?? run;
    const title = first.labelKey
      ? t(first.labelKey)
      : first.summary?.split('\n')[0] || t('ai.taskTitle');
    const result = run.result;
    let status = 'ai.interrupted';
    if (result) {
      status =
        result.type === 'error'
          ? 'ai.status.failed'
          : result.ok
            ? 'ai.success'
            : 'ai.status.' + result.status;
    } else if (run.id === activeRunId) {
      status = 'ai.running';
    }
    const running = run.id === activeRunId;
    const items: MenuItem[] = [
      {
        id: 'archive',
        label: t(run.archived ? 'ai.restoreRun' : 'ai.archiveRun'),
        icon: run.archived ? ArchiveRestore : Archive,
        disabled: running,
        onClick: () => updateRunHistory(run.id, { archived: !run.archived }),
      },
    ];
    if (!run.archived) {
      items.unshift({
        id: 'pin',
        label: t(run.pinned ? 'ai.unpinRun' : 'ai.pinRun'),
        icon: run.pinned ? PinOff : Pin,
        onClick: () => updateRunHistory(run.id, { pinned: !run.pinned }),
      });
    }
    items.push({
      id: 'delete',
      label: t('ai.deleteRun'),
      icon: Trash2,
      disabled: running,
      danger: true,
      onClick: () => setRunToDelete(run.id),
    });

    return (
      <div
        key={run.id}
        className="flex min-w-0 items-center rounded-md hover:bg-bg-hover has-[button[aria-current=true]]:bg-bg-hover"
        onContextMenu={(event) => menu.show(event, items)}
      >
        <button
          type="button"
          aria-current={run.id === selectedRunId ? true : undefined}
          className="min-w-0 flex-1 rounded-md px-2 py-1.5 text-left focus-visible:outline-2 focus-visible:-outline-offset-2"
          onClick={() => selectRun(run.id)}
        >
          <span className="flex min-w-0 items-center gap-1.5 text-sm text-text-primary">
            {run.pinned && !run.archived && (
              <Pin aria-hidden="true" className="h-3 w-3 flex-none text-text-secondary" />
            )}
            <span className="truncate" title={title}>
              {title}
            </span>
          </span>
          <span className="block truncate text-xs text-text-secondary">
            {t(status, { defaultValue: t('ai.status.failed') })} ·{' '}
            {new Date(run.startedAt).toLocaleDateString(i18n.language)}
          </span>
        </button>
        <button
          type="button"
          className="mr-1 grid h-7 w-7 flex-none place-items-center rounded-md text-text-secondary hover:bg-bg-secondary hover:text-text-primary focus-visible:outline-2"
          aria-label={t('ai.historyActionsFor', { title })}
          title={t('ai.historyActions')}
          onClick={(event) => {
            const { left, bottom } = event.currentTarget.getBoundingClientRect();
            menu.showAt({ x: left, y: bottom + 4 }, items);
          }}
        >
          <Ellipsis aria-hidden="true" className="h-4 w-4" />
        </button>
      </div>
    );
  }

  return (
    <>
      {pinned.length > 0 && (
        <div className="space-y-0.5">
          <p className="px-2 pt-1 text-xs font-medium text-text-secondary">
            {t('ai.pinnedHistory')}
          </p>
          {pinned.map(renderRun)}
        </div>
      )}
      {recent.map(renderRun)}
      {!pinned.length && !recent.length && (
        <p className="px-2 py-1 text-xs text-text-secondary">{t('ai.historyEmpty')}</p>
      )}
      {archived.length > 0 && (
        <details className="mt-2 space-y-0.5 border-t border-border pt-2">
          <summary className="cursor-pointer px-1 text-xs font-medium text-text-secondary">
            {t('ai.archivedHistory')} · {archived.length}
          </summary>
          {archived.map(renderRun)}
        </details>
      )}
      {menu.state.isOpen && (
        <ContextMenu items={menu.state.items} position={menu.state.position} onClose={menu.hide} />
      )}
      <ConfirmDialog
        open={runToDelete !== null}
        title={t('ai.deleteRun')}
        message={t('ai.deleteRunConfirmation')}
        confirmText={t('ai.deleteRun')}
        cancelText={t('ai.cancel')}
        destructive
        onConfirm={() => {
          if (runToDelete !== null) deleteRun(runToDelete);
          setRunToDelete(null);
        }}
        onCancel={() => setRunToDelete(null)}
      />
    </>
  );
}

function RunExchange({ turn, active }: { turn: AiTurn; active: boolean }) {
  const { t } = useTranslation();
  const liveError = active && turn.events.find((event) => event.type === 'error');
  const bubble =
    'ml-auto w-fit max-w-[88%] rounded-2xl rounded-br-md border border-[color-mix(in_srgb,#4285ca_22%,var(--color-border))] bg-[color-mix(in_srgb,#4285ca_15%,var(--color-bg-primary))] px-4 py-2.5 text-text-primary sm:max-w-[78%]';

  return (
    <>
      <li className={bubble} aria-label={t('ai.you')}>
        <p className="whitespace-pre-wrap text-[15px] leading-7 [overflow-wrap:anywhere]">
          {turn.labelKey ? t(turn.labelKey) : turn.summary}
        </p>
        {turn.preset && <PresetDetails preset={turn.preset} />}
      </li>
      {turn.followUps?.map((entry) => (
        <li key={entry.id} className={bubble} aria-label={t('ai.followUpTitle')}>
          <p className="whitespace-pre-wrap text-[15px] leading-7 [overflow-wrap:anywhere]">
            {entry.text}
          </p>
          {!entry.applied && (
            <p className="mt-1 text-xs text-text-secondary">
              {t(active ? 'ai.followUpQueued' : 'ai.followUpUnused')}
            </p>
          )}
        </li>
      ))}
      {liveError && (
        <li className="mr-auto max-w-[94%] text-sm text-text-secondary">
          <CompletionMessage result={liveError} />
        </li>
      )}
      {turn.events.length > 0 && (
        <li className="mr-auto max-w-[94%] text-sm text-text-secondary">
          <details
            key={active ? 'running' : 'finished'}
            className="max-w-xl rounded-lg border border-border bg-bg-secondary px-3 py-2 text-text-secondary"
          >
            <summary className="cursor-pointer text-xs font-medium">
              {t('ai.progress')} · {turn.events.length}
            </summary>
            <ol className="mt-1.5 max-h-56 space-y-1 overflow-y-auto border-l border-border pl-2">
              {turn.events.map((event, index) => (
                <li key={index} className="mr-4 px-2 py-1">
                  {event.type === 'progress' ? (
                    <p className="whitespace-pre-wrap break-words text-sm text-text-primary">
                      {event.message}
                    </p>
                  ) : (
                    <CompletionMessage result={event} />
                  )}
                </li>
              ))}
            </ol>
          </details>
        </li>
      )}
      {turn.result && (
        <li className="mr-auto max-w-[94%] py-1" aria-label={t('ai.assistant')}>
          <CompletionMessage result={turn.result} />
        </li>
      )}
      {!turn.result && !active && (
        <li className="mr-auto max-w-[94%] text-sm text-text-secondary">{t('ai.interrupted')}</li>
      )}
    </>
  );
}
function AiTaskPanel({ compact }: { compact: boolean }) {
  const { t } = useTranslation();
  const active = useAiAutomation((state) => state.active);
  const activeRunId = useAiAutomation((state) => state.activeRunId);
  const activeSessionId = useAiAutomation((state) => state.activeSessionId);
  const selectedRunId = useAiAutomation((state) => state.selectedRunId);
  const runs = useAiAutomation((state) => state.runs);
  const draft = useAiAutomation((state) => state.draft);
  const updateDraft = useAiAutomation((state) => state.updateDraft);
  const selectRun = useAiAutomation((state) => state.selectRun);
  const newTask = useAiAutomation((state) => state.newTask);
  const stopping = useAiAutomation((state) => state.stopping);
  const start = useAiAutomation((state) => state.start);
  const stop = useAiAutomation((state) => state.stop);
  const followUpAvailable = useAiAutomation((state) => state.followUpAvailable);
  const sendingFollowUp = useAiAutomation((state) => state.sendingFollowUp);
  const sendFollowUp = useAiAutomation((state) => state.sendFollowUp);
  const [followUpDraft, setFollowUpDraft] = useState({
    sessionId: null as string | null,
    text: '',
  });
  const [followUpError, setFollowUpError] = useState({
    sessionId: null as string | null,
    code: '',
  });
  const maaBusy = useAppStore((state) => state.instances.some((instance) => instance.isRunning));
  const updating = useAppStore((state) => state.installStatus === 'installing');
  const openSettings = useAppStore((state) => state.setCurrentPage);
  const [catalog, setCatalog] = useState<AiPreset[]>([]);
  const [modelsByEndpoint, setModelsByEndpoint] = useState<Record<string, string[]>>({});
  const [settings, setSettings] = useState<AiSettings | null>(null);
  const [catalogError, setCatalogError] = useState(false);
  const [catalogAttempt, setCatalogAttempt] = useState(0);
  const log = useRef<HTMLOListElement>(null);
  const goalInput = useRef<HTMLTextAreaElement>(null);
  const selectedRun = runs.find((run) => run.id === selectedRunId);
  const { presetId, goal, options } = draft;

  useEffect(() => {
    let alive = true;
    void getAiCatalog()
      .then((result) => {
        if (!alive) return;
        setCatalog(result.presets);
        setModelsByEndpoint(result.modelsByEndpoint);
      })
      .catch(() => {
        if (alive) setCatalogError(true);
      });
    return () => {
      alive = false;
    };
  }, [catalogAttempt]);

  useEffect(() => {
    let alive = true;
    void getAiSettings()
      .then((result) => {
        if (alive) setSettings(result);
      })
      .catch(() => {
        if (alive) setSettings(null);
      });
    return () => {
      alive = false;
    };
  }, []);

  useEffect(() => {
    if (log.current) log.current.scrollTop = log.current.scrollHeight;
  }, [selectedRun?.id, selectedRun?.sessionId, selectedRun?.followUps, selectedRun?.result]);

  const preset = selectedRun ? undefined : catalog.find((item) => item.id === presetId);
  const endpoint = settings?.base_url.trim().replace(/\/+$/, '') ?? '';
  const providerModels = modelsByEndpoint[endpoint];
  const defaultModel = settings?.model ?? '';
  const modelOptions = providerModels ?? (defaultModel ? [defaultModel] : []);
  const model = modelOptions.includes(draft.model) ? draft.model : defaultModel;
  const supportedModel = !providerModels || providerModels.includes(model);
  const busy = !!active || maaBusy || updating;
  const controls = preset?.options ?? [];
  const values = Object.fromEntries(
    controls.map((option) => [option.key, options[option.key] ?? option.default]),
  );
  const invalid = controls.some((option) => {
    const value = values[option.key];
    return option.type === 'queues'
      ? !Array.isArray(value) || value.length === 0
      : typeof value !== 'number' ||
          !Number.isInteger(value) ||
          value < option.min ||
          value > option.max;
  });
  const canSend = !busy && !invalid && supportedModel && (!!preset || !!goal.trim());
  const isRunning = active && active !== 'probe';
  const activeModel = runs.find((run) => run.id === activeRunId)?.model || model;
  const showingActiveRun = selectedRun?.id === activeRunId && !selectedRun?.result;
  const editingFollowUp = showingActiveRun && active === 'run';
  const followUpText = followUpDraft.sessionId === activeSessionId ? followUpDraft.text : '';
  const canSendFollowUp =
    editingFollowUp &&
    followUpAvailable &&
    !stopping &&
    !sendingFollowUp &&
    Boolean(followUpText.trim());
  useEffect(() => {
    if (editingFollowUp && followUpAvailable && document.activeElement === document.body) {
      goalInput.current?.focus();
    }
  }, [editingFollowUp, followUpAvailable]);

  function openDraft(id?: string) {
    newTask(id);
    goalInput.current?.focus();
  }

  function setOption(key: string, value: OptionValue) {
    updateDraft({ options: { ...options, [key]: value } });
  }

  function handleGoalKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === 'Escape' && showingActiveRun && !stopping && !event.nativeEvent.isComposing) {
      event.preventDefault();
      void stop();
      return;
    }
    if (event.key !== 'Enter' || event.nativeEvent.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    if (event.ctrlKey || event.metaKey || event.shiftKey) return;

    const input = event.currentTarget;
    if (event.altKey) {
      const { value, selectionStart, selectionEnd, maxLength } = input;
      if (value.length - (selectionEnd - selectionStart) >= maxLength) return;
      input.setRangeText('\n', selectionStart, selectionEnd, 'end');
      if (editingFollowUp) {
        setFollowUpDraft({ sessionId: activeSessionId, text: input.value });
      } else {
        updateDraft({ goal: input.value });
      }
    } else if ((editingFollowUp ? canSendFollowUp : canSend) && !event.repeat) {
      input.form?.requestSubmit();
    }
  }

  async function submitFollowUp(event: FormEvent) {
    event.preventDefault();
    if (!canSendFollowUp || !activeSessionId) return;
    const sessionId = activeSessionId;
    setFollowUpError({ sessionId, code: '' });
    try {
      await sendFollowUp(followUpText);
      setFollowUpDraft((draft) =>
        draft.sessionId === sessionId && draft.text === followUpText
          ? { sessionId, text: '' }
          : draft,
      );
    } catch (error) {
      setFollowUpError({
        sessionId,
        code: typeof error === 'string' ? error : 'followUpUnavailable',
      });
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!canSend) return;
    const extra = goal.trim();
    const summary = [
      extra,
      preset?.label,
      ...controls.map((option) => option.label + ' ' + String(values[option.key])),
    ]
      .filter(Boolean)
      .join('\n');
    void start('run', {
      presetId: preset?.id,
      options: values,
      goal: extra || undefined,
      model: model || undefined,
      summary,
      preset,
      continueRunId: selectedRun?.id,
    });
    updateDraft({ goal: '', presetId: '', options: {} });
  }

  return (
    <section
      className={
        compact
          ? 'flex min-h-[28rem] flex-1 flex-col'
          : 'grid min-h-0 flex-1 grid-cols-[clamp(9.75rem,26%,13.75rem)_minmax(0,1fr)]'
      }
      aria-labelledby="ai-chat-title"
    >
      <aside
        className={
          compact
            ? 'space-y-2 border-b border-border bg-bg-secondary px-3 py-2'
            : 'min-w-0 space-y-4 overflow-y-auto border-r border-border bg-bg-secondary p-3'
        }
      >
        <button
          className={buttonStyle + ' w-full text-left'}
          type="button"
          onClick={() => openDraft()}
        >
          <Plus className="mr-1.5 inline h-4 w-4" aria-hidden="true" />
          {t('ai.newTask')}
        </button>
        <details className="space-y-1" open={!compact}>
          <summary className="cursor-pointer text-xs font-medium text-text-secondary">
            {t('ai.preset')}
          </summary>
          <ul className="space-y-0.5">
            {catalog.map((item) => (
              <li key={item.id}>
                <button
                  type="button"
                  aria-pressed={item.id === presetId && !selectedRun}
                  className="block w-full truncate rounded-md px-2 py-1.5 text-left text-sm text-text-primary hover:bg-bg-hover aria-pressed:bg-bg-hover"
                  onClick={() => openDraft(item.id)}
                >
                  {item.label}
                </button>
              </li>
            ))}
          </ul>
          {!catalog.length && !catalogError && (
            <p className="px-2 py-1 text-xs text-text-secondary">{t('ai.loadingPresets')}</p>
          )}
          {catalogError && (
            <div className="space-y-1 px-2 text-xs text-text-secondary">
              <p role="status">{t('ai.errors.presetsFailed')}</p>
              <button
                type="button"
                className={buttonStyle}
                onClick={() => {
                  setCatalogError(false);
                  setCatalogAttempt((value) => value + 1);
                }}
              >
                {t('ai.retry')}
              </button>
            </div>
          )}
        </details>
        <details className="space-y-1" open={!compact}>
          <summary className="cursor-pointer text-xs font-medium text-text-secondary">
            {t('ai.history')}
          </summary>
          <RunHistory runs={runs} activeRunId={activeRunId} selectedRunId={selectedRunId} />
        </details>
      </aside>

      <div className="flex min-h-0 min-w-0 flex-1 flex-col bg-bg-primary">
        <header className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-3 py-2">
          <h2
            id="ai-chat-title"
            className="flex items-center gap-2 text-sm font-semibold text-text-primary"
          >
            {t('ai.taskTitle')}
            {isRunning && (
              <span className="text-xs font-normal text-text-secondary">
                {t(stopping ? 'ai.stopping' : 'ai.running')}
              </span>
            )}
          </h2>
          <div className="flex flex-wrap gap-2">
            {activeRunId && activeRunId !== selectedRunId && (
              <button className={buttonStyle} type="button" onClick={() => selectRun(activeRunId)}>
                {t('ai.viewRunning')}
              </button>
            )}
            <button className={buttonStyle} type="button" onClick={() => openSettings('settings')}>
              {t('ai.openSettings')}
            </button>
          </div>
        </header>
        {selectedRun ? (
          <ol
            ref={log}
            role="log"
            aria-label={t('ai.progress')}
            className={
              'min-h-0 flex-1 space-y-5 overflow-y-auto px-4 py-6 sm:px-7 ' +
              (compact ? ' max-h-[24rem]' : '')
            }
          >
            {selectedRun.previousTurns?.map((turn, index) => (
              <RunExchange key={turn.sessionId ?? index} turn={turn} active={false} />
            ))}
            <RunExchange
              key={selectedRun.sessionId ?? selectedRun.id}
              turn={selectedRun}
              active={showingActiveRun}
            />
          </ol>
        ) : (
          <div className="flex min-h-20 flex-1 flex-col justify-center gap-2 px-4 py-6 sm:px-6">
            <h3 className="text-lg font-semibold text-text-primary">{t('ai.emptyTitle')}</h3>
            <p className="text-sm text-text-secondary">{t('ai.emptyHint')}</p>
          </div>
        )}
        <form
          className="border-t border-border px-3 py-3 sm:px-5"
          onSubmit={editingFollowUp ? submitFollowUp : submit}
        >
          <div className="mx-auto max-w-4xl space-y-2.5">
            {!editingFollowUp && (
              <>
                {preset && (
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-xs font-medium text-text-primary">{preset.label}</span>
                    <button
                      className={buttonStyle}
                      type="button"
                      onClick={() => updateDraft({ presetId: '', options: {} })}
                    >
                      {t('ai.clearPreset')}
                    </button>
                    <PresetDetails preset={preset} />
                  </div>
                )}
                {controls.length > 0 && (
                  <div className="flex flex-wrap items-start gap-2">
                    {controls.map((option) =>
                      option.type === 'queues' ? (
                        <fieldset
                          key={option.key}
                          className="rounded-md border border-border px-2 pb-2"
                          disabled={busy}
                        >
                          <legend className="text-xs text-text-secondary">{option.label}</legend>
                          <div className="flex gap-2">
                            {Array.from(
                              { length: option.max - option.min + 1 },
                              (_, i) => i + option.min,
                            ).map((queue) => {
                              const value = values[option.key];
                              const queues = Array.isArray(value) ? value : [];
                              const checked = queues.includes(queue);
                              return (
                                <label
                                  key={queue}
                                  className="flex items-center gap-1 text-sm text-text-primary"
                                >
                                  <input
                                    type="checkbox"
                                    checked={checked}
                                    onChange={() =>
                                      setOption(
                                        option.key,
                                        checked
                                          ? queues.filter((item) => item !== queue)
                                          : [...queues, queue].sort((a, b) => a - b),
                                      )
                                    }
                                  />
                                  {queue}
                                </label>
                              );
                            })}
                          </div>
                        </fieldset>
                      ) : (
                        <label key={option.key} className="space-y-1 text-xs text-text-secondary">
                          <span className="block">{option.label}</span>
                          <input
                            className={inputStyle + ' w-24'}
                            type="number"
                            min={option.min}
                            max={option.max}
                            value={String(values[option.key])}
                            disabled={busy}
                            required
                            onChange={(event) =>
                              setOption(
                                option.key,
                                event.target.value === '' ? NaN : Number(event.target.value),
                              )
                            }
                          />
                        </label>
                      ),
                    )}
                  </div>
                )}
              </>
            )}
            <div className="rounded-2xl border border-border bg-bg-secondary focus-within:border-blue-500/60">
              <textarea
                ref={goalInput}
                className="block max-h-52 min-h-16 w-full resize-y rounded-t-2xl bg-transparent px-4 pb-1 pt-3 text-[15px] leading-6 text-text-primary placeholder:text-text-tertiary focus:outline-none disabled:opacity-60"
                rows={2}
                maxLength={800}
                value={editingFollowUp ? followUpText : goal}
                disabled={editingFollowUp && (followUpAvailable !== true || stopping)}
                onChange={(event) => {
                  const text = event.target.value;
                  if (editingFollowUp) setFollowUpDraft({ sessionId: activeSessionId, text });
                  else updateDraft({ goal: text });
                }}
                onKeyDown={handleGoalKeyDown}
                aria-label={t(editingFollowUp ? 'ai.followUpTitle' : 'ai.taskGoal')}
                aria-describedby="ai-compose-shortcuts"
                placeholder={
                  editingFollowUp
                    ? t(
                        followUpAvailable === true
                          ? 'ai.followUpPlaceholder'
                          : followUpAvailable === false
                            ? 'ai.followUpFixed'
                            : 'ai.followUpPreparing',
                      )
                    : t(
                        selectedRun
                          ? 'ai.continuePlaceholder'
                          : preset
                            ? 'ai.goalPlaceholder'
                            : 'ai.taskGoalPlaceholder',
                      )
                }
              />
              <span id="ai-compose-shortcuts" className="sr-only">
                {t(editingFollowUp ? 'ai.followUpShortcuts' : 'ai.composeShortcuts')}
              </span>
              <div className="flex min-h-12 items-center justify-between gap-3 px-3 pb-2 pt-1">
                <div className="min-w-0 flex-1">
                  {isRunning ? (
                    <span
                      className="block truncate px-1.5 text-sm font-medium text-text-primary"
                      title={activeModel}
                    >
                      {activeModel}
                    </span>
                  ) : (
                    <select
                      className="max-w-full min-w-0 cursor-pointer truncate rounded-md bg-transparent px-1.5 py-1 text-sm font-medium text-text-primary hover:bg-bg-hover focus-visible:outline-2 focus-visible:outline-blue-600 disabled:cursor-default"
                      aria-label={t('ai.model')}
                      value={model}
                      disabled={busy || !modelOptions.length}
                      onChange={(event) => updateDraft({ model: event.target.value })}
                    >
                      {!modelOptions.length && (
                        <option value="">{t('ai.selectModelInSettings')}</option>
                      )}
                      {!supportedModel && (
                        <option value={model} disabled>
                          {model}
                        </option>
                      )}
                      {modelOptions.map((item) => (
                        <option key={item} value={item}>
                          {item}
                        </option>
                      ))}
                    </select>
                  )}
                </div>
                <div className="flex shrink-0 items-center gap-2">
                  {!isRunning && (
                    <button
                      type="button"
                      className="grid size-8 place-items-center rounded-lg text-text-secondary hover:bg-bg-hover hover:text-text-primary focus-visible:outline-2 focus-visible:outline-blue-600 disabled:opacity-35"
                      disabled={busy}
                      aria-label={t('ai.replay')}
                      title={t('ai.replay')}
                      onClick={() =>
                        void start('replay', {
                          labelKey: 'ai.replay',
                          continueRunId: selectedRun?.id,
                        })
                      }
                    >
                      <RotateCcw aria-hidden="true" className="size-4" />
                    </button>
                  )}
                  {(!isRunning || (editingFollowUp && followUpAvailable === true)) && (
                    <button
                      type="submit"
                      className="grid size-9 place-items-center rounded-xl bg-blue-700 text-white transition-colors hover:bg-blue-800 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-600 disabled:cursor-default disabled:bg-blue-700/30"
                      disabled={editingFollowUp ? !canSendFollowUp : !canSend}
                      aria-label={t(editingFollowUp ? 'ai.sendFollowUp' : 'ai.sendMessage')}
                      title={t(editingFollowUp ? 'ai.sendFollowUp' : 'ai.sendMessage')}
                    >
                      <ArrowUp aria-hidden="true" className="size-[19px]" strokeWidth={2.25} />
                    </button>
                  )}
                  {isRunning && (
                    <button
                      type="button"
                      className="grid size-9 place-items-center rounded-xl bg-[#284766] text-white transition-colors hover:bg-[#203850] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-600 disabled:opacity-50"
                      disabled={stopping}
                      aria-label={t(stopping ? 'ai.interrupting' : 'ai.interrupt')}
                      title={t(stopping ? 'ai.interrupting' : 'ai.interrupt')}
                      onClick={() => void stop()}
                    >
                      <Square aria-hidden="true" className="size-3.5 fill-current" />
                    </button>
                  )}
                </div>
              </div>
            </div>
            {editingFollowUp ? (
              followUpError.sessionId === activeSessionId &&
              followUpError.code && (
                <p role="alert" className="text-sm text-error">
                  {t('ai.errors.' + followUpError.code, {
                    defaultValue: t('ai.errors.followUpUnavailable'),
                  })}
                </p>
              )
            ) : (
              <>
                {!supportedModel && (
                  <p className="text-xs text-text-secondary">{t('ai.errors.invalidModel')}</p>
                )}
                {maaBusy && <p className="text-sm text-text-secondary">{t('ai.errors.maaBusy')}</p>}
              </>
            )}
          </div>
        </form>
      </div>
    </section>
  );
}
