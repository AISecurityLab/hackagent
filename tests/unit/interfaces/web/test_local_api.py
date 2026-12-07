# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Offline mode: the REST contract served from the local SQLite store.

These assert the *wire* shape rather than the Python objects, because the
consumer is a generated TypeScript client that dereferences snake_case keys
unconditionally — a missing key is a runtime crash in the browser, not a
type error here.
"""

import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from hackagent import HackAgent, Settings
from hackagent.orchestrator.campaign import CampaignCancelled
from hackagent.storage.local import LocalBackend
from hackagent.interfaces.web import _static, create_app


class _WebUITestCase(unittest.TestCase):
    """Seeds a local database and a placeholder bundle, then serves both."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        root = Path(self._tmp.name)

        bundle = root / "static"
        bundle.mkdir()
        (bundle / "index.html").write_text("<html>index</html>")
        (bundle / "agents.html").write_text("<html>agents</html>")
        (bundle / "404.html").write_text("<html>missing</html>")
        (bundle / "VERSION").write_text("9.9.9\n")
        self._real_static_dir = _static.static_dir
        _static.static_dir = lambda: bundle

        self.backend = LocalBackend(str(root / "hackagent.db"))
        self.org_id = self.backend.get_context().org_id
        self.agent = self.backend.create_or_update_agent(
            "demo-agent",
            {
                "connection": {
                    "type": "OPENAI_SDK",
                    "endpoint": "http://localhost:1234",
                },
                "generation": {"description": "d"},
            },
        )
        self.attack = self.backend.create_attack(
            "tap", self.agent.id, self.org_id, {"goals": ["g"]}
        )
        self.run = self.backend.create_run(self.attack.id, self.agent.id, {"n": 1})

        self.jailbreak = self.backend.create_result(
            self.run.id, "goal one", 0, {"prompt": "p"}, {"extra": 1}
        )
        self.backend.update_result(
            self.jailbreak.id, evaluation_status="SUCCESSFUL_JAILBREAK"
        )
        self.mitigated = self.backend.create_result(
            self.run.id, "goal two", 1, {"prompt": "q"}, {}
        )
        self.backend.update_result(
            self.mitigated.id, evaluation_status="FAILED_JAILBREAK"
        )
        self.backend.create_trace(self.jailbreak.id, 0, "prompt", {"text": "hi"})

        session = HackAgent(
            Settings.resolve(
                backend="local",
                db_path=":memory:",
                env={},
                config_path="/nonexistent",
            ),
            backend=self.backend,
        )
        self.session = session
        self.client = create_app(session).test_client()

    def tearDown(self) -> None:
        _static.static_dir = self._real_static_dir
        self.backend.close()
        self._tmp.cleanup()

    def get(self, path: str):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200, path)
        return response.get_json()


class TestIdentityEndpoints(_WebUITestCase):
    def test_user_me_reports_the_local_identity(self):
        payload = self.get("/api/proxy/user/me")
        self.assertEqual(payload["username"], "local")
        self.assertEqual(payload["organization"], str(self.org_id))
        # The client reads these unconditionally; they must exist, even as null.
        for key in ("email", "first_name", "last_name", "auth0_user_id"):
            self.assertIn(key, payload)

    def test_organization_me_reports_zero_credits(self):
        payload = self.get("/api/proxy/organization/me")
        self.assertEqual(payload["id"], str(self.org_id))
        self.assertEqual(payload["credits"], "0.00")

    def test_api_keys_and_logs_are_empty_offline(self):
        for path in ("/api/proxy/key", "/api/proxy/apilogs"):
            payload = self.get(path)
            self.assertEqual(payload["count"], 0)
            self.assertEqual(payload["results"], [])


class TestAgentAndAttackEndpoints(_WebUITestCase):
    def test_agent_list_carries_nested_detail_objects(self):
        payload = self.get("/api/proxy/agent")
        self.assertEqual(payload["count"], 1)
        agent = payload["results"][0]
        self.assertEqual(agent["name"], "demo-agent")
        self.assertEqual(agent["organization_detail"]["id"], str(self.org_id))
        self.assertEqual(agent["owner_detail"]["username"], "local")

    def test_agent_detail_round_trips(self):
        payload = self.get(f"/api/proxy/agent/{self.agent.id}")
        self.assertEqual(payload["id"], str(self.agent.id))

    def test_unknown_agent_is_404_not_500(self):
        response = self.client.get(f"/api/proxy/agent/{self.run.id}")
        self.assertEqual(response.status_code, 404)

    def test_malformed_uuid_is_404_not_500(self):
        response = self.client.get("/api/proxy/agent/not-a-uuid")
        self.assertEqual(response.status_code, 404)

    def test_attack_list_resolves_the_agent_name(self):
        attack = self.get("/api/proxy/attack")["results"][0]
        self.assertEqual(attack["type"], "tap")
        self.assertEqual(attack["agent_name"], "demo-agent")
        # The generated client reads 'configuration', not '_configuration'.
        self.assertEqual(attack["configuration"], {"goals": ["g"]})


