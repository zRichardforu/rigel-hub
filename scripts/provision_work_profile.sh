#!/usr/bin/env bash
set -euo pipefail
profile=${1:-plan}
case "$profile" in
  plan)
    cat <<'EOF'
Profiles: core/python/cpp/web/documents reuse localhost/rigel-work-ubuntu:24.04.
GUI overlay: localhost/rigel-work-gui:v1, base localhost/rigel-work-ubuntu:24.04.
Requested packages: pkg-config libx11-dev xvfb xauth (plus resolved dependencies).
Exact download/installed size: must be resolved from the target image's apt metadata;
not measured in restricted Codex environment. No size is guessed.
Operator provisioning requires package-download authorization and host Podman access.
Preview package transaction inside an independently authorized provisioning container:
  apt-get --simulate install --no-install-recommends pkg-config libx11-dev xvfb xauth
Only after reviewing transaction and authorizing downloads run:
  scripts/provision_work_profile.sh gui --authorized-downloads
Build never grants network access to ordinary Work containers.
EOF
    ;;
  gui)
    if [[ ${2:-} != --authorized-downloads ]]; then
      echo 'Provisioning requires explicit --authorized-downloads after package transaction review.' >&2
      exit 2
    fi
    cd "$(dirname "$0")/.."
    podman build --pull=never --network=host -f infrastructure/work/Containerfile.gui -t localhost/rigel-work-gui:v1 .
    ;;
  *) echo 'Use plan or gui.' >&2; exit 2 ;;
esac
