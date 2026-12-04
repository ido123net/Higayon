#!/usr/bin/env bash
set -euo pipefail

: "${HIGAYON_TAILSCALE_IP:?Set the homelab VM Tailscale IPv4 address}"
: "${HIGAYON_KUBE_CA_DATA:?Set the homelab Kubernetes CA data}"
: "${HIGAYON_KUBE_TOKEN:?Set the homelab deployment service-account token}"
: "${RELEASE_IMAGE:?Set RELEASE_IMAGE to a verified GHCR digest}"
: "${RELEASE_ID:?Set RELEASE_ID to the workflow run ID and attempt}"

# Accept only Tailscale's private IPv4 range; do not send the Kubernetes token
# to a public endpoint or accept URL components in this configuration value.
if [[ ! "$HIGAYON_TAILSCALE_IP" =~ ^100\.([1-9][0-9]{1,2})\.(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})$ ]] ||
   ((10#${BASH_REMATCH[1]} < 64 || 10#${BASH_REMATCH[1]} > 127 ||
     10#${BASH_REMATCH[2]} > 255 || 10#${BASH_REMATCH[3]} > 255)); then
  echo "HIGAYON_TAILSCALE_IP must be an IPv4 address within 100.64.0.0/10" >&2
  exit 1
fi
if [[ "$HIGAYON_KUBE_TOKEN" =~ [[:space:]] ]] ||
   ! printf '%s' "$HIGAYON_KUBE_CA_DATA" | base64 --decode 2>/dev/null |
     openssl x509 -noout >/dev/null 2>&1; then
  echo "The Kubernetes token or CA data is malformed; values were not displayed" >&2
  exit 1
fi
[[ "$RELEASE_IMAGE" =~ ^ghcr\.io/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$ ]]
[[ "$RELEASE_ID" =~ ^[0-9]{1,20}-[0-9]{1,10}$ ]]
if [[ "${1:-}" == --check-config && $# == 1 ]]; then
  echo "Homelab deployment configuration is valid"
  exit 0
fi
[[ $# == 0 ]]

umask 077
KUBECONFIG=$(mktemp "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/higayon-kubeconfig.XXXXXXXX")
export KUBECONFIG
trap 'rm -f "$KUBECONFIG"' EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
jq -n '{
  apiVersion: "v1", kind: "Config",
  clusters: [{name: "homelab", cluster: {
    server: ("https://" + env.HIGAYON_TAILSCALE_IP + ":6443"),
    "tls-server-name": "kubernetes",
    "certificate-authority-data": env.HIGAYON_KUBE_CA_DATA
  }}],
  users: [{name: "release", user: {token: env.HIGAYON_KUBE_TOKEN}}],
  contexts: [{name: "production", context: {
    cluster: "homelab", user: "release", namespace: "higayon"
  }}],
  "current-context": "production"
}' > "$KUBECONFIG"
unset HIGAYON_KUBE_TOKEN HIGAYON_KUBE_CA_DATA

kubectl --namespace higayon --request-timeout=20s get deployment higayon -o name
bash "$(dirname "${BASH_SOURCE[0]}")/deploy_release.sh"
