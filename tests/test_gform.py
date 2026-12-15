"""Unit and Flask API tests for GForm AI Automator."""

from __future__ import annotations

import atexit
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

import httpx

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Ensure importing app during tests never creates or touches ./data/automator.db
_TEST_TMP_DIR = tempfile.TemporaryDirectory(prefix="gform_test_")
atexit.register(_TEST_TMP_DIR.cleanup)
os.environ.setdefault("GFORM_DB_PATH", str(Path(_TEST_TMP_DIR.name) / "import_boot.db"))

import app as web_app
from gform.auth import AuthManager
from gform.storage import SQLStore
from gform.ai_engine import (
    AIConfig,
    AIGenerationResult,
    AIProviderError,
    APIProfile,
    _POOL_COOLDOWNS,
    _normalize_batch_response,
    _parse_retry_after,
    extract_json_payload,
    generate_answer_batch,
)
from gform.parser import (
    FormParseError,
    extract_fb_public_load_data,
    fetch_and_parse_form,
    normalize_form_url,
    parse_form_html,
)
from gform.schema import EmailMode, FormSchema, RawItemType
from gform.submitter import SubmissionResult, verify_submission_response
from gform.validator import abbreviate_program_name, build_submission_payload


def _wrap_fb_html(data: list, hidden_extra: str = "") -> str:
    blob = json.dumps(data, ensure_ascii=False)
    return (
        "<html><body><form action='https://docs.google.com/forms/d/e/test/formResponse'>"
        "<input type='hidden' name='fvv' value='1'>"
        "<input type='hidden' name='fbzx' value='-9988776655'>"
        "<input type='hidden' name='partialResponse' value='[null,null,\"-9988776655\"]'>"
        f"{hidden_extra}"
        f"<script>var FB_PUBLIC_LOAD_DATA_ = {blob};</script>"
        "</form></body></html>"
    )


def _use_isolated_auth(testcase: unittest.TestCase, admin_password: str = "test-admin-pass") -> tuple[str, SQLStore, AuthManager]:
    """Bind web_app to a fresh temporary SQLite DB and admin password for one test."""
    tmp_dir = tempfile.TemporaryDirectory(prefix="gform_auth_")
    db_file = str(Path(tmp_dir.name) / "test.db")
    orig_store = web_app.sql_store
    orig_auth = web_app.auth_manager

    env_patch = patch.dict(
        os.environ,
        {
            "GFORM_DB_PATH": db_file,
            "GFORM_ADMIN_PASSWORD": admin_password,
            "GFORM_ADMIN_SECRET": "test-cookie-secret",
            "TURSO_DATABASE_URL": "",
            "TURSO_AUTH_TOKEN": "",
            "VERCEL": "",
        },
        clear=False,
    )
    env_patch.start()
    store = SQLStore()
    auth = AuthManager(store)
    web_app.sql_store = store
    web_app.auth_manager = auth

    def _cleanup() -> None:
        web_app.sql_store = orig_store
        web_app.auth_manager = orig_auth
        env_patch.stop()
        tmp_dir.cleanup()

    testcase.addCleanup(_cleanup)

    raw_key, rec = auth.request_new_key(label="Test Active Key", client_ip="127.0.0.1", user_agent="unittest")
    auth.update_key(rec.key_id, status="active", max_ips=0, max_runs=0)
    return raw_key, store, auth


