import { useCallback, useEffect, useState } from "react";
import {
  Activity,
  Bot,
  Boxes,
  CheckCircle2,
  Cpu,
  Database,
  GitBranch,
  History,
  LayoutDashboard,
  MessageSquareCode,
  Network,
  PlayCircle,
  Settings,
  Wrench,
} from "lucide-react";
import { fetchMe, loginUser, registerUser } from "./api";
import { ErrorBanner } from "./components/UI";
import { AgentStudioPage } from "./pages/AgentStudioPage";
import { AIChatPage } from "./pages/AIChatPage";
import { ApprovalsPage } from "./pages/ApprovalsPage";
import { DashboardPage } from "./pages/DashboardPage";
import { ExecutionCenterPage } from "./pages/ExecutionCenterPage";
import { ExecutionHistoryPage } from "./pages/ExecutionHistoryPage";
import { KnowledgeBasePage } from "./pages/KnowledgeBasePage";
import { KnowledgeGraphPage } from "./pages/KnowledgeGraphPage";
import { MarketplacePage } from "./pages/MarketplacePage";
import { MCPToolsPage } from "./pages/MCPToolsPage";
import { ModelManagementPage } from "./pages/ModelManagementPage";
import { MonitoringPage } from "./pages/MonitoringPage";
import { SettingsPage } from "./pages/SettingsPage";
import { WorkflowBuilderPage } from "./pages/WorkflowBuilderPage";
import type { AuthUser, PageId, WorkspaceSummary } from "./types";

const NAV_GROUPS: Array<{
  label: string;
  items: Array<{ id: PageId; label: string; icon: typeof LayoutDashboard }>;
}> = [
  {
    label: "Workspace",
    items: [
      { id: "dashboard", label: "Dashboard", icon: LayoutDashboard },
      { id: "chat", label: "AI Chat", icon: MessageSquareCode },
    ],
  },
  {
    label: "Build",
    items: [
      { id: "studio", label: "Agent Studio", icon: Bot },
      { id: "marketplace", label: "Agent Marketplace", icon: Boxes },
      { id: "workflows", label: "Workflow Builder", icon: GitBranch },
      { id: "knowledge", label: "Knowledge Base", icon: Database },
      { id: "kg", label: "Knowledge Graph", icon: Network },
      { id: "mcp", label: "MCP Tools", icon: Wrench },
    ],
  },
  {
    label: "Runtime",
    items: [
      { id: "executions", label: "Execution Center", icon: PlayCircle },
      { id: "approvals", label: "Approvals", icon: CheckCircle2 },
      { id: "history", label: "Execution History", icon: History },
    ],
  },
  {
    label: "Admin",
    items: [
      { id: "models", label: "Model Management", icon: Cpu },
      { id: "monitoring", label: "Monitoring", icon: Activity },
      { id: "settings", label: "Settings", icon: Settings },
    ],
  },
];

