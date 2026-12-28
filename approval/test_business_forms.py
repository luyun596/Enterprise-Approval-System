import io
import tempfile
from django.core.files.base import ContentFile
import json
import os
from decimal import Decimal
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase, override_settings

from .models import Application, Attachment, User
from .services import BusinessError, business_preview
from .tests import Fixtures


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class BusinessFormTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        with patch.dict(os.environ, {'DEMO_PASSWORD': 'Course2026!'}):
            call_command('seed_demo', stdout=io.StringIO())
        for attr, username in [('employee', 'employee'), ('head', 'head_rd'),
                               ('finance', 'finance'), ('market', 'market')]:
            setattr(cls, attr, User.objects.get(username=username))

    def setUp(self):
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        self.enterContext(override_settings(MEDIA_ROOT=media.name))
        self.client.force_login(self.employee)

    def save_draft(self, app, payload, **values):
        post = {'version': app.version, 'title': '业务表单测试', 'note': '',
                'payload': json.dumps(payload), 'next': 'detail'}
        post.update(values)
        return self.client.post(f'/applications/{app.pk}/edit/', post)

    def attachment(self, app, mime='application/pdf', digest='a'):
        return Attachment.objects.create(
            application=app, uploader=app.applicant, file=ContentFile(digest.encode() * 10, name='receipt'),
            original_name='测试票据', mime=mime, size=10, sha256=digest * 64)

    def assert_submit_error(self, app, message=None):
        with self.assertRaises(BusinessError) as caught:
            self.act(app, app.applicant, 'submit')
        if message:
            self.assertIn(message, caught.exception.message)
        app.refresh_from_db()
        self.assertEqual(app.status, 'DRAFT')
        self.assertFalse(app.purchase_items.exists())
        self.assertFalse(app.quotes.exists())
        self.assertFalse(app.expenses.exists())
        self.assertFalse(app.nodes.exists())
        self.assertFalse(app.records.exists())

    def test_empty_drafts_can_be_saved_for_all_business_types(self):
        for kind in ['purchase', 'travel', 'reimbursement']:
            with self.subTest(kind=kind):
                app = self.app(kind, {})
                response = self.save_draft(app, {}, title='')
                self.assertEqual(response.status_code, 302)
                app.refresh_from_db()
                self.assertEqual(app.status, 'DRAFT')
                self.assertEqual(app.version, 1)
                self.assertContains(self.client.get(response.url), '待填写')

    def test_saved_purchase_preview_contains_rows_quotes_and_decimal_amount(self):
        app = self.app('purchase', {})
        response = self.save_draft(app, self.purchase())
        self.assertEqual(response.status_code, 302)
        page = self.client.get(response.url)
        self.assertContains(page, '显示器')
        self.assertContains(page, '支架')
        self.assertContains(page, '3900.00')
        self.assertContains(page, '甲')
        self.assertContains(page, '草稿预览')
        self.assertFalse(app.purchase_items.exists())
        self.assertFalse(app.quotes.exists())

    def test_incomplete_amount_preview_does_not_lose_row_text(self):
        data = self.purchase()
        data['items'][0]['quantity'] = ''
        app = self.app('purchase', data)
        page = self.client.get(f'/applications/{app.pk}/')
        self.assertContains(page, '显示器')
        self.assertContains(page, '待填写')

    def test_reimbursement_preview_exact_sum_and_three_rows(self):
        data = self.reimbursement()
        data['items'].append(dict(data['items'][0], amount='1.23', purpose='补充交通'))
        app = self.app('reimbursement', data)
        preview = business_preview(app)
        self.assertEqual(preview['display_amount'], Decimal('1.53'))
        self.assertEqual(len(preview['expense_rows']), 3)
        self.act(app, self.employee, 'submit')
        app.refresh_from_db()
        self.assertEqual(app.amount, Decimal('1.53'))
        self.assertEqual(app.expenses.count(), 3)

    def test_purchase_rounds_each_line_before_adding(self):
        data = self.purchase()
        data['items'] = [
            {'name': '材料甲', 'quantity': '0.145', 'unit': '米', 'unit_price': '1.00'},
            {'name': '材料乙', 'quantity': '0.145', 'unit': '米', 'unit_price': '1.00'}]
        app = self.app('purchase', data)
        self.assertEqual(business_preview(app)['display_amount'], Decimal('0.30'))
        self.act(app, self.employee, 'submit')
        app.refresh_from_db()
        self.assertEqual(app.amount, Decimal('0.30'))
        self.assertEqual(list(app.purchase_items.values_list('amount', flat=True)),
                         [Decimal('0.15'), Decimal('0.15')])

    def test_quantity_field_limit_is_enforced(self):
        data = self.purchase()
        data['items'][0]['quantity'] = '1000000000'
        app = self.app('purchase', data)
        self.assert_submit_error(app)

    def test_largest_supported_quantity_is_accepted(self):
        data = self.purchase()
        data['items'] = [dict(data['items'][0], quantity='999999999.999', unit_price='0')]
        app = self.app('purchase', data)
        self.act(app, self.employee, 'submit')
        self.assertEqual(app.purchase_items.get().quantity, Decimal('999999999.999'))

    def test_invalid_money_values_are_rejected_without_partial_rows(self):
        for value in ['-1', 'NaN', 'Infinity', '0.001', '1000000000000', True, []]:
            with self.subTest(value=value):
                data = self.purchase()
                data['items'][1]['unit_price'] = value
                self.assert_submit_error(self.app('purchase', data))

    def test_sum_overflow_and_line_overflow_are_rejected(self):
        data = self.reimbursement()
        for row in data['items']:
            row['amount'] = '600000000000.00'
        self.assert_submit_error(self.app('reimbursement', data), '合计')
        data = self.purchase()
        data['items'][0].update(quantity='999999999', unit_price='999999999999')
        self.assert_submit_error(self.app('purchase', data), '行金额')

    def test_purchase_budget_cannot_be_exceeded(self):
        data = self.purchase()
        data['budget'] = '3899.99'
        self.assert_submit_error(self.app('purchase', data), '超过预算')

    def test_single_source_exception_and_non_lowest_reason(self):
        data = self.purchase()
        data['quotes'] = data['quotes'][:1]
        app = self.app('purchase', data)
        self.assert_submit_error(app, '单一来源')
        data['single_source_reason'] = '原设备只能使用指定配件'
        app.payload = data
        app.save()
        self.act(app, self.employee, 'submit')
        self.assertContains(self.client.get(f'/applications/{app.pk}/'), '单一来源采购')
        data = self.purchase()
        data['quotes'][0]['selected'] = False
        data['quotes'][1]['selected'] = True
        data['non_lowest_reason'] = '包含送货安装服务'
        app = self.app('purchase', data)
        self.act(app, self.employee, 'submit')
        self.assertContains(self.client.get(f'/applications/{app.pk}/'), '非最低价选择')

    def test_duplicate_supplier_and_multiple_selection_rejected(self):
        data = self.purchase()
        data['quotes'][1]['supplier'] = '  甲 '
        self.assert_submit_error(self.app('purchase', data), '不能重复')
        data = self.purchase()
        data['quotes'][1]['selected'] = True
        self.assert_submit_error(self.app('purchase', data), '只能选择一家')

    def test_online_quote_requires_associated_image_screenshot(self):
        data = self.purchase()
        data['quotes'][0]['url'] = 'https://example.com/product'
        app = self.app('purchase', data)
        pdf = self.attachment(app)
        data['quotes'][0]['files'] = [pdf.pk]
        app.payload = data
        app.save()
        self.assert_submit_error(app, '截图')
        image = self.attachment(app, 'image/png', 'b')
        data['quotes'][0]['files'] = [image.pk]
        app.payload = data
        app.save()
        self.act(app, self.employee, 'submit')
        image.refresh_from_db()
        self.assertEqual(image.quote.supplier, '甲')
        self.assertContains(self.client.get(f'/applications/{app.pk}/'), '测试票据')

    def test_quote_attachment_cannot_be_assigned_to_two_suppliers(self):
        data = self.purchase()
        app = self.app('purchase', data)
        f = self.attachment(app)
        for row in data['quotes']:
            row['files'] = [f.pk]
        app.payload = data
        app.save()
        self.assert_submit_error(app, '多家供应商')
        f.refresh_from_db()
        self.assertIsNone(f.quote_id)

    def test_wrong_json_shapes_return_400_on_save(self):
        for payload in [[], {'items': {}}, {'items': [None]},
                        {'quotes': 'bad'}, {'items': [{'name': ['bad']}]},
                        {'quotes': [{'selected': 'false'}]},
                        {'quotes': [{'files': [True]}]}]:
            with self.subTest(payload=payload):
                app = self.app('purchase', {})
                response = self.save_draft(app, payload)
                self.assertEqual(response.status_code, 400)
                app.refresh_from_db()
                self.assertEqual(app.version, 0)
                self.assertEqual(app.payload, {})

    def test_row_count_and_field_lengths_rejected_on_save(self):
        for payload in [{'items': [{}] * 101}, {'quotes': [{}] * 21},
                        {'items': [{'name': '长' * 121}]}, {'project': '长' * 301}]:
            with self.subTest(payload=payload):
                self.assertEqual(self.save_draft(self.app('purchase', {}), payload).status_code, 400)

    def test_explicit_boolean_flags_required(self):
        data = self.reimbursement()
        data['items'][0]['no_receipt'] = 'false'
        self.assert_submit_error(self.app('reimbursement', data), '勾选项')

    def test_receipt_on_correct_row_and_foreign_duplicate_receipts_rejected(self):
        data = self.reimbursement()
        app = self.app('reimbursement', data)
        first = self.attachment(app)
        second = self.attachment(app, digest='b')
        for row, f in zip(data['items'], [first, second]):
            row.update(no_receipt=False, no_receipt_reason='', files=[f.pk])
        app.payload = data
        app.save()
        self.act(app, self.employee, 'submit')
        first.refresh_from_db()
        self.assertEqual(first.expense.purpose, '市内交通')
        page = self.client.get(f'/applications/{app.pk}/')
        self.assertContains(page, '预览 测试票据', count=2)
        other = self.app('reimbursement', data)
        self.assert_submit_error(other, '不属于该申请')

    def test_duplicate_receipt_id_or_content_and_no_receipt_conflict(self):
        for mode in ['id', 'hash', 'exception']:
            with self.subTest(mode=mode):
                data = self.reimbursement()
                app = self.app('reimbursement', data)
                first = self.attachment(app)
                second = first if mode == 'id' else self.attachment(app)
                for row, f in zip(data['items'], [first, second]):
                    row.update(files=[f.pk], no_receipt=mode == 'exception')
                app.payload = data
                app.save()
                self.assert_submit_error(app)

    def test_travel_natural_days_same_day_overnight_leap_day_and_zero_budget(self):
        for start, end, days in [('2026-12-14T09:00', '2026-12-14T18:00', 1),
                                  ('2026-12-14T23:50', '2026-12-15T00:10', 2),
                                  ('2028-02-28T09:00', '2028-03-01T18:00', 3)]:
            with self.subTest(start=start):
                app = self.app()
                app.payload.update(start_at=start, end_at=end, budget='0',
                                   zero_reason='由对方单位承担费用', days=999)
                app.save()
                self.assertEqual(business_preview(app)['payload']['days'], days)
                self.act(app, self.employee, 'submit')
                app.refresh_from_db()
                self.assertEqual(app.payload['days'], days)
                self.assertEqual(app.amount, 0)

    def test_invalid_time_and_empty_required_row_cannot_submit(self):
        app = self.app()
        app.payload['start_at'] = '2026-12-14T09:00+08:00'
        app.save()
        self.assert_submit_error(app, '有效')
        data = self.purchase()
        data['items'].append({})
        self.assert_submit_error(self.app('purchase', data))

    def test_approved_related_options_are_limited_to_own_allowed_types(self):
        own = self.app()
        own.status = 'APPROVED'
        own.title = '本人已通过差旅'
        own.save()
        foreign = self.app(user=self.market)
        foreign.status = 'APPROVED'
        foreign.title = '别人已通过差旅'
        foreign.save()
        draft = self.app()
        draft.title = '本人未提交差旅'
        draft.save()
        report = self.app('reimbursement', {})
        page = self.client.get(f'/applications/{report.pk}/edit/')
        self.assertContains(page, own.title)
        self.assertNotContains(page, foreign.title)
        self.assertNotContains(page, draft.title)
        response = self.save_draft(report, self.reimbursement(), related=foreign.pk)
        self.assertEqual(response.status_code, 404)

    def test_save_ignores_forged_amount_owner_department_and_derived_fields(self):
        app = self.app()
        payload = dict(app.payload, amount='1', days=999, applicant_id=self.market.pk)
        response = self.save_draft(app, payload, amount='1', applicant=self.market.pk,
                                   department=self.market.department_id)
        self.assertEqual(response.status_code, 302)
        app.refresh_from_db()
        self.assertEqual(app.applicant_id, self.employee.pk)
        self.assertEqual(app.department_id, self.employee.department_id)
        self.assertNotIn('days', app.payload)
        self.assertNotIn('amount', app.payload)
        self.act(app, self.employee, 'submit')
        app.refresh_from_db()
        self.assertEqual(app.amount, Decimal('1000.00'))

    def test_stale_draft_save_keeps_input_and_original_data(self):
        app = self.app('purchase', self.purchase())
        response = self.save_draft(app, dict(self.purchase(), project='未保存的项目'), version=99)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.context['app'].payload['project'], '未保存的项目')
        app.refresh_from_db()
        self.assertNotIn('project', app.payload)

    def test_unsafe_link_and_text_are_not_executable_in_draft_preview(self):
        data = self.purchase()
        data['items'][0]['name'] = '<script>alert(1)</script>'
        data['quotes'][0]['url'] = 'javascript:alert(1)'
        app = self.app('purchase', data)
        response = self.client.get(f'/applications/{app.pk}/')
        self.assertContains(response, '&lt;script&gt;')
        self.assertNotContains(response, 'href="javascript:')
