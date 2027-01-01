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
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  createWorkflow,
  getWorkflow,
  listWorkflows,
  saveWorkflowGraph,
  startExecution,
  validateWorkflowGraph,
} from "../api";
import { ErrorBanner, PageHeader, useToast } from "../components/UI";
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
  const { notify } = useToast();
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

  const loadWorkflow = useCallback(
    async (id: string) => {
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
    },
    [setEdges, setNodes, token, ws],
  );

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

  const addPaletteNode = useCallback(
    (nodeType: string, label: string) => {
      setNodes((nds) => {
        const id = `${nodeType}_${nds.length + 1}`;
        return [
          ...nds,
          {
            id,
            position: { x: 180 + (nds.length % 4) * 140, y: 80 + Math.floor(nds.length / 4) * 110 },
            data: { label: `${label} (${id})`, nodeType },
          },
        ];
      });
    },
    [setNodes],
  );

  const graphPayload = useMemo(
    () => ({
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
        condition_expression:
          ((e.data as { condition_expression?: string | null })?.condition_expression) ?? null,
      })),
    }),
    [edges, nodes],
  );

  const handleCreate = useCallback(async () => {
    if (!newName.trim()) return;
    setError("");
    const slug =
      newName.trim().toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || `wf-${Date.now()}`;
    try {
      const res = await createWorkflow(ws, token, { slug, name: newName.trim() });
      setActiveId(res.data.id);
      setNewName("");
      notify(`Created workflow '${res.data.name}'.`, "success");
      await refreshList();
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to create workflow.";
      setError(message);
      notify(message, "error");
    }
  }, [newName, notify, refreshList, token, ws]);

  const handleValidate = useCallback(async () => {
    if (!activeId) return setError("Select or create a workflow first.");
    setError("");
    try {
      const res = await validateWorkflowGraph(ws, activeId, token, graphPayload);
      if (res.data.valid) {
        notify(`Workflow DAG valid (${res.data.warnings.length} warning(s)).`, "success");
      } else {
        const msg = res.data.errors.map((e) => e.message).join(" | ");
        setError(msg);
        notify(msg, "error");
      }
    } catch (err) {
      const message = err instanceof Error ? err.message : "Validation failed.";
      setError(message);
      notify(message, "error");
    }
  }, [activeId, graphPayload, notify, token, ws]);

  const handleSave = useCallback(async () => {
    if (!activeId) return setError("Select or create a workflow first.");
    setError("");
    try {
      const res = await saveWorkflowGraph(ws, activeId, token, graphPayload);
      notify(`Saved graph version v${res.data.version_number}.`, "success");
    } catch (err) {
      const message = err instanceof Error ? err.message : "Save failed.";
      setError(message);
      notify(message, "error");
    }
  }, [activeId, graphPayload, notify, token, ws]);

  const handleExecute = useCallback(async () => {
    if (!activeId) return setError("Select or create a workflow first.");
    setError("");
    try {
      const res = await startExecution(ws, token, { workflow_id: activeId, input_query: execQuery });
      notify(`Workflow execution started (${res.data.status}).`, "info");
    } catch (err) {
      const message = err instanceof Error ? err.message : "Execution failed.";
      setError(message);
      notify(message, "error");
    }
  }, [activeId, execQuery, notify, token, ws]);

  const paletteButtons = useMemo(
    () =>
      NODE_PALETTE.map((item) => (
        <button key={item.type} type="button" className="btn sm" onClick={() => addPaletteNode(item.type, item.label)}>
          + {item.label}
        </button>
      )),
    [addPaletteNode],
  );

  return (
    <>
      <PageHeader
        title="Workflow Builder"
        subtitle="Visual React Flow DAG editor supporting parallel branches, conditional edges, validation, persistence, and execution."
      />
      {error && <ErrorBanner message={error} />}

      <section className="card">
        <div className="row">
          <select
            className="input-inline"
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
            className="input-inline"
            value={newName}
            onChange={(e) => setNewName(e.target.value)}
            placeholder="New workflow name"
          />
          <button type="button" className="btn" onClick={() => void handleCreate()}>
            Create
          </button>
          <button type="button" className="btn" onClick={() => void handleValidate()}>
            Validate DAG
          </button>
          <button type="button" className="btn primary" onClick={() => void handleSave()}>
            Save Graph
          </button>
        </div>

        <div className="row" style={{ marginTop: "0.75rem" }}>
          <span className="hint-muted">Add Node:</span>
          {paletteButtons}
        </div>

        <div className="row" style={{ marginTop: "0.75rem" }}>
          <input
            className="input-inline"
            style={{ width: "260px" }}
            value={edgeCondition}
            onChange={(e) => setEdgeCondition(e.target.value)}
            placeholder="Edge condition label (optional)"
          />
          <input
            className="input-inline"
            style={{ flex: 1 }}
            value={execQuery}
            onChange={(e) => setExecQuery(e.target.value)}
            placeholder="Test input query..."
          />
          <button type="button" className="btn primary" onClick={() => void handleExecute()}>
            Execute Workflow
          </button>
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
