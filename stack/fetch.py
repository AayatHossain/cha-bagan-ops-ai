"""Download the telemetry stack as plain programs (no Docker), at the versions the organizers pinned.

    python stack/fetch.py            # downloads into stack/bin/, skips what is already there

Each archive is checked against the checksum file its project publishes. nginx.org
publishes only PGP signatures, so nginx is downloaded unverified and the script says so.
"""
import hashlib
import io
import shutil
import sys
import tarfile
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

BIN = Path(__file__).resolve().parent / "bin"
GITHUB = "https://github.com"


@dataclass(frozen=True)
class Program:
    name: str  # the folder under stack/bin/
    url: str
    checksums: str | None  # the project's checksum file; None when it publishes none
    executable: str  # the program, relative to its folder


PROGRAMS = (
    Program("otelcol", f"{GITHUB}/open-telemetry/opentelemetry-collector-releases/releases/download/v0.111.0/otelcol-contrib_0.111.0_windows_amd64.tar.gz",
            f"{GITHUB}/open-telemetry/opentelemetry-collector-releases/releases/download/v0.111.0/opentelemetry-collector-releases_otelcol-contrib_checksums.txt",
            "otelcol-contrib.exe"),
    Program("prometheus", f"{GITHUB}/prometheus/prometheus/releases/download/v2.54.1/prometheus-2.54.1.windows-amd64.zip",
            f"{GITHUB}/prometheus/prometheus/releases/download/v2.54.1/sha256sums.txt",
            "prometheus-2.54.1.windows-amd64/prometheus.exe"),
    Program("loki", f"{GITHUB}/grafana/loki/releases/download/v3.2.0/loki-windows-amd64.exe.zip",
            f"{GITHUB}/grafana/loki/releases/download/v3.2.0/SHA256SUMS", "loki-windows-amd64.exe"),
    Program("tempo", f"{GITHUB}/grafana/tempo/releases/download/v2.6.0/tempo_2.6.0_windows_amd64.tar.gz",
            f"{GITHUB}/grafana/tempo/releases/download/v2.6.0/SHA256SUMS", "tempo.exe"),
    Program("nginx", "https://nginx.org/download/nginx-1.27.2.zip", None, "nginx-1.27.2/nginx.exe"),
)


def fetch(program: Program) -> None:
    folder = BIN / program.name
    if (folder / program.executable).exists():
        print(f"{program.name}: already in {folder}")
        return
    print(f"{program.name}: downloading {program.url}")
    archive = _download(program.url)
    _check(program, archive)
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    _unpack(program.url, archive, folder)
    if not (folder / program.executable).exists():
        sys.exit(f"{program.name}: {program.executable} is not in the archive")
    print(f"{program.name}: ready at {folder / program.executable}")


def _download(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "cha-bagan-ops-stack-fetch"})
    with urllib.request.urlopen(request, timeout=600) as response:
        return response.read()


def _check(program: Program, archive: bytes) -> None:
    if program.checksums is None:
        print(f"{program.name}: NOT VERIFIED (the project publishes no checksum file)")
        return
    listed = _download(program.checksums).decode("utf-8")
    wanted = program.url.rsplit("/", 1)[1]
    expected = next((line.split()[0] for line in listed.splitlines() if line.strip().endswith(wanted)), None)
    actual = hashlib.sha256(archive).hexdigest()
    if expected != actual:
        sys.exit(f"{program.name}: checksum mismatch (expected {expected}, got {actual}); nothing was unpacked")
    print(f"{program.name}: sha256 verified")


def _unpack(url: str, archive: bytes, folder: Path) -> None:
    if url.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(archive)) as unpacked:
            unpacked.extractall(folder)
    else:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as unpacked:
            unpacked.extractall(folder, filter="data")


if __name__ == "__main__":
    for item in PROGRAMS:
        fetch(item)
