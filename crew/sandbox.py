"""Where generated code is RUN: always a throwaway Docker container.

Code written by a model is untrusted. The sandbox container:
- has NO network (network_disabled)
- runs as user nobody (65534), not root
- has a memory, CPU, process and time limit
- receives the files by copy (put_archive), so no host folder is mounted
- can write only to a small /tmp in memory
- is deleted after every run

`LocalSandbox` runs tests on your own machine with no isolation. It exists
only for this project's own unit tests and is refused unless you set
sandbox.mode: local explicitly.
"""
import io
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path


def _tar(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        dirs = {"work"}
        for path in files:
            parts = Path("work", path).parts
            dirs |= {str(Path(*parts[:i])) for i in range(2, len(parts))}
        for d in sorted(dirs):
            info = tarfile.TarInfo(d)
            info.type, info.mode, info.mtime = tarfile.DIRTYPE, 0o755, int(time.time())
            tar.addfile(info)
        for path, content in files.items():
            data = content.encode()
            info = tarfile.TarInfo(f"work/{path}")
            info.size, info.mode, info.mtime = len(data), 0o644, int(time.time())
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class DockerSandbox:
    def __init__(self, image: str, timeout_s: int = 120, memory: str = "512m", cpus: float = 1.0):
        self.image, self.timeout_s, self.memory, self.cpus = image, timeout_s, memory, cpus

    def run(self, files: dict[str, str], cmd: list[str]) -> dict:
        import docker
        client = docker.from_env()
        container = client.containers.create(
            self.image, command=cmd, working_dir="/work", user="65534:65534",
            network_disabled=True, mem_limit=self.memory, nano_cpus=int(self.cpus * 1e9),
            pids_limit=128, environment={"HOME": "/tmp", "PYTHONDONTWRITEBYTECODE": "1"},
            tmpfs={"/tmp": "rw,size=64m,mode=1777"},   # the only writable place
        )
        try:
            container.put_archive("/", _tar(files))
            container.start()
            try:
                exit_code = container.wait(timeout=self.timeout_s)["StatusCode"]
            except Exception:
                container.kill()
                exit_code = 124
            output = container.logs().decode(errors="replace")
        finally:
            container.remove(force=True)
        return {"exit_code": exit_code, "output": output, "where": f"docker:{self.image}"}


class LocalSandbox:
    """NOT isolated. For this repo's own tests only."""
    def __init__(self, timeout_s: int = 120):
        self.timeout_s = timeout_s

    def run(self, files: dict[str, str], cmd: list[str]) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            for path, content in files.items():
                p = Path(tmp, path)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8")
            cmd = [sys.executable if c in ("python", "python3") else c for c in cmd]
            try:
                r = subprocess.run(cmd, cwd=tmp, capture_output=True, text=True, timeout=self.timeout_s)
                return {"exit_code": r.returncode, "output": r.stdout + r.stderr, "where": "local (no isolation)"}
            except subprocess.TimeoutExpired:
                return {"exit_code": 124, "output": "timeout", "where": "local (no isolation)"}


def get_sandbox(cfg: dict):
    import os
    s = cfg.get("sandbox", {})
    mode = os.getenv("CREW_SANDBOX", s.get("mode", "docker"))
    if mode == "local":
        return LocalSandbox(int(s.get("timeout_s", 120)))
    if mode != "docker":
        raise ValueError(f"Unknown sandbox mode {mode!r}")
    image = os.getenv("CREW_SANDBOX_IMAGE", s.get("image", "crew-sandbox:latest"))
    return DockerSandbox(image, int(s.get("timeout_s", 120)), s.get("memory", "512m"), float(s.get("cpus", 1.0)))
