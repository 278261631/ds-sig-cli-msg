# Signal bridge adapter

This Host-only DSH plugin exposes a small loopback HTTP API for the local Signal × DeepSeek tray application.

It binds `127.0.0.1:18766`, writes a random per-activation bearer token to the configured `state/dsh-adapter.token` file, and never listens on a non-loopback address.

Capabilities:

- list workspaces and their sessions, including `updatedAt`, running state, title and the newest non-archived non-blank active session;
- submit a text prompt to a fixed session or the workspace's automatically resolved active session;
- wait for the turn to finish and return only the final assistant text;
- report when the session requires desktop approval or user input.

The adapter does not approve tools, answer user questions, or create a separate model history. Prompts enter the selected live DSH session through the ordinary session controller and are visible in the desktop UI.
