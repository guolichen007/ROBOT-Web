# R002-R11 Phase C | ROS Noetic POC (Ubuntu 20.04 / Noetic / Py3.8.10 isolated container)
# Fake Publisher only; --network none; NO real vehicle / real ROS master / sensors / hardware.
param(
    [string]$OutDir = "artifacts/R002-R11-20261205/phase-c"
)
$ErrorActionPreference = "Stop"
$Root = (Resolve-Path ".").Path
$Out = Join-Path $Root $OutDir
New-Item -ItemType Directory -Force -Path $Out | Out-Null

Write-Host "[1/2] build noetic POC image (first run ~3-5 min)"
docker build -t firebot-r002-noetic-poc:local `
  -f integration/ros1/vehicle-edge/tests/ros_noetic_poc/Dockerfile `
  integration/ros1/vehicle-edge/tests/ros_noetic_poc
if ($LASTEXITCODE -ne 0) { throw "docker build failed" }

Write-Host "[2/2] run POC (--network none; /workspace read-only; evidence to phase-c)"
docker run --rm --network none `
  -v "${Root}:/workspace:ro" `
  -v "${Out}:/out" `
  -e PYTHONPATH="/workspace/integration/ros1/vehicle-edge/bridge:/workspace/integration/ros1/vehicle-edge" `
  -e FIREBOT_POC_WORKSPACE="/workspace" `
  firebot-r002-noetic-poc:local `
  bash -c "source /opt/ros/noetic/setup.bash && source /tmp/ros_ws/devel/setup.bash && python3 /workspace/integration/ros1/vehicle-edge/tests/ros_noetic_poc/poc_runner.py --out /out"
exit $LASTEXITCODE
