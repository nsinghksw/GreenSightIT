# GreenSight IT

**Evidence-based IT resource planning for cost, carbon and e-waste.**

Repository: https://github.com/nsinghksw/GreenSightIT

GreenSight IT collects read-only telemetry from PCs, servers, colocation and cloud machines. It turns that data into a carbon and cost baseline, ranked savings options and a live business case, and it re-measures every action so that savings are checked, not just claimed.

It covers five sustainability levers: **power management**, **server consolidation**, **useful-life extension**, **right-sizing** and **storage (dark data) review**.

There are two ways to run it:

| | **Test with the simulator** | **Real pilot** |
|---|---|---|
| Purpose | Try every feature in minutes, no other computers needed | Measure your real computers |
| Data | 61 labelled simulated systems across 9 sites (a hypothetical 10,000-user organization), plus optionally this computer | Real agents only |
| Files | `simulator/` | `pilot/server/` and `pilot/client/` |
| Database | `data/demo.sqlite3` | `data/pilot.sqlite3` (kept separate, so test data never mixes with real data) |

## Full project proposal

The detailed project plan is in [`docs/GreenSight_IT_Full_Proposal.pdf`](docs/GreenSight_IT_Full_Proposal.pdf) (49 pages; [Word version](docs/GreenSight_IT_Full_Proposal.docx) to adapt for your own organization). It covers the problem and research gaps, methodology and evidence rules, the five levers, architecture, security, the business case (NPV, payback, Monte Carlo), risks, the pilot plan, setup (Appendix A) and the sources.

The business case uses a hypothetical company with 10,000 users. To build your own, change the inputs in **Decide › Business case** or in the Word version.

---

## Features

- **See the current state**: carbon (t CO₂e), energy (MWh), cost and data coverage per region, site and device, using each site's eGRID2023 grid factor and hosting PUE.
- **Compare options**: 2–6 options per flagged device, with $/yr, kg CO₂e, one-off cost, payback, pros, cons and confidence. Four evidence-built packages (*Safe start*, *Recommended*, *Maximum impact*, *Low upfront cost*) plus a *Custom* mix.
- **Decide**: an organization-wide business case (NPV, payback, ROSI, break-even) with Monte Carlo uncertainty.
- **Verify**: monthly baseline snapshots, shared action statuses (Proposed → Approved → Done → Verified) and a hash-chained audit log.
- **Alerts**: critical events sent by email (SMTP), SMS (Twilio), phone push (ntfy) or Teams/Slack webhooks.
- **Views**: Admin, Leader, On-call engineer and Viewer. Permissions are enforced by the server through separate read, write and admin keys.
- **Signed agent controls**: allow-listed run-time settings, proposed by one person and signed (Ed25519) by a second.
- **Share**: a public HTTPS link and QR code through a Cloudflare quick tunnel, or HTTPS on your own network.
- **Lightweight**: the server and dashboard use only the Python standard library, with no web framework and no CDN. The agent needs `psutil`.

## Project structure

```
GreenSightIT/
├── launch.py                 # one entry point: demo | server | agent | dashboard
├── requirements.txt          # psutil (agent), cryptography (signed settings, LAN certificate)
│
├── simulator/                # TEST with simulated data
│   ├── simulator.py          #   61 labelled simulated systems, four scenarios
│   ├── RUN_DEMO_WINDOWS.cmd
│   ├── RUN_DEMO_AND_SHARE_WINDOWS.cmd
│   └── run_demo_mac_linux.sh
│
├── pilot/                    # REAL PILOT
│   ├── server/               #   on the server computer
│   │   ├── START_SERVER_WINDOWS.cmd
│   │   ├── START_SERVER_AND_SHARE_WINDOWS.cmd   (public HTTPS address via Cloudflare)
│   │   ├── START_SERVER_LAN_WINDOWS.cmd         (HTTPS on your network)
│   │   └── start_server_mac_linux.sh
│   └── client/               #   on each monitored computer
│       ├── START_AGENT_WINDOWS.cmd
│       └── start_agent_mac_linux.sh
│
├── server/                   # receiving server and back end
│   ├── server.py             #   HTTP API, SQLite storage, event checker
│   ├── assessment.py  options.py  packages.py  patterns.py  montecarlo.py
│   ├── grid.py  progress.py  agentctl.py  notifier.py  reports.py  qr.py
│   └── make_cert.py          #   self-signed HTTPS certificate for LAN mode
├── client/                   # the read-only agent: agent.py, collectors.py, settings_policy.py
├── dashboard/                # web UI: index.html, app.js, style.css (served by the server)
├── setup/                    # installers used by the double-click files
│   ├── Setup-And-Run.ps1     #   Windows
│   └── setup_and_run.sh      #   macOS / Linux
├── tests/test_system.py      # 156 end-to-end checks
├── docs/                     # full project proposal (PDF and Word)
│
├── data/                     # databases, created at run time (git-ignored)
└── .runtime/                 # keys, share links, QR codes, logs, created at run time (git-ignored)
```

