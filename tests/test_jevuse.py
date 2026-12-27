"""Offline protocol and CLI coverage for the standalone Jev adapter."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from jevdive import cli, jevuse as jev


class FakeBackend:
    name = "fake"

    def __init__(self, response=None, *, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def judge(self, state, questions, model):
        self.calls.append((state, questions, model))
        if self.error is not None:
            raise self.error
        return self.response


class ProtocolTests(unittest.TestCase):
    def test_question_builders(self):
        criteria = {"true": "all green", "false": "a failure"}
        self.assertEqual(jev.check("Passed?"), {"type": "noul", "question": "Passed?"})
        self.assertEqual(jev.check("Passed?", criteria)["criteria"], criteria)
        for options in (["ship", "hold"], {"ship": "ready", "hold": "needs work"}):
            self.assertEqual(jev.pick("Next?", options), {
                "type": "choice", "question": "Next?", "options": options,
            })
        self.assertEqual(jev.rate("Quality?", ["low", "high"]), {
            "type": "score", "question": "Quality?", "levels": ["low", "high"],
        })

    def test_screen_oversized_takes_priority_over_unaskable(self):
        questions = [jev.check("Ready?"), jev.check("")]
        sendable, handed_back = jev.screen_questions("1234", questions, max_state_tokens=1)
        self.assertEqual([item["index"] for item in sendable], [0])
        self.assertEqual(handed_back[0]["verdict"]["reason"], "open_ended")
        sendable, handed_back = jev.screen_questions("12345", questions, max_state_tokens=1)
        self.assertEqual(sendable, [])
        self.assertEqual([item["verdict"]["id"] for item in handed_back], ["q0", "q1"])
        self.assertEqual([item["verdict"]["reason"] for item in handed_back], ["oversized"] * 2)

    def test_screen_uses_original_indices_and_first_occurrence_of_ids(self):
        questions = [
            dict(jev.check("Ready?"), id="same"),
            dict(jev.check("Really?"), id="same"),
            jev.check("  "),
            jev.pick("Next?", ["hold"]),
            jev.rate("Quality?", ["high"]),
            jev.pick("Next?", ["hold", "hold"]),
            jev.check("Passed?", {"true": "all green"}),
            jev.rate("Quality?", ["low", "high"]),
        ]
        sendable, handed_back = jev.screen_questions({}, questions)
        self.assertEqual([(s["index"], s["question"]["id"]) for s in sendable], [(0, "same"), (7, "q7")])
        self.assertEqual([b["index"] for b in handed_back], list(range(1, 7)))
        self.assertTrue(all(b["verdict"]["reason"] == "open_ended" for b in handed_back))
        self.assertIn("Duplicate", handed_back[0]["verdict"]["hint"])
        self.assertNotIn("id", questions[7])

    def test_judge_preserves_mixed_batch_order_and_confidence_provenance(self):
        state = {"tests": "green"}
        fake = FakeBackend({"model": "resolved", "latencyMs": 24, "answers": [
            {"answer": 0.71},
            {"answer": "ship", "distribution": {"ship": 0.94, "hold": 0.06}, "confidence": 0.42},
            {"answer": 1.25, "distribution": {"0": 0.05, "1": 0.65, "2": 0.30}, "confidence": 0.5},
        ]})
        questions = [jev.check("Ready?"), jev.check(""), jev.pick("Next?", ["ship", "hold"]),
                     jev.rate("Quality?", ["low", "medium", "high"])]
        result = jev.judge(fake, state, questions, model="requested")
        self.assertEqual(fake.calls, [(state, [dict(questions[i], id=f"q{i}") for i in (0, 2, 3)], "requested")])
        self.assertEqual((result["backend"], result["model"], result["latencyMs"]), ("fake", "resolved", 24))
        noul, unasked, choice, score = result["verdicts"]
        self.assertEqual(noul, {"id": "q0", "type": "noul", "answer": 0.71,
                                "confidence": 0.42, "confidenceFrom": "estimated", "escalate": False})
        self.assertEqual((unasked["id"], unasked["reason"]), ("q1", "open_ended"))
        self.assertEqual((choice["answer"], choice["confidenceFrom"], choice["reason"]),
                         ("ship", "reported", "unsure"))
        self.assertEqual(choice["distribution"], {"ship": 0.94, "hold": 0.06})
        self.assertEqual((score["answer"], score["confidence"], score["escalate"]), (1.25, 0.5, False))
        self.assertEqual(score["legend"], {"0": "low", "1": "medium", "2": "high"})
        self.assertTrue(result["escalated"])

    def test_judge_estimates_runner_up_margin_and_honors_override(self):
        questions = [jev.pick("Next?", ["ship", "hold", "review"]), jev.rate("Quality?", ["low", "high"])]
        fake = FakeBackend([
            {"answer": "ship", "distribution": {"review": 0.07, "hold": 0.27, "ship": 0.66}},
            {"answer": 0.8, "distribution": {"0": 0.2, "1": 0.8}, "legend": {"0": "L", "1": "H"}},
        ])
        choice, score = jev.judge(fake, "", questions)["verdicts"]
        self.assertEqual((choice["confidence"], choice["confidenceFrom"], choice["reason"]),
                         (0.39, "estimated", "unsure"))
        self.assertEqual((score["confidence"], score["confidenceFrom"], score["escalate"]),
                         (0.6, "estimated", False))
        self.assertEqual(score["legend"], {"0": "L", "1": "H"})
        self.assertFalse(jev.judge(fake, "", questions, confidence_threshold=0)["escalated"])
        self.assertTrue(all(v["escalate"] for v in jev.judge(fake, "", questions, confidence_threshold=0.7)["verdicts"]))

    def test_missing_answer_is_unreachable_without_discarding_good_fake_answer(self):
        result = jev.judge(FakeBackend([None, {"answer": 0.95}]), "", [jev.check("One?"), jev.check("Two?")])
        missing, valid = result["verdicts"]
        self.assertEqual((missing["answer"], missing["reason"], missing["escalate"]), (None, "unreachable", True))
        self.assertIn("no answer", missing["hint"])
        self.assertFalse(valid["escalate"])

    def test_backend_failure_escalates_every_sendable_question(self):
        fake = FakeBackend(error=RuntimeError("offline"))
        questions = [jev.check("One?"), jev.check(""), jev.check("Two?")]
        result = jev.judge(fake, "", questions)
        self.assertEqual([v["reason"] for v in result["verdicts"]], ["unreachable", "open_ended", "unreachable"])
        self.assertTrue(all(v["escalate"] and v["hint"] for v in result["verdicts"]))
        self.assertIn("offline", result["verdicts"][0]["hint"])
        jev.judge(fake, "x" * 120001, questions)
        self.assertEqual(len(fake.calls), 1)

    def test_gate_allows_only_explicit_confident_allow(self):
        action = {"tool": "read", "input": "report.txt"}
        for answer, confidence, decision, reason in (
            ("allow", 0.8, "allow", None), ("deny", 0.8, "deny", None),
            ("allow", 0.49, "escalate", "unsure"), ("unexpected", 0.99, "escalate", "unreachable"),
        ):
            with self.subTest(answer=answer, confidence=confidence):
                fake = FakeBackend([{"answer": answer, "confidence": confidence}])
                result = jev.gate(fake, action)
                self.assertEqual((result["decision"], result["reason"], result["backend"]), (decision, reason, "fake"))
                self.assertEqual(list(fake.calls[0][1][0]["options"]), ["allow", "deny"])
        result = jev.gate(FakeBackend(error=RuntimeError("offline")), action)
        self.assertEqual((result["decision"], result["reason"]), ("escalate", "unreachable"))

    def test_redaction_keeps_references_and_context(self):
        text = '\n'.join([
            'psql postgres://app:example@db.internal:5432/orders',
            'curl -H "Authorization: Bearer sample-credential" https://example.test',
            "cmd --password='long example password' --target orders",
            'PGPASSWORD=${DB_PASSWORD} OTHER_TOKEN=%TOKEN%',
            'curl -u deploy:samplepass https://example.test',
            'echo ghp_0123456789012345678901234',
        ])
        self.assertEqual(jev.redact_secrets(text), '\n'.join([
            'psql postgres://app:[redacted]@db.internal:5432/orders',
            'curl -H "Authorization: Bearer [redacted]" https://example.test',
            "cmd --password='[redacted]' --target orders",
            'PGPASSWORD=${DB_PASSWORD} OTHER_TOKEN=%TOKEN%',
            'curl -u deploy:[redacted] https://example.test',
            'echo ghp_[redacted]',
        ]))

    def test_gate_redacts_tool_description_and_nested_input_before_send(self):
        fake = FakeBackend([{"answer": "deny", "confidence": 0.8}])
        action = {"tool": "read token=tool-only", "description": "using token=description-only",
                  "input": {"api_key": 'value with "quotes"', "cmd": 'curl -H "x-api-key: demo-only"',
                            "path": "orders"}}
        state = {"task": "check orders"}
        jev.gate(fake, action, state)
        sent = fake.calls[0][0]
        self.assertTrue(sent.startswith('{"task":"check orders"}\n\n--- proposed action ---\n'))
        for secret in ("tool-only", "description-only", "value with", "demo-only"):
            self.assertNotIn(secret, sent)
        self.assertEqual(json.loads(sent.split("\nInput: ", 1)[1]), {
            "api_key": "[redacted]", "cmd": 'curl -H "x-api-key: [redacted]"', "path": "orders",
        })


class BackendTests(unittest.TestCase):
    def test_mock_is_keyless_deterministic_and_uses_real_provenance(self):
        backend = jev.backend_from_env({"JEV_BACKEND": "mock"})
        questions = [jev.check("Ready?"), jev.pick("Next?", ["first", "second"]),
                     jev.rate("Quality?", ["low", "medium", "high"])]
        result = jev.judge(backend, "state", questions)
        self.assertEqual((result["backend"], result["model"]), ("mock", "jev-mock"))
        self.assertEqual([v["answer"] for v in result["verdicts"]], [0.5, "first", 1])
        self.assertEqual([v["confidence"] for v in result["verdicts"]], [0, 0.5, 0.5])
        self.assertEqual([v["confidenceFrom"] for v in result["verdicts"]], ["estimated", "reported", "reported"])
        self.assertEqual([v["escalate"] for v in result["verdicts"]], [True, False, False])

    def test_environment_precedence_and_explicit_override(self):
        env = {"TYPESAFE_API_KEY": "ts", "OPENROUTER_API_KEY": "or", "AI_GATEWAY_API_KEY": "gw",
               "TYPESAFE_BASE_URL": "http://127.0.0.1:8010"}
        self.assertEqual(jev.backend_from_env(dict(env, JEV_BACKEND="MOCK")).name, "mock")
        self.assertEqual(jev.backend_from_env(dict(env, JEV_BACKEND="local")).name, "local")
        self.assertEqual(jev.backend_from_env(dict(env, JEV_BACKEND="vercel")).name, "vercel")
        for name, key in (("typesafe", "TYPESAFE_API_KEY"), ("openrouter", "OPENROUTER_API_KEY"),
                          ("vercel", "AI_GATEWAY_API_KEY"), ("local", "TYPESAFE_BASE_URL")):
            self.assertEqual(jev.backend_from_env(env).name, name)
            del env[key]
        self.assertEqual(jev.backend_from_env({"TYPESAFE_AI_API_KEY": "alias"}).name, "typesafe")
        with self.assertRaisesRegex(ValueError, "No Jev"):
            jev.backend_from_env({})
        with self.assertRaisesRegex(ValueError, "needs OPENROUTER_API_KEY"):
            jev.backend_from_env({"JEV_BACKEND": "openrouter", "TYPESAFE_API_KEY": "ts"})
        with self.assertRaisesRegex(ValueError, "Unknown backend"):
            jev.backend_from_env({"JEV_BACKEND": "unknown"})

    def test_native_backends_send_question_map_and_read_answers_by_id(self):
        for env, url, model, key in (
            ({"TYPESAFE_API_KEY": "demo"}, "https://api.typesafe.ai/v1/systemone", "jev-latest", "demo"),
            ({"OPENROUTER_API_KEY": "demo"}, "https://openrouter.ai/api/alpha/decisions", "typesafe/jev-latest", "demo"),
            ({"OPENJEV_BASE_URL": "http://127.0.0.1:8010/v1/", "TYPESAFE_BASE_URL": "http://localhost:8011"},
             "http://127.0.0.1:8010/v1/systemone", "jev-latest", None),
        ):
            with self.subTest(url=url):
                payload = {"model": "actual", "answers": {
                    "q2": {"score": 0.8, "probabilities": {"0": 0.2, "1": 0.8}},
                    "q1": {"choice": "ship", "probabilities": {"ship": 0.9, "hold": 0.1}, "confidence": 0.8},
                    "q0": {"noul": 0.9},
                }}
                with patch.object(jev._HTTP_OPENER, "open", return_value=io.BytesIO(json.dumps(payload).encode())) as post:
                    result = jev.judge(jev.backend_from_env(env), {"tests": "green"}, [
                        jev.check("Ready?", {"true": "green", "false": "red"}),
                        jev.pick("Next?", ["ship", "hold"]), jev.rate("Quality?", ["low", "high"]),
                    ])
                request = post.call_args.args[0]
                self.assertEqual((request.full_url, request.get_method(), post.call_args.kwargs["timeout"]), (url, "POST", 10))
                self.assertEqual(request.get_header("Authorization"), f"Bearer {key}" if key else None)
                self.assertEqual(json.loads(request.data), {"model": model, "state": {"tests": "green"}, "questions": {
                    "q0": {"type": "noul", "instructions": "Ready?", "criteria": {"true": "green", "false": "red"}},
                    "q1": {"type": "choice", "instructions": "Next?", "criteria": {"ship": "ship", "hold": "hold"}},
                    "q2": {"type": "score", "instructions": "Quality?", "criteria": ["low", "high"]},
                }})
                self.assertEqual(result["model"], "actual")
                self.assertEqual([v["answer"] for v in result["verdicts"]], [0.9, "ship", 0.8])

    def test_vercel_wire_and_metadata_confidence(self):
        payload = {"answers": {"q0": {"probability": 0.8}, "q1": {"choice": "ship"}, "q2": {"score": 0.8}},
                   "providerMetadata": {"typesafe": {"confidence": {"q0": 0.1, "q1": 0.8, "q2": 0.9}}}}
        backend = jev.backend_from_env({"AI_GATEWAY_API_KEY": "demo"})
        with patch.object(jev._HTTP_OPENER, "open", return_value=io.BytesIO(json.dumps(payload).encode())) as post:
            result = jev.judge(backend, [], [jev.check("Ready?"), jev.pick("Next?", ["ship", "hold"]),
                                           jev.rate("Quality?", ["low", "high"])], model="custom/jev")
        request = post.call_args.args[0]
        self.assertEqual(request.full_url, "https://ai-gateway.vercel.sh/v4/ai/evaluation-model")
        headers = {key.lower(): value for key, value in request.header_items()}
        self.assertEqual(headers["authorization"], "Bearer demo")
        self.assertEqual(headers["ai-model-id"], "custom/jev")
        self.assertEqual(headers["ai-gateway-protocol-version"], "0.0.1")
        self.assertEqual(headers["ai-evaluation-model-specification-version"], "4")
        body = json.loads(request.data)
        self.assertNotIn("model", body)
        self.assertEqual(body["questions"]["q0"], {"type": "boolean", "instructions": "Ready?"})
        self.assertEqual([v["confidenceFrom"] for v in result["verdicts"]], ["estimated", "reported", "reported"])
        self.assertEqual([v["confidence"] for v in result["verdicts"]], [0.6, 0.8, 0.9])

    def test_native_missing_answer_is_a_batch_protocol_failure(self):
        backend = jev.backend_from_env({"OPENJEV_BASE_URL": "http://127.0.0.1:8010"})
        payload = io.BytesIO(b'{"answers":{"q0":{"noul":0.9}}}')
        with patch.object(jev._HTTP_OPENER, "open", return_value=payload) as post:
            result = jev.judge(backend, "", [jev.check("First?"), jev.check("Second?")])
        post.assert_called_once()
        self.assertEqual([verdict["reason"] for verdict in result["verdicts"]], ["unreachable"] * 2)
        self.assertIn('missing answer for question "q1"', result["verdicts"][0]["hint"])

    def test_http_retries_network_408_429_and_5xx_but_not_401(self):
        backend = jev.backend_from_env({"TYPESAFE_API_KEY": "demo"})
        questions = [jev.check("Ready?")]
        for error in (URLError("offline"), *(HTTPError(backend.url, status, "error", {}, None) for status in (408, 429, 503))):
            with self.subTest(error=error):
                response = io.BytesIO(b'{"answers":{"q0":{"noul":0.9}}}')
                with patch.object(jev._HTTP_OPENER, "open", side_effect=[error, error, response]) as post, \
                        patch.object(jev.time, "sleep") as sleep:
                    self.assertFalse(jev.judge(backend, "", questions)["escalated"])
                self.assertEqual(post.call_count, 3)
                self.assertEqual([call.args[0] for call in sleep.call_args_list], [0.5, 1.0])
        error = HTTPError(backend.url, 401, "unauthorized", {}, None)
        with patch.object(jev._HTTP_OPENER, "open", side_effect=error) as post, patch.object(jev.time, "sleep") as sleep:
            verdict = jev.judge(backend, "", questions)["verdicts"][0]
        self.assertEqual(post.call_count, 1)
        sleep.assert_not_called()
        self.assertEqual(verdict["reason"], "unreachable")
        self.assertIn("HTTP 401", verdict["hint"])


class CLITests(unittest.TestCase):
    def invoke(self, command, body, backend=None):
        out, err = io.StringIO(), io.StringIO()
        backend = jev.backend_from_env({"JEV_BACKEND": "mock"}) if backend is None else backend
        with patch("sys.stdin", io.StringIO(body)), patch.object(jev, "backend_from_env", return_value=backend), \
                redirect_stdout(out), redirect_stderr(err):
            code = cli.main([command])
        return code, out.getvalue(), err.getvalue()

    def test_cli_returns_zero_for_valid_escalation_and_gate_denial(self):
        code, out, err = self.invoke("judge", json.dumps({"state": "", "questions": [jev.check("Ready?")]}))
        self.assertEqual((code, err, json.loads(out)["escalated"]), (0, "", True))
        code, out, err = self.invoke("gate", '{"action":{"tool":"read","input":"report.txt"}}',
                                     FakeBackend([{"answer": "deny", "confidence": 0.8}]))
        self.assertEqual((code, err, json.loads(out)["decision"]), (0, "", "deny"))

    def test_cli_returns_one_for_bad_stdin_or_transport_failure(self):
        code, out, err = self.invoke("judge", '{"questions":[]}', FakeBackend([]))
        self.assertEqual((code, out), (1, ""))
        self.assertIn("state", err)
        code, out, err = self.invoke("gate", '{"action":{"tool":"read","input":"file"}}',
                                     FakeBackend(error=RuntimeError("offline")))
        self.assertEqual((code, err, json.loads(out)["reason"]), (1, "", "unreachable"))


class BundledSkillTests(unittest.TestCase):
    def test_the_skill_ships_inside_the_package_and_prints(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["skill", "jev-use"])
        self.assertEqual((code, err.getvalue()), (0, ""))
        self.assertIn("jev-use", out.getvalue())
        self.assertIn("jevdive judge", out.getvalue())  # standalone usage, no Hermes needed

    def test_skill_without_a_name_lists_them_and_an_unknown_one_fails(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["skill"]), 0)
        self.assertIn("jev-use", out.getvalue())
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(cli.main(["skill", "nope"]), 1)
        self.assertIn("no bundled skill named", err.getvalue())
