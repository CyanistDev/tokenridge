// Plain-words explanations of the metrics, shown behind the ⓘ icons.
import { AgentStatus } from "./types";

/** Plain-words explanations of the metrics, shown behind the "i" icons. */
export const EXPLAIN = {
  concurrency: "How many requests are being answered at the same moment, like that many users waiting at once.",
  throughput:
    "Output tokens per second, added up over all requests running together. This is the server's total speed. Higher is better.",
  ttft: "Time to first token: how long a user waits after sending a prompt until the first word appears. Lower is better.",
  latency:
    "How long a whole request takes, from sending the prompt to the last token. It grows with the length of the answer.",
  itl: "Average pause between two tokens of the same answer. Lower means smoother, faster text.",
  stream: "Tokens per second inside one answer, after its first token: the writing speed one user sees.",
  rps: "Finished requests per second, over all users together.",
  percentiles:
    "p50: the typical request (half are faster).\np95 and p99: the slow ones, 95% / 99% of requests were faster than this. They show the worst waits users will meet.",
  std: "± (std): how much the repetitions differ from each other. A small value means the result is stable and can be trusted.",
  errors: "Share of requests that failed or timed out.",
  kv: "The server's memory for conversations in progress (KV cache). Near 100% the server has to make requests wait.",
  stage:
    "One stage = one repetition at one concurrency level. A suite with 3 levels and 2 repetitions runs 6 stages, one after another.",
  server:
    "Numbers the vLLM server reports about itself on its /metrics page:\nRead: before, during and after each stage.\nKept apart: from the request results, which the benchmark engine measures from the outside.",
  queue:
    "Queue: waiting before the server starts on a request.\nPrefill: reading the prompt.\nDecode: writing the answer.",
};

/** Plain-words texts about agents (the programs that send the load), for the ⓘ icons. */
/** Extra request fields (suite) and kwargs (a run in New run) are sent as they are. */
export const REQUEST_FIELDS_WARNING =
  "Beware: a field the app sets itself (model, messages, stream) is replaced by yours, which can change or break the test.";

export const AGENT_TEXT = {
  /** New run: just where the test runs; how agents work is explained in Settings -> Agents. */
  runFrom: "Where the test runs from: the agent (a container) that sends the requests to the endpoint.",
  agent:
    "The agent that sends the load: a separate program (tokenridge-agent) that runs GuideLLM or AIPerf and sends the results back here.\nOne at a time: each agent runs one test at a time; different agents run at the same time.\nWhere to run it: any machine that reaches the model server. Beside the server is best: the load does not cross the network first.",
  checkFrom:
    "The agent that runs this check. It reaches the endpoint the same way a test from that agent would, so pick the agent you will test from.",
  status:
    "Online: asked for work in the last 2 minutes.\nBusy: running a test now.\nOffline: not heard from for 2 minutes; its tests wait until it is back.\nTurned off: takes no new tests.\nNeeds a token: it signed up with the shared token from .env, which SECURE_AGENTS=true no longer accepts. Make it a token with New sign-up token; its tests wait until then.",
  tokenOnlySecure:
    "Custom tokens can only be made when SECURE_AGENTS=true. It is off now: connect new agents with AGENT_SIGNUP_TOKEN from the app's .env file.",
  signup:
    "A one-time code for the agent's first contact. The agent keeps it in its settings and gets a fresh key from it every time it starts. Shown only now: copy it.",
  agentVersion:
    'The TokenRidge version the agent was built from. Keep it the same as this app: an older or newer agent may not know every setting the app sends.\n"dev": an agent built from the source without a version number; it is not compared.',
  versions:
    "Versions of GuideLLM and AIPerf in that agent. A different version than this app was built for can change the numbers a little.",
};

export const AGENT_STATUS_LABEL: Record<AgentStatus, string> = {
  online: "Online",
  busy: "Busy",
  offline: "Offline",
  off: "Turned off",
  needs_token: "Needs a token",
};

