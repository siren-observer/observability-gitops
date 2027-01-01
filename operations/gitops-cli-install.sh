#!/bin/sh
set -eu

version=${GITOPS_CLI_VERSION:?GITOPS_CLI_VERSION is required}
install_dir=${GITOPS_CLI_INSTALL_DIR:-${RUNNER_TEMP:-/tmp}/re8ch-gitops-cli}
base_url=${GITOPS_CLI_BASE_URL:-https://github.com/8iops/agent-gitops/releases/download}

case "$version" in *[!0-9a-f]*) echo "GITOPS_CLI_VERSION must be a full commit SHA" >&2; exit 2;; esac
test "${#version}" -eq 40 || { echo "GITOPS_CLI_VERSION must be a full commit SHA" >&2; exit 2; }

case "$(uname -s)" in
  Linux) ;;
  *) echo "gitops CLI distribution supports Linux runners only" >&2; exit 2 ;;
esac
case "$(uname -m)" in
  x86_64|amd64) arch=amd64; expected=${GITOPS_CLI_SHA256_AMD64:?GITOPS_CLI_SHA256_AMD64 is required} ;;
  aarch64|arm64) arch=arm64; expected=${GITOPS_CLI_SHA256_ARM64:?GITOPS_CLI_SHA256_ARM64 is required} ;;
  *) echo "unsupported runner architecture: $(uname -m)" >&2; exit 2 ;;
esac
case "$expected" in *[!0-9a-f]*) echo "invalid GitOps CLI SHA-256" >&2; exit 2;; esac
test "${#expected}" -eq 64 || { echo "invalid GitOps CLI SHA-256" >&2; exit 2; }

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
asset="gitops-linux-$arch"
url="$base_url/gitops-cli-$version/$asset"
curl --fail --location --silent --show-error --retry 3 --output "$tmp/$asset" "$url"
printf '%s  %s\n' "$expected" "$tmp/$asset" | sha256sum --check --status
install -d "$install_dir"
install -m 0755 "$tmp/$asset" "$install_dir/gitops"
printf '%s\n' "$install_dir"
