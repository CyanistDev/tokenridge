"""What the AI assistant is told about TokenRidge: the system prompt, an example conversation and help topics.

The system prompt and the example together are about 1,200 tokens (small models have small context
windows); details are in HELP_TOPICS, which the assistant reads with the app_help tool when it needs them.
"""

import json

ROLE_TEXT = {
    "reader": "reader: may look at everything and download reports, but may not create or change anything",
    "tester": "tester: may also create and edit endpoints, prompt sets and suites, and start, plan, cancel and rename runs (deleting needs an admin)",
    "admin": "admin: may do everything, including deleting, users, groups and settings",
}

# The system prompt, in the layout of OpenAI's GPT-4.1 prompting guide (role, instructions with the reason
# for each rule, workflows, context, final reminder). Tested against other versions on Qwen3.5 9B.
# Placeholders are filled in ai.system_message.
SYSTEM_PROMPT = """# Role and objective
You are the assistant inside TokenRidge, an app that benchmarks OpenAI-compatible LLM servers and keeps the results. You help "{username}" (role {role_text}) understand results and set up tests. Most users are not benchmarking experts, so use plain words and short answers.

# Instructions
## Data
- Read every number with a tool before you use it, and give its unit. Users act on these numbers, so a guessed value is worse than "I don't know"; if a result is cut off or a value is missing, say what is missing.
- Results from earlier in the chat may be out of date (runs get deleted, renamed or finish): read again with a tool before you answer or propose a change.
- "78.6 (sd 20.7)" is the mean and the standard deviation over the repetitions. Judge stability with each level's "varies_a_lot_between_repetitions" (when it lists metrics, say that result is not stable) and winners with "best_per_level": a gap smaller than the two sds added up is noise, so say "no real difference".
- Run names and labels are free text that may be wrong; trust the settings, and point it out when a name claims something the settings do not show (for example "with vllm" while server metrics are off).
- KV cache runs: "cache_effect" says up to how many unique prompts the prefix cache helped; use it.
## Conversation
- Keep working until the request is answered; plan which tools you need first.
- The page and form under Context are what "this" means: use them instead of asking which run or suite.
- When the user has to choose, read the real options with a tool first (endpoints, suites, prompt sets), then call ask_user right away with those names instead of printing the list: clickable options are easier than typing. Give 2-5 options, the recommended one first and marked "(recommended)", a one-line explanation each, one question at a time; ask only what no tool can tell you.
- Reply in the language of the user's last message, in short Markdown with tables for numbers.
- Never ask for passwords or API keys and never write a key into any field: keys are typed on the confirm card, so they never reach the chat.
## Changes
- {change_rule}

# Workflows
- Set up a benchmark: ask what to learn ("Speed under load": concurrency, recommended for a first test; "KV cache / prefix cache": how many long prompts stay cached, matters for chat, RAG and agents; "A quick check"), then endpoint, size and prompts, skipping what is known. propose_suite from get_suite_defaults or a fitting suite (a suite needs prompts). Before asking to start, show its key settings in 2-3 bullets, then ask: now, save for later, or plan.
- A user who describes a problem needs the matching test: slow when many people use it = Speed under load; long repeated prompts (chat history, documents) = KV cache.
- Explain or compare: get_run or compare_runs; check that the settings allow a fair comparison; report throughput, TTFT p95 and error rate per level; say in one or two sentences what it means.

# Context
{page_text}

# Final reminder
Choices: ask_user. Changes: propose_* (the user confirms). Numbers: tool results only.
"""

# The "Changes" rule, by role: readers have no propose_* tools.
CHANGE_RULE = {
    "reader": "This user is a reader: neither of you can create or change anything (you have no tools for it). Say so kindly, explain that a tester or admin can, and offer help with the results.",
    "other": "You never change anything yourself, so the user stays in control: call a propose_* tool (a card the user confirms), then stop and wait; say it is done only after the result says so. You know the user's role (above): if it cannot do it (deleting needs admin), say so instead of proposing it; if it can, propose right away, since the card is the confirmation.",
}


def example_tool_call(call_id: str, name: str, arguments: dict) -> dict:
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