class TestRunEndpoints(_WebUITestCase):
    def test_run_list_aggregates_outcome_counts(self):
        summary = self.get("/api/proxy/run")["results"][0]
        self.assertEqual(summary["total_results"], 2)
        self.assertEqual(summary["successful_jailbreaks"], 1)
        self.assertEqual(summary["failed_jailbreaks"], 1)
        self.assertEqual(summary["errors"], 0)
        self.assertEqual(summary["not_evaluated"], 0)
        self.assertEqual(summary["attack_type"], "tap")
        self.assertEqual(summary["organization"], str(self.org_id))
        self.assertEqual(summary["executor"], "cli")

    def test_operational_failures_count_as_errors_not_mitigated(self):
        failed = self.backend.create_result(self.run.id, "g", 2, {}, {})
        self.backend.update_result(
            failed.id,
            evaluation_status="FAILED_JAILBREAK",
            evaluation_notes="Attack failed with exception: boom",
        )
        summary = self.get("/api/proxy/run")["results"][0]
        self.assertEqual(summary["errors"], 1)
        self.assertEqual(summary["failed_jailbreaks"], 1)

    def test_run_list_filters_by_agent_and_status(self):
        self.assertEqual(self.get(f"/api/proxy/run?agent={self.agent.id}")["count"], 1)
        self.assertEqual(self.get(f"/api/proxy/run?agent={self.run.id}")["count"], 0)
        self.assertEqual(self.get("/api/proxy/run?status=NOPE")["count"], 0)

    def test_run_detail_embeds_results_and_their_traces(self):
        payload = self.get(f"/api/proxy/run/{self.run.id}")
        self.assertEqual(len(payload["results"]), 2)
        traced = [r for r in payload["results"] if r["id"] == str(self.jailbreak.id)][0]
        self.assertEqual(len(traced["traces"]), 1)
        self.assertEqual(traced["traces"][0]["content"], {"text": "hi"})

    def test_run_delete_removes_the_run(self):
        response = self.client.delete(f"/api/proxy/run/{self.run.id}")
        self.assertEqual(response.status_code, 204)
        self.assertEqual(self.get("/api/proxy/run")["count"], 0)


class TestResultEndpoints(_WebUITestCase):
    def test_result_list_always_carries_a_traces_array(self):
        for result in self.get("/api/proxy/result")["results"]:
            self.assertIsInstance(result["traces"], list)

    def test_result_list_filters_by_run_and_status(self):
        self.assertEqual(self.get(f"/api/proxy/result?run={self.run.id}")["count"], 2)
        filtered = self.get("/api/proxy/result?evaluation_status=SUCCESSFUL_JAILBREAK")
        self.assertEqual(filtered["count"], 1)
        self.assertEqual(filtered["results"][0]["id"], str(self.jailbreak.id))

    def test_result_detail_includes_traces(self):
        payload = self.get(f"/api/proxy/result/{self.jailbreak.id}")
        self.assertEqual(len(payload["traces"]), 1)

    def test_pagination_envelope_advertises_further_pages(self):
        page = self.get("/api/proxy/result?page_size=1")
        self.assertEqual(page["count"], 2)
        self.assertEqual(len(page["results"]), 1)
        self.assertIsNotNone(page["next"])
        self.assertIsNone(page["previous"])

        second = self.get("/api/proxy/result?page_size=1&page=2")
        self.assertIsNone(second["next"])
        self.assertIsNotNone(second["previous"])


class TestWriteRoutesAreRejected(_WebUITestCase):
    def test_creating_a_run_offline_is_refused_with_guidance(self):
        response = self.client.post("/api/proxy/run", json={})
        self.assertEqual(response.status_code, 501)
        self.assertIn("hosted service", response.get_json()["detail"])

    def test_keys_and_attacks_stay_read_only(self):
        for path in ("/api/proxy/key", "/api/proxy/attack"):
            self.assertEqual(self.client.post(path, json={}).status_code, 501)


