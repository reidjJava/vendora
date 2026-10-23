# Dedicated local runner VMs

These tools prepare two **independent Ubuntu 24.04 x64 guests** on a Windows
workstation with VirtualBox. They do not create cloud resources, change existing
VMs, register runners automatically, or touch the Vendora production database.

## Resources and ownership

| Guest | CPU | RAM | Dynamic disk | Host-only SSH |
| --- | --- | --- | --- | --- |
| vendora-ci-01 | 4 | 8 GiB | 60 GiB | 127.0.0.1:22441 |
| vendora-deploy-01 | 1 | 2 GiB | 16 GiB | 127.0.0.1:22442 |

Each uses its own default NAT network. Shared folders, clipboard sharing, USB
and drag-and-drop are disabled. Existing guests, including `windows12`, are not
modified. The Windows host needs at least 85 GiB free before creating these VMs.
The PC must remain powered on and online to execute jobs. Starting the VMs after
Windows login is separate from the systemd services inside each Linux VM.

Start the prepared guests without opening a desktop window:

```powershell
& 'C:/Program Files/Oracle/VirtualBox/VBoxManage.exe' startvm vendora-ci-01 --type headless
& 'C:/Program Files/Oracle/VirtualBox/VBoxManage.exe' startvm vendora-deploy-01 --type headless
```

To stop an idle guest gracefully, use `VBoxManage controlvm NAME acpipowerbutton`
and wait for `local-vms.py --status` to report `poweroff`. Do not power off a guest
while it is executing a job. No Windows autostart entry is created by these tools.

VM disks, the bootstrap private key and logs live under the ignored
`data/runners/` directory. The bootstrap key is restricted to its Windows owner.
No SSH password or GitHub token is embedded in the cloud-init ISO. The ISO
contains only the bootstrap SSH **public** key. Guest SSH host keys are taken
from their local serial consoles; connections must use `known_hosts` with
`StrictHostKeyChecking=yes`.

## Create or inspect guests

Install the host-only ISO dependency into your tooling environment:

```powershell
.venv/Scripts/python.exe -m pip install pycdlib
.venv/Scripts/python.exe deploy/runners/local-vms.py
.venv/Scripts/python.exe deploy/runners/local-vms.py --status
```

Creation refuses to overwrite any existing Vendora VM. The official Canonical
generic VMDK is verified against SHA256SUMS before conversion to VDI. Azure VHD
images are deliberately not used: those images are not general Hyper-V guests.
The recorded `ubuntu-image.json` contains the download URL and checked digest.

## Provision Ubuntu

Copy `provision.sh` to each VM using the pinned SSH configuration, then run it
through the bootstrap administrator with `sudo bash provision.sh ci` or
`sudo bash provision.sh deploy`. The script refuses an existing
`/opt/vendora/.env` and refuses to mix roles.

CI gets Python 3.12, official Docker Engine/Compose, a checksum-verified Node 24
LTS archive and Chromium with its system libraries. The unprivileged `actions`
user belongs to Docker **only on the CI guest**. Deploy gets Git, SSH and rsync,
without sudo/Docker privileges for `actions`.

Journald storage is bounded. The CI guest has a daily systemd cleanup timer for
old, unreferenced Docker build cache, dangling images and runner diagnostics.
It never prunes volumes. The script refuses a production host.

## Install and register runners

`register.py ci|deploy --prepare-only` installs and verifies the latest official
Linux x64 runner using its GitHub release SHA-256 digest, without registering it
or starting a service. `--release-metadata FILE` accepts a public release JSON
previously fetched from the official GitHub API; it is useful when the guest's
anonymous API quota is exhausted. Do not copy a GitHub PAT into a guest.

Registration is a **separate** operation. Only after credential isolation and
GitHub authorization are verified, invoke `register.py ci|deploy` with an
authorized, short-lived registration token on stdin over SSH. It passes the
token through `ACTIONS_RUNNER_INPUT_TOKEN`, never command-line arguments. The
runner registers as `vendora-ci-01` or `vendora-deploy-01` and systemd runs it as
`actions`, with automatic restart and boot enablement. Runner self-updates remain
enabled.

**Do not start the CI runner while production SSH credentials remain available
as repository-level Actions secrets.** Private repository access and fork
blocking do not isolate repository secrets between jobs. GitHub Free also does
not provide the private-repository branch/environment protections described in
the GitHub documentation. Verify the chosen access model before enabling jobs.

## Test without GitHub access

Use a source-only checkout with no `.env` and no GitHub credentials, create a
Python virtual environment and install `.[all,dev]` with the runtime constraints.
From that checkout, run `bash deploy/runners/validate.sh` as `actions`.

The script performs Ruff, shell/Compose/dashboard validation, JavaScript syntax,
Chromium integration tests and the full pytest suite with PostgreSQL 18. Each
invocation gets a unique Compose project and a free local port. A trap removes
only that invocation's test containers and volumes, including on failure.
It does not start Vendora's production worker or make purchases on Playerok.

`deploy.sh` is an SSH/rsync transport. It requires a dedicated SSH identity at
`/home/actions/.ssh/vendora-deploy` and the pinned production host key at
`/home/actions/.ssh/vendora-known-hosts`, both owned by `actions` with mode 600.
Override their paths using `VENDORA_DEPLOY_IDENTITY_FILE` and
`VENDORA_DEPLOY_KNOWN_HOSTS_FILE` when needed. Their parent directory must remain
private (mode 700). The private identity stays only on the deploy VM, outside
the runner checkout. The workflow does not accept production credentials from
GitHub repository secrets or SSH passwords. It preserves application secrets/data
and delegates the actual update to the existing `remote-deploy.sh`.

Generate the identity on the deploy VM. Adding its public key to production's
authorized keys requires explicit owner approval. Prefix the authorized key with
`restrict` to disable forwarding, agent access and PTY allocation. This still
permits deployment commands with the remote user's privileges; it is not a
command allowlist. Verify key-only SSH with strict host-key checking before
removing obsolete repository-level production credentials or registering CI.
