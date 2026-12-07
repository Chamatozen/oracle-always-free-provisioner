# Agent Execution Protocol - OCI Provisioner Setup

This document serves as the execution protocol for AI Agents (Claude Code, Antigravity, Codex CLI, etc.).

It is the brain of the `oracle-always-free-provisioner` repository: the agent reads it, configures the Oracle Cloud credentials, auto-discovers the infrastructure IDs, and starts the provisioner robot in the background. The human-facing guide is `README.md`.

## Prerequisites Input
The user will provide:
1. The raw OCI Configuration block (`[DEFAULT]` with user, tenancy, fingerprint, region).
2. The local file path to the downloaded private key file (`.pem`).

## Target shape (Always Free limits — do not get this wrong)
- **Default target: 2 OCPU / 12 GB.** That is the current Always Free cap for the `VM.Standard.A1.Flex` shape for new accounts. Capture 1 OCPU / 6 GB first, then scale to 2 OCPU / 12 GB.
- **Never target 4 OCPU / 24 GB by default.** The author's 4 OCPU / 24 GB came from an older quota (account created Nov 2026, before Oracle changed the catalog). Under the current policy, an A1 instance above 2 OCPU / 12 GB is **pay-as-you-go and WILL be charged**.
- The provisioner refuses any target above the free cap unless `--allow-paid-scale-up` is passed explicitly. Only use that flag if the user explicitly asks for a larger shape **and** accepts the charges — and tell them the larger free capacities may return to Always Free in the future, at which point the flag becomes safe to use while staying free (verify on the Cost Analysis panel that it is still R$ 0,00).

## Step-by-Step Autonomous Execution Protocol

### Step 1: Environment & File Permission Setup
- Create directory `~/.oci/` with permissions `700` (`chmod 700 ~/.oci`).
- Save the private key to `~/.oci/oci_api_key.pem` with permissions `600` (`chmod 600 ~/.oci/oci_api_key.pem`).
- Write the `~/.oci/config` file, referencing `key_file=~/.oci/oci_api_key.pem`. Ensure permissions `600`.
- Verify OCI API connectivity by querying identity information via `oci` SDK or Python script.

### Step 2: SSH Key Generation
- Check if `~/.ssh/oci_a1_ed25519` exists.
- If not, generate a new ED25519 keypair specifically for the instance:
  `ssh-keygen -t ed25519 -f ~/.ssh/oci_a1_ed25519 -N ""`
- Read the public key content from `~/.ssh/oci_a1_ed25519.pub`.

### Step 3: OCI SDK Auto-Discovery Logic
Run Python auto-discovery via OCI SDK to obtain:
1. **Compartment/Tenancy OCID:** Extracted directly from `~/.oci/config`.
2. **Availability Domains:** List all ADs available in the configured region (`identity.list_availability_domains`).
3. **Subnet OCID:**
   - Search for existing public subnets in the compartment.
   - If no public subnet is found, inform the user or pick the default VCN subnet.
4. **Image OCID:**
   - Query compute images matching `Oracle Linux` (version 9) or `Ubuntu` (22.04/24.04) for architecture `aarch64` and shape `VM.Standard.A1.Flex`.

### Step 4: Python Environment & Dependencies
- Create virtual environment: `python3 -m venv venv`.
- Activate and upgrade pip: `./venv/bin/pip install --upgrade pip`.
- Install required packages: `./venv/bin/pip install -r requirements.txt`.

### Step 5: Process Supervision (PM2 or systemd)
- Check if `pm2` is installed on the host system (`command -v pm2`).
- If `pm2` is available:
  - Start the process: `pm2 start run.sh --name oracle-provisioner`
  - Save PM2 list: `pm2 save`
  - Show recent logs to confirm active execution.
- If `pm2` is NOT available:
  - Offer to run directly via nohup/background or create a user-level `systemd` unit.

### Step 6: Output & Verification to User
Present a concise summary:
- OCI Connection Status (SUCCESS).
- Auto-discovered Subnet and Image IDs.
- Local SSH Key path (`~/.ssh/oci_a1_ed25519`).
- Status of background process (`pm2 status`).
- Instructions on how the user will be notified upon instance creation.
