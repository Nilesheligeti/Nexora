import { useCallback, useEffect, useState } from "react";
import { fetchKGGraph, fetchKGPath } from "../api";
import { EmptyState, ErrorBanner, PageHeader } from "../components/UI";
import type { KGGraphData } from "../types";

export function KnowledgeGraphPage({ ws, token }: { ws: string; token: string }) {
  const [graph, setGraph] = useState<KGGraphData>({ nodes: [], edges: [] });
  const [source, setSource] = useState("");
  const [target, setTarget] = useState("");
  const [pathResult, setPathResult] = useState<string>("");
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    try {
      const res = await fetchKGGraph(ws, token);
      setGraph(res.data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load knowledge graph.");
    }
  }, [ws, token]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const handlePath = async () => {
    if (!source.trim() || !target.trim()) return;
    setError("");
    try {
      const res = await fetchKGPath(ws, token, source.trim(), target.trim());
      setPathResult(
        res.data.found
          ? `Path (${res.data.hops} hops): ${res.data.path.join(" → ")}`
          : "No connecting path found between those entities.",
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Path query failed.");
    }
  };

  return (
    <>
      <PageHeader
        title="Knowledge Graph"
        subtitle="Explore extracted NetworkX entities, typed relationships, and multi-hop reasoning paths."
        actions={<button className="btn" onClick={() => void refresh()}>Refresh Graph</button>}
      />
      {error && <ErrorBanner message={error} />}

      <section className="card">
        <h2>Multi-Hop Shortest Path</h2>
        <div className="row">
          <input
            style={{ background: "var(--bg-canvas)", border: "1px solid var(--border)", borderRadius: "8px", padding: "0.5rem", color: "var(--text-primary)" }}
            value={source}
            onChange={(e) => setSource(e.target.value)}
            placeholder="Source entity (e.g. gateway)"
          />
          <input
            style={{ background: "var(--bg-canvas)", border: "1px solid var(--border)", borderRadius: "8px", padding: "0.5rem", color: "var(--text-primary)" }}
            value={target}
            onChange={(e) => setTarget(e.target.value)}
            placeholder="Target entity (e.g. postgres)"
          />
          <button className="btn primary" onClick={() => void handlePath()}>Find Path</button>
        </div>
        {pathResult && <p className="hint-ok" style={{ marginTop: "0.6rem" }}>{pathResult}</p>}
      </section>

      <div className="grid-2">
        <section className="card">
          <h2>Entities ({graph.nodes.length})</h2>
          {graph.nodes.length === 0 ? (
            <EmptyState text="No entities extracted yet. Upload documents in Knowledge Base." />
          ) : (
            <div className="row">
              {graph.nodes.map((n) => (
                <span key={n.id} className="badge info">
                  {n.label} (deg {n.degree})
                </span>
              ))}
            </div>
          )}
        </section>

        <section className="card">
          <h2>Relationships ({graph.edges.length})</h2>
          {graph.edges.length === 0 ? (
            <EmptyState text="No relationship triples extracted yet." />
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Source</th>
                    <th>Predicate</th>
                    <th>Target</th>
                    <th>Citation</th>
                  </tr>
                </thead>
                <tbody>
                  {graph.edges.map((e, idx) => (
                    <tr key={idx}>
                      <td>{e.source}</td>
                      <td className="mono">{e.predicate}</td>
                      <td>{e.target}</td>
                      <td className="mono hint-muted">{e.file_name}#p{e.page_number}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </div>
    </>
  );
}
