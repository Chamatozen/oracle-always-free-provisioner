#!/usr/bin/env python3
"""Oracle Always Free provisioner.

Retries creating a VM.Standard.A1.Flex (Ampere ARM64) instance until the
Oracle Cloud region has capacity, then scales it up in steps to the target
shape config.

Default target is the CURRENT Always Free cap for new accounts: 2 OCPU /
12 GB. The author's 4 OCPU / 24 GB came from an older quota (account created
Nov 2026, before Oracle changed the catalog). Above 2 OCPU / 12 GB an A1
instance is pay-as-you-go under the current policy, so the script refuses
a larger target unless --allow-paid-scale-up is passed explicitly.

Real run this script is based on: 18,771 attempts over 9 days (26/11-04/12/2026)
in us-ashburn-1, capturing 1 OCPU / 6 GB first and scaling to 4 OCPU / 24 GB
in 2 steps (success reason: scaled_to_target_after_2_attempts) -- on the
author's grandfathered quota, not the current free tier.

Usage:
    python3 provisioner.py                      # full run (uses ~/.oci/config)
    python3 provisioner.py --discover-only      # only auto-discover resources
    python3 provisioner.py --help               # all options

Progress is written to state.json on every attempt; on success a receipt is
written to success.json. Both files live next to this script and contain
account data -- never share or commit them.
"""

import argparse
import json
import os
import random
import signal
import sys
import time
from datetime import datetime, timezone

import oci
from oci.core import ComputeClient, VirtualNetworkClient
from oci.core.models import (
    CreateVnicDetails,
    InstanceSourceViaImageDetails,
    LaunchInstanceDetails,
    LaunchInstanceShapeConfigDetails,
    UpdateInstanceDetails,
    UpdateInstanceShapeConfigDetails,
)
from oci.exceptions import ServiceError
from oci.identity import IdentityClient
from oci.pagination import list_call_get_all_results

# ---------------------------------------------------------------------------
# Defaults (Always Free target -- CURRENT policy for new accounts)
# ---------------------------------------------------------------------------
# The current Always Free cap for the A1 shape is 2 OCPU / 12 GB. The
# author's 4 OCPU / 24 GB came from an older quota (account created Nov 2026,
# before Oracle changed the catalog). Above the cap the instance is
# pay-as-you-go: never scale past it without --allow-paid-scale-up.
FREE_TIER_MAX_OCPUS = 2
FREE_TIER_MAX_MEMORY_GBS = 12
DEFAULT_SHAPE = "VM.Standard.A1.Flex"
DEFAULT_TARGET_OCPUS = FREE_TIER_MAX_OCPUS
DEFAULT_TARGET_MEMORY_GBS = FREE_TIER_MAX_MEMORY_GBS
DEFAULT_BOOT_VOLUME_GBS = 200
DEFAULT_START_OCPUS = 1
DEFAULT_START_MEMORY_GBS = 6
# Capture at 1 OCPU / 6 GB, then scale in steps to the target.
DEFAULT_SCALE_STEPS = [(2, 12)]
DEFAULT_OS = "Oracle Linux"
DEFAULT_OS_VERSION = "9"
DEFAULT_DISPLAY_NAME = "oracle-a1-free"
DEFAULT_SSH_PUBLIC_KEY = "~/.ssh/oci_a1_ed25519.pub"
# Real run averaged ~41 s between attempts (18,771 attempts / 9 days).
DEFAULT_MIN_INTERVAL_SECONDS = 20
DEFAULT_MAX_INTERVAL_SECONDS = 60

STATE_FILE = "state.json"
SUCCESS_FILE = "success.json"

stop_requested = False


def log(message):
    """Print a timestamped log line (PM2 captures stdout)."""
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    print(f"[{ts}] {message}", flush=True)


def utcnow_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def handle_stop(signum, frame):
    global stop_requested
    stop_requested = True
    log(f"Stop requested (signal {signum}); finishing current step...")