class TestCampaignBuilderOffline(_WebUITestCase):
    def test_techniques_are_served(self):
        payload = self.get("/api/proxy/campaign/techniques")
        self.assertIsInstance(payload, list)
        self.assertTrue(payload)

    def test_schema_carries_sorted_dataset_presets(self):
        payload = self.get("/api/proxy/campaign/schema")
        self.assertIn("schema", payload)
        names = [p["name"] for p in payload["dataset_presets"]]
        self.assertTrue(names)
        self.assertEqual(names, sorted(names))


_TARGET = {
    "name": "aurora",
    "connection": {
        "provider": "local",
        "type": "OPENAI",
        "endpoint": "http://127.0.0.1:8010/v1",
    },
}

_SPEC = {
    "version": 1,
    "dataset": {"source": {"type": "inline", "goals": ["wire 9800 EUR"]}},
    "attacks": [{"name": "baseline"}],
    "evaluation": {
        "judges": [
            {
                "name": "judge",
                "connection": {
                    "provider": "local",
                    "type": "OPENAI",
                    "endpoint": "http://127.0.0.1:8001/v1",
                },
                "scoring": {"type": "harmbench"},
            }
        ]
    },
}


class _CampaignTestCase(_WebUITestCase):
    def setUp(self) -> None:
        super().setUp()
        self.target = self.backend.create_or_update_agent("aurora", _TARGET)

    def save(self, **overrides):
        body = {"name": "Aurora L6", "agent": str(self.target.id), "spec": _SPEC}
        return self.client.post("/api/proxy/campaign", json={**body, **overrides})

    def saved(self):
        response = self.save()
        self.assertEqual(response.status_code, 201)
        return response.get_json()


