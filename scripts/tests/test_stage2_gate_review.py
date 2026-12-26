"""One-fault regressions for the second independent gate review."""
from copy import deepcopy
from decimal import Decimal
import os
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

import test_stage2_gates as base
from test_stage2_gates import Stack, SECRET, now


class ReviewStack(Stack):
    def __init__(self, fault=None, **kwargs):
        super().__init__(**kwargs)
        self.fault = fault
        self.budget_probes = []

    def handle(self, method, path, query, body, headers):
        if path == '/documents/upload-url' or path == '/documents/register' or path.endswith('/search'):
            self.budget_probes.append((path, self.limit('service', 'model_budget_usd_month'), Decimal(str(self.tables['model_months'][0]['reserved']))))
        admin = headers.get('Authorization') == 'Bearer ' + SECRET
        uid = self.tokens.get(headers.get('Authorization', '').removeprefix('Bearer '))
        if self.fault == 'column-key' and path == '/rest/v1/questions' and not admin and method == 'GET' and query.get('select') == ['correct_answer']:
            return 200, [{'correct_answer': 'another account key'}], {}
        if self.fault == 'column-xp' and path == '/rest/v1/users' and not admin and method == 'PATCH' and set(body) == {'total_xp'}:
            return 204, None, {}
        if self.fault == 'foreign-answer' and path.endswith('/answer') and method == 'POST':
            sid = path.split('/')[3]
            if any(row['id'] == sid and row['user_id'] != uid for row in self.tables['quiz_sessions']):
                return 400, {'detail': 'Wrong refusal'}, {}
        if path == '/documents/upload-url' and self.fault in {'no-service-storage', 'pending-uncounted'}:
            saved = deepcopy(self.tables['plan_limits'])
            grants = deepcopy(self.tables['upload_grants'])
            if self.fault == 'no-service-storage':
                next(row for row in self.tables['plan_limits'] if row['plan'] == 'service' and row['key'] == 'stored_bytes')['value'] = 838860800
            else:
                for row in self.tables['upload_grants']:
                    row['declared_bytes'] = 0
            try:
                return super().handle(method, path, query, body, headers)
            finally:
                self.tables['plan_limits'] = saved
                for row in self.tables['upload_grants']:
                    original = next((g for g in grants if g['id'] == row['id']), None)
                    if original:
                        row['declared_bytes'] = original['declared_bytes']
        if path == '/documents/register' and self.fault == 'no-chunk-limit':
            saved = deepcopy(self.tables['plan_limits'])
            for row in self.tables['plan_limits']:
                if row['key'] == 'stored_chunks': row['value'] = 100000
            try:
                return super().handle(method, path, query, body, headers)
            finally:
                self.tables['plan_limits'] = saved
        if path == '/documents/register' and self.fault == 'no-slide-limit' and body['filename'] == 'many-slides.pptx':
            return super().handle(method, path, query, {**body, 'filename': 'normal.pptx'}, headers)
        if self.fault == 'html-avatar' and path.startswith('/storage/v1/object/avatars/') and headers.get('Content-Type') == 'text/html':
            return 200, {}, {}
        result = super().handle(method, path, query, body, headers)
        status, value, returned = result
        if self.fault == 'list-everyone' and path == '/documents/':
            value = {'documents': deepcopy(self.tables['documents'])}
        if self.fault == 'export-everyone' and path == '/me/export':
            value['documents'] = deepcopy(self.tables['documents'])
        if self.fault == 'keep-auth' and path == '/me' and method == 'DELETE' and status == 200:
            self.accounts[uid]['auth_survives'] = True
        if self.fault == 'wipe-every-vector' and path == '/me' and method == 'DELETE':
            self.points = []
        if self.fault == 'start-key' and path == '/quiz/sessions/' and status == 200:
            value['first_question']['correct_answer'] = 'private key'
        if self.fault in {'next-key', 'current-key'} and path.endswith('/' + self.fault.split('-')[0]) and status == 200:
            question = value.get('question', value)
            if question and question.get('question_number', 0) > (1 if self.fault == 'next-key' else 0):
                question['correct_answer'] = 'private key'
        if self.fault == 'pending-answer-key' and path.endswith('/answer') and method == 'POST' and status == 200:
            value = {'eval_status': 'pending', 'result': {'is_correct': None, 'correct_answer': 'private key'}}
        if self.fault == 'refused-hold' and path == '/quiz/sessions/' and status == 429:
            self.tables['spend_reservations'].append({'id': str(uuid4()), 'user_id': uid, 'feature': 'quiz', 'ref': str(uuid4()), 'reserved': '.05', 'spent': 0, 'status': 'open'})
        if self.fault == 'refused-model' and path == '/quiz/sessions/' and status == 429:
            with open(os.environ['REVIEW_CALL_LOG'], 'a') as stream:
                stream.write(now() + ' model\n')
        if self.fault == 'upload-at-cap' and path == '/documents/upload-url' and status == 503:
            saved = self.tables['plan_limits']
            self.tables['plan_limits'] = deepcopy(saved)
            next(row for row in self.tables['plan_limits'] if row['key'] == 'model_budget_usd_month')['value'] = 15
            try:
                return super().handle(method, path, query, body, headers)
            finally:
                self.tables['plan_limits'] = saved
        if self.fault == 'ingest-at-cap' and path == '/documents/register' and status == 200 and (value.get('error_message') or '').startswith('AutoCoach has paused'):
            value.update(status='ready', error_message=None)
            next(row for row in self.tables['documents'] if row['id'] == value['id']).update(value)
        if self.fault == 'search-at-cap' and path.endswith('/search') and status == 503:
            return 200, {'results': []}, {}
        if self.fault == 'grading-no-charge' and path.endswith('/answer') and method == 'POST' and status == 200:
            sid = path.split('/')[3]
            reservation = next(row for row in self.tables['spend_reservations'] if row['ref'] == sid)
            self.tables['spend_draws'] = [row for row in self.tables['spend_draws'] if not row.get('grading')]
        return status, value, returned

    def dispatch(self, method, path, query, body, headers):
        if path.startswith('/auth/v1/admin/users/') and method == 'GET':
            uid = path.rsplit('/', 1)[1]
            account = self.accounts.get(uid)
            return (200, {'id': uid}, {}) if account and (not account['deleted'] or account.get('auth_survives')) else (404, {}, {})
        return super().dispatch(method, path, query, body, headers)

    def run_job(self):
        super().run_job()
        if self.fault == 'job-live-files':
            self.objects = {key: value for key, value in self.objects.items() if key[0] != 'documents'}


