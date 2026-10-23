"""Create two dedicated VirtualBox guests; never modify existing virtual machines.

Run on the Windows host with Python 3.12 and pycdlib installed. Secrets and VM
disks stay in the ignored data/runners directory, never tracked by Git.
"""

import argparse
import csv
import hashlib
import io
import json
import os
import re
import shutil
import socket
import subprocess
import time
import urllib.request
import uuid
from pathlib import Path

import pycdlib

IMAGE_ROOT = "https://cloud-images.ubuntu.com/releases/noble/release/"
IMAGE_NAME = "ubuntu-24.04-server-cloudimg-amd64.vmdk"
SPECS = (("ci", 4, 8192, 61440, 22441), ("deploy", 1, 2048, 16384, 22442))


def run(*args):
    return subprocess.run(args, check=True, text=True, capture_output=True).stdout.strip()


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def download_image(directory):
    with urllib.request.urlopen(IMAGE_ROOT + "SHA256SUMS", timeout=30) as response:
        checksums = response.read().decode()
    expected = next(
        line.split()[0]
        for line in checksums.splitlines()
        if line.split()[-1].lstrip("*") == IMAGE_NAME
    )
    path = directory / IMAGE_NAME
    if not path.exists() or digest(path) != expected:
        temporary = path.with_suffix(".download")
        print("Downloading verified Ubuntu 24.04 cloud image...", flush=True)
        with urllib.request.urlopen(IMAGE_ROOT + IMAGE_NAME, timeout=60) as response:
            with temporary.open("wb") as output:
                shutil.copyfileobj(response, output, length=1024 * 1024)
        if digest(temporary) != expected:
            raise RuntimeError("Ubuntu image checksum mismatch; no VM created")
        temporary.replace(path)
    (directory / "ubuntu-image.json").write_text(
        json.dumps({"url": IMAGE_ROOT + IMAGE_NAME, "sha256": expected}, indent=2),
        encoding="utf-8",
    )
    return path


def create_key(directory):
    key = directory / "bootstrap-ed25519"
    if not key.exists():
        run(
            "ssh-keygen",
            "-q",
            "-t",
            "ed25519",
            "-N",
            "",
            "-C",
            "vendora-vm-bootstrap",
            "-f",
            str(key),
        )
    if os.name == "nt":
        identity = next(csv.reader([run("whoami", "/user", "/fo", "csv", "/nh")]))[1]
        run("icacls", str(key), "/inheritance:r", "/grant:r", f"*{identity}:(F)")
    else:
        key.chmod(0o600)
    return key.with_suffix(".pub").read_text(encoding="utf-8").strip()


def seed_iso(directory, name, public_key):
    config = {
        "hostname": name,
        "manage_etc_hosts": True,
        "ssh_pwauth": False,
        "disable_root": True,
        "users": [
            {
                "name": "bootstrap",
                "groups": ["adm", "sudo"],
                "sudo": ["ALL=(ALL) NOPASSWD:ALL"],
                "shell": "/bin/bash",
                "lock_passwd": True,
                "ssh_authorized_keys": [public_key],
            }
        ],
        "package_update": False,
        "runcmd": [
            [
                "sh",
                "-c",
                "{ printf 'VENDORA_SSH_HOST_KEY '; "
                "cat /etc/ssh/ssh_host_ed25519_key.pub; } > /dev/ttyS0",
            ]
        ],
    }
    files = {
        "user-data": "#cloud-config\n" + json.dumps(config),
        "meta-data": json.dumps({"instance-id": str(uuid.uuid4()), "local-hostname": name}),
        "network-config": json.dumps(
            {"version": 2, "ethernets": {"default": {"match": {"name": "en*"}, "dhcp4": True}}}
        ),
    }
    iso = pycdlib.PyCdlib()
    iso.new(vol_ident="cidata", rock_ridge="1.09", joliet=3)
    for index, (filename, content) in enumerate(files.items()):
        data = content.encode()
        iso.add_fp(
            io.BytesIO(data),
            len(data),
            iso_path=f"/FILE{index}.;1",
            rr_name=filename,
            joliet_path="/" + filename,
        )
    path = directory / "cidata.iso"
    iso.write(str(path))
    iso.close()
    return path