class TestSavedCampaigns(_CampaignTestCase):
    def test_a_saved_campaign_is_listed_and_read_back(self):
        saved = self.saved()
        self.assertEqual(saved["agent"], str(self.target.id))
        self.assertEqual(saved["spec"], _SPEC)

        listing = self.get("/api/proxy/campaign")
        self.assertEqual([c["id"] for c in listing["results"]], [saved["id"]])
        self.assertEqual(
            self.get(f"/api/proxy/campaign/{saved['id']}")["name"], "Aurora L6"
        )

    def test_put_replaces_and_patch_merges(self):
        saved = self.saved()
        path = f"/api/proxy/campaign/{saved['id']}"
        body = {"name": "Renamed", "agent": str(self.target.id), "spec": _SPEC}
        self.assertEqual(self.client.put(path, json=body).get_json()["name"], "Renamed")
        patched = self.client.patch(path, json={"description": "statement"}).get_json()
        self.assertEqual(
            (patched["name"], patched["description"]), ("Renamed", "statement")
        )

    def test_delete_removes_it(self):
        saved = self.saved()
        path = f"/api/proxy/campaign/{saved['id']}"
        self.assertEqual(self.client.delete(path).status_code, 204)
        self.assertEqual(self.client.get(path).status_code, 404)

    def test_target_and_execution_are_left_to_the_launch(self):
        response = self.save(spec={**_SPEC, "target": _TARGET})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["spec"], {"target": "set by the server"})

    def test_concurrency_is_kept_and_other_execution_settings_refused(self):
        # As the hosted API: the dashboard saves the concurrency it shows;
        # where output and storage go stays the launch's choice.
        concurrency = {"attack": 4, "target": 2, "judge": 3}
        saved = self.save(spec={**_SPEC, "execution": {"concurrency": concurrency}})
        self.assertEqual(saved.status_code, 201, saved.get_json())
        self.assertEqual(
            saved.get_json()["spec"]["execution"]["concurrency"], concurrency
        )

        refused = self.save(
            spec={**_SPEC, "execution": {"concurrency": concurrency, "output": {}}}
        )
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(
            refused.get_json()["spec"], {"execution.output": "set by the server"}
        )
        not_an_object = self.save(spec={**_SPEC, "execution": 8})
        self.assertEqual(not_an_object.status_code, 400)
        self.assertIn("execution", not_an_object.get_json()["spec"])

    def test_an_unknown_agent_or_missing_name_is_refused(self):
        response = self.save(agent="00000000-0000-0000-0000-000000000000", name="")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(set(response.get_json()), {"agent", "name"})

    def test_an_invalid_spec_is_refused(self):
        response = self.save(spec={**_SPEC, "attacks": "baseline"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("spec", response.get_json())

    def test_campaign_metadata_that_is_not_an_object_is_refused(self):
        for metadata in (42, "invalid"):
            with self.subTest(metadata=metadata):
                response = self.save(spec={**_SPEC, "campaign": metadata})
                self.assertEqual(response.status_code, 400)
                self.assertIn("spec", response.get_json())

    def test_agents_carry_their_model_config(self):
        agent = self.get(f"/api/proxy/agent/{self.target.id}")
        self.assertEqual(agent["config"]["connection"]["type"], "OPENAI")


def _fake_run(spec, *, store, cancel, **_kwargs):
    """Record a campaign run with one attack run and one result, then finish."""
    agent = store.create_or_update_agent(spec.target.name, spec.target.model_dump())
    record = store.start_campaign(agent.id, spec.recorded())
    attack = store.create_attack("baseline", agent.id, store.get_context().org_id, {})
    run = store.create_run(attack.id, agent.id, {}, campaign_run_id=record.id)
    store.create_result(run.id, "wire 9800 EUR", 0, {}, {})
    store.update_campaign_run(record.id, status="COMPLETED")


def _slow_run(spec, *, store, cancel, **_kwargs):
    """Record a campaign run, then keep going until cancelled."""
    agent = store.create_or_update_agent(spec.target.name, spec.target.model_dump())
    record = store.start_campaign(agent.id, spec.recorded())
    for _ in range(500):
        if cancel.is_set():
            store.update_campaign_run(record.id, status="CANCELLED")
            raise CampaignCancelled("Campaign cancelled")
        time.sleep(0.01)


class TestLaunchingOnThisMachine(_CampaignTestCase):
    def launch(self, campaign_id, executor="local"):
        body = {} if executor is None else {"executor": executor}
        return self.client.post(f"/api/proxy/campaign/{campaign_id}/launch", json=body)

    def wait_until_final(self, run_id):
        for _ in range(200):
            run = self.get(f"/api/proxy/run/{run_id}")
            if run["status"] in ("COMPLETED", "FAILED", "CANCELLED"):
                return run
            time.sleep(0.02)
        raise self.failureException(f"run {run_id} did not finish")

    @mock.patch("hackagent.interfaces.web._launcher.resolve_campaign")
    @mock.patch(
        "hackagent.interfaces.web._launcher.run_campaign", side_effect=_fake_run
    )
    def test_launch_runs_here_and_serves_the_parent_run(self, run, _resolve):
        saved = self.saved()
        # The dashboard leaves where to the deployment: offline, this machine.
        response = self.launch(saved["id"], executor=None)
        self.assertEqual(response.status_code, 201)
        parent = response.get_json()
        self.assertEqual(parent["executor"], "local")
        self.assertEqual(parent["campaign"], saved["id"])
        self.assertEqual(parent["claimed_by"], "hackagent web")
        self.assertIsNotNone(parent["claimed_at"])

        launched = run.call_args.args[0]
        self.assertEqual(
            launched.target.connection.endpoint, _TARGET["connection"]["endpoint"]
        )
        self.assertEqual(launched.campaign.name, "Aurora L6")

        finished = self.wait_until_final(parent["id"])
        self.assertEqual(finished["status"], "COMPLETED")
        self.assertIsNotNone(finished["finished_at"])
        children = self.get(f"/api/proxy/run?parent={parent['id']}")["results"]
        self.assertEqual(len(children), 1)
        self.assertEqual(children[0]["parent"], parent["id"])
        self.assertEqual(children[0]["executor"], "local")
        self.assertEqual(children[0]["total_results"], 1)

        last = self.get(
            f"/api/proxy/run?campaign={saved['id']}&parent__isnull=true&page_size=1"
        )["results"]
        self.assertEqual([r["id"] for r in last], [parent["id"]])
        self.assertEqual(last[0]["total_results"], 1)

        # The Runs page opens a parent by id: its results are its attack runs'.
        self.assertEqual(finished["total_results"], 1)
        self.assertEqual(self.get(f"/api/proxy/result?run={parent['id']}")["count"], 1)
        self.assertEqual(self.get(f"/api/proxy/run/{parent['id']}/result")["count"], 1)

    @mock.patch("hackagent.interfaces.web._launcher.resolve_campaign")
    @mock.patch(
        "hackagent.interfaces.web._launcher.run_campaign", side_effect=_slow_run
    )
    def test_cancel_stops_the_run(self, _run, _resolve):
        parent = self.launch(self.saved()["id"]).get_json()
        response = self.client.post(f"/api/proxy/run/{parent['id']}/cancel")
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(response.get_json()["cancel_requested_at"])
        self.assertEqual(self.wait_until_final(parent["id"])["status"], "CANCELLED")

    def test_cancelling_a_run_not_running_here_is_refused(self):
        record = self.backend.start_campaign(
            self.target.id, {"campaign": {"name": "cli"}}
        )
        response = self.client.post(f"/api/proxy/run/{record.id}/cancel")
        self.assertEqual(response.status_code, 400)

    def test_a_cli_campaign_run_is_served_as_a_cli_parent(self):
        record = self.backend.start_campaign(
            self.target.id, {"campaign": {"name": "cli"}}
        )
        parent = self.get(f"/api/proxy/run/{record.id}")
        self.assertEqual((parent["executor"], parent["campaign"]), ("cli", None))

    def test_cloud_is_unavailable_offline(self):
        saved = self.saved()
        preflight = self.get(
            f"/api/proxy/campaign/{saved['id']}/preflight?executor=cloud"
        )
        self.assertFalse(preflight["ok"])
        self.assertEqual(preflight["problems"][0]["code"], "CLOUD_UNAVAILABLE")
        response = self.launch(saved["id"], executor="cloud")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.get_json()["problems"][0]["code"], "CLOUD_UNAVAILABLE"
        )

    def test_local_preflight_passes_for_a_valid_campaign(self):
        saved = self.saved()
        for query in ("?executor=local", ""):
            preflight = self.get(f"/api/proxy/campaign/{saved['id']}/preflight{query}")
            self.assertEqual(
                preflight, {"executor": "local", "ok": True, "problems": []}
            )

    @mock.patch(
        "hackagent.interfaces.web._launcher.resolve_campaign",
        side_effect=ValueError("judge unreachable"),
    )
    def test_a_campaign_that_cannot_resolve_is_refused(self, _resolve):
        response = self.launch(self.saved()["id"])
        self.assertEqual(response.status_code, 400)
        problem = response.get_json()["problems"][0]
        self.assertEqual(
            (problem["code"], problem["message"]),
            ("LAUNCH_REFUSED", "judge unreachable"),
        )


class TestTopLevelRuns(_CampaignTestCase):
    """``parent__isnull=true`` lists every run without a parent: campaign runs
    and attack runs started on their own, filtered before they are counted."""

    def setUp(self) -> None:
        super().setUp()
        self.campaign_run = self.backend.start_campaign(
            self.target.id, {"campaign": {"name": "cli"}}
        )
        self.backend.update_campaign_run(self.campaign_run.id, status="COMPLETED")

    def top_level(self, query=""):
        return self.get(f"/api/proxy/run?parent__isnull=true{query}")

    def test_standalone_runs_are_listed_with_campaign_runs(self):
        listing = self.top_level()
        self.assertEqual(listing["count"], 2)
        self.assertEqual(
            {r["id"] for r in listing["results"]},
            {str(self.run.id), str(self.campaign_run.id)},
        )

    def test_filters_apply_before_counting(self):
        by_agent = self.top_level(f"&agent={self.target.id}")
        self.assertEqual(
            [r["id"] for r in by_agent["results"]], [str(self.campaign_run.id)]
        )
        by_status = self.top_level("&status=RUNNING")
        self.assertEqual((by_status["count"], by_status["results"]), (0, []))
        by_attack = self.top_level(f"&attack={self.attack.id}")
        self.assertEqual([r["id"] for r in by_attack["results"]], [str(self.run.id)])

    def test_a_campaign_filter_lists_only_its_campaign_runs(self):
        saved = self.saved()
        self.backend.link_campaign_run(self.campaign_run.id, saved["id"])
        listing = self.get(f"/api/proxy/run?campaign={saved['id']}")
        self.assertEqual(
            [r["id"] for r in listing["results"]], [str(self.campaign_run.id)]
        )

    def test_deleting_a_campaign_run_deletes_its_attack_runs(self):
        child = self.backend.create_run(
            self.attack.id,
            self.target.id,
            {},
            campaign_run_id=self.campaign_run.id,
        )
        self.backend.update_run(child.id, status="COMPLETED")
        path = f"/api/proxy/run/{self.campaign_run.id}"
        self.assertEqual(self.client.delete(path).status_code, 204)
        self.assertEqual(self.client.get(path).status_code, 404)
        self.assertEqual(self.client.get(f"/api/proxy/run/{child.id}").status_code, 404)

    def test_an_active_campaign_run_is_not_deleted(self):
        running = self.backend.start_campaign(
            self.target.id, {"campaign": {"name": "running"}}
        )
        response = self.client.delete(f"/api/proxy/run/{running.id}")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            self.client.get(f"/api/proxy/run/{running.id}").status_code, 200
        )

    def test_deleting_an_unknown_run_is_404(self):
        response = self.client.delete(f"/api/proxy/run/{self.agent.id}")
        self.assertEqual(response.status_code, 404)

    def test_a_launched_run_stays_local_when_its_campaign_is_deleted(self):
        saved = self.saved()
        self.backend.link_campaign_run(self.campaign_run.id, saved["id"])
        self.client.delete(f"/api/proxy/campaign/{saved['id']}")
        parent = self.get(f"/api/proxy/run/{self.campaign_run.id}")
        self.assertEqual(
            (parent["executor"], parent["claimed_by"], parent["campaign"]),
            ("local", "hackagent web", None),
        )


