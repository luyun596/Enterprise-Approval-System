import hashlib
import io
import json
import os
import tempfile
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from PIL import Image

from .attachments import MIB
from .models import Application, Attachment, DataGrant, User
from .services import BusinessError
from .tests import Fixtures


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class FileAndQueryTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        with patch.dict(os.environ, {'DEMO_PASSWORD': 'Course2026!'}):
            call_command('seed_demo', stdout=io.StringIO())
        for username in ('employee', 'head_rd', 'finance', 'market', 'admin'):
            setattr(cls, username, User.objects.get(username=username))

    def setUp(self):
        cache.clear()
        self.media = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(override_settings(MEDIA_ROOT=self.media))
        self.client.force_login(self.employee)

    def image(self, fmt='PNG', color='red'):
        output = io.BytesIO()
        Image.new('RGB', (12, 12), color).save(output, format=fmt)
        return output.getvalue()

    def upload(self, app, name='票据.png', body=None, mime='image/png', **extra):
        file = SimpleUploadedFile(name, self.image() if body is None else body, content_type=mime)
        return self.client.post(f'/applications/{app.pk}/upload/', {'file': file, **extra})

    def test_supported_files_private_names_metadata_and_headers(self):
        app = self.app()
        for name, fmt, mime in [('出差.png', 'PNG', 'image/png'), ('合影.JPG', 'JPEG', 'image/jpeg'),
                                ('行程.pdf', 'PDF', 'application/pdf')]:
            body = self.image(fmt)
            result = self.upload(app, name, body, mime)
            self.assertEqual(result.status_code, 200)
            f = Attachment.objects.get(pk=result.json()['id'])
            self.assertEqual(f.uploader, self.employee)
            self.assertEqual(f.original_name, name)
            self.assertNotIn(name, f.file.name)
            self.assertEqual(f.sha256, hashlib.sha256(body).hexdigest())
            self.assertEqual(f.size, len(body))
            for endpoint, disposition in [('preview', 'inline'), ('download', 'attachment')]:
                response = self.client.get(f'/attachments/{f.pk}/{endpoint}/')
                self.assertEqual(response['Content-Type'], mime)
                self.assertTrue(response['Content-Disposition'].startswith(disposition))
                self.assertIn('no-store', response['Cache-Control'])
                self.assertEqual(response['X-Content-Type-Options'], 'nosniff')
                self.assertEqual(b''.join(response.streaming_content), body)

    def test_bad_headers_extensions_and_empty_files_are_rejected(self):
        app = self.app()
        for name, content, mime in [
            ('empty.png', b'', 'image/png'), ('x.pdf', b'%PDF-1.4 broken', 'application/pdf'),
            ('x.png', self.image('JPEG'), 'image/png'), ('a.png', self.image(), 'text/html'),
            ('x.exe.png', self.image(), 'image/png'), ('x.jpg.pdf', self.image('PDF'), 'application/pdf'),
            ('image.png', self.image()[:25], 'image/png')]:
            with self.subTest(name=name):
                self.assertEqual(self.upload(app, name, content, mime).status_code, 400)
        self.assertFalse(app.attachments.exists())

    def test_single_file_limit_and_rate_limit(self):
        app = self.app()
        self.assertEqual(self.upload(app, body=b'x' * (10 * MIB + 1)).status_code, 413)
        cache.set(f'upload:{self.employee.pk}', 60, 60)
        self.assertEqual(self.upload(app).status_code, 429)
        self.assertFalse(app.attachments.exists())

    def test_count_and_total_limits(self):
        app = self.app()
        for _ in range(20):
            self.assertEqual(self.upload(app).status_code, 200)
        self.assertEqual(self.upload(app).status_code, 400)
        self.assertEqual(app.attachments.count(), 20)
        other = self.app()
        for i in range(5):
            self.upload(other)
        other.attachments.update(size=10 * MIB)
        self.assertEqual(self.upload(other).status_code, 413)

    def test_draft_delete_unlinks_one_file_and_rejects_stale_version(self):
        app = self.app('reimbursement', self.reimbursement())
        one = self.upload(app, version=0).json()
        self.assertEqual(self.upload(app, version=0).status_code, 409)
        two = self.upload(app, body=self.image(color='blue'), version=one['version']).json()
        app.refresh_from_db()
        app.payload['items'][0].update(files=[one['id'], two['id']], no_receipt=False)
        app.save()
        url = f"/attachments/{one['id']}/delete/"
        self.assertEqual(self.client.post(url, {'version': 0}).status_code, 409)
        response = self.client.post(url, {'version': two['version']})
        app.refresh_from_db()
        self.assertEqual(response.json()['version'], app.version)
        self.assertEqual(app.payload['items'][0]['files'], [two['id']])
        self.assertEqual(self.client.get(f"/attachments/{one['id']}/preview/").status_code, 404)
        self.act(app, self.employee, 'submit')
        self.assertEqual(app.expenses.get(category='交通').receipts.get().pk, two['id'])

    def test_foreign_attachment_cannot_be_saved_into_draft(self):
        owner = self.app()
        pk = self.upload(owner).json()['id']
        report = self.app('reimbursement', {})
        payload = self.reimbursement()
        payload['items'][0]['files'] = [pk]
        response = self.client.post(f'/applications/{report.pk}/edit/', {
            'version': 0, 'payload': json.dumps(payload)})
        self.assertEqual(response.status_code, 400)
        report.refresh_from_db()
        self.assertEqual(report.payload, {})

    def test_file_visibility_rechecked_after_grant_revocation(self):
        app = self.app()
        pk = self.upload(app).json()['id']
        url = f'/attachments/{pk}/preview/'
        self.client.force_login(self.admin)
        grant = DataGrant.objects.create(user=self.admin, department=app.department)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.act(app, self.employee, 'submit')
        self.assertEqual(b''.join(self.client.get(url).streaming_content), self.image())
        grant.delete()
        for endpoint in ('preview', 'download', 'delete'):
            path = f'/attachments/{pk}/{endpoint}/'
            response = self.client.post(path) if endpoint == 'delete' else self.client.get(path)
            self.assertEqual(response.status_code, 404)

    def test_missing_file_blocks_submission_and_keeps_draft(self):
        app = self.app()
        self.upload(app)
        f = app.attachments.get()
        Path(f.file.path).unlink()
        with self.assertRaises(BusinessError):
            self.act(app, self.employee, 'submit')
        self.assertFalse(app.nodes.exists())
        self.assertEqual(self.client.get(f'/attachments/{f.pk}/preview/').status_code, 404)

    def test_cleanup_only_removes_old_unreferenced_uploads(self):
        app = self.app()
        self.upload(app)
        used = Path(app.attachments.get().file.path)
        old, new = used.parent / 'old.png', used.parent / 'new.png'
        other = self.media / 'notes.txt'
        for file in (old, new, other):
            file.write_bytes(b'test')
        past = (timezone.now() - timedelta(hours=25)).timestamp()
        for file in (old, used, other):
            os.utime(file, (past, past))
        call_command('cleanup_uploads', stdout=io.StringIO())
        self.assertTrue(old.exists())
        call_command('cleanup_uploads', apply=True, stdout=io.StringIO())
        self.assertFalse(old.exists())
        self.assertTrue(all(f.exists() for f in (new, used, other)))

    def submitted(self, title, kind='travel', amount='100', status='APPROVED', user=None, when=None):
        app = self.app(kind, {}, user or self.employee)
        app.title = title
        app.status = status
        app.amount = Decimal(amount)
        app.submitted_at = when or timezone.now()
        app.save()
        return app

    def test_date_boundaries_match_list_and_statistics(self):
        midnight = timezone.make_aware(datetime(2026, 12, 1))
        for offset in (-1, 0, 86399, 86400):
            self.submitted('交流' + str(offset), when=midnight + timedelta(seconds=offset))
        params = {'start': '2026-12-01', 'end': '2026-12-01', 'q': '交流'}
        page = self.client.get('/applications/', params).context['page']
        self.assertCountEqual([a.title for a in page], ['交流0', '交流86399'])
        stats = self.client.get('/statistics/', params)
        self.assertEqual(stats.context['total'], 2)
        self.assertEqual(stats.context['amounts'][1]['amount'], Decimal('200.00'))

    def test_filters_sort_pagination_and_full_totals(self):
        for i in range(23):
            self.submitted(f'交流会{i}', amount=str(i + 1))
        self.submitted('交流会其他业务', kind='purchase')
        self.submitted('交流会撤回', status='WITHDRAWN')
        params = {'kind': 'travel', 'q': '交流会', 'status': 'APPROVED', 'sort': 'high'}
        response = self.client.get('/applications/', params)
        self.assertEqual(len(response.context['page']), 20)
        self.assertContains(response, 'page=2')
        self.assertContains(response, 'sort=high')
        second = self.client.get('/applications/', dict(params, page=2)).context['page']
        self.assertEqual([a.amount for a in second], [3, 2, 1])
        stats = self.client.get('/statistics/', params)
        self.assertEqual(stats.context['total'], 23)
        self.assertEqual(stats.context['amounts'][1]['amount'], Decimal('276.00'))
        self.assertContains(stats, 'submitted=1')

    def test_grants_do_not_merge_own_tasks_with_department_amounts(self):
        self.submitted('研发采购', kind='purchase', amount='3900')
        self.submitted('研发报销', kind='reimbursement', amount='900')
        self.submitted('驳回报销', kind='reimbursement', amount='500', status='REJECTED')
        self.submitted('研发差旅', amount='2000')
        self.submitted('市场差旅', amount='888', user=self.market)
        self.app()
        self.client.force_login(self.head_rd)
        scope = {'scope': f'dept-{self.employee.department_id}'}
        response = self.client.get('/statistics/', scope)
        self.assertEqual(response.context['total'], 4)
        self.assertEqual([r['amount'] for r in response.context['amounts']], [3900, 2000, 900])
        self.assertEqual(response.context['amounts'][2]['count'], 2)
        self.assertEqual(response.context['amounts'][2]['approved'], 1)
        self.assertEqual(self.client.get('/applications/', scope).context['page'].paginator.count, 4)
        self.assertEqual(self.client.get('/statistics/').context['total'], 0)
        DataGrant.objects.filter(user=self.head_rd).delete()
        self.assertEqual(self.client.get('/statistics/', scope).context['total'], 0)
        self.assertFalse(self.client.get('/applications/', scope).context['page'].object_list)

    def test_enterprise_requires_grant_and_excludes_drafts(self):
        self.submitted('研发差旅')
        self.submitted('市场差旅', user=self.market)
        self.app()
        self.client.force_login(self.admin)
        params = {'scope': 'enterprise'}
        self.assertEqual(self.client.get('/statistics/', params).context['total'], 0)
        DataGrant.objects.create(user=self.admin, enterprise=True)
        self.assertEqual(self.client.get('/statistics/', params).context['total'], 2)
        self.assertEqual(self.client.get('/applications/', params).context['page'].paginator.count, 2)

    def test_task_filters_match_number_and_current_user(self):
        a = self.app()
        b = self.app('purchase', self.purchase())
        for app in [a, b]:
            self.act(app, self.employee, 'submit')
        self.client.force_login(self.head_rd)
        page = self.client.get('/tasks/', {'q': b.number, 'kind': 'purchase'}).context['page']
        self.assertEqual([n.application_id for n in page], [b.pk])
        self.act(b, self.head_rd, 'approve')
        self.assertEqual(self.client.get('/tasks/', {'q': b.number}).context['page'].paginator.count, 0)
        self.assertEqual(self.client.get('/tasks/done/', {'q': b.number}).context['page'].paginator.count, 1)
        self.client.force_login(self.employee)
        self.assertEqual(self.client.get('/tasks/done/').context['page'].paginator.count, 0)

    def test_invalid_parameters_do_not_fall_back_to_all_results(self):
        self.submitted('不可误返回的数据')
        for params in [{'page': '0'}, {'page_size': '101'}, {'page_size': '-3'}, {'kind': 'bad'},
                       {'start': '2026-12-02', 'end': '2026-12-01'}, {'end': '9999-12-31'},
                       {'end': 'bad-date'}, {'sort': 'unknown'}]:
            with self.subTest(params=params):
                response = self.client.get('/applications/', params)
                self.assertTrue(response.context['form'].errors)
                self.assertNotContains(response, '不可误返回的数据')
