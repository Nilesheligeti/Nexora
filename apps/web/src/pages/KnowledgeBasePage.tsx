import { useCallback, useEffect, useState } from "react";
import { deleteDocument, listDocuments, searchDocuments, uploadDocument } from "../api";
import { EmptyState, ErrorBanner, PageHeader, StatusBadge } from "../components/UI";
import type { KnowledgeDoc } from "../types";

export function KnowledgeBasePage({ ws, token }: { ws: string; token: string }) {
  const [docs, setDocs] = useState<KnowledgeDoc[]>([]);
  const [visibility, setVisibility] = useState<"private" | "workspace">("workspace");
  const [query, setQuery] = useState("");
  const [citations, setCitations] = useState<Array<{ source: string; snippet: string }>>([]);
  const [quarantined, setQuarantined] = useState<number>(0);
  const [msg, setMsg] = useState("");
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    try {
      const res = await listDocuments(ws, token);
      setDocs(res.data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load documents.");
    }
  }, [ws, token]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const handleUpload = async (file: File | undefined) => {
    if (!file) return;
    setError("");
    setMsg("Extracting, chunking, embedding, and updating knowledge graph...");
    try {
      await uploadDocument(ws, token, file, visibility);
      setMsg(`Uploaded and indexed '${file.name}'.`);
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Upload failed.");
    }
  };

  const handleSearch = async () => {
    if (!query.trim()) return;
    setError("");
    try {
      const res = await searchDocuments(ws, token, query.trim());
      setCitations(res.data.citations);
      setQuarantined(res.data.quarantined_chunks);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Search failed.");
    }
  };

  const handleDelete = async (id: string) => {
    setError("");
    try {
      await deleteDocument(ws, id, token);
      setMsg("Document removed from RAG index and Knowledge Graph.");
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Delete failed.");
    }
  };

  return (
    <>
      <PageHeader
        title="Knowledge Base"
        subtitle="Upload PDF, DOCX, TXT, or Markdown files with workspace/user isolation and hybrid RAG search."
      />
      {error && <ErrorBanner message={error} />}
      {msg && <div className="banner-ok">{msg}</div>}

      <div className="grid-2">
        <section className="card">
          <h2>Upload Document</h2>
          <label className="field">
            <span>Visibility</span>
            <select value={visibility} onChange={(e) => setVisibility(e.target.value as "private" | "workspace")}>
              <option value="workspace">Shared with Workspace</option>
              <option value="private">Private (Only Me)</option>
            </select>
          </label>
          <label className="field">
            <span>Select File (.pdf, .docx, .txt, .md)</span>
            <input type="file" accept=".pdf,.docx,.txt,.md,.markdown" onChange={(e) => void handleUpload(e.target.files?.[0])} />
          </label>
        </section>

        <section className="card">
          <h2>Hybrid Retrieval Search</h2>
          <div className="row">
            <input
              style={{ flex: 1, background: "var(--bg-canvas)", border: "1px solid var(--border)", borderRadius: "8px", padding: "0.5rem", color: "var(--text-primary)" }}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search indexed knowledge..."
            />
            <button className="btn primary" onClick={() => void handleSearch()}>Search</button>
          </div>
          {quarantined > 0 && (
            <p className="hint-err">Quarantined {quarantined} prompt-injection chunk(s).</p>
          )}
          {citations.map((c, idx) => (
            <div key={idx} style={{ padding: "0.55rem 0", borderBottom: "1px solid var(--border)" }}>
              <span className="badge info">{c.source}</span>
              <p className="hint-muted" style={{ margin: "0.35rem 0 0" }}>{c.snippet}</p>
            </div>
          ))}
        </section>
      </div>

      <section className="card">
        <h2>Indexed Documents ({docs.length})</h2>
        {docs.length === 0 ? (
          <EmptyState text="No documents uploaded yet." />
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>File</th>
                  <th>Visibility</th>
                  <th>Pages / Chunks</th>
                  <th>Status</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {docs.map((d) => (
                  <tr key={d.id}>
                    <td>{d.file_name}</td>
                    <td><StatusBadge status={d.visibility} /></td>
                    <td className="mono">{d.page_count ?? "—"} / {d.chunk_count}</td>
                    <td><StatusBadge status={d.status} /></td>
                    <td><button className="btn danger" onClick={() => void handleDelete(d.id)}>Delete</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}
