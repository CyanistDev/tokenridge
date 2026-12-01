<p align="center">
  <img src="frontend/public/icon.png" width="96" alt="TokenRidge">
</p>

<h1 align="center">TokenRidge</h1>

<p align="center">
  Load test your LLM servers from the browser, keep every result, and compare them later.
</p>

<p align="center">
  <a href="https://tokenridge-docs.ibahadirsoylu.com"><b>Documentation</b></a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#licence">Licence</a>
</p>

---

Benchmarking an LLM server usually means a pile of command-line flags, prompt files, a spreadsheet for
the results and a vague memory of which settings you used last time. TokenRidge puts all of that behind
a web page. You add your server, pick a test, press start, and come back to charts you can actually
read. Every run is kept, so next week you can still see what changed.

It's built for vLLM and also tested with llama.cpp; any other OpenAI-compatible endpoint (SGLang, TGI, a
hosted API) should work too. The server metrics need vLLM's `/metrics` page.

![TokenRidge showing a finished benchmark](https://tokenridge-docs.ibahadirsoylu.com/img/run-results.png)

## Who does the measuring?

Not TokenRidge. The load and the numbers come from two well-known open-source tools:

- **[GuideLLM](https://github.com/vllm-project/guidellm)** from the vLLM project
- **[AIPerf](https://github.com/ai-dynamo/aiperf)** from NVIDIA

TokenRidge is everything around them. It builds the setups that would otherwise take a lot of flags and
scripting, runs them one after another, collects the results in one place and shows them. You choose
which tool a test uses. The app averages the repetitions and draws the charts. The only requests it
sends itself are one check before a test (to see that the server answers) and the optional warm-up
requests; neither is part of the results.

Don't want to take our word for it? Every run shows the exact command it ran, so you can repeat any test
by hand without the app and check the numbers yourself.

The tools run in a separate small program, the **agent** (`tokenridge-agent`). The standard install starts
one next to the app. You can add more agents on any machine that reaches your model servers; one beside a
model server gives the cleanest numbers, as the load does not cross the network first. Each agent asks the app for work, runs one test at a time and sends the results back. Agents on
different servers run at the same time; an agent keeps nothing on disk.

## What you can do with it

- **Save your servers once:** address, model and API key (stored encrypted), then reuse them in every test.
- **Build test suites:** pick the prompts, how many users at the same time (say 1, 10, 50, 100), how many
  requests per level and how often to repeat it. Ready-made suites are included: two starter benchmarks (one per engine), a KV cache test and a stress test that ramps from 50 to 500 concurrent requests.
- **Two kinds of tests:**
  - **Speed under load:** how throughput and waiting times change as more people use the server at once.
  - **KV cache filling:** how many different long prompts the server's prefix cache really holds, which
    matters for chat history, RAG and agents.
- **Run on several servers in one go:** the same suite against different endpoints or settings, one after
  another, then compare them.
- **Plan tests:** start later, or repeat every night with a cron schedule.
- **Read the results:** throughput, time to first token, latency and errors per level, with how much the
  repetitions varied, so you can tell a real difference from noise.
- **vLLM server metrics:** KV cache usage, queue length, prefix cache hits and more, recorded next to
  every stage.
- **Compare up to 8 runs** side by side, and download any run as PDF or CSV.
- **AI assistant (optional):** connect a model that supports tool calling and ask it to explain a run,
  compare results or set up a test with you. It only does what your role allows, and it never changes
  anything until you press Confirm. The model's server needs tool calling switched on (vLLM:
  `--enable-auto-tool-choice --tool-call-parser …`, llama.cpp: `--jinja`).
- **Teams:** user accounts with reader, tester and admin roles, groups, and single sign-on (OpenID Connect).
- **REST API:** everything the pages do, with the same roles, for your own scripts. For example
  `curl -u reader:PASSWORD http://localhost:8085/api/runs`. The API docs are at `/api/docs` (sign in to the app first).

## Quick start

You need Docker with Docker Compose. The app and its agent are two images on Docker Hub,
[`cyanistdev/tokenridge`](https://hub.docker.com/r/cyanistdev/tokenridge) and
[`cyanistdev/tokenridge-agent`](https://hub.docker.com/r/cyanistdev/tokenridge-agent).

1. Make a folder and get the compose file:

   ```bash
   mkdir tokenridge && cd tokenridge
   curl -O https://tokenridge-docs.ibahadirsoylu.com/files/compose.yaml
   ```

2. Create a `.env` file next to it (random values: `openssl rand -hex 32`). Examples:
   [`.env.example`](.env.example), and [`.env.secure.example`](.env.secure.example) for agents that
   need their own token.

   ```bash
   ENCRYPTION_KEY=random-value
   AGENT_SIGNUP_TOKEN=random-value
   ```

3. Start it and open http://localhost:8085:

   ```bash
   docker compose up -d
   ```

Sign in as `admin`. On its very first start the app makes that account with a random password and writes it
in its log: `docker logs tokenridge`. To pick the password yourself, set `ADMIN_PASSWORD` in `.env` before the
first start. After that the app keeps its own copy, so change the password and add more users on the
**Access** page.
Lost the admin password? Set a new one from the container:

```bash
docker exec -it tokenridge python -m app.set_password admin
```

Running Kubernetes instead? The guide has a ready-made YAML file that runs under the *restricted* Pod
Security Standard: [Install and start](https://tokenridge-docs.ibahadirsoylu.com/install/#kubernetes).

The [documentation](https://tokenridge-docs.ibahadirsoylu.com) walks you through your first test, and
covers hardware needs, every page and every setting.

## More agents

To test a model server from close by, start another agent next to it. It only connects out to the app, so
that machine needs no open port:

```bash
docker run -d --name tokenridge-agent \
  --read-only --tmpfs /tmp:mode=1777 --tmpfs /home/agent:mode=1777 \
  -e TOKENRIDGE_URL=http://address-of-the-app:8085 \
  -e TOKENRIDGE_AGENT_NAME=gpu-server-1 \
  -e TOKENRIDGE_AGENT_TOKEN=value-of-AGENT_SIGNUP_TOKEN \
  cyanistdev/tokenridge-agent
```

It then appears in **Settings → Agents** by itself. In **New run** you pick which agent runs the test, and in
**Endpoints** which agent checks the connection. For no agent next to the app, start only the app:
`docker compose up -d tokenridge`.

- **Names:** give every agent its own name (`TOKENRIDGE_AGENT_NAME`; without it, the container's hostname). While one
  agent is connected, a second one with the same name or token from another machine is refused, and both the
  app's and the agent's logs say why.
- **`SECURE_AGENTS=false` (default):** new agents join with `AGENT_SIGNUP_TOKEN` from `.env`. Anyone who has that
  token can add an agent and receive the endpoint API keys of the tests it runs, so keep it secret.
- **`SECURE_AGENTS=true`** (see `.env.secure.example`): agents join only with a custom token made with **Add agent**
  in **Settings → Agents**, which also shows the command to start the agent. `AGENT_SIGNUP_TOKEN` is not used.

Is the app behind HTTPS with a private or self-signed certificate? Mount its CA file into the agent and
set `TOKENRIDGE_CA_FILE` to it. The file may hold a chain or several CAs. The agent uses it to reach the
app, and helm and curl tasks trust it too (together with the public CAs and **Settings → Trusted
certificates**).

## Tasks between runs: kubectl, helm, curl

In **New run → Other tasks** you can add **kubectl**, **helm** and **curl** tasks next to runs and pauses,
for example to restart vLLM, `helm upgrade` it with other settings, or `kubectl apply` YAML you paste with
the task, before the next run. The set's agent runs them. You type the command after the tool's name; only common, safe subcommands and options are
allowed (no `exec`, `cp`, plugins, local files or other servers), and the reason is shown when one is not.
There is no shell, so `;`, `|` and `$( )` do nothing. Admins store kubeconfigs in **Settings →
Kubeconfigs** (encrypted; the agent gets one only while a task uses it; kubeconfigs that run sign-in
programs or read files are refused). By default only admins may use these tasks; **Settings → Tasks →
Testers can use kubectl, helm and curl tasks** lets testers use them too.

A task is stopped after its time limit, together with everything it started. **Settings → Tasks** sets
the longest custom task time (pauses, kubectl, helm, curl; default 60 minutes) and the longest endpoint
task time (one run; default 0 = no limit). The default task time (2 minutes) is
how long a run keeps trying its endpoint when it starts (**Give up after**), and the **Time limit** of kubectl,
helm and curl tasks. Both can be edited for each task in **New run** (⚙).

## Backups

The data lives in the `tokenridge-data` volume. With the built-in SQLite, make a copy while the app runs:

```bash
docker exec tokenridge python -m app.backup
```

It goes to `/data/backups/` in that volume, and the command says how to put it back. The app also makes a copy
there by itself before each database update; it keeps the last 5. If an update fails, the app puts that copy
back and stops, and its log says why: start the previous version again, or fix the cause. An older app version
never opens data a newer one has updated: it stops and says which version the data needs. With PostgreSQL,
the same command shows the `pg_dump` command to use instead.

## Settings

Settings go in `.env`. The ones people change most:

- **`ENCRYPTION_KEY`:** locks the API keys you save in the app (`openssl rand -hex 32`). Keep it with your backups.
- **`AGENT_SIGNUP_TOKEN`:** the sign-up token of the agent next to the app.
- **`SECURE_AGENTS`:** `true` = agents sign up only with tokens made in the app (default `false`).
- **`DATABASE_URL`:** PostgreSQL instead of the built-in SQLite.
- **`PUBLIC_URL`, `COOKIE_SECURE`:** when the app sits behind a proxy with HTTPS.
- On / off settings (`SECURE_AGENTS`, `COOKIE_SECURE`) are on with `true` or `1`; anything else is off.
- **`OIDC_…`:** single sign-on with any OpenID Connect provider.

The full list is under [All settings](https://tokenridge-docs.ibahadirsoylu.com/install/#all-settings) in the guide.

## A few things to know

- **Benchmarks change what they measure.** Run tests when nobody else is using the server, or the numbers
  will include their traffic (and their users will feel yours).
- **Testers can point the app at any URL.** Give that role only to people you trust. A saved API key is only
  sent to the server it was saved for: a new address needs the key typed again.
- **Wrong passwords:** after 10 wrong passwords for one name from one address, that name is locked from that
  address for 15 minutes (30 from one address lock the address). Behind a proxy every user comes from the
  proxy's address, so they share the address limit.
- **API keys and the SSO secret** are stored encrypted and never sent back to the browser. Passwords are
  stored as scrypt hashes.
- **On a shared network, use HTTPS.** Scripts can sign in with HTTP Basic auth, which is readable on plain HTTP.
- **The AI assistant sends what it reads** (results, settings) to the model you choose. The panel warns
  you when that model is outside your network.

## Updating and removing

Get the new version with `docker compose pull` and `docker compose up -d`; your data stays in its volume.

`docker compose down -v` stops the app **and deletes all its data**. Leave out `-v` to keep it.

Want to build the image yourself? Clone this repository and run `docker compose up -d --build`.

## Licence

TokenRidge is under the **Sustainable Use License 1.0**. In short:

- **You can** use it and change it for your own company, for personal use or for anything non-commercial,
  and give copies away for free.
- **You can't** sell it, offer it as a paid or hosted service, or remove the copyright and licence notices.

That's a summary, not legal advice: the [LICENSE](LICENSE) file is what counts.

The built-in prompts keep their own licences (MT-Bench: Apache-2.0, HumanEval: MIT), and GuideLLM and
AIPerf are under their own licences too. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and the
`licenses/` folder.
