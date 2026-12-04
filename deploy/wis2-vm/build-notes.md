# Local DIANA build

`build-diana.sh` builds this checkout and ten pinned MET Norway dependencies.
It installs into user-owned directories. It does not run `sudo`, install host
packages, edit `/usr` or `/etc`, create a VM, or publish anything externally.

The tested build environment for this deployment is Debian 13 (trixie), GCC 14,
CMake 3.31, Qt 5.15 and an extracted Debian package prefix. The script can also
use an ordinary Debian/Ubuntu development environment with prerequisites
already installed. `--print-apt-packages` prints the prerequisite package names;
it performs no installation.

## Invocation

For a workspace layout with the runtime beside the checkout:

```bash
export DIANA_RUNTIME_ROOT="$(cd .. && pwd)/diana-runtime"
export DIANA_SYSROOT="$DIANA_RUNTIME_ROOT/sysroot"
export DIANA_BUILD_ROOT="$DIANA_RUNTIME_ROOT/build"
export DIANA_DEP_SOURCES="$DIANA_BUILD_ROOT/sources"
export DIANA_DEPS_PREFIX="$DIANA_RUNTIME_ROOT/deps"
export DIANA_PREFIX="$DIANA_RUNTIME_ROOT/install"
export DIANA_ARTIFACT_DIR="$DIANA_RUNTIME_ROOT/results"
export PATH="$DIANA_RUNTIME_ROOT/venv/bin:$PATH"

bash deploy/wis2-vm/build-diana.sh
```

The default parallelism is four compiler jobs. `DIANA_BUILD_JOBS` changes it.
`--deps-only` builds the dependency prefix. `--diana-only` reuses an existing
prefix and builds/tests/installs DIANA. Logs, the application commit and source
working-tree status are written to `DIANA_ARTIFACT_DIR/build-logs`.

The source revision of every dependency is in `dependency-refs.txt` and in the
script. Checkouts with local modifications are rejected rather than replaced.
A completed dependency prefix has a fingerprint containing the pins, script,
compiler, CMake version, OS and install paths.

## Extracted package handling

With `DIANA_SYSROOT`, compilation uses a real compiler sysroot. CMake's implicit
header paths must be detected with that sysroot active; the script uses a fresh
CMake configuration when the toolchain root changes. Adding `/usr/include` as
an early manual include directory can break the C++ math-header wrappers.

The script supplies missing merged-`/usr` aliases **inside the extracted
prefix**, and creates a selective `pkg-config` wrapper. A global
`PKG_CONFIG_SYSROOT_DIR` is unsuitable because it also rewrites the absolute
paths of the newly compiled MET libraries. The wrapper relocates system paths
and preserves workspace paths.

The Debian EMOS CMake metadata contains absolute `/usr` locations. A relocated
copy is generated in the build directory; the package's original files and
libraries are retained. No changes are made to the downloaded library source.

## Enabled components and validation

- DIANA: BUFR observations, MiTIFF, GeoTIFF, HDF5, OpenMP and upstream tests.
- Fimex: NetCDF, ecCodes GRIB, Felt and protobuf. Python bindings and Fortran
  bindings are not needed for this application build.
- The build runs six Fimex tests which do not need the external Fimex test-data
  archive. This is not the complete upstream Fimex test suite.
- DIANA's CTest suite runs with the Qt offscreen platform. Upstream tests which
  depend on optional external test data can report skips. Review the retained
  test logs for the actual result and coverage.

## Running the application

After successful installation:

```bash
source "$DIANA_BUILD_ROOT/diana-env.sh"
export QT_QPA_PLATFORM=offscreen
export QT_QPA_OFFSCREEN_NO_GLX=1
export USE_PAINTGL=1
"$DIANA_BIN" --setup /absolute/path/to/diana.setup
```

The generated environment supplies local library paths, Qt plugins, fonts,
PROJ/UDUNITS/ecCodes/BUFR resources and writable temporary/XDG directories.
It does not change `HOME`. `DIANA_BIN`, `BDIANA_BIN` and `DIANA_SHARE_DIR` point
to the installed program and resource directories. DIANA's filename/resource
suffix is `3.59`, while its full program version is `3.59.3`.

The GUI screenshot option added for this deployment captures real rendered Qt
windows. Separately, `bdiana` exports meteorological products from batch input.
Neither a successful build nor a batch export proves live WIS2 reception; the
receiver and data/rendering stages have their own logs and manifests.
