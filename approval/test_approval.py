import io
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection, connections
from django.test import Client, TestCase, TransactionTestCase, override_settings

from .models import ActionRequest, ApproverAssignment, Audit, Notification, User
from .services import BusinessError, transition
from .tests import Fixtures


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class ApprovalTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        with patch.dict(os.environ, {'DEMO_PASSWORD': 'Course2026!'}):
            call_command('seed_demo', stdout=io.StringIO())
        cls.employee = User.objects.get(username='employee')
        cls.head = User.objects.get(username='head_rd')
        cls.finance = User.objects.get(username='finance')
        cls.leader = User.objects.get(username='leader')

    def test_each_business_uses_its_own_amount_at_threshold(self):
        purchase = self.purchase()
        purchase['items'][0]['unit_price'] = '4850.00'
        purchase['budget'] = '12000'
        report = self.reimbursement()
        report['items'][0]['amount'] = '9999.80'
        travel = self.app()
        travel.payload['budget'] = '10000'
        travel.save()
        for app in (travel, self.app('purchase', purchase), self.app('reimbursement', report)):
            with self.subTest(kind=app.kind):
                self.act(app, self.employee, 'submit')
                app.refresh_from_db()
                self.assertEqual(app.amount, 10000)
                self.assertEqual(app.snapshot['comparison'], '>=')
                self.assertEqual(app.snapshot['department_id'], self.employee.department_id)
                self.assertEqual(app.snapshot['applicant_id'], self.employee.pk)
                self.assertEqual(app.snapshot['payload'], app.payload)
                for approver in (self.head, self.finance, self.leader):
                    self.assertEqual(app.nodes.get(status='PENDING').assignee, approver)
                    self.assertTrue(Notification.objects.filter(application=app, recipient=approver).exists())
                    self.act(app, approver, 'approve')
                app.refresh_from_db()
                self.assertEqual(app.status, 'APPROVED')
                self.assertEqual(app.records.count(), 4)
                self.assertEqual(Notification.objects.filter(application=app).count(), 4)
                self.assertFalse(app.nodes.exclude(status='APPROVED').exists())

    def test_frozen_names_on_detail_history_and_lists(self):
        app = self.app()
        self.act(app, self.employee, 'submit')
        self.act(app, self.head, 'approve')
        for person in [self.employee, self.head, self.finance]:
            User.objects.filter(pk=person.pk).update(name='改名后' + person.username)
        dept = self.employee.department
        old_name = dept.name
        dept.name = '新部门名'
        dept.save()
        self.client.force_login(self.employee)
        page = self.client.get(f'/applications/{app.pk}/')
        for name in (self.head.name, self.finance.name, old_name, self.employee.name):
            self.assertContains(page, name)
        self.assertNotContains(page, '改名后head_rd')
        self.assertNotContains(page, '改名后finance')
        self.assertContains(self.client.get('/applications/'), old_name)
        self.client.force_login(self.head)
        done = self.client.get('/tasks/done/')
        self.assertContains(done, self.employee.name)
        self.assertContains(done, '已批准')
        self.assertContains(done, '待审批')

    def test_disabled_primary_uses_alternate_and_missing_assignment_rolls_back(self):
        User.objects.filter(pk=self.head.pk).update(is_active=False)
        app = self.app()
        self.act(app, self.employee, 'submit')
        self.assertEqual(app.nodes.get(status='PENDING').assignee.username, 'alternate')
        ApproverAssignment.objects.filter(purpose='finance').delete()
        purchase = self.app('purchase', self.purchase())
        with self.assertRaises(BusinessError):
            self.act(purchase, self.employee, 'submit')
        self.assertFalse(purchase.purchase_items.exists())
        self.assertFalse(purchase.nodes.exists())
        self.assertFalse(purchase.records.exists())

    def test_frozen_assignee_cannot_act_after_deactivation(self):
        app = self.app()
        self.act(app, self.employee, 'submit')
        User.objects.filter(pk=self.head.pk).update(is_active=False)
        with self.assertRaises(BusinessError) as error:
            self.act(app, self.head, 'approve')
        self.assertEqual(error.exception.status, 403)
        self.assertEqual(app.nodes.get(status='PENDING').assignee_id, self.head.pk)

    def test_retry_after_completion_returns_original_result_and_checks_node(self):
        app = self.app()
        self.act(app, self.employee, 'submit')
        first, second = app.nodes.all()
        result = transition(app.pk, self.head, 'approve', 1, 'retry', '同意', first.pk)
        self.act(app, self.finance, 'approve')
        retry = transition(app.pk, self.head, 'approve', 1, 'retry', '同意', first.pk)
        self.assertEqual(retry.pk, result.pk)
        self.assertEqual(retry.result, 'IN_REVIEW')
        with self.assertRaises(BusinessError) as error:
            transition(app.pk, self.head, 'approve', 1, 'retry', '同意', second.pk)
        self.assertEqual(error.exception.status, 409)
        self.assertEqual(app.records.count(), 3)
        self.assertEqual(Notification.objects.filter(application=app).count(), 3)

    def test_withdraw_after_first_approval_preserves_history_and_notifies_both(self):
        app = self.app()
        self.act(app, self.employee, 'submit')
        self.act(app, self.head, 'approve')
        with self.assertRaises(BusinessError) as error:
            self.act(app, self.employee, 'withdraw', version=1)
        self.assertEqual(error.exception.status, 409)
        self.act(app, self.employee, 'withdraw', version=2, key='withdraw')
        self.act(app, self.employee, 'withdraw', version=2, key='withdraw')
        self.assertEqual(list(app.nodes.values_list('status', flat=True)), ['APPROVED', 'CANCELLED'])
        self.assertFalse(app.nodes.filter(finished_at=None).exists())
        self.assertEqual(app.records.count(), 3)
        recipients = Notification.objects.filter(application=app, event_key__startswith=f'{app.pk}:3:')
        self.assertCountEqual(recipients.values_list('recipient_id', flat=True), [self.employee.pk, self.finance.pk])
        self.client.force_login(self.finance)
        self.assertNotContains(self.client.get('/tasks/'), app.title)
        self.assertNotContains(self.client.get('/tasks/done/'), app.title)

    def test_rejection_ends_tasks_and_preserves_reason(self):
        app = self.app()
        self.act(app, self.employee, 'submit')
        self.act(app, self.head, 'reject', '预算需修改')
        self.assertEqual(list(app.nodes.values_list('status', flat=True)), ['REJECTED', 'CANCELLED'])
        self.assertFalse(Notification.objects.filter(application=app, recipient=self.finance).exists())
        self.client.force_login(self.employee)
        self.assertContains(self.client.get('/notifications/'), '已驳回')
        self.assertContains(self.client.get(f'/applications/{app.pk}/'), '预算需修改')

    def test_failure_writing_notice_rolls_back_all_changes(self):
        app = self.app()
        self.act(app, self.employee, 'submit')
        with patch('approval.services.notify', side_effect=RuntimeError('通知写入失败')):
            with self.assertRaises(RuntimeError):
                self.act(app, self.head, 'approve')
        app.refresh_from_db()
        self.assertEqual(app.version, 1)
        self.assertEqual(list(app.nodes.values_list('status', flat=True)), ['PENDING', 'WAITING'])
        self.assertEqual(app.records.count(), 1)
        self.assertEqual(ActionRequest.objects.filter(application=app).count(), 1)

    def test_header_key_conflict_shows_new_state_and_escapes_opinion(self):
        app = self.app()
        self.client.force_login(self.employee)
        url = f'/applications/{app.pk}/action/'
        for _ in range(2):
            response = self.client.post(url + 'submit/', {'version': 0}, HTTP_X_ACTION_KEY='same')
            self.assertEqual(response.status_code, 302)
        first = app.nodes.first()
        self.act(app, self.employee, 'withdraw')
        self.client.force_login(self.head)
        response = self.client.post(url + 'approve/', {
            'version': 1, 'node': first.pk, 'opinion': '<同意>', 'action_key': 'old'})
        self.assertContains(response, '已撤回', status_code=409)
        self.assertContains(response, '&lt;同意&gt;', status_code=409)
        self.assertNotContains(response, 'id="decision-form"', status_code=409)
        self.assertEqual(Audit.objects.get(actor=self.head).detail['status'], 409)
        self.assertFalse(app.records.filter(actor=self.head).exists())

    def test_invalid_opinion_retains_input_and_does_not_advance(self):
        app = self.app()
        self.act(app, self.employee, 'submit')
        self.client.force_login(self.head)
        page = self.client.post(f'/applications/{app.pk}/action/approve/', {
            'node': app.nodes.first().pk, 'version': 1, 'action_key': 'long', 'opinion': '甲' * 3001})
        self.assertContains(page, '3000', status_code=400)
        self.assertContains(page, '甲' * 3001, status_code=400)
        self.assertEqual(app.nodes.get(status='PENDING').assignee, self.head)

    def test_poll_cursor_and_explicit_read_scope(self):
        app = self.app()
        self.act(app, self.employee, 'submit')
        self.client.force_login(self.head)
        first = self.client.get('/notifications/poll/').json()
        self.assertEqual(first['user_id'], self.head.pk)
        self.assertEqual(first['unread'], 1)
        self.assertEqual(self.client.get('/').context['notification_cursor'], first['cursor'])
        self.act(self.app(), self.employee, 'submit')
        data = self.client.get('/notifications/poll/', {'after': first['cursor']}).json()
        self.assertEqual(len(data['rows']), 1)
        self.assertEqual(data['unread'], 2)
        for invalid in ({}, {'id': 'x'}, {'id': '9' * 40}):
            self.assertEqual(self.client.post('/notifications/', invalid).status_code, 400)
        self.client.post('/notifications/', {'id': first['cursor']})
        self.assertEqual(self.client.get('/notifications/poll/').json()['unread'], 1)
        self.client.post('/notifications/', {'scope': 'all'})
        self.assertEqual(self.client.get('/notifications/poll/').json()['unread'], 0)
        self.assertEqual(self.client.get('/notifications/poll/?after=-1').status_code, 400)


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class ApprovalRaceTests(Fixtures, TransactionTestCase):
    def setUp(self):
        if connection.vendor != 'mysql':
            self.skipTest('需要 MySQL 的独立连接和行锁。')
        self.setup_demo()
        self.application = self.app()
        self.act(self.application, self.employee, 'submit')

    def race(self, left, right):
        app = self.application
        app.refresh_from_db()
        node_id = app.nodes.get(status='PENDING').pk
        barrier = Barrier(2)

        def work(user, action, key):
            try:
                actor = User.objects.get(pk=user.pk)
                barrier.wait(timeout=10)
                result = transition(app.pk, actor, action, app.version, key, '意见', node_id)
                return result.pk
            except BusinessError as exc:
                self.assertEqual(exc.status, 409)
                return None
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(work, *left)
            b = pool.submit(work, *right)
            results = [a.result(), b.result()]
        old_version = app.version
        app.refresh_from_db()
        self.assertEqual(app.version, old_version + 1)
        self.assertEqual(app.records.count(), app.version)
        self.assertEqual(ActionRequest.objects.filter(application=app).count(), app.version)
        return results

    def test_double_click_same_key(self):
        request = (self.head, 'approve', 'same')
        a, b = self.race(request, request)
        self.assertIsNotNone(a)
        self.assertEqual(a, b)
        self.assertEqual(self.application.nodes.get(status='PENDING').assignee, self.finance)
        self.assertEqual(Notification.objects.filter(application=self.application).count(), 2)

    def test_two_browsers_with_opposite_decisions(self):
        results = self.race((self.head, 'approve', 'a'), (self.head, 'reject', 'b'))
        self.assertEqual(results.count(None), 1)
        app = self.application
        self.assertIn(app.status, ['IN_REVIEW', 'REJECTED'])
        self.assertEqual(app.nodes.filter(status='PENDING').count(), int(app.status == 'IN_REVIEW'))
        self.assertEqual(Notification.objects.filter(application=app).count(), 2)

    def test_final_approval_and_withdraw(self):
        app = self.application
        self.act(app, self.head, 'approve')
        results = self.race((self.finance, 'approve', 'final'), (self.employee, 'withdraw', 'cancel'))
        self.assertEqual(results.count(None), 1)
        self.assertIn(app.status, ['APPROVED', 'WITHDRAWN'])
        self.assertFalse(app.nodes.filter(status__in=['PENDING', 'WAITING']).exists())
        final = app.nodes.last()
        self.assertEqual(final.status, 'APPROVED' if app.status == 'APPROVED' else 'CANCELLED')
        self.assertEqual(Notification.objects.filter(application=app).count(),
                         3 if app.status == 'APPROVED' else 4)

    def submit_twice(self, first_key, second_key):
        draft = self.app()
        clients = [Client(), Client()]
        for client in clients:
            client.force_login(self.employee)
        barrier = Barrier(2)

        def submit(client, key):
            try:
                barrier.wait(timeout=10)
                response = client.post(f'/applications/{draft.pk}/action/submit/', {
                    'version': draft.version, 'action_key': key,
                })
                return response.status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(submit, clients[0], first_key)
            second = pool.submit(submit, clients[1], second_key)
            results = sorted([first.result(), second.result()])

        draft.refresh_from_db()
        self.assertEqual(draft.status, 'IN_REVIEW')
        self.assertEqual(draft.version, 1)
        self.assertEqual(draft.records.get().action, 'submit')
        self.assertEqual(ActionRequest.objects.filter(application=draft).count(), 1)
        self.assertEqual(list(draft.nodes.values_list('status', flat=True)), ['PENDING', 'WAITING'])
        self.assertEqual(Notification.objects.get(application=draft).recipient, self.head)
        return results

    def test_two_tabs_submit_one_draft(self):
        self.assertEqual(self.submit_twice('tab-one', 'tab-two'), [302, 409])

    def test_concurrent_submit_retry(self):
        self.assertEqual(self.submit_twice('retry', 'retry'), [302, 302])
