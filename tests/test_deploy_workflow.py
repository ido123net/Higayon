import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/deploy_homelab.sh"

FAKE_KUBECTL = r"""
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
record = {"args": args, "token_in_environment": "HIGAYON_KUBE_TOKEN" in os.environ}
kubeconfig = Path(os.environ["KUBECONFIG"])
record["kubeconfig"] = str(kubeconfig)
record["mode"] = kubeconfig.stat().st_mode & 0o777
record["config"] = json.loads(kubeconfig.read_text())
if "create" in args:
    record["manifest"] = json.load(sys.stdin)
with Path(os.environ["FAKE_CALLS"]).open("a") as output:
    output.write(json.dumps(record) + "\n")
if "get" in args and "deployment" in args:
    if args[-1] == "name":
        print("deployment.apps/higayon")
    else:
        print(Path(os.environ["FAKE_DEPLOYMENT"]).read_text())
elif "get" in args and "job" in args:
    failed = os.environ.get("FAKE_MIGRATION_FAILED") == "1"
    print(json.dumps({"status": {"conditions": [
        {"type": "Failed" if failed else "Complete", "status": "True"}
    ]}}))
elif "rollout" in args and os.environ.get("FAKE_ROLLOUT_FAILED") == "1":
    sys.exit(1)
elif "logs" in args:
    print("fixture migration failure")
else:
    print("fixture Kubernetes operation accepted")
"""


