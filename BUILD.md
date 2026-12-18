# Build Garage

## Build profiles

Garage keeps one code branch. Compatibility differences are handled by build profiles.

- `macos-modern`: GitHub Actions macOS Intel runner with Python 3.12 and current build dependencies.
- `macos-legacy`: local or self-hosted build on an older Intel Mac with Python 3.11, `MACOSX_DEPLOYMENT_TARGET=11.0`, and pinned legacy build dependencies.
- `linux`: Ubuntu build for AppImage and tar.gz.
- `windows`: Windows build for portable zip.

## Before building

Run the test suite (it uses temporary data only):

```bash
python3 -m unittest discover -s tests -t .
```

Over SSH on a Mac, add `GARAGE_TESTS_NO_GUI=1` to skip the window test.

The legacy build needs Apple's Command Line Tools (`lipo`, `install_name_tool` are called by PyInstaller).

The code must stay compatible with Python 3.8 syntax (possible High Sierra build); a test checks it.

## Standard release

The standard release is produced by the GitHub Actions workflow when a version tag is pushed:

```bash
git tag vX.Y.Z
git push origin vX.Y.Z
```

The workflow builds the modern macOS, Linux, and Windows artifacts, then publishes a single GitHub Release with the final artifacts and their checksum files attached directly.

High Sierra builds are not part of the standard release workflow.

## macOS compatibility

The modern profile (`requirements-build.txt`, numpy 2.4) requires macOS 14 Sonoma or newer: the numpy wheels declare a minimum of macOS 14.

The legacy macOS profile targets Big Sur or newer with `MACOSX_DEPLOYMENT_TARGET=11.0`.

Catalina (`10.15`) is built on a Catalina Mac with python.org Python 3.12 and the legacy requirements (tested with 5.2.0):

```bash
MACOSX_DEPLOYMENT_TARGET=10.15 ./build-macos.sh -v 5.2.0 --flavor catalina
```

The Pillow 10.2 `libXau` dylib declares macOS 12 but loads fine on Catalina and Big Sur.

On recent macOS, `hdiutil` may fail right after the build with "No space left on device"; `build-macos.sh` then retries with an explicit image size.

For maximum compatibility with an older macOS release, build on the oldest macOS version you want to support.

GitHub-hosted `macos-13` runners are not reliable enough for the legacy profile. Use GitHub Actions for the current release artifacts, and build legacy macOS manually on a controlled machine:

```bash
python3 -m pip install -r requirements-build-macos-legacy.txt
MACOSX_DEPLOYMENT_TARGET=11.0 ./build-macos.sh -v 5.2.0 --flavor legacy
```

High Sierra compatibility must be built and published separately from the standard macOS/Linux/Windows release, with a clearly distinct artifact name such as `high-sierra` or `legacy`.