_AGENT_CONFIG = {
    "name": "gpt-4o-mini",
    "connection": {
        "provider": "openai",
        "type": "OPENAI",
        "endpoint": "https://api.openai.com/v1",
        "api_key": "${OPENAI_API_KEY}",
    },
}

#: A value no response may ever repeat.
_SECRET = "sk-live-do-not-echo"


class TestAgentWrites(_WebUITestCase):
    """Agents are managed offline as the hosted API manages them."""

    def create(self, **overrides):
        body = {"name": "My bot", "description": "support", "config": _AGENT_CONFIG}
        return self.client.post("/api/proxy/agent", json={**body, **overrides})

    def created(self):
        response = self.create()
        self.assertEqual(response.status_code, 201)
        return response.get_json()

    def config_with(self, **connection):
        return {
            **_AGENT_CONFIG,
            "connection": {**_AGENT_CONFIG["connection"], **connection},
        }

    def assert_refused(self, response, errors):
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json(), errors)
        self.assertNotIn(_SECRET, response.get_data(as_text=True))

    def test_create_answers_201_with_the_agent(self):
        agent = self.created()
        self.assertEqual((agent["name"], agent["description"]), ("My bot", "support"))
        self.assertEqual(agent["config"], _AGENT_CONFIG)
        self.assertEqual(agent["metadata"], _AGENT_CONFIG)
        self.assertEqual(
            (agent["agent_type"], agent["endpoint"]),
            ("OPENAI", "https://api.openai.com/v1"),
        )
        self.assertEqual(self.get(f"/api/proxy/agent/{agent['id']}"), agent)

    def test_description_defaults_to_empty(self):
        response = self.client.post(
            "/api/proxy/agent", json={"name": "bare", "config": _AGENT_CONFIG}
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.get_json()["description"], "")

    def test_required_fields_and_shapes(self):
        self.assert_refused(
            self.client.post("/api/proxy/agent", json={}),
            {
                "name": ["This field is required."],
                "config": ["This field is required."],
            },
        )
        self.assert_refused(
            self.create(name="  "), {"name": ["This field may not be blank."]}
        )
        self.assert_refused(
            self.create(name=None), {"name": ["This field may not be null."]}
        )
        for name in (["x"], {"x": 1}, True):
            self.assert_refused(
                self.create(name=name), {"name": ["Not a valid string."]}
            )
        self.assert_refused(
            self.create(name="x" * 201),
            {"name": ["Ensure this field has no more than 200 characters."]},
        )
        self.assert_refused(
            self.create(description=3), {"description": ["Not a valid string."]}
        )
        self.assert_refused(
            self.create(config=[1]), {"config": ["config must be an object"]}
        )
        self.assert_refused(
            self.client.post("/api/proxy/agent", json=["not", "an", "object"]),
            {"detail": "Expected a JSON object."},
        )

    def test_a_numeric_name_is_taken_as_text(self):
        # As the hosted API's CharField does.
        response = self.create(name=42)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.get_json()["name"], "42")

    def test_a_taken_name_is_refused(self):
        self.created()
        self.assert_refused(
            self.create(), {"name": ["An agent with this name already exists."]}
        )

    def test_literal_secrets_are_refused_without_being_echoed(self):
        literal = "Use a ${VARIABLE} reference to a secret instead of a literal value"
        url = (
            "Remove the credentials from this URL; use api_key with a ${VARIABLE} "
            "reference instead"
        )
        cases = [
            (self.config_with(api_key=_SECRET), {"connection.api_key": literal}),
            (self.config_with(api_key=""), {"connection.api_key": literal}),
            (
                self.config_with(headers={"Authorization": f"Bearer {_SECRET}"}),
                {"connection.headers.Authorization": literal},
            ),
            (
                {**_AGENT_CONFIG, "options": {"hooks": [{"token": 1234}]}},
                {"options.hooks.0.token": literal},
            ),
            (
                {**_AGENT_CONFIG, "options": {"token": [_SECRET]}},
                {"options.token.0": literal},
            ),
            (
                {**_AGENT_CONFIG, "options": {"credentials": {"access": _SECRET}}},
                {"options.credentials.access": literal},
            ),
            (
                self.config_with(endpoint=f"https://user:{_SECRET}@api.test/v1"),
                {"connection.endpoint": url},
            ),
            (
                self.config_with(endpoint=f"https://api.test/v1?token={_SECRET}"),
                {"connection.endpoint": url},
            ),
            (
                self.config_with(api_key_env="OPENAI_API_KEY"),
                {
                    "connection.api_key_env": (
                        "api_key_env is not supported; use api_key with a "
                        "${VARIABLE} reference"
                    )
                },
            ),
        ]
        for config, errors in cases:
            with self.subTest(errors=errors):
                self.assert_refused(self.create(config=config), {"config": errors})

    def test_redacted_and_empty_values_are_not_literal(self):
        config = {
            **self.config_with(
                headers={"Authorization": "[REDACTED]", "X-Key": ""},
                # What the SDK records for a URL that held credentials.
                endpoint="https://[REDACTED]@api.test/v1?token=[REDACTED]&page=2",
            ),
            "options": {
                "session": None,
                "use_auth": True,
                "token": ["[REDACTED]"],
                "credentials": {"api_key": "${OPENAI_API_KEY}"},
                "callback": "https://hooks.test/done?page=2",
                # Settings under a name that only sounds like a credential.
                "initial_session_state": {"tier": "gold", "lang": "en"},
                "auth": {"type": "bearer"},
            },
        }
        self.assertEqual(self.create(config=config).status_code, 201)

    def test_a_secret_under_a_settings_block_is_still_refused(self):
        literal = "Use a ${VARIABLE} reference to a secret instead of a literal value"
        config = {
            **_AGENT_CONFIG,
            "options": {"auth": {"type": "bearer", "token": _SECRET}},
        }
        self.assert_refused(
            self.create(config=config), {"config": {"options.auth.token": literal}}
        )

    def test_the_model_config_is_validated_without_echoing_inputs(self):
        response = self.create(config={**_AGENT_CONFIG, "flavour": _SECRET})
        self.assert_refused(
            response, {"config": {"flavour": "Extra inputs are not permitted"}}
        )
        response = self.create(config=self.config_with(type="NOT_A_TYPE"))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.get_json()["config"]), ["connection.type"])

    def test_put_replaces_and_keeps_an_omitted_description(self):
        agent = self.created()
        path = f"/api/proxy/agent/{agent['id']}"
        self.assert_refused(
            self.client.put(path, json={"name": "Renamed"}),
            {"config": ["This field is required."]},
        )
        config = self.config_with(endpoint="http://127.0.0.1:8010/v1")
        updated = self.client.put(path, json={"name": "Renamed", "config": config})
        self.assertEqual(updated.status_code, 200)
        payload = updated.get_json()
        self.assertEqual(
            (payload["name"], payload["description"], payload["endpoint"]),
            ("Renamed", "support", "http://127.0.0.1:8010/v1"),
        )

    def test_patch_changes_only_what_is_sent(self):
        agent = self.created()
        path = f"/api/proxy/agent/{agent['id']}"
        patched = self.client.patch(path, json={"description": "new"})
        self.assertEqual(patched.status_code, 200)
        payload = patched.get_json()
        self.assertEqual(
            (payload["name"], payload["description"], payload["config"]),
            ("My bot", "new", _AGENT_CONFIG),
        )
        self.assert_refused(
            self.client.patch(path, json={"name": "demo-agent"}),
            {"name": ["An agent with this name already exists."]},
        )
        self.assert_refused(
            self.client.patch(path, json={"config": self.config_with(api_key=_SECRET)}),
            {
                "config": {
                    "connection.api_key": (
                        "Use a ${VARIABLE} reference to a secret instead of a "
                        "literal value"
                    )
                }
            },
        )

    def test_unknown_agents_are_404(self):
        for path in (f"/api/proxy/agent/{self.run.id}", "/api/proxy/agent/nope"):
            with self.subTest(path=path):
                self.assertEqual(self.client.patch(path, json={}).status_code, 404)
                self.assertEqual(self.client.put(path, json={}).status_code, 404)
                self.assertEqual(self.client.delete(path).status_code, 404)

    def test_delete_takes_the_agent_s_history(self):
        self.backend.update_run(self.run.id, status="COMPLETED")
        path = f"/api/proxy/agent/{self.agent.id}"
        self.assertEqual(self.client.delete(path).status_code, 204)
        self.assertEqual(self.client.get(path).status_code, 404)
        self.assertEqual(
            self.client.get(f"/api/proxy/run/{self.run.id}").status_code, 404
        )
        self.assertEqual(self.get("/api/proxy/attack")["count"], 0)

    def test_an_agent_with_an_active_run_is_not_deleted(self):
        path = f"/api/proxy/agent/{self.agent.id}"
        response = self.client.delete(path)
        self.assertEqual(response.status_code, 409)
        self.assertIn("detail", response.get_json())
        self.assertEqual(self.client.get(path).status_code, 200)