# ---------------------------------------------------------------------------
# Auto-discovery (spec section 5)
# ---------------------------------------------------------------------------
def auto_discover_resources(config, compartment_id=None):
    """Discover ADs, a public subnet and the ARM64 image via the OCI SDK.

    Returns a dict with ad_names, subnet_id and image_id. Raises RuntimeError
    when a required resource cannot be found.
    """
    identity = IdentityClient(config)
    network = VirtualNetworkClient(config)
    compute = ComputeClient(config)

    tenancy_id = config["tenancy"]
    compartment_id = compartment_id or tenancy_id

    # 1. Availability Domains
    ads = identity.list_availability_domains(compartment_id).data
    ad_names = [ad.name for ad in ads]
    if not ad_names:
        raise RuntimeError("No availability domains found in this region.")
    log(f"Availability domains: {', '.join(ad_names)}")

    # 2. Public subnet (prefer an AVAILABLE one that allows public IPs)
    subnets = list_call_get_all_results(
        network.list_subnets, compartment_id=compartment_id
    ).data
    public_subnet = next(
        (
            s
            for s in subnets
            if s.lifecycle_state == "AVAILABLE"
            and not s.prohibit_public_ip_on_vnic
        ),
        None,
    )
    if public_subnet is None:
        raise RuntimeError(
            "No public subnet found in this compartment. Create a VCN with a "
            "public subnet first, or pass --subnet-id."
        )
    log(f"Public subnet: {public_subnet.display_name} ({public_subnet.id})")

    # 3. ARM64 image: Oracle Linux 9 for VM.Standard.A1.Flex (A1 is ARM,
    # so the shape filter already restricts to aarch64 images).
    images = list_call_get_all_results(
        compute.list_images,
        compartment_id=compartment_id,
        operating_system=DEFAULT_OS,
        operating_system_version=DEFAULT_OS_VERSION,
        shape=DEFAULT_SHAPE,
    ).data
    available = [i for i in images if i.lifecycle_state == "AVAILABLE"]
    # Prefer the newest Oracle Linux 9 image, then any available one.
    available.sort(key=lambda i: (i.time_created or ""), reverse=True)
    image = next(
        (i for i in available if "Oracle-Linux-9" in (i.display_name or "")),
        available[0] if available else None,
    )
    if image is None:
        raise RuntimeError(
            f"No {DEFAULT_OS} {DEFAULT_OS_VERSION} image found for shape "
            f"{DEFAULT_SHAPE}."
        )
    log(f"Image: {image.display_name} ({image.id})")

    return {
        "ad_names": ad_names,
        "subnet_id": public_subnet.id,
        "image_id": image.id,
    }


# ---------------------------------------------------------------------------
# Instance lifecycle
# ---------------------------------------------------------------------------
def launch_instance(compute, *, compartment_id, ad, subnet_id, image_id,
                    shape, ocpus, memory_gbs, boot_volume_gbs,
                    display_name, ssh_public_key):
    """One launch attempt. Returns the instance OCID or raises ServiceError."""
    details = LaunchInstanceDetails(
        availability_domain=ad,
        compartment_id=compartment_id,
        shape=shape,
        display_name=display_name,
        shape_config=LaunchInstanceShapeConfigDetails(
            ocpus=ocpus, memory_in_gbs=memory_gbs
        ),
        source_details=InstanceSourceViaImageDetails(
            image_id=image_id, boot_volume_size_in_gbs=boot_volume_gbs
        ),
        create_vnic_details=CreateVnicDetails(
            subnet_id=subnet_id, assign_public_ip=True
        ),
        metadata={"ssh_authorized_keys": ssh_public_key},
    )
    response = compute.launch_instance(details)
    return response.data.id


def wait_running(compute, instance_id, timeout=900):
    """Wait until the instance is RUNNING. Returns the instance object."""
    oci.wait_until(
        compute,
        compute.get_instance(instance_id),
        "lifecycle_state",
        "RUNNING",
        max_wait_seconds=timeout,
        max_interval_seconds=15,
    )
    return compute.get_instance(instance_id).data


def get_instance_ips(compute, network, compartment_id, instance_id):
    """Return (public_ip, private_ip) of the instance's primary VNIC."""
    attachments = list_call_get_all_results(
        compute.list_vnic_attachments,
        compartment_id=compartment_id,
        instance_id=instance_id,
    ).data
    if not attachments:
        return None, None
    vnic = network.get_vnic(attachments[0].vnic_id).data
    return vnic.public_ip, vnic.private_ip


def scale_instance(compute, instance_id, steps):
    """Scale the shape config in steps, rebooting after each update.

    steps: list of (ocpus, memory_in_gbs) tuples. Returns the list of
    steps actually applied.
    """
    applied = []
    for ocpus, memory_gbs in steps:
        log(f"Scaling to {ocpus} OCPU / {memory_gbs} GB...")
        compute.update_instance(
            instance_id,
            UpdateInstanceDetails(
                shape_config=UpdateInstanceShapeConfigDetails(
                    ocpus=ocpus, memory_in_gbs=memory_gbs
                )
            ),
        )
        # Shape-config changes take effect after a reboot.
        compute.instance_action(instance_id, "REBOOT")
        instance = wait_running(compute, instance_id)
        cfg = instance.shape_config
        log(
            f"Now at {cfg.ocpus} OCPU / {cfg.memory_in_gbs} GB "
            f"(state: {instance.lifecycle_state})."
        )
        applied.append((ocpus, memory_gbs))
    return applied


