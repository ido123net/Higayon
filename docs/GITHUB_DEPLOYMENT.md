# GitHub deployment to the homelab

Release builds and deployments run on GitHub-hosted Ubuntu runners. The deploy
job joins Tailscale temporarily and connects directly to the existing K3s VM on
TCP 6443. The Kubernetes API remains private; no router port forward, public DNS
record, Cloudflare Access application or self-hosted runner is required.

The tagged release, artifact/digest validation, serialized production promotions,
migration-before-rollout and manual rollback flow are retained. Ordinary pushes
to `main` run CI; stable version tags build an image and trigger promotion.

## Tailscale account and network policy

Create your account at <https://login.tailscale.com/>. In the Tailscale access
controls editor, configure the following policy for a new dedicated tailnet.
Replace its default allow-all grant; otherwise that grant also permits CI
traffic and defeats the restrictions below. Preserve unrelated rules if you
are adapting an existing tailnet, and make sure none grant broader CI access.

```json
{
  "tagOwners": {
    "tag:higayon-ci": ["autogroup:admin"],
    "tag:higayon-host": ["autogroup:admin"]
  },
  "grants": [
    {
      "src": ["tag:higayon-ci"],
      "dst": ["tag:higayon-host"],
      "ip": ["tcp:6443"]
    }
  ],
  "tests": [
    {
      "src": "tag:higayon-ci",
      "accept": ["tag:higayon-host:6443"],
      "deny": ["tag:higayon-host:22", "tag:higayon-host:8006"]
    }
  ]
}
```

The shared infrastructure repository owns the host installation:
`ansible/tailscale.yml` installs Tailscale 1.104.4 from a checksum-pinned archive
and starts its system service. It allows TCP 6443 on `tailscale0` in UFW, with
no changes to LAN SSH or public ingress. It does not log in automatically.
Run the optional playbook with your private inventory and the existing platform
SSH key; do not rerun the full bootstrap to add Tailscale.

On the VM, sign in using the link printed by:

```sh
sudo tailscale up --accept-dns=false --accept-routes=false --netfilter-mode=off \
  --advertise-tags=tag:higayon-host
sudo tailscale ip -4
```

Keep netfilter mode off: this host uses the explicit UFW interface rule rather
than Tailscale's automatically installed accept rules. Do not enable subnet
routes, an exit node or Funnel. The tag must exist in the policy before applying
it. If the node was initially registered without a tag, assign it afterward with
`sudo tailscale set --advertise-tags=tag:higayon-host`.

## GitHub identity in Tailscale

In Tailscale's **Trust credentials**, create an **OpenID Connect** credential.
Use the GitHub issuer and limit it to this deployment workflow:

| Field | Value |
|---|---|
| Issuer | `https://token.actions.githubusercontent.com` |
| Subject | `repo:ido123net/Higayon:environment:production` |
| Custom claim `repository_id` | `1461692417` |
| Custom claim `ref` | `refs/heads/main` |
| Custom claim `workflow_ref` | `ido123net/Higayon/.github/workflows/deploy.yml@refs/heads/main` |
| Scope | Auth keys: write (`auth_keys`) |
| Tag | `tag:higayon-ci` |

Copy the generated **Client ID** and **Audience**. These are public identifiers,
not an OAuth client secret. The workflow exchanges its short-lived GitHub OIDC
token for Tailscale access and the action removes its ephemeral node afterward.
The action commit, Tailscale 1.104.4 archive/checksum and kubectl v1.36.6 are pinned.

## Kubernetes deployment credential

As a cluster operator, apply the namespace-scoped service account and Role:

```sh
kubectl --context personal-platform apply -f infra/kubernetes/github-deploy.yaml
```

For unattended releases, create the optional persistent service-account token:

```sh
kubectl --context personal-platform apply -f infra/kubernetes/github-deploy-token.yaml
```

Kubernetes populates its credential. The committed manifest contains no token
value. The deploy account can patch only the Higayon Deployment, create/read
migration Jobs and read pod logs in the `higayon` namespace. It cannot read
Secrets directly or use cluster-administration API operations. Job creation
allows running application code with the application's runtime secrets, so this credential is
sensitive and belongs only in the production GitHub environment. Rotate it by
recreating the token Secret and updating GitHub.

A short-lived `kubectl create token higayon-github-deploy --duration=24h` token
also works, but needs refreshing before expiration. Do not upload the operator's
cluster-admin kubeconfig.

Export the generated credential privately on the operator workstation. Wait
until the service-account token controller has populated the Secret first:

```sh
umask 077
mkdir -p .local/homelab
kubectl --context personal-platform -n higayon get secret higayon-github-deploy-token \
  -o jsonpath='{.data.token}' | base64 --decode > .local/homelab/github-kube-token
kubectl --context personal-platform -n higayon get secret higayon-github-deploy-token \
  -o jsonpath='{.data.ca\.crt}' > .local/homelab/github-kube-ca-data
```

These files were prepared privately for the current homelab. Never commit them
or paste the token into chat.

## GitHub production environment

In repository **Settings → Environments → production**, allow deployments only
from `main`. Configure these **environment variables**:

| Variable | Value |
|---|---|
| `TS_CLIENT_ID` | Tailscale federated identity Client ID |
| `TS_AUDIENCE` | Its generated Audience |
| `HIGAYON_TAILSCALE_IP` | The VM's `100.64.0.0/10` IPv4 address from `tailscale ip -4` |
| `HIGAYON_KUBE_CA_DATA` | Contents of `.local/homelab/github-kube-ca-data` |

Configure this **environment secret**:

| Secret | Value |
|---|---|
| `HIGAYON_KUBE_TOKEN` | Contents of `.local/homelab/github-kube-token` |

If GitHub CLI is authenticated on your workstation, transfer the Kubernetes
values without displaying them:

```sh
gh secret set HIGAYON_KUBE_TOKEN --repo ido123net/Higayon --env production \
  < .local/homelab/github-kube-token
gh variable set HIGAYON_KUBE_CA_DATA --repo ido123net/Higayon --env production \
  < .local/homelab/github-kube-ca-data
```

The existing secret and variable names may contain AWS cluster credentials;
replace them with the homelab values before enabling promotions. The updated
workflow does not use an AWS role, instance or Session Manager document.

The kubeconfig is created in a mode-0600 temporary file and removed on success
or failure. It verifies the actual cluster CA and the existing certificate SAN
`kubernetes`, even though its network endpoint is the Tailscale IP. TLS
verification is never disabled and the cluster needs no certificate rotation.

## Verify and promote

After connecting the VM and configuring GitHub/Tailscale, manually run **Promote
production** on `main` with a successful release build run ID. The retained
v0.1.1 release metadata can test the connection without choosing a new version.
Even a same-image promotion runs the migration command; review pending
migrations before running it. No promotion was triggered as part of editing the
workflow.

A completed promotion means the migration Job finished, the Deployment rolled
out and the public database readiness endpoint passed. It does not substitute
for a Google login/browser check. A rollback selects an earlier retained image
run and does not reverse database migrations.

References: [Tailscale GitHub Action](https://github.com/tailscale/github-action),
[workload federation](https://tailscale.com/docs/features/workload-identity-federation),
[Kubernetes service-account tokens](https://kubernetes.io/docs/tasks/configure-pod-container/configure-service-account/).
