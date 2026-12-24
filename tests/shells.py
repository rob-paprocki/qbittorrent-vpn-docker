"""Which shells the notification tests can use on this machine."""
import functools
import os
import shutil
import subprocess
import tempfile


@functools.cache
def no_busybox():
    """Why the tests cannot run the scripts with busybox sh here, or "".

    Some builds (Ubuntu's busybox-static) run their own wget and sleep,
    whatever is first on PATH. The images the scripts are for do not:
    tests/notify-in-images.sh covers those."""
    if not shutil.which("busybox"):
        return "busybox is not installed"
    with tempfile.TemporaryDirectory() as tmp:
        for name in ("wget", "sleep"):
            with open(os.path.join(tmp, name), "w", encoding="ascii") as fh:
                fh.write(f"#!/bin/sh\necho from-path-{name}\n")
            os.chmod(os.path.join(tmp, name), 0o755)
        proc = subprocess.run([shutil.which("busybox"), "sh", "-c", "wget; sleep 0"], env={"PATH": tmp},
                              capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
    if proc.stdout.split() != ["from-path-wget", "from-path-sleep"]:
        return "this busybox sh runs its own wget and sleep, not the ones on PATH"
    return ""
