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

## What you can do with it

- **Save your servers once:** address, model and API key (stored encrypted), then reuse them in every test.
- **Build test suites:** pick the prompts, how many users at the same time (say 1, 10, 50, 100), how many
  requests per level and how often to repeat it. Two ready-made starter benchmarks are included.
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
  `curl -u reader:PASSWORD http://localhost:8085/api/runs`. The API docs are at `/api/docs`.

## Quick start

You need Docker with Docker Compose. The app comes as one image on Docker Hub,
[`cyanistdev/tokenridge`](https://hub.docker.com/r/cyanistdev/tokenridge).

1. Make a folder and get the compose file:

   ```bash
   mkdir tokenridge && cd tokenridge
   curl -O https://tokenridge-docs.ibahadirsoylu.com/files/compose.yaml
   ```

2. Create a `.env` file next to it with the password for the first admin account:

   ```bash
   ADMIN_PASSWORD=pick-a-password
   ```

3. Start it and open http://localhost:8085:

   ```bash
   docker compose up -d
   ```

Sign in as `admin`. `ADMIN_PASSWORD` is only used on the very first start, to make that account; after
that the app keeps its own copy, so change the password and add more users on the **Access** page.
Lost the admin password? Set a new one from the container:

```bash
docker exec -it tokenridge python -m app.set_password admin
```

Running Kubernetes instead? The guide has a ready-made YAML file that runs under the *restricted* Pod
Security Standard: [Install and start](https://tokenridge-docs.ibahadirsoylu.com/install/#kubernetes).

The [documentation](https://tokenridge-docs.ibahadirsoylu.com) walks you through your first test, and
covers hardware needs, every page and every setting.

## Settings

Settings go in `.env`. The ones people change most:

- **`ENCRYPTION_KEY`:** locks the API keys you save in the app. Keep it with your backups.
- **`DATABASE_URL`:** PostgreSQL instead of the built-in SQLite.
- **`PUBLIC_URL`, `COOKIE_SECURE`:** when the app sits behind a proxy with HTTPS.
- **`OIDC_…`:** single sign-on with any OpenID Connect provider.

The full list is under [All settings](https://tokenridge-docs.ibahadirsoylu.com/install/#all-settings) in the guide.

## A few things to know

- **Benchmarks change what they measure.** Run tests when nobody else is using the server, or the numbers
  will include their traffic (and their users will feel yours).
- **Testers can point the app at any URL.** Give that role only to people you trust.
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
