# llm-lan: expose Ollama on a Mac to selected LAN clients

[日本語](README.ja.md)

`llm-lan` makes Ollama (TCP 11434) on a Mac reachable **only from the LAN clients you allow**, for example from the Simkivo server. It uses a pf anchor for inbound traffic only and does not touch outbound rules.

## Usage (on the Mac running Ollama)

```bash
sudo llm-lan open            # open until closed (survives reboots)
sudo llm-lan open 120        # open for 120 minutes, then close automatically
sudo llm-lan status
sudo llm-lan close           # back to localhost only
```

## Behaviour

| Item | open | close |
|---|---|---|
| Ollama listen address | `OLLAMA_HOST=0.0.0.0:11434` (rewrites `~/Library/LaunchAgents/local.ollama.plist` and restarts Ollama) | `127.0.0.1:11434` |
| pf (anchor `com.apple/910.llm-lan`) | allow 11434 from `$ALLOW`, block other inbound | block 11434 from anything but lo0 |
| Background | LaunchDaemon `local.llm-lan` closes expired openings and reloads the pf rules after a reboot (every 60 s) | |

- Settings are in `/etc/llm-lan.conf`:
  - `ALLOW`: allowed clients, for example `192.168.1.0/24` or single addresses.
  - `LLM_USER`: the user whose LaunchAgent runs Ollama. Empty means the console user.
  - `PAUSE_FLAG`: optional; while this file exists, llm-lan only rewrites the plist and does not restart Ollama (for tools that stop Ollama on purpose).
- Ollama has no authentication. The pf `ALLOW` list is the only access control.

## Install (from your workstation)

```bash
scp -r infra/macstudio-llm-lan USER@MAC_HOST:~/llm-lan
ssh -t USER@MAC_HOST 'sudo sh ~/llm-lan/install.sh && sudo llm-lan open'
```

## Files

- `llm-lan` → `/usr/local/sbin/llm-lan` (symlinked into `/usr/local/bin`)
- `llm-lan.conf` → `/etc/llm-lan.conf` (an existing file is never overwritten)
- `local.llm-lan.plist` → `/Library/LaunchDaemons/local.llm-lan.plist`
