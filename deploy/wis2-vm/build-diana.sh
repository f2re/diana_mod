#!/usr/bin/env bash
# Build this checkout and pinned MET Norway libraries into user-owned prefixes.
# Does not install system packages, use sudo, or change the host configuration.
set -Eeuo pipefail

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
source_dir=$(cd -- "$script_dir/../.." && pwd)
build_root=${DIANA_BUILD_ROOT:-"$source_dir/.diana-build"}
deps_sources=${DIANA_DEP_SOURCES:-"$build_root/sources"}
deps_prefix=${DIANA_DEPS_PREFIX:-"$build_root/deps"}
install_prefix=${DIANA_PREFIX:-"$build_root/install"}
artifact_dir=${DIANA_ARTIFACT_DIR:-"$source_dir/artifacts"}
jobs=${DIANA_BUILD_JOBS:-4}
sysroot=${DIANA_SYSROOT:-}
mode=all

usage() {
  cat <<'USAGE'
Usage: bash deploy/wis2-vm/build-diana.sh [OPTION]
  --check-tools          Check build tools and print configuration; no writes.
  --print-apt-packages   Print Debian/Ubuntu prerequisites; do not install.
  --deps-only           Build/install the pinned dependencies only.
  --diana-only          Build/test/install this checkout using existing deps.
  --help                Show this help.

Defaults are local to this checkout. Optional absolute path overrides:
  DIANA_BUILD_ROOT, DIANA_DEP_SOURCES, DIANA_DEPS_PREFIX, DIANA_PREFIX,
  DIANA_ARTIFACT_DIR; DIANA_BUILD_JOBS defaults to 4.
  DIANA_SYSROOT may point to Debian packages extracted in a writable directory.
An existing CMAKE_PREFIX_PATH / PKG_CONFIG_PATH / LD_LIBRARY_PATH is preserved,
so provisioned dependency prefixes can be used without root privileges.
Network access to public GitHub is needed only for missing dependency checkouts.
USAGE
}

apt_packages() {
  cat <<'PACKAGES'
build-essential
gfortran
cmake
ninja-build
pkg-config
git
ca-certificates
curl
qtbase5-dev
libqt5opengl5-dev
libqt5svg5-dev
libqt5xmlpatterns5-dev
qtbase5-dev-tools
qttools5-dev
qttools5-dev-tools
libboost-dev
libboost-date-time-dev
libboost-system-dev
libcurl4-openssl-dev
libxml2-dev
libnetcdf-dev
netcdf-bin
libhowardhinnant-date-dev
libudunits2-dev
libproj-dev
libshp-dev
libyaml-cpp-dev
libpng-dev
libtiff-dev
libgeotiff-dev
libhdf5-dev
libeccodes-dev
libeccodes-tools
libemos-dev
libemos-bin
libopenjp2-7-dev
libprotobuf-dev
protobuf-compiler
libgtest-dev
libgmock-dev
libftgl-dev
libgl1-mesa-dev
libglu1-mesa-dev
libegl1-mesa-dev
libgl1-mesa-dri
libglx-mesa0
gdal-bin
poppler-utils
xvfb
xauth
x11-utils
openbox
xdotool
imagemagick
mesa-utils
fonts-dejavu-core
fonts-freefont-ttf
python3
python3-venv
python3-pip
python3-numpy
python3-scipy
python3-netcdf4
python3-eccodes
python3-h5py
python3-pyproj
python3-requests
python3-paho-mqtt
python3-pil
PACKAGES
}

if (( $# > 1 )); then usage >&2; exit 2; fi
case ${1:-} in
  --help|-h) usage; exit 0 ;;
  --print-apt-packages) apt_packages; exit 0 ;;
  --check-tools) mode=check ;;
  --deps-only) mode=deps ;;
  --diana-only) mode=diana ;;
  '') ;;
  *) usage >&2; exit 2 ;;
esac

