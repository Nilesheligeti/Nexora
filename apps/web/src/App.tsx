import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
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
  Menu,
  MessageSquareCode,
  Network,
  PlayCircle,
  Settings,
  Wrench,
  X,
} from "lucide-react";
import { clearApiCache, fetchMe, listApprovals, loginUser, registerUser } from "./api";
import { ErrorBanner, PageSkeleton, ToastProvider } from "./components/UI";
import type { AuthUser, PageId, WorkspaceSummary } from "./types";

// Code-split all 14 pages so heavy React Flow / graph bundles never slow initial load.
const DashboardPage = lazy(() => import("./pages/DashboardPage").then((m) => ({ default: m.DashboardPage })));
const AIChatPage = lazy(() => import("./pages/AIChatPage").then((m) => ({ default: m.AIChatPage })));
const AgentStudioPage = lazy(() => import("./pages/AgentStudioPage").then((m) => ({ default: m.AgentStudioPage })));
const MarketplacePage = lazy(() => import("./pages/MarketplacePage").then((m) => ({ default: m.MarketplacePage })));
const WorkflowBuilderPage = lazy(() =>
  import("./pages/WorkflowBuilderPage").then((m) => ({ default: m.WorkflowBuilderPage })),
);
const ExecutionCenterPage = lazy(() =>
  import("./pages/ExecutionCenterPage").then((m) => ({ default: m.ExecutionCenterPage })),
);
const KnowledgeBasePage = lazy(() =>
  import("./pages/KnowledgeBasePage").then((m) => ({ default: m.KnowledgeBasePage })),
);
const KnowledgeGraphPage = lazy(() =>
  import("./pages/KnowledgeGraphPage").then((m) => ({ default: m.KnowledgeGraphPage })),
);
const MCPToolsPage = lazy(() => import("./pages/MCPToolsPage").then((m) => ({ default: m.MCPToolsPage })));
const ModelManagementPage = lazy(() =>
  import("./pages/ModelManagementPage").then((m) => ({ default: m.ModelManagementPage })),
);
const ApprovalsPage = lazy(() => import("./pages/ApprovalsPage").then((m) => ({ default: m.ApprovalsPage })));
const ExecutionHistoryPage = lazy(() =>
  import("./pages/ExecutionHistoryPage").then((m) => ({ default: m.ExecutionHistoryPage })),
);
const MonitoringPage = lazy(() => import("./pages/MonitoringPage").then((m) => ({ default: m.MonitoringPage })));
const SettingsPage = lazy(() => import("./pages/SettingsPage").then((m) => ({ default: m.SettingsPage })));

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

