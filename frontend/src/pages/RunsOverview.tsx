// Runs page overview: four tiles above the Runs list; "Hide overview" folds them (remembered in the browser).
import { useState } from "react";
import { Link } from "react-router";
import { ChevronDown, ChevronUp } from "lucide-react";
import { api } from "../api";
import { fmt } from "../format";
import { AgentName, Run } from "../types";
import { useLoad } from "../components";
import { Tile } from "./RunDetail";
import { Button } from "@/components/ui/button";

const HIDDEN_KEY = "runs-overview-hidden";
const WEEK_MS = 7 * 24 * 3600 * 1000;

function readHidden(): boolean {
  try {
    return localStorage.getItem(HIDDEN_KEY) === "1";
  } catch {
    return false;
  }
}

/** The four numbers: runs this week, best output, newest TTFT, agents online. */
function OverviewTiles({ runs, agents }: { runs: Run[]; agents: AgentName[] | null }) {
  const since = Date.now() - WEEK_MS;
  const thisWeek = runs.filter((r) => new Date(r.created_at).getTime() >= since);
  const activeNow = runs.filter((r) => r.status === "running" || r.status === "queued" || r.status === "paused");
  const finished = runs.filter((r) => r.status === "completed" && r.headline);
  const best = [...finished].sort(
    (a, b) => (b.headline!.output_tokens_per_s ?? 0) - (a.headline!.output_tokens_per_s ?? 0),
  )[0];
  const newest = finished[0];
  const usable = (agents ?? []).filter((a) => a.status !== "off");
  const online = usable.filter((a) => a.status === "online" || a.status === "busy");
  return (
    <div className="tiles">
      <Tile
        label="Runs in the last 7 days"
        info="Runs and runs of sets started in the last 7 days, whatever their result."
        value={String(thisWeek.length)}
        sub={activeNow.length ? `${activeNow.length} running or waiting now` : "Nothing running now"}
      />
      <Tile
        label="Best peak output"
        info="The highest output tokens per second of any finished run, at its best concurrency level."
        value={best ? fmt(best.headline!.output_tokens_per_s) : "–"}
        unit={best ? "tok/s" : undefined}
        sub={
          best ? (
            <Link to={`/runs/${best.id}`}>
              #{best.id} · {best.model}
            </Link>
          ) : (
            "No finished run yet"
          )
        }
      />
      <Tile
        label="TTFT p50 of the newest run"
        info="Typical time to first token (p50) of the newest finished run, at its peak level."
        value={newest?.headline?.ttft_ms_p50 != null ? fmt(newest.headline.ttft_ms_p50) : "–"}
        unit={newest?.headline?.ttft_ms_p50 != null ? "ms" : undefined}
        sub={
          newest ? (
            <Link to={`/runs/${newest.id}`}>
              #{newest.id} · {newest.name}
            </Link>
          ) : (
            "No finished run yet"
          )
        }
      />
      <Tile
        label="Agents online"
        info="Agents that can take a test now (online or busy), of all agents that are not turned off."
        value={agents ? `${online.length} / ${usable.length}` : "–"}
        sub={
          usable.length === 0
            ? "No agents yet: add one in Settings → Agents"
            : usable.length === online.length
              ? "All usable agents are up"
              : `${usable.length - online.length} offline or waiting for a token`
        }
      />
    </div>
  );
}

export function RunsOverview({ runs }: { runs: Run[] }) {
  const [hidden, setHidden] = useState(readHidden);
  const agents = useLoad(() => api<AgentName[]>("/agents/names"), [], 5000);
  const toggle = () => {
    setHidden(!hidden);
    try {
      localStorage.setItem(HIDDEN_KEY, hidden ? "0" : "1");
    } catch {
      // the choice is only not remembered
    }
  };
  return (
    <section className="runs-overview">
      <div className="row justify-between mb-8">
        <h2 className="m-0 overview-title">Overview</h2>
        <Button variant="ghost" size="sm" onClick={toggle} aria-expanded={!hidden}>
          {hidden ? <ChevronDown /> : <ChevronUp />}
          {hidden ? "Show overview" : "Hide overview"}
        </Button>
      </div>
      {!hidden && <OverviewTiles runs={runs} agents={agents.data} />}
    </section>
  );
}