class TestParserAndSchema(unittest.TestCase):
    def test_program_abbreviation(self) -> None:
        self.assertEqual(abbreviate_program_name("BS Computer Science"), "BSCS")
        self.assertEqual(abbreviate_program_name("Bachelor of Science in Information Technology"), "BSIT")
        self.assertEqual(abbreviate_program_name("Computer Engineering"), "BSCpE")
        self.assertEqual(abbreviate_program_name("BSCS"), "BSCS")
        self.assertEqual(abbreviate_program_name("Bachelor of Science in Marine Biology"), "BSMB")

    def test_url_normalization_and_prefill(self) -> None:
        url, prefills = normalize_form_url(
            "docs.google.com/forms/d/e/1FAIpQLTest/edit?entry.111=Alice&emailAddress=a@b.com"
        )
        self.assertEqual(
            url,
            "https://docs.google.com/forms/d/e/1FAIpQLTest/viewform?entry.111=Alice&emailAddress=a@b.com",
        )
        self.assertEqual(prefills["entry.111"], ["Alice"])
        self.assertEqual(prefills["emailAddress"], ["a@b.com"])

        short_url, _ = normalize_form_url("https://forms.gle/abc123")
        self.assertEqual(short_url, "https://forms.gle/abc123")

        with self.assertRaises(FormParseError):
            normalize_form_url("https://127.0.0.1:8080/admin")

        custom_url, _ = normalize_form_url("https://form.vincewarrenpradas.tech/")
        self.assertEqual(custom_url, "https://form.vincewarrenpradas.tech/")

    def test_extract_handles_semicolon_bracket_inside_string(self) -> None:
        payload = [None, [None, [[1, "Desc with ];</script> trap", None, 0, [[101, None, 1]]]], None, None, None, None, None, None, "Trap Form"]]
        html = _wrap_fb_html(payload)
        parsed = extract_fb_public_load_data(html)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed[1][8], "Trap Form")

    def test_all_field_types_and_branching(self) -> None:
        # Multi-section schema:
        # Page 0: Email (mode 3), Short text (number between 10..20), Radio branching (Opt A -> sec 200, Opt B -> submit -2)
        # Page 1 (sec 100): Paragraph, Checkboxes (with Other & min 2), Scale, Rating (18), MC Grid, Checkbox Grid, Date (no year + time), Duration
        # Page 2 (sec 200): Dropdown -> default submit (-2)
        raw_items = [
            [10, "Age", "Enter 10-20", 0, [[1001, None, 1, None, [[1, 7, ["10", "20"], "Must be 10..20"]]]]],
            [11, "Route", None, 2, [[1002, [["Go P3", None, 200, None, 0], ["Finish Now", None, -3, None, 0], ["", None, None, None, 1]], 1]]],
            [100, "Section Two", "Details", 8, None, -2],
            [12, "Info Banner", "Read carefully", 6, None],
            [13, "Bio", None, 1, [[1003, None, 0]]],
            [14, "Tools", None, 4, [[1004, [["Python", None, None, None, 0], ["Rust", None, None, None, 0], ["", None, None, None, 1]], 1, None, [[7, 200, ["2"]]]]]],
            [15, "Scale", None, 5, [[1005, [["1"], ["2"], ["3"], ["4"], ["5"]], 1, ["Low", "High"]]]],
            [16, "Stars", None, 18, [[1006, 5, 1]]],
            [17, "Grid Radio", None, 7, [[1007, [["Yes"], ["No"]], 1, ["Row1"], None, None, None, None, None, None, None, [0]]]],
            [18, "Grid Check", None, 7, [[1008, [["Mon"], ["Tue"]], 1, ["RowA"], None, None, None, None, None, None, None, [1]]]],
            [19, "Event Date", None, 9, [[1009, None, 1, None, None, None, None, [1, 0]]]],
            [20, "Duration", None, 10, [[1010, None, 1, None, None, None, [1]]]],
            [200, "Section Three", "Final", 8, None, -3],
            [21, "Choice", None, 3, [[1011, [["Alpha", None, None, None, 0]], 1]]],
        ]
        data = [None, ["Main Desc", raw_items, None, None, None, None, None, None, None, None, [None, None, None, 2, None, None, 3]], None, "All Types"]
        html = _wrap_fb_html(data)
        schema = parse_form_html("https://docs.google.com/forms/d/e/x/viewform", "https://docs.google.com/forms/d/e/x/viewform", html)

        self.assertEqual(schema.title, "All Types")
        self.assertEqual(schema.email_mode, EmailMode.RESPONDER_INPUT)
        self.assertEqual(len(schema.pages), 3)
        self.assertFalse(schema.is_blocked)

        # Check Page 0->2 branching when selecting "Go P3"
        answers_branch_p3 = {
            "emailAddress": "dev@example.com",
            "entry.1001": "99",  # intentionally out of 10..20 to test repair
            "entry.1002": "Go P3",
            "entry.1003": "Should NOT appear because P2 is skipped",
            "entry.1011": "alpha",  # case mismatch normalized to Alpha
        }
        tuples, readable, visited = build_submission_payload(schema, answers_branch_p3)
        self.assertEqual(visited, [0, 2])
        kv = dict(tuples)
        self.assertEqual(kv["pageHistory"], "0,2")
        self.assertIn("entry.1011", kv)
        self.assertEqual(kv["entry.1011"], "Alpha")
        self.assertNotIn("entry.1003", kv)
        self.assertTrue(10 <= int(kv["entry.1001"]) <= 20)

        # Check immediate submit branch when selecting "Finish Now"
        _, _, visited_early = build_submission_payload(schema, {"emailAddress": "a@b.com", "entry.1001": "15", "entry.1002": "Finish Now"})
        self.assertEqual(visited_early, [0])

        # Check Page 1 full encoding (Other option, checkbox min-2, grid checkbox, date no year + time, duration)
        schema.pages[0].fields[2].options[0].next_page_index = 1
        tuples_p1, _, visited_p1 = build_submission_payload(
            schema,
            {
                "emailAddress": "a@b.com",
                "entry.1001": "12",
                "entry.1002": "Go P3",
                "entry.1004": ["Python", "Zig"],  # Zig triggers __other_option__
                "entry.1005": "4",
                "entry.1006": "5",
                "entry.1007": "Yes",
                "entry.1008": ["Mon", "Tue"],
                "entry.1009": "07-19 16:45",
                "entry.1010": "02:35:10",
                "entry.1011": "Alpha",
            },
        )
        self.assertEqual(visited_p1, [0, 1, 2])
        # Verify urlencode preserves duplicate keys for multi-value checkboxes and httpx sends clean form body
        encoded = urlencode(tuples_p1).encode("utf-8")
        req = httpx.Request(
            "POST",
            schema.post_url,
            content=encoded,
            headers={"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"},
        )
        body = req.read().decode("utf-8")
        self.assertIn("entry.1004=Python", body)
        self.assertIn("entry.1004=__other_option__", body)
        self.assertIn("entry.1004.other_option_response=Zig", body)
        self.assertIn("entry.1008=Mon", body)
        self.assertIn("entry.1008=Tue", body)
        self.assertIn("entry.1009_month=07", body)
        self.assertNotIn("entry.1009_year", body)
        self.assertIn("entry.1009_hour=16", body)
        self.assertIn("entry.1010_second=10", body)

    def test_blocker_detection(self) -> None:
        # Required File Upload (type 13) + Verified email (mode 2)
        data = [None, [None, [[1, "Upload CV", None, 13, [[555, None, 1]]]], None, None, None, None, None, None, "Gated", None, [None, None, None, 2, None, None, 2]]]
        html = _wrap_fb_html(data)
        schema = parse_form_html("https://docs.google.com/forms/d/e/x/viewform", "https://docs.google.com/forms/d/e/x/viewform", html)
        self.assertTrue(schema.is_blocked)
        self.assertEqual(len(schema.blockers), 2)

        # Sign-in redirect
        signin_schema = parse_form_html("https://forms.gle/x", "https://accounts.google.com/v3/signin", "<html>Sign in</html>")
        self.assertTrue(signin_schema.is_blocked)

    def test_submission_verifier(self) -> None:
        ok_res = verify_submission_response(200, "https://docs.google.com/forms/d/e/x/formResponse", "<div>Your response has been recorded.</div>")
        self.assertTrue(ok_res.ok)

        alert_res = verify_submission_response(200, "https://docs.google.com/forms/d/e/x/formResponse", "<div role='alert'>This is a required question</div>")
        self.assertFalse(alert_res.ok)
        self.assertEqual(alert_res.errors, ["This is a required question"])

        rerender_res = verify_submission_response(
            200,
            "https://docs.google.com/forms/d/e/x/formResponse",
            "<html><body><form action='/formResponse'><input type='hidden' name='pageHistory' value='0'><div role='listitem'>Question 1</div></form><script>var FB_PUBLIC_LOAD_DATA_ = [];</script></body></html>",
            expected_confirmation="Thank you very much.",
        )
        self.assertFalse(rerender_res.ok)

        # Confirmation page that still embeds FB_PUBLIC_LOAD_DATA_ in <script> and uses custom confirmation text
        custom_ok = verify_submission_response(
            200,
            "https://docs.google.com/forms/d/e/x/formResponse",
            "<html><body><div>Thank you very much for your time and cooperation.</div><script>var FB_PUBLIC_LOAD_DATA_ = [null,[null,null,['Thank you very much for your time and cooperation.',0]]];</script></body></html>",
            expected_confirmation="Thank you very much for your time and cooperation.",
        )
        self.assertTrue(custom_ok.ok)

        # Ensure custom confirmation inside <script> does NOT fool verifier when active form re-renders
        script_trap_rerender = verify_submission_response(
            200,
            "https://docs.google.com/forms/d/e/x/formResponse",
            "<html><body><form action='/formResponse'><input type='hidden' name='pageHistory' value='0'></form><script>var FB_PUBLIC_LOAD_DATA_ = [null,[null,null,['Thank you very much for your time and cooperation.',0]]];</script></body></html>",
            expected_confirmation="Thank you very much for your time and cooperation.",
        )
        self.assertFalse(script_trap_rerender.ok)

        cap_res = verify_submission_response(200, "https://docs.google.com/forms/d/e/x/formResponse", "<div class='g-recaptcha'></div>")
        self.assertTrue(cap_res.blocked and cap_res.captcha_detected)

    def test_submit_form_payload_encodes_multivalue_and_refreshes_fbzx(self) -> None:
        from gform.submitter import submit_form_payload

        captured: list[tuple[str, str, bytes, str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(
                (
                    request.method,
                    str(request.url),
                    request.read(),
                    request.headers.get("Content-Type", ""),
                )
            )
            if request.method == "GET":
                return httpx.Response(
                    200,
                    text='<input type="hidden" name="fbzx" value="fresh-token-999"><input type="hidden" name="partialResponse" value="[null,null,&quot;fresh-token-999&quot;]">',
                )
            return httpx.Response(200, text="<div>Your response has been recorded.</div>")

        data = [None, [None, [[1, "Items", None, 4, [[4001, [["A", None, None, None, 0], ["B", None, None, None, 0]], 1]]]], None, None, None, None, None, None, "Multi"]]
        schema = parse_form_html("https://docs.google.com/forms/d/e/x/viewform", "https://docs.google.com/forms/d/e/x/viewform", _wrap_fb_html(data))
        tuples, _, _ = build_submission_payload(schema, {"entry.4001": ["A", "B"]})

        transport = httpx.MockTransport(handler)
        orig_client = httpx.Client

        def fake_client(*args, **kwargs):
            kwargs["transport"] = transport
            return orig_client(*args, **kwargs)

        with patch("gform.submitter.httpx.Client", side_effect=fake_client):
            res = submit_form_payload(schema, tuples, fresh_session=True)

        self.assertTrue(res.ok)
        self.assertEqual(len(captured), 2)
        post_method, post_url, post_body, content_type = captured[1]
        self.assertEqual(post_method, "POST")
        self.assertEqual(post_url, "https://docs.google.com/forms/d/e/x/formResponse")
        self.assertIn("application/x-www-form-urlencoded", content_type)
        decoded = post_body.decode("utf-8")
        self.assertIn("entry.4001=A&entry.4001=B", decoded)
        self.assertIn("fbzx=fresh-token-999", decoded)


class TestAIEngineHelpers(unittest.TestCase):
    def test_json_extraction_and_key_normalization(self) -> None:
        raw = 'Sure! Here is the JSON:\n```json\n{"responses": [{"1001": "15", "Email Address": "a@b.com"}]}\n```'
        parsed = extract_json_payload(raw)
        data = [None, [None, [[1, "Age", None, 0, [[1001, None, 1]]]], None, None, None, None, None, None, "F", None, [None, None, None, 2, None, None, 3]]]
        schema = parse_form_html("https://docs.google.com/forms/d/e/x/viewform", "https://docs.google.com/forms/d/e/x/viewform", _wrap_fb_html(data))
        rows = _normalize_batch_response(parsed, 2, schema.fields)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["entry.1001"], "15")
        self.assertEqual(rows[0]["emailAddress"], "a@b.com")

    def test_truncated_json_array_recovery_and_alias_mapping(self) -> None:
        truncated = '[\n  {"f0": "21", "f1": "a@b.com"},\n  {"f0": "22", "f1": "tru'
        parsed = extract_json_payload(truncated)
        self.assertIsInstance(parsed, list)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["f0"], "21")

        data = [None, [None, [[1, "Age", None, 0, [[1001, None, 1]]]], None, None, None, None, None, None, "F", None, [None, None, None, 2, None, None, 3]]]
        schema = parse_form_html("https://docs.google.com/forms/d/e/x/viewform", "https://docs.google.com/forms/d/e/x/viewform", _wrap_fb_html(data))
        rows = _normalize_batch_response(parsed, 1, schema.fields, alias_to_key={"f0": "emailAddress", "f1": "entry.1001"})
        self.assertEqual(rows[0]["emailAddress"], "21")
        self.assertEqual(rows[0]["entry.1001"], "a@b.com")

    def test_retry_after_parsing_and_429_backoff(self) -> None:
        resp_hdr = httpx.Response(429, headers={"retry-after": "3.5"}, text="{}")
        self.assertAlmostEqual(_parse_retry_after(resp_hdr, "{}"), 4.0)

        resp_msg = httpx.Response(429, text='{"error":{"message":"Please try again in 750ms."}}')
        self.assertAlmostEqual(_parse_retry_after(resp_msg, resp_msg.text), 1.25)

        data = [None, [None, [[1, "Rating", None, 2, [[1001, [["10 - Top", None, None, None, 0], ["1 - Low", None, None, None, 0]], 1]]]], None, None, None, None, None, None, "F"]]
        schema = parse_form_html("https://docs.google.com/forms/d/e/x/viewform", "https://docs.google.com/forms/d/e/x/viewform", _wrap_fb_html(data))

        calls = 0

        def fake_invoke(provider_id, sys_m, usr_m, cfg, wait_for_cooldown=True, stop_check=None):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise AIProviderError("rate limited", retry_after=1.5, rate_limited=True)
            return '{"f0": "1"}', "groq", "llama-3.1-8b-instant"

        sleeps: list[float] = []
        with patch("gform.ai_engine._invoke_single_provider", side_effect=fake_invoke), patch(
            "gform.ai_engine._sleep_cooperative", side_effect=lambda s, _: sleeps.append(s)
        ):
            res = generate_answer_batch(
                schema,
                "Test",
                1,
                AIConfig(provider="groq", api_key="gsk_test", model="llama-3.1-8b-instant"),
            )
        self.assertEqual(calls, 2)
        self.assertEqual(sleeps, [1.5])
        tuples, readable, _ = build_submission_payload(schema, res.answers_list[0])
        self.assertEqual(dict(tuples)["entry.1001"], "1 - Low")
        self.assertEqual(readable["Rating"], "1 - Low")

    def test_multi_api_pool_failover_on_429(self) -> None:
        _POOL_COOLDOWNS.clear()
        data = [None, [None, [[1, "Name", None, 0, [[1001, None, 1]]]], None, None, None, None, None, None, "F"]]
        schema = parse_form_html("https://docs.google.com/forms/d/e/x/viewform", "https://docs.google.com/forms/d/e/x/viewform", _wrap_fb_html(data))

        pool = [
            APIProfile(provider="groq", model="m1", api_key="k1", enabled=True),
            APIProfile(provider="gemini", model="m2", api_key="k2", enabled=True),
        ]
        seen: list[str] = []

        def fake_invoke(provider_id, sys_m, usr_m, cfg, wait_for_cooldown=True, stop_check=None):
            seen.append(f"{provider_id}:{cfg.model}")
            if provider_id == "groq":
                raise AIProviderError("429 OTPM", retry_after=20.0, rate_limited=True)
            return '{"f0": "Alice"}', provider_id, cfg.model

        with patch("gform.ai_engine._invoke_single_provider", side_effect=fake_invoke):
            res1 = generate_answer_batch(
                schema, "Students", 1, AIConfig(provider="pool", api_pool=pool)
            )
            res2 = generate_answer_batch(
                schema, "Students", 1, AIConfig(provider="pool", api_pool=pool)
            )

        self.assertEqual(res1.provider_used, "gemini")
        self.assertEqual(res2.provider_used, "gemini")
        # Second call skips groq directly because groq:m1 is in cooldown
        self.assertEqual(seen.count("groq:m1"), 1)

    def test_parallel_workers_runner_and_api(self) -> None:
        import threading

        active_key, _, _ = _use_isolated_auth(self)
        headers = {"X-Access-Key": active_key}
        client = web_app.app.test_client()
        sample_data = [None, [None, [[1, "Name", None, 0, [[111, None, 1]]]], None, None, None, None, None, None, "Parallel Mock"]]
        mock_schema = parse_form_html("https://docs.google.com/forms/d/e/mockp/viewform", "https://docs.google.com/forms/d/e/mockp/viewform", _wrap_fb_html(sample_data))

        seen_threads: set[int] = set()
        lock = threading.Lock()

        def fake_batch(schema, user_input, count, config, overrides=None, start_run_index=1, status_cb=None, stop_check=None):
            with lock:
                seen_threads.add(threading.get_ident())
            time.sleep(0.08)
            return AIGenerationResult(
                answers_list=[{"entry.111": f"User {start_run_index + i}"} for i in range(count)],
                provider_used="pool",
                model_used="mock",
                is_ai=True,
            )

        with patch("gform.runner.fetch_and_parse_form", return_value=(mock_schema, httpx.Cookies())), patch(
            "gform.runner.generate_answer_batch", side_effect=fake_batch
        ):
            res = client.post(
                "/api/jobs",
                headers=headers,
                json={
                    "urls": ["https://docs.google.com/forms/d/e/mockp/viewform"],
                    "runs_per_form": 6,
                    "concurrency": 3,
                    "dry_run": True,
                    "user_input": "Parallel test",
                    "ai": {
                        "provider": "pool",
                        "batch_size": 2,
                        "api_pool": [
                            {"provider": "groq", "model": "llama-3.1-8b-instant", "api_key": "k1", "enabled": True},
                            {"provider": "gemini", "model": "gemini-2.5-flash", "api_key": "k2", "enabled": True},
                        ],
                    },
                },
            )
            self.assertEqual(res.status_code, 201)
            job_id = res.get_json()["job_id"]

            summary = None
            for _ in range(60):
                jr = client.get(f"/api/jobs/{job_id}", headers=headers).get_json()["summary"]
                if jr["status"] == "completed":
                    summary = jr
                    break
                time.sleep(0.05)

            self.assertIsNotNone(summary)
            self.assertEqual(summary["concurrency"], 3)
            self.assertEqual(summary["success_count"], 6)
            self.assertEqual([r["run_index"] for r in summary["records"]], [1, 2, 3, 4, 5, 6])
            self.assertGreaterEqual(len(seen_threads), 2)

    def test_gmail_and_unique_non_similar_identities(self) -> None:
        from gform.ai_engine import _reset_identity_history, heuristic_fallback_answers

        _reset_identity_history()
        self.addCleanup(_reset_identity_history)

        data = [
            None,
            [
                None,
                [
                    [1, "Full Name", None, 0, [[101, None, 1]]],
                    [2, "Email Address", None, 0, [[102, None, 1]], None, None, None, None, None, None],
                ],
                None,
                None,
                None,
                None,
                None,
                None,
                "Identity Test",
                None,
                [None, None, None, 2, None, None, 3],
            ],
        ]
        schema = parse_form_html("https://docs.google.com/forms/d/e/id/viewform", "https://docs.google.com/forms/d/e/id/viewform", _wrap_fb_html(data))

        # 1. Mock AI returning repeated/similar cliché names and @example.com / @yahoo.com emails across 2 sequential runs
        mock_outputs = [
            '{"f0": "respondent@example.com", "f1": "Maria Santos"}',
            '{"f0": "mika.santos@yahoo.com", "f1": "Mika Santos"}',
            '{"f0": "mika.santos@gmail.com", "f1": "Carlos Alvarez"}',
            '{"f0": "carlos.alvarez@outlook.com", "f1": "Diana Alvarez"}',
        ]
        call_idx = 0

        def fake_invoke(provider_id, sys_m, usr_m, cfg, wait_for_cooldown=True, stop_check=None):
            nonlocal call_idx
            out = mock_outputs[call_idx % len(mock_outputs)]
            call_idx += 1
            return out, "groq", "llama-3.1-8b-instant"

        seen_emails: list[str] = []
        seen_names: list[str] = []
        seen_firsts: set[str] = set()
        seen_lasts: set[str] = set()
        with patch("gform.ai_engine._invoke_single_provider", side_effect=fake_invoke):
            for run_no in range(1, 5):
                res = generate_answer_batch(
                    schema,
                    "Students",
                    1,
                    AIConfig(provider="groq", api_key="k1"),
                    start_run_index=run_no,
                )
                row = res.answers_list[0]
                email = row["emailAddress"]
                name = row["entry.101"]
                seen_emails.append(email)
                seen_names.append(name)
                parts = name.lower().split()
                seen_firsts.add(parts[0])
                seen_lasts.add(parts[-1])
                self.assertTrue(email.endswith("@gmail.com"), f"Expected @gmail.com, got {email}")
                self.assertNotIn("maria", name.lower())
                self.assertNotIn("mika", name.lower())
                self.assertNotIn("santos", name.lower())

        # All 4 runs must have strictly distinct names, first names, surnames, and @gmail.com addresses
        self.assertEqual(len(set(seen_emails)), 4)
        self.assertEqual(len(set(seen_names)), 4)
        self.assertEqual(len(seen_firsts), 4)
        self.assertEqual(len(seen_lasts), 4)

        # 2. Heuristic fallback over 15 runs -> all @gmail.com and zero duplicate/similar surnames
        fb_rows = heuristic_fallback_answers(schema, 15, start_index=10)
        fb_emails = [r["emailAddress"] for r in fb_rows]
        fb_names = [r["entry.101"] for r in fb_rows]
        self.assertTrue(all(e.endswith("@gmail.com") for e in fb_emails))
        self.assertEqual(len(set(fb_emails)), 15)
        self.assertEqual(len({n.split()[-1].lower() for n in fb_names}), 15)

        # 3. Pinned overrides must NEVER be overwritten
        with patch("gform.ai_engine._invoke_single_provider", side_effect=fake_invoke):
            pinned = generate_answer_batch(
                schema,
                "Students",
                1,
                AIConfig(provider="groq", api_key="k1"),
                overrides={"emailAddress": "custom@school.edu.ph", "entry.101": "Custom Pin", "entry.102": "custom@school.edu.ph"},
            )
            self.assertEqual(pinned.answers_list[0], {})

    def test_nemsu_cantilan_department_and_program_fallback(self) -> None:
        from gform.ai_engine import heuristic_fallback_answers
        from gform.validator import NEMSU_CANTILAN_DEPARTMENTS, NEMSU_CANTILAN_PROGRAMS

        # Form with free-text Department & Program/Course (no lists), plus Dropdown Course WITH its own list
        raw_items = [
            [1, "Department", None, 0, [[201, None, 1]]],
            [2, "Program / Course", None, 0, [[202, None, 1]]],
            [3, "Preferred Track (List)", None, 3, [[203, [["Track Alpha", None, None, None, 0], ["Track Beta", None, None, None, 0]], 1]]],
            [4, "Department Choice List", None, 2, [[204, [["Custom Dept A", None, None, None, 0], ["Custom Dept B", None, None, None, 0]], 1]]],
        ]
        data = [None, [None, raw_items, None, None, None, None, None, None, "NEMSU Academic Test"]]
        schema = parse_form_html(
            "https://docs.google.com/forms/d/e/nemsu/viewform",
            "https://docs.google.com/forms/d/e/nemsu/viewform",
            _wrap_fb_html(data),
        )

        # 1. AI returning placeholder/blank for free-text department/program falls back to NEMSU-Cantilan lists,
        # while Dropdown/Choice fields strictly keep the form's own list.
        def fake_invoke(provider_id, sys_m, usr_m, cfg, wait_for_cooldown=True, stop_check=None):
            self.assertIn("Departments: DCS, DBM, CCJE, DGTT, DIT", usr_m)
            self.assertIn("BSTM", usr_m)
            self.assertIn("BSHM", usr_m)
            self.assertNotIn("BSEd", usr_m)
            return '{"f0": "N/A", "f1": "", "f2": "Track Beta", "f3": "Custom Dept B"}', "groq", "llama-3.1-8b-instant"

        with patch("gform.ai_engine._invoke_single_provider", side_effect=fake_invoke):
            res = generate_answer_batch(schema, "Students", 1, AIConfig(provider="groq", api_key="k1"), start_run_index=2)
        ans = res.answers_list[0]
        self.assertIn(ans["entry.201"], ("DCS", "DBM", "CCJE", "DGTT", "DIT"))
        self.assertIn(ans["entry.202"], NEMSU_CANTILAN_PROGRAMS)
        self.assertNotIn("BSEd", NEMSU_CANTILAN_PROGRAMS)
        tuples, readable, _ = build_submission_payload(schema, ans)
        kv = dict(tuples)
        self.assertIn(kv["entry.201"], NEMSU_CANTILAN_DEPARTMENTS)
        self.assertIn(kv["entry.202"], NEMSU_CANTILAN_PROGRAMS)
        self.assertEqual(kv["entry.203"], "Track Beta")
        self.assertEqual(kv["entry.204"], "Custom Dept B")

        # Verbose NEMSU department name from AI normalizes to exact department code (DCS/DBM/CCJE/DGTT/DIT)
        with patch(
            "gform.ai_engine._invoke_single_provider",
            return_value=('{"f0": "College of Criminal Justice Education", "f1": "BSHM", "f2": "Track Alpha", "f3": "Custom Dept A"}', "groq", "llama-3.1-8b-instant"),
        ):
            res_verbose = generate_answer_batch(schema, "Students", 1, AIConfig(provider="groq", api_key="k1"))
        self.assertEqual(res_verbose.answers_list[0]["entry.201"], "CCJE")
        self.assertEqual(res_verbose.answers_list[0]["entry.202"], "BSHM")

        # 2. Direct validator normalization fills empty/placeholder free-text values only when no options list exists
        tuples_norm, _, _ = build_submission_payload(
            schema,
            {"entry.201": "N/A", "entry.202": "", "entry.203": "Track Alpha", "entry.204": "Custom Dept A"},
        )
        kv_norm = dict(tuples_norm)
        self.assertIn(kv_norm["entry.201"], ("DCS", "DBM", "CCJE", "DGTT", "DIT"))
        self.assertIn(kv_norm["entry.202"], NEMSU_CANTILAN_PROGRAMS)
        self.assertEqual(kv_norm["entry.203"], "Track Alpha")
        self.assertEqual(kv_norm["entry.204"], "Custom Dept A")

        # 3. Heuristic fallback covers all 10 programs (with BSTM & BSHM, without BSEd) and all 5 departments
        fb_rows = heuristic_fallback_answers(schema, 12, start_index=1)
        self.assertEqual({r["entry.202"] for r in fb_rows}, set(NEMSU_CANTILAN_PROGRAMS))
        self.assertEqual({r["entry.201"] for r in fb_rows}, {"DCS", "DBM", "CCJE", "DGTT", "DIT"})
        self.assertTrue(all(r["entry.204"] in ("Custom Dept A", "Custom Dept B") for r in fb_rows))

    def test_malformed_llm_object_json_repair(self) -> None:
        # Exact broken outputs emitted by DevToolbox Llama 3.2 3B in production logs
        raw_missing_quote_eof = '{"f0": "4", "f1": "4", "f2": "4", "f3": "4", "f4": "4", "f5": "2", "f6": "2", "f7": "2", "f8": "2", "f9": "2}'
        parsed = extract_json_payload(raw_missing_quote_eof)
        self.assertIsInstance(parsed, dict)
        self.assertEqual(len(parsed), 10)
        self.assertEqual(parsed["f9"], "2")

        raw_missing_quote_mid = '{"f0": "4", "f1": "2, "f2": "3"}'
        parsed_mid = extract_json_payload(raw_missing_quote_mid)
        self.assertEqual(parsed_mid, {"f0": "4", "f1": "2", "f2": "3"})

        raw_unclosed_trunc = '{"f0": "4", "f1": "tru'
        self.assertEqual(extract_json_payload(raw_unclosed_trunc), {"f0": "4", "f1": "tru"})

        raw_mid_key_cut = '{"f0": "4", "f1": '
        self.assertEqual(extract_json_payload(raw_mid_key_cut), {"f0": "4"})

        raw_inner_brace = '{"f0": "hello {world}", "f1": "2}'
        self.assertEqual(extract_json_payload(raw_inner_brace), {"f0": "hello {world}", "f1": "2"})

    def test_compact_grid_row_questions_preserve_row_labels(self) -> None:
        from gform.ai_engine import _compact_fields_payload
        from gform.schema import FormField, FormOption

        long_hdr = (
            "Part III. Security Experiences and Incidents Tick (✓) Yes or No to tell us if any of these things "
            "have happened to you while using the NEMSU-Cantilan E-Learning Platform."
        )
        f1 = FormField(
            entry_id="1001",
            key="entry.1001",
            title=long_hdr,
            row_label="Has anyone else ever logged into your e-learning account?",
            raw_type=RawItemType.GRID,
            section_title="Part III. Security Experiences and Incidents",
            options=[FormOption(label="Yes"), FormOption(label="No")],
        )
        f2 = FormField(
            entry_id="1002",
            key="entry.1002",
            title="Untitled",
            row_label="Protect: Ensure strong passwords and 2FA.",
            raw_type=RawItemType.GRID,
            section_title="Section 1",
            options=[FormOption(label="4 - Always"), FormOption(label="1 - Never")],
        )
        schema = FormSchema(
            source_url="https://docs.google.com/forms/d/e/grid/viewform",
            resolved_url="https://docs.google.com/forms/d/e/grid/viewform",
            view_url="https://docs.google.com/forms/d/e/grid/viewform",
            post_url="https://docs.google.com/forms/d/e/grid/formResponse",
            title="Grid Compact Test",
            description=None,
            confirmation_message=None,
            email_mode=EmailMode.NONE,
            fbzx="1",
            fvv="1",
            partial_response="[]",
            pages=[],
            fields=[f1, f2],
        )
        _, compact_fields, _ = _compact_fields_payload(schema, schema.fields, dedupe_options=False)
        self.assertIn("Has anyone else ever logged into your e-learning account?", compact_fields[0]["q"])
        self.assertEqual(compact_fields[1]["q"], "Protect: Ensure strong passwords and 2FA.")

    def test_large_83_field_auto_cascade_skips_pollinations_and_retries_devtoolbox(self) -> None:
        import gform.ai_engine as ai_eng

        ai_eng._POLLINATIONS_NEXT_READY_AT = 0.0
        self.addCleanup(setattr, ai_eng, "_POLLINATIONS_NEXT_READY_AT", 0.0)
        raw_items = [
            [
                i + 1,
                f"Security check item #{i + 1}",
                None,
                2,
                [[10000 + i, [["4 - Always", None, None, None, 0], ["3 - Often", None, None, None, 0]], 1]],
            ]
            for i in range(83)
        ]
        data = [None, [None, raw_items, None, None, None, None, None, None, "83-Field Cyber Posture Survey"]]
        schema = parse_form_html(
            "https://docs.google.com/forms/d/e/large83/viewform",
            "https://docs.google.com/forms/d/e/large83/viewform",
            _wrap_fb_html(data),
        )
        self.assertEqual(len(schema.fields), 83)

        import threading

        invoked_providers: list[str] = []
        slice_lock = threading.Lock()
        slice_attempts = {"n": 0}

        def fake_invoke(provider_id, sys_m, usr_m, cfg, wait_for_cooldown=True, stop_check=None):
            with slice_lock:
                invoked_providers.append(provider_id)
                if provider_id == "devtoolbox":
                    slice_attempts["n"] += 1
                    cur = slice_attempts["n"]
                else:
                    cur = 0
            if provider_id == "devtoolbox":
                # Simulate transient 429 on first slice call, plus broken trailing quote output
                if cur == 1:
                    raise AIProviderError("DevToolbox AI rate limit reached.", retry_after=1.2, rate_limited=True)
                keys = [f"f{k}" for k in range(12) if f'"f{k}"' in usr_m]
                pairs = [f'"{k}": "4"' for k in keys[:-1]] + [f'"{keys[-1]}": "3']
                return "{" + ", ".join(pairs) + "}", "devtoolbox", "llama-3.2-3b-instruct"
            raise AssertionError(f"Unexpected provider {provider_id} called for 83-field anonymous auto cascade")

        with patch.dict(os.environ, {"VERCEL": "1"}, clear=False), patch(
            "gform.ai_engine._invoke_single_provider", side_effect=fake_invoke
        ), patch("gform.ai_engine._sleep_cooperative"):
            res = generate_answer_batch(
                schema,
                "Balanced NEMSU students",
                1,
                AIConfig(provider="auto"),
                start_run_index=1,
            )

        self.assertNotIn("pollinations", invoked_providers)
        self.assertEqual(res.provider_used, "devtoolbox")
        self.assertEqual(len(res.answers_list), 1)
        self.assertEqual(len(res.answers_list[0]), 83)
        tuples, _, _ = build_submission_payload(schema, res.answers_list[0])
        self.assertEqual(len([k for k, _ in tuples if k.startswith("entry.")]), 83)

    def test_pollinations_payload_guard_and_single_cascade_attempt(self) -> None:
        import gform.ai_engine as ai_eng
        from gform.ai_engine import _call_pollinations, _set_pollinations_cooldown

        ai_eng._POLLINATIONS_NEXT_READY_AT = 0.0
        self.addCleanup(setattr, ai_eng, "_POLLINATIONS_NEXT_READY_AT", 0.0)

        _set_pollinations_cooldown(45.0)
        # Huge payload (>3.3KB) must fail immediately WITHOUT waiting 45s or sending HTTP
        start = time.monotonic()
        with self.assertRaises(AIProviderError) as ctx:
            _call_pollinations("sys", "x" * 4000, "openai-fast", "", wait_for_cooldown=True)
        self.assertLess(time.monotonic() - start, 1.0)
        self.assertFalse(ctx.exception.rate_limited)

        # Small form on auto cascade with active cooldown on Vercel skips Pollinations cleanly (0 attempts)
        data = [None, [None, [[1, "Name", None, 0, [[111, None, 1]]]], None, None, None, None, None, None, "Small"]]
        schema = parse_form_html(
            "https://docs.google.com/forms/d/e/small/viewform",
            "https://docs.google.com/forms/d/e/small/viewform",
            _wrap_fb_html(data),
        )
        seen_cooldown: list[str] = []

        def fake_fail_cooldown(provider_id, sys_m, usr_m, cfg, wait_for_cooldown=True, stop_check=None):
            seen_cooldown.append(provider_id)
            raise AIProviderError(f"{provider_id} failed", rate_limited=False)

        with patch.dict(os.environ, {"VERCEL": "1"}, clear=False), patch(
            "gform.ai_engine._invoke_single_provider", side_effect=fake_fail_cooldown
        ), patch("gform.ai_engine._sleep_cooperative"):
            with self.assertRaises(AIProviderError):
                generate_answer_batch(schema, "Test", 1, AIConfig(provider="auto"))
        self.assertEqual(seen_cooldown.count("pollinations"), 0)

        # When Pollinations cooldown is 0, auto cascade calls pollinations at most ONCE (no duplicate)
        ai_eng._POLLINATIONS_NEXT_READY_AT = 0.0
        seen: list[str] = []

        def fake_fail(provider_id, sys_m, usr_m, cfg, wait_for_cooldown=True, stop_check=None):
            seen.append(provider_id)
            raise AIProviderError(f"{provider_id} failed", rate_limited=False)

        with patch.dict(os.environ, {"VERCEL": "1"}, clear=False), patch(
            "gform.ai_engine._invoke_single_provider", side_effect=fake_fail
        ), patch("gform.ai_engine._sleep_cooperative"):
            with self.assertRaises(AIProviderError):
                generate_answer_batch(schema, "Test", 1, AIConfig(provider="auto"))
        self.assertEqual(seen.count("pollinations"), 1)