export function App() {
  const [token, setToken] = useState(() => localStorage.getItem("agentforge_access_token") ?? "");
  const [user, setUser] = useState<AuthUser | null>(null);
  const [workspaces, setWorkspaces] = useState<WorkspaceSummary[]>([]);
  const [activeWs, setActiveWs] = useState(() => localStorage.getItem("agentforge_workspace_id") ?? "");
  const [page, setPage] = useState<PageId>("dashboard");

  // Auth form state
  const [authMode, setAuthMode] = useState<"login" | "register">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [wsName, setWsName] = useState("");
  const [authError, setAuthError] = useState("");

  const persistSession = useCallback(
    (newToken: string, newUser: AuthUser, newWorkspaces: WorkspaceSummary[]) => {
      setToken(newToken);
      setUser(newUser);
      setWorkspaces(newWorkspaces);
      localStorage.setItem("agentforge_access_token", newToken);
      const nextWs = newWorkspaces[0]?.id ?? "";
      if (nextWs) {
        setActiveWs(nextWs);
        localStorage.setItem("agentforge_workspace_id", nextWs);
      }
    },
    [],
  );

  const handleLogout = useCallback(() => {
    setToken("");
    setUser(null);
    setWorkspaces([]);
    setActiveWs("");
    localStorage.removeItem("agentforge_access_token");
    localStorage.removeItem("agentforge_workspace_id");
  }, []);

  useEffect(() => {
    if (!token) return;
    fetchMe(token)
      .then((res) => {
        setUser(res.data.user);
        setWorkspaces(res.data.workspaces);
        if (!activeWs && res.data.workspaces[0]?.id) {
          setActiveWs(res.data.workspaces[0].id);
          localStorage.setItem("agentforge_workspace_id", res.data.workspaces[0].id);
        }
      })
      .catch(() => handleLogout());
  }, [token, activeWs, handleLogout]);

  const handleAuthSubmit = async () => {
    setAuthError("");
    try {
      if (authMode === "login") {
        const res = await loginUser(email, password);
        persistSession(res.data.access_token, res.data.user, res.data.workspaces);
      } else {
        const res = await registerUser(email, password, displayName, wsName || undefined);
        persistSession(res.data.access_token, res.data.user, [res.data.default_workspace]);
      }
    } catch (err) {
      setAuthError(err instanceof Error ? err.message : "Authentication failed.");
    }
  };

  if (!token || !user || !activeWs) {
    return (
      <main className="auth-screen">
        <section className="card auth-card">
          <div className="brand" style={{ paddingLeft: 0, marginBottom: "1rem" }}>
            <div className="brand-mark">AF</div>
            <div>
              <div className="brand-title">AgentForge</div>
              <div className="brand-sub">Multi-Agent Orchestration Platform</div>
            </div>
          </div>
          {authError && <div style={{ marginBottom: "0.75rem" }}><ErrorBanner message={authError} /></div>}
          <label className="field">
            <span>Email</span>
            <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="you@company.com" />
          </label>
          <label className="field">
            <span>Password</span>
            <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} placeholder="••••••••" />
          </label>
          {authMode === "register" && (
            <>
              <label className="field">
                <span>Display Name</span>
                <input value={displayName} onChange={(e) => setDisplayName(e.target.value)} placeholder="Your Name" />
              </label>
              <label className="field">
                <span>Workspace Name (optional)</span>
                <input value={wsName} onChange={(e) => setWsName(e.target.value)} placeholder="Engineering Lab" />
              </label>
            </>
          )}
          <div className="actions" style={{ marginTop: "0.5rem" }}>
            <button className="btn primary" style={{ flex: 1 }} onClick={() => void handleAuthSubmit()}>
              {authMode === "login" ? "Sign In" : "Create Account"}
            </button>
            <button className="btn" onClick={() => setAuthMode(authMode === "login" ? "register" : "login")}>
              {authMode === "login" ? "Register" : "Back to Login"}
            </button>
          </div>
        </section>
      </main>
    );
  }

  const activeWsObj = workspaces.find((w) => w.id === activeWs);

  const renderPage = () => {
    switch (page) {
      case "dashboard":
        return <DashboardPage ws={activeWs} token={token} onNavigate={setPage} />;
      case "chat":
        return <AIChatPage ws={activeWs} token={token} />;
      case "studio":
        return <AgentStudioPage ws={activeWs} token={token} />;
      case "marketplace":
        return <MarketplacePage ws={activeWs} token={token} />;
      case "workflows":
        return <WorkflowBuilderPage ws={activeWs} token={token} />;
      case "executions":
        return <ExecutionCenterPage ws={activeWs} token={token} />;
      case "knowledge":
        return <KnowledgeBasePage ws={activeWs} token={token} />;
      case "kg":
        return <KnowledgeGraphPage ws={activeWs} token={token} />;
      case "mcp":
        return <MCPToolsPage ws={activeWs} token={token} />;
      case "models":
        return <ModelManagementPage ws={activeWs} token={token} />;
      case "approvals":
        return <ApprovalsPage ws={activeWs} token={token} />;
      case "history":
        return <ExecutionHistoryPage ws={activeWs} token={token} />;
      case "monitoring":
        return <MonitoringPage ws={activeWs} token={token} />;
      case "settings":
        return (
          <SettingsPage
            user={user}
            workspaces={workspaces}
            activeWs={activeWs}
            token={token}
            onSwitchWorkspace={(id) => {
              setActiveWs(id);
              localStorage.setItem("agentforge_workspace_id", id);
            }}
            onLogout={handleLogout}
          />
        );
    }
  };

  return (
    <div className="app-layout">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-mark">AF</div>
          <div>
            <div className="brand-title">AgentForge</div>
            <div className="brand-sub">{activeWsObj?.name ?? "Workspace"}</div>
          </div>
        </div>
        {NAV_GROUPS.map((group) => (
          <div key={group.label}>
            <div className="nav-group-label">{group.label}</div>
            <nav className="nav-list">
              {group.items.map((item) => {
                const Icon = item.icon;
                return (
                  <button
                    key={item.id}
                    className={`nav-item ${page === item.id ? "active" : ""}`}
                    onClick={() => setPage(item.id)}
                  >
                    <Icon size={16} />
                    <span>{item.label}</span>
                  </button>
                );
              })}
            </nav>
          </div>
        ))}
      </aside>

      <div className="main-area">
        <div className="topbar">
          <span className="badge info">{activeWsObj?.role ?? "member"}</span>
          <div className="row">
            <span className="hint-muted">{user.email}</span>
            <button className="btn" onClick={handleLogout}>Sign Out</button>
          </div>
        </div>
        <main className="page-content">{renderPage()}</main>
      </div>
    </div>
  );
}
