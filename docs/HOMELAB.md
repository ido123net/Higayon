# Higayon on Proxmox K3s

Higayon runs in namespace `higayon` on the personal Proxmox K3s cluster. Shared
infrastructure owns the VM, K3s, Cloudflare Tunnel and Traefik. This repository
owns the application, database and hostname route.

Browser HTTPS terminates at Cloudflare, then travels through its outbound
tunnel to Traefik and Higayon over the private cluster network. This deployment
uses `ingress_tls_enabled = false` and the Traefik `web` entry point. The shared
Traefik configuration trusts forwarded HTTPS headers from the internal pod
network, so Django retains HTTPS redirects and secure cookies. The default
Terraform mode remains ingress TLS for directly exposed deployments.

## Current installation

- Application: `https://higayon.idofrenkel.com`.
- Release: v0.1.1, image pinned by digest from the verified GitHub release.
- Fresh PostgreSQL 17 database on a 10 GiB K3s local-path PVC; no existing data
  was imported and no AWS resources were accessed.
- Terraform owns the namespace, ConfigMaps, Services and Ingress. Deployment
  and migration Jobs remain application release resources.
- Google OAuth credentials are configured privately. The public login form
  redirects to Google with the correct HTTPS callback and OAuth state. Complete
  owner sign-in still needs verification in the browser; no bypass exists.

Private operator files are ignored under `.local/homelab/`. They include
`runtime.env`, `postgres.env`, `release.json`, generated Kubernetes release
manifests, saved plans and `terraform.tfstate`. The kubeconfig is kept privately
by the infrastructure repository and reaches the cluster through an SSH tunnel.

## Configure or rotate Google sign-in

Configure a Google OAuth Web application client with this redirect URI:

```text
https://higayon.idofrenkel.com/accounts/google/login/callback/
```

Fill only these values in the private `.local/homelab/runtime.env`, preserving
the generated Django secret, database URL and owner API token:

```text
GOOGLE_CLIENT_ID=YOUR_GOOGLE_CLIENT_ID
GOOGLE_CLIENT_SECRET=YOUR_GOOGLE_CLIENT_SECRET
```

With the homelab kubeconfig selected, update the existing runtime Secret and
restart the app. These commands do not put secret values into Terraform:

```sh
kubectl --context personal-platform -n higayon create secret generic higayon-runtime \
  --from-env-file=.local/homelab/runtime.env --dry-run=client -o yaml |
  kubectl --context personal-platform apply --server-side \
    --field-manager=higayon-homelab-runtime -f -
kubectl --context personal-platform -n higayon rollout restart deployment/higayon
kubectl --context personal-platform -n higayon rollout status deployment/higayon --timeout=300s
```

Verify the configured owner can sign in and an uninvited Google identity is
denied. A real OAuth exchange has not yet been tested on this deployment.

## Terraform and application releases

The ignored `infra/terraform/homelab.tfvars` contains the cluster connection,
owner/allowed emails, hostname and these origin settings:

```hcl
ingress_class       = "traefik"
ingress_enabled     = true
ingress_tls_enabled = false
ingress_annotations = {
  "traefik.ingress.kubernetes.io/router.entrypoints" = "web"
}
```

The homelab uses its own state file. From the repository root:

```sh
terraform -chdir=infra/terraform init
terraform -chdir=infra/terraform plan -var-file=homelab.tfvars \
  -state=../../.local/homelab/terraform.tfstate -out=../../.local/homelab/app.tfplan
terraform -chdir=infra/terraform apply -state=../../.local/homelab/terraform.tfstate \
  ../../.local/homelab/app.tfplan
```

For a new app release, prepare a uniquely named migration Job from the app
manifest and the verified image digest. Wait for migration completion before
updating the Deployment to that same digest. The initial generated manifests
are `.local/homelab/migration.yaml` and `.local/homelab/deployment.yaml`.
The GitHub promotion workflow now targets the homelab over a private Tailscale
connection. See [GitHub deployment setup](GITHUB_DEPLOYMENT.md). Activation needs
the Tailscale account/device sign-in, federated identity and production GitHub
environment values. A real GitHub-hosted homelab promotion remains untested.

## Verification and storage limits

The deployment, database and migration Job were checked on the actual cluster.
Both public health endpoints and the Hebrew login page return HTTP 200 over
verified HTTPS through Cloudflare. Anonymous API requests return HTTP 401.
The live application passes Django's production deployment checks.

The database volume survives pod restarts, but depends on the single VM disk.
Offsite database backups are not configured. Set up and test database backups
before relying on the site for irreplaceable puzzle or solving data.
