// Plain-words explanations of the metrics, shown behind the ⓘ icons.
import { can } from "./api";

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
