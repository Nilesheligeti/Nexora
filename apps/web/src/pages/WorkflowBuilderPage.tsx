import "@xyflow/react/dist/style.css";
import {
  addEdge,
  Background,
  Controls,
  MiniMap,
  ReactFlow,
  useEdgesState,
  useNodesState,
  type Connection,
  type Edge,
  type Node,
} from "@xyflow/react";
import { useCallback, useEffect, useState } from "react";
import {
  createWorkflow,
  getWorkflow,
  listWorkflows,
  saveWorkflowGraph,
  startExecution,
  validateWorkflowGraph,
} from "../api";
import { ErrorBanner, PageHeader } from "../components/UI";
import type { WorkflowRecord } from "../types";

const NODE_PALETTE = [
  { type: "start", label: "Start" },
  { type: "supervisor", label: "Supervisor" },
  { type: "router", label: "Router" },
  { type: "agent", label: "Agent Worker" },
  { type: "rag", label: "RAG Retrieval" },
  { type: "kg", label: "Knowledge Graph" },
  { type: "hitl_gate", label: "HITL Gate" },
  { type: "verifier", label: "Evaluation" },
  { type: "end", label: "End" },
];

export function WorkflowBuilderPage({ ws, token }: { ws: string; token: string }) {
  const [workflows, setWorkflows] = useState<WorkflowRecord[]>([]);
  const [activeId, setActiveId] = useState<string>("");
  const [newName, setNewName] = useState("");
  const [nodes, setNodes, onNodesChange] = useNodesState<Node>([
    { id: "start", position: { x: 80, y: 180 }, data: { label: "Start", nodeType: "start" } },
    { id: "supervisor", position: { x: 300, y: 180 }, data: { label: "Supervisor", nodeType: "supervisor" } },
    { id: "end", position: { x: 560, y: 180 }, data: { label: "End", nodeType: "end" } },
  ]);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>([
    { id: "e_start_sup", source: "start", target: "supervisor", label: "route" },
    { id: "e_sup_end", source: "supervisor", target: "end", label: "complete" },
  ]);
  const [edgeCondition, setEdgeCondition] = useState("");
  const [execQuery, setExecQuery] = useState("Research and verify our workspace policies.");
  const [msg, setMsg] = useState("");
  const [error, setError] = useState("");

  const refreshList = useCallback(async () => {
    try {
      const res = await listWorkflows(ws, token);
      setWorkflows(res.data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load workflows.");
    }
  }, [ws, token]);

  useEffect(() => {
    void refreshList();
  }, [refreshList]);

  const loadWorkflow = async (id: string) => {
    setActiveId(id);
    if (!id) return;
    try {
      const res = await getWorkflow(ws, id, token);
      const wf = res.data;
      if (wf.nodes && wf.nodes.length > 0) {
        setNodes(
          wf.nodes.map((n) => ({
            id: n.node_key,
            position: { x: n.position_x, y: n.position_y },
            data: { label: n.label, nodeType: n.node_type, agent_id: n.agent_id },
          })),
        );
      }
      if (wf.edges) {
        setEdges(
          wf.edges.map((e) => ({
            id: e.edge_key,
            source: e.source_key,
            target: e.target_key,
            label: e.label || e.condition_expression || "",
            data: { condition_expression: e.condition_expression },
          })),
        );
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load workflow graph.");
    }
  };

  const onConnect = useCallback(
    (conn: Connection) => {
      setEdges((eds) =>
        addEdge(
          {
            ...conn,
            id: `e_${conn.source}_${conn.target}_${Date.now()}`,
            label: edgeCondition || "next",
            data: { condition_expression: edgeCondition || null },
          },
          eds,
        ),
      );
    },
    [setEdges, edgeCondition],
  );

  const addPaletteNode = (nodeType: string, label: string) => {
    const id = `${nodeType}_${nodes.length + 1}`;
    setNodes((nds) => [
      ...nds,
      {
        id,
        position: { x: 180 + (nodes.length % 4) * 140, y: 80 + Math.floor(nodes.length / 4) * 110 },
        data: { label: `${label} (${id})`, nodeType },
      },
    ]);
  };

  const toGraphPayload = () => ({
    nodes: nodes.map((n) => ({
      node_key: n.id,
      node_type: String((n.data as { nodeType?: string }).nodeType || "agent"),
      label: String((n.data as { label?: string }).label || n.id),
      position_x: n.position.x,
      position_y: n.position.y,
    })),
    edges: edges.map((e) => ({
      edge_key: e.id,
      source_key: e.source,
      target_key: e.target,
      label: typeof e.label === "string" ? e.label : "",
      condition_expression: ((e.data as { condition_expression?: string | null })?.condition_expression) ?? null,
    })),
  });

  const handleCreate = async () => {
    if (!newName.trim()) return;
    setError("");
    const slug = newName.trim().toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || `wf-${Date.now()}`;
    try {
      const res = await createWorkflow(ws, token, { slug, name: newName.trim() });
      setActiveId(res.data.id);
      setNewName("");
      setMsg(`Created workflow '${res.data.name}'.`);
      await refreshList();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create workflow.");
    }
  };

  const handleValidate = async () => {
    if (!activeId) return setError("Select or create a workflow first.");
    setError("");
    try {
      const res = await validateWorkflowGraph(ws, activeId, token, toGraphPayload());
      if (res.data.valid) setMsg(`Workflow DAG valid (${res.data.warnings.length} warning(s)).`);
      else setError(res.data.errors.map((e) => e.message).join(" | "));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Validation failed.");
    }
  };

  const handleSave = async () => {
    if (!activeId) return setError("Select or create a workflow first.");
    setError("");
    try {
      const res = await saveWorkflowGraph(ws, activeId, token, toGraphPayload());
      setMsg(`Saved graph version v${res.data.version_number}.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Save failed.");
    }
  };

  const handleExecute = async () => {
    if (!activeId) return setError("Select or create a workflow first.");
    setError("");
    try {
      const res = await startExecution(ws, token, { workflow_id: activeId, input_query: execQuery });
      setMsg(`Workflow execution started: ${res.data.id} (${res.data.status})`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Execution failed.");
    }
  };

  return (
    <>
      <PageHeader
        title="Workflow Builder"
        subtitle="Visual React Flow DAG editor supporting parallel branches, conditional edges, validation, persistence, and execution."
      />
      {error && <ErrorBanner message={error} />}
      {msg && <div className="banner-ok">{msg}</div>}

      <section className="card">
        <div className="row">
          <select
            style={{ background: "var(--bg-canvas)", border: "1px solid var(--border)", borderRadius: "8px", padding: "0.5rem", color: "var(--text-primary)" }}
            value={activeId}
            onChange={(e) => void loadWorkflow(e.target.value)}
          >
            <option value="">Select saved workflow...</option>
            {workflows.map((w) => (
              <option key={w.id} value={w.id}>
                {w.name} (v{w.version_number})
              </option>
            ))}
          </select>
          <input
            style={{ background: "var(--bg-canvas)", border: "1px solid var(--border)", borderRadius: "8px", padding: "0.5rem", color: "var(--text-primary)" }}
            value={newName}
            onChange={(e) => setNewName(e.target.value)}
            placeholder="New workflow name"
          />
          <button className="btn" onClick={() => void handleCreate()}>Create</button>
          <button className="btn" onClick={() => void handleValidate()}>Validate DAG</button>
          <button className="btn primary" onClick={() => void handleSave()}>Save Graph</button>
        </div>

        <div className="row" style={{ marginTop: "0.75rem" }}>
          <span className="hint-muted">Add Node:</span>
          {NODE_PALETTE.map((item) => (
            <button key={item.type} className="btn" onClick={() => addPaletteNode(item.type, item.label)}>
              + {item.label}
            </button>
          ))}
        </div>

        <div className="row" style={{ marginTop: "0.75rem" }}>
          <input
            style={{ background: "var(--bg-canvas)", border: "1px solid var(--border)", borderRadius: "8px", padding: "0.45rem 0.65rem", color: "var(--text-primary)", width: "260px" }}
            value={edgeCondition}
            onChange={(e) => setEdgeCondition(e.target.value)}
            placeholder="Edge condition label (optional)"
          />
          <input
            style={{ flex: 1, background: "var(--bg-canvas)", border: "1px solid var(--border)", borderRadius: "8px", padding: "0.45rem 0.65rem", color: "var(--text-primary)" }}
            value={execQuery}
            onChange={(e) => setExecQuery(e.target.value)}
            placeholder="Test input query..."
          />
          <button className="btn primary" onClick={() => void handleExecute()}>Execute Workflow</button>
        </div>
      </section>

      <div className="flow-canvas">
        <ReactFlow
          nodes={nodes}
          edges={edges}
          onNodesChange={onNodesChange}
          onEdgesChange={onEdgesChange}
          onConnect={onConnect}
          fitView
        >
          <Background />
          <Controls />
          <MiniMap />
        </ReactFlow>
      </div>
    </>
  );
}
