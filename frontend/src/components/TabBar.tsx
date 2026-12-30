import {
  FileDiff,
  ListChecks,
  MessageSquare,
  Terminal,
} from "lucide-react";
import type { SessionState, TabId } from "../types";

interface TabBarProps {
  activeTab: TabId;
  onSelectTab: (tab: TabId) => void;
  state: SessionState;
  hasPendingApproval: boolean;
  diffCount: number;
  commandCount: number;
}

export function TabBar({
  activeTab,
  onSelectTab,
  state,
  hasPendingApproval,
  diffCount,
  commandCount,
}: TabBarProps) {
  const planHighlight = state === "WAITING_PLAN_APPROVAL";

  return (
    <nav className="tab-bar" role="tablist" aria-label="Main navigation">
      <button
        type="button"
        role="tab"
        aria-selected={activeTab === "chat"}
        className={`tab-btn ${activeTab === "chat" ? "active" : ""}`}
        onClick={() => onSelectTab("chat")}
      >
        <MessageSquare size={15} />
        <span>Chat</span>
        {hasPendingApproval && <span className="tab-dot alert" />}
      </button>

      <button
        type="button"
        role="tab"
        aria-selected={activeTab === "plan"}
        className={`tab-btn ${activeTab === "plan" ? "active" : ""}`}
        onClick={() => onSelectTab("plan")}
      >
        <ListChecks size={15} />
        <span>Plan / Tasks</span>
        {planHighlight && <span className="tab-dot warn" />}
      </button>

      <button
        type="button"
        role="tab"
        aria-selected={activeTab === "diff"}
        className={`tab-btn ${activeTab === "diff" ? "active" : ""}`}
        onClick={() => onSelectTab("diff")}
      >
        <FileDiff size={15} />
        <span>Diff</span>
        {diffCount > 0 && <span className="tab-count">{diffCount}</span>}
      </button>

      <button
        type="button"
        role="tab"
        aria-selected={activeTab === "terminal"}
        className={`tab-btn ${activeTab === "terminal" ? "active" : ""}`}
        onClick={() => onSelectTab("terminal")}
      >
        <Terminal size={15} />
        <span>Terminal</span>
        {commandCount > 0 && <span className="tab-count">{commandCount}</span>}
      </button>
    </nav>
  );
}
