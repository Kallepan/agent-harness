# Shared browser

After normal harness setup (`just init` and `just build`), run:

```sh
just start-browser
```

Open [the viewer](http://127.0.0.1:6080/vnc.html) on your Mac. Enter `browser` as the username and the session password printed in your terminal, then click **Connect**. Press Enter in the terminal to start OpenCode. In the OpenCode session, ask:

> @browser Open https://example.com and tell me the page heading. Don't submit anything.

The browser subagent can navigate and interact without tool prompts. It still needs explicit authorization in your request before submitting forms or making persistent changes. The subagent and viewer see the same Chromium desktop; your host browser's profile is not shared. Ordinary `just start` does not load the browser subagent.

## Taking over

Wait for `@browser` to finish its turn before using the viewer. If a site needs you to sign in, do it in the viewer, not in chat. Then explicitly ask `@browser` to continue from the current tab. The browser can act with the permissions of any account signed into that tab; use low-privilege test accounts. The default network configuration permits public HTTP/HTTPS, not local services or private SSO endpoints.

To paste from your Mac, use `Cmd+V` in the noVNC **Clipboard** panel, then click outside the clipboard text box to send it. Focus the remote Chromium field and use `Ctrl+V`. To copy back, use `Ctrl+C` in remote Chromium, then copy the text from the **Clipboard** panel with `Cmd+C`.

The viewer listens only on `127.0.0.1`; don't forward it to other machines. The sidecar does not have the agent's workspace or credentials. Chromium uses a fresh profile each launch. Closing OpenCode removes the browser desktop and its cookies and downloads. If the launcher was interrupted, run `just stop-browser`. This doesn't stop the agent container or delete OpenCode session history. Tool results, including snapshots, may remain in that history.

## Troubleshooting

- **Viewer port is in use:** Free host port `6080`. Avoid running normal and browser-enabled harness sessions simultaneously; they use the same OAuth callback port.
- **Desktop fails to become healthy:** The launcher prints sidecar logs before cleanup. Chromium needs Linux user namespaces and the supplied seccomp profile. Do not disable Chromium's sandbox. The profile is based on [Playwright's Docker seccomp profile](https://github.com/microsoft/playwright/blob/v1.56.1/utils/docker/seccomp_profile.json) with `chroot` allowed for the Chromium zygote inside its own user namespace.
- **Private URL fails:** The desktop only has an internal Docker network and reaches public sites through a filtering proxy. Host localhost, private addresses, and ports other than `80`/`443` are not supported. Use `webfetch` for simple document reading where a browser isn't needed.

## Manual handoff check

In the viewer, paste the following test page into Chromium's address bar. It runs locally and needs no credentials:

```text
data:text/html,<button onclick="this.textContent='Clicked'">Click me</button><input aria-label="Handoff text">
```

Ask `@browser` to snapshot the current tab and click **Click me**. Confirm it reads **Clicked** in the viewer without an approval prompt. Paste a harmless phrase into **Handoff text** through the Clipboard panel, then ask `@browser` to report what it sees. Copy the text back through the panel to verify the reverse direction. Confirm a fresh ordinary `just start` does not offer `@browser`.
