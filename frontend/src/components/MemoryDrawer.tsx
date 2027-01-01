import { useCallback, useEffect, useMemo, useState } from 'react';
import type React from 'react';
import { X } from 'lucide-react';
import { authHeaders } from '../lib/api';
import { hub } from '../lib/phone';

type MemoryTier = 'core' | 'vault';
type Tab = 'core' | 'persona' | 'vault';

type MemoryItem = {
  id: number;
  fact: string;
  tier: MemoryTier;
  topic: string;
  ts: number | null;
  updated_at: number | null;
};

type MemorySummary = {
  core_count: number;
  core_chars: number;
  max_core_chars: number;
  vault_count: number;
};

type PersonaEntry = {
  id: string;
  name: string;
  instructions: string;
  builtin?: boolean;
};

type PersonaLibrary = {
  enabled: boolean;
  active_id: string;
  personas: PersonaEntry[];
  name: string;
  instructions: string;
};

const EMPTY_SUMMARY: MemorySummary = {
  core_count: 0,
  core_chars: 0,
  max_core_chars: 1600,
  vault_count: 0,
};

async function errorDetail(r: Response): Promise<string> {
  try {
    const data = (await r.json()) as { detail?: string };
    if (typeof data?.detail === 'string' && data.detail.trim()) return data.detail;
  } catch {
    // ignore invalid JSON error bodies
  }
  if (r.status === 403) return 'Owner lock is on. Unlock in Settings to edit.';
  return `Request failed (${r.status}).`;
}

