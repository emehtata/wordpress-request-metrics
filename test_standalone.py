import base64
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import external_metrics_api as api

ROOT = Path(__file__).resolve().parent

FAKE = r'''#!/usr/bin/env python3
import base64, json, os, pathlib, sys
path = pathlib.Path(os.environ["FAKE_STATE"])
state = json.loads(path.read_text())
args = sys.argv[1:]
cmd = pathlib.Path(sys.argv[0]).name
state["calls"].append([cmd] + args)
if cmd == "kubectl":
    if args[:2] == ["get", "namespace"]:
        if args[2] in state["namespaces"]:
            print("namespace/" + args[2])
    elif args[:2] == ["create", "namespace"]:
        state["namespaces"].append(args[2])
    elif args[:2] == ["get", "apiservice"]:
        api = state["api"]
        if api:
            output = args[-1]
            if "release-namespace" in output:
                print(api["namespace"], end="")
            elif "release-name" in output:
                print(api["owner"], end="")
            elif "caBundle" in output:
                print(api["ca"], end="")
            else:
                print("apiservice/" + args[2])
    elif args[:2] == ["get", "secret"]:
        secret = state["secret"]
        if secret:
            output = args[-1]
            if output == "name":
                print("secret/" + args[2])
            else:
                for key in ("tls.crt", "tls.key", "ca.crt"):
                    if key.replace(".", r"\.") in output:
                        print(secret.get(key, ""), end="")
    elif args[:3] == ["create", "secret", "generic"]:
        state["secret"] = {}
        for arg in args:
            if arg.startswith("--from-file="):
                key, filename = arg[len("--from-file="):].split("=", 1)
                state["secret"][key] = base64.b64encode(pathlib.Path(filename).read_bytes()).decode()
    elif args[:2] == ["patch", "secret"]:
        state["secret"].update(json.loads(args[args.index("-p") + 1])["data"])
    elif args[:2] == ["get", "configmap"]:
        print("request-header-ca")
    elif args[0] not in ("rollout", "wait"):
        raise SystemExit("unexpected kubectl call: " + repr(args))
elif cmd == "helm" and args[0] == "upgrade":
    ca_arg = next(x for x in args if x.startswith("apiService.caBundle="))
    ca = pathlib.Path(ca_arg.split("=", 1)[1]).read_bytes()
    state["api"] = {"owner": "wordpress-request-metrics", "namespace": args[args.index("-n") + 1],
                    "ca": base64.b64encode(ca).decode()}
path.write_text(json.dumps(state))
'''


class InstallationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        tmp = Path(self.tmp.name)
        self.state_file = tmp / "state.json"
        self.state_file.write_text(json.dumps({"calls": [], "namespaces": [], "api": None, "secret": None}))
        for name in ("kubectl", "helm"):
            command = tmp / name
            command.write_text(FAKE)
            command.chmod(0o755)
        self.env = dict(os.environ, PATH=f"{tmp}:{os.environ['PATH']}", FAKE_STATE=str(self.state_file))

    def state(self):
        return json.loads(self.state_file.read_text())

    def install(self):
        return subprocess.run(
            ["make", "install", "NAMESPACE=metrics-test", "VALUES=examples/values.yaml"],
            cwd=ROOT, env=self.env, text=True, capture_output=True,
        )

    def test_install_reuses_cert_and_configured_namespace(self):
        first = self.install()
        self.assertEqual(first.returncode, 0, first.stderr)
        before = self.state()
        self.assertEqual(before["namespaces"], ["metrics-test"])
        self.assertEqual(before["api"]["namespace"], "metrics-test")
        second = self.install()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(before["secret"], self.state()["secret"])
        self.assertTrue(any("examples/values.yaml" in arg for call in before["calls"] for arg in call))

    def test_installer_refuses_foreign_api(self):
        state = self.state()
        state["api"] = {"owner": "other", "namespace": "other", "ca": ""}
        self.state_file.write_text(json.dumps(state))
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Refusing to replace", result.stderr)
        self.assertIsNone(self.state()["secret"])

    def test_missing_ca_is_not_replaced(self):
        self.assertEqual(self.install().returncode, 0)
        state = self.state()
        state["secret"].pop("ca.crt")
        state["api"] = None
        self.state_file.write_text(json.dumps(state))
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refusing to replace it", result.stderr)


class ChartTests(unittest.TestCase):
    def render(self, *args):
        return subprocess.run(
            ["helm", "template", "wordpress-request-metrics", str(ROOT / "chart"),
             "-n", "shared-test", "--set-string", "apiService.caBundle=test",
             "--set-string", "requestHeader.caBundle=test", *args],
            text=True, capture_output=True,
        )

    def test_requires_explicit_settings(self):
        self.assertNotEqual(self.render().returncode, 0)

    def test_custom_namespaces_and_selector(self):
        result = self.render("-f", str(ROOT / "examples/values.yaml"),
                             "--set-string", "podSelector.value=blog")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('value: "site-one,site-two"', result.stdout)
        self.assertIn('value: "blog"', result.stdout)
        self.assertIn("namespace: shared-test", result.stdout)
        self.assertIn("namespace: site-one", result.stdout)
        self.assertIn("namespace: site-two", result.stdout)


class AdapterTests(unittest.TestCase):
    def test_configured_selector_is_used_for_pod_lookup(self):
        with tempfile.NamedTemporaryFile(mode="w") as token:
            token.write("token")
            token.flush()
            pod = {"status": {"phase": "Running", "podIP": "10.0.0.1",
                              "conditions": [{"type": "Ready", "status": "True"}]}}
            with patch.object(api, "TOKEN_PATH", token.name), \
                 patch.object(api, "POD_SELECTOR", "role=blog"), \
                 patch.object(api, "get_json", side_effect=[{"items": [pod]}, {"requests": 7}]) as get_json:
                self.assertEqual(api.request_count("site-one"), 7)
                self.assertIn("labelSelector=role%3Dblog", get_json.call_args_list[0].args[0])

    def test_namespace_allowlist_and_selector(self):
        handler = api.Handler.__new__(api.Handler)
        handler.connection = unittest.mock.Mock()
        handler.connection.getpeercert.return_value = {"subject": ()}
        handler.headers = {"X-Remote-User": "system:kube-controller-manager"}
        handler._send_status = unittest.mock.Mock()
        handler._send_json = unittest.mock.Mock()
        base = "/apis/external.metrics.k8s.io/v1beta1/namespaces"
        with patch.object(api, "ALLOWED_NAMESPACES", {"site-one"}), \
             patch.object(api, "POD_SELECTOR", "role=blog"), \
             patch.object(api, "METRIC_LABELS", {"role": "blog"}), \
             patch.object(api, "request_count", return_value=7) as count:
            handler.path = f"{base}/other/{api.METRIC_NAME}"
            handler.do_GET()
            handler._send_status.assert_called_once_with(404, "NotFound", "namespace not found")
            count.assert_not_called()
            handler.path = f"{base}/site-one/{api.METRIC_NAME}?labelSelector=role%3Dother"
            handler.do_GET()
            self.assertEqual(handler._send_json.call_args.args[1]["items"], [])
            count.assert_not_called()
            handler.path = f"{base}/site-one/{api.METRIC_NAME}?labelSelector=role%3Dblog"
            handler.do_GET()
            self.assertEqual(handler._send_json.call_args.args[1]["items"][0]["value"], "7")
            count.assert_called_once_with("site-one")


if __name__ == "__main__":
    unittest.main()