/** Settings -> Tasks. */
export const TASK_LIMIT_TEXT = {
  custom:
    "The most a custom task may take: how long a pause waits for Continue, and the time limit of a kubectl, helm or curl task. A task that goes over it is stopped, with everything it started. 0 = no limit.",
  endpoint:
    "The most one run (an endpoint task: endpoint check, warm-up and every load step) may take. A run that goes over it is stopped and marked failed. It also caps the Give up after times. 0 = no limit.",
  giveUp:
    "How long a run waits for its endpoint to answer (for example while the model loads), trying every 5 seconds, before it fails. The default is in Settings → Tasks.",
  defaultTime:
    "For tasks without their own time, read when the task starts.\nEndpoint: how long a run waits for its endpoint to answer, trying every 5 seconds, before it fails (Give up after).\nkubectl, helm, curl: the task is stopped after this long (Time limit).",
  bashEnabled:
    "Off (default): nobody can add bash tasks, admins included; runs or planned tests that have one fail when they would start.\nOn: admins can add them.",
  testersUseBash:
    "Off (default): only admins may add bash tasks to runs, plan them, run them again or start them from Saved for later.\nOn: testers may too.\nA run or planned test a tester made while it was on fails when it would start after it is turned off. Separate from the kubectl, helm and curl switch.",
  testersUseTools:
    "Off (default): only admins may add kubectl, helm and curl tasks to runs, plan them, run them again or start them from Saved for later.\nOn: testers may too.\nA run or planned test a tester made with such tasks while this was on fails when it would start after it is turned off, with a note why.",
};

/** Settings -> Kubeconfigs. */
export const KUBECONFIG_TEXT = {
  what: "The file kubectl and helm use to reach a Kubernetes cluster and sign in. kubectl and helm tasks in New run pick one. The app stores it encrypted and sends it to the agent only while a task runs; it is never shown again.",
  content:
    "Paste the whole kubeconfig. Certificates and tokens must be written inside it (certificate-authority-data, client-certificate-data, client-key-data, token). Refused: sign-in programs (exec, auth-provider) and file paths, because they would run programs or read files on the agent.",
  test: "Test: the chosen agent signs in to the cluster with this kubeconfig.\nCluster: the Kubernetes version it answers with.\nPermissions: what the kubeconfig may do in its namespace (kubectl auth can-i --list). Each row is a kind of item and the actions (verbs) allowed on it; * means all.\nThe agent you run tasks from must reach the cluster too.\nHover a result line to see a long error in full.",
};

/** kubectl / helm / curl tasks in New run. */
export const TOOL_TASK_TEXT = {
  kinds:
    "Pause: between two runs the set waits until someone presses Continue.\nkubectl, helm, curl: the set's agent runs the command, e.g. to change the model server between two runs. Only common, safe commands and options are allowed; the reason is shown when one is not.\nbash: the set's agent runs your script as it is, without checks; read the warning in its ⚙ panel.",
  line: "What comes after the tool's name, as you would type it. Quotes work as in a shell, but nothing else does: there is no shell, so ; | $( ) do nothing. Options that run programs, read or write files on the agent, or send the kubeconfig elsewhere are refused.",
  kubeconfig:
    "Which cluster kubectl or helm talks to, and how it signs in. Admins add kubeconfigs in Settings → Kubeconfigs.",
  values:
    "helm only: a values file (YAML) for helm upgrade, as with -f. Leave empty to use only --set and the chart's values.",
  applyNote: "kubectl apply: a YAML to apply box opens below the command; paste the YAML there.",
  manifest:
    "The YAML kubectl applies, as with -f. One or more resources, separated by a line with ---. Write the command as apply, with -n or --dry-run=server if you need them.",
  minutes:
    "The task is stopped after this long, with everything it started, and counts as failed. The default, and the longest custom task time allowed, are in Settings → Tasks.",
  skipCert:
    "Lets curl use -k (does not check the server's certificate). Anyone between the agent and the server could read or change the request. Better: add the server's CA in Settings → Trusted certificates.",
  order:
    "A task runs right after the run before it; after a pause, or before the first run, it runs right before the next run.",
  script:
    "The bash script the set's agent runs, line by line, in a folder of its own that is deleted afterwards. It can call kubectl, helm, curl and the agent's other programs, and programs mounted at /home/agent/bin on the agent. Exit code 0 = done; anything else = failed.",
  bashKubeconfig:
    "Optional: the script finds this kubeconfig in $KUBECONFIG, so kubectl and helm in the script use it.",
};

/** Bash tasks: the full warning on Settings -> Tasks. */
export const BASH_WARNING = [
  "Runs as the agent's user, with the agent's network access.",
  "Can read the agent's sign-up token (with SECURE_AGENTS=false, anyone who has it can add agents).",
  "Not checked like kubectl, helm and curl: a bad script can break the agent until it restarts.",
  "Stopped at its time limit, with everything it started.",
  "Allow it only for people you would give a shell in the agent's container.",
];
