#!/usr/bin/env python3
"""Git credential helper for per-repository GitHub HTTPS sign-ins."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def transform(action, name, data):
    return subprocess.run(
        ["/usr/bin/systemd-creds", action, "--user", "--no-ask-password",
         "--name=" + name, "-", "-"],
        input=data, capture_output=True, check=True, timeout=15,
    ).stdout


def main(action):
    fields = {}
    for line in sys.stdin.buffer:
        if line == b"\n":
            break
        key, _, value = line.rstrip(b"\n").partition(b"=")
        fields[key] = value
    if fields.get(b"protocol") != b"https" or fields.get(b"host") != b"github.com":
        return
    path = fields.get(b"path")
    if not path:
        return
    name = "gitsynch-" + hashlib.sha256(path).hexdigest()
    directory = Path.home() / ".local/share/gitsynch/credentials"
    dest = directory / name
    if action == "erase":
        dest.unlink(missing_ok=True)
    elif action == "get" and dest.is_file():
        data = transform("decrypt", name, dest.read_bytes())
        username, password = data.split(b"\n")
        if fields.get(b"username", username) == username:
            sys.stdout.buffer.write(b"username=" + username + b"\npassword=" + password + b"\n\n")
    elif action == "store" and fields.get(b"username") and fields.get(b"password"):
        data = fields[b"username"] + b"\n" + fields[b"password"]
        if dest.is_file():
            try:
                if transform("decrypt", name, dest.read_bytes()) == data:
                    return
            except subprocess.CalledProcessError:
                pass
        encrypted = transform("encrypt", name, data)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as tmp:
            tmp.write(encrypted)
        os.replace(tmp.name, dest)


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except (OSError, ValueError, subprocess.SubprocessError):
        print("GitSynch could not " + sys.argv[1] + " the encrypted GitHub login. "
              "Check systemd-creds --user support and file permissions.", file=sys.stderr)
        sys.exit(1)
