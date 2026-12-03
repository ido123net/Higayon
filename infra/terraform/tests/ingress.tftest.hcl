mock_provider "kubernetes" {}

variables {
  hostname       = "higayon.example.com"
  owner_email    = "owner@example.com"
  allowed_emails = ["owner@example.com"]
  ingress_class  = "traefik"
}

run "direct_ingress_preserves_origin_tls" {
  command = plan
  assert {
    condition = (
      length(kubernetes_ingress_v1.app[0].spec[0].tls) == 1 &&
      kubernetes_ingress_v1.app[0].metadata[0].annotations["cert-manager.io/cluster-issuer"] == "letsencrypt-production"
    )
    error_message = "Direct deployments must retain their existing TLS and certificate issuer defaults."
  }
}

run "tunnel_terminates_https_upstream" {
  command = plan
  variables {
    ingress_tls_enabled = false
    ingress_annotations = { "traefik.ingress.kubernetes.io/router.entrypoints" = "web" }
  }
  assert {
    condition = (
      length(kubernetes_ingress_v1.app[0].spec[0].tls) == 0 &&
      !contains(keys(kubernetes_ingress_v1.app[0].metadata[0].annotations), "cert-manager.io/cluster-issuer") &&
      kubernetes_ingress_v1.app[0].metadata[0].annotations["traefik.ingress.kubernetes.io/router.entrypoints"] == "web" &&
      kubernetes_ingress_v1.app[0].spec[0].rule[0].host == "higayon.example.com"
    )
    error_message = "The tunnel origin must use HTTP routing without requesting an origin certificate."
  }
}