export function MemoryDrawer({ onClose }: { onClose: () => void }) {
  const [tab, setTab] = useState<Tab>('core');
  const [items, setItems] = useState<MemoryItem[]>([]);
  const [summary, setSummary] = useState<MemorySummary>(EMPTY_SUMMARY);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const [coreDraft, setCoreDraft] = useState('');
  const [vaultTopic, setVaultTopic] = useState('');
  const [vaultDraft, setVaultDraft] = useState('');
  const [topicFilter, setTopicFilter] = useState('All');

  const [editingId, setEditingId] = useState<number | null>(null);
  const [editFact, setEditFact] = useState('');
  const [editTopic, setEditTopic] = useState('');

  const [personaLibrary, setPersonaLibrary] = useState<PersonaLibrary>({
    enabled: true,
    active_id: '',
    personas: [],
    name: '',
    instructions: '',
  });
  const [editPersonaName, setEditPersonaName] = useState('');
  const [editPersonaInstructions, setEditPersonaInstructions] = useState('');
  const [creatingPersona, setCreatingPersona] = useState(false);
  const [newPersonaName, setNewPersonaName] = useState('');
  const [newPersonaInstructions, setNewPersonaInstructions] = useState('');
  const [personaNotice, setPersonaNotice] = useState('');

  const applyPersonaLibrary = useCallback((data: PersonaLibrary) => {
    const personas = Array.isArray(data.personas) ? data.personas : [];
    const active =
      personas.find((p) => p.id === data.active_id) ?? personas[0] ?? null;
    setPersonaLibrary({
      enabled: Boolean(data.enabled),
      active_id: active?.id ?? data.active_id ?? '',
      personas,
      name: active?.name ?? data.name ?? '',
      instructions: active?.instructions ?? data.instructions ?? '',
    });
    setEditPersonaName(active?.name ?? data.name ?? '');
    setEditPersonaInstructions(active?.instructions ?? data.instructions ?? '');
  }, []);

  const loadMemories = useCallback(async () => {
    const r = await fetch(`${hub()}/v1/ultron/memory?tier=all&topic=`, {
      headers: authHeaders(),
    });
    if (!r.ok) throw new Error(await errorDetail(r));
    const data = (await r.json()) as { items: MemoryItem[]; summary: MemorySummary };
    setItems(Array.isArray(data.items) ? data.items : []);
    setSummary(data.summary ?? EMPTY_SUMMARY);
  }, []);

  const loadPersona = useCallback(async () => {
    const r = await fetch(`${hub()}/v1/ultron/persona`, {
      headers: authHeaders(),
    });
    if (!r.ok) throw new Error(await errorDetail(r));
    const data = (await r.json()) as PersonaLibrary;
    applyPersonaLibrary(data);
  }, [applyPersonaLibrary]);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError('');
    Promise.all([loadMemories(), loadPersona()])
      .catch((err) => {
        if (alive) setError(err instanceof Error ? err.message : 'Could not load memory.');
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [loadMemories, loadPersona]);

  const coreItems = useMemo(() => items.filter((i) => i.tier === 'core'), [items]);
  const vaultItems = useMemo(() => items.filter((i) => i.tier === 'vault'), [items]);

  const vaultTopics = useMemo(() => {
    const seen = new Map<string, string>();
    for (const item of vaultItems) {
      const t = item.topic.trim();
      if (!t) continue;
      const key = t.toLowerCase();
      if (!seen.has(key)) seen.set(key, t);
    }
    return ['All', ...[...seen.values()].sort((a, b) => a.localeCompare(b))];
  }, [vaultItems]);

  useEffect(() => {
    if (topicFilter !== 'All' && !vaultTopics.includes(topicFilter)) {
      setTopicFilter('All');
    }
  }, [topicFilter, vaultTopics]);

  const visibleVaultItems = useMemo(() => {
    if (topicFilter === 'All') return vaultItems;
    const target = topicFilter.toLowerCase();
    return vaultItems.filter((i) => i.topic.trim().toLowerCase() === target);
  }, [topicFilter, vaultItems]);

  const createMemory = async (tier: MemoryTier, fact: string, topic = '') => {
    const cleanFact = fact.trim();
    if (!cleanFact) return;
    setBusy(true);
    setError('');
    try {
      const r = await fetch(`${hub()}/v1/ultron/memory`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ fact: cleanFact, tier, topic: topic.trim() }),
      });
      if (!r.ok) {
        setError(await errorDetail(r));
        return;
      }
      if (tier === 'core') setCoreDraft('');
      else setVaultDraft('');
      await loadMemories();
    } catch {
      setError('Could not reach Ultron.');
    } finally {
      setBusy(false);
    }
  };

  const patchMemory = async (
    id: number,
    patch: { fact?: string; tier?: MemoryTier; topic?: string },
  ) => {
    setBusy(true);
    setError('');
    try {
      const r = await fetch(`${hub()}/v1/ultron/memory/${id}`, {
        method: 'PATCH',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify(patch),
      });
      if (!r.ok) {
        setError(await errorDetail(r));
        return;
      }
      setEditingId(null);
      await loadMemories();
    } catch {
      setError('Could not reach Ultron.');
    } finally {
      setBusy(false);
    }
  };

  const removeMemory = async (id: number) => {
    setBusy(true);
    setError('');
    try {
      const r = await fetch(`${hub()}/v1/ultron/memory/${id}`, {
        method: 'DELETE',
        headers: authHeaders(),
      });
      if (!r.ok) {
        setError(await errorDetail(r));
        return;
      }
      if (editingId === id) setEditingId(null);
      await loadMemories();
    } catch {
      setError('Could not reach Ultron.');
    } finally {
      setBusy(false);
    }
  };

  const mutatePersona = async (
    body: Record<string, unknown>,
    notice: string,
    onSuccess?: () => void,
  ) => {
    setBusy(true);
    setError('');
    setPersonaNotice('');
    try {
      const r = await fetch(`${hub()}/v1/ultron/persona`, {
        method: 'PUT',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify(body),
      });
      if (!r.ok) {
        setError(await errorDetail(r));
        return;
      }
      const saved = (await r.json()) as PersonaLibrary;
      applyPersonaLibrary(saved);
      onSuccess?.();
      setPersonaNotice(notice);
    } catch {
      setError('Could not reach Ultron.');
    } finally {
      setBusy(false);
    }
  };

  const activePersona =
    personaLibrary.personas.find((p) => p.id === personaLibrary.active_id) ??
    personaLibrary.personas[0] ??
    null;

  const startEdit = (item: MemoryItem) => {
    setError('');
    setEditingId(item.id);
    setEditFact(item.fact);
    setEditTopic(item.topic);
  };

  const onCoreSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    void createMemory('core', coreDraft);
  };

  const onVaultSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    void createMemory('vault', vaultDraft, vaultTopic);
  };

  const pct = summary.max_core_chars > 0
    ? Math.min(100, Math.round((summary.core_chars / summary.max_core_chars) * 100))
    : 0;

  return (
    <div className="jv-scrim" onClick={onClose}>
      <aside
        className="jv-drawer jv-memory"
        role="dialog"
        aria-label="Memory and Persona"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="jv-drawer-head">
          <h2>Memory</h2>
          <button className="jv-icon" onClick={onClose} aria-label="Close memory">
            <X size={18} />
          </button>
        </div>

        <div className="jv-mem-tabs" role="tablist" aria-label="Memory sections">
          {(['core', 'persona', 'vault'] as Tab[]).map((key) => (
            <button
              key={key}
              type="button"
              role="tab"
              aria-selected={tab === key}
              className={tab === key ? 'on' : ''}
              onClick={() => {
                setTab(key);
                setError('');
                setPersonaNotice('');
                setEditingId(null);
              }}
            >
              {key === 'core' ? 'Core' : key === 'persona' ? 'Persona' : 'Vault'}
            </button>
          ))}
        </div>

        {error && (
          <p className="jv-mem-err" role="alert">
            {error}
          </p>
        )}

        {loading ? (
          <p className="jv-hint">Loading…</p>
        ) : tab === 'core' ? (
          <div className="jv-mem-pane" role="tabpanel">
            <div className="jv-mem-budget">
              <span>
                {summary.core_count} facts · {summary.core_chars} / {summary.max_core_chars} chars
              </span>
              <div className="jv-mem-meter" aria-hidden>
                <span style={{ width: `${pct}%` }} />
              </div>
            </div>
            <p className="jv-hint">Always in Ultron&apos;s mind — keep it short and personal</p>

            <form className="jv-mem-add" onSubmit={onCoreSubmit}>
              <input
                type="text"
                value={coreDraft}
                onChange={(e) => setCoreDraft(e.target.value)}
                placeholder="Add a core fact…"
                maxLength={300}
                aria-label="New core fact"
              />
              <button
                type="submit"
                className="jv-reset jv-go"
                disabled={busy || !coreDraft.trim()}
              >
                Add
              </button>
            </form>

            {coreItems.length === 0 ? (
              <p className="jv-hint">No core facts saved yet.</p>
            ) : (
              <ul className="jv-mem-list">
                {coreItems.map((item) => (
                  <li key={item.id} className="jv-mem-card">
                    {editingId === item.id ? (
                      <div className="jv-mem-edit">
                        <textarea
                          rows={2}
                          value={editFact}
                          onChange={(e) => setEditFact(e.target.value)}
                          maxLength={300}
                          aria-label="Edit core fact"
                        />
                        <div className="jv-mem-actions">
                          <button
                            type="button"
                            className="jv-reset jv-go"
                            disabled={busy || !editFact.trim()}
                            onClick={() => void patchMemory(item.id, { fact: editFact })}
                          >
                            Save
                          </button>
                          <button
                            type="button"
                            className="jv-reset"
                            onClick={() => setEditingId(null)}
                          >
                            Cancel
                          </button>
                        </div>
                      </div>
                    ) : (
                      <>
                        <p className="jv-mem-text">{item.fact}</p>
                        <div className="jv-mem-actions">
                          <button type="button" className="jv-reset" onClick={() => startEdit(item)}>
                            Edit
                          </button>
                          <button
                            type="button"
                            className="jv-reset"
                            disabled={busy}
                            onClick={() => void patchMemory(item.id, { tier: 'vault' })}
                          >
                            Move to Vault
                          </button>
                          <button
                            type="button"
                            className="jv-reset jv-mem-del"
                            disabled={busy}
                            onClick={() => void removeMemory(item.id)}
                          >
                            Delete
                          </button>
                        </div>
                      </>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </div>
        ) : tab === 'persona' ? (
          <div className="jv-mem-pane" role="tabpanel">
            <label className="jv-check">
              <input
                type="checkbox"
                checked={personaLibrary.enabled}
                disabled={busy}
                onChange={(e) => {
                  const next = e.target.checked;
                  void mutatePersona(
                    { enabled: next },
                    next ? 'Enabled.' : 'Disabled.',
                  );
                }}
              />
              Persona active
            </label>

            <div className="jv-persona-head">
              <span className="jv-hint">Saved personas</span>
              <button
                type="button"
                className="jv-reset"
                disabled={busy}
                onClick={() => {
                  setCreatingPersona((open) => !open);
                  setError('');
                  setPersonaNotice('');
                }}
              >
                {creatingPersona ? 'Close' : '+ New persona'}
              </button>
            </div>

            <div className="jv-persona-list" role="radiogroup" aria-label="Saved personas">
              {personaLibrary.personas.map((entry) => {
                const isActive = entry.id === personaLibrary.active_id;
                return (
                  <button
                    key={entry.id}
                    type="button"
                    role="radio"
                    aria-checked={isActive}
                    disabled={busy}
                    className={`jv-persona-card ${isActive ? 'on' : ''}`}
                    onClick={() => {
                      if (!isActive) {
                        void mutatePersona({ active_id: entry.id }, 'Switched.');
                      }
                    }}
                  >
                    <span className="jv-persona-dot" aria-hidden />
                    <span className="jv-persona-name">{entry.name}</span>
                    {isActive && <span className="jv-mem-badge">Active</span>}
                  </button>
                );
              })}
            </div>

            {creatingPersona && (
              <form
                className="jv-mem-card jv-mem-edit"
                onSubmit={(e) => {
                  e.preventDefault();
                  void mutatePersona(
                    {
                      create: true,
                      name: newPersonaName,
                      instructions: newPersonaInstructions,
                    },
                    'Created.',
                    () => {
                      setCreatingPersona(false);
                      setNewPersonaName('');
                      setNewPersonaInstructions('');
                    },
                  );
                }}
              >
                <label>
                  New persona name
                  <input
                    type="text"
                    value={newPersonaName}
                    onChange={(e) => setNewPersonaName(e.target.value)}
                    placeholder="e.g. Ultron · Mentor"
                  />
                </label>
                <label>
                  Instructions
                  <textarea
                    rows={14}
                    value={newPersonaInstructions}
                    onChange={(e) => setNewPersonaInstructions(e.target.value)}
                    placeholder="Voice, tone, and style instructions…"
                  />
                </label>
                <div className="jv-mem-actions">
                  <button
                    type="submit"
                    className="jv-reset jv-go"
                    disabled={
                      busy ||
                      !newPersonaName.trim() ||
                      !newPersonaInstructions.trim()
                    }
                  >
                    Create
                  </button>
                  <button
                    type="button"
                    className="jv-reset"
                    onClick={() => {
                      setCreatingPersona(false);
                      setNewPersonaName('');
                      setNewPersonaInstructions('');
                    }}
                  >
                    Cancel
                  </button>
                </div>
              </form>
            )}

            {activePersona && (
              <div className="jv-mem-card jv-mem-edit">
                <label>
                  Name
                  <input
                    type="text"
                    value={editPersonaName}
                    onChange={(e) => {
                      setEditPersonaName(e.target.value);
                      setPersonaNotice('');
                    }}
                    placeholder="Ultron · Elijah + Rebekah"
                  />
                </label>

                <label>
                  Instructions
                  <textarea
                    rows={14}
                    value={editPersonaInstructions}
                    onChange={(e) => {
                      setEditPersonaInstructions(e.target.value);
                      setPersonaNotice('');
                    }}
                    placeholder="Voice, tone, and style instructions…"
                  />
                </label>

                <div className="jv-mem-actions">
                  <button
                    type="button"
                    className="jv-reset jv-go"
                    disabled={
                      busy ||
                      !editPersonaName.trim() ||
                      !editPersonaInstructions.trim()
                    }
                    onClick={() =>
                      void mutatePersona(
                        {
                          id: activePersona.id,
                          name: editPersonaName,
                          instructions: editPersonaInstructions,
                        },
                        'Saved.',
                      )
                    }
                  >
                    Save changes
                  </button>
                  {!activePersona.builtin && (
                    <button
                      type="button"
                      className="jv-reset jv-mem-del"
                      disabled={busy}
                      onClick={() =>
                        void mutatePersona(
                          { delete_id: activePersona.id },
                          'Deleted.',
                        )
                      }
                    >
                      Delete
                    </button>
                  )}
                  <button
                    type="button"
                    className="jv-reset"
                    disabled={busy}
                    onClick={() =>
                      void mutatePersona({ reset: true }, 'Reset to defaults.')
                    }
                  >
                    Reset defaults
                  </button>
                </div>
              </div>
            )}

            {personaNotice && (
              <p className="jv-mem-ok" role="status">
                {personaNotice}
              </p>
            )}
          </div>
        ) : (
          <div className="jv-mem-pane" role="tabpanel">
            <p className="jv-hint">Never auto-injected — Ultron only reads this when you ask.</p>

            <div className="jv-mem-pills" role="group" aria-label="Filter vault by topic">
              {vaultTopics.map((t) => (
                <button
                  key={t}
                  type="button"
                  className={topicFilter === t ? 'on' : ''}
                  onClick={() => setTopicFilter(t)}
                >
                  {t}
                </button>
              ))}
            </div>

            <form className="jv-mem-vault-add" onSubmit={onVaultSubmit}>
              <input
                type="text"
                value={vaultTopic}
                onChange={(e) => setVaultTopic(e.target.value)}
                placeholder="Work, Projects, Notes"
                maxLength={80}
                aria-label="Vault topic"
              />
              <textarea
                rows={3}
                value={vaultDraft}
                onChange={(e) => setVaultDraft(e.target.value)}
                placeholder="Add a detailed note to Vault…"
                maxLength={1200}
                aria-label="New vault note"
              />
              <button
                type="submit"
                className="jv-reset jv-go"
                disabled={busy || !vaultDraft.trim()}
              >
                Add to Vault
              </button>
            </form>

            {visibleVaultItems.length === 0 ? (
              <p className="jv-hint">No vault notes match this filter.</p>
            ) : (
              <ul className="jv-mem-list">
                {visibleVaultItems.map((item) => (
                  <li key={item.id} className="jv-mem-card">
                    {editingId === item.id ? (
                      <div className="jv-mem-edit">
                        <input
                          type="text"
                          value={editTopic}
                          onChange={(e) => setEditTopic(e.target.value)}
                          placeholder="Topic"
                          maxLength={80}
                          aria-label="Edit vault topic"
                        />
                        <textarea
                          rows={3}
                          value={editFact}
                          onChange={(e) => setEditFact(e.target.value)}
                          maxLength={1200}
                          aria-label="Edit vault note"
                        />
                        <div className="jv-mem-actions">
                          <button
                            type="button"
                            className="jv-reset jv-go"
                            disabled={busy || !editFact.trim()}
                            onClick={() =>
                              void patchMemory(item.id, { fact: editFact, topic: editTopic })
                            }
                          >
                            Save
                          </button>
                          <button
                            type="button"
                            className="jv-reset"
                            onClick={() => setEditingId(null)}
                          >
                            Cancel
                          </button>
                        </div>
                      </div>
                    ) : (
                      <>
                        {item.topic && <span className="jv-mem-badge">{item.topic}</span>}
                        <p className="jv-mem-text">{item.fact}</p>
                        <div className="jv-mem-actions">
                          <button type="button" className="jv-reset" onClick={() => startEdit(item)}>
                            Edit
                          </button>
                          <button
                            type="button"
                            className="jv-reset"
                            disabled={busy}
                            onClick={() => void patchMemory(item.id, { tier: 'core' })}
                          >
                            Move to Core
                          </button>
                          <button
                            type="button"
                            className="jv-reset jv-mem-del"
                            disabled={busy}
                            onClick={() => void removeMemory(item.id)}
                          >
                            Delete
                          </button>
                        </div>
                      </>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </aside>
    </div>
  );
}
