#!/bin/bash
# Protocol PI: build coincurve 21.0.0 on the board (armv7, cmake 3.16). Patches (recorded in ../patches.diff) touch only the
# build front-end: cmake minimum / SABIModule component (SABI is Windows-only in this package) and the hook's licence-file
# lookup (cffi >= 2 keeps LICENSE under dist-info/licenses/). The vendored libsecp256k1 (ref 1ad5185c, SHA256 verified by
# FetchContent) and all Python/C sources are unchanged.
set -u
export PATH=$HOME/.local/bin:$PATH
cd ~/build-coincurve/coincurve-21.0.0
cp -n CMakeLists.txt CMakeLists.txt.orig; cp -n hatch_build.py hatch_build.py.orig
sed -i 's/^cmake_minimum_required(VERSION 3.26)/cmake_minimum_required(VERSION 3.16)/; s/ Development.Module Development.SABIModule)/ Development.Module)/' CMakeLists.txt
sed -i 's/f.name == "LICENSE" and f.parent.name.endswith(".dist-info")\]/f.name == "LICENSE" and (f.parent.name.endswith(".dist-info") or f.parent.parent.name.endswith(".dist-info"))]/' hatch_build.py
( diff -u CMakeLists.txt.orig CMakeLists.txt; diff -u hatch_build.py.orig hatch_build.py ) > ../patches.diff; cat ../patches.diff
PY=~/smartcomp-board/.venv/bin/python
date; echo "== build deps"
uv pip install --python $PY "hatchling>=1.24.2" "cffi==2.0.0" setuptools "scikit-build-core>=0.9.0" || { echo "EXIT=10"; exit 10; }
date; echo "== coincurve"
uv pip install --python $PY --no-build-isolation -v . || { echo "EXIT=11"; exit 11; }
date; echo "== rest of requirements"
uv pip install --python $PY -r ~/req-pi.txt || { echo "EXIT=12"; exit 12; }
date; $PY -c "
from eth_keys.backends import get_backend; import coincurve
print('backend', type(get_backend()).__name__)"
echo "EXIT=0"