class TestWebAPIAndLiveForms(unittest.TestCase):
    def test_flask_api_dry_run_job_and_export(self) -> None:
        active_key, _, _ = _use_isolated_auth(self)
        headers = {"X-Access-Key": active_key}
        client = web_app.app.test_client()
        h = client.get("/api/health")
        self.assertEqual(h.status_code, 200)
        self.assertTrue(h.get_json()["ok"])

        sample_data = [None, [None, [[1, "Name", None, 0, [[111, None, 1]]], [2, "Mood", None, 2, [[222, [["Good", None, None, None, 0], ["Great", None, None, None, 0]], 1]]]], None, None, None, None, None, None, "Mock Survey"]]
        mock_html = _wrap_fb_html(sample_data)
        mock_schema = parse_form_html("https://docs.google.com/forms/d/e/mock/viewform", "https://docs.google.com/forms/d/e/mock/viewform", mock_html)

        with patch("gform.runner.fetch_and_parse_form", return_value=(mock_schema, httpx.Cookies())), patch(
            "gform.runner.generate_answer_batch",
            return_value=AIGenerationResult(
                answers_list=[
                    {"entry.111": "Alex", "entry.222": "Good"},
                    {"entry.111": "Sam", "entry.222": "Great"},
                ],
                provider_used="mock_ai",
                model_used="mock-model",
                is_ai=True,
            ),
        ):
            res = client.post(
                "/api/jobs",
                headers=headers,
                json={
                    "urls": ["https://docs.google.com/forms/d/e/mock/viewform"],
                    "runs_per_form": 2,
                    "dry_run": True,
                    "user_input": "Test users",
                    "ai": {"provider": "auto"},
                },
            )
            self.assertEqual(res.status_code, 201)
            job_id = res.get_json()["job_id"]

            summary = None
            for _ in range(40):
                jr = client.get(f"/api/jobs/{job_id}", headers=headers).get_json()["summary"]
                if jr["status"] == "completed":
                    summary = jr
                    break
                time.sleep(0.05)

            self.assertIsNotNone(summary)
            self.assertEqual(summary["success_count"], 2)
            self.assertEqual(summary["records"][0]["readable_answers"]["Name"], "Alex")

            csv_resp = client.get(f"/api/jobs/{job_id}/export?format=csv", headers=headers)
            self.assertEqual(csv_resp.status_code, 200)
            self.assertIn("Mock Survey", csv_resp.get_data(as_text=True))

    def test_live_public_forms_readonly_inspect(self) -> None:
        # Read-only GET /viewform check against the two public test forms (0 submissions sent)
        urls = [
            "https://docs.google.com/forms/d/e/1FAIpQLSdwcwvrOeBG200L0tCSUHc1MLebycACWIi3qw0UBK31GE26Yg/viewform",
            "https://docs.google.com/forms/d/e/1FAIpQLSezUGYpq5iV9fUXymNoGzogcZgAqHuNBY-dOLR6LSDy2yub1g/viewform",
        ]
        for url in urls:
            schema, _ = fetch_and_parse_form(url)
            self.assertFalse(schema.is_blocked)
            self.assertGreater(len(schema.fields), 3)
            self.assertTrue(schema.post_url.endswith("/formResponse"))

    def test_custom_nextjs_survey_parse_encode_and_submit(self) -> None:
        from gform.custom_nextjs import parse_custom_nextjs_survey
        from gform.submitter import submit_form_payload

        fake_html = "<html><head><title>Custom Campus Survey</title><meta name='description' content='Desc'></head></html>"
        fake_chunk = (
            'let s=(0,n.createServerReference)("404a2f4e2fd7a5292c8cb4e9d76fe1a6d0558911f4",n.callServer,void 0,n.findSourceMapURL,"submitSurvey"),'
            'u=[{key:"yearLevel",number:5,label:"Year Level",options:["1st Year","2nd Year"]}],'
            'm=[{value:4,label:"Always"},{value:3,label:"Often"},{value:2,label:"Seldom"},{value:1,label:"Never"}],'
            'p=[{id:"s1",roman:"I",title:"Device Use",items:[{id:"1.1",text:"I connect my laptop.",risk:!0}]}];'
        )
        schema = parse_custom_nextjs_survey(
            "https://custom.example.org/",
            "https://custom.example.org/",
            fake_html,
            fake_chunk,
            "404a2f4e2fd7a5292c8cb4e9d76fe1a6d0558911f4",
        )
        self.assertEqual(schema.form_kind, "custom_nextjs_survey")
        self.assertEqual(schema.custom_meta["action_id"], "404a2f4e2fd7a5292c8cb4e9d76fe1a6d0558911f4")

        tuples, readable, visited = build_submission_payload(
            schema,
            {
                "name": "",
                "email": "student@example.com",
                "age": "21",
                "program": "Bachelor of Science in Computer Science",
                "yearLevel": "2nd Year",
                "rating:1.1": "4 - Always",
                "comments": "Nice survey",
            },
        )
        self.assertEqual(visited, [0, 1, 2])
        self.assertEqual(readable["4. Program / Course"], "BSCS")

        captured = []

        def handler(req: httpx.Request) -> httpx.Response:
            captured.append((req.method, str(req.url), dict(req.headers), req.read().decode("utf-8")))
            return httpx.Response(200, text='0:{"a":"$@1"}\n1:{"ok":true}\n')

        transport = httpx.MockTransport(handler)
        orig_client = httpx.Client

        def fake_client(*args, **kwargs):
            kwargs["transport"] = transport
            return orig_client(*args, **kwargs)

        with patch("gform.submitter.httpx.Client", side_effect=fake_client):
            res = submit_form_payload(schema, tuples)

        self.assertTrue(res.ok)
        self.assertEqual(len(captured), 1)
        method, post_url, hdrs, body_str = captured[0]
        self.assertEqual(method, "POST")
        self.assertEqual(post_url, "https://custom.example.org/")
        self.assertEqual(hdrs.get("next-action"), "404a2f4e2fd7a5292c8cb4e9d76fe1a6d0558911f4")
        sent_arr = json.loads(body_str)
        self.assertEqual(sent_arr[0]["program"], "BSCS")
        self.assertEqual(sent_arr[0]["age"], 21)
        self.assertEqual(sent_arr[0]["ratings"]["1.1"], 4)

    def test_live_custom_nextjs_site_readonly_inspect(self) -> None:
        schema, _ = fetch_and_parse_form("https://form.vincewarrenpradas.tech/")
        self.assertEqual(schema.form_kind, "custom_nextjs_survey")
        self.assertEqual(len(schema.pages), 6)
        self.assertEqual(len(schema.fields), 30)
        self.assertTrue(schema.custom_meta.get("action_id"))


