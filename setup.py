import platform
from pathlib import Path

from setuptools import Distribution, setup
from setuptools.command.bdist_wheel import bdist_wheel


class BinaryDistribution(Distribution):
    def has_ext_modules(self):
        # The prebuilt ctypes library belongs in platlib, even though setuptools does not compile it.
        return True


class PlatformWheel(bdist_wheel):
    def get_tag(self):
        # ctypes does not require a particular Python interpreter ABI.
        _, _, platform_tag = super().get_tag()
        return "py3", "none", platform_tag

    def run(self):
        library_name = {
            "Windows": "oteltap_core.dll",
            "Darwin": "liboteltap_core.dylib",
            "Linux": "liboteltap_core.so",
        }.get(platform.system())
        native_dir = Path(__file__).parent / "src" / "oteltap" / "native"
        libraries = {path.name for path in native_dir.iterdir() if path.suffix in {".dll", ".dylib", ".so"}}
        if library_name is None or libraries != {library_name}:
            raise RuntimeError(f"Stage only the matching native library ({library_name}) before building a wheel.")
        super().run()


setup(distclass=BinaryDistribution, cmdclass={"bdist_wheel": PlatformWheel})
