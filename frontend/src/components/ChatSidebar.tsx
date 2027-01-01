import { useState } from 'react';
import { SquarePen, Trash2, X } from 'lucide-react';
import { authHeaders } from '../lib/api';
import { hub } from '../lib/phone';

export type ChatMessage = {
  id: string;
  role: 'user' | 'ultron';
  text: string;
  ts: number;
};

export type ChatSessionSummary = {
  id: string;
  title: string;
  created_at: number;
  updated_at: number;
  message_count: number;
};

export type ChatSession = {
  id: string;
  title: string;
  created_at: number;
  updated_at: number;
  messages: ChatMessage[];
};

function relativeTime(ts: number): string {
  const delta = Math.max(0, Date.now() / 1000 - ts);
  if (delta < 60) return 'Just now';
  if (delta < 3600) return `${Math.floor(delta / 60)}m ago`;
  const d = new Date(ts * 1000);
  const now = new Date();
  if (d.toDateString() === now.toDateString()) return 'Today';
  return d.toLocaleDateString([], { day: 'numeric', month: 'short' });
}

async function readError(r: Response): Promise<string> {
  try {
    const data = (await r.json()) as { detail?: string };
    if (typeof data?.detail === 'string' && data.detail.trim()) return data.detail;
  } catch {
    // ignore invalid JSON error bodies
  }
  if (r.status === 403) return 'Owner lock is on. Unlock in Settings to manage chats.';
  return `Request failed (${r.status}).`;
}

export function ChatSidebar({
  sessions,
  activeId,
  onSelect,
  onNewChat,
  onDelete,
  onClose,
}: {
  sessions: ChatSessionSummary[];
  activeId: string;
  onSelect: (session: ChatSession) => void;
  onNewChat: (session: ChatSession) => void;
  onDelete: (result: { deleted: boolean; active_id: string; active: ChatSession }, deletedId: string) => void;
  onClose: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const handleNew = async () => {
    setBusy(true);
    setError('');
    try {
      const r = await fetch(`${hub()}/v1/ultron/chats`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ title: 'New chat' }),
      });
      if (!r.ok) {
        setError(await readError(r));
        return;
      }
      const data = (await r.json()) as { session: ChatSession };
      onNewChat(data.session);
    } catch {
      setError('Could not reach Ultron.');
    } finally {
      setBusy(false);
    }
  };

  const handleSelect = async (id: string) => {
    setBusy(true);
    setError('');
    try {
      const r = await fetch(`${hub()}/v1/ultron/chats/${encodeURIComponent(id)}`, {
        method: 'PATCH',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ active: true }),
      });
      if (!r.ok) {
        setError(await readError(r));
        return;
      }
      const data = (await r.json()) as { session: ChatSession };
      onSelect(data.session);
    } catch {
      setError('Could not reach Ultron.');
    } finally {
      setBusy(false);
    }
  };

  const handleDelete = async (id: string) => {
    setBusy(true);
    setError('');
    try {
      const r = await fetch(`${hub()}/v1/ultron/chats/${encodeURIComponent(id)}`, {
        method: 'DELETE',
        headers: authHeaders(),
      });
      if (!r.ok) {
        setError(await readError(r));
        return;
      }
      const data = (await r.json()) as {
        deleted: boolean;
        active_id: string;
        active: ChatSession;
      };
      onDelete(data, id);
    } catch {
      setError('Could not reach Ultron.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="jv-scrim jv-scrim-left" onClick={onClose}>
      <aside
        className="jv-drawer jv-chat-sidebar"
        role="dialog"
        aria-label="Chats"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="jv-drawer-head">
          <h2>Chats</h2>
          <div className="jv-chat-head-actions">
            <button
              type="button"
              className="jv-reset jv-go jv-chat-new-btn"
              disabled={busy}
              onClick={() => void handleNew()}
            >
              <SquarePen size={14} />
              <span>+ New chat</span>
            </button>
            <button className="jv-icon" onClick={onClose} aria-label="Close chats">
              <X size={18} />
            </button>
          </div>
        </div>

        {error && (
          <p className="jv-mem-err" role="alert">
            {error}
          </p>
        )}

        <div className="jv-chat-list" role="list" aria-label="Conversation history">
          {sessions.length === 0 ? (
            <p className="jv-hint">No saved chats yet.</p>
          ) : (
            sessions.map((s) => {
              const isActive = s.id === activeId;
              return (
                <div
                  key={s.id}
                  role="listitem"
                  className={`jv-chat-item ${isActive ? 'on' : ''}`}
                >
                  <button
                    type="button"
                    className="jv-chat-select"
                    disabled={busy}
                    onClick={() => void handleSelect(s.id)}
                  >
                    <span className="jv-chat-title">{s.title}</span>
                    <span className="jv-chat-meta">
                      {relativeTime(s.updated_at)}
                    </span>
                  </button>
                  <button
                    type="button"
                    className="jv-chat-del"
                    disabled={busy}
                    aria-label={`Delete chat ${s.title}`}
                    onClick={() => void handleDelete(s.id)}
                  >
                    <Trash2 size={14} />
                  </button>
                </div>
              );
            })
          )}
        </div>
      </aside>
    </div>
  );
}
