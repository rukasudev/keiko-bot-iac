"""Runs the playbooks against fake APIs on 127.0.0.1: python3 tests/test_playbooks.py

Nothing leaves the machine: the runs get no HOME, no AWS login, a proxy that answers
nothing, and a made-up vault instead of yours. site.yml needs a server, so only its vault
check and the keiko_bot role run here.
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from fake_apis import ABORT_RULE, FakeApis

ROOT = Path(__file__).resolve().parent.parent
SECRET = "do-not-print-me"
DAY = 86400


class PlaybookTest(unittest.TestCase):
    def setUp(self):
        self.apis = FakeApis()
        self.addCleanup(self.apis.close)
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        variables = self.folder / "inventory/group_vars/all"
        variables.mkdir(parents=True)
        shutil.copy(ROOT / "inventory/hosts.yml", self.folder / "inventory")
        shutil.copy(ROOT / "inventory/group_vars/all/main.yml", variables)
        self.vault = {
            "vps_ip": "203.0.113.10",
            "vps_user": "deploy",
            "cloudflare_account_id": "account",
            "cloudflare_api_token": self.apis.token,
            "grafana_token": self.apis.token,
        }
        self.settings = {
            "cloudflare_api_url": f"http://127.0.0.1:{self.apis.port}/cf",
            "grafana_url": f"http://127.0.0.1:{self.apis.port}/grafana",
        }
        self.environment = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.folder),
            "LANG": "en_US.UTF-8",
            "ANSIBLE_NOCOLOR": "1",
            # Prints what each module was given, so a secret that no_log misses fails a test.
            "ANSIBLE_INJECT_INVOCATION": "1",
            "ANSIBLE_ROLES_PATH": str(ROOT / "roles"),
            "AWS_CONFIG_FILE": os.devnull,
            "AWS_SHARED_CREDENTIALS_FILE": os.devnull,
            "AWS_ACCESS_KEY_ID": "fake",
            "AWS_SECRET_ACCESS_KEY": "fake",
            "AWS_ENDPOINT_URL": f"http://127.0.0.1:{self.apis.port}",
            "DOCKER_HOST": f"tcp://127.0.0.1:{self.apis.port}",
            "http_proxy": "http://127.0.0.1:9",
            "https_proxy": "http://127.0.0.1:9",
            "no_proxy": "127.0.0.1",
        }

    def play(self, playbook, *arguments, succeeds=True, **settings):
        """Runs a playbook with -vvv, checks no secret came out, and returns its output."""
        vault = self.folder / "inventory/group_vars/all/vault.yml"
        if self.vault:
            vault.write_text(json.dumps({**self.vault, **self.settings, **settings}))
        else:
            shutil.copy(ROOT / "inventory/group_vars/all/vault.yml.example", vault)
        run = subprocess.run(
            ["ansible-playbook", "-vvv", "-i", str(self.folder / "inventory/hosts.yml"),
             str(ROOT / "playbooks" / playbook), *arguments],
            cwd=ROOT, env=self.environment, capture_output=True, text=True, timeout=300,
        )
        output = run.stdout + run.stderr
        self.assertEqual(run.returncode == 0, succeeds, output[-6000:])
        self.assertNotIn(SECRET, output)
        self.assertNotIn(self.apis.token, output)
        return " ".join(output.split())

    def assert_repeating_changes_nothing(self, playbook, **settings):
        before = len(self.apis.writes)
        self.assertIn("changed=0", self.play(playbook, **settings))
        self.assertEqual(self.apis.writes[before:], [])


class Vault(PlaybookTest):
    def test_the_example_as_it_is_counts_as_empty_everywhere(self):
        self.vault = {}
        for playbook in ("site.yml", "dns.yml", "r2.yml", "grafana.yml", "ssm-write.yml"):
            with self.subTest(playbook):
                self.assertIn("Nothing was changed. ", self.play(playbook, succeeds=False))
        self.assertEqual(self.apis.writes, [])


class Site(PlaybookTest):
    def test_names_what_the_vault_lacks_and_never_connects(self):
        self.vault = {"vps_ip": "..."}
        output = self.play("site.yml", succeeds=False)
        self.assertIn("Nothing was changed. Missing in", output)
        self.assertIn("vps_ip, vps_name, vps_user, github_runner_dir, prometheus_version", output)
        self.assertNotIn("Converge the Keiko VPS", output)


class KeikoBotRole(PlaybookTest):
    CREATED_BY_THE_RELEASE = {
        "Id": "abc",
        "State": {"Status": "running"},
        "Config": {
            "Image": "rukasudev/keiko-bot:v1.0.0",
            "Env": ["APP_VERSION=v1.0.0", f"AWS_SECRET_ACCESS_KEY={SECRET}"],
            "StopTimeout": 30,
        },
        "HostConfig": {
            "PortBindings": {
                "5000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "5000"}],
                "8000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8000"}],
            },
            "Memory": 1610612736,
            "MemorySwap": 1610612736,
            "RestartPolicy": {"Name": "unless-stopped"},
        },
    }

    def check(self, succeeds=True, **changes):
        """Runs the role alone on this machine, on a container with `changes` in its HostConfig."""
        logs = str(self.folder / "logs")
        container = json.loads(json.dumps(self.CREATED_BY_THE_RELEASE))
        container["HostConfig"].update({"Binds": [f"{logs}:/app/logs"], **changes})
        self.apis.container = container if self.apis.container is None else self.apis.container
        playbook = self.folder / "role.yml"
        playbook.write_text(json.dumps(
            [{"hosts": "localhost", "gather_facts": False, "roles": ["keiko_bot"]}]
        ))
        return self.play(playbook, succeeds=succeeds, keiko_bot_logs_dir=logs)

    def test_accepts_the_container_of_the_release(self):
        self.assertIn("failed=0", self.check())
        self.assertTrue((self.folder / "logs").is_dir())
        self.assertIn("changed=0", self.check())
        self.assertEqual(self.apis.writes, [])

    def test_says_what_differs_and_changes_nothing(self):
        output = self.check(
            succeeds=False,
            Memory=0,
            PortBindings={"5000/tcp": [{"HostIp": "", "HostPort": "5000"}]},
        )
        self.assertIn("memory limit: found 0, release.yml sets 1610612736", output)
        self.assertIn("ports: found ['5000/tcp'], release.yml sets ['5000/tcp', '8000/tcp']", output)
        self.assertEqual(self.apis.writes, [])

    def test_says_when_the_bot_is_down(self):
        self.apis.container = {**self.CREATED_BY_THE_RELEASE, "State": {"Status": "exited"}}
        self.assertIn("keiko-bot is exited and nothing here starts it", self.check(succeeds=False))

    def test_does_not_judge_a_version_before_v1(self):
        old = json.loads(json.dumps(self.CREATED_BY_THE_RELEASE))
        old["Config"].update(Image="rukasudev/keiko-bot:v0.9.1", Env=[f"AWS_SECRET={SECRET}"])
        self.apis.container = old
        self.assertIn("runs rukasudev/keiko-bot:v0.9.1, from before v1.0.0", self.check())

    def test_accepts_a_box_without_a_release(self):
        self.apis.container = {}
        self.assertIn("There is no keiko-bot container", self.check())


class Ssm(PlaybookTest):
    VALUES = {"/keiko/loki/url": "https://logs.example", "/keiko/loki/token": SECRET}

    def values(self):
        return {name: one["Value"] for name, one in self.apis.parameters.items()}

    def test_creates_then_keeps_then_replaces_only_what_is_named(self):
        self.play("ssm-write.yml", ssm_values=self.VALUES)
        self.assertEqual(self.values(), self.VALUES)
        self.assertEqual(self.apis.parameters["/keiko/loki/token"]["Type"], "SecureString")
        self.assertEqual(self.apis.parameters["/keiko/loki/url"]["Type"], "String")

        newer = {"/keiko/loki/url": "https://other.example", "/keiko/loki/token": SECRET + "2"}
        self.assert_repeating_changes_nothing("ssm-write.yml", ssm_values=newer)
        self.assertEqual(self.values(), self.VALUES)

        output = self.play(
            "ssm-write.yml", "-e", "ssm_replace=/keiko/loki/token", ssm_values=newer
        )
        self.assertEqual(self.values(), {**self.VALUES, "/keiko/loki/token": SECRET + "2"})
        self.assertIn("left as it was, even if the vault has another value: /keiko/loki/url", output)

    def test_refuses_a_wrong_vault_before_writing(self):
        output = self.play(
            "ssm-write.yml", "-e", "ssm_replace=/keiko/r2/bucket", succeeds=False,
            ssm_values={**self.VALUES, "/keiko/loky/url": "x", "/keiko/loki/user": None,
                        "/keiko/r2/endpoint": "https://{{ cloudflare_account_id }}.example"},
            cloudflare_account_id="...",
        )
        self.assertIn("reads no parameter with this name: /keiko/loky/url", output)
        self.assertIn("without a value; fill it in or delete the line: /keiko/loki/user, /keiko/r2/endpoint", output)
        self.assertIn("without a value in ssm_values: /keiko/r2/bucket", output)
        self.assertIn("ssm_values in the vault is empty", self.play("ssm-write.yml", succeeds=False))
        self.assertEqual(self.apis.writes, [])

    def test_check_reads_names_and_says_what_is_missing(self):
        listed = subprocess.run(
            ["grep", "-oE", "name: /keiko[^,]+, type: [A-Za-z]+, required: true",
             str(ROOT / "inventory/group_vars/all/main.yml")],
            capture_output=True, text=True, check=True,
        ).stdout.splitlines()
        for line in listed:
            name, kind = line.split(", ")[0][6:], line.split(", ")[1][6:]
            self.apis.parameters[name] = {"Name": name, "Type": kind, "Value": SECRET}
        self.apis.parameters["/keiko/openai/api_key"] = {
            "Name": "/keiko/openai/api_key", "Type": "SecureString", "Value": SECRET
        }
        output = self.play("ssm-check.yml")
        self.assertIn("/keiko/loki/url is not in SSM: the bot starts without logs in Grafana", output)
        self.assertIn("read by nothing in v1: /keiko/openai/api_key", output)

        self.apis.parameters["/keiko/webhook/url"]["Type"] = "SecureString"
        del self.apis.parameters["/keiko/mongo/url"]
        output = self.play("ssm-check.yml", succeeds=False)
        self.assertIn("/keiko/webhook/url is a SecureString, main.yml lists it as String", output)
        self.assertIn("The bot does not start without: /keiko/mongo/url", output)
        self.assertEqual(self.apis.writes, [])


class R2(PlaybookTest):
    def days(self, bucket):
        return {
            rule["conditions"]["prefix"]: rule["deleteObjectsTransition"]["condition"]["maxAge"] / DAY
            for rule in self.apis.buckets[bucket]["lifecycle"] if "deleteObjectsTransition" in rule
        }

    def test_creates_the_buckets_once(self):
        self.assertIn("keiko-dev does not exist and is created now", self.play("r2.yml", "--check"))
        self.assertEqual(self.apis.writes, [])

        self.play("r2.yml")
        self.assertEqual(self.days("keiko-prod"), {"logs/": 90, "backups/": 31})
        self.assertEqual(self.days("keiko-dev"), {"logs/": 90, "backups/": 31})
        self.assertIn(ABORT_RULE, self.apis.buckets["keiko-prod"]["lifecycle"])
        lock = self.apis.buckets["keiko-prod"]["lock"][0]
        self.assertEqual((lock["prefix"], lock["condition"]["maxAgeSeconds"]), ("backups/", 30 * DAY))
        self.assertEqual(self.apis.buckets["keiko-dev"]["lock"], [])
        self.assert_repeating_changes_nothing("r2.yml")

    def test_stops_at_a_rule_made_elsewhere(self):
        theirs = {**ABORT_RULE, "id": "all", "deleteObjectsTransition": {
            "condition": {"type": "Age", "maxAge": DAY}}}
        self.apis.buckets["keiko-prod"] = {"lifecycle": [ABORT_RULE, theirs], "lock": []}
        output = self.play("r2.yml", succeeds=False)
        self.assertIn("Nothing was changed. keiko-prod has lifecycle rules made elsewhere: all", output)
        self.assertEqual(self.apis.writes, [])

    def test_goes_on_from_where_it_stopped(self):
        self.apis.fail_on = "keiko-prod/lock"
        output = self.play("r2.yml", succeeds=False)
        self.assertIn("Write the rules that differ:", output)
        self.assertIn("broken", output)
        self.apis.fail_on = None
        self.play("r2.yml")
        self.assertEqual(len(self.apis.buckets["keiko-prod"]["lock"]), 1)

    def test_says_when_the_token_is_refused(self):
        output = self.play("r2.yml", succeeds=False, cloudflare_api_token=SECRET)
        self.assertIn("Look for the buckets: Status code was 403", output)
        self.assertIn("Authentication error", output)


class Grafana(PlaybookTest):
    def setUp(self):
        super().setUp()
        checkout = os.environ.get("KEIKO_BOT_CHECKOUT", str(ROOT.parent / "keiko-bot"))
        if not Path(checkout, "docs/grafana").is_dir():
            self.skipTest("set KEIKO_BOT_CHECKOUT to a keiko-bot checkout with docs/grafana/")
        self.settings.update(
            keiko_bot_checkout=checkout, grafana_prometheus_uid="prom", grafana_loki_uid="logs"
        )

    def test_imports_once_and_repairs_an_edited_rule(self):
        self.play("grafana.yml", "--check")
        self.assertEqual(self.apis.writes, [])

        self.play("grafana.yml")
        stored = json.dumps([self.apis.dashboards, self.apis.rules])
        self.assertEqual(self.apis.dashboards["keiko-launch"]["meta"]["folderUid"], "folder-1")
        self.assertEqual(len(self.apis.rules), 3)
        self.assertNotIn("${", stored)
        self.assertNotIn("__inputs", stored)
        self.assertIn('"legendFormat": "{{outcome}}"', stored)
        self.assert_repeating_changes_nothing("grafana.yml")

        self.apis.rules["keiko-memory"]["for"] = "1h"
        self.assertIn("memory above 1.2 GiB: differs from the file", self.play("grafana.yml"))
        self.assertEqual(self.apis.rules["keiko-memory"]["for"], "15m")
        self.assert_repeating_changes_nothing("grafana.yml")

    def test_uses_the_folder_made_by_hand(self):
        self.apis.folders = [{"uid": "by-hand", "id": 4, "title": "Keiko"}]
        self.play("grafana.yml")
        self.assertEqual(len(self.apis.folders), 1)
        self.assertEqual(self.apis.rules["keiko-memory"]["folderUID"], "by-hand")

    def test_lists_the_data_sources_when_one_is_not_set(self):
        output = self.play("grafana.yml", succeeds=False, grafana_loki_uid="")
        self.assertIn("Nothing was changed. Set grafana_loki_uid in main.yml", output)
        self.assertIn("has Keiko's data: logs", output)
        self.assertEqual(self.apis.writes, [])

    def test_says_when_the_checkout_has_no_files(self):
        output = self.play("grafana.yml", succeeds=False, keiko_bot_checkout="/nowhere")
        self.assertIn("point keiko_bot_checkout at a checkout", output)

    def test_says_when_the_token_is_refused(self):
        output = self.play("grafana.yml", succeeds=False, grafana_token=SECRET)
        self.assertIn("List the data sources: Status code was 403", output)


class Dns(PlaybookTest):
    def setUp(self):
        """The module has no setting for its address, so a copy of it points at the fake."""
        super().setUp()
        page = subprocess.run(
            ["ansible-doc", "community.general.cloudflare_dns"],
            env=self.environment, capture_output=True, text=True, check=True,
        ).stdout
        copy = self.folder / "collections/ansible_collections/community/general/plugins/modules"
        copy.mkdir(parents=True)
        source = Path(re.search(r"\((/.+\.py)\)", page).group(1)).read_text()
        real = "https://api.cloudflare.com/client/v4"
        self.assertEqual(source.count(f'"{real}"'), 1)
        fake = self.settings["cloudflare_api_url"]
        (copy / "cloudflare_dns.py").write_text(source.replace(f'"{real}"', f'"{fake}"'))
        self.environment["ANSIBLE_COLLECTIONS_PATH"] = str(self.folder / "collections")

    def test_writes_every_record_once_and_drops_an_old_address(self):
        self.apis.records = [{"id": "old", "type": "A", "name": "api.keikobot.com",
                              "content": "198.51.100.1", "ttl": 1, "proxied": False,
                              "comment": None, "tags": []}]
        self.play("dns.yml")
        self.assertEqual(
            sorted((one["name"], one["type"]) for one in self.apis.records),
            [("api.keikobot.com", "A"), ("dashboard.keikobot.com", "CNAME"),
             ("keikobot.com", "A"), ("keikobot.com", "TXT"), ("www.keikobot.com", "CNAME")],
        )
        self.assertNotIn("198.51.100.1", json.dumps(self.apis.records))
        self.assert_repeating_changes_nothing("dns.yml")


if __name__ == "__main__":
    unittest.main()