# Reuse only the subprocess driver, not its inherited test cases.
class ReviewBreakTests(unittest.TestCase):
    environment = base.GatesTests.environment
    child = base.GatesTests.child
    run_gate = base.GatesTests.run_gate

    def check_fault(self, fault, gate, message=None, vectors=False):
        with ReviewStack(fault) as stack, tempfile.TemporaryDirectory() as folder:
            event_log = str(Path(folder) / 'model.log')
            Path(event_log).touch()
            old = os.environ.get('REVIEW_CALL_LOG')
            os.environ['REVIEW_CALL_LOG'] = event_log
            try:
                extra = {'GATES_MODEL_CALL_LOG': event_log}
                if vectors:
                    extra.update(GATES_QDRANT_URL=stack.url, GATES_QDRANT_API_KEY='stage2-recognisable-vector-secret', GATES_QDRANT_COLLECTION='documents_staging')
                code, output = self.run_gate(stack, '--only', str(gate), '--job-ran', **extra)
            finally:
                if old is None:
                    os.environ.pop('REVIEW_CALL_LOG', None)
                else:
                    os.environ['REVIEW_CALL_LOG'] = old
            self.assertEqual(code, 1, output)
            self.assertIn(f'GATE {gate} FAIL', output)
            if message:
                self.assertIn(message, output)
            print(f'BREAK {fault} | GATE {gate} | FAIL detected')

    def test_01_list_everyone(self): self.check_fault('list-everyone', 1)
    def test_02_export_everyone(self): self.check_fault('export-everyone', 1)
    def test_03_column_key(self): self.check_fault('column-key', 1)
    def test_04_column_xp(self): self.check_fault('column-xp', 1)
    def test_05_start_key(self): self.check_fault('start-key', 7)
    def test_06_next_key(self): self.check_fault('next-key', 7)
    def test_07_pending_answer_key(self): self.check_fault('pending-answer-key', 7)
    def test_08_current_key(self): self.check_fault('current-key', 7)
    def test_09_auth_survives(self): self.check_fault('keep-auth', 6)
    def test_10_all_vectors_erased(self): self.check_fault('wipe-every-vector', 6, vectors=True)
    def test_11_upload_at_cap(self): self.check_fault('upload-at-cap', 3)
    def test_12_ingest_at_cap(self): self.check_fault('ingest-at-cap', 3)
    def test_13_search_at_cap(self): self.check_fault('search-at-cap', 3)
    def test_14_grading_no_charge(self): self.check_fault('grading-no-charge', 3)
    def test_15_refused_start_model(self): self.check_fault('refused-model', 2)
    def test_16_refused_start_hold(self): self.check_fault('refused-hold', 2)
    def test_17_daily_job_live_files(self): self.check_fault('job-live-files', 4)
    def test_18_exact_answer_refusal(self): self.check_fault('foreign-answer', 1, 'exact missing-session')
    def test_19_service_storage(self): self.check_fault('no-service-storage', 4, 'service storage')
    def test_20_pending_links(self): self.check_fault('pending-uncounted', 4, 'pending upload links')
    def test_21_chunk_limit(self): self.check_fault('no-chunk-limit', 4, 'chunk limit')
    def test_22_slide_limit(self): self.check_fault('no-slide-limit', 5, 'hostile file became ready')
    def test_23_html_avatar(self): self.check_fault('html-avatar', 5, 'HTML avatar')

    def test_host_rules_refuse_before_any_request(self):
        for origin, allowed, reason in (
            ('https://wrong.supabase.co', '', 'neither'),
            ('https://autocoach-production.up.railway.app', 'autocoach-production.up.railway.app', 'production'),
            ('http://stage.example.com', 'stage.example.com', 'HTTPS'),
        ):
            with self.subTest(origin=origin), ReviewStack() as stack:
                code, output = self.run_gate(stack, '--only', '1', SMOKE_SUPABASE_URL=origin, STAGE2_ALLOWED_HOSTS=allowed)
                self.assertEqual(code, 1, output)
                self.assertIn(reason, output)
                self.assertEqual(stack.requests, [])

    def test_missing_setting_names_its_reason_without_an_email(self):
        with ReviewStack() as stack:
            code, output = self.run_gate(stack, '--only', '1', SMOKE_SUPABASE_SECRET_KEY='')
            self.assertEqual(code, 1, output)
            self.assertIn('SMOKE_SUPABASE_SECRET_KEY is required', output)
            self.assertNotIn('production host refused', output)

    def test_dirty_stopped_mark_refuses_before_creating_accounts(self):
        with ReviewStack() as stack:
            stack.tables['model_months'][0]['stopped_at'] = now()
            code, output = self.run_gate(stack, '--only', '3')
            self.assertEqual(code, 1, output)
            self.assertIn('restore this month stopped_at', output)
            self.assertEqual(stack.accounts, {})

    def test_gate3_uses_a_full_month_for_cheap_calls(self):
        with ReviewStack() as stack:
            code, output = self.run_gate(stack, '--only', '3')
            self.assertEqual(code, 0, output)
            cheap = [item for item in stack.budget_probes if item[0].endswith('/search')]
            self.assertEqual(len(cheap), 1)
            self.assertLessEqual(cheap[0][1], cheap[0][2], 'search must be tested with no room left')
            self.assertIn('truly full month', output)
            self.assertIn('one-cent month; second account refused; existing quiz must finish and grade', output)

    def test_rounding_up_preserves_fractional_backing(self):
        with ReviewStack() as stack:
            stack.tables['model_months'][0].update(reserved=.0000007, spent=.0000007)
            code, output = self.run_gate(stack, '--only', '3')
            self.assertEqual(code, 0, output)
            writes = [Decimal(row[2]['value']) for row in stack.requests if row[0] == 'PATCH' and row[1] == '/rest/v1/plan_limits' and 'value' in row[2]]
            self.assertIn(Decimal('.100201'), writes)