@unittest.skipUnless(
    all(shutil.which(name) for name in ["bash", "jq", "openssl"]),
    "Deployment integration checks require bash, jq and openssl",
)
class DeploymentWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cert_directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.cert_directory.cleanup)
        certificate = Path(cls.cert_directory.name) / "ca.pem"
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-keyout",
                str(certificate.with_suffix(".key")),
                "-out",
                str(certificate),
                "-days",
                "1",
                "-subj",
                "/CN=deployment-test",
            ],
            capture_output=True,
            check=True,
        )
        cls.ca = base64.b64encode(certificate.read_bytes()).decode()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.calls = self.directory / "calls.jsonl"
        binary = self.directory / "kubectl"
        binary.write_text(f"#!{sys.executable}\n" + FAKE_KUBECTL)
        binary.chmod(0o755)
        self.container = {
            "name": "app",
            "image": "ghcr.io/example/higayon:old",
            "envFrom": [{"secretRef": {"name": "higayon-runtime"}}],
            "env": [{"name": "METRICS_PORT", "value": "9091"}],
            "ports": [{"containerPort": 8000}],
            "readinessProbe": {"httpGet": {"path": "/health/ready/", "port": 8000}},
            "livenessProbe": {"httpGet": {"path": "/health/live/", "port": 8000}},
            "resources": {"requests": {"memory": "128Mi"}},
            "volumeMounts": [{"name": "config", "mountPath": "/config"}],
            "securityContext": {"runAsNonRoot": True},
        }
        deployment = self.directory / "deployment.json"
        deployment.write_text(
            json.dumps(
                {
                    "spec": {
                        "template": {
                            "spec": {
                                "serviceAccountName": "app",
                                "containers": [self.container],
                                "securityContext": {"fsGroup": 1000},
                                "volumes": [
                                    {"name": "config", "configMap": {"name": "app-config"}}
                                ],
                                "imagePullSecrets": [
                                    {"name": "higayon-ghcr"},
                                    {"name": "keep-this"},
                                ],
                            }
                        }
                    }
                }
            )
        )
        self.env = {
            **os.environ,
            "PATH": str(self.directory) + os.pathsep + os.environ["PATH"],
            "RUNNER_TEMP": str(self.directory),
            "HIGAYON_TAILSCALE_IP": "100.100.10.20",
            "HIGAYON_KUBE_CA_DATA": self.ca,
            "HIGAYON_KUBE_TOKEN": "fixture-token",
            "RELEASE_IMAGE": "ghcr.io/example/higayon@sha256:" + "a" * 64,
            "RELEASE_ID": "12345-2",
            "FAKE_CALLS": str(self.calls),
            "FAKE_DEPLOYMENT": str(deployment),
        }

    def run_deploy(self, *args, **overrides):
        result = subprocess.run(
            ["bash", str(SCRIPT), *args],
            env={**self.env, **overrides},
            text=True,
            capture_output=True,
            timeout=15,
        )
        self.assertNotIn(self.env["HIGAYON_KUBE_TOKEN"], result.stdout + result.stderr)
        self.assertEqual(list(self.directory.glob("higayon-kubeconfig.*")), [])
        return result

    def records(self):
        return [json.loads(line) for line in self.calls.read_text().splitlines()]

    def test_success_uses_private_tls_and_migrates_before_rollout(self):
        result = self.run_deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        records = self.records()
        self.assertTrue(all(record["mode"] == 0o600 for record in records))
        self.assertTrue(all(not record["token_in_environment"] for record in records))
        cluster = records[0]["config"]["clusters"][0]["cluster"]
        self.assertEqual(cluster["server"], "https://100.100.10.20:6443")
        self.assertEqual(cluster["tls-server-name"], "kubernetes")
        self.assertEqual(cluster["certificate-authority-data"], self.ca)
        self.assertNotIn("insecure-skip-tls-verify", cluster)
        created = next(record for record in records if "create" in record["args"])
        job = created["manifest"]
        pod = job["spec"]["template"]["spec"]
        app = pod["containers"][0]
        self.assertEqual(job["metadata"]["name"], "higayon-migrate-12345-2")
        self.assertEqual(job["spec"]["template"]["metadata"]["labels"]["app"], "higayon-migration")
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertEqual(pod["restartPolicy"], "Never")
        self.assertEqual(pod["imagePullSecrets"], [{"name": "keep-this"}])
        self.assertEqual(app["command"], ["python", "manage.py", "migrate", "--noinput"])
        self.assertEqual(app["image"], self.env["RELEASE_IMAGE"])
        for key in ["envFrom", "env", "resources", "securityContext", "volumeMounts"]:
            self.assertEqual(app[key], self.container[key])
        for key in ["ports", "readinessProbe", "livenessProbe"]:
            self.assertNotIn(key, app)
        patched = next(record for record in records if "patch" in record["args"])
        self.assertLess(records.index(created), records.index(patched))
        patch = json.loads(patched["args"][-1])
        self.assertEqual(
            patch["spec"]["template"]["spec"]["containers"],
            [{"name": "app", "image": self.env["RELEASE_IMAGE"]}],
        )
        self.assertIn("rollout", records[-1]["args"])

    def test_failed_migration_preserves_the_live_deployment_and_cleans_credentials(self):
        result = self.run_deploy(FAKE_MIGRATION_FAILED="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("failed or timed out", result.stderr)
        self.assertFalse(any("patch" in record["args"] for record in self.records()))

    def test_failed_rollout_cleans_credentials_and_reports_failure(self):
        self.assertNotEqual(self.run_deploy(FAKE_ROLLOUT_FAILED="1").returncode, 0)
        self.assertIn("rollout", self.records()[-1]["args"])

    def test_configuration_check_does_not_contact_the_cluster(self):
        self.assertEqual(self.run_deploy("--check-config").returncode, 0)
        self.assertFalse(self.calls.exists())

    def test_invalid_endpoints_credentials_and_release_inputs_fail_before_kubernetes(self):
        replacements = [
            {"HIGAYON_TAILSCALE_IP": value}
            for value in [
                "10.0.0.16",
                "8.8.8.8",
                "100.63.1.2",
                "100.128.1.2",
                "100.100.256.1",
                "100.064.1.2",
                "100.100.01.2",
                "100.100.1.2/path",
                "100.100.1.2\nevil",
            ]
        ] + [
            {"HIGAYON_KUBE_CA_DATA": "invalid-ca"},
            {"HIGAYON_KUBE_TOKEN": "invalid\ntoken"},
            {"HIGAYON_KUBE_TOKEN": ""},
            {"RELEASE_IMAGE": "ghcr.io/example/higayon:latest"},
            {"RELEASE_ID": "not-a-run-id"},
        ]
        for replacement in replacements:
            with self.subTest(replacement=list(replacement)):
                self.assertNotEqual(self.run_deploy(**replacement).returncode, 0)
                self.assertFalse(self.calls.exists())