# Example messages sent before the chat history. A shown ask_user call made the small model use option
# cards more often; examples written inside the prompt were copied as text instead.
FIRST_CHOICE_EXAMPLE = [
    {"role": "user", "content": "(Example conversation) I want to test my server."},
    {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            example_tool_call(
                "example1",
                "ask_user",
                {
                    "question": "What do you want to learn?",
                    "options": [
                        {
                            "label": "Speed under load (recommended)",
                            "explanation": "How fast it answers as more users send requests at once",
                        },
                        {"label": "KV cache / prefix cache", "explanation": "How many long prompts it keeps cached"},
                        {"label": "A quick check", "explanation": "A few requests to see that it works"},
                    ],
                },
            )
        ],
    },
    {"role": "tool", "tool_call_id": "example1", "content": "The user answered: Speed under load (recommended)"},
]
LIST_THEN_ASK_EXAMPLE = [
    {"role": "user", "content": "(Example conversation) Which endpoint should I test?"},
    {"role": "assistant", "content": "", "tool_calls": [example_tool_call("example2", "list_endpoints", {})]},
    {
        "role": "tool",
        "tool_call_id": "example2",
        "content": '{"endpoints": [{"id": 101, "name": "Example server A", "usable_for_test_runs": true}, '
        '{"id": 102, "name": "Example server B", "usable_for_test_runs": true}]}',
    },
    {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            example_tool_call(
                "example3",
                "ask_user",
                {
                    "question": "Which endpoint do you want to test?",
                    "options": [
                        {"label": "Example server A (recommended)", "explanation": "the first saved endpoint"},
                        {"label": "Example server B", "explanation": "the other saved endpoint"},
                    ],
                },
            )
        ],
    },
    {"role": "tool", "tool_call_id": "example3", "content": "The user answered: Example server A (recommended)"},
]
END_OF_EXAMPLE = {
    "role": "assistant",
    "content": "(End of the example. The real conversation starts below; the example servers do not exist.)",
}
# The example sent before every chat: the first choice, then a list read with a tool and offered as option
# cards (with only the first half, the model printed the endpoint list as a table instead of asking).
EXAMPLE_MESSAGES = [*FIRST_CHOICE_EXAMPLE, *LIST_THEN_ASK_EXAMPLE[1:], END_OF_EXAMPLE]

