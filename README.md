# iFart — Sparky revival

A small, self-hosted, screen-grounded AI desktop agent. The original August 2025
concept stays intact: a Linux XFCE desktop, a live browser view, and Gemini
choosing the next keyboard/mouse action from a screenshot.

## Quick start

Requirements: Docker Engine or Docker Desktop with Compose, Python 3 (for the
optional configuration helper), and a Gemini API key for real AI tasks. No
subscription is installed or purchased by this project. For a cost-free trial,
use a Google AI Studio project that actually has free-tier access and no paid
billing enabled. API availability, quotas and pricing depend on your account.

```bash
git clone https://github.com/k8o5/ifart.git
cd ifart
python3 setup_env.py
docker compose up --build -d
```

On Windows use `py -3 setup_env.py` instead, or copy `.env.example` to `.env`,
set `GOOGLE_API_KEY`, a unique random eight-character alphanumeric
`VNC_PASSWORD`, and a separate random `SPARKY_TOKEN` of at least 24 characters.
The helper generates both local credentials; open your private `.env` file to
retrieve them. Do not upload or commit that file.

1. Open **http://localhost:6902/** for the Sparky workbench. Enter
   `SPARKY_TOKEN` from your local `.env`.
2. Open **http://localhost:6901/vnc.html** for the live XFCE desktop, click
   Connect and enter `VNC_PASSWORD`.
3. Give Sparky a task, e.g. “Open the file manager and create a folder named
   Test.” Watch the live result. Review requested actions and approve or reject
   them. Use Stop to request cancellation; an ongoing model request is bounded
   by a timeout and cannot be undone if the action already executed.

The dedicated desktop starts even without an API key: you can use it manually,
open the UI and see connection/authentication errors without rebuilding. Set the
key in `.env` and recreate the container to enable real agent work:
`docker compose up -d --force-recreate`.

The workbench takes one task at a time, saves its local task/history state,
accepts follow-up objectives and shows progress. It does not claim to be a
multiagent swarm or an always-online hosted service. The Docker host must stay
running. The original terminal agent is available too:

```bash
docker compose exec desktop python /opt/ifart/agent.py
docker compose exec desktop python /opt/ifart/agent.py --objective "Open the file manager" --max-steps 40
```

For legacy automatic startup, set `AGENT_OBJECTIVE` in your private `.env`.
The desktop opens a terminal with that objective after X is ready. It is
optional; by default the desktop stays idle. The UI and terminal use a shared
lock so two tasks cannot control the desktop simultaneously.

## Live desktop / native VNC

The noVNC browser connection is the default. To enable a native VNC client as
well, recreate with the opt-in local proxy overlay:

```bash
docker compose -f compose.yaml -f compose.native-vnc.yaml up -d --build
```

Connect your VNC client to `127.0.0.1:5901` using your chosen VNC password.
This optional proxy and both web ports bind **only to the Docker host's
loopback interface**; the actual TigerVNC server listens only inside the
container. Plain VNC authentication uses eight characters and these services
are not TLS-encrypted. Never expose them to the Internet, the LAN, or an
untrusted reverse proxy. Use a properly authenticated encrypted tunnel if you
need remote access.

## Model / limits

* Default: `gemini-3.5-flash-lite` (the [documented successor to 2.5 Flash](https://ai.google.dev/gemini-api/docs/deprecations)).
* Set `AGENT_MODEL` in `.env` or use CLI `--model <id>`. The selected model
  must accept images and support JSON responses.
* The maintained [Google GenAI SDK](https://ai.google.dev/gemini-api/docs/libraries)
  replaces the older package. The model receives the current screen image,
  objective and bounded recent action summaries.
* 40 actions per task by default; CLI permits 1–200. Invalid responses,
  unchanged screenshots, denied approvals, errors and cancellation stop the
  loop with a clear status rather than claiming success or retrying forever.
* Check your [Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing)
  and project quotas; the project does not enable billing, but API requests
  can incur provider charges if you supplied a paid key.

## Review and privacy

This is an experimental computer-use agent, not a security sandbox for hostile
code. Keep it on its dedicated desktop. Never put passwords, financial
accounts, private documents, API tokens or other secrets on a screen used by
the agent; **screenshots and objective/context go to Google for inference**.
Review the provider's data terms, including free-tier data handling, first.

Scrolling, waiting and simple focus/navigation can execute automatically.
Clicks, drag/drop, typing and other key presses require explicit review.
The owner sees the proposed actions before execution, and the agent rechecks
the screen after approval to reject stale mouse actions. The model is told to
stop for credentials, external communications, payments, CAPTCHA and system
operations. Prompts cannot guarantee safety; never approve an action you
cannot verify. Stop cannot undo completed actions. Move the pointer to a
screen corner for PyAutoGUI's fail-safe where possible.

The image contains no API key or default VNC password. Credentials come from
the runtime environment; host Docker administrators and processes with the
same UID may access runtime secrets, so treat this as a local trusted
environment. The container runs as a regular user without added privileges
and is not granted access to the host filesystem or Docker socket. Rotate any
key that you may have previously built into an older image or committed.

The agent's human-readable progress/history does not log the raw typed text
or screenshot. Model explanations can still contain sensitive context.
History is stored in the local named volume `sparky-history`; do not share
it without reviewing its contents. `docker compose down` retains it.
`docker compose down -v` removes it permanently.

## Troubleshooting

```bash
docker compose ps
docker compose logs -f desktop
docker compose down
docker compose up -d --build
```

If port 6901 or 6902 is already occupied, change the host port in Compose and
use the corresponding local URLs. Wrong token: use exactly the value in your
private `.env`; wrong VNC password: classic VNC supports only eight
characters. Missing API key, unavailable model or quota: verify the project
and model in Google AI Studio. Firefox does not require the agent to be
connected to Gemini.

The original startup mismatch is fixed: `--objective` is again accepted, X
starts before XFCE, noVNC uses websockify directly, and runtime secrets are no
longer baked into images. A new task is never silently started after an error.

## Tests

```bash
python3 -m unittest discover -s tests -v
bash -n startup.sh
docker compose config --quiet
docker compose up --build -d
docker compose ps
```

The Python tests exercise action parsing, bounds, the actual CLI argument path,
approval/denial, stale-screen handling, stop and finite task limits with local
fixtures, not paid API calls. For live validation, start Compose, check both
browser pages, open the live desktop and run one modest task after adding
your own key. Do not interpret an offline fixture as a live model or container
test.

