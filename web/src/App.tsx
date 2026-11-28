import { NavLink, Navigate, Route, Routes } from "react-router-dom";
import { cx } from "./lib/format";
import ClipsPage from "./pages/ClipsPage";
import DemosPage from "./pages/DemosPage";
import FaceitPage from "./pages/FaceitPage";
import MatchPage from "./pages/MatchPage";
import SettingsPage from "./pages/SettingsPage";

const NAV = [
  { to: "/demos", label: "Demos" },
  { to: "/clips", label: "Clips" },
  { to: "/faceit", label: "FACEIT" },
  { to: "/settings", label: "Settings" },
];

export default function App() {
  return (
    <div className="min-h-screen">
      <header className="sticky top-0 z-40 border-b border-line bg-bg/90 backdrop-blur">
        <div className="mx-auto flex h-14 max-w-7xl items-center gap-6 px-4 sm:px-6">
          <NavLink to="/demos" className="flex items-center gap-2 font-semibold tracking-tight">
            <span className="grid size-7 place-items-center rounded-md bg-accent text-sm font-black text-accent-ink">
              C
            </span>
            clipper
          </NavLink>
          <nav className="flex gap-1">
            {NAV.map((n) => (
              <NavLink
                key={n.to}
                to={n.to}
                className={({ isActive }) =>
                  cx(
                    "rounded-md px-3 py-1.5 text-sm transition-colors",
                    isActive ? "bg-panel-2 text-ink" : "text-muted hover:text-ink",
                  )
                }
              >
                {n.label}
              </NavLink>
            ))}
          </nav>
        </div>
      </header>
      <main className="mx-auto max-w-7xl px-4 py-8 sm:px-6">
        <Routes>
          <Route path="/" element={<Navigate to="/demos" replace />} />
          <Route path="/demos" element={<DemosPage />} />
          <Route path="/demos/:id" element={<MatchPage />} />
          <Route path="/clips" element={<ClipsPage />} />
          <Route path="/faceit" element={<FaceitPage />} />
          <Route path="/settings" element={<SettingsPage />} />
          <Route path="*" element={<Navigate to="/demos" replace />} />
        </Routes>
      </main>
    </div>
  );
}