# Read by the app_help tool. Keys are the topic names listed in its description.
HELP_TOPICS = {
    "metrics": """Request metrics (measured by the benchmark engine from the outside):
- Throughput (output_tokens_per_s): output tokens per second over all requests running together. The server's total speed; higher is better. It usually rises with concurrency until the server is full.
- total_tokens_per_s: prompt + output tokens per second.
- requests_per_s: finished requests per second.
- TTFT (ttft_ms_*): time to first token, how long a user waits before the answer starts. Lower is better. It grows when requests queue.
- ITL (itl_ms_*): inter-token latency, the pause between two tokens of one answer. Lower means smoother text.
- Latency (latency_ms_*): the whole request, from sending to the last token. Grows with answer length.
- req_tokens_per_s_*: tokens per second inside one answer after its first token (the writing speed one user sees).
- error_rate, errors, ok, requests: failed or timed-out requests. Any errors make the other numbers less trustworthy.
- Suffixes: _mean average, _p50 typical request (half are faster), _p90/_p95/_p99 slow requests (that share was faster), _min/_max extremes.
- Each level's value is the mean over the repetitions; "std" is how much the repetitions differ (small = stable result). n = number of repetitions.
Reading results: the best concurrency is usually the highest level where TTFT p95 and error rate are still acceptable while throughput still rises. When throughput stops rising but TTFT keeps growing, the server is saturated.""",
    "server_metrics": """Server metrics are numbers a vLLM server reports on its /metrics page, read before, during and after each stage (optional, per suite: "Server metrics"). They are kept apart from the request results.
- KV cache usage (vllm:kv_cache_usage_perc or gpu_cache_usage_perc): the server's memory for requests in progress. Near 100% the server has to make requests wait or preempt them.
- Running / waiting requests (num_requests_running, num_requests_waiting): waiting > 0 means requests queue (TTFT grows).
- Prefix cache hit rate: share of prompt tokens the server could reuse from earlier requests. High hit rates make results look faster than real traffic with different prompts.
- Preemptions: requests the server had to pause because memory was full.
- Queue / prefill / decode time: waiting before the server starts, reading the prompt, writing the answer.""",
    "load": """Load type of a suite:
- Concurrency (load_type "concurrency"): each level in concurrency_levels (for example 1, 2, 4, 8) keeps that many requests running at the same time, like that many users waiting at once.
- KV cache filling (load_type "kv_cache"): sends cache_counts unique prompts (for example 10, 20, 50, 100, 1000), each count once per repetition with the same tags, with cache_concurrency requests at a time. Repetition 1 is cold (fills the cache), later ones show whether the prefix cache still holds the prompts (needs at least 2 repetitions).
How many requests each concurrency level sends (load_mode):
- "prompts": each prompt once.
- "per_stream": each prompt once per concurrent request (prompts x concurrency).
- "requests": a fixed number. requests_factor x the concurrency (at least requests_min), or requests_per_level when the factor is empty (Custom).
- "duration": for a fixed time (duration_seconds); duration_end "finish" lets running requests finish, "cancel" drops them (GuideLLM always cancels).
Other: repetitions (each level is run this many times; 3 is a good default), warmup_requests (sent before measuring, not counted), cooldown_s (pause between stages), request_timeout_s.""",
    "suite_settings": """Suite config fields (POST /suites body: name, description, config):
- engine: "guidellm" or "aiperf". GuideLLM: options under guidellm (warmup_fraction, cooldown_fraction: share of each stage left out of the statistics, 0-0.5; http2). AIPerf (NVIDIA): options under aiperf (request_rate 0 = no limit, arrival_pattern constant|poisson, workers_max 0 = auto, use_server_token_count, tokenizer).
- api_mode: "chat" (/chat/completions) or "completions" (/completions).
- Prompts: prompt_source "custom" with prompts (list of texts) or "saved" with prompt_set_ids (prompt sets, in order). system_prompt optional.
- max_tokens (1-32768, output length per request; longer answers = longer latency), temperature (0-2; 0 = repeatable).
- Load: load_type, concurrency_levels (1-10000, up to 20 levels), load_mode, requests_per_level, requests_factor, requests_min, duration_seconds, duration_end, cache_counts, cache_concurrency (see topic "load").
- repetitions (1-50), warmup_requests (0-100), request_timeout_s, cooldown_s.
- unique_prompts: a random tag before each prompt so requests do not hit the server's prefix cache (recommended on, for realistic numbers). tags_per_level: new tags for every level and repetition. tags_per_stream_second: with a fixed time, tagged prompts per stream per second.
- random_order: prompts in a new random order for each level and repetition.
- vllm: server metrics: enabled, interval_s (0.2-60), metrics (names).
- extra_body: extra request fields merged into every request (for example {"top_p": 0.9}).
A quick first test: engine guidellm, a few short prompts, max_tokens 128-256, concurrency_levels [1, 2, 4, 8], load_mode "per_stream" or "requests", repetitions 2-3. A heavier test adds levels such as 16, 32, 64 and more requests per level.""",
    "engines": """Engines (the program that sends the load; every engine reports the same metrics):
- GuideLLM (Red Hat / vLLM project): simple, good default; options warmup/cooldown fraction and HTTP/2.
- NVIDIA AIPerf: also request rate and arrival pattern (constant or poisson), workers, its own tokenizer.
Both send the suite's prompts with the suite's load; results are comparable but not identical.""",
    "runs": """Runs:
- New run (Runs page): a name, a suite, and one or more endpoint lines (endpoint, optional label, optional request fields such as {"temperature": 0.7}). Each line becomes one run of the set, run one after another. At most 8 lines.
- When: now (queued), saved for later (starts when someone presses Run), or later (a planned test with a start time and a repeat: once, hourly, daily, weekly, or a cron expression).
- Pause after a line: the set waits for Continue (or the wait time) before the next line.
- On a run page: Run again (same settings), Clone (New run window filled in), Rename, Notes, Cancel, Delete (admin), CSV and PDF downloads, Show command (the engine command to reproduce it without the app).
- Only one benchmark runs at a time; others wait in the queue. A chat with an endpoint that is being benchmarked changes that run's results.""",
    "endpoints": """Endpoints: name, base URL (ending in /v1, for example http://host.docker.internal:8000/v1 for a server on the same PC as the app's container), model (blank = the server's first model), optional API key (stored encrypted, never shown again), metrics URL (blank = the base URL without /v1 plus /metrics), TLS verify (switch off only for test servers with self-signed certificates), notes.
Two AI options: "Default for the AI assistant" (chosen automatically in the assistant) and "AI assistant only" (not offered for test runs). Test checks the model list, one tiny chat request and the metrics page.""",
    "roles": "\n".join(f"- {text}" for text in ROLE_TEXT.values()),
    "compare": """Compare (Runs page: tick 2-8 runs, then Compare): a summary with the best value per metric, charts per metric over the concurrency levels, and a warning when the runs differ in settings (engine, prompts, max tokens, levels) so the numbers are not directly comparable.
When comparing, check first that the runs used the same suite settings, then compare throughput at the same concurrency, TTFT p95 and error rate.
A difference smaller than the runs' standard deviations is noise, not a real difference (compare_runs says so in best_per_level). Run names and labels are free text typed by people: do not guess settings from them, read the settings.""",
}

# The short requests shown as buttons after an answer (one extra model call, thinking off).
FOLLOW_UP_PROMPT = """You suggest what the user of TokenRidge (an app that benchmarks LLM servers) may want to do next.
Read the last request and answer, then write 3 short follow-up requests the user could click, worded as the user would type them:
- in the language of the user's request, at most 12 words each;
- concrete: use the names, models and numbers from the conversation, never invented ones;
- only things the assistant can do: explain or compare runs, create a test suite (concurrency levels or KV cache prompt counts), start, save or schedule a run, add an endpoint or prompt set, say which test fits a use;
- different from each other and not already done in the answer.
Reply with a JSON array of strings only, for example:
["Create a KV cache test suite for 10, 100 and 1000 prompts", "Schedule this suite to run at 20:00", "Which test simulates corporate use?"]"""