class LongWaitTests(unittest.TestCase):
    def test_truncated_responses_are_transient_for_long_waits(self):
        import sys
        from http.client import IncompleteRead
        from io import BytesIO
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from urllib.error import HTTPError
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        import stage2_gates as gates
        for status in (200, 503):
            with self.subTest(status=status):
                gate = gates.Gates(SimpleNamespace())
                gate.supabase, gate.publishable, gate.wait = 'http://localhost', 'dummy', 1
                response = MagicMock()
                response.status, response.headers = status, {}
                response.read.side_effect = IncompleteRead(b'partial', 10)
                gate.opener = MagicMock()
                if status == 200:
                    gate.opener.open.return_value.__enter__.return_value = response
                else:
                    error = HTTPError('http://localhost/rest/v1/table', status, 'fixture', {}, BytesIO())
                    error.read = response.read
                    gate.opener.open.side_effect = error
                with self.assertRaises(gates.TransientRequest):
                    gate.http('GET', gate.supabase, '/rest/v1/table')

    def test_day_long_poll_ignores_transport_and_server_faults_once_a_minute(self):
        import sys
        from types import SimpleNamespace
        from unittest.mock import patch
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        import stage2_gates as gates
        gate = gates.Gates(SimpleNamespace())
        gate.wait, gate.pause = 5, 2
        failures = [gates.TransientRequest('connection dropped'), gates.TransientRequest('HTTP 503'), True]
        def fetch():
            item = failures.pop(0)
            if isinstance(item, Exception): raise item
            return item
        with patch.object(gates.time, 'sleep') as sleep:
            self.assertTrue(gate.poll(fetch, bool, 90000, long=True))
            self.assertEqual([call.args[0] for call in sleep.call_args_list], [60, 60])
        with self.assertRaises(gates.TransientRequest):
            gate.poll(lambda: (_ for _ in ()).throw(gates.TransientRequest('HTTP 503')), bool)



class MemoryProofTests(unittest.TestCase):
    def test_measured_memory_over_the_limit_fails(self):
        import sys
        from types import SimpleNamespace
        from unittest.mock import patch
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        import stage2_gates as gates
        gate = gates.Gates(SimpleNamespace())
        gate.backend_pid = '42'
        with patch.object(gate, 'limit', return_value=100), patch.object(gate, 'process_memory', return_value=101):
            with self.assertRaisesRegex(gates.GateFailure, 'exceeded the memory'):
                with gate.memory_measurement(): pass


class CallLogNoticeTests(unittest.TestCase):
    def test_a_zero_call_window_without_a_call_log_says_it_proved_nothing(self):
        import contextlib
        import io
        import sys
        from types import SimpleNamespace
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        import stage2_gates as gates
        gate = gates.Gates(SimpleNamespace())
        gate.model_log = None
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            with gate.window('refused start; zero model calls', no_models=True): pass
            with gate.window('ordinary window'): pass
        lines = printed.getvalue().splitlines()
        self.assertEqual(sum('skipped: no model call log' in line for line in lines), 1, lines)
        self.assertIn('skipped: no model call log; read the provider log for window "refused start; zero model calls"', lines)