class TestAuthAdminAndVercel(unittest.TestCase):
    def test_key_lifecycle_ip_lock_quota_and_revocation(self) -> None:
        _use_isolated_auth(self, admin_password="super-secret-admin")
        client = web_app.app.test_client()

        # 1. Missing key rejected on protected routes
        r_missing = client.post("/api/inspect", json={"url": "https://docs.google.com/forms/d/e/x/viewform"})
        self.assertEqual(r_missing.status_code, 401)
        self.assertEqual(r_missing.get_json()["code"], "missing_key")

        # 2. User generates self-service key -> starts pending and blocked until admin approves
        r_req = client.post(
            "/api/keys/request",
            headers={"X-Vercel-Forwarded-For": "198.51.100.10", "User-Agent": "TestBrowser/1.0"},
            json={"label": "Thesis Buyer 1"},
        )
        self.assertEqual(r_req.status_code, 201)
        req_body = r_req.get_json()
        raw_key = req_body["key"]
        key_id = req_body["record"]["key_id"]
        self.assertEqual(req_body["record"]["status"], "pending")
        self.assertEqual(req_body["record"]["max_ips"], 1)

        r_pending = client.post(
            "/api/run-chunk",
            headers={"X-Access-Key": raw_key, "X-Vercel-Forwarded-For": "198.51.100.10"},
            json={"url": "https://docs.google.com/forms/d/e/x/viewform", "count": 1},
        )
        self.assertEqual(r_pending.status_code, 403)
        self.assertEqual(r_pending.get_json()["code"], "pending_approval")

        # 3. Admin login fails with wrong password, succeeds with real password
        self.assertEqual(client.get("/api/admin/overview").status_code, 401)
        self.assertEqual(client.post("/api/admin/login", json={"password": "wrong"}).status_code, 401)
        r_login = client.post("/api/admin/login", json={"password": "super-secret-admin"})
        self.assertEqual(r_login.status_code, 200)

        r_over = client.get("/api/admin/overview")
        self.assertEqual(r_over.status_code, 200)
        self.assertEqual(r_over.get_json()["stats"]["pending_keys"], 1)

        # Admin approves key with 1 IP limit and 3 max runs
        r_patch = client.patch(
            f"/api/admin/keys/{key_id}",
            json={"status": "active", "max_ips": 1, "max_runs": 3, "admin_note": "Approved"},
        )
        self.assertEqual(r_patch.status_code, 200)
        self.assertEqual(r_patch.get_json()["record"]["status"], "active")

        # 4. Authorized stateless /api/run-chunk from IP1 succeeds and consumes quota
        sample_data = [None, [None, [[1, "Name", None, 0, [[111, None, 1]]]], None, None, None, None, None, None, "Chunk Form"]]
        mock_schema = parse_form_html(
            "https://docs.google.com/forms/d/e/mockc/viewform",
            "https://docs.google.com/forms/d/e/mockc/viewform",
            _wrap_fb_html(sample_data),
        )
        schema_dict = mock_schema.to_dict()

        with patch(
            "app.generate_answer_batch",
            return_value=AIGenerationResult(
                answers_list=[{"entry.111": "Run A"}, {"entry.111": "Run B"}],
                provider_used="mock_ai",
                model_used="mock-m",
                is_ai=True,
            ),
        ), patch(
            "app.submit_form_payload",
            return_value=SubmissionResult(ok=True, status_code=200, blocked=False, message="Recorded", errors=[]),
        ):
            r_chunk = client.post(
                "/api/run-chunk",
                headers={"X-Access-Key": raw_key, "X-Vercel-Forwarded-For": "198.51.100.10"},
                json={
                    "schema": schema_dict,
                    "count": 2,
                    "start_run_index": 1,
                    "dry_run": False,
                    "user_input": "Test",
                    "ai": {"provider": "auto"},
                },
            )
            self.assertEqual(r_chunk.status_code, 200)
            chunk_body = r_chunk.get_json()
            self.assertEqual(len(chunk_body["records"]), 2)
            self.assertEqual(chunk_body["key"]["bound_ips"], ["198.51.100.10"])
            self.assertEqual(chunk_body["key"]["runs_used"], 2)

        # 5. Different IP blocked (anti-sharing / anti-resell) and logged
        r_ip2 = client.post(
            "/api/run-chunk",
            headers={"X-Access-Key": raw_key, "X-Vercel-Forwarded-For": "203.0.113.77"},
            json={"schema": schema_dict, "count": 1},
        )
        self.assertEqual(r_ip2.status_code, 403)
        self.assertEqual(r_ip2.get_json()["code"], "ip_mismatch")

        r_over2 = client.get("/api/admin/overview").get_json()
        self.assertGreaterEqual(r_over2["stats"]["ip_violations"], 1)
        self.assertTrue(any(lg["status"] == "blocked_ip_mismatch" and lg["client_ip"] == "203.0.113.77" for lg in r_over2["logs"]))

        # 6. Quota overflow from bound IP rejected cleanly
        r_quota = client.post(
            "/api/run-chunk",
            headers={"X-Access-Key": raw_key, "X-Vercel-Forwarded-For": "198.51.100.10"},
            json={"schema": schema_dict, "count": 2},
        )
        self.assertEqual(r_quota.status_code, 403)
        self.assertEqual(r_quota.get_json()["code"], "quota_exceeded")

        # 7. Admin revokes key -> immediate 403
        r_rev = client.patch(f"/api/admin/keys/{key_id}", json={"status": "revoked"})
        self.assertEqual(r_rev.status_code, 200)
        r_after_rev = client.post(
            "/api/inspect",
            headers={"X-Access-Key": raw_key, "X-Vercel-Forwarded-For": "198.51.100.10"},
            json={"url": "https://docs.google.com/forms/d/e/mockc/viewform"},
        )
        self.assertEqual(r_after_rev.status_code, 403)
        self.assertEqual(r_after_rev.get_json()["code"], "revoked")

    def test_schema_roundtrip_and_ssrf_guard(self) -> None:
        raw_key, _, _ = _use_isolated_auth(self)
        client = web_app.app.test_client()

        data = [
            None,
            [
                None,
                [
                    [1, "Pick", None, 2, [[1001, [["Yes", None, None, None, 0], ["No", None, None, None, 0]], 1]]],
                ],
                None,
                None,
                None,
                None,
                None,
                None,
                "Roundtrip",
            ],
        ]
        schema = parse_form_html(
            "https://docs.google.com/forms/d/e/rt/viewform",
            "https://docs.google.com/forms/d/e/rt/viewform",
            _wrap_fb_html(data),
        )
        rebuilt = FormSchema.from_dict(schema.to_dict())
        self.assertEqual(rebuilt.title, schema.title)
        self.assertEqual(rebuilt.post_url, schema.post_url)
        self.assertEqual(rebuilt.fields[0].entry_id, "1001")
        self.assertEqual(rebuilt.fields[0].key, "entry.1001")
        self.assertEqual([o.label for o in rebuilt.fields[0].options], ["Yes", "No"])

        # Custom Next.js schema roundtrip must preserve form_kind & custom_meta (action_id, origin)
        from gform.custom_nextjs import parse_custom_nextjs_survey

        fake_html = "<html><head><title>Custom Survey RT</title></head></html>"
        fake_chunk = (
            'let s=(0,n.createServerReference)("deadbeef0123456789abcdef0123456789abcdef",n.callServer,void 0,n.findSourceMapURL,"submitSurvey"),'
            'u=[{key:"yearLevel",number:5,label:"Year Level",options:["1st Year"]}],'
            'm=[{value:4,label:"Always"}],'
            'p=[{id:"s1",roman:"I",title:"Device Use",items:[{id:"1.1",text:"Laptop",risk:!0}]}];'
        )
        custom_schema = parse_custom_nextjs_survey(
            "https://custom.example.org/",
            "https://custom.example.org/",
            fake_html,
            fake_chunk,
            "deadbeef0123456789abcdef0123456789abcdef",
        )
        custom_dict = custom_schema.to_dict()
        self.assertEqual(custom_dict["custom_meta"]["action_id"], "deadbeef0123456789abcdef0123456789abcdef")
        rebuilt_custom = FormSchema.from_dict(custom_dict)
        self.assertEqual(rebuilt_custom.form_kind, "custom_nextjs_survey")
        self.assertEqual(rebuilt_custom.custom_meta.get("action_id"), "deadbeef0123456789abcdef0123456789abcdef")
        self.assertEqual(rebuilt_custom.custom_meta.get("origin"), "https://custom.example.org")

        # Missing action_id must NOT trigger unnecessary AI answer repair
        from gform.submitter import should_attempt_ai_repair

        self.assertFalse(
            should_attempt_ai_repair(
                SubmissionResult(
                    ok=False,
                    status_code=0,
                    message="Missing Next.js Server Action ID for custom survey.",
                    errors=["Missing action_id in schema.custom_meta."],
                )
            )
        )
        self.assertTrue(
            should_attempt_ai_repair(
                SubmissionResult(ok=False, status_code=200, message="Invalid", errors=["Required question"])
            )
        )

        # Client-supplied cached schema pointing to loopback must be rejected (400)
        evil_schema = schema.to_dict()
        evil_schema["post_url"] = "http://127.0.0.1:8080/steal"
        res = client.post(
            "/api/run-chunk",
            headers={"X-Access-Key": raw_key},
            json={"schema": evil_schema, "count": 1, "dry_run": True},
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("Disallowed", res.get_json()["error"])

    def test_turso_http_pipeline_backend(self) -> None:
        captured: list[tuple[str, str, dict]] = []

        def handler(req: httpx.Request) -> httpx.Response:
            payload = json.loads(req.read().decode("utf-8"))
            captured.append((str(req.url), req.headers.get("authorization", ""), payload))
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "type": "ok",
                            "response": {
                                "type": "execute",
                                "result": {
                                    "cols": [{"name": "key_id"}, {"name": "max_runs"}],
                                    "rows": [[{"type": "text", "value": "k_123"}, {"type": "integer", "value": "50"}]],
                                },
                            },
                        },
                        {"type": "ok", "response": {"type": "close"}},
                    ]
                },
            )

        transport = httpx.MockTransport(handler)
        orig_client = httpx.Client

        def fake_client(*args, **kwargs):
            kwargs["transport"] = transport
            return orig_client(*args, **kwargs)

        with patch.dict(
            os.environ,
            {"TURSO_DATABASE_URL": "libsql://demo-user.turso.io", "TURSO_AUTH_TOKEN": "turso-tok"},
            clear=False,
        ):
            store = SQLStore()
            self.assertEqual(store.backend_name, "turso")
            with patch("gform.storage.httpx.Client", side_effect=fake_client):
                rows = store.query("SELECT key_id, max_runs FROM access_keys WHERE key_id = ?", ("k_123",))

        self.assertEqual(len(captured), 1)
        url, auth_hdr, sent = captured[0]
        self.assertEqual(url, "https://demo-user.turso.io/v2/pipeline")
        self.assertEqual(auth_hdr, "Bearer turso-tok")
        self.assertEqual(sent["requests"][0]["stmt"]["args"], [{"type": "text", "value": "k_123"}])
        self.assertEqual(rows, [{"key_id": "k_123", "max_runs": 50}])

    def test_dotenv_loader_respects_existing_env(self) -> None:
        with tempfile.TemporaryDirectory(prefix="gform_dotenv_") as tmp_dir:
            env_path = Path(tmp_dir) / ".env"
            env_path.write_text(
                "# Comment\nGFORM_TEST_A=hello_world\nGFORM_TEST_B='quoted_val'\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"GFORM_TEST_B": "already_set"}, clear=False):
                os.environ.pop("GFORM_TEST_A", None)
                web_app._load_dotenv(env_path)
                self.assertEqual(os.environ.get("GFORM_TEST_A"), "hello_world")
                self.assertEqual(os.environ.get("GFORM_TEST_B"), "already_set")

    def test_api_unexpected_error_returns_json_never_html(self) -> None:
        raw_key, _, _ = _use_isolated_auth(self)
        client = web_app.app.test_client()
        orig_prop = web_app.app.config.get("PROPAGATE_EXCEPTIONS")
        web_app.app.config["PROPAGATE_EXCEPTIONS"] = False
        try:
            with patch.object(web_app.auth_manager, "authorize_request", side_effect=RuntimeError("boom")):
                res = client.post(
                    "/api/inspect",
                    headers={"X-Access-Key": raw_key},
                    json={"urls": ["https://docs.google.com/forms/d/e/x/viewform"]},
                )
        finally:
            web_app.app.config["PROPAGATE_EXCEPTIONS"] = orig_prop
        self.assertEqual(res.status_code, 500)
        self.assertTrue(res.is_json)
        self.assertEqual(res.get_json()["ok"], False)
        self.assertIn("boom", res.get_json()["error"])

    def test_submit_retries_transient_503_then_succeeds(self) -> None:
        from gform.submitter import submit_form_payload

        data = [None, [None, [[1, "Name", None, 0, [[1001, None, 1]]]], None, None, None, None, None, None, "Retry Form"]]
        schema = parse_form_html(
            "https://docs.google.com/forms/d/e/x/viewform",
            "https://docs.google.com/forms/d/e/x/viewform",
            _wrap_fb_html(data),
        )
        post_calls = 0

        def handler(req: httpx.Request) -> httpx.Response:
            nonlocal post_calls
            if req.method == "GET":
                return httpx.Response(200, text="<input type='hidden' name='fbzx' value='tk-1'>")
            post_calls += 1
            if post_calls == 1:
                return httpx.Response(503, text="Service Unavailable")
            return httpx.Response(200, text="<div>Your response has been recorded.</div>")

        transport = httpx.MockTransport(handler)
        orig_client = httpx.Client

        def fake_client(*args, **kwargs):
            kwargs["transport"] = transport
            return orig_client(*args, **kwargs)

        tuples, _, _ = build_submission_payload(schema, {"entry.1001": "Jane"})
        with patch("gform.submitter.httpx.Client", side_effect=fake_client), patch(
            "gform.submitter.time.sleep"
        ) as mocked_sleep:
            res = submit_form_payload(schema, tuples, fresh_session=True)

        self.assertTrue(res.ok)
        self.assertEqual(post_calls, 2)
        mocked_sleep.assert_called_once()

    def test_devtoolbox_dynamic_slice_size_on_multi_count_and_500_plus_cap(self) -> None:
        raw_items = [
            [i + 1, f"Q{i + 1}", None, 0, [[2000 + i, None, 1]]]
            for i in range(12)
        ]
        data = [None, [None, raw_items, None, None, None, None, None, None, "Multi Count"]]
        schema = parse_form_html(
            "https://docs.google.com/forms/d/e/mc/viewform",
            "https://docs.google.com/forms/d/e/mc/viewform",
            _wrap_fb_html(data),
        )

        slice_field_counts: list[int] = []

        def fake_invoke(provider_id, sys_m, usr_m, cfg, wait_for_cooldown=True, stop_check=None):
            keys = [f"f{k}" for k in range(12) if f'"f{k}"' in usr_m]
            slice_field_counts.append(len(keys))
            rows = [{k: f"Ans {r}-{k}" for k in keys} for r in range(2)]
            return json.dumps(rows), "devtoolbox", "llama-3.2-3b-instruct"

        with patch("gform.ai_engine._invoke_single_provider", side_effect=fake_invoke):
            res = generate_answer_batch(schema, "Test", 2, AIConfig(provider="devtoolbox"))

        self.assertEqual(len(res.answers_list), 2)
        self.assertEqual(len(res.answers_list[0]), 12)
        # count=2 splits 12 fields into 5 + 5 + 2 instead of one 24-pair slice
        self.assertEqual(sorted(slice_field_counts), [2, 5, 5])

        # Local /api/jobs cap raised above 500 up to 2000
        raw_key, _, _ = _use_isolated_auth(self)
        client = web_app.app.test_client()
        captured_runs: list[int] = []

        class _DummyJob:
            job_id = "job_cap"

            def summary(self):
                return {"job_id": "job_cap", "status": "running"}

        def fake_start_job(**kwargs):
            captured_runs.append(kwargs["runs_per_form"])
            return _DummyJob()

        with patch.object(web_app.job_manager, "start_job", side_effect=fake_start_job):
            r = client.post(
                "/api/jobs",
                headers={"X-Access-Key": raw_key},
                json={
                    "urls": ["https://docs.google.com/forms/d/e/mc/viewform"],
                    "runs_per_form": 1000,
                    "dry_run": True,
                },
            )
        self.assertEqual(r.status_code, 201)
        self.assertEqual(captured_runs, [1000])

    def test_azure_foundry_responses_endpoint_and_fallback(self) -> None:
        from gform.ai_engine import _call_openai_compatible, _resolve_openai_endpoint

        az_url = "https://ttsfacelessyt-resource.services.ai.azure.com/openai/v1/responses"
        ep, is_resp, host = _resolve_openai_endpoint(az_url)
        self.assertEqual(ep, az_url)
        self.assertTrue(is_resp)
        self.assertEqual(host, "ttsfacelessyt-resource.services.ai.azure.com")

        ep2, is_resp2, _ = _resolve_openai_endpoint("https://api.example.org/v1/")
        self.assertEqual(ep2, "https://api.example.org/v1/chat/completions")
        self.assertFalse(is_resp2)

        captured: list[tuple[str, dict, dict]] = []

        def handler(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.read().decode("utf-8"))
            captured.append((str(req.url), dict(req.headers), body))
            if body.get("model") == "custom-reasoning-deploy":
                if "api-key" in req.headers and len(captured) == 1:
                    return httpx.Response(401, json={"error": "Use bearer"})
                if "temperature" in body:
                    return httpx.Response(400, json={"error": "Unsupported parameter: 'temperature'"})
                return httpx.Response(200, json={"model": "custom-reasoning-deploy", "output_text": '{"f0": "Blue"}'})
            if str(req.url).endswith("/responses"):
                return httpx.Response(
                    200,
                    json={
                        "id": "resp_1",
                        "model": "gpt-5-mini",
                        "output": [
                            {"type": "reasoning", "summary": []},
                            {
                                "type": "message",
                                "role": "assistant",
                                "content": [{"type": "output_text", "text": '{"f0": "Cobalt Blue"}'}],
                            },
                        ],
                    },
                )
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": '{"f0": "Emerald Green"}'}}]},
            )

        transport = httpx.MockTransport(handler)
        orig_client = httpx.Client

        def fake_client(*args, **kwargs):
            kwargs["transport"] = transport
            return orig_client(*args, **kwargs)

        data = [None, [None, [[1, "Favorite Color", None, 0, [[1001, None, 1]]]], None, None, None, None, None, None, "Azure Test"]]
        schema = parse_form_html("https://docs.google.com/forms/d/e/az/viewform", "https://docs.google.com/forms/d/e/az/viewform", _wrap_fb_html(data))

        with patch("gform.ai_engine.httpx.Client", side_effect=fake_client):
            # 1. Custom deployment triggering 401 api-key -> Bearer fallback AND 400 temperature strip
            txt, used_m = _call_openai_compatible(az_url, "sys", "usr", "custom-reasoning-deploy", "my-az-key")
            self.assertEqual(txt, '{"f0": "Blue"}')
            self.assertEqual(used_m, "custom-reasoning-deploy")

            # 2. Full generate_answer_batch hitting Azure Foundry /openai/v1/responses with gpt-5-mini
            res = generate_answer_batch(
                schema,
                "Test",
                1,
                AIConfig(provider="custom", base_url=az_url, model="gpt-5-mini", api_key="az-secret"),
            )
            self.assertEqual(res.provider_used, "custom")
            self.assertEqual(res.answers_list[0]["entry.1001"], "Cobalt Blue")

            # 3. Standard /v1/chat/completions still works
            txt_std, _ = _call_openai_compatible("https://api.example.org/v1", "sys", "usr", "gpt-4o-mini", "sk-std")
            self.assertEqual(txt_std, '{"f0": "Emerald Green"}')

        # Verify request formats sent on Azure gpt-5-mini call (index 3) and standard call (index 4)
        az_url_sent, az_hdrs, az_body = captured[3]
        self.assertEqual(az_url_sent, az_url)
        self.assertEqual(az_hdrs.get("api-key"), "az-secret")
        self.assertIn("Output ONLY valid raw JSON", az_body.get("instructions", ""))
        self.assertIn("Title: Azure Test", az_body.get("input", ""))
        self.assertNotIn("temperature", az_body)
        self.assertNotIn("messages", az_body)

        std_url_sent, std_hdrs, std_body = captured[4]
        self.assertEqual(std_url_sent, "https://api.example.org/v1/chat/completions")
        self.assertEqual(std_hdrs.get("authorization"), "Bearer sk-std")
        self.assertIn("messages", std_body)

    def test_hybrid_mode_reduces_83_field_survey_and_aligns_scale_polarity(self) -> None:
        from gform.ai_engine import recommended_batch_size

        desc_likert = [["4 - Always", None, None, None, 0], ["3 - Often", None, None, None, 0], ["2 - Seldom", None, None, None, 0], ["1 - Never", None, None, None, 0]]
        asc_likert = [["1 - Never", None, None, None, 0], ["2 - Seldom", None, None, None, 0], ["3 - Often", None, None, None, 0], ["4 - Always", None, None, None, 0]]
        grid_rows = [
            [2000 + i, desc_likert if i % 2 == 0 else asc_likert, 1, [f"Grid row #{i + 1}"]]
            for i in range(77)
        ]
        raw_items = [
            [1, "Consent", None, 2, [[1001, [["Yes", None, None, None, 0], ["No", None, -1, None, 0]], 1]]],
            [2, "Year Level", None, 2, [[1002, [["1st Year", None, None, None, 0], ["2nd Year", None, None, None, 0], ["3rd Year", None, None, None, 0]], 1]]],
            [3, "Feedback 1", None, 1, [[1003, None, 1]]],
            [4, "Feedback 2", None, 1, [[1004, None, 1]]],
            [5, "Feedback 3", None, 0, [[1005, None, 1]]],
            [6, "Feedback 4", None, 0, [[1006, None, 1]]],
            [7, "Security Posture Grid", None, 7, grid_rows],
        ]
        data = [None, [None, raw_items, None, None, None, None, None, None, "83-Field Hybrid Survey"]]
        schema = parse_form_html(
            "https://docs.google.com/forms/d/e/hyb/viewform",
            "https://docs.google.com/forms/d/e/hyb/viewform",
            _wrap_fb_html(data),
        )
        self.assertEqual(len(schema.fields), 83)

        # With Hybrid mode, recommended_batch_size drops effective AI fields to 6 -> full batch_size=4 even on DevToolbox
        self.assertEqual(recommended_batch_size(schema, AIConfig(provider="devtoolbox", batch_size=4, hybrid_mode=False)), 1)
        self.assertEqual(recommended_batch_size(schema, AIConfig(provider="devtoolbox", batch_size=4, hybrid_mode=True)), 4)

        seen_prompts: list[str] = []

        def fake_invoke(provider_id, sys_m, usr_m, cfg, wait_for_cooldown=True, stop_check=None):
            seen_prompts.append(usr_m)
            # Only f0..f5 (6 AI fields) should appear in the prompt — never all 83!
            self.assertIn('"f5"', usr_m)
            self.assertNotIn('"f6"', usr_m)
            rows = [
                {
                    "f0": "Yes",
                    "f1": "2nd Year",
                    "f2": f"Clear 2FA feedback #{i}",
                    "f3": f"Fast platform #{i}",
                    "f4": f"Strong passwords #{i}",
                    "f5": f"Good alerts #{i}",
                }
                for i in range(3)
            ]
            return json.dumps(rows), provider_id, "llama-3.1-8b-instant"

        with patch("gform.ai_engine._invoke_single_provider", side_effect=fake_invoke):
            res = generate_answer_batch(
                schema,
                "Positive satisfied students",
                3,
                AIConfig(provider="groq", api_key="k1", hybrid_mode=True),
            )

        self.assertEqual(len(seen_prompts), 1)
        self.assertEqual(res.provider_used, "groq+hybrid")
        self.assertTrue(res.is_ai)
        self.assertEqual(len(res.answers_list), 3)
        for row in res.answers_list:
            self.assertEqual(len(row), 83)
            tuples, _, _ = build_submission_payload(schema, row)
            self.assertEqual(len([k for k, _ in tuples if k.startswith("entry.")]), 83)

        # Positive prompt should skew both descending and ascending grids toward 3-4 options more than 1-2
        high_cnt = sum(
            1
            for row in res.answers_list
            for i in range(77)
            if row[f"entry.{2000 + i}"] in ("3 - Often", "4 - Always")
        )
        self.assertGreater(high_cnt, int(3 * 77 * 0.65))

        # Scale-only form finishes without calling any AI provider
        scale_only_data = [None, [None, [[7, "Scale Only Grid", None, 7, grid_rows[:5]]], None, None, None, None, None, None, "Scale Only"]]
        scale_schema = parse_form_html(
            "https://docs.google.com/forms/d/e/so/viewform",
            "https://docs.google.com/forms/d/e/so/viewform",
            _wrap_fb_html(scale_only_data),
        )
        with patch("gform.ai_engine._invoke_single_provider", side_effect=AssertionError("Should not invoke AI")):
            so_res = generate_answer_batch(
                scale_schema,
                "Balanced",
                2,
                AIConfig(provider="auto", hybrid_mode=True),
            )
        self.assertEqual(so_res.provider_used, "hybrid_local")
        self.assertFalse(so_res.is_ai)
        self.assertEqual(len(so_res.answers_list), 2)

    def test_roster_identities_used_for_names_and_gmail(self) -> None:
        from gform.ai_engine import _format_gmail_handle, _reset_identity_history, heuristic_fallback_answers
        from gform.roster_names import ROSTER_IDENTITIES

        self.assertGreater(len(ROSTER_IDENTITIES), 400)
        roster_full_names = {f"{fn} {ln}" for fn, ln in ROSTER_IDENTITIES}

        # Unicode / hyphen / apostrophe handling in email slugs
        self.assertTrue(_format_gmail_handle("Zyd Kyle", "Nuñez", 1).endswith("@gmail.com"))
        self.assertTrue(_format_gmail_handle("Court Jenkin's", "Juagpao", 2).isascii())

        _reset_identity_history()
        self.addCleanup(_reset_identity_history)

        data = [
            None,
            [
                None,
                [
                    [1, "Full Name", None, 0, [[101, None, 1]]],
                    [2, "Email Address", None, 0, [[102, None, 1]]],
                ],
                None,
                None,
                None,
                None,
                None,
                None,
                "Roster Test",
                None,
                [None, None, None, 2, None, None, 3],
            ],
        ]
        schema = parse_form_html(
            "https://docs.google.com/forms/d/e/roster/viewform",
            "https://docs.google.com/forms/d/e/roster/viewform",
            _wrap_fb_html(data),
        )
        fb = heuristic_fallback_answers(schema, 25, start_index=1)
        for row in fb:
            self.assertIn(row["entry.101"], roster_full_names)
            self.assertTrue(row["emailAddress"].endswith("@gmail.com"))
            self.assertTrue(row["emailAddress"].isascii())


    def test_per_run_overrides_list_prompts_and_partial_pins(self):
        from gform.ai_engine import build_generation_prompts
        from gform.schema import EmailMode, FormField, FormOption, FormPage, FormSchema

        f1 = FormField(
            entry_id="1001",
            key="entry.1001",
            title="Role",
            type_name="Multiple Choice",
            raw_type=2,
            required=True,
            options=[FormOption("Student"), FormOption("Instructor")],
        )
        f2 = FormField(
            entry_id="1002",
            key="entry.1002",
            title="Primary Connection",
            type_name="Multiple Choice",
            raw_type=2,
            required=True,
            options=[FormOption("Wi-Fi"), FormOption("Mobile Data")],
        )
        f3 = FormField(
            entry_id="1003",
            key="entry.1003",
            title="Feedback",
            type_name="Paragraph",
            raw_type=1,
            required=True,
        )
        schema = FormSchema(
            source_url="https://docs.google.com/forms/d/e/test/viewform",
            resolved_url="https://docs.google.com/forms/d/e/test/viewform",
            view_url="https://docs.google.com/forms/d/e/test/viewform",
            post_url="https://docs.google.com/forms/d/e/test/formResponse",
            title="Campus Tech Survey",
            description="Survey",
            confirmation_message=None,
            email_mode=EmailMode.NONE,
            fbzx="1",
            fvv="1",
            partial_response="[]",
            pages=[FormPage(index=0, section_id=None, title="Page 1", fields=[f1, f2, f3])],
            fields=[f1, f2, f3],
        )
        overrides_list = [
            {"entry.1001": "Instructor", "entry.1002": "Wi-Fi"},
            {"entry.1002": "Wi-Fi"},
        ]
        sys_msg, user_msg, alias_to_key = build_generation_prompts(
            schema=schema,
            user_input="Align feedback to role and connection.",
            count=2,
            overrides={},
            overrides_list=overrides_list,
            start_run_index=1,
        )
        self.assertIn("Pinned Per-Run Context", user_msg)
        self.assertIn('Role="Instructor"', user_msg)
        self.assertIn('Primary Connection="Wi-Fi"', user_msg)
        # Role is only pinned on run 1, so it must stay in target fields for run 2;
        # Primary Connection is pinned on all runs, so it is omitted from target fields.
        prompted_keys = set(alias_to_key.values())
        self.assertIn("entry.1001", prompted_keys)
        self.assertIn("entry.1003", prompted_keys)
        self.assertNotIn("entry.1002", prompted_keys)

    def test_api_run_chunk_applies_per_run_overrides_list(self):
        from gform.schema import EmailMode, FormField, FormOption, FormPage, FormSchema

        f1 = FormField(
            entry_id="2001",
            key="entry.2001",
            title="Role",
            type_name="Multiple Choice",
            raw_type=2,
            required=True,
            options=[FormOption("Student"), FormOption("Instructor")],
        )
        f2 = FormField(
            entry_id="2002",
            key="entry.2002",
            title="Comment",
            type_name="Short Answer",
            raw_type=0,
            required=True,
        )
        schema = FormSchema(
            source_url="https://docs.google.com/forms/d/e/test/viewform",
            resolved_url="https://docs.google.com/forms/d/e/test/viewform",
            view_url="https://docs.google.com/forms/d/e/test/viewform",
            post_url="https://docs.google.com/forms/d/e/test/formResponse",
            title="Quota Test Form",
            description="",
            confirmation_message=None,
            email_mode=EmailMode.NONE,
            fbzx="1",
            fvv="1",
            partial_response="[]",
            pages=[FormPage(index=0, section_id=None, title="Page 1", fields=[f1, f2])],
            fields=[f1, f2],
        )
        fake_ai_res = AIGenerationResult(
            answers_list=[
                {"entry.2001": "Student", "entry.2002": "Lab Wi-Fi is fast for teaching."},
                {"entry.2001": "Student", "entry.2002": "Campus study halls work well."},
            ],
            provider_used="mock",
            model_used="mock-1",
            is_ai=True,
            notes=[],
        )
        from types import SimpleNamespace

        fake_rec = SimpleNamespace(
            key_id="k1",
            key_prefix="test",
            label="Test Key",
            to_dict=lambda: {"key_id": "k1", "label": "Test Key", "remaining_runs": 100},
        )
        client = web_app.app.test_client()
        with patch.object(web_app, "_authorize_key", return_value=fake_rec), \
             patch.object(web_app.auth_manager, "log_usage"), \
             patch.object(web_app, "generate_answer_batch", return_value=fake_ai_res) as gen_mock:
            resp = client.post(
                "/api/run-chunk",
                headers={"X-Access-Key": "dummy"},
                json={
                    "url": schema.source_url,
                    "form_index": 1,
                    "schema": schema.to_dict(),
                    "count": 2,
                    "start_run_index": 1,
                    "dry_run": True,
                    "user_input": "Campus feedback",
                    "overrides": {},
                    "overrides_list": [{"entry.2001": "Instructor"}, {}],
                    "ai": {"provider": "auto"},
                },
            )
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data["ok"])
        self.assertEqual(len(data["records"]), 2)
        self.assertEqual(data["records"][0]["readable_answers"]["Role"], "Instructor")
        self.assertEqual(data["records"][1]["readable_answers"]["Role"], "Student")
        self.assertEqual(
            gen_mock.call_args.kwargs["overrides_list"],
            [{"entry.2001": "Instructor"}, {}],
        )

    def test_identity_source_ai_vs_roster_setting(self):
        from gform.ai_engine import _enforce_gmail_and_unique_identities, build_generation_prompts
        from gform.schema import EmailMode, FormField, FormPage, FormSchema

        f_name = FormField(
            entry_id="3001",
            key="entry.3001",
            title="Full Name",
            type_name="Short Answer",
            raw_type=0,
            required=True,
        )
        f_email = FormField(
            entry_id="3002",
            key="entry.3002",
            title="Email Address",
            type_name="Short Answer",
            raw_type=0,
            required=True,
        )
        schema = FormSchema(
            source_url="https://docs.google.com/forms/d/e/test/viewform",
            resolved_url="https://docs.google.com/forms/d/e/test/viewform",
            view_url="https://docs.google.com/forms/d/e/test/viewform",
            post_url="https://docs.google.com/forms/d/e/test/formResponse",
            title="Identity Source Test",
            description="",
            confirmation_message=None,
            email_mode=EmailMode.NONE,
            fbzx="1",
            fvv="1",
            partial_response="[]",
            pages=[FormPage(index=0, section_id=None, title="Page 1", fields=[f_name, f_email])],
            fields=[f_name, f_email],
        )

        _, roster_msg, _ = build_generation_prompts(
            schema=schema,
            user_input="Students",
            count=2,
            identity_source="roster",
        )
        _, ai_msg, _ = build_generation_prompts(
            schema=schema,
            user_input="Students",
            count=2,
            identity_source="ai",
        )
        self.assertIn("Suggested distinct identities", roster_msg)
        self.assertNotIn("Suggested distinct identities", ai_msg)

        rows_ai = [{"entry.3001": "Maria Santos", "entry.3002": "maria.santos@yahoo.com"}]
        _enforce_gmail_and_unique_identities(schema, rows_ai, identity_source="ai")
        self.assertEqual(rows_ai[0]["entry.3001"], "Maria Santos")
        self.assertEqual(rows_ai[0]["entry.3002"], "maria.santos@gmail.com")

        rows_roster = [{"entry.3001": "Maria Santos", "entry.3002": "maria.santos@yahoo.com"}]
        _enforce_gmail_and_unique_identities(schema, rows_roster, identity_source="roster")
        self.assertNotEqual(rows_roster[0]["entry.3001"], "Maria Santos")
        self.assertTrue(rows_roster[0]["entry.3002"].endswith("@gmail.com"))

    def test_usage_error_status_succeeded_only_quota_and_presence_offline(self):
        with tempfile.TemporaryDirectory() as tmpdir, patch.dict(
            os.environ,
            {
                "GFORM_DB_PATH": str(Path(tmpdir) / "live_audit.db"),
                "TURSO_DATABASE_URL": "",
                "TURSO_AUTH_TOKEN": "",
            },
        ):
            store = SQLStore()
            auth = AuthManager(store)
            raw_key, rec = auth.request_new_key("Test Renter", "10.0.0.1", "Mozilla/5.0")
            auth.update_key(rec.key_id, status="active", max_ips=1, max_runs=500)
            active = auth.authorize_request(raw_key, "10.0.0.1", "Mozilla/5.0", "run_chunk", requested_runs=5)

            # Partial chunk: 3 succeeded, 2 failed -> only 3 runs deducted, status='partial'
            auth.record_run_usage(
                active,
                "10.0.0.1",
                "Mozilla/5.0",
                "run_chunk",
                "https://docs.google.com/forms/d/e/test/viewform",
                requested_runs=5,
                succeeded_runs=3,
                failed_runs=2,
                detail="azure/gpt-4o · 3/5 ok · err: Validation failed",
                status="partial",
                consume_runs=3,
            )
            # Full failure chunk: 0 succeeded -> 0 runs deducted, status='error'
            auth.record_run_usage(
                active,
                "10.0.0.1",
                "Mozilla/5.0",
                "run_chunk",
                "https://docs.google.com/forms/d/e/test/viewform",
                requested_runs=4,
                succeeded_runs=0,
                failed_runs=4,
                detail="AI error (azure): 429",
                status="error",
                consume_runs=0,
            )
            refreshed = auth.get_key_by_id(rec.key_id)
            assert refreshed is not None
            self.assertEqual(refreshed.runs_used, 3)

            logs = auth.list_usage_logs(limit=10, key_id=rec.key_id)
            statuses = [lg["status"] for lg in logs]
            self.assertIn("error", statuses)
            self.assertIn("partial", statuses)

            # Presence: running tab -> online=1, running=1; offline beacon -> online=0, running=0, today=1
            auth.touch_presence("tab_abc12345", refreshed, "10.0.0.1", "Chrome", "running")
            p1 = auth.presence_overview()
            self.assertEqual(p1["online"], 1)
            self.assertEqual(p1["running"], 1)
            self.assertEqual(p1["today"], 1)

            auth.touch_presence("tab_abc12345", refreshed, "10.0.0.1", "Chrome", "offline")
            p2 = auth.presence_overview()
            self.assertEqual(p2["online"], 0)
            self.assertEqual(p2["running"], 0)
            self.assertEqual(p2["today"], 1)

    def test_admin_rag_assistant_auth_retrieval_and_fallback(self):
        from gform.admin_rag import answer_admin_rag

        client = web_app.app.test_client()
        unauth = client.post("/api/admin/assistant", json={"question": "Show IP alerts"})
        self.assertEqual(unauth.status_code, 401)

        with tempfile.TemporaryDirectory() as tmpdir, patch.dict(
            os.environ,
            {
                "GFORM_DB_PATH": str(Path(tmpdir) / "rag_test.db"),
                "TURSO_DATABASE_URL": "",
                "TURSO_AUTH_TOKEN": "",
                "GFORM_AI_API_KEY": "sk-dummy-test-key",
            },
        ):
            store = SQLStore()
            auth = AuthManager(store)
            raw_key, rec = auth.request_new_key("RAG Probe User", "203.0.113.10", "Chrome")
            auth.update_key(rec.key_id, status="active", max_ips=1, max_runs=500)
            auth.authorize_request(raw_key, "203.0.113.10", "Chrome", "inspect")
            with self.assertRaises(web_app.AuthError):
                auth.authorize_request(raw_key, "198.51.100.77", "Safari", "run_chunk", requested_runs=2)
            auth.touch_presence("vis_rag_123456", rec, "203.0.113.10", "Chrome", "running")

            captured_prompts: list[str] = []

            def _fake_invoke(provider_id, system_msg, user_msg, config, wait_for_cooldown=True, stop_check=None):
                captured_prompts.append(user_msg)
                return f"Key {rec.key_prefix} blocked IP 198.51.100.77", "azure", "gpt-4o"

            with patch("gform.admin_rag._invoke_single_provider", side_effect=_fake_invoke):
                res = answer_admin_rag(
                    question="Which key had an IP mismatch alert from 198.51.100.77 and is anyone online?",
                    auth_manager=auth,
                    sql_store=store,
                    project_root=ROOT,
                    job_manager=web_app.job_manager,
                    scope="all",
                )
            self.assertTrue(res["ok"])
            self.assertTrue(res["is_ai"])
            self.assertEqual(res["provider"], "azure")
            self.assertEqual(res["snapshot"]["keys"], 1)
            self.assertEqual(res["snapshot"]["ip_alerts"], 1)
            self.assertEqual(res["snapshot"]["online"], 1)
            self.assertIn("198.51.100.77", captured_prompts[0])
            self.assertIn("RAG Probe User", captured_prompts[0])
            self.assertNotIn("sk-dummy-test-key", captured_prompts[0])

            # Deterministic fallback when all LLM providers fail
            with patch("gform.admin_rag._invoke_single_provider", side_effect=AIProviderError("offline")):
                fb = answer_admin_rag(
                    question="How does presence_overview work in auth.py?",
                    auth_manager=auth,
                    sql_store=store,
                    project_root=ROOT,
                    scope="code",
                )
            self.assertTrue(fb["ok"])
            self.assertFalse(fb["is_ai"])
            self.assertEqual(fb["provider"], "local_rag")
            self.assertTrue(any(s["kind"] == "code" for s in fb["sources"]))

    def test_leading_section_header_preserves_empty_cover_page_and_page_history(self) -> None:
        raw_items = [
            [1695607713, "Part I. Respondent Profile", None, 8, None, None],
            [101, "Program/Course", None, 0, [[868306081, None, 1]]],
            [102, "Year level", None, 2, [[778741098, [["1st Year"], ["2nd Year"]], 1]]],
        ]
        data = [
            None,
            [
                "LETTER TO THE RESPONDENT",
                raw_items,
                None,
                None,
                None,
                None,
                None,
                None,
                "Campus Cyber Survey",
            ],
            None,
            "Campus Cyber Survey",
        ]
        schema = parse_form_html(
            "https://docs.google.com/forms/d/e/cover/viewform",
            "https://docs.google.com/forms/d/e/cover/viewform",
            _wrap_fb_html(data),
        )
        self.assertEqual(len(schema.pages), 2)
        self.assertEqual(schema.pages[0].index, 0)
        self.assertEqual(len(schema.pages[0].fields), 0)
        self.assertEqual(schema.pages[0].default_next_page, 1)
        self.assertEqual(schema.pages[1].index, 1)
        self.assertEqual(schema.pages[1].title, "Part I. Respondent Profile")
        self.assertEqual(len(schema.pages[1].fields), 2)
        self.assertEqual(schema.pages[1].default_next_page, -1)

        tuples, readable, visited = build_submission_payload(
            schema,
            {"entry.868306081": "BSCS", "entry.778741098": "2nd Year"},
        )
        self.assertEqual(visited, [0, 1])
        kv = dict(tuples)
        self.assertEqual(kv["pageHistory"], "0,1")
        self.assertEqual(kv["entry.868306081"], "BSCS")
        self.assertEqual(kv["entry.778741098"], "2nd Year")
        self.assertEqual(readable["Program/Course"], "BSCS")


if __name__ == "__main__":
    unittest.main()