You don't install the external packages (psutil, cryptography) or Python yourself, and they aren't stored in the repo. The setup scripts install [uv](https://docs.astral.sh/uv/), which downloads Python 3.12 and the packages into its own cache. Nothing else on the computer changes.

## Requirements

- Windows 10/11, macOS or Linux
- Internet access on first run (about 60 MB)
- Optional: [cloudflared](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/) for a public link. The Windows share scripts install it, and on macOS the setup script uses Homebrew if available.

## Get the code

```bash
git clone https://github.com/nsinghksw/GreenSightIT.git
cd GreenSightIT
```

You can also use **Code → Download ZIP** and extract it anywhere. The scripts work from any folder, including paths with spaces, OneDrive folders and network drives.

---

## 1. Test with the simulator

Use this to try GreenSight on one computer.

| System | Run | What happens |
|---|---|---|
| Windows | Double-click `simulator\RUN_DEMO_WINDOWS.cmd` | Installs uv → Python 3.12 + packages if missing. Starts the server, dashboard, 61 simulated systems and an agent on this PC, then opens the dashboard. |
| Windows, for an audience | Double-click `simulator\RUN_DEMO_AND_SHARE_WINDOWS.cmd` | The same, plus a public HTTPS viewer link and a QR code page for the projector |
| macOS / Linux | `sh simulator/run_demo_mac_linux.sh` (add `--share` for the link, `--no-agent` to skip the local agent) | The same. Ctrl+C stops everything. |

Or start it from the command line:
```bash
uv run --python 3.12 --with psutil --with cryptography python launch.py demo --with-agent
```

| Demo option | Purpose |
|---|---|
| `--scenario peak` | Load surge: resource-pressure alerts |
| `--scenario dropout` | Devices go silent: their time counts as *unknown*, never *off* |
| `--scenario incident` | Database/web VMs saturate and a server goes silent: critical events and notifications |
| `--day-seconds 180` | Faster simulated day (default 300 s = 24 h) |
| `--fresh` | Start with an empty demo database |
| `--tunnel` | Public HTTPS link and QR code |

**Demo walkthrough** (the dashboard opens on **Start › Guided demo**):
1. **See**: carbon, energy, cost, data quality, and where the carbon comes from.
2. **Options**: pick a package (*Safe start*, *Recommended*, *Maximum impact*, *Low upfront cost*) or build a *Custom* one.
3. **Compare**: the package grouped by action. Click a group to list those devices, then click a device for its See → Compare → Act panel.
4. **Decide**: the organization-wide business case for that package.

To run more simulated systems from a second computer:
```bash
GS_WRITE_TOKEN=<write key> uv run --python 3.12 python simulator/simulator.py --server <address> --prefix R1- --backfill 15
```

---

## 2. Real pilot

The real pilot needs one **server** computer and any number of **client** computers running the agent. The simulator isn't used.

### 2.1 Start the server (once, on the server computer)

Pick how agents and viewers will reach it:

| Reach | Windows | macOS / Linux |
|---|---|---|
| This computer only | `pilot\server\START_SERVER_WINDOWS.cmd` | `sh pilot/server/start_server_mac_linux.sh` |
| **Anywhere, over the internet** (simplest: no firewall or certificate setup) | `pilot\server\START_SERVER_AND_SHARE_WINDOWS.cmd` | `sh pilot/server/start_server_mac_linux.sh --share` |
| Your own network (HTTPS, port 8443) | `pilot\server\START_SERVER_LAN_WINDOWS.cmd` | `sh pilot/server/start_server_mac_linux.sh --lan` |

From the command line: `uv run --python 3.12 --with cryptography python launch.py server [--tunnel | --lan]`.

The server window shows the **server address**. The keys are in `.runtime/credentials.json`:

| Key | Give it to | Allows |
|---|---|---|
| Read | Dashboard viewers | View only |
| Write | Agent computers only | Send readings |
| Admin | Nobody (keep it) | Alert settings, snapshots, action statuses, agent changes |

- **LAN mode:** a self-signed certificate is created in `certs/` on first start. Allow the port once in an administrator PowerShell: `New-NetFirewallRule -DisplayName "GreenSight 8443" -Direction Inbound -Protocol TCP -LocalPort 8443 -Action Allow -Profile Private`.
- **Cloudflare mode:** the address changes every time you start the server. The link only works while the server window is open.

### 2.2 Start an agent on each monitored computer

Copy or clone the project onto the computer, then:

| System | Run |
|---|---|
| Windows | Double-click `pilot\client\START_AGENT_WINDOWS.cmd`. It asks for the **server address** and the **write key**, and for a LAN server also the path to a copy of `server.crt`. |
| macOS / Linux | `sh pilot/client/start_agent_mac_linux.sh --server=https://<address> --token=<write key>` (LAN: add `--ca=server.crt`) |

Or from the command line, where any agent option can be added:
```bash
uv run --python 3.12 --with psutil --with cryptography python launch.py agent \
  --server https://<address> --token <write key> \
  --device-type laptop --site "Head office" --region "Pacific Northwest" --grid NWPP
```

| Agent option | Purpose |
|---|---|
| `--device NAME` | Name on the dashboard (default: the computer's name). Avoid personal names. |
| `--device-type laptop\|desktop\|server` | Device type (default: detected) |
| `--site --region --grid` | Your office, region and eGRID subregion |
| `--hosting cloud --provider aws --cloud-region us-east-1 --vcpu 8 --monthly-cost 310` | A cloud VM |
| `--hosting colo --grid RFCW --monthly-cost 700` | A colocation server |
| `--sensitive` | Also check disk encryption, and alert if the disk is unencrypted or the device goes silent |
| `--scan-root FOLDER` | Metadata-only stale-data audit of one approved folder |
| `--no-remote-config` | Ignore settings changes from the dashboard |
| `--fast` | Read and upload every 15 s instead of 60 s / 5 min (for testing) |

Agents are read-only and install nothing as a service; Ctrl+C stops them. A real device is screened after 8 hours of data.

### 2.3 Open the dashboard from anywhere

The dashboard is a web page served by the server, so nothing needs installing. Open the link in any browser, on a laptop, phone or projector PC:

| From | Link |
|---|---|
| The server computer | `http://127.0.0.1:8765/#token=<read key>` (opens automatically) |
| Your network (LAN mode) | `https://<server-ip>:8443/#token=<read key>` |
| Anywhere (Cloudflare mode) | `https://<random>.trycloudflare.com/#token=<read key>`, or scan the QR code |

To print and open the right links again at any time, run this on the server computer:
```bash
uv run --python 3.12 python launch.py dashboard          # add --qr to open the QR code page
```

---

## Using the dashboard

- **Sections:** **Start** (Summary, Guided demo), **See** (Overview, Progress, Carbon baseline, Regions & grid, Devices, Cloud & colocation), **Compare** (Options & groups, Device detail, Usage patterns, Dark data), **Decide** (Business case), **Alerts** and **Admin** (Agents, Notifications).
- **Views** (top right): *Admin* (everything), *Leader* (summary and decisions), *On-call engineer* (alerts first) and *Viewer* (read-only tour; the default for shared links).
- **Share** (top right) shows the QR code. **Download ▾** exports Excel, CSV or JSON.
- **Alerts (admin):**
  1. Go to **Admin › Notifications** and unlock with the admin key.
  2. Choose severity, event types and regions.
  3. Turn on email, SMS, ntfy push or a Teams/Slack webhook, and use **Send test**.
- **Signed agent settings (admin):**
  1. Go to **Admin › Agents**, choose agents or a site, pick a mode such as *Troubleshoot 1 h*, then **Propose change**.
  2. A second person signs it with `approver/approver_private_key.pem`, which is created on first start.

  Agents apply only signed, in-range settings.
- **Revoke shared links:** start with `--rotate-tokens`.

## Tests

```bash
uv run --python 3.12 --with psutil --with cryptography python tests/test_system.py
```

This runs 156 end-to-end checks on a temporary port and database. They cover authentication, validation, every lever rule, options and packages, alerts (against local stub servers), reports, signed agent settings, snapshots, the QR code and the business-case figures. Two of the checks (decoding the QR code and opening the Excel report) run only when `opencv-python` and `openpyxl` are installed, so a clean setup reports 154/154.

## Troubleshooting

| Message | What to do |
|---|---|
| `port 8765 is already in use` | GreenSight is already running. Close its window, or start with `--port 8775`. |
| `The public link could not be created` | cloudflared was blocked (firewall, antivirus or company network) or Cloudflare had a hiccup. GreenSight keeps running on this computer. Try again later, or use LAN mode. |
| `The server rejected the write key (401)` | The agent has the read or admin key, or an old key from before `--rotate-tokens`. Copy `GS_WRITE_TOKEN` again. |
| `The write key is missing or incomplete` | Paste the whole key (about 43 characters). |
| `Waiting for the GreenSight server at …` | The server is stopped or unreachable. The agent keeps its readings and sends them when the server is back. |
| `Server certificate not trusted` (LAN) | Copy the server's `certs/server.crt` to the agent computer and pass `--ca server.crt`. |
| Dashboard shows `TOKEN NEEDED` or `PAGE ERROR` | Open the full link that includes `#token=…` (`launch.py dashboard` prints it), and press Ctrl+F5 to reload. |
| PowerShell says scripts are disabled | Use the `.cmd` files. They start PowerShell with the right setting for that window only. |

## Security and privacy

- **Read-only agents.** No remote commands, no changes to the computer, no file contents read. File names are opt-in.
- **Unknown, never savings.** Missing data counts as *unknown* time. Estimates are labelled as estimates.
- **Separate keys, enforced by the server.** The key in a link travels after `#`, so it isn't sent in web requests. Downloads use a header.
- **No secrets in the repo.** `.runtime/`, `approver/`, `certs/` and `data/` are git-ignored.
- **Prototype scope.** Fine for demos and pilots. Production needs SSO with role-based access, per-device identity, rate limiting and a named Cloudflare tunnel with Access.
- **Privacy.** Telemetry is for resource planning only, never for employee performance monitoring.

## License

[MIT](LICENSE) © 2026 Nishant Singh