function AppShell() {
  const [token, setToken] = useState(() => localStorage.getItem("agentforge_access_token") ?? "");
  const [user, setUser] = useState<AuthUser | null>(null);
  const [workspaces, setWorkspaces] = useState<WorkspaceSummary[]>([]);
  const [activeWs, setActiveWs] = useState(() => localStorage.getItem("agentforge_workspace_id") ?? "");
  const [page, setPage] = useState<PageId>("dashboard");
  const [pendingCount, setPendingCount] = useState(0);
  const [drawerOpen, setDrawerOpen] = useState(false);

  const activeWsRef = useRef(activeWs);
  activeWsRef.current = activeWs;

  // Auth form state
  const [authMode, setAuthMode] = useState<"login" | "register">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [wsName, setWsName] = useState("");
  const [authError, setAuthError] = useState("");

  const persistSession = useCallback(
    (newToken: string, newUser: AuthUser, newWorkspaces: WorkspaceSummary[]) => {
      clearApiCache();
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
    clearApiCache();
    setToken("");
    setUser(null);
    setWorkspaces([]);
    setActiveWs("");
    setPendingCount(0);
    setDrawerOpen(false);
    localStorage.removeItem("agentforge_access_token");
    localStorage.removeItem("agentforge_workspace_id");
  }, []);

  // Only re-fetch /v1/auth/me when the token changes (never on workspace switches!).
  useEffect(() => {
    if (!token) return;
    let cancelled = false;
    fetchMe(token)
      .then((res) => {
        if (cancelled) return;
        setUser(res.data.user);
        setWorkspaces(res.data.workspaces);
        const currentWs = activeWsRef.current;
        const stillValid = res.data.workspaces.some((w) => w.id === currentWs);
        if ((!currentWs || !stillValid) && res.data.workspaces[0]?.id) {
          const fallback = res.data.workspaces[0].id;
          setActiveWs(fallback);
          localStorage.setItem("agentforge_workspace_id", fallback);
        }
      })
      .catch(() => {
        if (!cancelled) handleLogout();
      });
    return () => {
      cancelled = true;
    };
  }, [token, handleLogout]);

  // Live pending approvals count badge for the sidebar.
  const refreshPendingCount = useCallback(async () => {
    if (!token || !activeWs) return;
    try {
      const res = await listApprovals(activeWs, token, "PENDING", true);
      setPendingCount(res.data.length);
    } catch {
      /* keep previous count silently */
    }
  }, [activeWs, token]);

  useEffect(() => {
    if (!token || !activeWs || !user) return;
    void refreshPendingCount();
    const interval = window.setInterval(() => void refreshPendingCount(), 20_000);
    return () => window.clearInterval(interval);
  }, [token, activeWs, user, refreshPendingCount]);

  const handleSelectPage = useCallback((nextPage: PageId) => {
    setPage(nextPage);
    setDrawerOpen(false);
  }, []);

  const handleSwitchWorkspace = useCallback((id: string) => {
    clearApiCache();
    setActiveWs(id);
    setPendingCount(0);
    localStorage.setItem("agentforge_workspace_id", id);
  }, []);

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

  const activeWsObj = useMemo(
    () => workspaces.find((w) => w.id === activeWs),
    [workspaces, activeWs],
  );

  if (!token || !user || !activeWs) {
    return (
      <main className="auth-screen">
        <section className="card auth-card">
          <div className="brand" style={{ paddingLeft: 0, marginBottom: "1rem" }}>
            <div className="brand-mark">NX</div>
            <div>
              <div className="brand-title">Nexora</div>
              <div className="brand-sub">Multi-Agent Orchestration Platform</div>
            </div>
          </div>
          {authError && (
            <div style={{ marginBottom: "0.75rem" }}>
              <ErrorBanner message={authError} />
            </div>
          )}
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void handleAuthSubmit();
            }}
          >
            <label className="field">
              <span>Email</span>
              <input
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="you@company.com"
              />
            </label>
            <label className="field">
              <span>Password</span>
              <input
                type="password"
                required
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="••••••••"
              />
            </label>
            {authMode === "register" && (
              <>
                <label className="field">
                  <span>Display Name</span>
                  <input
                    required
                    value={displayName}
                    onChange={(e) => setDisplayName(e.target.value)}
                    placeholder="Your Name"
                  />
                </label>
                <label className="field">
                  <span>Workspace Name (optional)</span>
                  <input
                    value={wsName}
                    onChange={(e) => setWsName(e.target.value)}
                    placeholder="Engineering Lab"
                  />
                </label>
              </>
            )}
            <div className="actions" style={{ marginTop: "0.5rem" }}>
              <button type="submit" className="btn primary" style={{ flex: 1 }}>
                {authMode === "login" ? "Sign In" : "Create Account"}
              </button>
              <button
                type="button"
                className="btn"
                onClick={() => setAuthMode(authMode === "login" ? "register" : "login")}
              >
                {authMode === "login" ? "Register" : "Back to Login"}
              </button>
            </div>
          </form>
        </section>
      </main>
    );
  }

  const renderPage = () => {
    switch (page) {
      case "dashboard":
        return <DashboardPage ws={activeWs} token={token} onNavigate={handleSelectPage} />;
      case "chat":
        return <AIChatPage ws={activeWs} token={token} onPendingChange={setPendingCount} />;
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
        return <ApprovalsPage ws={activeWs} token={token} onPendingChange={setPendingCount} />;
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
            onSwitchWorkspace={handleSwitchWorkspace}
            onLogout={handleLogout}
          />
        );
    }
  };

  return (
    <div className="app-layout">
      {drawerOpen && (
        <button
          type="button"
          className="sidebar-backdrop"
          aria-label="Close navigation menu"
          onClick={() => setDrawerOpen(false)}
        />
      )}

      <aside className={`sidebar ${drawerOpen ? "open" : ""}`} aria-label="Primary navigation">
        <div className="sidebar-header">
          <div className="brand">
            <div className="brand-mark">NX</div>
            <div>
              <div className="brand-title">Nexora</div>
              <div className="brand-sub">{activeWsObj?.name ?? "Workspace"}</div>
            </div>
          </div>
          <button
            type="button"
            className="btn sm sidebar-close"
            aria-label="Close navigation"
            onClick={() => setDrawerOpen(false)}
          >
            <X size={15} />
          </button>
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
                    type="button"
                    className={`nav-item ${page === item.id ? "active" : ""}`}
                    onClick={() => handleSelectPage(item.id)}
                  >
                    <Icon size={16} />
                    <span>{item.label}</span>
                    {item.id === "approvals" && pendingCount > 0 && (
                      <span className="nav-badge" aria-label={`${pendingCount} pending approvals`}>
                        {pendingCount}
                      </span>
                    )}
                  </button>
                );
              })}
            </nav>
          </div>
        ))}
      </aside>

      <div className="main-area">
        <header className="topbar">
          <div className="row">
            <button
              type="button"
              className="btn sm menu-toggle"
              aria-label="Open navigation menu"
              onClick={() => setDrawerOpen(true)}
            >
              <Menu size={16} />
            </button>
            <span className="badge info">{activeWsObj?.role ?? "member"}</span>
          </div>
          <div className="row">
            <span className="hint-muted">{user.email}</span>
            <button type="button" className="btn sm" onClick={handleLogout}>
              Sign Out
            </button>
          </div>
        </header>
        <main className="page-content">
          <Suspense fallback={<PageSkeleton />}>{renderPage()}</Suspense>
        </main>
      </div>
    </div>
  );
}

export function App() {
  return (
    <ToastProvider>
      <AppShell />
    </ToastProvider>
  );
}
