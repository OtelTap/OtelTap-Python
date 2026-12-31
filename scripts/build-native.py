"""Build and stage the pinned oteltap-core release from crates.io."""

import argparse
import hashlib
import io
import shutil
import subprocess
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

CRATE = "oteltap-core"
VERSION = "2.0.0"
SHA256 = "2f2b6fcf5dc1611fcbeb059d2c8c794246aa5c3b2dc83204cdaccca6a8bb5219"
ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", help="Rust target triple (defaults to the host)")
    args = parser.parse_args()
    target = args.target
    if target is None:
        rustc = subprocess.check_output(["rustc", "-vV"], text=True)
        target = next(line.removeprefix("host: ") for line in rustc.splitlines() if line.startswith("host: "))

    if "-windows-" in target:
        library = "oteltap_core.dll"
    elif target.endswith("-apple-darwin"):
        library = "liboteltap_core.dylib"
    elif "-linux-" in target:
        library = "liboteltap_core.so"
    else:
        parser.error(f"Unsupported Rust target: {target}")

    package = f"{CRATE}-{VERSION}"
    url = f"https://static.crates.io/crates/{CRATE}/{package}.crate"
    with urlopen(url, timeout=60) as response:
        archive = response.read()
    if hashlib.sha256(archive).hexdigest() != SHA256:
        raise RuntimeError(f"Checksum mismatch for {url}")

    output = ROOT / "build" / "native"
    with TemporaryDirectory() as directory, tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as crate:
        members = crate.getmembers()
        for member in members:
            parts = Path(member.name).parts
            if (
                not (member.isfile() or member.isdir())
                or Path(member.name).is_absolute()
                or not parts
                or parts[0] != package
                or ".." in parts
            ):
                raise RuntimeError(f"Unexpected entry in {url}: {member.name}")
        # The extraction filter is unavailable on older 3.10/3.11 patch releases; members are validated above.
        if hasattr(tarfile, "data_filter"):
            crate.extractall(directory, members=members, filter="data")
        else:
            crate.extractall(directory, members=members)
        subprocess.run(
            [
                "cargo", "build", "--locked", "--release", "--lib",
                "--manifest-path", str(Path(directory) / package / "Cargo.toml"),
                "--target", target, "--target-dir", str(output),
            ],
            check=True,
        )

    destination = ROOT / "src" / "oteltap" / "native" / library
    shutil.copy2(output / target / "release" / library, destination)
    print(f"Staged {package}: {destination}")


if __name__ == "__main__":
    main()
