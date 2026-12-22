import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { Activity, Disc3, Gauge, TrendingUp, Workflow } from "lucide-react";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, NavLink, Navigate, Route, Routes } from "react-router-dom";
import { api } from "./api";
import { BenchmarksPage, CassettesPage, FitPage } from "./pages/other";
import { RunPage, RunsPage } from "./pages/runs";
import { WorkflowPage, WorkflowsPage } from "./pages/workflows";
import "./styles.css";
import { cx } from "./ui";

const RAILS = [
  { to: "/workflows", label: "Workflows", icon: Workflow },
  { to: "/runs", label: "Runs", icon: Activity },
  { to: "/fit", label: "Optimize", icon: TrendingUp },
  { to: "/benchmarks", label: "Benchmarks", icon: Gauge },
  { to: "/cassettes", label: "Cassettes", icon: Disc3 },
];

function Shell({ children }: { children: React.ReactNode }) {
  const health = useQuery({ queryKey: ["health"], queryFn: api.health, refetchInterval: 30_000 });
  return (
    <div className="flex h-full">
      <nav className="flex w-44 shrink-0 flex-col border-r border-border bg-bg-1 p-2">
        <div className="mb-3 px-2 py-1 text-sm font-semibold">
          operad <span className="text-accent">studio</span>
        </div>
        {RAILS.map(({ to, label, icon: Icon }) => (
          <NavLink
            key={to}
            to={to}
            className={({ isActive }) =>
              cx(
                "flex items-center gap-2 rounded px-2 py-1.5 text-xs",
                isActive ? "bg-bg-2 text-accent" : "text-muted hover:bg-bg-2 hover:text-text",
              )
            }
          >
            <Icon size={14} /> {label}
          </NavLink>
        ))}
        <div
          className="mt-auto px-2 text-[10px] text-muted-2"
          title={JSON.stringify(health.data ?? {}, null, 2)}
        >
          <span
            className={cx("mr-1 inline-block h-1.5 w-1.5 rounded-full", health.data?.ok ? "bg-ok" : "bg-err")}
          />
          {health.data ? `backend ${health.data.version}` : "backend offline"}
        </div>
      </nav>
      <main className="min-w-0 flex-1 overflow-auto p-5">{children}</main>
    </div>
  );
}

const OptimizeIndex = () => (
  <div className="text-xs text-muted">
    Start a fit from a workflow page (<b>Fit</b> button); its Pareto frontier opens at{" "}
    <code>/fit/:jobId</code>.
  </div>
);

const qc = new QueryClient({
  defaultOptions: { queries: { staleTime: 5_000, refetchOnWindowFocus: false } },
});

createRoot(document.getElementById("root") as HTMLElement).render(
  <StrictMode>
    <QueryClientProvider client={qc}>
      <BrowserRouter>
        <Shell>
          <Routes>
            <Route path="/" element={<Navigate to="/workflows" replace />} />
            <Route path="/workflows" element={<WorkflowsPage />} />
            <Route path="/workflows/:digest" element={<WorkflowPage />} />
            <Route path="/runs" element={<RunsPage />} />
            <Route path="/runs/:runId" element={<RunPage />} />
            <Route path="/fit" element={<OptimizeIndex />} />
            <Route path="/fit/:jobId" element={<FitPage />} />
            <Route path="/benchmarks" element={<BenchmarksPage />} />
            <Route path="/cassettes" element={<CassettesPage />} />
            <Route path="*" element={<Navigate to="/workflows" replace />} />
          </Routes>
        </Shell>
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
);