# ---------------------------------------------------------------------------
# State / success files
# ---------------------------------------------------------------------------
def write_json(path, data):
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    return None


# ---------------------------------------------------------------------------
# Notification hook (TODO: wire your own mechanism)
# ---------------------------------------------------------------------------
def notify_whatsapp(message):
    """TODO: connect your WhatsApp notification mechanism here.

    The original run sent a WhatsApp message when the instance became
    RUNNING. This repository intentionally ships NO phone numbers, API keys
    or messaging credentials -- implement this function with the sender of
    your choice (e.g. a local WhatsApp gateway, the Meta WhatsApp API, or
    any notifier you already use) and keep the secrets out of the repo.
    """
    log(f"[TODO notify_whatsapp] {message}")


# ---------------------------------------------------------------------------
# Main retry loop
# ---------------------------------------------------------------------------
def run(args):
    config = oci.config.from_file(
        file_location=args.config_file, profile_name=args.profile
    )
    oci.config.validate_config(config)
    tenancy_id = config["tenancy"]
    compartment_id = args.compartment or tenancy_id
    region = config.get("region", args.region or "us-ashburn-1")
    log(f"OCI connection OK (region: {region}, tenancy from config).")

    with open(os.path.expanduser(args.ssh_public_key), encoding="utf-8") as fh:
        ssh_public_key = fh.read().strip()
    if not ssh_public_key.startswith("ssh-"):
        raise RuntimeError(
            f"SSH public key file {args.ssh_public_key} does not look like a "
            "public key. Generate one with: "
            "ssh-keygen -t ed25519 -f ~/.ssh/oci_a1_ed25519 -N \"\""
        )

    resources = auto_discover_resources(config, compartment_id)
    if args.subnet_id:
        resources["subnet_id"] = args.subnet_id
    if args.image_id:
        resources["image_id"] = args.image_id
    ad_names = resources["ad_names"]

    if args.discover_only:
        print(json.dumps(resources, indent=2))
        return 0

    compute = ComputeClient(config)
    network = VirtualNetworkClient(config)

    state = load_state() or {
        "started_at": utcnow_iso(),
        "attempts": 0,
        "status": "running",
        "instance_id": None,
        "last_error": None,
    }
    attempts = state.get("attempts", 0)
    instance_id = state.get("instance_id")

    # Resume: if a previous run already captured an instance, skip to scaling.
    if instance_id:
        try:
            instance = compute.get_instance(instance_id).data
            if instance.lifecycle_state == "RUNNING":
                log(f"Resuming with existing instance {instance_id} (RUNNING).")
            else:
                log(
                    f"Previous instance {instance_id} is "
                    f"{instance.lifecycle_state}; starting a fresh attempt."
                )
                instance_id = None
        except ServiceError as e:
            log(f"Previous instance not reachable ({e.code}); starting fresh.")
            instance_id = None

    scale_steps = [
        (int(p.split(":")[0]), int(p.split(":")[1]))
        for p in args.scale_steps
    ]

    while not stop_requested:
        if instance_id is None:
            attempts += 1
            ad = ad_names[(attempts - 1) % len(ad_names)]
            state.update(
                {
                    "attempts": attempts,
                    "last_attempt_at": utcnow_iso(),
                    "status": "running",
                }
            )
            try:
                log(
                    f"[Attempt #{attempts}] {ad} -> launching "
                    f"{args.shape} ({args.start_ocpus} OCPU / "
                    f"{args.start_memory_gbs} GB)..."
                )
                instance_id = launch_instance(
                    compute,
                    compartment_id=compartment_id,
                    ad=ad,
                    subnet_id=resources["subnet_id"],
                    image_id=resources["image_id"],
                    shape=args.shape,
                    ocpus=args.start_ocpus,
                    memory_gbs=args.start_memory_gbs,
                    boot_volume_gbs=args.boot_volume_gbs,
                    display_name=args.display_name,
                    ssh_public_key=ssh_public_key,
                )
                state["instance_id"] = instance_id
                write_json(STATE_FILE, state)
                log(f"[Attempt #{attempts}] Instance created: {instance_id}")
            except ServiceError as e:
                message = e.message or ""
                state["last_error"] = f"{e.code}: {message}"
                write_json(STATE_FILE, state)
                if e.status == 500 and "Out of host capacity" in message:
                    log(f"[Attempt #{attempts}] Out of host capacity ({ad}).")
                elif e.status == 429:
                    log(f"[Attempt #{attempts}] Throttled by the API (429).")
                    time.sleep(random.uniform(120, 300))
                    continue
                else:
                    log(f"[Attempt #{attempts}] API error {e.status} {e.code}: {message}")
                if args.max_attempts and attempts >= args.max_attempts:
                    log(f"Reached --max-attempts ({args.max_attempts}). Stopping.")
                    return 1
                wait = random.uniform(args.min_interval, args.max_interval)
                log(f"Waiting {wait:.0f}s before the next attempt...")
                time.sleep(wait)
                continue

        # Instance exists: wait for RUNNING, then scale in steps.
        try:
            instance = wait_running(compute, instance_id)
        except Exception as e:  # noqa: BLE001 - timeout or API hiccup
            log(f"Error waiting for instance to run: {e}. Retrying shortly.")
            time.sleep(random.uniform(args.min_interval, args.max_interval))
            instance_id = None
            continue

        log(f"Instance RUNNING: {instance_id}")
        applied_steps = []
        try:
            applied_steps = scale_instance(compute, instance_id, scale_steps)
        except ServiceError as e:
            log(f"Scaling failed ({e.code}: {e.message}); will retry the step.")
            time.sleep(random.uniform(args.min_interval, args.max_interval))
            continue

        public_ip, private_ip = get_instance_ips(
            compute, network, compartment_id, instance_id
        )
        final = compute.get_instance(instance_id).data
        success = {
            "timestamp": utcnow_iso(),
            "attempts": attempts,
            "reason": f"scaled_to_target_after_{len(applied_steps)}_attempts"
            if applied_steps
            else "captured_at_target",
            "instance_id": instance_id,
            "display_name": final.display_name,
            "shape": final.shape,
            "ocpus": final.shape_config.ocpus,
            "memory_in_gbs": final.shape_config.memory_in_gbs,
            "boot_volume_gbs": args.boot_volume_gbs,
            "availability_domain": final.availability_domain,
            "region": region,
            "public_ip": public_ip,
            "private_ip": private_ip,
            "subnet_id": resources["subnet_id"],
            "image_id": resources["image_id"],
            "scale_steps": [
                {"ocpus": o, "memory_in_gbs": m} for o, m in applied_steps
            ],
        }
        write_json(SUCCESS_FILE, success)
        state.update({"status": "success", "instance_id": instance_id})
        write_json(STATE_FILE, state)

        message = (
            f"SUCCESS: {final.shape} ({final.shape_config.ocpus} OCPU / "
            f"{final.shape_config.memory_in_gbs} GB) RUNNING after "
            f"{attempts} attempts. Instance: {final.display_name}."
        )
        log(message)
        notify_whatsapp(message)
        return 0

    write_json(STATE_FILE, state)
    log("Stopped by user. State saved; run again to resume.")
    return 130