def pin_host_keys(directory, state):
    deadline = time.monotonic() + 300
    while True:
        hosts = []
        for machine in state:
            serial = directory / machine["name"] / "serial.log"
            log = serial.read_text(errors="replace") if serial.exists() else ""
            keys = re.findall(r"VENDORA_SSH_HOST_KEY (ssh-ed25519 [A-Za-z0-9+/=]+)", log)
            if keys:
                hosts.append(f"[127.0.0.1]:{machine['ssh_port']} {keys[-1]}")
        if len(hosts) == len(state):
            (directory / "known_hosts").write_text("\n".join(hosts) + "\n", encoding="utf-8")
            print("Pinned guest SSH keys from the local VM serial consoles.", flush=True)
            return
        if time.monotonic() >= deadline:
            raise RuntimeError("Guest SSH bootstrap timed out; inspect each VM serial.log")
        time.sleep(2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=Path("data/runners"))
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--vbox", default="C:/Program Files/Oracle/VirtualBox/VBoxManage.exe")
    options = parser.parse_args()
    directory = options.directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    if options.status:
        state = json.loads((directory / "machines.json").read_text())
        pin_host_keys(directory, state)
        for machine in state:
            info = run(options.vbox, "showvminfo", machine["uuid"], "--machinereadable")
            status = re.search(r'^VMState="([^"]+)"', info, re.MULTILINE).group(1)
            print(json.dumps({"name": machine["name"], "state": status}))
        return
    if shutil.disk_usage(directory).free < 85 * 1024**3:
        raise RuntimeError("At least 85 GiB free disk required for the two guests and caches")
    existing = run(options.vbox, "list", "vms")
    for role, *_ in SPECS:
        if f'"vendora-{role}-01"' in existing:
            raise RuntimeError("Vendora VM already exists; refusing to overwrite or reconfigure it")
    for *_, port in SPECS:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", port))
    public_key = create_key(directory)
    image = download_image(directory)
    state = []
    for role, cpus, memory, disk_mb, port in SPECS:
        name = f"vendora-{role}-01"
        guest = directory / name
        guest.mkdir(exist_ok=False)
        iso = seed_iso(guest, name, public_key)
        disk = guest / "system.vdi"
        run(options.vbox, "clonemedium", "disk", str(image), str(disk), "--format", "VDI")
        run(options.vbox, "modifymedium", "disk", str(disk), "--resize", str(disk_mb))
        created = run(
            options.vbox,
            "createvm",
            "--name",
            name,
            "--ostype",
            "Ubuntu_64",
            "--basefolder",
            str(guest),
            "--register",
        )
        vm_uuid = re.search(r"UUID:\s*([a-f0-9-]+)", created).group(1)
        state.append({"name": name, "uuid": vm_uuid, "role": role, "ssh_port": port})
        (directory / "machines.json").write_text(json.dumps(state, indent=2), encoding="utf-8")
        run(
            options.vbox,
            "modifyvm",
            vm_uuid,
            "--cpus",
            str(cpus),
            "--memory",
            str(memory),
            "--firmware",
            "efi",
            "--ioapic",
            "on",
            "--boot1",
            "disk",
            "--boot2",
            "none",
            "--graphicscontroller",
            "vmsvga",
            "--vram",
            "16",
            "--accelerate-3d",
            "off",
            "--clipboard-mode",
            "disabled",
            "--drag-and-drop",
            "disabled",
            "--audio-enabled",
            "off",
            "--usb-ohci",
            "off",
            "--usb-ehci",
            "off",
            "--usb-xhci",
            "off",
            "--nic1",
            "nat",
            "--cableconnected1",
            "on",
            "--natdnsproxy1",
            "on",
            "--natdnshostresolver1",
            "on",
            "--natpf1",
            f"bootstrap,tcp,127.0.0.1,{port},,22",
            "--uart1",
            "0x3F8",
            "4",
            "--uartmode1",
            "file",
            str(guest / "serial.log"),
        )
        run(
            options.vbox,
            "storagectl",
            vm_uuid,
            "--name",
            "SATA",
            "--add",
            "sata",
            "--controller",
            "IntelAhci",
        )
        for number, kind, medium in ((0, "hdd", disk), (1, "dvddrive", iso)):
            run(
                options.vbox,
                "storageattach",
                vm_uuid,
                "--storagectl",
                "SATA",
                "--port",
                str(number),
                "--device",
                "0",
                "--type",
                kind,
                "--medium",
                str(medium),
            )
        run(options.vbox, "startvm", vm_uuid, "--type", "headless")
        print(f"Started {name}: {cpus} CPU, {memory} MiB; SSH 127.0.0.1:{port}", flush=True)
    pin_host_keys(directory, state)


if __name__ == "__main__":
    main()
