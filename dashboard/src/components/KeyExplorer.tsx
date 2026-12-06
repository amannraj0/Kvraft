import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { api, ApiError, type KeyEntry, type KeyValue } from "../api";
import { bytes } from "../format";

type Notice = { tone: "ok" | "error"; text: string } | null;

export function KeyExplorer({
  readOnly,
  keyCount,
  writePrefix = "",
}: {
  readOnly: boolean;
  keyCount?: number;
  writePrefix?: string;
}) {
  const [prefix, setPrefix] = useState("");
  const [keys, setKeys] = useState<KeyEntry[]>([]);
  const [more, setMore] = useState(false);
  const [listError, setListError] = useState("");
  const [loading, setLoading] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const debounce = useRef<number | undefined>(undefined);

  const load = useCallback(async (p: string, after = "") => {
    setLoading(true);
    setListError("");
    try {
      const r = await api.keys(p, after);
      setKeys((prev) => (after ? [...prev, ...r.keys] : r.keys));
      setMore(r.more);
    } catch (e) {
      setListError(e instanceof ApiError ? e.message : "Couldn't load keys");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    window.clearTimeout(debounce.current);
    debounce.current = window.setTimeout(() => void load(prefix), 200);
    return () => window.clearTimeout(debounce.current);
  }, [prefix, load]);

  const refresh = () => load(prefix);

  // Keep the first page in sync as keys are added elsewhere (at most every 3s).
  const lastAuto = useRef(0);
  useEffect(() => {
    if (keyCount === undefined || keys.length > 50) return;
    const wait = Math.max(0, 3000 - (Date.now() - lastAuto.current));
    const t = window.setTimeout(() => {
      lastAuto.current = Date.now();
      void load(prefix);
    }, wait);
    return () => window.clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [keyCount]);

  return (
    <section className="panel explorer" aria-labelledby="keys-title">
      <div className="panel-head row">
        <h2 id="keys-title">Keys</h2>
        {!readOnly && (
          <button
            className="btn"
            onClick={() => {
              setCreating(true);
              setSelected(null);
            }}
          >
            New key
          </button>
        )}
      </div>
      <div className="explorer-body">
        <div className="key-list">
          <label className="visually-hidden" htmlFor="prefix">
            Filter keys by prefix
          </label>
          <input
            id="prefix"
            className="search"
            placeholder="Filter by prefix, e.g. user:"
            value={prefix}
            onChange={(e) => setPrefix(e.target.value)}
            spellCheck={false}
            autoComplete="off"
          />
          {listError && (
            <div className="list-error" role="alert">
              <p className="form-error">{listError}</p>
              <button className="btn" onClick={() => void load(prefix)} disabled={loading}>
                Try again
              </button>
            </div>
          )}
          {!listError && keys.length === 0 && !loading && (
            <p className="muted empty">
              {prefix ? `No keys start with “${prefix}”.` : readOnly ? "The store is empty." : "The store is empty. Create the first key with New key."}
            </p>
          )}
          <ul role="listbox" aria-label="Keys">
            {keys.map((k) => (
              <li key={k.key}>
                <button
                  role="option"
                  aria-selected={selected === k.key}
                  className={`key-item ${selected === k.key ? "is-selected" : ""}`}
                  onClick={() => {
                    setSelected(k.key);
                    setCreating(false);
                  }}
                >
                  <span className="mono">{k.key}</span>
                  <span className="muted small">{bytes(k.size)}</span>
                </button>
              </li>
            ))}
          </ul>
          {more && (
            <button className="btn ghost wide" disabled={loading} onClick={() => load(prefix, keys.at(-1)?.key ?? "")}>
              {loading ? "Loading…" : "Load more"}
            </button>
          )}
        </div>
        <div className="key-detail">
          {creating ? (
            <Editor
              key="__new"
              isNew
              initialName={writePrefix}
              readOnly={readOnly}
              onDone={(k) => {
                setCreating(false);
                refresh();
                if (k) setSelected(k);
              }}
            />
          ) : selected ? (
            <Editor key={selected} keyName={selected} readOnly={readOnly} onDone={() => refresh()} onDeleted={() => { setSelected(null); refresh(); }} />
          ) : (
            <p className="muted empty">Select a key to see its value.</p>
          )}
        </div>
      </div>
    </section>
  );
}

interface EditorProps {
  keyName?: string;
  initialName?: string;
  isNew?: boolean;
  readOnly: boolean;
  onDone: (key?: string) => void;
  onDeleted?: () => void;
}

function Editor({ keyName, initialName, isNew, readOnly, onDone, onDeleted }: EditorProps) {
  const [loaded, setLoaded] = useState<KeyValue | null>(null);
  const [name, setName] = useState(keyName ?? initialName ?? "");
  const [value, setValue] = useState("");
  const [guard, setGuard] = useState(true);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<Notice>(null);

  const fetchValue = useCallback(async () => {
    if (!keyName) return;
    setNotice(null);
    try {
      const v = await api.get(keyName);
      setLoaded(v);
      setValue(v.value ?? "");
      if (!v.found) setNotice({ tone: "error", text: "This key no longer exists." });
    } catch (e) {
      setNotice({ tone: "error", text: e instanceof ApiError ? e.message : "Couldn't load the value" });
    }
  }, [keyName]);

  useEffect(() => {
    void fetchValue();
  }, [fetchValue]);

  const binary = loaded?.encoding === "base64";
  const editable = !readOnly && !binary;

  const save = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setNotice(null);
    try {
      if (isNew) {
        // Create only if absent, so an existing key is never overwritten by accident.
        const r = await api.cas(name, null, value);
        if (!r.swapped) {
          setNotice({ tone: "error", text: `“${name}” already exists. Open it from the list to edit it.` });
          return;
        }
        onDone(name);
        return;
      }
      if (guard && loaded?.found) {
        const r = await api.cas(name, loaded.value ?? "", value);
        if (!r.swapped) {
          setNotice({
            tone: "error",
            text: "Someone changed this key after you opened it. Reload to see the latest value, then edit again.",
          });
          return;
        }
      } else {
        await api.put(name, value);
      }
      setLoaded({ found: true, key: name, value, encoding: "utf-8", size: new TextEncoder().encode(value).length });
      setNotice({ tone: "ok", text: "Saved" });
      onDone();
    } catch (err) {
      setNotice({ tone: "error", text: err instanceof ApiError ? err.message : "Couldn't save" });
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    if (!window.confirm(`Delete “${name}”? This can't be undone.`)) return;
    setBusy(true);
    try {
      await api.remove(name);
      onDeleted?.();
    } catch (err) {
      setNotice({ tone: "error", text: err instanceof ApiError ? err.message : "Couldn't delete" });
      setBusy(false);
    }
  };

  const dirty = isNew ? name.length > 0 : value !== (loaded?.value ?? "");

  return (
    <form className="editor" onSubmit={save}>
      {isNew ? (
        <>
          <label htmlFor="new-key">Key</label>
          <input id="new-key" className="mono" value={name} onChange={(e) => setName(e.target.value)} autoFocus spellCheck={false} maxLength={1024} required />
        </>
      ) : (
        <div className="editor-head">
          <h3 className="mono">{keyName}</h3>
          {loaded?.found && (
            <span className="muted small">
              {bytes(loaded.size ?? 0)}
              {binary ? ", binary (shown as base64)" : ""}
            </span>
          )}
        </div>
      )}
      <label htmlFor="value">Value</label>
      <textarea
        id="value"
        className="mono"
        value={value}
        onChange={(e) => setValue(e.target.value)}
        readOnly={!editable && !isNew}
        rows={10}
        spellCheck={false}
      />
      {!isNew && editable && (
        <label className="check">
          <input type="checkbox" checked={guard} onChange={(e) => setGuard(e.target.checked)} />
          Only save if nobody else changed it (compare-and-swap)
        </label>
      )}
      {notice && (
        <p className={notice.tone === "ok" ? "form-ok" : "form-error"} role={notice.tone === "ok" ? "status" : "alert"}>
          {notice.text}
        </p>
      )}
      <div className="editor-actions">
        {(editable || isNew) && (
          <button className="btn primary" type="submit" disabled={busy || !dirty}>
            {isNew ? "Create key" : "Save changes"}
          </button>
        )}
        {isNew ? (
          <button className="btn ghost" type="button" onClick={() => onDone()}>
            Cancel
          </button>
        ) : (
          <>
            <button className="btn ghost" type="button" onClick={() => void fetchValue()} disabled={busy}>
              Reload
            </button>
            {!readOnly && (
              <button className="btn danger" type="button" onClick={remove} disabled={busy}>
                Delete key
              </button>
            )}
          </>
        )}
      </div>
    </form>
  );
}