def main():
    parser = argparse.ArgumentParser(
        description="Oracle Always Free provisioner: retry instance creation "
        "until capacity opens up, then scale to the target shape."
    )
    parser.add_argument("--config-file", default="~/.oci/config",
                        help="OCI config file (default: ~/.oci/config)")
    parser.add_argument("--profile", default="DEFAULT",
                        help="OCI config profile (default: DEFAULT)")
    parser.add_argument("--region", default=None,
                        help="Region override (default: from config)")
    parser.add_argument("--compartment", default=None,
                        help="Compartment OCID (default: tenancy from config)")
    parser.add_argument("--subnet-id", default=None,
                        help="Subnet OCID override (default: auto-discovered)")
    parser.add_argument("--image-id", default=None,
                        help="Image OCID override (default: auto-discovered)")
    parser.add_argument("--shape", default=DEFAULT_SHAPE,
                        help=f"Shape (default: {DEFAULT_SHAPE})")
    parser.add_argument("--display-name", default=DEFAULT_DISPLAY_NAME,
                        help=f"Instance display name (default: {DEFAULT_DISPLAY_NAME})")
    parser.add_argument("--ssh-public-key", default=DEFAULT_SSH_PUBLIC_KEY,
                        help="SSH public key file (default: %(default)s)")
    parser.add_argument("--start-ocpus", type=int, default=DEFAULT_START_OCPUS,
                        help="OCPUs to capture first (default: %(default)s)")
    parser.add_argument("--start-memory-gbs", type=int,
                        default=DEFAULT_START_MEMORY_GBS,
                        help="Memory (GB) to capture first (default: %(default)s)")
    parser.add_argument("--ocpus", type=int, default=DEFAULT_TARGET_OCPUS,
                        dest="target_ocpus",
                        help="Target OCPUs (default: %(default)s)")
    parser.add_argument("--memory", type=int, default=DEFAULT_TARGET_MEMORY_GBS,
                        dest="target_memory_gbs",
                        help="Target memory in GB (default: %(default)s)")
    parser.add_argument("--boot-volume-gbs", type=int,
                        default=DEFAULT_BOOT_VOLUME_GBS,
                        help="Boot volume size in GB (default: %(default)s)")
    parser.add_argument("--scale-steps", nargs="+", default=None,
                        help="Scale steps as OCPU:MEMORY pairs "
                        "(default: derived from --ocpus/--memory, "
                        "i.e. a single step to the target)")
    parser.add_argument("--allow-paid-scale-up", action="store_true",
                        help="Allow a target above the Always Free cap "
                        "(2 OCPU / 12 GB). WARNING: above the cap the "
                        "instance is pay-as-you-go under Oracle's current "
                        "policy and WILL be charged.")
    parser.add_argument("--min-interval", type=float,
                        default=DEFAULT_MIN_INTERVAL_SECONDS,
                        help="Min seconds between attempts (default: %(default)s)")
    parser.add_argument("--max-interval", type=float,
                        default=DEFAULT_MAX_INTERVAL_SECONDS,
                        help="Max seconds between attempts (default: %(default)s)")
    parser.add_argument("--max-attempts", type=int, default=0,
                        help="Stop after N attempts (0 = unlimited, default)")
    parser.add_argument("--discover-only", action="store_true",
                        help="Only auto-discover ADs/subnet/image and exit")
    args = parser.parse_args()

    # Resolve scale steps: an explicit --scale-steps wins; otherwise derive
    # a single step to the target from --ocpus/--memory. (Previously the
    # default steps silently overwrote an explicit --ocpus/--memory.)
    if args.scale_steps is None:
        args.scale_steps = [f"{args.target_ocpus}:{args.target_memory_gbs}"]

    # Keep the scale target consistent with the last scale step.
    if args.scale_steps:
        last_ocpus, last_memory = args.scale_steps[-1].split(":")
        args.target_ocpus = int(last_ocpus)
        args.target_memory_gbs = int(last_memory)

    # Safety: the current Always Free policy caps the A1 shape at 2 OCPU /
    # 12 GB for new accounts. The author's 4 OCPU / 24 GB came from an older
    # quota (account created Nov 2026, before the change). Above the free
    # cap the instance is pay-as-you-go, so refuse unless the user
    # explicitly accepts charges with --allow-paid-scale-up.
    free_cap_exceeded = (
        args.target_ocpus > FREE_TIER_MAX_OCPUS
        or args.target_memory_gbs > FREE_TIER_MAX_MEMORY_GBS
        or any(
            int(p.split(":")[0]) > FREE_TIER_MAX_OCPUS
            or int(p.split(":")[1]) > FREE_TIER_MAX_MEMORY_GBS
            for p in args.scale_steps
        )
    )
    if free_cap_exceeded and not args.allow_paid_scale_up:
        print(
            "ERROR: target exceeds the current Always Free limit "
            f"({FREE_TIER_MAX_OCPUS} OCPU / {FREE_TIER_MAX_MEMORY_GBS} GB). "
            "Under Oracle's current policy, an A1 instance above that is "
            "pay-as-you-go and WILL be charged. The author's 4 OCPU / 24 GB "
            "came from an older quota (account created Nov 2026). "
            "If you accept the charges, re-run with --allow-paid-scale-up.",
            file=sys.stderr,
        )
        return 2

    signal.signal(signal.SIGINT, handle_stop)
    signal.signal(signal.SIGTERM, handle_stop)

    try:
        return run(args)
    except oci.exceptions.ConfigFileNotFound as e:
        log(f"Fatal: OCI config not found -- {e}")
        log("Create ~/.oci/config (see AGENT_INSTRUCTIONS.md Step 1) and retry.")
        return 2
    except ServiceError as e:
        log(f"Fatal OCI error {e.status} {e.code}: {e.message}")
        return 2
    except RuntimeError as e:
        log(f"Fatal: {e}")
        return 2
    except KeyboardInterrupt:
        log("Interrupted by user.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