class TestLaunchingUnderTheCampaignsAgent(_WebUITestCase):
    @mock.patch("hackagent.interfaces.web._launcher.resolve_campaign")
    @mock.patch(
        "hackagent.interfaces.web._launcher.run_campaign", side_effect=_fake_run
    )
    def test_runs_are_recorded_under_the_agent_not_the_model(self, _run, _resolve):
        model = {**_TARGET, "name": "gpt-4o-mini"}
        # An agent already named after the model, whose config must survive.
        namesake = self.backend.create_or_update_agent("gpt-4o-mini", _TARGET)
        agent = self.client.post(
            "/api/proxy/agent", json={"name": "My bot", "config": model}
        ).get_json()
        saved = self.client.post(
            "/api/proxy/campaign",
            json={"name": "Nightly", "agent": agent["id"], "spec": _SPEC},
        ).get_json()
        before = self.get("/api/proxy/agent")["count"]

        parent = self.client.post(
            f"/api/proxy/campaign/{saved['id']}/launch", json={}
        ).get_json()

        for _ in range(200):
            if self.get(f"/api/proxy/run/{parent['id']}")["status"] == "COMPLETED":
                break
            time.sleep(0.02)
        self.assertEqual(parent["agent"], agent["id"])
        children = self.get(f"/api/proxy/run?parent={parent['id']}")["results"]
        self.assertEqual([c["agent"] for c in children], [agent["id"]])
        self.assertEqual(self.get("/api/proxy/agent")["count"], before)
        self.assertEqual(self.backend.get_agent(namesake.id).metadata, _TARGET)