[[ $jobs =~ ^[1-9][0-9]*$ ]] || { printf '%s\n' 'DIANA_BUILD_JOBS must be a positive integer.' >&2; exit 2; }
for task_path in "$build_root" "$deps_sources" "$deps_prefix" "$install_prefix" "$artifact_dir"; do
  [[ $task_path == /* ]] || { printf 'Use an absolute path: %s\n' "$task_path" >&2; exit 2; }
done
if [[ -n $sysroot ]]; then
  [[ $sysroot == /* && -d $sysroot/usr ]] || { printf 'Invalid DIANA_SYSROOT: %s\n' "$sysroot" >&2; exit 2; }
  export DIANA_SYSROOT="$sysroot"
  multiarch=$(gcc -dumpmachine)
  export PATH="$PATH:$sysroot/usr/bin:$sysroot/bin:$sysroot/usr/lib/qt5/bin"
  export LD_LIBRARY_PATH="$sysroot/usr/lib/$multiarch:$sysroot/usr/lib:$sysroot/lib/$multiarch${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
  export CMAKE_PREFIX_PATH="$sysroot/usr${CMAKE_PREFIX_PATH:+:$CMAKE_PREFIX_PATH}"
  export PKG_CONFIG_PATH="$sysroot/usr/lib/$multiarch/pkgconfig:$sysroot/usr/lib/pkgconfig:$sysroot/usr/share/pkgconfig${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}"
  # A global PKG_CONFIG_SYSROOT_DIR also prefixes newly built /workspace libs.
  # The wrapper below only relocates genuine /usr and /lib system paths.
  unset PKG_CONFIG_SYSROOT_DIR
fi

missing=0
for build_tool in cmake ninja git pkg-config c++ cc; do
  if ! command -v "$build_tool" >/dev/null 2>&1; then
    printf 'Missing build tool: %s\n' "$build_tool" >&2
    missing=1
  fi
done
printf 'Source: %s\nDependencies: %s\nInstall: %s\nParallel jobs: %s\n' \
  "$source_dir" "$deps_prefix" "$install_prefix" "$jobs"
if (( missing )); then
  printf '%s\n' 'Provision prerequisite packages or a dependency prefix first. Use --print-apt-packages to inspect the package list.' >&2
  exit 3
fi
if [[ $mode == check ]]; then
  cmake --version
  pkg-config --modversion Qt5Core 2>/dev/null || true
  exit 0
fi

mkdir -p -- "$build_root" "$deps_sources" "$deps_prefix" "$install_prefix" "$artifact_dir/build-logs"
exec > >(tee -a "$artifact_dir/build-logs/build-diana.log") 2>&1
trap 'rc=$?; printf "Build failed at line %s (exit %s).\n" "$LINENO" "$rc" >&2; exit "$rc"' ERR

export PATH="$deps_prefix/bin:$install_prefix/bin:$PATH"
export CMAKE_PREFIX_PATH="$deps_prefix${CMAKE_PREFIX_PATH:+:$CMAKE_PREFIX_PATH}"
export PKG_CONFIG_PATH="$deps_prefix/lib/pkgconfig:$deps_prefix/share/pkgconfig${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}"
export LD_LIBRARY_PATH="$install_prefix/lib:$deps_prefix/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export FIMEX_IO_PLUGINS_PATH="$deps_prefix/lib${FIMEX_IO_PLUGINS_PATH:+:$FIMEX_IO_PLUGINS_PATH}"

sysroot_cmake=()
if [[ -n $sysroot ]]; then
  # Debian's merged-/usr aliases are normally provided by the base image,
  # rather than by the library deb files. Supply them only inside this prefix.
  for merged_dir in lib lib64 bin sbin; do
    if [[ ! -e $sysroot/$merged_dir && ! -L $sysroot/$merged_dir && -d $sysroot/usr/$merged_dir ]]; then
      ln -s "usr/$merged_dir" "$sysroot/$merged_dir"
    fi
  done
  export DIANA_NATIVE_PKG_CONFIG
  DIANA_NATIVE_PKG_CONFIG=$(command -v pkg-config)
  pkg_config_wrapper="$build_root/pkg-config-sysroot"
  cat > "$pkg_config_wrapper" <<'PY'
#!/usr/bin/env python3
import os
import re
import subprocess
import sys

env = os.environ.copy()
env.pop("PKG_CONFIG_SYSROOT_DIR", None)
result = subprocess.run(
    [env["DIANA_NATIVE_PKG_CONFIG"], *sys.argv[1:]], env=env,
    stdout=subprocess.PIPE, text=True,
)
# Match standalone paths and -I/-L arguments, including comma-delimited
# linker arguments. Leave /workspace/... and already relocated paths intact.
pattern = r"(?<![A-Za-z0-9_./-])(?P<flag>-I|-L)?(?P<path>/(?:usr|lib|lib64|etc))(?=/|\s|$)"
text = re.sub(pattern, lambda m: (m.group("flag") or "") + env["DIANA_SYSROOT"] + m.group("path"), result.stdout)
sys.stdout.write(text)
sys.exit(result.returncode)
PY
  chmod +x "$pkg_config_wrapper"
  export PKG_CONFIG="$pkg_config_wrapper"
  sysroot_cmake=(
    -DPKG_CONFIG_EXECUTABLE="$pkg_config_wrapper"
    -DCMAKE_SYSROOT="$sysroot"
    -DCMAKE_FIND_ROOT_PATH="$sysroot"
    -DCMAKE_FIND_ROOT_PATH_MODE_PROGRAM=NEVER
    -DCMAKE_FIND_ROOT_PATH_MODE_PACKAGE=BOTH
    -DCMAKE_FIND_ROOT_PATH_MODE_LIBRARY=BOTH
    -DCMAKE_FIND_ROOT_PATH_MODE_INCLUDE=BOTH
    -DCMAKE_INCLUDE_PATH="$sysroot/usr/include;$sysroot/usr/include/$multiarch"
    -DCMAKE_LIBRARY_PATH="$sysroot/usr/lib/$multiarch;$sysroot/usr/lib"
    # Use a real compiler sysroot, preserving the C++ math-header search order.
    # Adding its /usr/include before the C++ standard headers breaks std::isnan.
    -DCMAKE_CXX_FLAGS="${CXXFLAGS:-}"
    -DCMAKE_C_FLAGS="${CFLAGS:-}"
  )
  # Debian's EMOS CMake export embeds /usr paths; its .pc file also embeds a
  # packaging build directory. Relocate a copy of the CMake metadata, keeping
  # the extracted package and its libraries unchanged.
  emos_config_source="$sysroot/usr/lib/$multiarch/cmake/libemos"
  if [[ -d $emos_config_source ]]; then
    emos_config_dir="$build_root/cmake/libemos"
    python3 - "$emos_config_source" "$emos_config_dir" "$sysroot" <<'PY'
from pathlib import Path
import re
import sys
source, target, root = map(Path, sys.argv[1:])
target.mkdir(parents=True, exist_ok=True)
for path in source.iterdir():
    if path.is_file():
        text = path.read_text()
        text = re.sub(r'(?<![A-Za-z0-9_./-])/usr(?=/|\s|"|\)|$)', str(root / 'usr'), text)
        text = text.replace('${LIBEMOS_CMAKE_DIR}/../../../include', str(root / 'usr/include'))
        (target / path.name).write_text(text)
PY
    sysroot_cmake+=(-Dlibemos_DIR="$emos_config_dir")
  fi
  export LIBRARY_PATH="$sysroot/usr/lib/$multiarch:$sysroot/usr/lib${LIBRARY_PATH:+:$LIBRARY_PATH}"
  export QT_PLUGIN_PATH="$sysroot/usr/lib/$multiarch/qt5/plugins"
  export QT_QPA_PLATFORM_PLUGIN_PATH="$QT_PLUGIN_PATH/platforms"
  export QT_QPA_FONTDIR="$sysroot/usr/share/fonts/truetype/dejavu"
  export PROJ_DATA="$sysroot/usr/share/proj"
  export ECCODES_DEFINITION_PATH="$sysroot/usr/share/eccodes/definitions"
  export ECCODES_SAMPLES_PATH="$sysroot/usr/share/eccodes/samples"
  export UDUNITS2_XML_PATH="$sysroot/usr/share/xml/udunits/udunits2.xml"
  export BUFR_TABLES="$sysroot/usr/share/emos/bufrtables/"
  export TMPDIR="$build_root/tmp"
  export XDG_RUNTIME_DIR="$build_root/xdg-runtime"
  export XDG_CONFIG_HOME="$build_root/xdg-config"
  export XDG_CACHE_HOME="$build_root/xdg-cache"
  export XDG_DATA_HOME="$build_root/xdg-data"
  mkdir -p -- "$TMPDIR" "$XDG_RUNTIME_DIR" "$XDG_CONFIG_HOME" "$XDG_CACHE_HOME" "$XDG_DATA_HOME"
  chmod 700 "$XDG_RUNTIME_DIR"
  export FONTCONFIG_FILE="$build_root/fonts.conf"
  python3 - "$FONTCONFIG_FILE" "$sysroot/usr/share/fonts" "$XDG_CACHE_HOME/fontconfig" <<'PY'
from pathlib import Path
from xml.etree.ElementTree import Element, SubElement, ElementTree
import sys
config, fonts, cache = sys.argv[1:]
Path(cache).mkdir(parents=True, exist_ok=True)
root = Element('fontconfig')
SubElement(root, 'dir').text = fonts
SubElement(root, 'cachedir').text = cache
ElementTree(root).write(config, encoding='utf-8', xml_declaration=True)
PY
fi

# Immutable source revisions retrieved from the official metno repositories.
# The cache marker includes this script, compiler and OS fingerprint, not a
# mutable branch name. Sources remain available for inspection after a build.
dependency_manifest=$(cat <<'REFS'
mi-cpptest 33088812718937ad530586293e3ed5c8f7483106
mi-programoptions a564ea7b913a4e331cc4221ddc9d2ecf93d57c84
mi-fieldcalc de704f756770d8ed82dddb243775cc89e1b577d4
metlibs-milogger f598bfcd7e85e6c65dcacc9e2d0e5de961809e49
metlibs-puctools 4c9c33241e1ec50c01449e4633d2a446f71056ca
metlibs-putools 69b4a24ff9eb848f909a3e4784eab4cbeab2a463
metlibs-pudatatypes fbb67d098f92bad5f8f39fefdff7c10a481f47fe
metlibs-qutilities 976cc3bf2644799bb175ff9d28fe3d9f2c96b5d9
metlibs-coserver 454009de7b22caf10b1cf4e0849e236c657c9659
fimex c75596d2c87512a0a317f6fa0604d7793174558d
REFS
)
printf '%s\n' "$dependency_manifest" > "$artifact_dir/build-logs/dependency-refs.txt"
git -C "$source_dir" rev-parse HEAD > "$artifact_dir/build-logs/diana-commit.txt"
git -C "$source_dir" status --porcelain > "$artifact_dir/build-logs/diana-working-tree.txt"
dependency_fingerprint=$(
  {
    printf '%s\n' "$dependency_manifest" "$deps_prefix" "$sysroot"
    sha256sum "$script_dir/build-diana.sh"
    c++ --version
    cmake --version
    cat /etc/os-release
  } | sha256sum | cut -d ' ' -f 1
)

common_cmake=(
  -G Ninja
  -DCMAKE_BUILD_TYPE=Release
  -DCMAKE_INSTALL_LIBDIR=lib
  -DCMAKE_INSTALL_PREFIX="$deps_prefix"
  -DCMAKE_INSTALL_RPATH="$deps_prefix/lib"
  -DCMAKE_INSTALL_RPATH_USE_LINK_PATH=ON
  # Old metlibs select RelWithDebInfo internally. Avoid large debug objects.
  -DCMAKE_CXX_FLAGS_RELWITHDEBINFO='-O2 -g0 -DNDEBUG'
  -DCMAKE_C_FLAGS_RELWITHDEBINFO='-O2 -g0 -DNDEBUG'
  "${sysroot_cmake[@]}"
)

checkout_dependency() {
  local package=$1 ref=$2 checkout="$deps_sources/$1"
  if [[ ! -e $checkout/.git ]]; then
    if [[ -d $checkout ]] && [[ -n $(find "$checkout" -mindepth 1 -maxdepth 1 -print -quit) ]]; then
      printf 'Existing source directory has no git metadata: %s\n' "$checkout" >&2
      return 1
    fi
    git init -q "$checkout"
    git -C "$checkout" remote add origin "https://github.com/metno/$package.git"
  fi
  if ! git -C "$checkout" cat-file -e "$ref^{commit}" 2>/dev/null; then
    git -C "$checkout" fetch --depth=1 origin "$ref"
  fi
  if [[ -n $(git -C "$checkout" status --porcelain) ]]; then
    printf 'Refusing to replace modified dependency checkout: %s\n' "$checkout" >&2
    return 1
  fi
  git -C "$checkout" checkout --detach "$ref"
  [[ $(git -C "$checkout" rev-parse HEAD) == "$ref" ]]
}

build_dependency() {
  local package=$1 ref=$2
  shift 2
  checkout_dependency "$package" "$ref"
  local dependency_build="$build_root/dependency-builds/$package"
  local fresh=()
  if [[ ! -f $dependency_build/.diana-toolchain ]] || \
      [[ $(cat "$dependency_build/.diana-toolchain") != "${sysroot:-native}" ]]; then
    # Re-detect implicit compiler include directories when switching sysroots;
    # cached host include paths put /usr/include before C++ wrapper headers.
    fresh=(--fresh)
  fi
  cmake "${fresh[@]}" -S "$deps_sources/$package" -B "$dependency_build" \
    "${common_cmake[@]}" "$@" \
    2>&1 | tee "$artifact_dir/build-logs/$package-configure.log"
  printf '%s\n' "${sysroot:-native}" > "$dependency_build/.diana-toolchain"
  cmake --build "$build_root/dependency-builds/$package" --parallel "$jobs" \
    2>&1 | tee "$artifact_dir/build-logs/$package-build.log"
  cmake --install "$build_root/dependency-builds/$package"
}

if [[ $mode != diana ]]; then
  if [[ -f $deps_prefix/.diana-dependencies-complete ]] && \
      [[ $(cat "$deps_prefix/.diana-dependencies-complete") == "$dependency_fingerprint" ]]; then
    printf '%s\n' 'Reusing the matching completed dependency prefix.'
  else
    while read -r package ref; do
      case $package in
        mi-programoptions)
          build_dependency "$package" "$ref" -DENABLE_TESTS=ON ;;
        mi-fieldcalc)
          build_dependency "$package" "$ref" -DENABLE_TESTS=ON -DENABLE_PYTHON=OFF ;;
        metlibs-qutilities|metlibs-coserver)
          build_dependency "$package" "$ref" -DMETNO_QT_VERSION=5 ;;
        fimex)
          build_dependency "$package" "$ref" -DENABLE_ECCODES=ON \
            -DENABLE_GRIBAPI=OFF -DENABLE_NETCDF=ON -DENABLE_FELT=ON \
            -DENABLE_PYTHON=OFF -DENABLE_FORTRAN=OFF -DENABLE_PROTOBUF=ON
          # These tests use code or bundled fixtures; other upstream tests
          # require an independently downloaded external data archive.
          ctest --test-dir "$build_root/dependency-builds/fimex" \
            --output-on-failure --timeout 60 \
            -R '^(testBinaryConstants|testData|testTimeSpec|testUnits|testUtils|testLruCache)$' \
            2>&1 | tee "$artifact_dir/build-logs/fimex-tests.log" ;;
        *) build_dependency "$package" "$ref" ;;
      esac
    done <<< "$dependency_manifest"
    printf '%s\n' "$dependency_fingerprint" > "$deps_prefix/.diana-dependencies-complete"
  fi
fi

if [[ $mode == deps ]]; then exit 0; fi

cmake -S "$source_dir" -B "$build_root/diana" "${common_cmake[@]}" \
  -DCMAKE_INSTALL_PREFIX="$install_prefix" \
  -DCMAKE_INSTALL_RPATH="$install_prefix/lib;$deps_prefix/lib" \
  -DENABLE_TESTS=ON -DENABLE_DIANA_OMP=ON -DENABLE_PERL=OFF \
  -DENABLE_OBS_BUFR=ON -DENABLE_MITIFF=ON -DENABLE_GEOTIFF=ON \
  -DENABLE_HDF5=ON -DENABLE_GRPC=OFF -DENABLE_NEWARKOBS=OFF \
  2>&1 | tee "$artifact_dir/build-logs/diana-configure.log"
cmake --build "$build_root/diana" --parallel "$jobs" \
  2>&1 | tee "$artifact_dir/build-logs/diana-build.log"

# Qt's offscreen platform is the supported upstream path for bdiana tests.
# This is not evidence of a live GUI screenshot; render-demo.sh captures the
# actual DIANA widgets separately using its software painter and Qt offscreen.
env -u DISPLAY QT_QPA_PLATFORM=offscreen \
  QT_QPA_FONTDIR="${QT_QPA_FONTDIR:-/usr/share/fonts/truetype}" OMP_NUM_THREADS=2 \
  ctest --test-dir "$build_root/diana" --output-on-failure \
    --parallel "$jobs" --timeout 120 \
  2>&1 | tee "$artifact_dir/build-logs/diana-tests.log"
cp -- "$build_root/diana/Testing/Temporary/LastTest.log" "$artifact_dir/build-logs/diana-test-details.log"
cmake --install "$build_root/diana"
if [[ -n $sysroot ]]; then
  # Qt reads qt.conf next to the executable; all paths remain in the workspace.
  printf '[Paths]\nPrefix=%s/usr\nPlugins=lib/%s/qt5/plugins\n' "$sysroot" "$multiarch" \
    > "$install_prefix/bin/qt.conf"
fi

for executable in diana bdiana; do
  if [[ ! -x $install_prefix/bin/$executable ]]; then
    binary_pattern="$executable-[0-9]*"
    if [[ $executable == diana ]]; then binary_pattern='diana.bin-[0-9]*'; fi
    versioned_binary=$(find "$install_prefix/bin" -maxdepth 1 -type f -executable \
      -name "$binary_pattern" -print -quit)
    [[ -n $versioned_binary ]] || { printf 'Installed %s binary not found.\n' "$executable" >&2; exit 1; }
    ln -s -- "$(basename -- "$versioned_binary")" "$install_prefix/bin/$executable"
  fi
done
share_dir=$(find "$install_prefix/share/diana" -mindepth 1 -maxdepth 1 -type d -name '[0-9]*' | sort -V | tail -n 1)
[[ -n $share_dir ]]

env_file="$build_root/diana-env.sh"
{
  printf '# Source this file before running DIANA or its demo scripts.\n'
  printf 'export DIANA_BUILD_ROOT=%q\n' "$build_root"
  printf 'export DIANA_PREFIX=%q\n' "$install_prefix"
  printf 'export DIANA_DEPS_PREFIX=%q\n' "$deps_prefix"
  printf 'export DIANA_SHARE_DIR=%q\n' "$share_dir"
  printf 'export DIANA_BIN=%q\n' "$install_prefix/bin/diana"
  printf 'export BDIANA_BIN=%q\n' "$install_prefix/bin/bdiana"
  printf 'export PATH=%q:"$PATH"\n' "$install_prefix/bin:$deps_prefix/bin"
  printf 'export LD_LIBRARY_PATH=%q${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}\n' "$install_prefix/lib:$deps_prefix/lib"
  printf 'export FIMEX_IO_PLUGINS_PATH=%q${FIMEX_IO_PLUGINS_PATH:+:$FIMEX_IO_PLUGINS_PATH}\n' "$deps_prefix/lib"
  if [[ -n $sysroot ]]; then
    for runtime_variable in DIANA_SYSROOT QT_PLUGIN_PATH QT_QPA_PLATFORM_PLUGIN_PATH \
      QT_QPA_FONTDIR FONTCONFIG_FILE PROJ_DATA ECCODES_DEFINITION_PATH ECCODES_SAMPLES_PATH \
      UDUNITS2_XML_PATH BUFR_TABLES TMPDIR XDG_RUNTIME_DIR XDG_CONFIG_HOME \
      XDG_CACHE_HOME XDG_DATA_HOME; do
      printf 'export %s=%q\n' "$runtime_variable" "${!runtime_variable}"
    done
    printf 'export PATH=%q:"$PATH"\n' "$sysroot/usr/bin:$sysroot/bin:$sysroot/usr/lib/qt5/bin"
    printf 'export LD_LIBRARY_PATH=%q${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}\n' "$sysroot/usr/lib/$multiarch:$sysroot/usr/lib:$sysroot/lib/$multiarch"
  fi
} > "$env_file"
printf 'Build and tests completed. Environment: %s\n' "$env_file"
printf 'The graphical demo and live WIS2 reception are separate checks.\n'
