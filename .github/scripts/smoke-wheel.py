import subprocess
import sys
import tempfile
import venv
from pathlib import Path
from zipfile import ZipFile


def main() -> None:
    directory, platform_tag, library = sys.argv[1:]
    (wheel,) = Path(directory).resolve().glob("*.whl")
    expected_tag = f"py3-none-{platform_tag}"
    if not wheel.name.endswith(f"-{expected_tag}.whl"):
        raise ValueError(f"{wheel.name}: expected wheel tag {expected_tag}")

    with ZipFile(wheel) as archive:
        (metadata_path,) = [name for name in archive.namelist() if name.endswith(".dist-info/WHEEL")]
        metadata = archive.read(metadata_path).decode().splitlines()
        if "Root-Is-Purelib: false" not in metadata or f"Tag: {expected_tag}" not in metadata:
            raise ValueError(f"{wheel.name}: wheel metadata does not declare {expected_tag} as a platform wheel")
        libraries = {name for name in archive.namelist() if name.startswith("oteltap/native/") and not name.endswith("/")}
        if libraries != {f"oteltap/native/{library}"}:
            raise ValueError(f"{wheel.name}: unexpected contents in oteltap/native: {libraries}")

    with tempfile.TemporaryDirectory() as directory:
        env = Path(directory) / "venv"
        venv.create(env, with_pip=True)
        bin_dir = env / ("Scripts" if sys.platform == "win32" else "bin")
        python = bin_dir / ("python.exe" if sys.platform == "win32" else "python")
        cli = bin_dir / ("oteltap.exe" if sys.platform == "win32" else "oteltap")
        subprocess.run([python, "-m", "pip", "install", wheel], cwd=directory, check=True)
        subprocess.run([python, "-c", "import oteltap"], cwd=directory, check=True)
        subprocess.run([cli, "--help"], cwd=directory, check=True)


if __name__ == "__main__":
    main()