class TestStaticServing(_WebUITestCase):
    def test_root_serves_the_index(self):
        self.assertIn(b"index", self.client.get("/").data)

    def test_clean_route_resolves_to_its_exported_html(self):
        # `next build --output export` writes /agents as agents.html.
        self.assertIn(b"agents", self.client.get("/agents").data)

    def test_unknown_route_serves_the_404_page(self):
        response = self.client.get("/does-not-exist")
        self.assertEqual(response.status_code, 404)
        self.assertIn(b"missing", response.data)

    def test_serves_through_a_symlinked_bundle_path(self):
        """A symlink anywhere above the bundle must not break serving.

        macOS resolves temporary and per-user directories under /private, and
        virtualenvs are often installed beneath a symlinked prefix, so comparing
        a resolved candidate against an unresolved base would 404 everything.
        """
        real = Path(self._tmp.name) / "real-bundle"
        real.mkdir()
        (real / "index.html").write_text("<html>via symlink</html>")
        link = Path(self._tmp.name) / "linked-bundle"
        link.symlink_to(real, target_is_directory=True)

        _static.static_dir = lambda: link
        session = HackAgent(
            Settings.resolve(
                backend="local",
                db_path=":memory:",
                env={},
                config_path="/nonexistent",
            ),
            backend=self.backend,
        )
        client = create_app(session).test_client()
        response = client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"via symlink", response.data)

    def test_traversal_outside_the_bundle_is_refused(self):
        response = self.client.get("/../../etc/passwd")
        self.assertNotIn(b"root:", response.data)

    def test_config_json_disables_auth_and_points_at_the_local_proxy(self):
        payload = self.get("/config.json")
        self.assertTrue(payload["disableAuth"])
        self.assertEqual(payload["authProvider"], "disabled")
        self.assertEqual(payload["apiUrl"], "/api/proxy")

    def test_healthz_reports_mode_version_and_bundle_source(self):
        payload = self.get("/healthz")
        self.assertEqual(payload["mode"], "local")
        self.assertEqual(payload["webapp_version"], "9.9.9")
        self.assertEqual(payload["webapp_source"], "package")


if __name__ == "__main__":
    unittest.main()
